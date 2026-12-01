"""End-to-end regression cases for visits, withdrawal replay and expansion eligibility."""
import threading
import unittest
from unittest.mock import patch

import rebuild_verified_data as rebuild
import restaurant_storage as storage
import store_expansion as catalog
import store_expansion_runner as runner
import test_update_flow as flow


class StoreIdentityTests(unittest.TestCase):
    def setUp(self):
        self.case = flow.FlowTests()
        self.case.setUp()
        self.addCleanup(self.case.tearDown)
        self.root = self.case.root

    def draft(self, bv):
        body = self.case.draft()
        body["video"].update(id=bv, url=catalog.video_url(bv))
        return body

    def test_repeat_visit_and_branch(self):
        first = self.draft(flow.VID)
        second = self.draft("BV1YT4y1p7ne")
        for body in (first, second):
            body["restaurant"]["repeatVisits"] = [{"id": "spoofed"}]
        self.assertEqual(self.case.post("/api/confirm", first)[0], 200)
        original = self.case.load("restaurants.json")[0]
        status, conflict = self.case.post("/api/confirm", second)
        self.assertEqual((status, conflict["code"]), (409, "repeat-visit"))
        self.assertEqual(self.case.load("restaurants.json"), [original])
        second["linkVisitTo"] = conflict["storeId"]
        for duplicate in (False, True):
            status, response = self.case.post("/api/confirm", second)
            self.assertEqual((status, response["repeatVisit"], response["duplicate"]), (200, True, duplicate))
        rows = self.case.get("/data/restaurants.json")[1]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["dishes"], original["dishes"])
        self.assertEqual([v["id"] for v in rows[0]["repeatVisits"]], [second["video"]["id"]])
        self.assertIn(second["video"]["id"], flow.server.known_video_ids())
        third = self.draft("BV14XtredEze")
        third["restaurant"]["address"] += " 另一分店"
        self.assertEqual(self.case.post("/api/confirm", third)[0], 200)
        self.assertEqual(len(self.case.load("restaurants.json")), 2)

    def test_withdrawal_survives_recovery_and_two_rebuilds(self):
        draft = self.draft(flow.VID)
        self.assertEqual(self.case.post("/api/confirm", draft)[0], 200)
        row = self.case.load("restaurants.json")[0]
        self.case.save("discovered-videos.json", [draft["video"]])
        self.case.save("address-verifications.json", {flow.VID: draft["restaurant"]})
        write = storage.write_json
        def interrupt(path, value):
            if path.name == storage.WITHDRAWALS:
                raise OSError("fixture interruption")
            write(path, value)
        with patch.object(storage, "write_json", interrupt), self.assertRaises(OSError):
            storage.save_restaurants(self.root, [])
        self.assertTrue(storage.recover(self.root))
        self.assertFalse(storage.recover(self.root))
        with patch.multiple(rebuild, ROOT=self.root, RESULTS=self.root/"analysis-results",
                            ADDRESS_FILE=self.root/"data/address-verifications.json",
                            EXCLUDED_FILE=self.root/"data/excluded-videos.json"):
            for _ in range(2):
                self.assertEqual(rebuild.build()[0], [])
            storage.save_restaurants(self.root, [row])
            self.assertEqual(storage.withdrawn_ids(self.root), set())
            self.assertEqual([r["sourceVideoId"] for r in rebuild.build()[0]], [flow.VID])

    def test_rebuild_reports_disputed_address_without_losing_manual_fields(self):
        draft = self.draft(flow.VID)
        self.assertEqual(self.case.post("/api/confirm", draft)[0], 200)
        row = self.case.load("restaurants.json")[0]
        self.case.save("discovered-videos.json", [draft["video"]])
        verified = {k: row[k] for k in ("name", "province", "city", "address", "latitude", "longitude")}
        self.case.save("address-verifications.json", {flow.VID: verified})
        with patch.multiple(rebuild, ROOT=self.root, RESULTS=self.root/"analysis-results",
                            ADDRESS_FILE=self.root/"data/address-verifications.json",
                            EXCLUDED_FILE=self.root/"data/excluded-videos.json"):
            self.assertEqual(rebuild.build()[1]["_meta"]["addressConflicts"], {})
            verified["address"] += " revised"
            self.case.save("extra-address-verifications.json", {flow.VID: verified})
            for _ in range(2):
                rows, index, _ = rebuild.build()
                self.assertEqual(rows, [row])
                self.assertEqual(index["_meta"]["addressConflicts"], {flow.VID: {
                    "address": {"verification": verified["address"], "confirmed": row["address"]}}})
            storage.save_restaurants(self.root, [dict(row, address=verified["address"])])
            self.assertEqual(rebuild.build()[1]["_meta"]["addressConflicts"], {})

    def test_old_reader_cannot_undo_review(self):
        self.assertEqual(self.case.post("/api/confirm", self.draft(flow.VID))[0], 200)
        row = self.case.load("restaurants.json")[0]
        body = {"expectedVersion": flow.server.restaurant_version(row), "expectedReviewRevision": None}
        route = f"/api/restaurants/{flow.VID}/review-state"
        code, confirmed = self.case.post(route, dict(body, state="completed"))
        self.assertEqual(code, 200)
        self.assertEqual(self.case.post(route, dict(body, state="pending"))[0], 409)
        revision = confirmed["reviewProgress"]["revision"]
        code, reopened = self.case.post(route, dict(body, state="pending", expectedReviewRevision=revision))
        self.assertEqual(code, 200)
        stale_save = dict(body, completeReview=True, dishes=[], expectedReviewRevision=revision)
        self.assertEqual(self.case.post(f"/api/restaurants/{flow.VID}/dishes", stale_save)[0], 409)
        self.assertEqual(self.case.load("dish-review-progress.json")[flow.VID], reopened["reviewProgress"])

    def test_published_address_detail_and_queue(self):
        bv = flow.VID
        video = dict(flow.VIDEO, status="pending", sources={})
        self.case.save("store-expansion-videos.json", {"videos": {bv: video}, "inventory": {}})
        self.case.save("store-expansion-restaurants.json", {"restaurants": {"addr": {
            "id": "addr", "status": "published", "publicationKind": "address-only",
            "name": "测试门店", "province": "北京", "coordinates": {"longitude": 116, "latitude": 39, "system": "WGS84"},
            "videos": [{"id": bv}]}}})
        detail = self.case.get("/api/store-expansion/videos/"+bv)[1]
        self.assertEqual((detail["processingStatus"], detail["status"]), ("pending", "published"))
        self.assertEqual(self.case.get("/api/store-expansion")[1]["videos"][0]["status"], detail["status"])
        with patch.object(runner, "Bilibili"), patch.object(runner, "process_video") as process:
            runner.execute(self.root, "addresses", storage.write_json, lambda p: None,
                           threading.RLock(), lambda *a, **kw: None, threading.Event())
            process.assert_not_called()
