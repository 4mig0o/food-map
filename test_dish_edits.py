"""Regression tests for lossless incremental review saves and the visitor snapshot."""
import json
from contextlib import ExitStack
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image

import server


class DishEdits(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.object(server, "ROOT", self.root))
        stack.enter_context(patch.object(server, "job_manager_for", return_value=Mock(active_for_video=lambda _: False)))
        self.video = "BV14J4m1479M"
        image = self.root / "analysis-work" / self.video / "frame.jpg"
        image.parent.mkdir(parents=True)
        Image.new("RGB", (12, 12)).save(image)
        self.path = self.root / "data/restaurants.json"
        self.path.parent.mkdir()
        self.path.with_name("confirmed-restaurants.json").write_text("{}")
        self.dish = dict(name="虾饺", variant="一份", price=96, priceCurrency="HKD", priceTime=1,
                         priceStatus="known", priceBasis="video-quoted", priceEvidence="一份96港币",
                         priceObservations=[dict(price=32, currency="HKD", evidence="一个32港币", time=2)],
                         evidence="虾饺一份", sourceTime=1, image=image.relative_to(self.root).as_posix(),
                         verificationStatus="verified", legacy=True)
        self.dish["images"] = [self.dish["image"]]
        self.ref = dict(index=0, digest=server.restaurant_version(self.dish))
        self.row = dict(name="临时测试店", sourceVideoId=self.video, id="video-" + self.video,
                        province="香港", city="香港", address="临时地址", dishes=[self.dish])
        self.reset()

    def reset(self):
        self.path.write_text(json.dumps([self.row]), encoding="utf8")
        self.version = server.restaurant_version(self.row)

    def save(self, **kwargs):
        return server.update_restaurant_dishes(self.video, dict(expectedVersion=self.version, **kwargs))[0]

    def change(self, **kwargs):
        return self.save(dishes=[kwargs], edits=[dict(self.ref, item=0)])

    def saved(self):
        return json.loads(self.path.read_text("utf8"))[0]["dishes"]

    def test_noop_and_legacy_guard(self):
        before = self.path.read_bytes()
        self.assertEqual(self.save(dishes=[], edits=[]), 200)
        self.assertEqual(self.save(dishes=[]), 409)
        self.assertEqual(self.save(dishes=[{}], edits=[]), 400)
        self.assertEqual(self.save(dishes=[dict(description="x")], edits=[dict(self.ref, item=0, digest="bad")]), 409)
        self.assertFalse(self.path.with_name("dish-review-history.json").exists())
        self.assertEqual(self.path.read_bytes(), before)

    def test_explicit_last_removal(self):
        intent = dict(self.ref, remove=True)
        self.assertEqual(self.save(dishes=[], edits=[intent]), 400)
        self.assertEqual(self.save(dishes=[], edits=[intent], noEvidence=True), 200)
        self.assertEqual(self.saved(), [])
        history = json.loads(self.path.with_name("dish-review-history.json").read_text("utf8"))
        self.assertEqual(history[self.video][-1]["dishes"], [self.dish])

    def test_simultaneous_edits_preserve_other_fields_and_pending_row(self):
        pending = dict(self.dish, name="待确认", verificationStatus="needs-review")
        self.row["dishes"].append(pending)
        self.reset()
        self.assertEqual(self.save(dishes=[], edits=[], completeReview=True, expectedReviewRevision=None), 400)
        with ThreadPoolExecutor(2) as pool:
            result = list(pool.map(lambda s: self.change(description=s), ["甲", "乙"]))
        self.assertEqual(sorted(result), [200, 409])
        first, second = self.saved()
        self.assertIn(first.pop("description"), ["甲", "乙"])
        self.assertEqual(first, self.dish)
        self.assertEqual(second, pending)

    def test_price_adoption_preserves_context(self):
        more = dict(price=86, currency="CNY", time=3, evidence="86人民币")
        self.assertEqual(self.change(price=86, priceCurrency="CNY", priceObservations=[more],
                                     priceEvidence="86人民币", priceTime=3), 200)
        saved = self.saved()[0]
        self.assertEqual(saved["priceObservations"], self.dish["priceObservations"] + [more])
        self.assertEqual(saved["images"], self.dish["images"])
        self.assertEqual(saved["variant"], self.dish["variant"])

    def test_snapshot_refresh_and_singleflight(self):
        media = self.root / "analysis-results" / (self.video + ".json")
        media.parent.mkdir()
        with patch.object(server, "_visitor_cache", None), patch.object(
                server, "visitor_evidence", return_value=[media]), patch.object(
                server, "visitor_stores", return_value=[{"name":"A"}]) as build:
            with ThreadPoolExecutor(4) as pool:
                values = list(pool.map(server.visitor_payload, [self.root] * 4))
            self.assertEqual(len(set(values)), 1)
            build.assert_called_once()
            for path in (media, *server.visitor_inputs(self.root)):
                path.write_text('{"revision": 123}')
                server.visitor_payload(self.root)
            self.assertEqual(build.call_count, 6)

    def test_duration_refreshes_when_analysis_changes(self):
        path = self.root / "test.json"
        for duration in (1, 123):
            path.write_text(json.dumps({"media": {"duration": duration}}))
            reviews = server.overall_reviews
            self.assertEqual(reviews.indexed_duration(path, reviews.file_revision(path)), duration)
