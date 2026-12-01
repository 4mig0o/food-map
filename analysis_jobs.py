"""Persistent serial analysis jobs shared by the local map and browser UI."""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path


class AnalysisCancelled(Exception):
    pass


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


class AnalysisJobManager:
    def __init__(self, root: Path, analyzer, directory="analysis-jobs"):
        self.root = Path(root)
        self.analyzer = analyzer
        self.directory = self.root / "data" / directory
        self.directory.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="food-map-analysis")
        self.jobs: dict[str, dict] = {}
        self.cancel_events: dict[str, threading.Event] = {}
        self.operations = {}
        for path in self.directory.glob("*.json"):
            try:
                job = json.loads(path.read_text(encoding="utf-8-sig"))
            except (OSError, json.JSONDecodeError):
                continue
            job_id = str(job.get("id", ""))
            if not job_id:
                continue
            if job.get("status") in {"queued", "running", "cancelling"}:
                job["status"] = "interrupted"
                job["stage"] = "interrupted"
                job["message"] = "服务上次关闭时分析未完成；可继续，已完成视频会跳过。"
                job["updatedAt"] = timestamp()
                self._write(path, job)
            self.jobs[job_id] = job

    @staticmethod
    def _write(path: Path, value: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        try:
            with temporary.open("w", encoding="utf-8", newline="\n") as handle:
                handle.write(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
                handle.flush()
                os.fsync(handle.fileno())
            for attempt in range(6):
                try:
                    os.replace(temporary, path)
                    break
                except PermissionError:
                    if attempt == 5:
                        raise
                    time.sleep(min(0.05 * (2 ** attempt), 0.5))
        finally:
            temporary.unlink(missing_ok=True)

    def _save(self, job: dict) -> None:
        job["updatedAt"] = timestamp()
        self._write(self.directory / f"{job['id']}.json", job)

    def _update(self, job_id: str, **updates) -> dict:
        with self.lock:
            job = self.jobs[job_id]
            job.update(updates)
            self._save(job)
            return dict(job)

    def create(self, kind: str, videos: list[dict]) -> dict:
        job_id = uuid.uuid4().hex
        job = {
            "id": job_id,
            "kind": kind,
            "status": "queued",
            "stage": "queued",
            "message": "已加入本机串行分析队列。",
            "createdAt": timestamp(),
            "updatedAt": timestamp(),
            "total": len(videos),
            "completed": 0,
            "current": None,
            "videos": videos,
            "results": [],
        }
        event = threading.Event()
        requested = {v["id"] for v in videos}
        with self.lock:
            for active in self.jobs.values():
                if active.get("status") not in {"queued", "running"} or active.get("operation"):
                    continue
                active_ids = {v["id"] for v in active.get("videos", [])}
                if active.get("kind") == kind and requested == active_ids:
                    return dict(active)
                finished = {r["id"] for r in active.get("results", [])}
                if kind == "single-video" and requested and requested <= active_ids - finished:
                    return dict(active)
            self.jobs[job_id] = job
            self.cancel_events[job_id] = event
            self._save(job)
        self.executor.submit(self._run, job_id, event)
        return dict(job)

    def create_operation(self, kind: str, operation) -> dict:
        job_id = uuid.uuid4().hex
        job = {
            "id": job_id, "kind": kind, "operation": True,
            "status": "queued", "stage": "queued", "message": "已加入本机任务队列。",
            "createdAt": timestamp(), "updatedAt": timestamp(), "total": 1,
            "completed": 0, "current": {"id": kind, "title": kind}, "results": [],
        }
        event = threading.Event()
        with self.lock:
            self.jobs[job_id] = job
            self.cancel_events[job_id] = event
            self._save(job)
            self.operations[job_id] = operation
        self.executor.submit(self._run_operation, job_id, event)
        return dict(job)

    def _run_operation(self, job_id: str, event: threading.Event) -> None:
        self._update(job_id, status="running", stage="starting", message="正在准备本机资源。")

        def progress(stage: str, message: str = "", **details) -> None:
            if event.is_set():
                raise AnalysisCancelled("任务已取消。")
            self._update(job_id, stage=stage, message=message or stage, **details)

        try:
            result = self.operations[job_id](progress, event)
            summary = {"id": job_id, "status": "completed", "error": "", "result": result}
        except AnalysisCancelled as exc:
            summary = {"id": job_id, "status": "cancelled", "error": str(exc)}
        except Exception as exc:
            summary = {"id": job_id, "status": "failed", "error": str(exc)[:1000]}
        with self.lock:
            job = self.jobs[job_id]
            job["results"] = [summary]
            job["completed"] = 1 if summary["status"] == "completed" else 0
            if summary["status"] == "completed":
                job.update(status="completed", stage="complete", message=summary.get("result", {}).get("message", "本机资源已准备完成。") if isinstance(summary.get("result"), dict) else "本机资源已准备完成。")
            elif summary["status"] == "cancelled":
                job.update(status="cancelled", stage="cancelled", message=summary["error"])
            else:
                job.update(status="failed", stage="failed", message=summary["error"])
            self._save(job)
            self.operations.pop(job_id, None)

    def _run(self, job_id: str, event: threading.Event) -> None:
        job = self._update(job_id, status="running", stage="starting", message="正在准备本地分析环境。")
        already_done = {row.get("id") for row in job.get("results", []) if row.get("status") == "completed"}
        for video in job.get("videos", []):
            video_id = str(video.get("id", ""))
            from review_progress import completed
            if completed(self.root, video_id):
                with self.lock:
                    current = self.jobs[job_id]
                    current["results"] = [row for row in current.get("results", []) if row.get("id") != video_id] + [{"id": video_id, "status": "completed", "skipped": "review-completed"}]
                    self._save(current)
                continue
            if video_id in already_done:
                continue
            if event.is_set():
                break
            self._update(job_id, current={"id": video_id, "title": video.get("title", "")}, stage="metadata", message=f"正在读取 {video.get('title') or video_id}")

            def progress(stage: str, message: str = "") -> None:
                if event.is_set():
                    raise AnalysisCancelled("已按要求停止；当前已完成阶段已保留。")
                self._update(job_id, stage=stage, message=message or f"{video_id}：{stage}")

            try:
                result = self.analyzer(video, self.root, progress, event)
                output = self.root / "analysis-results" / f"{video_id}.json"
                previous = None
                if output.is_file():
                    try:
                        previous = json.loads(output.read_text(encoding="utf-8-sig"))
                    except (ValueError, UnicodeError):
                        previous = None
                complete_draft = isinstance(previous, dict) and previous.get("analysisComplete")
                if previous != result and (result.get("analysisComplete") or not complete_draft):
                    if output.is_file() and (complete_draft or not isinstance(previous, dict)):
                        from restaurant_storage import backup_file
                        backup_file(self.root, output)
                    self._write(output, result)
                status = "completed" if result.get("analysisComplete") else "partial"
                summary = {
                    "id": video_id,
                    "title": (result.get("video") or {}).get("title") or video.get("title", ""),
                    "status": status,
                    "transcript": (result.get("transcript") or {}).get("status", "unknown"),
                    "dishes": len(result.get("dishCandidates", [])),
                    "stores": len(result.get("storeCandidates", [])),
                    "error": "",
                    "warnings": result.get("warnings", [])[:4],
                    "analysisLevel": result.get("analysisLevel", ""),
                }
            except AnalysisCancelled as exc:
                self._update(job_id, stage="cancelling", message=str(exc))
                break
            except Exception as exc:
                summary = {"id": video_id, "title": video.get("title", ""), "status": "failed", "transcript": "failed", "dishes": 0, "stores": 0, "error": str(exc)[:1000]}
            with self.lock:
                current = self.jobs[job_id]
                current["results"] = [row for row in current.get("results", []) if row.get("id") != video_id] + [summary]
                current["completed"] = len([row for row in current["results"] if row.get("status") == "completed"])
                current["stage"] = "next-video"
                current["message"] = f"已完成 {len(current['results'])}/{current['total']} 条；未完成结果可重试。"
                self._save(current)

        with self.lock:
            current = self.jobs[job_id]
            if event.is_set():
                current.update(status="cancelled", stage="cancelled", message="已停止；之前完成的视频和当前已保存的媒体仍保留。")
            elif len(current["results"]) >= current["total"] and all(row["status"] == "completed" for row in current["results"]):
                current.update(status="completed", stage="complete", message=f"{current['total']} 条视频均已完成分析。")
            elif len(current["results"]) >= current["total"]:
                failures = [f"{row.get('title') or row.get('id')}: {row.get('error')}" for row in current["results"] if row.get("status") != "completed" and row.get("error")]
                detail = "；".join(failures[:3])
                message = "队列已处理完；部分视频只完成画面分析，可先核对候选。缺失字幕或媒体的步骤仍可重试。"
                if detail:
                    message += f" 具体原因：{detail}"
                current.update(status="partial", stage="complete", message=message[:1800])
            else:
                current.update(status="interrupted", stage="interrupted", message="任务已保留，可继续处理未完成视频。")
            self._save(current)

    def get(self, job_id: str) -> dict | None:
        with self.lock:
            job = self.jobs.get(job_id)
            return dict(job) if job else None

    def recent(self) -> list[dict]:
        with self.lock:
            values = sorted(self.jobs.values(), key=lambda item: item.get("createdAt", ""), reverse=True)[:20]
            return [{key: value for key, value in job.items() if key != "videos"} for job in values]

    def active_for_video(self, video_id: str) -> dict | None:
        with self.lock:
            for job in self.jobs.values():
                if job.get("status") not in {"queued", "running", "cancelling"}:
                    continue
                current = (job.get("current") or {}).get("id")
                queued = any(video.get("id") == video_id for video in job.get("videos", []))
                if current == video_id or queued:
                    return {key: value for key, value in job.items() if key != "videos"}
        return None

    def cancel(self, job_id: str) -> dict | None:
        with self.lock:
            job = self.jobs.get(job_id)
            if not job:
                return None
            if job.get("status") not in {"queued", "running"}:
                return dict(job)
            self.cancel_events.setdefault(job_id, threading.Event()).set()
            job["status"] = "cancelling"
            job["stage"] = "cancelling"
            job["message"] = "正在结束当前步骤并保留已有进度。"
            self._save(job)
            return dict(job)

    def resume(self, job_id: str) -> dict | None:
        with self.lock:
            job = self.jobs.get(job_id)
            if not job or job.get("operation") or job.get("status") not in {"interrupted", "cancelled", "partial"}:
                return None
            finished = {row.get("id") for row in job.get("results", []) if row.get("status") == "completed"}
            job["status"] = "queued"
            job["stage"] = "queued"
            job["message"] = "继续处理未完成视频；成功结果将复用。"
            self._save(job)
            event = threading.Event()
            self.cancel_events[job_id] = event
        self.executor.submit(self._run, job_id, event)
        return self.get(job_id)
