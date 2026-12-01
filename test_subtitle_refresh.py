import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from analysis_jobs import AnalysisJobManager
import dish_evidence
import refresh_cached_subtitles as refresh
import video_analyzer as analyzer


VIDEO_ID = "BV11X6EBcEZR"
VIDEO_URL = f"https://www.bilibili.com/video/{VIDEO_ID}/"


class SubtitleRefreshTests(unittest.TestCase):
    def test_chinese_ai_track_is_preferred_to_earlier_foreign_track(self):
        class Response:
            def __init__(self, data):
                self.data = data
                self.text = json.dumps(data)

            def raise_for_status(self):
                pass

            def json(self):
                return self.data

        nav = Response({"code": 0, "data": {"isLogin": True}})
        tracks = Response({"code": 0, "data": {"subtitle": {"subtitles": [
            {"lan": "ai-ar", "lan_doc": "العربية", "subtitle_url": "//test.hdslb.com/ar"},
            {"lan": "ai-zh", "lan_doc": "中文", "subtitle_url": "//test.hdslb.com/zh"},
            {"lan": "en", "lan_doc": "English", "subtitle_url": "//test.hdslb.com/en"},
        ]}}})
        cues = Response({"body": [{"from": 2, "to": 4, "content": "水晶烧麦六块"}]})
        with tempfile.TemporaryDirectory() as directory, patch.object(analyzer, "get_cookie", return_value="fixture"), \
                patch.object(analyzer, "_SUBTITLE_NAV_CACHE", {"expires": 0, "data": None, "session": None}), \
                patch.object(analyzer, "_subtitle_request", side_effect=[nav, tracks, cues]) as request:
            result = analyzer.fetch_bilibili_subtitles("", VIDEO_URL, Path(directory), cid_hint="123", save=False)
            self.assertEqual(list(Path(directory).iterdir()), [])
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["languageCode"], "ai-zh")
        self.assertEqual(request.call_args.args[0], "https://test.hdslb.com/zh")
        self.assertNotIn("fixture", json.dumps(result))

    def test_legacy_foreign_and_login_limited_results_are_retried(self):
        active = {"selectionVersion": analyzer.SUBTITLE_RULE_VERSION, "authConfigured": True}
        passive = {**active, "authConfigured": False}
        old_foreign = {"status": "unverified", "language": "العربية"}
        self.assertEqual(analyzer.subtitle_refresh_reason(old_foreign, active), "foreign-track")
        self.assertEqual(analyzer.subtitle_refresh_reason({**old_foreign, "cachePolicy": active}, active), "")
        self.assertEqual(analyzer.subtitle_refresh_reason({"status": "auth-required"}, active), "auth-available")
        self.assertEqual(analyzer.subtitle_refresh_reason({"status": "auth-required"}, passive), "")
        self.assertEqual(analyzer.subtitle_refresh_reason({"status": "no-track", "cachePolicy": passive}, active),
                         "auth-available")

    def test_refresh_keeps_reviewed_price_and_candidates_and_adds_only_manual_clues(self):
        old = {"name": "水晶烧麦", "dedupKey": "水晶烧麦|", "price": 40.0, "selected": True, "image": "old.jpg"}
        ocr_rows = [{"time": stamp, "image": f"{stamp}.jpg", "subtitleLines": [{"text": text}]}
                    for stamp, text in [(2, "水晶烧麦六块"), (10, "一份红烧肉七块")]]
        subtitle = {"status": "ok", "languageCode": "ai-zh", "language": "中文", "cues": [
            {"start": row["time"], "end": row["time"] + 1, "text": row["subtitleLines"][0]["text"]}
            for row in ocr_rows
        ]}
        saved = {"analysisComplete": True, "analysisRevision": "original-revision", "dishCandidates": [old],
                 "pickedDishes": [old], "subtitle": {"status": "unverified"}, "ocr": {"items": ocr_rows}}
        before = copy.deepcopy(saved)
        proposal = {"name": "红烧肉", "price": 7, "image": "10.jpg", "dedupKey": "红烧肉|",
                    "observations": [{"source": "bilibili-subtitle", "time": 10, "text": "一份红烧肉七块"}]}
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(refresh, "fetch_bilibili_subtitles", return_value=subtitle) as request, \
                patch.object(refresh, "reextract", return_value={"candidates": [proposal]}):
            result, outcome = refresh.refresh_result(Path(directory), VIDEO_ID, saved)
            self.assertEqual(list(Path(directory).iterdir()), [])
        self.assertFalse(request.call_args.kwargs["save"])
        self.assertEqual(saved, before)
        self.assertEqual(result["pickedDishes"], before["pickedDishes"])
        self.assertEqual(result["dishCandidates"][0], old)
        self.assertEqual(outcome["newCandidates"], 1)
        added = result["dishCandidates"][1]
        self.assertEqual(added["name"], "红烧肉")
        self.assertTrue(added["manualReviewRequired"])
        self.assertFalse(added["autoSelectable"])
        self.assertEqual(added["image"], "")
        self.assertNotEqual(result["analysisRevision"], saved["analysisRevision"])

    def test_analyze_refreshes_curated_review_copy_without_decoding_video(self):
        source = {"subtitle": {"language": "English", "status": "unverified"},
                  "analysisComplete": True, "ocr": {"items": [{"subtitleLines": [{"text": "菜名"}]}]}}
        curated = {**source, "analysisRevision": "curated",
                   "dishCandidates": [{"name": "水晶烧麦", "price": 40}]}
        refreshed = {**curated, "subtitle": {"status": "ok", "languageCode": "ai-zh"}}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            from PIL import Image
            workdir = root / "analysis-work" / VIDEO_ID
            workdir.mkdir(parents=True)
            media = workdir / "video.m4s"
            media.write_bytes(b"fixture")
            picture = workdir / "frame.jpg"
            Image.new("RGB", (8, 8)).save(picture)
            for record in (source, curated, refreshed):
                record.update(media={"sha256": analyzer.source_digest(media)}, frameCoverage={"complete": True},
                              analysisFingerprint=analyzer.analysis_fingerprint(root), analysisVersion=analyzer.ANALYSIS_VERSION,
                              screenshots=[picture.relative_to(root).as_posix()])
                record["ocr"].update(status="ok", inputFrames=1, processedFrames=1)
            files = refresh.candidate_destinations(root, VIDEO_ID)
            AnalysisJobManager._write(files["work"], source)
            AnalysisJobManager._write(files["review"], curated)
            with patch.object(refresh, "refresh_result", return_value=(refreshed, {"status": "refreshed"})) as replay, \
                    patch.object(analyzer, "run_media") as decode:
                actual = analyzer.analyze_video({"id": VIDEO_ID, "url": VIDEO_URL}, root)
            self.assertEqual(actual, refreshed)
            replay.assert_called_once_with(root, VIDEO_ID, curated)
            decode.assert_not_called()
            self.assertEqual(json.loads(files["review"].read_bytes()), curated)
            self.assertEqual(json.loads(files["work"].read_bytes()), refreshed)

    def test_failed_atomic_replace_keeps_previous_result(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "result.json"
            AnalysisJobManager._write(path, {"previous": True})
            with patch("analysis_jobs.os.replace", side_effect=OSError("interrupted")):
                with self.assertRaises(OSError):
                    AnalysisJobManager._write(path, {"draft": False})
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"previous": True})
            self.assertEqual(list(path.parent.iterdir()), [path])


class ExtractionEdgeCases(unittest.TestCase):
    def test_chinese_number_fallback_supports_units_and_digit_sequences(self):
        with patch.object(dish_evidence, "cn2an", None):
            self.assertEqual(dish_evidence.number_value("十二"), 12)
            self.assertEqual(dish_evidence.number_value("三十"), 30)
            self.assertEqual(dish_evidence.number_value("一二〇"), 120)
            self.assertEqual(dish_evidence.number_value("两百零一"), 201)
            self.assertIsNone(dish_evidence.number_value("一半"))

    def test_store_name_with_independent_quote_is_retained_for_manual_review(self):
        name_only = {"name": "鲜肉饼", "selected": True}
        priced = {**name_only, "price": 12, "priceEvidence": "鲜肉饼十二块"}
        retained, _, rejected = analyzer.filter_store_and_location_candidates(
            [name_only, priced], [], {"name": "鲜肉饼"}, Path.cwd()
        )
        self.assertEqual([row["reason"] for row in rejected], ["store-name-not-dish"])
        self.assertEqual(len(retained), 1)
        self.assertEqual(retained[0]["reviewTier"], "clue")
        self.assertFalse(retained[0]["selected"])
        self.assertTrue(retained[0]["manualReviewRequired"])


class SubtitleStageApplyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.stage = self.root / "work" / "stage"
        self.stage.mkdir(parents=True)
        self.files = refresh.candidate_destinations(self.root, VIDEO_ID)
        self.before_track = {"status": "unverified", "language": "العربية", "cid": "123"}
        old = {"name": "水晶烧麦", "price": 6, "dedupKey": "水晶烧麦|"}
        self.before_work = {"subtitle": self.before_track, "dishCandidates": [old],
                            "pickedDishes": [old], "analysisRevision": "older"}
        curated = {**old, "price": 60, "image": "custom.jpg"}
        self.before_review = {**self.before_work, "analysisRevision": "curated",
                              "dishCandidates": [curated], "pickedDishes": [curated],
                              "filteredMentions": [{"name": "红烧肉", "reason": "audit-reviewed-exclusion"}]}
        self.before_json = {"track": self.before_track, "work": self.before_work, "review": self.before_review}
        self.before_bytes = {}
        for kind, path in self.files.items():
            AnalysisJobManager._write(path, self.before_json[kind])
            self.before_bytes[kind] = path.read_bytes()

        aligned = {"sourceVideoId": VIDEO_ID, "cid": "123", "languageCode": "ai-zh", "language": "中文",
                   "status": "ok", "usableForDishes": True}
        candidates = {
            "红烧肉|": {"name": "红烧肉", "dedupKey": "红烧肉|",
                       "observations": [{"source": "bilibili-subtitle", "text": "一份红烧肉"}]},
            "水晶烧麦|": {**old, "observations": [{"source": "bilibili-subtitle", "text": "水晶烧麦六块"}]},
        }
        draft, outcome = refresh.merge_subtitle_evidence(VIDEO_ID, self.before_work, aligned, {"id": VIDEO_ID},
                                                        candidates, set(candidates))
        AnalysisJobManager._write(self.stage / f"{VIDEO_ID}.json", draft)
        AnalysisJobManager._write(self.stage / "report.json", {"rows": [{
            **outcome, "inputSha256": refresh.digest(self.before_bytes["work"])
        }]})

    def test_apply_preserves_curated_review_and_reverts_exact_bytes(self):
        plan = refresh.prepare_stage(self.root, self.stage)
        self.assertEqual(len(plan["videos"]), 1)
        self.assertEqual({k: p.read_bytes() for k, p in self.files.items()}, self.before_bytes)
        first = refresh.apply_stage(self.root, self.stage)
        self.assertEqual(first["counts"], {"updated": 1})
        populated_review = json.loads(self.files["review"].read_bytes())
        self.assertEqual(populated_review["pickedDishes"], self.before_review["pickedDishes"])
        self.assertEqual([item["name"] for item in populated_review["dishCandidates"]], ["水晶烧麦"])
        self.assertEqual(populated_review["dishCandidates"][0]["price"], 60)
        self.assertEqual(populated_review["dishCandidates"][0]["observations"][0]["source"], "bilibili-subtitle")
        updated_work = json.loads(self.files["work"].read_bytes())
        self.assertEqual(len(updated_work["dishCandidates"]), 2)
        self.assertEqual(refresh.apply_stage(self.root, self.stage)["counts"], {"already-current": 1})
        self.assertEqual(refresh.apply_stage(self.root, self.stage, revert=True)["counts"], {"updated": 1})
        self.assertEqual({k: p.read_bytes() for k, p in self.files.items()}, self.before_bytes)

    def test_apply_skips_entire_video_on_late_review_edit(self):
        refresh.prepare_stage(self.root, self.stage)
        AnalysisJobManager._write(self.files["review"], {**self.before_review, "analysisRevision": "late-edit"})
        report = refresh.apply_stage(self.root, self.stage)
        self.assertEqual(report["counts"], {"version-conflict": 1})
        self.assertEqual(self.files["work"].read_bytes(), self.before_bytes["work"])
        self.assertEqual(self.files["track"].read_bytes(), self.before_bytes["track"])


if __name__ == "__main__":
    unittest.main()
