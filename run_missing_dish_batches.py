"""Continue missing-dish analyses through the running local service."""
import json
import argparse
import time
from pathlib import Path
from urllib.request import Request, urlopen
from analysis_jobs import AnalysisJobManager

ROOT = Path(__file__).resolve().parent
BASE = "http://127.0.0.1:4174"
REPORT = ROOT / "work" / "missing-dish-batch-progress.json"
STOP = ROOT / "work" / "stop-missing-dish-batches"
USER_PAUSE = ROOT / "work" / "dish-analysis-user-pause.json"


def request(path, body=None):
    data = None if body is None else json.dumps(body).encode()
    with urlopen(Request(BASE + path, data=data, headers={"Content-Type": "application/json"}), timeout=120) as response:
        return json.load(response)


def select_targets(report, previous, retry_ids=()):
    retry_ids = set(retry_ids)
    deferred = {r["id"]: r for r in [*previous.get("deferred", []), *previous.get("results", [])]
                if r.get("id") and r.get("status") in ("partial", "failed") and r["id"] not in retry_ids}
    targets = [r for r in report["restaurants"] if r.get("reviewState") != "completed" and not r.get("analysisValid") and r.get("status") != "analyzing"]
    eligible_ids = {r["id"] for r in targets}
    deferred = {vid: row for vid, row in deferred.items() if vid in eligible_ids}
    targets = [r for r in targets if r["id"] not in deferred]
    targets.sort(key=lambda row: row["id"] not in retry_ids)
    return targets, deferred


def main(retry_ids=()):
    # A restart/retry must never silently clear an explicit human pause.
    if STOP.exists() or USER_PAUSE.exists():
        print("用户已暂停扩批；本次不创建任务，也不改写已有进度。", flush=True)
        return
    previous = json.loads(REPORT.read_text(encoding="utf-8")) if REPORT.exists() else {}
    report = request("/api/dishes/backfill")
    targets, deferred = select_targets(report, previous, retry_ids)
    state = {"total": len(targets), "status": "running", "results": [], "current": None,
             "deferred": list(deferred.values())}
    def save():
        AnalysisJobManager._write(REPORT, state)
    save()
    try:
        for offset in range(0, len(targets), 3):
            batch = []
            for row in targets[offset:offset+3]:
                if STOP.exists():
                    state["status"] = "stopped"
                    save()
                    return
                video = {"id": row["id"], "title": row["title"], "url": row["videoUrl"], "cover": row.get("cover", "")}
                job = request("/api/analyze", {"video": video})["job"]
                state["current"] = {"name": row["name"], "id": row["id"], "jobId": job["id"]}
                save()
                while True:
                    job = request("/api/analysis-jobs/" + job["id"])
                    state["current"].update(stage=job.get("stage"), message=job.get("message"))
                    save()
                    if job["status"] not in ("queued", "running", "cancelling"):
                        break
                    if STOP.exists():
                        request("/api/analysis-jobs/" + job["id"] + "/cancel", {})
                    time.sleep(10)
                path = ROOT / "analysis-results" / (row["id"] + ".json")
                result = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
                candidates = result.get("dishCandidates", [])
                ordinary = [c for c in candidates if c.get("reviewTier") != "clue" and not c.get("contextUncertain")]
                images = [im for c in candidates for im in c.get("imageCandidates", []) if isinstance(im, dict) and im.get("image")]
                item = {"id": row["id"], "name": row["name"], "jobId": job["id"], "status": job["status"],
                        "candidates": len(ordinary), "names": [c["name"] for c in ordinary],
                        "clues": sum(c.get("reviewTier") == "clue" and not c.get("contextUncertain") for c in candidates),
                        "uncertain": sum(bool(c.get("contextUncertain")) for c in candidates),
                        "excludedContext": sum(any(s in r.get("reason", "") for s in ("menu", "comparison", "signage")) for r in result.get("filteredMentions", [])),
                        "imageCount": len(images), "missingImages": sum(not (ROOT / im["image"]).is_file() for im in images),
                        "ocrFrames": result.get("ocr", {}).get("processedFrames", 0),
                        "complete": result.get("analysisComplete", False)}
                state["results"].append(item)
                batch.append(item)
                save()
                request("/api/dishes/backfill")
                if any(word in json.dumps(job, ensure_ascii=False) for word in ("风控", "rate-limited", "-412", "http-429", "412 Client Error", "429 Client Error", "HTTP 412", "HTTP 429", "Precondition Failed")):
                    state["status"] = "paused-risk-control"
                    save()
                    return
            if not any(item["candidates"] and item["ocrFrames"] and item["complete"] for item in batch):
                state["status"] = "paused-empty-batch"
                save()
                return
            if any(item["missingImages"] for item in batch):
                state["status"] = "paused-missing-images"
                save()
                return
            if any(item.get("uncertain", 0) > item["candidates"] + item.get("clues", 0) for item in batch):
                state["status"] = "paused-context-review"
                save()
                return
        state.update(status="completed-with-deferred" if deferred else "completed", current=None)
    except Exception as error:
        state.update(status="failed", error=type(error).__name__)
    save()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument('--retry-video', action='append', default=[], help='Explicitly retry this failed video before other pending stores')
    args = parser.parse_args()
    main(args.retry_video)
