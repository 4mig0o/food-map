"""Use the cached Whisper base model to improve already downloaded Bilibili videos.

The first pass may have been created with Whisper tiny.  This script does not
download anything: it reuses ``analysis-work/*/audio.wav`` and updates the
corresponding analysis JSON with a better transcript and timestamps.  The
existing ``reclassify_results.py`` then turns those timestamps into dish,
price, store and location candidates.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parent
PROMPT = (
    "这是中文美食探店视频。请准确识别店名、街道、市场、菜名和价格。"
    "常见菜名包括酒焖鸡、炒鸡、烧鹅、烧肉、猪杂、生料粉、包子、煎包、"
    "鲜肉包、炒饭、鸡饭、海南鸡饭、牛肉、羊肉、豆腐、豆腐脑、油条、"
    "肠粉、米线、面条、甏肉干饭、夹饼、卷煎。"
)


def transcribe(model, audio: Path) -> tuple[str, list[dict]]:
    segments, _ = model.transcribe(
        str(audio),
        language="zh",
        vad_filter=True,
        beam_size=3,
        condition_on_previous_text=False,
        initial_prompt=PROMPT,
    )
    collected = list(segments)
    timed = [
        {
            "start": round(float(item.start), 3),
            "end": round(float(item.end), 3),
            "text": item.text.strip(),
        }
        for item in collected
        if item.text and item.text.strip()
    ]
    return "\n".join(item["text"] for item in timed), timed


def run(force: bool = False, limit: int | None = None, ids: set[str] | None = None) -> None:
    try:
        from faster_whisper import WhisperModel
    except ImportError as exc:  # pragma: no cover - depends on local optional media setup
        raise SystemExit(f"需要先安装 faster-whisper：{exc}") from exc

    model_path = ROOT / "analysis-work" / "whisper-base"
    if not (model_path / "model.bin").exists():
        raise SystemExit(f"找不到缓存模型：{model_path}")
    model = WhisperModel(str(model_path), device="cpu", compute_type="int8")

    result_paths = sorted((ROOT / "analysis-results").glob("*.json"))
    if ids:
        result_paths = [path for path in result_paths if path.stem in ids]
    if limit is not None:
        result_paths = result_paths[: max(0, limit)]
    done = 0
    skipped = 0
    for result_path in result_paths:
        try:
            result = json.loads(result_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            skipped += 1
            continue
        video = result.get("video") or {}
        video_id = str(video.get("id") or result_path.stem)
        workdir = ROOT / "analysis-work" / video_id
        audio = workdir / "audio.wav"
        if not audio.exists():
            print(f"SKIP {video_id}: 没有缓存音频", flush=True)
            skipped += 1
            continue
        cached = workdir / "transcript-base.txt"
        cached_timed = workdir / "transcript-base-timed.json"
        if cached.exists() and cached.read_text(encoding="utf-8", errors="ignore").strip() and cached_timed.exists() and not force:
            text = cached.read_text(encoding="utf-8", errors="ignore").strip()
            try:
                timed = json.loads(cached_timed.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                timed = []
            print(f"CACHED {video_id}", flush=True)
        else:
            print(f"TRANSCRIBE {video_id}", flush=True)
            try:
                text, timed = transcribe(model, audio)
            except Exception as exc:  # keep the batch moving when one file is malformed
                print(f"SKIP {video_id}: {exc}", flush=True)
                skipped += 1
                continue
            cached.write_text(text + "\n", encoding="utf-8")
            cached_timed.write_text(json.dumps(timed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

        if not text:
            skipped += 1
            continue
        result.setdefault("transcript", {})
        result["transcript"].update(
            {
                "status": "media-analyzed",
                "engine": "whisper-base-zh-upgraded",
                "text": text,
                "segments": timed,
                "reason": "已使用缓存 Whisper base 转写，并按时间戳重新筛选候选；仍需人工核对。",
            }
        )
        result["analysisVersion"] = "2026-08-21-v21-dish-evidence-base"
        result_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        # Keep the per-video cache in sync so later reclassification can reuse
        # the upgraded transcript without reverting to the tiny-model result.
        work_result = workdir / "result.json"
        if work_result.exists():
            try:
                original = json.loads(work_result.read_text(encoding="utf-8"))
                original.setdefault("transcript", {}).update(
                    {"engine": "whisper-base-zh-upgraded", "text": text, "segments": timed}
                )
                work_result.write_text(json.dumps(original, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            except (OSError, json.JSONDecodeError):
                pass
        done += 1
        print(f"DONE {video_id}: {len(timed)} segments", flush=True)
    print(json.dumps({"updated": done, "skipped": skipped}, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--force", action="store_true", help="重做已有 base 转写")
    parser.add_argument("--limit", type=int, default=None, help="只处理前 N 条，便于先试跑")
    parser.add_argument("--id", dest="ids", action="append", help="只重做指定 BV 号，可重复指定")
    args = parser.parse_args()
    run(force=args.force, limit=args.limit, ids=set(args.ids or []))
