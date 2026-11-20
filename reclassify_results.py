"""在不重新下载视频的情况下，用最新版筛选规则重算已有分析结果。"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from video_analyzer import ANALYSIS_VERSION, candidates_from_text, review_candidates, store_candidates, address_candidates, title_fields, title_store_candidate, ffmpeg_path


ROOT = Path(__file__).resolve().parent


def _refresh_exact_dish_frames(video_id: str, candidates: list[dict]) -> None:
    """Create a frame at the evidence timestamp when only a coarse 45s frame exists."""
    executable = ffmpeg_path()
    workdir = ROOT / "analysis-work" / video_id
    source = workdir / "video.m4s"
    if not executable or not source.exists():
        return
    target_dir = workdir / "candidate-frames"
    target_dir.mkdir(exist_ok=True)
    for index, item in enumerate(candidates, start=1):
        stamp = item.get("sourceTime")
        image = str(item.get("image") or "")
        if stamp is None or "/candidate-frames/" in image.replace("\\", "/"):
            continue
        target = target_dir / f"dish-auto-{index:02d}-{int(float(stamp))}.jpg"
        if not target.exists():
            try:
                subprocess.run(
                    [executable, "-y", "-ss", str(max(0, float(stamp))), "-i", str(source), "-frames:v", "1", "-vf", "scale=640:-2", str(target)],
                    capture_output=True,
                    timeout=120,
                )
            except (OSError, subprocess.SubprocessError, ValueError):
                continue
        if target.exists():
            item["image"] = str(target.relative_to(ROOT)).replace("\\", "/")


def run() -> None:
    for path in sorted((ROOT / "analysis-results").glob("*.json")):
        try:
            result = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        transcript = result.get("transcript") or {}
        text = transcript.get("text", "")
        segments = transcript.get("segments", [])
        # 弹幕与探店事实无关，且经常包含观众自己的消费、推荐和玩笑。
        # 重算时明确传入空列表，避免旧缓存中的弹幕再次进入候选。
        comments: list[dict] = []
        original_path = ROOT / "analysis-work" / (result.get("video") or {}).get("id", path.stem) / "result.json"
        try:
            original = json.loads(original_path.read_text(encoding="utf-8")) if original_path.exists() else {}
        except (OSError, json.JSONDecodeError):
            original = {}
        old_dish_by_name = {item.get("name"): item for item in (original.get("dishCandidates") or result.get("dishCandidates", [])) if item.get("name")}
        candidates = candidates_from_text(text, comments, result.get("screenshots", []), segments)
        for item in candidates:
            old = old_dish_by_name.get(item.get("name"))
            if old:
                if old.get("image"):
                    item["image"] = old["image"]
                if item.get("sourceTime") is None and old.get("sourceTime") is not None:
                    item["sourceTime"] = old.get("sourceTime")
        _refresh_exact_dish_frames((result.get("video") or {}).get("id", path.stem), candidates)
        result["analysisVersion"] = ANALYSIS_VERSION
        result["dishCandidates"] = candidates
        original_stores = original.get("storeCandidates") or result.get("storeCandidates", [])
        original_locations = original.get("locationCandidates") or result.get("locationCandidates", [])
        old_store_by_name = {item.get("name"): item for item in original_stores if item.get("name")}
        refreshed_stores = store_candidates(text, comments, segments)
        title = (result.get("video") or {}).get("title", "")
        title_candidate = title_store_candidate(title, title_fields(title))
        if title_candidate:
            # 弹幕里可能也提到同名店铺；标题证据优先，替换低置信度重复项。
            refreshed_stores = [item for item in refreshed_stores if item.get("name") != title_candidate.get("name")]
            refreshed_stores.insert(0, title_candidate)
        for item in refreshed_stores:
            old = old_store_by_name.get(item.get("name"))
            if old and item.get("source") != "title" and item.get("sourceTime") is None and old.get("sourceTime") is not None:
                item["sourceTime"] = old.get("sourceTime")
            if old and not item.get("image") and old.get("image"):
                item["image"] = old.get("image")
        result["storeCandidates"] = refreshed_stores
        old_locations = {item.get("name"): item for item in original_locations if item.get("name")}
        refreshed_locations = address_candidates(text, comments, segments)
        for item in refreshed_locations:
            old = old_locations.get(item.get("name"))
            if old and item.get("sourceTime") is None and old.get("sourceTime") is not None:
                item["sourceTime"] = old.get("sourceTime")
        result["locationCandidates"] = refreshed_locations
        result["reviewCandidates"] = review_candidates(text, comments, segments)
        result["danmaku"] = {"text": "", "comments": [], "ignored": True, "reason": "本项目不使用弹幕作为店铺、菜品或评价证据。"}
        result.setdefault("transcript", {})["reason"] = "已按视频标题、语音转写和烧录字幕筛选；弹幕已完全忽略，菜品仍需重点核对上菜/品尝画面。"
        path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    run()
