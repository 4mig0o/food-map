"""Refresh the address-expansion delivery files from the live catalog."""
import argparse
import csv
from datetime import datetime
import json
from pathlib import Path
from urllib.request import urlopen

import store_expansion as catalog
from analysis_jobs import AnalysisJobManager
from migrate_historical_map import read, version

ROOT = Path(__file__).resolve().parent
PROTECTION_PATH = Path("data/store-expansion-protected-records.json")


def protected_records(root):
    """Protect completed dish lists and manually verified review records by BV."""
    restaurants = read(root / "data/restaurants.json")
    dishes = {row["sourceVideoId"]: row.get("dishes", []) for row in restaurants}
    progress = read(root / "data/dish-review-progress.json")
    reviews = read(root / "data/store-overall-reviews.json")["records"]
    return {
        "schemaVersion": 1,
        "completedDishes": {
            bv: version(dishes[bv]) for bv, row in progress.items()
            if bv in dishes and row.get("state") == "completed"
        },
        "verifiedReviews": {
            bv: version(row) for bv, row in reviews.items() if row.get("status") == "verified"
        },
    }


def check_protection(baseline, current):
    if baseline.get("schemaVersion") != 1:
        raise ValueError("请使用记录级保护基线。")
    return [
        f"{section}:{bv}" for section in ("completedDishes", "verifiedReviews")
        for bv, digest in sorted(baseline[section].items())
        if current[section].get(bv) != digest
    ]


def csv_file(output, name, fields, rows):
    with (output / name).open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: "'" + v if isinstance(v, str) and v.startswith(("=", "+", "-", "@")) else v
                             for k, v in row.items()})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("port", type=int, nargs="?", default=4174)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--protection", type=Path)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--capture-protection", action="store_true")
    args = parser.parse_args()
    root = args.root.resolve()
    output = args.output or root / "work/store-expansion"
    protection_path = args.protection or root / PROTECTION_PATH
    current = protected_records(root)
    if args.capture_protection:
        if protection_path.exists():
            parser.error("保护基线已存在。若要为有意修改生成新基线，请指定新的 --protection 路径。")
        AnalysisJobManager._write(protection_path, current)
        return 0
    if not protection_path.is_file():
        parser.error("保护基线缺失，请先审阅数据后运行 --capture-protection。")
    baseline = read(protection_path)
    changed = check_protection(baseline, current)
    protected_count = len(baseline["completedDishes"]) + len(baseline["verifiedReviews"])
    output.mkdir(parents=True, exist_ok=True)
    snapshot = catalog.snapshot(root)
    if not args.offline:
        try:
            with urlopen(f"http://127.0.0.1:{args.port}/api/store-expansion", timeout=4) as response:
                snapshot = json.load(response)
        except (OSError, ValueError):
            pass
    videos, stores, counts = snapshot["videos"], snapshot["restaurants"], snapshot["counts"]
    export_rows = []
    for row in videos:
        status = row["status"]
        reason = {"located": "已对应到独立图层商户", "existing": "已对应到原地图商户"}.get(status, row.get("reason", ""))
        export_rows.append({"视频": row.get("title"), "BV": row["id"], "城市线索": row.get("city", ""),
                            "状态": row["label"], "原因": reason, "视频链接": row["url"],
                            "关联点位": " ".join(row.get("storeIds", [])), "旧排除依据": row.get("legacyExclusion", ""),
                            "查证时间": row.get("checkedAt", ""), "已做步骤": " ".join(row.get("finishedPhases", []))})
    video_columns = ["视频", "BV", "城市线索", "状态", "原因", "视频链接", "关联点位", "旧排除依据", "查证时间", "已做步骤"]
    csv_file(output, "逐视频覆盖.csv", video_columns, export_rows)
    csv_file(output, "待查视频.csv", video_columns, [r for r in export_rows if r["状态"] in
                                         {catalog.LABELS[k] for k in ("pending", "multi", "conflict", "unavailable", "failed")}])
    address_rows = []
    for row in stores:
        for link in row["videos"]:
            address_rows.append({"门店": row["name"], "地区": row["province"], "城市": row["city"], "地址": row["address"],
                                 "状态": row["status"], "店址时期": row["locationStatus"],
                                 "精度": row["coordinates"]["precision"], "原经度": row["coordinates"]["longitude"],
                                 "原纬度": row["coordinates"]["latitude"], "原坐标系": row["coordinates"]["system"],
                                 "地址来源": row["addressEvidence"]["url"], "地址依据": row["addressEvidence"]["excerpt"],
                                 "坐标来源": row["coordinates"]["url"], "视频": link["identity"]["url"],
                                 "视频对应依据": link["identity"]["excerpt"], "核实时间": row["updatedAt"]})
    csv_file(output, "逐门店地址.csv", ["门店", "地区", "城市", "地址", "状态", "店址时期", "精度", "原经度", "原纬度",
                              "原坐标系", "地址来源", "地址依据", "坐标来源", "视频", "视频对应依据", "核实时间"], address_rows)
    live = snapshot["inventory"]
    job = snapshot.get("job")
    time = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %z")
    messages = [
        "# 探店地图地址扩充报告", "", f"统计时间 {time}。", "",
        f"- 投稿分页已确认 {live.get('liveUnique', 0)}/{live.get('reportedTotal', '未取得')} 条。去重后工作清单 {counts['videos']} 条。",
        f"- 原地图 {counts['original']} 家，新增已入图 {counts['newStores']} 家，关联 {counts['linkedVideos']} 条投稿，重复访店关联 {counts['repeatVisits']} 条，关联多家新增门店的视频 {counts['multiLinked']} 条。",
        f"- 累计标题初筛 {counts['titleChecked']} 条，简介、评论及必要字幕复查完成 {counts['cluesChecked']} 条。",
        f"- 仍待查 {counts['unresolved']} 条。其中地址待核 {counts['pending']}，多店待拆分 {counts['multi']}，冲突 {counts['conflict']}，不可访问 {counts['unavailable']}，失败 {counts['failed']}。",
        f"- 非探店 {counts['excluded']} 条。", "",
        f"保护基线 {protected_count} 条人工记录，{len(changed)} 条缺失或内容变化。", "",
    ]
    if changed:
        messages.extend([*(f"- {name}" for name in changed), ""])
    provider = snapshot.get("addressProvider") or {}
    if provider.get("status") == "blocked":
        messages.extend([f"地图来源状态 {provider['message']}。继续使用已存的地图结果及独立商户资料。", ""])
    if job:
        messages.extend([f"本机任务 {job['id']} 当时状态 {job['status']}，{job.get('stage', '')} · {job.get('message', '')}。", ""])
    messages.extend(["## 已定位门店", ""])
    for row in stores:
        if row["status"] != "located":
            continue
        precision = "门店点位" if row["coordinates"]["precision"] == "shop" else "建筑位置"
        messages.append(f"- {row['name']} · {row['address']} · [{precision}]({row['coordinates']['url']}) · [商户地址]({row['addressEvidence']['url']})")
    messages.extend(["", "## 明细", "", "- 逐视频覆盖.csv", "- 待查视频.csv", "- 逐门店地址.csv", "- pilot-review.json", "",
                     "投稿盘点完成后仍需逐店查证。评论推荐、模糊店招和未定位分店继续保留待查。"])
    (output / "地址扩充报告.md").write_text("\n".join(messages) + "\n", encoding="utf-8")
    AnalysisJobManager._write(output / "report-status.json", {"generatedAt": time, "counts": counts, "job": job,
                                                           "protectedRecords": protected_count, "changed": changed})
    print("\n".join(messages[0:10]))
    return 1 if changed else 0


if __name__ == "__main__":
    raise SystemExit(main())
