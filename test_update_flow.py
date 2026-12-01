"""Offline regression tests. All writes use temporary fixtures, never project data."""
import copy
import json
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import bilibili_client as client
import analysis_jobs
import analysis_models
import rebuild_verified_data as rebuild
import server
import video_analyzer

VID = "BV1S8Jk6HE83"
VIDEO = {"id": VID, "url": f"https://www.bilibili.com/video/{VID}/", "title": "Test single store", "cover": ""}


class ClientTests(unittest.TestCase):
    def test_structured_feed(self):
        nav = {"wbi_img": {"img_url": "https://i0.hdslb.com/" + "a" * 32 + ".png", "sub_url": "https://i0.hdslb.com/" + "b" * 32 + ".png"}}
        feed = {"list": {"vlist": [{"bvid": VID, "title": "A &amp; B", "pic": "//i0.hdslb.com/test.jpg", "created": 123}]}}
        with patch.object(client, "api_json", side_effect=[nav, feed]) as call:
            result = client.fetch_recent_videos()
        self.assertEqual(result[0]["title"], "A & B")
        self.assertEqual(result[0]["url"], VIDEO["url"])
        self.assertEqual(result[0]["cover"], "https://i0.hdslb.com/test.jpg")
        self.assertEqual(call.call_args.args[0], "/x/space/wbi/arc/search")
        self.assertIn("w_rid", call.call_args.args[1])

    def test_sign_deterministic_and_sanitized(self):
        keys = {"img_url": "https://i0.hdslb.com/" + "a" * 32 + ".png", "sub_url": "https://i0.hdslb.com/" + "b" * 32 + ".png"}
        a = client.sign_params({"q": "a!'()* b"}, keys, 123)
        self.assertEqual(a, client.sign_params({"q": "a!'()* b"}, keys, 123))
        self.assertEqual(a["q"], "a b")
        self.assertEqual(len(a["w_rid"]), 32)

    def test_cookie_never_sent_to_other_hosts(self):
        with patch.object(client, "get_cookie", return_value="test-secret"):
            for url in ("http://api.bilibili.com/x", "https://evil.example/", "https://api.bilibili.com.evil.example/", "https://api.bilibili.com:444/x"):
                with self.assertRaises(client.BilibiliError):
                    client.auth_headers(url)
            self.assertEqual(client.auth_headers(VIDEO["url"])["Cookie"], "test-secret")

    def test_invalid_wbi_fails_clearly(self):
        with self.assertRaises(client.BilibiliError):
            client.sign_params({}, {})


class DishExtractionTests(unittest.TestCase):
    def cues(self, text, start=10):
        return [{"start": start, "end": start + 2, "text": text}]

    def candidates(self, text, start=10):
        result = video_analyzer.candidates_from_text("", [], [], [], self.cues(text, start), True)
        return result["candidates"]

    def test_bilibili_json_and_vtt_subtitle_parsers_keep_time(self):
        payload = {"body": [{"from": 1.25, "to": 3.5, "content": "水晶烧麦，六块"}]}
        self.assertEqual(video_analyzer.parse_subtitle_payload(payload)[0]["start"], 1.25)
        vtt = "WEBVTT\n\n00:00:01.250 --> 00:00:03.500\n水晶烧麦，六块\n"
        self.assertEqual(video_analyzer.parse_vtt_cues(vtt)[0]["text"], "水晶烧麦，六块")

    def test_bilibili_subtitles_field_is_supported(self):
        class FakeResponse:
            def __init__(self, payload=None, text=""):
                self.payload = payload
                self.text = text

            def raise_for_status(self):
                return None

            def json(self):
                return self.payload

        responses = [
            FakeResponse({"code": 0, "data": {"isLogin": True}}),
            FakeResponse({"code": 0, "data": {"subtitle": {"subtitles": [{"lan": "ai-zh", "lan_doc": "中文", "subtitle_url": "//subtitle.test/track"}]}}}),
            FakeResponse(text=json.dumps({"body": [{"from": 2, "to": 4, "content": "水晶烧麦，六块"}]})),
        ]
        video_analyzer._SUBTITLE_NAV_CACHE.update(expires=0, data=None)
        with tempfile.TemporaryDirectory() as directory, patch.object(video_analyzer, "_subtitle_request", side_effect=responses):
            result = video_analyzer.fetch_bilibili_subtitles('"cid":12345', VIDEO["url"], Path(directory))
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["source"], "bilibili-subtitle")
        self.assertEqual(result["cues"][0]["text"], "水晶烧麦，六块")

    def test_login_required_subtitle_is_not_reported_as_no_track(self):
        class FakeResponse:
            def __init__(self, payload): self.payload = payload
            def raise_for_status(self): return None
            def json(self): return self.payload

        video_analyzer._SUBTITLE_NAV_CACHE.update(expires=0, data=None)
        video_analyzer._SUBTITLE_CACHE.clear()
        responses = [FakeResponse({"code": -101}), FakeResponse({"code": 0, "data": {"need_login_subtitle": True, "subtitle": {"subtitles": []}}})]
        with patch.object(video_analyzer, "_subtitle_request", side_effect=responses):
            result = video_analyzer.fetch_bilibili_subtitles('"cid":12345', VIDEO["url"], Path("."))
        self.assertEqual(result["status"], "auth-required")
        self.assertEqual(result["reasonCode"], "auth-required")
        self.assertNotIn("SESSDATA", json.dumps(result))

    def test_confirmed_no_track_differs_from_login_failure(self):
        class FakeResponse:
            def __init__(self, payload): self.payload = payload
            def raise_for_status(self): return None
            def json(self): return self.payload

        video_analyzer._SUBTITLE_NAV_CACHE.update(expires=0, data=None)
        video_analyzer._SUBTITLE_CACHE.clear()
        responses = [FakeResponse({"code": 0, "data": {"isLogin": True}}), FakeResponse({"code": 0, "data": {"subtitle": {"list": []}}})]
        with patch.object(video_analyzer, "_subtitle_request", side_effect=responses):
            result = video_analyzer.fetch_bilibili_subtitles('"cid":12346', VIDEO["url"], Path("."))
        self.assertEqual(result["status"], "no-track")
        self.assertEqual(result["reasonCode"], "no-track")

    def test_subtitle_price_patterns_and_variants(self):
        cases = [("水晶烧麦，六块", "水晶烧麦", "", 6), ("拌面，我这小份的四块", "拌面（小份）", "小份", 4), ("拌鸭血，四块", "拌鸭血", "", 4)]
        for text, name, variant, price in cases:
            with self.subTest(text=text):
                candidate = self.candidates(text)[0]
                self.assertEqual(candidate["name"], name)
                self.assertEqual(candidate["variant"], variant)
                self.assertEqual(candidate["price"], price)
                self.assertEqual(candidate["evidenceSource"], "bilibili-subtitle")

    def test_total_spend_is_not_attached_to_dish(self):
        self.assertEqual(self.candidates("两个人消费三百"), [])

    def test_long_dish_suppresses_short_substring(self):
        candidates = self.candidates("蒜蓉粉丝扇贝，八块")
        self.assertEqual([item["name"] for item in candidates], ["蒜蓉粉丝扇贝"])

    def test_ingredient_context_is_not_a_dish_candidate(self):
        result = video_analyzer.candidates_from_text("", [], [], [], self.cues("这道菜里面放了蒜蓉和粉丝"), True)
        self.assertEqual(result["candidates"], [])

    def test_same_name_observations_merge_and_price_conflict_is_explicit(self):
        cues = self.cues("拌面四块", 10) + self.cues("拌面六块", 40)
        candidates = video_analyzer.candidates_from_text("", [], [], [], cues, True)["candidates"]
        self.assertEqual(len(candidates), 1)
        self.assertIsNone(candidates[0]["price"])
        self.assertTrue(candidates[0]["priceConflict"])
        self.assertEqual(len(candidates[0]["observations"]), 2)

    def test_long_whisper_segment_is_background_not_dish_evidence(self):
        segments = [{
            "start": 0.02,
            "end": 31.97,
            "text": "两人六十，半面烧饭，一个半鸭血，金包银是什么，水晶烧饭六饭真的没见",
        }]
        result = video_analyzer.candidates_from_text("", [], [], segments, [], True)
        self.assertEqual(result["candidates"], [])
        self.assertIn("speech-segment-too-long", {item["reason"] for item in result["filteredMentions"]})

    def test_subtitle_names_keep_full_name_and_reject_unrelated_menu_price(self):
        cues = [
            {"start": 10, "end": 12, "text": "水晶烧麦六块"},
            {"start": 20, "end": 22, "text": "拌面我这是小份的"},
            {"start": 21.5, "end": 22.5, "text": "四块钱啊"},
            {"start": 30, "end": 32, "text": "好吃拌鸭血四块钱"},
            {"start": 40, "end": 42, "text": "这个居然没有牛肉饭"},
            {"start": 50, "end": 51, "text": "金包银"},
        ]
        ocr = [{"time": 50, "text": "真探唐仁杰 金包银论个卖", "source": "ocr"}]
        candidates = video_analyzer.candidates_from_text("", ocr, [], [], cues, True)["candidates"]
        by_name = {item["name"]: item for item in candidates}
        self.assertEqual(set(by_name), {"水晶烧麦", "拌面（小份）", "拌鸭血", "金包银"})
        self.assertEqual(by_name["水晶烧麦"]["price"], 6)
        self.assertEqual(by_name["拌面（小份）"]["price"], 4)
        self.assertEqual(by_name["拌鸭血"]["price"], 4)
        self.assertIsNone(by_name["金包银"]["price"])


class MediaRecoveryTests(unittest.TestCase):
    def test_available_480p_stream_upgrades_existing_360p_video(self):
        streams = {"videoUrl": "https://example.invalid/video", "width": 480, "height": 852}
        self.assertTrue(video_analyzer.should_upgrade_video(streams, {"width": 360, "height": 640}))
        self.assertFalse(video_analyzer.should_upgrade_video(streams, {"width": 480, "height": 852}))
        self.assertFalse(video_analyzer.should_upgrade_video({**streams, "videoUrl": ""}, {"width": 360, "height": 640}))

    def test_empty_ocr_is_not_reported_as_success(self):
        with tempfile.TemporaryDirectory() as directory:
            workdir = Path(directory) / "analysis-work" / VID
            workdir.mkdir(parents=True)
            result = video_analyzer.run_ocr([], workdir)
        self.assertEqual(result["status"], "no-input")
        self.assertEqual(result["inputFrames"], 0)
        self.assertEqual(result["processedFrames"], 0)

    def test_ocr_requires_real_pts_and_never_guesses_from_frame_index(self):
        class FakeOcr:
            txts = ["仔姜肉丝30"]
            boxes = [[[10, 10], [130, 10], [130, 35], [10, 35]]]
            scores = [0.96]

            def __call__(self, _image):
                return self

        with tempfile.TemporaryDirectory() as directory:
            workdir = Path(directory) / "analysis-work" / VID
            workdir.mkdir(parents=True)
            frame = f"analysis-work/{VID}/timeline-frames/frame-000021.jpg"
            with patch.object(video_analyzer, "_OCR_ENGINE", FakeOcr()):
                missing = video_analyzer.run_ocr([frame], workdir)
                timed = video_analyzer.run_ocr([frame], workdir, frame_times={frame: 12.375})
        self.assertEqual(missing["items"], [])
        self.assertTrue(any("缺少真实时间戳" in warning for warning in missing["warnings"]))
        self.assertEqual(timed["items"][0]["time"], 12.375)

    def test_timeline_frames_keep_source_resolution_instead_of_upscaling(self):
        from PIL import Image

        ffmpeg = video_analyzer.ffmpeg_path()
        if not ffmpeg:
            self.skipTest("FFmpeg is not installed")
        with tempfile.TemporaryDirectory() as directory:
            workdir = Path(directory) / "analysis-work" / VID
            workdir.mkdir(parents=True)
            source = workdir / "video.m4s"
            subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=blue:s=320x180:r=10:d=1", "-c:v", "mpeg4", "-pix_fmt", "yuv420p", "-f", "mp4", str(source)], check=True, timeout=30)
            frames, _ = video_analyzer.timeline_evidence_frames(workdir, ffmpeg)
            with Image.open(Path(directory) / frames[0]) as image:
                self.assertEqual(image.size, (320, 180))

    def test_generated_video_is_decoded_and_sampled_with_full_pts_coverage(self):
        ffmpeg = video_analyzer.ffmpeg_path()
        if not ffmpeg:
            self.skipTest("FFmpeg is not installed")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workdir = root / "analysis-work" / VID
            workdir.mkdir(parents=True)
            source = workdir / "video.m4s"
            subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=blue:s=320x180:r=10:d=2", "-c:v", "mpeg4", "-pix_fmt", "yuv420p", "-f", "mp4", str(source)], check=True, timeout=30)
            info = video_analyzer.inspect_video(source, ffmpeg, decode_frame=True)
            frames, times = video_analyzer.timeline_evidence_frames(workdir, ffmpeg)
            coverage = video_analyzer.frame_coverage(times, info["duration"])
            self.assertEqual((info["width"], info["height"]), (320, 180))
            self.assertGreaterEqual(len(frames), 4)
            self.assertTrue(coverage["complete"])
            self.assertEqual(len(frames), len(times))


class FlowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        (self.root / "data").mkdir()
        self.root_patch = patch.object(server, "ROOT", self.root)
        self.root_patch.start()
        self.save("restaurants.json", [])
        self.save("excluded-videos.json", [])
        self.save("pending-videos.json", {"videos": [VIDEO]})
        self.http = server.ThreadingHTTPServer(("127.0.0.1", 0), server.FoodMapHandler)
        self.thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.http.server_port}"

    def tearDown(self):
        self.http.shutdown()
        self.http.server_close()
        self.thread.join()
        self.root_patch.stop()
        self.temp.cleanup()

    def save(self, name, data):
        server.write_json(self.root / "data" / name, data)

    def load(self, name):
        return json.loads((self.root / "data" / name).read_text(encoding="utf-8"))

    def post(self, route, data=None):
        request = Request(self.base + route, data=json.dumps(data or {}).encode(), headers={"Content-Type": "application/json"})
        try:
            response = urlopen(request, timeout=3)
        except HTTPError as error:
            response = error
        with response:
            return response.status, json.load(response)

    def get(self, route):
        request = Request(self.base + route)
        try:
            response = urlopen(request, timeout=3)
        except HTTPError as error:
            response = error
        with response:
            return response.status, json.load(response)

    def draft(self):
        return {"video": copy.deepcopy(VIDEO), "singleStoreVerified": True,
                "restaurant": {"name": "Test restaurant", "province": "Test", "city": "Test", "address": "Test street 1",
                               "longitude": 116.4, "latitude": 39.9, "dishes": [], "rating": None, "review": ""}}

    def test_health_route_identifies_current_analysis_service(self):
        status, result = self.get("/api/health")
        self.assertEqual(status, 200)
        self.assertTrue(result["ok"])
        self.assertEqual(result["appVersion"], server.APP_VERSION)
        self.assertEqual(result["port"], self.http.server_port)
        self.assertTrue(result["analysisApi"])

    def test_analysis_diagnostics_report_missing_video_and_empty_frames(self):
        self.root.joinpath("analysis-results").mkdir()
        server.write_json(self.root / "analysis-results" / f"{VID}.json", {
            "analysisVersion": video_analyzer.ANALYSIS_VERSION,
            "analysisComplete": False,
            "subtitle": {"status": "auth-required", "reasonCode": "auth-required"},
            "screenshots": [], "frameCoverage": {},
            "ocr": {"status": "no-input", "inputFrames": 0, "processedFrames": 0, "textFrames": 0},
            "dishCandidates": [],
        })
        status, result = self.get(f"/api/analysis/{VID}/diagnostics")
        self.assertEqual(status, 200)
        self.assertEqual(result["mediaStatus"], "unavailable")
        self.assertIn("video-missing", result["reasonCodes"])
        self.assertIn("no-frames", result["reasonCodes"])
        self.assertEqual(result["subtitle"]["status"], "auth-required")

    def test_manual_frame_job_rejects_stale_revision_and_bad_window(self):
        from unittest.mock import Mock

        self.root.joinpath("analysis-results").mkdir()
        server.write_json(self.root / "analysis-results" / f"{VID}.json", {
            "analysisRevision": "a" * 64, "media": {"duration": 100}, "dishCandidates": [],
        })
        base = {"mode": "manual", "startTime": 1, "endTime": 5, "expectedAnalysisRevision": "b" * 64}
        status, _ = self.post(f"/api/analysis/{VID}/frames", base)
        self.assertEqual(status, 409)
        current = {**base, "expectedAnalysisRevision": "a" * 64, "startTime": -1}
        status, _ = self.post(f"/api/analysis/{VID}/frames", current)
        self.assertEqual(status, 400)
        current["startTime"] = 1
        with patch.object(server, "job_manager_for", return_value=Mock(create_operation=Mock(return_value={"id": "b" * 32, "status": "queued"}))):
            status, result = self.post(f"/api/analysis/{VID}/frames", current)
        self.assertEqual(status, 202)
        self.assertEqual(result["job"]["status"], "queued")

    def test_analysis_assets_report_only_returns_readable_video_images(self):
        from PIL import Image

        work = self.root / "analysis-work" / VID
        frames = work / "frames"
        candidates = work / "candidate-frames"
        frames.mkdir(parents=True)
        candidates.mkdir(parents=True)
        valid_frame = frames / "frame-01.jpg"
        valid_candidate = candidates / "dish.jpg"
        Image.new("RGB", (24, 24), color=(20, 130, 80)).save(valid_frame)
        Image.new("RGB", (24, 24), color=(180, 70, 20)).save(valid_candidate)
        corrupt = frames / "corrupt.jpg"
        corrupt.write_bytes(b"not an image")
        outside = self.root / "analysis-work" / "another-video" / "dish.jpg"
        outside.parent.mkdir(parents=True)
        Image.new("RGB", (24, 24), color=(80, 80, 80)).save(outside)
        self.root.joinpath("analysis-results").mkdir()
        server.write_json(self.root / "analysis-results" / f"{VID}.json", {
            "screenshots": [
                valid_frame.relative_to(self.root).as_posix(),
                "analysis-work/BV1S8Jk6HE83/frames/missing.jpg",
                corrupt.relative_to(self.root).as_posix(),
            ],
            "dishCandidates": [{
                "image": valid_candidate.relative_to(self.root).as_posix(),
                "contextImages": [
                    "analysis-work/BV1S8Jk6HE83/candidate-frames/missing.jpg",
                    outside.relative_to(self.root).as_posix(),
                ],
            }, {"image": "analysis-work/BV1S8Jk6HE83/candidate-frames/missing-candidate.jpg"}],
        })

        status, report = self.get(f"/api/analysis-assets/{VID}")

        self.assertEqual(status, 200)
        self.assertEqual(report["availableImages"], [
            valid_frame.relative_to(self.root).as_posix(),
            valid_candidate.relative_to(self.root).as_posix(),
        ])
        self.assertEqual(report["missingScreenshots"], 2)
        self.assertEqual(report["missingCandidateImages"], 1)
        self.assertEqual(report["missingContextImages"], 2)

    def test_missing_static_image_is_a_real_404(self):
        request = Request(self.base + "/analysis-work/" + VID + "/candidate-frames/missing.jpg")
        with self.assertRaises(HTTPError) as raised:
            urlopen(request, timeout=3)
        self.assertEqual(raised.exception.code, 404)
        self.assertNotEqual(raised.exception.headers.get_content_type(), "image/jpeg")
        raised.exception.close()

    def test_analyze_all_rejects_empty_pending_queue(self):
        self.save("pending-videos.json", {"videos": []})
        status, result = self.post("/api/analyze-all", {"limit": 3})
        self.assertEqual(status, 409)
        self.assertIn("没有待分析的视频", result["error"])

    def test_backfill_report_uses_valid_analysis_cache_candidates(self):
        from video_analyzer import ANALYSIS_VERSION, analysis_fingerprint
        from PIL import Image

        row = {"id": f"video-{VID}", "sourceVideoId": VID, "name": "Candidate store", "dishes": []}
        self.save("restaurants.json", [row])
        frame = self.root / "analysis-work" / VID / "timeline-frames" / "frame-000001.jpg"
        frame.parent.mkdir(parents=True)
        Image.new("RGB", (24, 24), color=(80, 110, 140)).save(frame)
        media = frame.parent.parent / "video.m4s"
        media.write_bytes(b"fixture")
        result_path = self.root / "analysis-results" / f"{VID}.json"
        server.write_json(result_path, {
            "analysisVersion": ANALYSIS_VERSION,
            "analysisFingerprint": analysis_fingerprint(self.root),
            "analysisComplete": True,
            "frameCoverage": {"complete": True, "frames": 1, "duration": 0.5},
            "media": {"bytes": media.stat().st_size, "mtimeNs": media.stat().st_mtime_ns,
                      "sha256": video_analyzer.source_digest(media)},
            "ocr": {"status": "ok", "inputFrames": 1, "processedFrames": 1, "textFrames": 1},
            "transcript": {"status": "media-analyzed", "text": "报菜名：肠粉"},
            "screenshots": [frame.relative_to(self.root).as_posix()],
            "dishCandidates": [{"name": "肠粉", "evidence": ["报菜名：肠粉"], "sourceTime": 3, "evidenceSource": "speech"}],
            "warnings": [],
        })
        status, report = self.get("/api/dishes/backfill")
        self.assertEqual(status, 200)
        item = report["restaurants"][0]
        self.assertEqual(item["status"], "awaiting-verification")
        self.assertEqual(item["candidates"], 1)
        self.assertTrue(item["analysisValid"])

    def test_backfill_report_separates_stale_candidates_from_valid_results(self):
        row = {"id": f"video-{VID}", "sourceVideoId": VID, "name": "Old candidate store", "dishes": []}
        self.save("restaurants.json", [row])
        result_path = self.root / "analysis-results" / f"{VID}.json"
        server.write_json(result_path, {
            "analysisVersion": "old-version", "analysisFingerprint": "old-fingerprint",
            "transcript": {"status": "media-analyzed", "text": "肠粉"}, "screenshots": [],
            "dishCandidates": [{"name": "肠粉", "evidence": ["肠粉"], "evidenceSource": "speech"}],
        })
        status, report = self.get("/api/dishes/backfill")
        self.assertEqual(status, 200)
        item = report["restaurants"][0]
        self.assertEqual(item["status"], "needs-analysis")
        self.assertEqual(item["candidates"], 0)
        self.assertEqual(item["staleCandidates"], 1)
        self.assertFalse(item["analysisValid"])

    def test_backfill_explains_missing_frames_separately_from_subtitle_auth(self):
        row = {"id": f"video-{VID}", "sourceVideoId": VID, "name": "Missing media store", "dishes": []}
        self.save("restaurants.json", [row])
        result_path = self.root / "analysis-results" / f"{VID}.json"
        server.write_json(result_path, {
            "analysisVersion": "old-version", "analysisComplete": False, "screenshots": [],
            "frameCoverage": {"complete": False, "frames": 0},
            "ocr": {"status": "no-input", "inputFrames": 0, "processedFrames": 0, "textFrames": 0},
            "subtitle": {"status": "auth-required"},
            "dishCandidates": [], "warnings": ["B 站没有返回可读取的字幕轨道"],
        })
        job_dir = self.root / "data" / "analysis-jobs"
        job_dir.mkdir(parents=True)
        server.write_json(job_dir / ("a" * 32 + ".json"), {
            "id": "a" * 32, "kind": "single-video", "status": "completed",
            "updatedAt": "2026-10-20T01:00:00+00:00",
            "results": [{"id": VID, "status": "partial", "warnings": ["B 站没有返回可读取的字幕轨道"]}],
        })
        status, report = self.get("/api/dishes/backfill")
        self.assertEqual(status, 200)
        item = report["restaurants"][0]
        self.assertEqual(item["status"], "failed")
        self.assertIn("本地视频帧", item["analysisMessage"])
        self.assertIn("OCR 尚未运行", item["analysisMessage"])
        self.assertNotIn("本次扫描未完成：B 站没有返回", item["analysisMessage"])

    def test_dish_backfill_batch_is_limited_to_three(self):
        ids = [VID, "BV1MjpX6QEcc", "BV1rD3i6PEgy", "BV1DEEX61EJm", "BV1HUzSB3EsJ"]
        restaurants = [{"id": f"video-{video_id}", "sourceVideoId": video_id, "name": video_id, "dishes": []} for video_id in ids]
        self.save("restaurants.json", restaurants)
        job = {"id": "a" * 32, "kind": "dish-backfill", "status": "queued"}
        with patch.object(analysis_jobs.AnalysisJobManager, "create", return_value=job) as create:
            status, result = self.post("/api/dishes/backfill", {"limit": 5})
        self.assertEqual(status, 202)
        self.assertEqual(result["target"], 3)
        self.assertEqual(len(create.call_args.args[1]), 3)

    def test_live_update_deduplicates(self):
        self.save("pending-videos.json", {"videos": []})
        with patch.object(server, "fetch_recent_videos", return_value=[VIDEO, VIDEO]):
            status, result = self.post("/api/update")
            second = self.post("/api/update")[1]
        self.assertEqual(status, 200)
        self.assertEqual(result["source"], "live")
        self.assertEqual(result["added"], 1)
        self.assertEqual(second["added"], 0)
        self.assertEqual(len(self.load("pending-videos.json")["videos"]), 1)

    def test_failure_uses_cache_explicitly(self):
        with patch.object(server, "fetch_recent_videos", side_effect=client.BilibiliError("network unavailable")), patch.object(server, "read_discovered_videos", return_value=[VIDEO]):
            status, result = self.post("/api/update")
        self.assertEqual(status, 200)
        self.assertEqual(result["source"], "cached")
        self.assertTrue(result["warning"])
        self.assertNotIn("lastLiveUpdateAt", self.load("pending-videos.json"))

    def test_failure_without_cache_does_not_write(self):
        before = (self.root / "data/pending-videos.json").read_bytes()
        with patch.object(server, "fetch_recent_videos", side_effect=client.BilibiliError("network unavailable")), patch.object(server, "read_discovered_videos", return_value=[]):
            status, result = self.post("/api/update")
        self.assertEqual(status, 502)
        self.assertEqual(result["source"], "failed")
        self.assertEqual(before, (self.root / "data/pending-videos.json").read_bytes())

    def test_confirm_empty_dishes_persists_and_finishes_queue(self):
        status, result = self.post("/api/confirm", self.draft())
        self.assertEqual(status, 200, result)
        self.assertEqual(self.load("pending-videos.json")["videos"], [])
        row = self.load("restaurants.json")[0]
        self.assertIsNone(row["averagePrice"])
        self.assertIsNone(row["rating"])
        self.assertEqual(row, self.load("confirmed-restaurants.json")[VID])
        self.assertTrue(list((self.root / "data/backups").glob("restaurants-*.json")))
        self.assertEqual(self.post("/api/confirm", self.draft())[1]["duplicate"], True)
        self.assertEqual(len(self.load("restaurants.json")), 1)
        self.save("address-verifications.json", {})
        self.save("extra-address-verifications.json", {})
        with patch.multiple(rebuild, ROOT=self.root, ADDRESS_FILE=self.root / "data/address-verifications.json", EXCLUDED_FILE=self.root / "data/excluded-videos.json", RESULTS=self.root / "analysis-results"):
            rows, _, _ = rebuild.build()
        self.assertEqual(rows, [row])

    def test_conflicting_confirmation_can_append_with_version(self):
        from PIL import Image

        path = self.root / "analysis-work" / VID / "new.jpg"
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (12, 12)).save(path)
        first = self.draft()
        dish = {"name": "旧菜", "priceStatus": "known", "price": 12, "priceCurrency": "MOP",
                "priceEvidence": "旧菜十二澳门币", "sourceTime": 0, "imageTime": 0,
                "evidence": "字幕：旧菜十二澳门币", "image": path.relative_to(self.root).as_posix()}
        first["restaurant"].update(dishes=[{**dish, "name": "旧菜" + str(i)} for i in range(3)],
                                   averagePrice=20, totalSpend=60, people=3)
        self.assertEqual(self.post("/api/confirm", first)[0], 200)
        self.assertTrue(self.post("/api/confirm", first)[1]["duplicate"])
        before = self.load("restaurants.json")[0]
        self.assertEqual([before[k] for k in ("averagePrice", "totalSpend", "people")], [20, 60, 3])
        self.save("pending-videos.json", {"videos": [VIDEO]})
        new = {**dish, "name": "新菜", "price": None, "priceStatus": "not_mentioned",
               "priceReviewConfirmed": True, "priceEvidence": "", "priceCurrency": "THB"}
        changed = copy.deepcopy(first)
        changed["restaurant"]["dishes"].append(new)
        changed["restaurant"]["address"] += " new"
        status, response = self.post("/api/confirm", changed)
        self.assertEqual(status, 409)
        self.assertEqual(set(response["changedFields"]), {"address", "dishes"})
        self.assertEqual(self.load("pending-videos.json")["videos"], [VIDEO])
        route = f"/api/restaurants/{VID}/dishes"
        status, current = self.get(route)
        self.assertEqual(status, 200)
        self.assertEqual(current["restaurant"], before)
        body = {"expectedVersion": response["restaurantVersion"], "preserveExisting": True,
                "dishes": before["dishes"] + [new]}
        status, result = self.post(route, body)
        self.assertEqual(status, 200, result)
        after = self.load("restaurants.json")[0]
        self.assertEqual(after["dishes"][:3], before["dishes"])
        self.assertIsNone(after["dishes"][3]["priceCurrency"])
        self.assertEqual(len(after["dishes"]), 4)
        self.assertEqual(self.load("pending-videos.json")["videos"], [])
        self.assertEqual(self.post(route, body)[0], 409)
        self.assertEqual(self.load("confirmed-restaurants.json")[VID], after)

    def test_expansion_publish_recovers_after_each_interrupted_replacement(self):
        import restaurant_storage

        store_id = "a" * 32
        first = self.draft()
        first.update(fromExpansionId=store_id, expansionVersion=3)
        first["restaurant"]["province"] = "北京"
        located = dict(first["restaurant"], status="located", version=3, id=store_id,
                       coordinates={"longitude": 116.4, "latitude": 39.9, "system": "WGS84",
                                    "precision": "shop", "url": "https://example.test/point"},
                       addressEvidence={"url": "https://example.test/address"}, videos=[{"id": VID}])
        expected = {"restaurants.json", "confirmed-restaurants.json", "pending-videos.json",
                    "store-expansion-restaurants.json"}
        actual_write = restaurant_storage.write_json
        for interrupted in expected:
            with self.subTest(file=interrupted):
                self.save("restaurants.json", [])
                self.save("confirmed-restaurants.json", {})
                self.save("pending-videos.json", {"videos": [VIDEO]})
                self.save("store-expansion-restaurants.json", {"restaurants": {store_id: located}})
                stale = {**first, "expansionVersion": 2}
                self.assertEqual(self.post("/api/confirm", stale)[0], 409)

                def write(path, payload):
                    if path.name == interrupted:
                        raise OSError("simulated failure before os.replace")
                    actual_write(path, payload)

                with patch.object(restaurant_storage, "write_json", side_effect=write):
                    self.assertEqual(self.post("/api/confirm", first)[0], 500)
                self.assertTrue((self.root / restaurant_storage.TRANSACTION).exists())
                self.assertEqual(server.recover_confirmed_dish_updates(), 1)
                row, = self.load("restaurants.json")
                self.assertEqual(row["coordinateSystem"], "wgs84")
                self.assertEqual(row["coordinatePrecision"], "shop")
                self.assertEqual(row["coordinateSourceUrl"], "https://example.test/point")
                self.assertEqual(row, self.load("confirmed-restaurants.json")[VID])
                replay = self.post("/api/confirm", first)
                self.assertEqual(replay[0], 200, replay)
                self.assertTrue(replay[1]["duplicate"])
                self.assertEqual(self.load("pending-videos.json")["videos"], [])
                expansion = self.load("store-expansion-restaurants.json")["restaurants"][store_id]
                self.assertEqual((expansion["status"], expansion["version"]), ("published", 4))
                rendered = server.with_projected_point(row)
                self.assertNotEqual(rendered["mapLongitude"], row["longitude"])
                self.assertIn("amap.com", rendered["mapRouteUrl"])
                self.assertIn("google.com", server.with_projected_point(
                    {**row, "province": "海外", "longitude": 100.5, "latitude": 13.7})["mapRouteUrl"])
                self.assertIsNone(server.with_projected_point({**row, "coordinatePrecision": "building"})["mapRouteUrl"])
                self.assertNotIn("mapRouteUrl", server.with_projected_point({**row, "coordinateSystem": "unknown"}))

    def test_http_ingress_and_discovered_import(self):
        from concurrent.futures import ThreadPoolExecutor

        route = "/api/import-discovered"
        self.assertEqual(self.get(route)[0], 405)
        self.save("discovered-videos.json", [])
        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(lambda i: self.post(route, {"videos": [{
                "id": f"BV{i:010}", "title": "fixture"}]}), range(1, 9)))
        self.assertTrue(all(status == 200 for status, _ in results))
        ids = {r["id"] for r in self.load("discovered-videos.json")}
        self.assertEqual(ids, {f"BV{i:010}" for i in range(1, 9)})
        for headers, status in [
            ({"Host": "other.test", "Content-Type": "application/json"}, 400),
            ({"Origin": "http://other.test", "Content-Type": "application/json"}, 403),
            ({"Sec-Fetch-Site": "cross-site", "Content-Type": "application/json"}, 403),
            ({"Content-Type": "text/plain"}, 415),
        ]:
            req = Request(self.base + route, data=b'{}', headers=headers)
            with self.assertRaises(HTTPError) as err:
                urlopen(req, timeout=3)
            self.assertEqual(err.exception.code, status)
            err.exception.close()
        for path in ("/data/discovered-videos.json", "/data/backups", "/server.py"):
            with self.assertRaises(HTTPError) as err:
                urlopen(self.base + path, timeout=3)
            self.assertEqual(err.exception.code, 404)
            err.exception.close()


    def test_invalid_coordinates_and_missing_address_no_write(self):
        for value in (999, "", True, float("nan")):
            body = self.draft()
            body["restaurant"]["longitude"] = value
            self.assertEqual(self.post("/api/confirm", body)[0], 400)
        body = self.draft()
        body["restaurant"]["address"] = ""
        self.assertEqual(self.post("/api/confirm", body)[0], 400)
        self.assertEqual(self.load("restaurants.json"), [])

    def test_single_store_review_required(self):
        body = self.draft()
        body["singleStoreVerified"] = False
        self.assertEqual(self.post("/api/confirm", body)[0], 400)
        body["singleStoreVerified"] = True
        self.save("excluded-videos.json", [VIDEO])
        self.assertEqual(self.post("/api/confirm", body)[0], 400)

    def test_analysis_rejects_path_and_url_mismatch(self):
        with patch.object(server, "analyze_video") as analyze:
            video = {**VIDEO, "id": "../../escape"}
            self.assertEqual(self.post("/api/analyze", {"video": video})[0], 400)
            video = {**VIDEO, "url": "https://www.bilibili.com/video/BV1MjpX6QEcc/"}
            self.assertEqual(self.post("/api/analyze", {"video": video})[0], 400)
            analyze.assert_not_called()

    def test_missing_dish_image_and_price_evidence(self):
        body = self.draft()
        body["restaurant"]["dishes"] = [{"name": "Dish", "evidence": ["Frame caption"], "sourceTime": 0,
                                            "image": f"assets/images/analysis/{VID}/missing.jpg", "price": 5}]
        status, result = self.post("/api/confirm", body)
        self.assertEqual(status, 400)
        self.assertIn("restaurant.dishes[0].image", result["fields"])
        self.assertIn("restaurant.dishes[0].priceEvidence", result["fields"])

    def test_price_not_mentioned_requires_explicit_confirmation(self):
        from PIL import Image
        image = self.root / "assets" / "images" / "analysis" / VID / "dish.jpg"
        image.parent.mkdir(parents=True)
        Image.new("RGB", (24, 24), color=(80, 100, 120)).save(image)
        dish = {"name": "鱼丸汤", "evidence": "鱼丸汤", "sourceTime": 10, "image": image.relative_to(self.root).as_posix(),
                "price": None, "priceStatus": "not_mentioned", "priceReviewConfirmed": False}
        _, errors, _ = server.validate_reviewed_dishes(VID, [dish])
        self.assertIn("dishes[0].priceReviewConfirmed", errors)
        dish["priceReviewConfirmed"] = True
        saved, errors, _ = server.validate_reviewed_dishes(VID, [dish])
        self.assertEqual(errors, {})
        self.assertEqual(saved[0]["priceStatus"], "not_mentioned")

    def test_auth_status_endpoint_never_returns_credentials(self):
        with patch.object(server, "bilibili_auth_status_cached", return_value={"status": "invalid", "message": "Cookie expired"}):
            status, result = self.get("/api/bilibili/auth-status?refresh=1")
        self.assertEqual(status, 200)
        self.assertEqual(result["status"], "invalid")
        self.assertNotIn("SESSDATA", json.dumps(result))

    def test_boundary_and_atomic_failure(self):
        self.assertFalse(server.is_within_root(self.root.parent / (self.root.name + "-private") / "test"))
        path = self.root / "data/restaurants.json"
        original = path.read_bytes()
        with patch.object(server.os, "replace", side_effect=OSError("simulated interruption")):
            with self.assertRaises(OSError):
                server.write_json(path, [1])
        self.assertEqual(path.read_bytes(), original)

    def test_analysis_job_atomic_replace_retries_transient_permission_error(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "analysis-jobs" / "job.json"
            original_replace = analysis_jobs.os.replace
            attempts = 0

            def flaky_replace(source, destination):
                nonlocal attempts
                attempts += 1
                if attempts < 3:
                    raise PermissionError(5, "Access is denied")
                return original_replace(source, destination)

            with patch.object(analysis_jobs.os, "replace", side_effect=flaky_replace):
                analysis_jobs.AnalysisJobManager._write(path, {"status": "partial"})

            self.assertEqual(attempts, 3)
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"status": "partial"})

    def test_title_regions_share_offline_city_data_and_keep_total_candidate(self):
        fields = video_analyzer.title_fields("普洱.磨黑饭店 厨子探店¥141")
        self.assertEqual((fields["province"], fields["city"]), ("云南", "普洱"))
        self.assertEqual(fields["totalSpendCandidate"], 141.0)
        ambiguous = video_analyzer.title_fields("潮汕.胡荣全 厨子探店¥201")
        self.assertEqual(ambiguous["province"], "广东")
        self.assertEqual(ambiguous["city"], "")
        self.assertNotIn("averagePrice", fields)

    def test_ocr_evidence_is_not_mislabeled_as_a_comment(self):
        items = video_analyzer.source_items("", [{"time": 6.0, "text": "这道菜", "source": "ocr", "image": "frame.jpg"}])
        self.assertEqual(items[0]["source"], "ocr")
        self.assertEqual(items[0]["time"], 6.0)

    def test_legacy_transcript_without_model_fingerprint_is_not_reused(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workdir = root / "analysis-work" / VID
            workdir.mkdir(parents=True)
            audio = workdir / "audio.wav"
            audio.write_bytes(b"audio")
            results = root / "analysis-results"
            results.mkdir()
            (results / f"{VID}.json").write_text(json.dumps({
                "analysisVersion": "old-version",
                "transcript": {"text": "stale transcript", "engine": "whisper-base-zh-cached", "segments": []},
            }), encoding="utf-8")
            with patch.object(video_analyzer, "importable", return_value=False):
                text, engine, warnings, segments = video_analyzer.transcribe_timed(audio, workdir)
        self.assertEqual(text, "")
        self.assertEqual(engine, "missing-faster-whisper")
        self.assertEqual(segments, [])

    def test_analysis_api_returns_pollable_background_job(self):
        result = {
            "analysisComplete": True,
            "analysisVersion": video_analyzer.ANALYSIS_VERSION,
            "video": VIDEO,
            "transcript": {"status": "media-analyzed", "text": ""},
            "screenshots": [], "dishCandidates": [], "storeCandidates": [],
            "locationCandidates": [], "reviewCandidates": [], "warnings": [],
        }
        with patch.object(server, "run_analysis_video", return_value=result):
            status, payload = self.post("/api/analyze", {"video": VIDEO})
            self.assertEqual(status, 202)
            job_id = payload["job"]["id"]
            deadline = time.monotonic() + 4
            while time.monotonic() < deadline:
                current = self.get(f"/api/analysis-jobs/{job_id}")[1]
                if current["status"] in {"completed", "partial", "failed"}:
                    break
                time.sleep(0.03)
        self.assertEqual(current["status"], "completed")
        saved = json.loads((self.root / "analysis-results" / f"{VID}.json").read_text(encoding="utf-8"))
        self.assertTrue(saved["analysisComplete"])

    def test_noncomplete_video_job_can_resume_and_rerun_partial_items(self):
        partial = {"analysisComplete": False, "analysisVersion": video_analyzer.ANALYSIS_VERSION,
                   "video": VIDEO, "transcript": {"status": "partial", "text": ""},
                   "screenshots": [], "dishCandidates": [], "storeCandidates": [], "warnings": ["no speech model"]}
        complete = {**partial, "analysisComplete": True, "transcript": {"status": "media-analyzed", "text": "caption"}, "warnings": []}
        with patch.object(server, "run_analysis_video", side_effect=[partial, complete]):
            status, payload = self.post("/api/analyze", {"video": VIDEO})
            self.assertEqual(status, 202)
            job_id = payload["job"]["id"]
            deadline = time.monotonic() + 4
            while time.monotonic() < deadline:
                current = self.get(f"/api/analysis-jobs/{job_id}")[1]
                if current["status"] == "partial":
                    break
                time.sleep(0.03)
            self.assertEqual(current["status"], "partial")
            resumed_status, resumed = self.post(f"/api/analysis-jobs/{job_id}/resume")
            self.assertEqual(resumed_status, 200)
            deadline = time.monotonic() + 4
            while time.monotonic() < deadline:
                current = self.get(f"/api/analysis-jobs/{job_id}")[1]
                if current["status"] == "completed":
                    break
                time.sleep(0.03)
        self.assertEqual(current["status"], "completed")

    def test_whisper_download_returns_before_capability_check_finishes(self):
        probe_started = threading.Event()
        release_probe = threading.Event()

        def slow_capability_probe(root=None, force=False):
            probe_started.set()
            release_probe.wait(5)
            return {"speech": {"ready": False, "modelPath": str(self.root / "models/whisper-base")}}

        with patch.object(server, "analysis_capabilities_cached", side_effect=slow_capability_probe), patch.object(
            analysis_models, "download_whisper_base", side_effect=lambda root, progress, event: {"path": str(root / "models/whisper-base")}
        ):
            started = time.monotonic()
            try:
                status, payload = self.post("/api/analysis-model/download")
                self.assertEqual(status, 202)
                self.assertLess(time.monotonic() - started, 2.5)
                self.assertTrue(probe_started.wait(1))
            finally:
                release_probe.set()
            job_id = payload["job"]["id"]
            deadline = time.monotonic() + 4
            while time.monotonic() < deadline:
                current = self.get(f"/api/analysis-jobs/{job_id}")[1]
                if current["status"] in {"completed", "partial", "failed"}:
                    break
                time.sleep(0.03)
        self.assertEqual(current["kind"], "whisper-download")
        self.assertEqual(current["status"], "completed")
        self.assertFalse((self.root / "analysis-results" / f"{job_id}.json").exists())

    def test_placeholder_migration_archives_without_removing_store_markers(self):
        cover_row = {"id": "store-cover", "sourceVideoId": VID, "name": "Cover store", "dishes": [
            {"name": "假菜名", "image": "assets/images/covers/BV1S8Jk6HE83.jpg", "sourceTime": 3, "evidence": "舊記錄"}
        ]}
        real_video_id = "BV1MjpX6QEcc"
        real_image = self.root / "assets" / "images" / "analysis" / real_video_id / "manual.png"
        real_image.parent.mkdir(parents=True)
        from PIL import Image
        Image.new("RGB", (24, 24), color=(30, 120, 80)).save(real_image)
        real_row = {"id": "store-real", "sourceVideoId": real_video_id, "name": "Real image store", "dishes": [
            {"name": "待核菜", "image": real_image.relative_to(self.root).as_posix(), "sourceTime": 4, "evidence": "字幕"}
        ]}
        self.save("restaurants.json", [cover_row, real_row])
        first = server.archive_cover_placeholder_dishes()
        second = server.archive_cover_placeholder_dishes()
        rows = self.load("restaurants.json")
        archive = self.load("unverified-dishes-archive.json")
        self.assertEqual(first, second)
        self.assertEqual(first["removedCoverOrMissingImages"], 1)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["dishes"], [])
        self.assertEqual(rows[1]["dishes"][0]["verificationStatus"], "needs-review")
        self.assertEqual(archive["videos"][VID][0]["name"], "假菜名")

    def test_existing_store_dish_review_is_version_checked_and_persistent(self):
        image = self.root / "analysis-work" / VID / "candidate-frames" / "dish.png"
        image.parent.mkdir(parents=True)
        from PIL import Image
        Image.new("RGB", (24, 24), color=(200, 30, 20)).save(image)
        row = {
            "id": f"video-{VID}", "sourceVideoId": VID, "name": "Test restaurant",
            "province": "Test", "city": "Test", "address": "Test street", "longitude": 116.4,
            "latitude": 39.9, "dishes": [], "videoUrl": VIDEO["url"],
        }
        self.save("restaurants.json", [row])
        body = {
            "expectedVersion": server.restaurant_version(row),
            "dishes": [{"name": "核对菜", "price": 12, "priceEvidence": "字幕标注 12 元", "evidence": "字幕：核对菜", "sourceTime": 102.693, "imageTime": 104.125,
                        "image": image.relative_to(self.root).as_posix()}],
        }
        status, saved = self.post(f"/api/restaurants/{VID}/dishes", body)
        self.assertEqual(status, 200, saved)
        published = self.load("restaurants.json")[0]
        self.assertEqual(published["dishes"][0]["verificationStatus"], "verified")
        self.assertEqual(published["dishes"][0]["sourceTime"], 102.693)
        self.assertEqual(published["dishes"][0]["imageTime"], 104.125)
        self.assertTrue((self.root / published["dishes"][0]["image"]).is_file())
        stale_status, _ = self.post(f"/api/restaurants/{VID}/dishes", body)
        self.assertEqual(stale_status, 409)
        confirmed = json.loads((self.root / "data" / "confirmed-restaurants.json").read_text(encoding="utf-8"))
        self.assertEqual(confirmed[VID]["dishes"], published["dishes"])

    def test_duplicate_reviewed_dishes_are_merged_with_price_conflict(self):
        image = self.root / "analysis-work" / VID / "candidate-frames" / "dish.png"
        image.parent.mkdir(parents=True)
        from PIL import Image
        Image.new("RGB", (24, 24), color=(20, 80, 180)).save(image)
        row = {
            "id": f"video-{VID}", "sourceVideoId": VID, "name": "Duplicate store",
            "province": "Test", "city": "Test", "address": "Test street", "longitude": 116.4,
            "latitude": 39.9, "dishes": [], "videoUrl": VIDEO["url"],
        }
        self.save("restaurants.json", [row])
        dishes = [
            {"name": "拌面", "price": 4, "priceEvidence": "字幕：拌面四块", "evidence": "拌面四块", "sourceTime": 10, "image": image.relative_to(self.root).as_posix()},
            {"name": "拌面", "price": 6, "priceEvidence": "字幕：拌面六块", "evidence": "拌面六块", "sourceTime": 40, "image": image.relative_to(self.root).as_posix()},
        ]
        status, result = self.post(f"/api/restaurants/{VID}/dishes", {"expectedVersion": server.restaurant_version(row), "dishes": dishes})
        self.assertEqual(status, 200, result)
        self.assertEqual(result["mergedDuplicates"], 1)
        saved = self.load("restaurants.json")[0]["dishes"]
        self.assertEqual(len(saved), 1)
        self.assertIsNone(saved[0]["price"])
        self.assertIn("拌面四块", saved[0]["evidence"])
        self.assertIn("拌面六块", saved[0]["evidence"])


class ServerConcurrencyTests(unittest.TestCase):
    """浏览器打开页面时会同时发几十个请求（脚本、封面图、接口）。

    ThreadingHTTPServer 默认 listen backlog 只有 5，超出的连接会被直接拒掉：
    浏览器里表现为 ERR_CONNECTION_REFUSED、封面图裂、脚本没加载导致白屏。
    """

    def test_burst_of_parallel_requests_is_not_refused(self):
        self.assertGreaterEqual(server.FoodMapServer.request_queue_size, 64)
        self.assertTrue(server.FoodMapServer.daemon_threads)

        class Echo(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *args):
                pass

        http = server.FoodMapServer(("127.0.0.1", 0), Echo)
        threading.Thread(target=http.serve_forever, daemon=True).start()
        try:
            base = f"http://127.0.0.1:{http.server_port}/"
            results = []

            def hit():
                try:
                    with urlopen(base, timeout=10) as response:
                        results.append(response.status)
                except Exception as error:  # noqa: BLE001 - 记下失败原因用于断言输出
                    results.append(repr(error))

            threads = [threading.Thread(target=hit) for _ in range(40)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=15)
            self.assertEqual(len(results), 40)
            self.assertEqual(sorted(set(results)), [200], [item for item in results if item != 200][:5])
        finally:
            http.shutdown()
            http.server_close()


if __name__ == "__main__":
    unittest.main()
