"""Address-only catalog regressions. All writes take place in a temporary root."""
from pathlib import Path
import json
import tempfile
import threading
import unittest

from analysis_jobs import AnalysisCancelled, AnalysisJobManager
import store_expansion as catalog
import store_expansion_runner as runner

A = "BV1KtWM68EvG"
B = "BV1R9476VEtY"
PLACE_URL = "https://map.360.cn/?pid=2c6633ae928b395c"


class StoreExpansionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.write = AnalysisJobManager._write
        self.backups = []
        self.write(self.root / "data/restaurants.json", [
            {"id": "original", "sourceVideoId": "BV1pCuH6dEGZ", "name": "原店", "address": "原路88号", "dishes": []},
        ])
        self.write(self.root / catalog.VIDEO_FILE, {
            "videos": {bv: {"id": bv, "title": title, "status": "multi", "multiUnresolved": True}
                       for bv, title in ((A, "合集"), (B, "复访"))},
            "inventory": {},
        })

    def sample(self, name="测试店", address="测试路30号"):
        return {"name": name, "province": "香港", "city": "香港", "address": address,
                "coordinates": {"latitude": 22.28, "longitude": 114.17, "system": "WGS84", "precision": "building", "url": PLACE_URL},
                "addressEvidence": {"url": PLACE_URL, "excerpt": address},
                "videos": [{"id": A, "identity": {"url": catalog.video_url(A) + "?t=15", "excerpt": "店招及门牌"}}]}

    def save(self, record):
        return catalog.save_store(self.root, "new", {"restaurant": record}, self.write, self.backups.append)

    def test_many_stores_per_video_and_repeat_visits(self):
        source = self.root / "data/restaurants.json"
        original = source.read_bytes()
        record = self.sample()
        record["videos"].append({"id": B, "identity": {"url": catalog.video_url(B), "excerpt": "同一地址复访"}})
        self.save(record)
        self.save(self.sample("另一分店", "测试路31号"))
        payload = catalog.snapshot(self.root)
        self.assertEqual(payload["counts"]["newStores"], 2)
        self.assertEqual(payload["counts"]["multiLinked"], 1)
        self.assertEqual(payload["counts"]["repeatVisits"], 1)
        self.assertIn("google.com/maps/dir", payload["restaurants"][0]["routeUrl"])
        self.assertEqual(source.read_bytes(), original)
        with self.assertRaises(catalog.ExpansionError) as caught:
            self.save(record)
        self.assertEqual(caught.exception.status, 409)

    def test_version_conflict_and_undo(self):
        record = self.save(self.sample())
        withdraw = {"version": record["version"], "action": "withdraw"}
        result = catalog.save_store(self.root, record["id"], withdraw, self.write, self.backups.append)
        self.assertEqual(catalog.snapshot(self.root)["counts"]["newStores"], 0)
        with self.assertRaises(catalog.ExpansionError) as caught:
            catalog.save_store(self.root, record["id"], withdraw, self.write, self.backups.append)
        self.assertEqual(caught.exception.status, 409)
        restored = catalog.save_store(self.root, record["id"], {"version": result["version"], "action": "restore"},
                                      self.write, self.backups.append)
        self.assertEqual(restored["status"], "located")
        self.assertEqual(restored["addressEvidence"], record["addressEvidence"])
        self.assertEqual(catalog.snapshot(self.root)["counts"]["newStores"], 1)

    def test_publish_only_single_store_address_preserves_formal_rows(self):
        source = self.root / "data/restaurants.json"
        original = source.read_bytes()
        multi = self.save(self.sample())
        with self.assertRaisesRegex(catalog.ExpansionError, "合集或多店"):
            catalog.save_store(self.root, multi["id"], {"version": multi["version"], "action": "publish-address"},
                               self.write, self.backups.append)
        doc = catalog.load_videos(self.root)
        doc["videos"][B].update(status="pending", multiUnresolved=False)
        self.write(self.root / catalog.VIDEO_FILE, doc)
        single = self.sample("单店", "测试路31号")
        single["videos"] = [{"id": B, "identity": {"url": catalog.video_url(B), "excerpt": "单店门牌"}}]
        store = self.save(single)
        body = {"version": store["version"], "action": "publish-address"}
        result = catalog.save_store(self.root, store["id"], body, self.write, self.backups.append)
        self.assertTrue(catalog.published_address(result))
        with self.assertRaises(catalog.ExpansionError) as caught:
            catalog.save_store(self.root, store["id"], body, self.write, self.backups.append)
        self.assertEqual(caught.exception.status, 409)
        payload = catalog.snapshot(self.root)
        self.assertEqual(payload["counts"]["publishedAddressStores"], 1)
        self.assertEqual(payload["counts"]["newStores"], 1)
        self.assertTrue(all(r.get("routeUrl") for r in payload["restaurants"]))
        self.assertIn(B, catalog.address_only_video_ids(self.root))
        self.assertEqual(source.read_bytes(), original)

    def test_prevent_generic_search_and_cross_video(self):
        for field, bad in (
            ("addressEvidence", {"url": "https://www.so.com/s?q=店铺", "excerpt": "测试路30号"}),
            ("videos", [{"id": A, "identity": {"url": catalog.video_url(B), "excerpt": "另一条视频"}}]),
            ("address", "香港"),
        ):
            with self.subTest(field=field), self.assertRaises(catalog.ExpansionError):
                self.save({**self.sample(), field: bad})

    def test_local_inventory_has_traceable_sources_and_no_legacy_veto(self):
        self.write(self.root / "work/_all-videos.json", {"videos": [{"id": A, "title": "旧标题"}], "fetchedAt": "2026-11-09"})
        self.write(self.root / "work/_space_videos_full.json", {A: {"id": A, "title": "许昌合集"}, B: {"id": B, "title": "店铺"}})
        self.write(self.root / "data/excluded-videos.json", [{"id": A, "title": "旧标题", "reason": "多店"}])
        doc = catalog.merge_local(self.root, {"videos": {}, "inventory": {}})
        self.assertEqual(len(doc["videos"]), 3)
        self.assertEqual(doc["videos"][A]["status"], "multi")
        self.assertEqual(doc["videos"][A]["legacyExclusion"], "多店")
        self.assertEqual(doc["videos"][A]["sources"]["work/_all-videos.json"], "2026-11-09")

    def test_deliberate_expansion_exclusion_survives_refresh(self):
        self.write(self.root / catalog.EXCLUSIONS_FILE, {A: "先前已移除"})
        doc = {"videos": {}, "inventory": {}}
        count = 1

        class Net:
            def call(self, path, args, signed=False):
                return {"list": {"vlist": [{"bvid": A, "title": "店铺合集"}]},
                        "page": {"pn": 1, "ps": 30, "count": count}}

        runner.inventory(self.root, doc, Net(), lambda: None, lambda *args: None, threading.Event(), refresh=True)
        self.assertEqual(doc["inventory"]["liveUnique"], count)
        self.assertEqual(doc["videos"][A]["status"], "excluded")
        self.assertEqual(doc["videos"][A]["reason"], "先前已移除")
        self.write(self.root / catalog.VIDEO_FILE, doc)
        with self.assertRaises(catalog.ExpansionError) as caught:
            self.save(self.sample())
        self.assertEqual(caught.exception.status, 409)

    def test_pagination_resumes_with_front_page_overlap(self):
        ids = [f"BV{i:010d}" for i in range(97)]
        rows = [{"bvid": bv, "title": bv} for bv in ids]
        document = {"videos": {}, "inventory": {}}

        class Net:
            def __init__(self, fail=None):
                self.calls = []
                self.fail = fail

            def call(self, path, args, signed=False):
                page = args["pn"]
                self.calls.append(page)
                if page == self.fail:
                    raise runner.bili.BilibiliError("网络中断")
                return {"list": {"vlist": rows[(page-1)*30:page*30]}, "page": {"pn": page, "ps": 30, "count": len(rows)}}

        with self.assertRaises(runner.bili.BilibiliError):
            runner.inventory(self.root, document, Net(4), lambda: None, lambda *a: None, threading.Event())
        self.assertEqual(document["inventory"]["failedPage"], 4)
        net = Net()
        runner.inventory(self.root, document, net, lambda: None, lambda *a: None, threading.Event())
        self.assertEqual(net.calls, [1, 2, 4])
        self.assertEqual(document["inventory"]["liveUnique"], 97)

    def test_cancel_then_resume_does_not_report_completed(self):
        event = threading.Event()
        event.set()
        doc = {"videos": {}, "inventory": {}}
        with self.assertRaises(AnalysisCancelled):
            runner.inventory(self.root, doc, None, lambda: None, lambda *a: None, event)
        self.assertEqual(doc["inventory"]["status"], "interrupted")

    def test_extract_viewer_comment_without_promoting_it(self):
        row = {"id": A, "url": catalog.video_url(A), "title": "许昌合集", "city": "许昌",
               "comments": {"rows": [
                   {"text": "为您指路：【一家店(分店)】", "url": catalog.video_url(A)+"#reply12", "uploader": False},
                   {"text": "建议下次去 店名：推荐店", "url": catalog.video_url(A)+"#reply13", "uploader": False},
               ]}}
        clues = runner.find_from_text(row, "许昌")
        self.assertEqual(len(clues), 1)
        self.assertEqual(clues[0][3], "comment")
        self.assertNotIn("推荐店", str(clues))

    def test_truncated_bilibili_response_can_be_retried(self):
        from http.client import IncompleteRead
        from unittest.mock import MagicMock, patch

        opener = MagicMock()
        response = opener.open.return_value.__enter__.return_value
        response.read.side_effect = IncompleteRead(b"partial")
        with patch("urllib.request.build_opener", return_value=opener), patch.object(runner.bili, "get_cookie", return_value=""):
            with self.assertRaisesRegex(runner.bili.BilibiliError, "连接 B 站失败"):
                runner.bili.api_json("/x/web-interface/nav")

    def test_provider_challenge_is_not_an_empty_match(self):
        with self.assertRaises(runner.AddressProviderBlocked):
            runner.parse_pois("<!DOCTYPE html><TITLE>访问异常页面</TITLE>")
        self.assertEqual(runner.parse_pois("<title>普通搜索结果</title>"), [])

    def test_map_recheck_retries_empty_cache_without_bilibili(self):
        row = {"id": A, "url": catalog.video_url(A), "title": "北京.特别农家酒楼 厨子探店",
               "titleName": "特别农家酒楼", "city": "北京", "status": "pending",
               "lookups": {"北京 特别农家酒楼": {"exact": [], "similar": []}}}
        calls = []

        def maps(query, event):
            calls.append(query)
            raise runner.AddressProviderBlocked("360 地图搜索要求验证")

        runner.process_video(self.root, row, None, threading.Event(), lambda *a: None,
                             lambda *a: self.fail("cannot place a blocked result"), maps, "map-recheck")
        self.assertEqual(calls, ["北京 特别农家酒楼"])
        self.assertIn("要求验证", row["mapLookupDeferred"])
        self.assertEqual(row["status"], "pending")
        self.assertEqual(row["lookups"], {})

    def test_dedicated_evidence_files_round_trip(self):
        doc = catalog.load_videos(self.root)
        row = doc["videos"][A]
        row["comments"] = {"rows": [{"text": "证据"}]}
        catalog.save_video_evidence(self.root, row, self.write)
        self.write(self.root / catalog.VIDEO_FILE, doc)
        self.assertNotIn("comments", catalog.snapshot(self.root)["videos"][0])
        self.assertEqual(catalog.get_video(self.root, A)["comments"]["rows"][0]["text"], "证据")


if __name__ == "__main__":
    unittest.main()

