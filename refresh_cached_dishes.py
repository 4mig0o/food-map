"""Re-extract cached visible evidence without fetching videos or publishing dishes.

Two modes:

  (default) --dry-run   rebuild records from the cached OCR / CC lines, re-run the
                        extractor and report the difference against what is stored.
                        Writes nothing but the report. This is the A/B harness for
                        every rule change: no download, no OCR pass, so the whole
                        corpus replays in minutes.
  --write               the historical behaviour: also re-score frames, re-pick
                        presentation images, attach candidate ids and store.
                        Files that carry a human-reviewed overlay are reported
                        but never rewritten: a replay knows nothing about
                        ``audit-reviewed-exclusion`` and would resurrect every
                        line a reviewer retired by hand.

Both modes attach the observe-only ``evidenceBuckets`` / ``narrativePool`` fields
(see evidence_buckets.py). Step 1 of the refactor only observes: no extraction
rule is touched, so ``--dry-run`` is expected to report an empty difference for
files produced by the current rule set.
"""

import argparse
import hashlib
import json
import shutil
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

from analysis_jobs import AnalysisJobManager
from dish_evidence import extract_dish_evidence, reconcile_subtitle_ocr_name_variants, merge_ambiguous_ocr_name_variants
from dish_images import LocalFrameScorer, select_presentation_images
from dish_table import aggregate as table_windows, extract as table_frames, price_rows
from dish_tier import TIERS_VERSION, settle
from evidence_buckets import build as build_buckets
from review_progress import completed
from video_analyzer import (ANALYSIS_VERSION, analysis_fingerprint, filter_store_and_location_candidates, fingerprint_parts,
                            prepare_subtitle_candidate_for_review,
                            scaled_frame_height, source_items)


def rebuild(data):
    """Cached OCR/CC lines -> unified timed records. No download, no OCR run."""
    visual = [{**line, "time": item["time"], "image": item["image"], "source": "ocr",
               "frameHeight": scaled_frame_height(data.get("media", {}))}
              for item in data.get("ocr", {}).get("items", []) for line in item.get("subtitleLines", [])]
    subtitle = data.get("subtitle") or {}
    cues = (subtitle.get("cues") or []) if subtitle.get("usableForDishes") else []
    return source_items("", visual, [], cues), visual


def reextract(records, visual, fields, root=None):
    """Extractor only: no frame scoring, so a replay stays cheap and stable."""
    result = extract_dish_evidence(records)
    # returns (candidates, reconciled_count) - the second value is an int, not a list
    candidates, reconciled = reconcile_subtitle_ocr_name_variants(result["candidates"])
    for item in candidates:
        if "bilibili-subtitle" in item.get("evidenceSource", ""):
            prepare_subtitle_candidate_for_review(item, visual)
    candidates, merged_ambiguous = merge_ambiguous_ocr_name_variants(candidates)
    result["candidates"], result["filteredMentions"], rejected = filter_store_and_location_candidates(
        candidates, result["filteredMentions"], fields, root or Path(__file__).resolve().parent
    )
    result["candidateAudit"]["rejected"] = [*result["candidateAudit"].get("rejected", []), *rejected]
    result["reconciled"] = reconciled
    result["mergedAmbiguous"] = merged_ambiguous
    return result


def tables_of(data, records):
    """Read-only L channel: geometric price tables in the cached frames.

    Step 2 observes only. The rows are reported, never attached to a dish and
    never written back, so the candidate list and every existing metric stay
    exactly what they were before this channel existed.
    """
    height = scaled_frame_height(data.get("media") or {})
    if not height:
        return []
    return table_windows(table_frames(records, height))


def summarise_tables(groups, sample=20):
    rows = price_rows(groups)
    return {
        "windows": len(groups),
        "rows": len(rows),
        "conflicts": sum(1 for row in rows if row["priceStatus"] == "conflict"),
        "detail": [{key: row[key] for key in ("label", "price", "priceStatus", "labelVariants",
                                              "priceVariants", "time", "frames", "frameKey")}
                   for row in rows[:sample]],
    }


def signature(candidates):
    """Stable comparison key: exactly the fields a rule change is meant to move."""
    return sorted(
        (str(c.get("baseName") or c.get("name") or ""), str(c.get("variant") or ""),
         "" if c.get("price") is None else str(c.get("price")), str(c.get("reviewTier") or ""))
        for c in candidates or []
    )


def summarise(candidates):
    candidates = list(candidates or [])
    return {
        "total": len(candidates),
        "clue": sum(c.get("reviewTier") == "clue" for c in candidates),
        "priced": sum(c.get("price") is not None for c in candidates),
        "illustrated": sum(bool(c.get("image")) for c in candidates),
    }


def diff_of(before, after):
    old, new = signature(before), signature(after)
    old_counts, new_counts = Counter(old), Counter(new)
    added = sorted((new_counts - old_counts).elements())
    removed = sorted((old_counts - new_counts).elements())
    return {"identical": old == new, "added": [list(row) for row in added],
            "removed": [list(row) for row in removed],
            "addedCount": len(added), "removedCount": len(removed)}


def empty_totals():
    return {
        "videos": 0, "errors": 0,
        "status": {"identical": 0, "review-overlay": 0, "stale-version": 0, "different": 0},
        "stored": {"total": 0, "clue": 0, "priced": 0, "illustrated": 0},
        # buckets measured on the published candidate list: full frame scoring and
        # curated images are present there, so every anchor is measurable
        "storedQueue": {"candidates": 0, "clue": 0, "priced": 0, "illustrated": 0,
                        "clueWithoutAnyAnchor": 0,
                        "anchors": {"price": 0, "layout": 0, "visual": 0, "introduced": 0, "none": 0},
                        "visualSource": {"own": 0, "stored": 0, "none": 0}},
        "replay": {"candidates": 0, "clue": 0, "priced": 0, "illustrated": 0,
                   "clueWithoutAnyAnchor": 0, "narrativePool": 0,
                   "droppedMenu": 0, "droppedSignage": 0,
                   "anchors": {"price": 0, "layout": 0, "visual": 0, "introduced": 0, "none": 0},
                   "visualSource": {"own": 0, "stored": 0, "none": 0}},
        "records": {"ocr": 0, "bilibili-subtitle": 0, "speech": 0, "other": 0},
        "tables": {"videos": 0, "windows": 0, "rows": 0, "conflicts": 0},
    }


OVERLAY_MODES = {"reviewed-recall-shadow-application", "local-evidence-and-image-reextraction"}


def provenance(data, filtered):
    """Say whether a replay mismatch is meaningful before anyone acts on it.

    Three ways the stored copy can legitimately differ from a replay:

      review-overlay  the stored dishCandidates are a human-reviewed shadow
                      application (``audit-reviewed-exclusion`` rows present),
                      not what the extractor produced
      stale-version   the cache was written by an older ANALYSIS_VERSION, so the
                      difference is version drift, not a regression
      extractor       a genuine mismatch, and the only one worth investigating
    """
    mode = str(data.get("refreshMode") or "")
    reviewed = sum(1 for row in filtered or []
                   if str(row.get("reason") or "").startswith("audit-reviewed-exclusion"))
    if mode in OVERLAY_MODES or reviewed:
        return "review-overlay", reviewed
    if str(data.get("analysisVersion") or "") != ANALYSIS_VERSION:
        return "stale-version", reviewed
    return "extractor", reviewed


def accumulate(totals, buckets, stored, queue=None, tables=None):
    """stored = what production currently ships; replay = what the extractor does now."""
    for key in ("total", "clue", "priced", "illustrated"):
        totals["stored"][key] += stored.get(key, 0)
    if queue is not None:
        shipped = totals["storedQueue"]
        shipped["candidates"] += queue["outcomes"]["candidate"] + queue["outcomes"]["clue"]
        shipped["clue"] += queue["outcomes"]["clue"]
        shipped["priced"] += queue["priced"]
        shipped["illustrated"] += queue["illustrated"]
        shipped["clueWithoutAnyAnchor"] += queue["clueWithoutAnyAnchor"]
        for key, value in queue["anchors"].items():
            shipped["anchors"][key] += value
        for key, value in queue["visualSource"].items():
            shipped["visualSource"][key] += value
    replay = totals["replay"]
    replay["candidates"] += buckets["outcomes"]["candidate"] + buckets["outcomes"]["clue"]
    replay["clue"] += buckets["outcomes"]["clue"]
    replay["priced"] += buckets["priced"]
    replay["clueWithoutAnyAnchor"] += buckets["clueWithoutAnyAnchor"]
    replay["illustrated"] += buckets["illustrated"]
    replay["narrativePool"] += buckets["narrativePoolSize"]
    replay["droppedMenu"] += buckets["dropped"]["menu"]
    replay["droppedSignage"] += buckets["dropped"]["signage"]
    for key, value in buckets["anchors"].items():
        replay["anchors"][key] += value
    for key, value in buckets["visualSource"].items():
        replay["visualSource"][key] += value
    for key, value in buckets["records"].items():
        totals["records"][key] += value
    if tables is not None:
        totals["tables"]["videos"] += 1 if tables["rows"] else 0
        totals["tables"]["windows"] += tables["windows"]
        totals["tables"]["rows"] += tables["rows"]
        totals["tables"]["conflicts"] += tables["conflicts"]


def eligibility(root, data, path):
    if not data.get("analysisComplete"):
        return "incomplete"
    if completed(root, path.stem):
        return "review-completed"
    if not data.get("screenshots") or not all((root / image).is_file() for image in data["screenshots"]):
        return "missing-frames"
    items = (data.get("ocr") or {}).get("items") or []
    if not items or not any(item.get("subtitleLines") for item in items):
        return "no-ocr"
    return ""


def store(root, path, data, result, candidates, records, fingerprint, scorer, backup, parts=None):
    """Write mode: same steps as the historical refresh, now with bucket fields."""
    shutil.copy2(path, backup / path.name)
    work = root / "analysis-work" / path.stem
    if (work / "result.json").is_file():
        shutil.copy2(work / "result.json", backup / (path.stem + "-work.json"))
    profiles = scorer.score_frames(work, data["screenshots"])
    # 早期缓存里没有 frameTimes（这张表的引入晚于它们），缺了就按空表走，
    # 不能因此整支失败（实测 BV1MjpX6QEcc / BV1tEpu6hEWV 直接 KeyError）。
    candidates = select_presentation_images(candidates, data.get("frameTimes") or {}, profiles)
    # Same order as production (video_analyzer.run_media): tier last, once the
    # table geometry and the frame profiles are both available.
    groups = tables_of(data, records)
    tier_tally = Counter()
    for item in candidates:
        bucket, _ = settle(item, groups, frames_scored=bool(profiles))
        if item.get("manualReviewRequired"):
            item["reviewTier"] = "clue"
        tier_tally[bucket] += 1
    for item in candidates:
        if item.get("reviewTier") == "clue":
            item.update(autoSelectable=False, selected=False)
        item["candidateId"] = hashlib.sha256((path.stem + "\0" + item["dedupKey"]).encode()).hexdigest()[:20]
    buckets, pool = build_buckets(candidates, result["filteredMentions"], result["speechClues"], records,
                                  stored=None)
    # Same published list production builds, from the same inputs.
    from dish_pick import PICK_VERSION, harvest_data
    picked, _, _ = harvest_data({**data, "dishCandidates": [c for c in candidates if not c.get("manualReviewRequired")]},
                                shop=(data.get("fields") or {}).get("name", ""),
                                scorer=scorer, workdir=work)
    data.update(analysisVersion=ANALYSIS_VERSION, analysisFingerprint=fingerprint,
                analysisFingerprintParts=parts or {},
                dishCandidates=candidates, filteredMentions=result["filteredMentions"],
                candidateAudit=result["candidateAudit"], evidenceBuckets=buckets,
                narrativePool=pool, bucketsVersion=buckets["bucketsVersion"],
                priceTables=price_rows(groups), tierVersion=TIERS_VERSION,
                tierSummary={"version": TIERS_VERSION, "counts": dict(tier_tally),
                             "windows": len(groups), "framesScored": bool(profiles)},
                pickedDishes=picked,
                pickedSummary={"version": PICK_VERSION, "count": len(picked),
                               "publishable": sum(1 for row in picked if row.get("publishable")),
                               "needsReview": sum(1 for row in picked if row.get("publishNeedsReview"))},
                refreshMode="cached-visible-evidence-reextraction",
                bucketsAt=datetime.now().isoformat(timespec="seconds"))
    data["candidateAudit"]["accepted"] = len(candidates)
    data["analysisRevision"] = hashlib.sha256(
        json.dumps(candidates, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    AnalysisJobManager._write(path, data)
    AnalysisJobManager._write(work / "result.json", data)
    return candidates, buckets, pool


def run(root, write=False, limit=None, ids=None, report=None):
    root = Path(root)
    report = Path(report) if report else root / "work" / (
        "step1-buckets-" + datetime.now().strftime("%Y%m%d-%H%M%S") + ("" if write else "-dryrun") + ".json")
    fingerprint = analysis_fingerprint(root)
    parts = fingerprint_parts(root)
    scorer = LocalFrameScorer(root) if write else None
    backup = None
    if write:
        backup = root / "work" / ("cached-dishes-" + datetime.now().strftime("%Y%m%d-%H%M%S"))
        backup.mkdir(parents=True)

    paths = sorted((root / "analysis-results").glob("BV*.json"))
    if ids:
        wanted = set(ids)
        paths = [path for path in paths if path.stem in wanted]
    if limit:
        paths = paths[:limit]

    rows, totals, skipped, baseline = [], empty_totals(), Counter(), Counter()
    for index, path in enumerate(paths, 1):
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as error:
            totals["errors"] += 1
            rows.append({"id": path.stem, "error": f"unreadable: {error}"})
            continue
        reason = eligibility(root, data, path)
        if reason:
            skipped[reason] += 1
            continue
        try:
            records, visual = rebuild(data)
            result = reextract(records, visual, data.get("fields") or {}, root=root)
            candidates = result["candidates"]
            tables = summarise_tables(tables_of(data, records))
            stored = data.get("dishCandidates") or []
            origin, reviewed_rows = provenance(data, result["filteredMentions"])
            # A file carrying a human-reviewed overlay must never be rewritten by a
            # replay: the replay does not know about ``audit-reviewed-exclusion``, so
            # writing would silently resurrect every line a person retired by hand.
            guarded = write and origin == "review-overlay"
            if write and not guarded:
                candidates, buckets, pool = store(root, path, data, result, candidates, records,
                                                  fingerprint, scorer, backup, parts=parts)
            else:
                # no frame scoring in a replay: borrow the published frame for the
                # visual anchor so the report is comparable with production
                buckets, pool = build_buckets(candidates, result["filteredMentions"],
                                              result["speechClues"], records,
                                              stored=stored or None)
        except Exception as error:  # noqa: BLE001 - one bad cache must not stop the corpus
            totals["errors"] += 1
            rows.append({"id": path.stem, "error": f"{type(error).__name__}: {error}"})
            print(f"[{index}/{len(paths)}] {path.stem} ERROR {type(error).__name__}: {error}", flush=True)
            continue

        stored = data.get("dishCandidates") or []
        before = summarise(stored)
        difference = diff_of(stored, candidates)
        if difference["identical"]:
            status = "identical"
        elif origin == "review-overlay":
            # stored copy is a human-reviewed overlay: mismatch is expected, not a regression
            status = "review-overlay"
        elif origin == "stale-version":
            # cache written by an older rule set: version drift, not a regression
            status = "stale-version"
        else:
            status = "different"
        totals["videos"] += 1
        totals["status"][status] += 1
        shipped, _ = build_buckets(stored, data.get("filteredMentions") or [],
                                   data.get("speechClues") or [], None, stored=stored)
        accumulate(totals, buckets, before, shipped, tables)
        version = str(data.get("analysisVersion") or "?")
        baseline[version] += 1
        rows.append({
            "id": path.stem,
            "analysisVersion": version,
            "analysisLevel": data.get("analysisLevel"),
            "subtitleStatus": (data.get("subtitle") or {}).get("status"),
            "refreshMode": data.get("refreshMode"),
            "provenance": origin,
            "reviewedExclusions": reviewed_rows,
            "status": status,
            "written": bool(write and not guarded),
            "before": before,
            "storedQueue": shipped,
            "after": summarise(candidates),
            "diff": difference,
            "buckets": buckets,
            "tables": tables,
            "narrativeSample": pool[:12],
            "refreshedAt": datetime.now().isoformat(timespec="seconds"),
        })
        print(f"[{index}/{len(paths)}] {path.stem} {status} "
              f"{len(stored)}->{len(candidates)} "
              f"clue={buckets['outcomes']['clue']} pool={buckets['narrativePoolSize']}", flush=True)

    payload = {
        "generatedAt": datetime.now().isoformat(timespec="seconds"),
        "mode": "write" if write else "dry-run",
        "analysisVersion": ANALYSIS_VERSION,
        "fingerprint": fingerprint,
        "totals": totals,
        "versionTally": dict(sorted(baseline.items())),
        "skipped": dict(skipped),
        "rows": rows,
    }
    report.parent.mkdir(parents=True, exist_ok=True)
    AnalysisJobManager._write(report, payload)
    print(json.dumps({"report": str(report), "totals": totals, "skipped": dict(skipped),
                      "versionTally": dict(sorted(baseline.items()))}, ensure_ascii=False, indent=2))
    return payload


def main(argv=None):
    parser = argparse.ArgumentParser(description="Replay cached evidence; observe-only by default.")
    parser.add_argument("--write", action="store_true", help="store results (default: dry run)")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--ids", nargs="*", default=None)
    parser.add_argument("--report", default=None)
    args = parser.parse_args(argv)
    run(Path(__file__).resolve().parent, write=args.write, limit=args.limit,
        ids=args.ids, report=args.report)


if __name__ == "__main__":
    main(sys.argv[1:])
