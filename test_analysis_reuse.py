"""Cache and single-flight regressions. Only temporary media and task roots are used."""
import concurrent.futures
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from PIL import Image
import video_analyzer as analyzer
from analysis_jobs import AnalysisJobManager


class CacheAndJobTests(unittest.TestCase):
    def test_changed_media_or_damaged_frame_cannot_shortcut_decode(self):
        vid = "BV1S8Jk6HE83"
        video = {"id": vid, "url": "", "title": "fixture"}
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            work = root / "analysis-work" / vid
            work.mkdir(parents=True)
            media = work / "video.m4s"
            frame = work / "frame.jpg"
            media.write_bytes(b"source-a")
            stamp = media.stat().st_mtime_ns
            Image.new("RGB", (12, 12)).save(frame)
            saved = {"analysisVersion": analyzer.ANALYSIS_VERSION, "analysisFingerprint": analyzer.analysis_fingerprint(root),
                     "analysisComplete": True, "video": video, "frameCoverage": {"complete": True},
                     "media": {"sha256": analyzer.source_digest(media)}, "screenshots": [frame.relative_to(root).as_posix()],
                     "ocr": {"status": "ok", "inputFrames": 1, "processedFrames": 1}, "subtitle": {"status": "ok"}}
            AnalysisJobManager._write(work / "result.json", saved)
            with patch.object(analyzer, "get_cookie", return_value=""), patch.object(analyzer, "run_media", side_effect=ValueError("decoding required")):
                self.assertEqual(analyzer.analyze_video(video, root), saved)
                media.write_bytes(b"source-b")
                os.utime(media, ns=(stamp,stamp))
                with self.assertRaisesRegex(ValueError, "decoding required"):
                    analyzer.analyze_video(video, root)
                media.write_bytes(b"source-a")
                frame.write_bytes(b"damaged")
                with self.assertRaisesRegex(ValueError, "decoding required"):
                    analyzer.analyze_video(video, root)
                frame.unlink()
                with self.assertRaisesRegex(ValueError, "decoding required"):
                    analyzer.analyze_video(video, root)
                media.unlink()
                self.assertFalse(analyzer.analyze_video(video, root)["analysisComplete"])

    def test_concurrent_submission_and_retry_preserve_review(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            vid = "BV1S8Jk6HE83"
            release = threading.Event()
            calls = []
            def analyze(video, *_):
                calls.append(video["id"])
                release.wait(5)
                return {"analysisComplete":len(calls)==1,"dishCandidates":[{"name":"fixture"}]}
            manager = AnalysisJobManager(root, analyze)
            video = {"id":vid,"title":"fixture"}
            try:
                with concurrent.futures.ThreadPoolExecutor(2) as clients:
                    jobs = list(clients.map(lambda _: manager.create("single-video", [video]), (1,2)))
                self.assertEqual(jobs[0]["id"], jobs[1]["id"])
                release.set()
                manager.executor.submit(lambda:None).result(timeout=5)
                result = root / "analysis-results" / f"{vid}.json"
                before = result.read_bytes()
                retry = manager.create("single-video", [dict(video,forceAnalysis=True)])
                manager.executor.submit(lambda:None).result(timeout=5)
                self.assertNotEqual(retry["id"],jobs[0]["id"])
                self.assertEqual(manager.get(retry["id"])["status"],"partial")
                self.assertEqual(calls,[vid,vid])
                self.assertEqual(before,result.read_bytes())
            finally:
                release.set()
                manager.executor.shutdown()
