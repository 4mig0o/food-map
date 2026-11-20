"""Refresh Bilibili subtitle candidates using existing OCR.

Run without options to inventory caches. Run with --stage NAME to fetch tracks
and stage a candidate review. Use --prepare --stage NAME to snapshot the exact
changes. With the service stopped, --apply --stage NAME applies the prepared
files and --revert --stage NAME restores their original bytes. Each checks the
planned hashes before modifying any file for a video.
"""

from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time

from analysis_jobs import AnalysisJobManager
from bilibili_client import VIDEO_ID
from dish_evidence import subtitle_alignment
from refresh_cached_dishes import rebuild, reextract
from video_analyzer import (dish_dedup_key, fetch_bilibili_subtitles, normalize_dish_name,
                            subtitle_cache_policy, subtitle_language_is_chinese, subtitle_refresh_reason)


def observation_key(row):
    return row.get("source"), row.get("time"), row.get("text")


def refresh_result(root, video_id, saved):
    """Rebuild candidate evidence, retaining all previously reviewed selections."""
    root = Path(root)
    previous = saved.get("subtitle") or {}
    outcome = {"id": video_id, "beforeStatus": previous.get("status"), "beforeLanguage": previous.get("language")}
    if not VIDEO_ID.fullmatch(video_id):
        return None, {**outcome, "status": "invalid-video-id"}
    ocr = saved.get("ocr")
    if not isinstance(ocr, dict) or not any(item.get("subtitleLines") for item in ocr.get("items", [])):
        return None, {**outcome, "status": "no-cached-ocr"}
    _, visual = rebuild({**saved, "subtitle": {}})
    workdir = root / "analysis-work" / video_id
    url = f"https://www.bilibili.com/video/{video_id}/"
    cid = previous.get("cid") if previous.get("sourceVideoId") == video_id else None
    subtitle = fetch_bilibili_subtitles("", url, workdir, cid_hint=cid, save=False)
    if subtitle.get("status") != "ok":
        return None, {**outcome, "status": subtitle.get("status", "unavailable")}
    outcome["afterLanguage"] = subtitle.get("language")
    if not subtitle_language_is_chinese(subtitle):
        return None, {**outcome, "status": "no-chinese-track"}

    aligned = subtitle_alignment(subtitle, visual)
    refreshed = {**saved, "subtitle": aligned, "stageStatus": {**(saved.get("stageStatus") or {}),
                 "subtitle": "completed" if aligned.get("usableForDishes") else "unverified"}}
    if not aligned.get("usableForDishes"):
        refreshed["warnings"] = list(dict.fromkeys([*saved.get("warnings", []), *aligned.get("warnings", [])]))
        return refreshed, {**outcome, "status": "alignment-failed", "alignment": aligned.get("alignment")}

    records, _ = rebuild(refreshed)
    replay = reextract(records, visual, refreshed.get("fields") or {}, root=root)
    proposals = {
        candidate_key(candidate): candidate for candidate in replay["candidates"]
        if any(row.get("source") == "bilibili-subtitle" for row in candidate.get("observations", []))
    }
    return merge_subtitle_evidence(video_id, saved, aligned, outcome, proposals, set(proposals))


def candidate_key(candidate):
    return candidate.get("dedupKey") or dish_dedup_key(candidate)


def merge_subtitle_evidence(video_id, saved, aligned, outcome, proposals, allowed_new):
    """Overlay only the approved subtitle observations and new, unselected clues."""
    excluded = {
        normalize_dish_name(row.get("name") or row.get("text") or "")
        for row in [*(saved.get("filteredMentions") or []), *(saved.get("auditExcludedCandidates") or [])]
        if isinstance(row, dict) and str(row.get("reason", "")).startswith("audit-reviewed-exclusion")
    }
    excluded.update(
        normalize_dish_name((row.get("previousRecord") or {}).get("name", ""))
        for row in (saved.get("auditExcludedCandidates") or []) if isinstance(row, dict)
    )
    proposals = {key: row for key, row in proposals.items()
                 if normalize_dish_name(row.get("name", "")) not in excluded}
    merged = []
    enriched = 0
    for candidate in saved.get("dishCandidates") or []:
        proposal = proposals.pop(candidate_key(candidate), {})
        observations = candidate.get("observations") or []
        keys = {observation_key(row) for row in observations}
        additions = [row for row in proposal.get("observations", [])
                     if row.get("source") == "bilibili-subtitle" and observation_key(row) not in keys]
        if additions:
            candidate = {**candidate, "observations": [*observations, *additions]}
            enriched += 1
        merged.append(candidate)
    new = {key: candidate for key, candidate in proposals.items() if key in allowed_new}
    for key, candidate in new.items():
        merged.append({**candidate, "candidateId": hashlib.sha256(f"{video_id}\0{key}".encode()).hexdigest()[:20],
                       "reviewTier": "clue", "manualReviewRequired": True, "selected": False,
                       "autoSelectable": False, "image": "", "imageTime": None,
                       "reviewReasons": list(dict.fromkeys([*candidate.get("reviewReasons", []), "subtitle-refresh-review"]))})
    outcome = {**outcome, "status": "refreshed", "alignment": aligned.get("alignment"),
               "newCandidates": len(new), "enrichedCandidates": enriched}
    memo = "已复用原视频 OCR 并补抓中文字幕，新增菜品线索须人工核对。"
    prior_subtitle_warnings = set((saved.get("subtitle") or {}).get("warnings") or [])
    warnings = [note for note in saved.get("warnings", []) if note not in prior_subtitle_warnings]
    refreshed = {**saved, "subtitle": aligned, "stageStatus": {**(saved.get("stageStatus") or {}),
                 "subtitle": "completed"}, "dishCandidates": merged,
                 "candidateAudit": {**(saved.get("candidateAudit") or {}), "accepted": len(merged)},
                 "subtitleRefresh": outcome, "warnings": list(dict.fromkeys([*warnings, memo]))}
    if refreshed.get("analysisComplete"):
        refreshed["analysisLevel"] = "subtitle-and-ocr"
    revision_data = {"previousRevision": saved.get("analysisRevision"), "subtitle": aligned, "candidates": merged}
    refreshed["analysisRevision"] = hashlib.sha256(json.dumps(revision_data, sort_keys=True,
                                                             separators=(",", ":")).encode()).hexdigest()
    return refreshed, outcome


def run(root, stage=None, ids=None, limit=None):
    """Inventory by default. A named staging directory enables network refresh."""
    root = Path(root)
    paths = sorted((root / "analysis-work").glob("*/result.json"))
    rows = []
    policy = subtitle_cache_policy()
    if stage is not None:
        stage = Path(stage)
        stage.mkdir(parents=True, exist_ok=False)
    done = 0
    for path in paths:
        video_id = path.parent.name
        if ids and video_id not in ids:
            continue
        try:
            raw = path.read_bytes()
            saved = json.loads(raw)
            subtitle = saved.get("subtitle") or {}
            reason = subtitle_refresh_reason(subtitle, policy)
            if not reason:
                continue
            if stage is None:
                rows.append({"id": video_id, "language": subtitle.get("language"), "status": reason})
                continue
            result, outcome = refresh_result(root, video_id, saved)
            done += 1
            if result is not None:
                AnalysisJobManager._write(stage / f"{video_id}.json", result)
            rows.append({**outcome, "inputSha256": hashlib.sha256(raw).hexdigest()})
            print(f"[{done}] {video_id} {outcome['status']}", flush=True)
            # Avoid trying the next video after Bilibili asks the client to slow down.
            if outcome["status"] == "rate-limited" or (done == 1 and outcome["status"] == "auth-required"):
                break
            if limit is not None and done >= limit:
                break
            time.sleep(0.35)
        except (OSError, ValueError, TypeError) as error:
            rows.append({"id": video_id, "status": "error", "errorType": type(error).__name__})
    report = {"mode": "stage" if stage else "inventory", "policy": policy, "rows": rows,
              "counts": dict(Counter(row["status"] for row in rows))}
    if stage is not None:
        AnalysisJobManager._write(stage / "report.json", report)
    return report


def candidate_destinations(root, video_id):
    if not VIDEO_ID.fullmatch(video_id):
        raise ValueError("invalid video ID in subtitle stage")
    work = root / "analysis-work" / video_id
    return {"work": work / "result.json", "review": root / "analysis-results" / f"{video_id}.json",
            "track": work / "subtitle.json"}


def read_optional(path):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def digest(value):
    return None if value is None else hashlib.sha256(value).hexdigest()


def json_bytes(value):
    return (json.dumps(value, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def stage_payloads(video_id, current, draft, outcome):
    work = json.loads(current["work"])
    aligned = draft["subtitle"]
    if (aligned.get("sourceVideoId") != video_id or not aligned.get("usableForDishes")
            or not subtitle_language_is_chinese(aligned)):
        raise ValueError("staged subtitle is not an aligned Chinese track for this video")
    previous_rows = {candidate_key(row): row for row in work.get("dishCandidates") or []}
    proposed = {}
    new_keys = set()
    for row in draft.get("dishCandidates") or []:
        key = candidate_key(row)
        if key not in previous_rows:
            if row.get("selected") or not row.get("manualReviewRequired"):
                raise ValueError("staged candidate must be an unselected manual clue")
            new_keys.add(key)
        previous = {observation_key(item) for item in previous_rows.get(key, {}).get("observations") or []}
        additions = [item for item in row.get("observations") or []
                     if item.get("source") == "bilibili-subtitle" and observation_key(item) not in previous]
        if additions:
            proposed[key] = {**row, "observations": additions}
    payloads = {"track": aligned}
    for kind in ("work", "review"):
        if current[kind] is None:
            continue
        view = json.loads(current[kind])
        existing_subtitle = view.get("subtitle") or {}
        if kind == "review" and (existing_subtitle.get("usableForDishes") and subtitle_language_is_chinese(existing_subtitle)):
            continue
        if existing_subtitle.get("sourceVideoId") not in (None, video_id):
            raise ValueError("destination subtitle belongs to another video")
        if existing_subtitle.get("cid") and str(existing_subtitle["cid"]) != str(aligned["cid"]):
            raise ValueError("destination refers to a different video part")
        payloads[kind], _ = merge_subtitle_evidence(video_id, view, aligned, outcome, proposed, new_keys)
    return payloads


def prepare_stage(root, stage):
    """Validate the network stage and capture exact prior/anticipated file bytes."""
    root, stage = Path(root).resolve(), Path(stage)
    plan_path = stage / "apply-plan.json"
    if plan_path.exists():
        raise FileExistsError("stage already has an apply plan")
    report = json.loads((stage / "report.json").read_bytes())
    patch_dir = stage / "patches"
    patch_dir.mkdir(exist_ok=True)
    plan = {"videos": [], "skipped": []}
    for outcome in report["rows"]:
        video_id = outcome["id"]
        if outcome["status"] != "refreshed":
            continue
        destinations = candidate_destinations(root, video_id)
        current = {kind: read_optional(path) for kind, path in destinations.items()}
        if current["work"] is None or digest(current["work"]) != outcome["inputSha256"]:
            plan["skipped"].append({"id": video_id, "reason": "source-version-changed"})
            continue
        draft = json.loads((stage / f"{video_id}.json").read_bytes())
        try:
            payloads = stage_payloads(video_id, current, draft, draft["subtitleRefresh"])
        except (ValueError, KeyError, TypeError) as error:
            plan["skipped"].append({"id": video_id, "reason": str(error)})
            continue
        files = []
        for kind, after in payloads.items():
            prior, proposed = current[kind], json_bytes(after)
            if prior == proposed:
                continue
            prefix = patch_dir / f"{video_id}-{kind}"
            if prior is not None:
                prefix.with_suffix(".before.json").write_bytes(prior)
            prefix.with_suffix(".after.json").write_bytes(proposed)
            files.append({"kind": kind, "beforeSha256": digest(prior), "afterSha256": digest(proposed)})
        if files:
            plan["videos"].append({"id": video_id, "files": files})
    AnalysisJobManager._write(plan_path, plan)
    return plan


def replace_bytes(path, value):
    if value is None:
        path.unlink(missing_ok=True)
        return
    with tempfile.NamedTemporaryFile(mode="wb", dir=path.parent, prefix=f".{path.name}.",
                                     suffix=".tmp", delete=False) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(value)
            handle.flush()
            os.fsync(handle.fileno())
        except BaseException:
            handle.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def apply_stage(root, stage, revert=False):
    """Apply or reverse the prepared patch, skipping a video if any file changed."""
    root, stage = Path(root).resolve(), Path(stage)
    plan = json.loads((stage / "apply-plan.json").read_bytes())
    report = {"mode": "revert" if revert else "apply", "rows": []}
    for video in plan["videos"]:
        video_id = video["id"]
        destinations = candidate_destinations(root, video_id)
        changes = []
        conflict = None
        for entry in video["files"]:
            kind = entry["kind"]
            path = destinations[kind]
            if path.resolve() != path:
                raise ValueError(f"symlinked cache destination: {path}")
            current = digest(read_optional(path))
            before, after = entry["beforeSha256"], entry["afterSha256"]
            original, target = (after, before) if revert else (before, after)
            if current == target:
                continue
            if current != original:
                conflict = kind
                break
            suffix = "before" if revert else "after"
            value = None if target is None else read_optional(stage / "patches" / f"{video_id}-{kind}.{suffix}.json")
            if digest(value) != target:
                raise ValueError(f"damaged {suffix} patch: {video_id}/{kind}")
            changes.append((path, value))
        if conflict:
            report["rows"].append({"id": video_id, "status": "version-conflict", "file": conflict})
            continue
        for path, value in changes:
            replace_bytes(path, value)
        report["rows"].append({"id": video_id, "status": "updated" if changes else "already-current",
                               "files": len(changes)})
    report["counts"] = dict(Counter(row["status"] for row in report["rows"]))
    AnalysisJobManager._write(stage / f"{report['mode']}-report.json", report)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", help="new folder name under work/ for refreshed candidate JSON")
    parser.add_argument("--id", action="append", help="restrict to a BV number, repeatable")
    parser.add_argument("--limit", type=int, help="maximum number of videos to refresh")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--prepare", action="store_true", help="prepare a guarded patch in an existing stage")
    mode.add_argument("--apply", action="store_true", help="apply the prepared patch with the service stopped")
    mode.add_argument("--revert", action="store_true", help="reverse the prepared patch with the service stopped")
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    stage = None
    if args.stage is not None:
        if not args.stage or not args.stage.isascii() or not args.stage.replace("-", "").replace("_", "").isalnum():
            parser.error("--stage requires a new folder name containing letters, numbers, hyphens or underscores")
        stage = (root / "work" / args.stage).resolve()
        if stage.parent != (root / "work").resolve():
            parser.error("--stage must be under work/")
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be positive")
    if args.prepare or args.apply or args.revert:
        if stage is None or not stage.is_dir() or args.id or args.limit:
            parser.error("patch modes require only an existing --stage folder")
        if args.prepare:
            plan = prepare_stage(root, stage)
            print(json.dumps({"plan": str(stage / "apply-plan.json"), "planned": len(plan["videos"]),
                              "skipped": len(plan["skipped"])}, ensure_ascii=False, indent=2), flush=True)
        else:
            report = apply_stage(root, stage, revert=args.revert)
            print(json.dumps({"stage": str(stage), "counts": report["counts"]}, ensure_ascii=False, indent=2),
                  flush=True)
        return
    report = run(root, stage=stage, ids=args.id, limit=args.limit)
    print(json.dumps(report if stage is None else {"stage": str(stage), "counts": report["counts"]},
                     ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
