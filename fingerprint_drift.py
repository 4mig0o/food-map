"""指纹漂移归因：一支缓存到底还能不能用，缺的是哪一层。

旧实现只有一个布尔结论（``analysisFingerprint`` 等不等），所以任何一次规则改动
都会把全库打成「旧版分析」——今天实测 0/181 命中，其中真正需要重跑视频的只有
一部分，其余用缓存里的 OCR/字幕/帧评分就能修好。

这里把 ``video_analyzer.fingerprint_parts`` 的 5 个分区逐项比对，取最轻的可行动作：

    fresh       五个分区全等，缓存就是当前规则产出的
    re-tier     只有 dish_tier.py 变了：行集一行不动，重算 reviewTier/tierSummary
    re-extract  只有 extract 组变了（证据/上下文/质检/图片/菜单表）：
                不重下视频、不重做 OCR，用缓存里的字幕与 OCR 行重新抽行集
    re-run      core 或 models 变了（解码/OCR/ASR/模型）：必须重新分析
    untracked   缓存早于分层指纹，且连总指纹都对不上：只能按 re-extract 起步

用法：
    python fingerprint_drift.py                     # 只读报告
    python fingerprint_drift.py --ids BV12NZZB7EAM  # 单支
"""

import argparse
import json
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from video_analyzer import (ANALYSIS_VERSION, CACHED_FINGERPRINT_PARTS,  # noqa: E402
                            analysis_fingerprint, fingerprint_parts)

# 从轻到重。结论取最重的那一档；顺序同时决定 reconcile 的执行优先级。
LEVEL_ORDER = {"fresh": 0, "re-tier": 1, "re-extract": 2, "re-run": 3, "untracked": 3}

LEVEL_ACTION = {
    "fresh": "缓存可直接用",
    "re-tier": "原地重定级（秒级，不动行集）",
    "re-extract": "用缓存证据重抽行集（分钟级，不重下视频）",
    "re-run": "需要重新分析视频（解码/OCR/语音或模型变了）",
    "untracked": "缓存早于分层指纹，只能按重抽起步",
}


def stored_parts(result: dict) -> dict:
    parts = result.get("analysisFingerprintParts")
    return parts if isinstance(parts, dict) else {}


def changed_parts(stored: dict, current: dict) -> list:
    return [name for name in CACHED_FINGERPRINT_PARTS if stored.get(name) != current.get(name)]


def classify(result: dict, current: dict) -> dict:
    """一支缓存 → 最轻的可行修复动作。"""
    stored = stored_parts(result)
    if not stored:
        # 老缓存没有分区指纹：总指纹相等就说明四个分区本来就都相等。
        if result.get("analysisFingerprint") and result.get("analysisFingerprint") == analysis_fingerprint(ROOT, current):
            return {"level": "fresh", "changed": [], "action": LEVEL_ACTION["fresh"],
                    "reason": "总指纹一致（无分区记录）"}
        return {"level": "untracked", "changed": [], "action": LEVEL_ACTION["untracked"],
                "reason": "缓存早于分层指纹，且总指纹已变"}
    changed = changed_parts(stored, current)
    if not changed:
        level = "fresh"
        reason = "五个分区全等"
    elif "core" in changed or "models" in changed:
        level = "re-run"
        reason = "变化落在 core/models：需要重新解码或重做 OCR/语音"
    elif "extract" in changed:
        level = "re-extract"
        reason = "变化落在 extract：可用缓存证据重抽行集"
    else:
        level = "re-tier"
        reason = "只有 tier 规则变了：原地重定级即可"
    if result.get("analysisVersion") != ANALYSIS_VERSION:
        level = "re-run"
        reason = "分析版本 %s ≠ 当前 %s" % (result.get("analysisVersion"), ANALYSIS_VERSION)
    return {"level": level, "changed": changed, "action": LEVEL_ACTION[level], "reason": reason}


def scan(root: Path = ROOT, ids=None) -> list:
    root = Path(root)
    current = fingerprint_parts(root)
    paths = sorted((root / "analysis-results").glob("BV*.json"))
    if ids:
        wanted = set(ids)
        paths = [path for path in paths if path.stem in wanted]
    rows = []
    for path in paths:
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as error:
            rows.append({"id": path.stem, "level": "unreadable", "changed": [],
                         "action": "文件读不了", "reason": str(error)})
            continue
        verdict = classify(data, current)
        rows.append({"id": path.stem, **verdict,
                     "tierVersion": data.get("tierVersion"),
                     "rows": len(data.get("dishCandidates") or []),
                     "picked": len(data.get("pickedDishes") or [])})
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description="指纹漂移归因")
    parser.add_argument("--ids", nargs="*", default=None)
    parser.add_argument("--report", default=None)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    rows = scan(ROOT, args.ids)
    tally = Counter(row["level"] for row in rows)
    changed = Counter(name for row in rows for name in row["changed"])
    report = {
        "generatedAt": datetime.now().isoformat(timespec="seconds"),
        "analysisVersion": ANALYSIS_VERSION,
        "currentParts": fingerprint_parts(ROOT),
        "totals": dict(tally),
        "changedParts": dict(changed),
        "rows": rows,
    }
    path = Path(args.report) if args.report else ROOT / "work" / (
        "fingerprint-drift-" + datetime.now().strftime("%Y%m%d-%H%M%S") + ".json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if args.json:
        print(json.dumps(report["totals"], ensure_ascii=False, indent=2))
    else:
        for row in rows:
            print("%-18s %-11s %-28s %s" % (row["id"], row["level"],
                                            ",".join(row["changed"]) or "-", row["reason"]))
        print("\n%d 支：%s" % (len(rows), json.dumps(dict(tally), ensure_ascii=False)))
        if changed:
            print("变化分区计数：%s" % json.dumps(dict(changed), ensure_ascii=False))
    print("报告 %s" % path)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
