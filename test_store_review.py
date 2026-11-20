"""Store-level review drafts: readable, ranked, and never published."""
import json
import tempfile
import unittest
from pathlib import Path

import overall_reviews as reviews
from store_review import paragraph, score, summarize

BV = "BV1DEEX61EJm"


def segment(*texts, start=0.0, end=0.0):
    return {"startTime": start, "endTime": end,
            "sentences": [{"text": text, "startTime": start, "endTime": end} for text in texts]}


SHOP_LEVEL = segment("这一顿是189", "人均大几十块钱，我觉得有点贵", "但是一想上海这个城市的消费", "总体来说是高开低走")
DISH_ONLY = segment("这个肉很嫩", "口感也不错", "咸淡正好")


class ParagraphTests(unittest.TestCase):
    def test_clauses_are_joined_into_one_paragraph(self):
        self.assertEqual(paragraph(["这一顿是189", "人均大几十块钱"]), "这一顿是189，人均大几十块钱。")

    def test_existing_punctuation_is_not_doubled(self):
        self.assertEqual(paragraph(["真不便宜。", "下次还来"]), "真不便宜。下次还来。")

    def test_empty_gives_empty(self):
        self.assertEqual(paragraph([]), "")

    def test_text_is_not_rewritten(self):
        out = paragraph(["人均五十", "还行吧"])
        self.assertIn("人均五十", out)
        self.assertIn("还行吧", out)


class ScoringTests(unittest.TestCase):
    def test_store_level_beats_dish_level(self):
        self.assertGreater(score(SHOP_LEVEL)["score"], score(DISH_ONLY)["score"])

    def test_dish_only_is_penalised_for_saying_nothing_about_the_shop(self):
        self.assertIn("只谈单道菜", score(DISH_ONLY)["reasons"])

    def test_shop_reasons_name_what_was_said(self):
        reasons = "；".join(score(SHOP_LEVEL)["reasons"])
        self.assertIn("消费", reasons)


class SummarizeTests(unittest.TestCase):
    def test_picks_the_shop_level_window_over_the_dish_window(self):
        best = summarize({"candidates": [SHOP_LEVEL, DISH_ONLY]})
        self.assertIn("人均", best["text"])
        self.assertNotIn("这个肉很嫩", best["text"])

    def test_one_liners_get_no_draft(self):
        self.assertIsNone(summarize({"candidates": [segment("还行", "可以")]}))

    def test_no_candidates_get_no_draft(self):
        self.assertIsNone(summarize({"candidates": []}))

    def test_draft_is_marked_as_candidate(self):
        self.assertEqual(summarize({"candidates": [SHOP_LEVEL]})["status"], "candidate")


class DecorateTests(unittest.TestCase):
    """The map may show a draft, but the record must stay unverified."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "data").mkdir()
        self.store = dict(id="video-" + BV, sourceVideoId=BV, name="Store", review="Legacy")

    def write(self, records):
        (self.root / "data" / "store-overall-reviews.json").write_text(
            json.dumps({"schemaVersion": 1, "records": records}, ensure_ascii=False), encoding="utf-8")

    def test_unverified_record_gets_a_draft_but_no_quote(self):
        self.write({BV: {"version": 1, "status": "needs-verification", "segments": [], "candidates": [SHOP_LEVEL]}})
        row = reviews.decorate_restaurants(self.root, [self.store])[0]
        self.assertEqual(row["review"], "")
        self.assertEqual(row["overallReviewStatus"], "needs-verification")
        self.assertIn("人均", row["reviewDraft"]["text"])

    def test_verified_record_has_no_draft(self):
        body = dict(version=1, status="verified",
                    segments=[dict(startTime=1, endTime=4, sentences=[
                        dict(text="Actual words", startTime=1, endTime=3, reviewed=True,
                             evidence=dict(sourceVideoId=BV))])],
                    checkedRanges=[dict(sourceVideoId=BV, startTime=0, endTime=5)],
                    verification=dict(method="text-transcript", confirmed=True))
        self.write({BV: body})
        row = reviews.decorate_restaurants(self.root, [self.store])[0]
        self.assertNotIn("reviewDraft", row)
        self.assertEqual(row["review"], "Actual words")


if __name__ == "__main__":
    unittest.main()
