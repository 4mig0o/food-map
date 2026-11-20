import json
from pathlib import Path
import tempfile
import unittest

from export_store_expansion_report import check_protection, protected_records
from migrate_historical_map import (
    apply_batch,
    bangkok_repair,
    coordinate_patch,
    image_time_matches,
    preview,
    read,
    version,
)

BV = "BV1p64y1X7WN"
OTHER_BV = "BV1HG4y1d7cN"


class HistoricalMapMigrationTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.official = {
            "sourceVideoId": BV, "name": "小馆（后海店）", "province": "北京",
            "city": "北京", "address": "甲2号", "longitude": 116.393101, "latitude": 39.939526,
            "coordinateSystem": "unknown",
            "dishes": [{"name": "凉拌牛蹄筋", "priceStatus": "not_mentioned", "priceCurrency": "CNY"}],
        }
        self.expansion = {
            "id": "correct", "version": 2, "name": "小馆（后海店）", "province": "北京",
            "city": "北京", "address": "甲2号", "status": "published",
            "videos": [{"id": BV, "identity": {"excerpt": "原视频", "url": f"https://www.bilibili.com/video/{BV}"}}],
            "coordinates": {"longitude": 116.393101, "latitude": 39.939526, "system": "GCJ-02",
                            "precision": "shop", "url": "https://ditu.amap.com/place/B0FFIJUWPF"},
            "addressEvidence": {"excerpt": "甲2号", "url": "https://ditu.amap.com/place/B0FFIJUWPF"},
        }
        self.write("data/restaurants.json", [self.official])
        self.write("data/confirmed-restaurants.json", {BV: self.official})
        self.write("data/store-expansion-restaurants.json", {"restaurants": {"correct": self.expansion}})
        self.write("data/dish-review-progress.json", {BV: {"state": "completed", "dishVersion": version(self.official)}})
        self.write("data/review-completion-intents.json", {BV: version(self.official)})
        self.write("data/store-overall-reviews.json", {"records": {BV: {"status": "verified", "segments": ["好吃"]}}})

    def write(self, relative_path, document):
        target = self.root / relative_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")

    def load(self, relative_path):
        return read(self.root / relative_path)

    def test_paired_batch_apply_retry_and_revert(self):
        manifest = preview(self.root)
        self.assertEqual([group["bv"] for group in manifest["groups"]], [BV])
        result = apply_batch(self.root, manifest)
        self.assertEqual(result["applied"], [BV])
        after = self.load("data/restaurants.json")[0]
        self.assertEqual(after["coordinateSystem"], "gcj02")
        self.assertEqual(after["coordinateSourceUrl"], self.expansion["coordinates"]["url"])
        self.assertEqual(after["longitude"], self.official["longitude"])
        self.assertIsNone(after["dishes"][0]["priceCurrency"])
        self.assertEqual(self.load("data/confirmed-restaurants.json")[BV], after)
        self.assertEqual(self.load("data/dish-review-progress.json")[BV]["dishVersion"], version(after))
        self.assertEqual(self.load("data/review-completion-intents.json")[BV], version(after))
        self.assertEqual(apply_batch(self.root, manifest)["alreadyApplied"], [BV])
        self.assertEqual(apply_batch(self.root, manifest, reverse=True)["applied"], [BV])
        self.assertEqual(self.load("data/restaurants.json")[0], self.official)
        self.assertEqual(self.load("data/dish-review-progress.json")[BV]["dishVersion"], version(self.official))

    def test_changed_location_source_or_official_row_conflicts(self):
        manifest = preview(self.root)
        self.expansion["coordinates"]["precision"] = "building"
        self.write("data/store-expansion-restaurants.json", {"restaurants": {"correct": self.expansion}})
        self.assertEqual(apply_batch(self.root, manifest)["conflicts"], [BV])
        manifest = preview(self.root)
        self.official["address"] = "甲3号"
        self.write("data/restaurants.json", [self.official])
        self.assertEqual(apply_batch(self.root, manifest)["conflicts"], [BV])
        self.assertEqual(self.load("data/restaurants.json")[0]["address"], "甲3号")

    def test_exact_branch_decides_stale_duplicate_statuses(self):
        correct = dict(self.expansion, status="withdrawn")
        stale = dict(self.expansion, id="stale", address="乙2号")
        self.write("data/store-expansion-restaurants.json", {"restaurants": {"correct": correct, "stale": stale}})
        manifest = preview(self.root)
        self.assertEqual(apply_batch(self.root, manifest)["applied"], [BV])
        rows = self.load("data/store-expansion-restaurants.json")["restaurants"]
        self.assertEqual(rows["correct"]["status"], "published")
        self.assertEqual(rows["stale"]["status"], "withdrawn")
        self.assertEqual(rows["stale"]["history"][0]["address"], "乙2号")
        self.assertEqual(apply_batch(self.root, manifest, reverse=True)["applied"], [BV])
        rows = self.load("data/store-expansion-restaurants.json")["restaurants"]
        self.assertEqual(rows, {"correct": correct, "stale": stale})

    def test_repeat_visit_with_existing_publication_is_reviewed_per_video(self):
        self.expansion["videos"].append({"id": OTHER_BV, "identity": {"excerpt": "另一条探店视频"}})
        self.write("data/store-expansion-restaurants.json", {"restaurants": {"correct": self.expansion}})
        manifest = preview(self.root, {OTHER_BV})
        self.assertEqual(manifest["groups"], [])
        row = manifest["manualReview"][0]
        self.assertEqual((row["issue"], row["bv"], row["publishedBVs"]), ("repeat-visit-candidate", OTHER_BV, [BV]))

    def test_coordinate_backfill_rejects_ambiguous_provider_and_moved_point(self):
        approximate = dict(self.expansion["coordinates"], url="https://gs.ctrip.com/store/3")
        self.assertEqual(coordinate_patch(self.official, dict(self.expansion, coordinates=approximate)), {})
        moved = dict(self.expansion["coordinates"], longitude=116.400)
        self.assertEqual(coordinate_patch(self.official, dict(self.expansion, coordinates=moved)), {})

    def test_hash_matching_keeps_real_zero_and_reports_multiple_frames(self):
        asset = Path("assets/images/analysis") / BV / "dish.jpg"
        frame_base = Path("analysis-work") / BV
        first, second = frame_base / "frame1.jpg", frame_base / "frame2.jpg"
        for relative in (asset, first, second):
            path = self.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"same data")
        frames = [{"image": first.as_posix(), "time": 0}, {"image": second.as_posix(), "time": 0}]
        self.write(frame_base / "timeline-frames.json", {"frames": frames})
        self.official["dishes"][0].update(image=asset.as_posix(), sourceTime=12)
        self.write("data/restaurants.json", [self.official])
        manifest = preview(self.root)
        self.assertEqual(manifest["groups"][0]["changes"][0]["after"]["dishes"][0]["imageTime"], 0)
        frames[1]["time"] = 2
        self.write(frame_base / "timeline-frames.json", {"frames": frames})
        self.assertEqual(set(image_time_matches(self.root, BV, self.official["dishes"])[0]), {0, 2})
        manifest = preview(self.root)
        self.assertNotIn("imageTime", manifest["groups"][0]["changes"][0]["after"]["dishes"][0])
        self.assertIn("multiple-matching-frame-times", manifest["manualReview"][0]["issues"])

    def test_original_quote_preserved_separately_from_conversion(self):
        dish = {"name": "扇贝", "priceStatus": "known", "price": 550, "priceCurrency": "CNY",
                "priceEvidence": "扇贝550泰铢", "priceObservations": [{"price": 550, "currency": "CNY",
                    "evidence": "扇贝550泰铢"}, {"price": 100, "currency": "CNY", "evidence": "折合100元"}]}
        context = [(65, "这个扇贝是550泰铢", "ocr.json")]
        self.assertIsNone(bangkok_repair("BV1H4LD6QEgb", dish, []))
        quote = bangkok_repair("BV1H4LD6QEgb", dish, context)
        self.assertEqual(quote["time"], 65)
        self.assertEqual(dish["priceCurrency"], "THB")
        self.assertEqual([row["currency"] for row in dish["priceObservations"]], ["THB", "CNY"])

    def test_record_level_protection_allows_additions_and_flags_deleted_or_rewritten_records(self):
        expected = protected_records(self.root)
        self.write("data/restaurants.json", [self.official, {"sourceVideoId": OTHER_BV, "dishes": []}])
        reviews = self.load("data/store-overall-reviews.json")
        reviews["records"][OTHER_BV] = {"status": "verified", "segments": ["新增记录"]}
        self.write("data/store-overall-reviews.json", reviews)
        self.assertEqual(check_protection(expected, protected_records(self.root)), [])
        self.official["dishes"].clear()
        self.write("data/restaurants.json", [self.official])
        del reviews["records"][BV]
        self.write("data/store-overall-reviews.json", reviews)
        self.assertEqual(check_protection(expected, protected_records(self.root)),
                         [f"completedDishes:{BV}", f"verifiedReviews:{BV}"])


if __name__ == "__main__":
    unittest.main()
