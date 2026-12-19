"""Temporary fixtures only, no downloads, model inference, or real jobs."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from PIL import Image
from analysis_jobs import AnalysisJobManager
import server
import video_analyzer as va


class QueueTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.calls = []

        def analyze(video, *args):
            self.calls.append(video["id"])
            if video["id"] == "E":
                raise RuntimeError("fixture")
            return {"analysisComplete": video["id"] != "P"}

        self.jobs = AnalysisJobManager(self.root, analyze)
        self.addCleanup(self.jobs.executor.shutdown)
        self.ready = threading.Event()
        self.addCleanup(self.ready.set)
        self.jobs.executor.submit(self.ready.wait, 10)

    def queue(self, ids, kind="dish-backfill"):
        return self.jobs.create(kind, [{"id": vid} for vid in ids])

    def drain(self):
        self.ready.set()
        self.jobs.executor.submit(lambda: None).result(5)

    def test_overlap_across_batches_and_single(self):
        job = self.queue("AAB")
        self.assertEqual(job["total"], 2)
        self.assertEqual(self.queue("BA")["id"], job["id"])
        self.assertEqual(self.queue("B", "single-video")["id"], job["id"])
        tail = self.queue("BC")
        self.assertEqual(tail["sharedJobs"], {"B": job["id"]})
        self.assertEqual(tail["total"], 1)
        self.queue("AC")
        self.drain()
        self.assertEqual(self.calls, list("ABC"))

    def test_counts_and_retry(self):
        (self.root / "data/dish-review-progress.json").write_text('{"S":{"state":"completed"}}')
        key = self.queue("SAEP")["id"]
        self.drain()
        state = self.jobs.get(key)
        self.assertEqual(state["status"], "partial")
        self.assertEqual([state[k] for k in ("completed", "skipped", "failed", "partial", "cancelled", "remaining")],
                         [1, 1, 1, 1, 0, 0])
        self.jobs.resume(key)
        self.drain()
        self.assertEqual(self.calls, list("AEPEP"))
        skipped = self.queue("S")["id"]
        self.drain()
        state = self.jobs.get(skipped)
        self.assertEqual((state["completed"], state["skipped"]), (0, 1))
        self.assertIn("跳过 1", state["message"])

    def test_no_queued_operation_after_cancel(self):
        job = self.jobs.create_operation("manual-frames", lambda *_: self.calls.append("operation"))
        self.jobs.cancel(job["id"])
        self.drain()
        self.assertEqual(self.calls, [])
        self.assertEqual(self.jobs.get(job["id"])["status"], "cancelled")
        self.assertNotIn(job["id"], self.jobs.operations)

    def test_immediate_cancel_and_resume(self):
        key = self.queue("AB")["id"]
        state = self.jobs.cancel(key)
        self.assertEqual(state["cancelled"], 2)
        self.jobs.resume(key)
        self.drain()
        self.assertEqual(self.calls, list("AB"))
        self.assertEqual(self.jobs.get(key)["cancelled"], 0)

    def test_resume_during_active_duplicate(self):
        key = self.queue("A")["id"]
        self.jobs.cancel(key)
        other = self.queue("AB")
        self.assertEqual(self.jobs.resume(key)["sharedJobs"], {"A": other["id"]})
        self.drain()
        self.assertEqual(self.calls, list("AB"))

    def test_running_cancel_preserves_previous_result(self):
        started = threading.Event()
        def work(video, root, progress, stop):
            started.set()
            stop.wait(4)
            return {"analysisComplete": True}
        self.jobs.analyzer = work
        output = self.root / "analysis-results/A.json"
        output.parent.mkdir()
        output.write_text('{"original":true}')
        key = self.queue("AB")["id"]
        self.ready.set()
        self.assertTrue(started.wait(2))
        self.jobs.cancel(key)
        self.drain()
        self.assertEqual(json.loads(output.read_text()), {"original": True})
        self.assertEqual(self.jobs.get(key)["cancelled"], 2)

    def test_restart_resumes_only_unfinished(self):
        state = {"id": "test", "kind": "pending-videos", "status": "running", "total": 2,
                 "videos": [{"id": "A"}, {"id": "B"}], "results": [{"id": "A", "status": "completed"}]}
        self.jobs._write(self.jobs.directory / "test.json", state)
        other = AnalysisJobManager(self.root, self.jobs.analyzer)
        self.addCleanup(other.executor.shutdown)
        self.assertEqual(other.get("test")["status"], "interrupted")
        self.assertEqual(other.get("test")["remaining"], 1)
        other.resume("test")
        other.executor.shutdown()
        self.assertEqual(self.calls, ["B"])
        self.assertEqual(other.get("test")["completed"], 2)


class CacheTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_tail_even_with_original_timestamp_and_size(self):
        p = self.root / "model"
        for size in (1048576, 1048577, 1400000, 2097152):
            with self.subTest(size=size):
                p.write_bytes(b"x" * size)
                stamp = p.stat().st_mtime_ns
                original = va.file_digest(p)
                self.assertEqual(original, hashlib.sha256(p.read_bytes()).hexdigest()[:40] + ":" + str(size))
                with p.open("r+b") as f:
                    f.seek(-1, 2)
                    f.write(b"y")
                os.utime(p, ns=(stamp, stamp))
                self.assertNotEqual(original, va.file_digest(p))
        self.assertNotEqual(va.file_digest(p, 32), va.file_digest(p, 64))

    def test_retier_requires_valid_assets_and_nonzero_ocr(self):
        vid = "BV0000000001"
        work = self.root / "analysis-work" / vid
        work.mkdir(parents=True)
        media = work / "video.m4s"
        media.write_bytes(b"mock")
        frame = work / "frame.jpg"
        Image.new("RGB", (24, 24)).save(frame)
        parts = va.fingerprint_parts(self.root)
        old = dict(parts, tier="outdated")
        fp = va.analysis_fingerprint(self.root, parts)
        data = dict(analysisComplete=True, analysisVersion=va.ANALYSIS_VERSION,
                    analysisFingerprint=va.analysis_fingerprint(self.root, old), analysisFingerprintParts=old,
                    frameCoverage={"complete": True}, screenshots=[frame.relative_to(self.root).as_posix()],
                    media=dict(sha256=va.source_digest(media), bytes=4, mtimeNs=media.stat().st_mtime_ns),
                    transcript={}, dishCandidates=[], ocr=dict(inputFrames=1, processedFrames=1, status="ok"))
        def check():
            AnalysisJobManager._write(self.root / "analysis-results" / (vid + ".json"), data)
            return server.analysis_cache_info(vid, fp, parts)
        with patch.object(server, "ROOT", self.root):
            self.assertEqual(check()["refresh"]["level"], "re-tier")
            for count in (0, -1, True, None, "1"):
                data["ocr"].update(inputFrames=count, processedFrames=count)
                self.assertFalse(check()["valid"])
                self.assertFalse(va.reusable_result(data, work, data["analysisFingerprint"], va.source_digest(media)))
            data["ocr"].update(inputFrames=1, processedFrames=1)
            data["dishCandidates"] = [{"name": "missing", "image": "invalid.jpg"}]
            self.assertFalse(check()["valid"])
            data["dishCandidates"] = []
            media.unlink()
            self.assertFalse(check()["valid"])
            media.write_bytes(b"mock")
            frame.unlink()
            self.assertFalse(check()["valid"])
