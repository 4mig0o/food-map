"""Preview and apply evidence-backed historical repairs to the published map.

The JSON preview carries the full before/after rows so an interrupted or reversed
batch can be retried safely. Previewing never writes the data directory.
"""
import argparse
from collections import defaultdict
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import urlsplit

from analysis_jobs import AnalysisJobManager

ROOT = Path(__file__).resolve().parent
RESTAURANTS = "restaurants.json"
EXPANSION = "store-expansion-restaurants.json"
PROGRESS = "dish-review-progress.json"
INTENTS = "review-completion-intents.json"
LOCATION_FIELDS = ("name", "province", "city", "address")
SYSTEMS = {"GCJ-02": "gcj02", "WGS84": "wgs84", "BD-09": "bd09"}
OLD_LOCATION_NOTE = "人工确认店址；坐标系尚未核验，导航请检索门店。"
PRICE_FIELDS = {
    "price": None,
    "priceCurrency": None,
    "priceUnit": "",
    "priceTime": None,
    "priceEvidence": "",
    "priceObservations": [],
    "priceCurrencyEvidence": [],
}
NON_MAINLAND = {"香港", "香港特别行政区", "澳门", "澳门特别行政区", "台湾", "海外"}


def read(path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        if default is None:
            raise
        return default


def version(value):
    canonical = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def unpack_documents(root):
    columns = read(root / "data" / RESTAURANTS)
    rows = {r["sourceVideoId"]: r for r in columns}
    if len(rows) != len(columns):
        raise ValueError("正式地图存在重复 BV，请先核对后再迁移。")
    expansion = read(root / "data" / EXPANSION)
    return rows, expansion


def same_point(official, expansion):
    point = expansion["coordinates"]
    return (
        all(official.get(key) == expansion.get(key) for key in LOCATION_FIELDS)
        and all(official.get(key) == point.get(key) for key in ("longitude", "latitude"))
    )


def source_system(url):
    parsed = urlsplit(url or "")
    if parsed.scheme != "https" or not parsed.path:
        return None
    if parsed.hostname in {"amap.com", "www.amap.com", "ditu.amap.com", "map.gaode.com"}:
        if re.fullmatch(r"/place/[0-9A-Za-z]+/?", parsed.path):
            return "GCJ-02"
    if parsed.hostname == "www.openstreetmap.org":
        if re.fullmatch(r"/(?:node|way|relation)/[0-9]+/?", parsed.path):
            return "WGS84"
    if parsed.hostname == "mapcarta.com" and re.fullmatch(r"/[NWR][0-9]+/?", parsed.path):
        return "WGS84"
    return None


def coordinate_patch(official, expansion):
    point = expansion["coordinates"]
    if not same_point(official, expansion) or source_system(point["url"]) != point["system"]:
        return {}
    precision = point["precision"]
    if precision not in {"shop", "building"} or not expansion.get("addressEvidence", {}).get("excerpt"):
        return {}
    patch = {
        "coordinateSystem": SYSTEMS[point["system"]],
        "coordinatePrecision": precision,
        "coordinateConfidence": f"{precision}-poi",
        "coordinateSourceUrl": point["url"],
        "approximateLocation": precision == "building",
    }
    if official.get("verificationNote") == OLD_LOCATION_NOTE:
        patch["verificationNote"] = "已核对地址扩充记录的坐标系与点位来源。"
    return patch


def inside_file(root, subdirectory, value):
    if not isinstance(value, str):
        return None
    directory = (root / subdirectory).resolve()
    path = (root / value.lstrip("/")).resolve()
    if path.is_relative_to(directory) and path.is_file():
        return path
    return None


def image_time_matches(root, video, dishes):
    """Match identical JPEG bytes with an unambiguous cached frame timestamp."""
    asset_dir = Path("assets/images/analysis") / video
    frame_dir = Path("analysis-work") / video
    asset_hashes = defaultdict(list)
    sizes = set()
    for index, dish in enumerate(dishes):
        if dish.get("imageTime") is not None:
            continue
        image = inside_file(root, asset_dir, dish.get("image"))
        if image:
            sizes.add(image.stat().st_size)
            asset_hashes[hashlib.sha256(image.read_bytes()).digest()].append(index)
    if not sizes:
        return {}
    timeline = read(root / frame_dir / "timeline-frames.json", {}).get("frames", [])
    evidence = read(root / frame_dir / "evidence-frame-times.json", {})
    frames = [(f.get("image"), f.get("time")) for f in timeline]
    frames.extend(evidence.items())
    matching = defaultdict(dict)
    frame_prefix = frame_dir.as_posix() + "/"
    for path, stamp in frames:
        if (type(stamp) not in (int, float) or not 0 <= stamp < float("inf")
                or not isinstance(path, str) or not path.startswith(frame_prefix)):
            continue
        try:
            if (root / path).stat().st_size not in sizes:
                continue
        except OSError:
            continue
        image = inside_file(root, frame_dir, path)
        if image is None:
            continue
        for index in asset_hashes.get(hashlib.sha256(image.read_bytes()).digest(), []):
            matching[index][stamp] = path
    return matching


def cached_context(root, bv):
    directory = root / "analysis-work" / bv
    subtitles = read(directory / "subtitle.json", {})
    cues = [(cue.get("start"), cue.get("text"), "subtitle.json") for cue in subtitles.get("cues", [])]
    for name in ("ocr-timeline-result.json", "ocr-focus-result.json"):
        for row in read(directory / name, {}).get("items", []):
            cues.append((row.get("time"), row.get("text"), name))
    return [(time, text, source) for time, text, source in cues
            if type(time) in (int, float) and isinstance(text, str)]


def bangkok_repair(bv, dish, context):
    if (bv != "BV1H4LD6QEgb" or dish.get("name") != "扇贝"
            or dish.get("priceStatus") != "known" or dish.get("price") != 550
            or dish.get("priceCurrency") != "CNY" or dish.get("priceBasis") == "video-converted"):
        return None
    evidence = dish.get("priceEvidence") or ""
    clip = next(((time, text, source) for time, text, source in context
                 if 63 <= time <= 67 and "扇贝" in text and "550泰铢" in text), None)
    if "扇贝" not in evidence or "550泰铢" not in evidence or clip is None:
        return None
    time, text, source = clip
    for quote in dish.get("priceObservations", []):
        if quote.get("price") == 550 and "550泰铢" in (quote.get("evidence") or ""):
            quote["currency"] = "THB"
    dish.update(priceCurrency="THB", priceBasis="video-quoted")
    return {"reason": "correct-original-currency", "dish": dish["name"], "source": source, "time": time, "text": text}


def normalized(text):
    return re.sub(r"[\W_]+", "", str(text or "")).casefold()


def evidence_issue(dish):
    text = normalized(dish.get("evidence"))
    name = normalized(dish.get("name"))
    if not text or re.fullmatch(r"[零〇一二两三四五六七八九十百千点\d]+(?:块钱|元|港币|港元|泰铢|澳币|澳门币|人民币|块)?", text):
        return "price-only-or-missing-evidence"
    if name and name not in text:
        return "dish-name-not-in-evidence"
    return None


def dish_repairs(root, before, after, manual):
    bv = before["sourceVideoId"]
    dishes = after.get("dishes", [])
    matches = image_time_matches(root, bv, dishes)
    context = None
    repairs = []
    for index, dish in enumerate(dishes):
        name = dish.get("name")
        if dish.get("priceStatus") == "not_mentioned" and dish.get("price") is None:
            stale = [key for key, empty in PRICE_FIELDS.items() if key in dish and dish[key] not in (empty, None)]
            if stale:
                dish.update({key: deepcopy(PRICE_FIELDS[key]) for key in stale})
                repairs.append({"reason": "clear-unquoted-price-fields", "dish": name, "index": index, "fields": stale})
        if bv == "BV1H4LD6QEgb":
            context = cached_context(root, bv) if context is None else context
            price_fix = bangkok_repair(bv, dish, context)
            if price_fix:
                repairs.append({"index": index, **price_fix})
        times = matches.get(index, {})
        if len(times) == 1:
            time, path = next(iter(times.items()))
            dish["imageTime"] = time
            repairs.append({"reason": "identical-image-bytes", "dish": name, "index": index, "time": time, "source": path})
        issues = []
        if dish.get("imageTime") is None:
            issues.append("multiple-matching-frame-times" if times else "image-time-unresolved")
        if dish.get("sourceTime") in (0, None):
            issues.append("source-time-unconfirmed")
        if issue := evidence_issue(dish):
            issues.append(issue)
        if dish.get("priceStatus") == "known" and (
            evidence_issue({"evidence": dish.get("priceEvidence"), "name": name}) == "price-only-or-missing-evidence"
            or re.search(r"(合计|总计|一共|^合)\s*\d", dish.get("priceEvidence") or "")
        ):
            issues.append("price-attribution-needs-review")
        if (before.get("province") in NON_MAINLAND and dish.get("priceStatus") == "known"
                and dish.get("priceCurrency") in (None, "CNY", "UNKNOWN", "OTHER")
                and dish.get("priceBasis") != "video-converted"):
            issues.append("original-currency-needs-review")
        if issues:
            start = dish.get("sourceTime") or 0
            candidates = []
            if any("evidence" in issue or "attribution" in issue for issue in issues):
                context = cached_context(root, bv) if context is None else context
                candidates = [
                    {"time": stamp, "text": text, "source": source}
                    for stamp, text, source in context if abs(stamp - start) <= 5 and normalized(name) in normalized(text)
                ][:8]
            manual.append({
                "kind": "dish", "bv": bv, "dish": name, "index": index, "issues": issues,
                "evidence": dish.get("evidence"), "priceEvidence": dish.get("priceEvidence"),
                "timeWindow": [max(0, start - 5), start + 5], "candidateContext": candidates,
                "matchedFrameTimes": sorted(times),
            })
    if repairs:
        after["dishUpdateRevision"] = hashlib.sha256(
            json.dumps(dishes, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()
    return repairs


def entry(filename, key, before, after):
    return {
        "file": filename, "key": key, "beforeVersion": version(before), "afterVersion": version(after),
        "before": before, "after": after,
        "fields": sorted(k for k in before.keys() | after.keys()
                         if k not in before or k not in after or before[k] != after[k]),
    }


def change_status(row, status, stamp):
    history = list(row.get("history", []))
    history.append({k: v for k, v in row.items() if k != "history"})
    changed = dict(row, status=status, history=history, version=row["version"] + 1, updatedAt=stamp)
    if status == "published":
        changed["publishedAt"] = stamp
    else:
        changed.pop("publishedAt", None)
    for key in ("releasedAt", "statusBeforeRelease"):
        changed.pop(key, None)
    return changed


def match_expansion(official, records):
    exact = [r for r in records if same_point(official, r) and coordinate_patch(official, r)]
    published = [r for r in records if r["status"] == "published"]
    if len(exact) != 1:
        return None, None
    matched = exact[0]
    if published == [matched]:
        return matched, None
    # Preserve both records when one stale publication and one withdrawn record
    # came from the same single-video store. The official point breaks the tie.
    if (matched["status"] == "withdrawn" and len(published) == 1 and len(records) == 2
            and all(r["name"] == matched["name"] and len(r["videos"]) == 1 for r in records)):
        return matched, published[0]
    return None, None


def preview(root, selected=None):
    official, expansion = unpack_documents(root)
    manual, groups = [], []
    stamp = datetime.now(timezone.utc).isoformat()
    by_video = defaultdict(list)
    for row in expansion["restaurants"].values():
        for link in row["videos"]:
            if link["id"] in official:
                by_video[link["id"]].append(row)
        if row["status"] != "published":
            continue
        published = [link["id"] for link in row["videos"] if link["id"] in official]
        for link in row["videos"]:
            bv = link["id"]
            if bv not in official and (selected is None or bv in selected):
                manual.append({"kind": "expansion", "bv": bv, "expansionId": row["id"],
                               "issue": "repeat-visit-candidate" if published else "published-without-official-store",
                               "publishedBVs": published, "source": link["identity"]})
        if not published and row.get("statusBeforeRelease") == "located" and (
            selected is None or any(link["id"] in selected for link in row["videos"])
        ):
            after = change_status(row, "located", stamp)
            guards = [{"file": RESTAURANTS, "key": link["id"], "version": version(None)} for link in row["videos"]]
            groups.append({"bv": row["videos"][0]["id"], "changes": [entry(EXPANSION, row["id"], row, after)],
                           "guards": guards,
                           "evidence": [{"reason": "restore-dangling-pre-release", "linkedBVs": [l["id"] for l in row["videos"]]}]})

    for bv, before in official.items():
        if selected is not None and bv not in selected:
            continue
        after = deepcopy(before)
        changes, guards = [], []
        evidence = dish_repairs(root, before, after, manual)
        records = by_video[bv]
        if not before.get("coordinateSystem") or before.get("coordinateSystem") == "unknown":
            matched, stale = match_expansion(before, records)
            if matched:
                after.update(coordinate_patch(before, matched))
                evidence.append({"reason": "matching-address-identity-and-original-point", "expansionId": matched["id"],
                                 "source": matched["coordinates"], "addressEvidence": matched["addressEvidence"]})
                if stale:
                    for row, status in ((stale, "withdrawn"), (matched, "published")):
                        changes.append(entry(EXPANSION, row["id"], row, change_status(row, status, stamp)))
                else:
                    guards.append({"file": EXPANSION, "key": matched["id"], "version": version(matched)})
            else:
                manual.append({"kind": "coordinate", "bv": bv, "issue": "source-unresolved",
                               "expansionCandidates": [
                                   {"id": r["id"], "status": r["status"], "address": r["address"],
                                    "coordinates": r["coordinates"]} for r in records]})
        if before != after:
            changes.insert(0, entry(RESTAURANTS, bv, before, after))
        if changes:
            groups.append({"bv": bv, "changes": changes, "guards": guards, "evidence": evidence})

    return {"schemaVersion": 1, "createdAt": stamp, "groups": groups, "manualReview": manual}


def apply_batch(root, batch, reverse=False):
    from restaurant_storage import recover, save_restaurants, write_session

    if batch.get("schemaVersion") != 1:
        raise ValueError("不支持的迁移清单版本。")
    source, target = ("after", "before") if reverse else ("before", "after")
    report = {"applied": [], "alreadyApplied": [], "conflicts": [], "manualReview": len(batch["manualReview"])}
    with write_session(root):
        recover(root)
        official, expansion = unpack_documents(root)
        records = {RESTAURANTS: official, EXPANSION: expansion["restaurants"]}
        review_paths = {filename: root / "data" / filename for filename in (PROGRESS, INTENTS)}
        review = {filename: read(path, {}) for filename, path in review_paths.items()}
        review_before = deepcopy(review)
        expansion_changed = False
        groups = reversed(batch["groups"]) if reverse else batch["groups"]
        for group in groups:
            changes = group["changes"]
            if any(filename not in records for filename in (c["file"] for c in changes)):
                raise ValueError("迁移清单包含未知数据文件。")
            for change in changes:
                if any(version(change[side]) != change[f"{side}Version"] for side in (source, target)):
                    raise ValueError("迁移清单中的记录与摘要不一致。")
            current = [version(records[c["file"]].get(c["key"])) for c in changes]
            if all(current[i] == c[f"{target}Version"] for i, c in enumerate(changes)):
                report["alreadyApplied"].append(group["bv"])
                continue
            guards = group.get("guards", []) if not reverse else []
            if (any(current[i] != c[f"{source}Version"] for i, c in enumerate(changes))
                    or any(version(records[g["file"]].get(g["key"])) != g["version"] for g in guards)):
                report["conflicts"].append(group["bv"])
                continue
            for change in changes:
                key, filename = change["key"], change["file"]
                records[filename][key] = change[target]
                if filename == EXPANSION:
                    expansion_changed = True
                    continue
                previous, updated = change[f"{source}Version"], change[f"{target}Version"]
                if review[PROGRESS].get(key, {}).get("dishVersion") == previous:
                    review[PROGRESS][key]["dishVersion"] = updated
                if review[INTENTS].get(key) == previous:
                    review[INTENTS][key] = updated
            report["applied"].append(group["bv"])
        if report["applied"]:
            extras = {EXPANSION: expansion} if expansion_changed else {}
            extras.update({filename: doc for filename, doc in review.items() if doc != review_before[filename]})
            save_restaurants(root, list(official.values()), extras)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    operations = parser.add_subparsers(dest="command", required=True)
    inspect_data = operations.add_parser("preview")
    inspect_data.add_argument("manifest", type=Path)
    inspect_data.add_argument("--bv", action="append")
    for command in ("apply", "revert"):
        change = operations.add_parser(command)
        change.add_argument("manifest", type=Path)
        change.add_argument("--report", type=Path)
    args = parser.parse_args()
    for path in (args.manifest, getattr(args, "report", None)):
        if path and path.resolve().is_relative_to((args.root / "data").resolve()):
            parser.error("请将清单和报告存放在业务数据目录之外。")
    if args.command == "preview":
        manifest = preview(args.root, set(args.bv) if args.bv else None)
        AnalysisJobManager._write(args.manifest, manifest)
        print(json.dumps({"proposed": len(manifest["groups"]), "manualReview": len(manifest["manualReview"])}))
        return 0
    result = apply_batch(args.root, read(args.manifest), reverse=args.command == "revert")
    if args.report:
        AnalysisJobManager._write(args.report, result)
    print(json.dumps(result, ensure_ascii=False))
    return 1 if result["conflicts"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
