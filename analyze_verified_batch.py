"""批量生成已核验单店视频的语音、烧录字幕关键帧候选。

分析结果只进入 analysis-results/，不会自动写入正式菜品；正式发布仍由
rebuild_verified_data.py 和人工核验控制。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import video_analyzer  # noqa: E402


def main() -> None:
    restaurants = json.loads((ROOT / "data" / "restaurants.json").read_text(encoding="utf-8"))
    rebuild_ns = {"__file__": str(ROOT / "rebuild_verified_data.py"), "__name__": "batch"}
    exec((ROOT / "rebuild_verified_data.py").read_text(encoding="utf-8"), rebuild_ns)
    focus_ids = set(rebuild_ns["FOCUS_DISHES"])
    rows = [item for item in restaurants if item.get("sourceVideoId") not in focus_ids]
    total = len(rows)
    for index, item in enumerate(rows, start=1):
        video_id = item["sourceVideoId"]
        video = {
            "id": video_id,
            "title": "",
            "cover": "",
            "url": item.get("videoUrl") or f"https://www.bilibili.com/video/{video_id}/",
        }
        try:
            result = video_analyzer.analyze_video(video, ROOT)
            # 用正式数据中的标题/封面作为兜底，避免 API 页面元数据偶发缺失。
            result.setdefault("video", {})["title"] = result.get("video", {}).get("title") or item.get("name", "")
            result["video"]["cover"] = result.get("video", {}).get("cover") or item.get("coverImage", "")
            target = ROOT / "analysis-results" / f"{video_id}.json"
            target.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            transcript = result.get("transcript", {})
            print(json.dumps({
                "index": index,
                "total": total,
                "id": video_id,
                "status": transcript.get("status"),
                "engine": transcript.get("engine"),
                "text": len(transcript.get("text", "")),
                "screenshots": len(result.get("screenshots", [])),
                "candidates": len(result.get("dishCandidates", [])),
                "warnings": result.get("warnings", []),
            }, ensure_ascii=False), flush=True)
        except Exception as exc:  # keep the batch moving; failed IDs remain auditable
            print(json.dumps({"index": index, "total": total, "id": video_id, "error": str(exc)}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
