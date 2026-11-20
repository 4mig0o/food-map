import json
import tempfile
import unittest
from pathlib import Path

from evidence_buckets import (ANCHORS, anchor_combo, anchors_of, build, has_anchor,
                             name_frame, normalise_reason)
from refresh_cached_dishes import (diff_of, eligibility, provenance, rebuild, summarise)
from video_analyzer import ANALYSIS_VERSION, scaled_frame_height


def detail(time=10.0, face=0.0, image="frame.jpg"):
    return {"time": time, "kind": "detail-candidate", "faceRatio": face, "image": image}


def person(time=10.0, face=0.12, image="frame.jpg"):
    return {"time": time, "kind": "person-shot", "faceRatio": face, "image": image}


def cand(name="炒鸡", tier="clue", price=None, basis="standalone-label", time=10.0,
         frames=None, image=None, key=None, source="ocr"):
    return {"name": name, "baseName": name, "reviewTier": tier, "price": price,
            "nameBasis": basis, "nameEvidenceTime": time,
            "nameEvidence": name, "sourceTime": time, "evidenceSource": source,
            "imageCandidates": frames or [], "image": image,
            "dedupKey": key or f"{name}|{time}"}


class AnchorTests(unittest.TestCase):
    def test_price_alone_is_an_anchor(self):
        current = anchors_of(cand(price=78))
        self.assertTrue(current["price"])
        self.assertFalse(current["layout"], "layout stays reserved for the table channel")
        self.assertEqual(anchor_combo(current), "price")

    def test_visual_anchor_needs_detail_frame_without_face(self):
        self.assertTrue(anchors_of(cand(frames=[detail()]))["visual"])
        self.assertFalse(anchors_of(cand(frames=[person()]))["visual"])
        self.assertFalse(anchors_of(cand(frames=[detail(face=0.05)]))["visual"])

    def test_frame_far_from_the_name_does_not_count(self):
        self.assertIsNone(name_frame(cand(time=10.0, frames=[detail(time=13.0)])))
        self.assertIsNotNone(name_frame(cand(time=10.0, frames=[detail(time=10.5)])))

    def test_scored_frame_wins_over_an_unscored_one_at_the_same_distance(self):
        unscored = {"time": 9.8, "image": "a.jpg"}
        frame = name_frame(cand(time=10.0, frames=[unscored, detail(time=10.2)]))
        self.assertEqual(frame["kind"], "detail-candidate")

    def test_introduced_label_is_an_anchor(self):
        self.assertTrue(anchors_of(cand(basis="introduced-label"))["introduced"])

    def test_no_anchor_candidate(self):
        current = anchors_of(cand(frames=[person()]))
        self.assertFalse(has_anchor(current))
        self.assertEqual(anchor_combo(current), "none")


class StoredBorrowTests(unittest.TestCase):
    def test_replay_without_scoring_borrows_the_published_frame(self):
        replay = cand(key="k1", frames=[{"time": 10.0, "image": "a.jpg"}])
        published = cand(key="k1", frames=[detail()])
        current = anchors_of(replay, published)
        self.assertTrue(current["visual"])
        self.assertEqual(current["visualSource"], "stored")

    def test_own_scored_frame_wins_when_present(self):
        current = anchors_of(cand(frames=[detail()]), cand(frames=[person()]))
        self.assertTrue(current["visual"])
        self.assertEqual(current["visualSource"], "own")

    def test_illustration_counts_the_published_picture_only(self):
        # a replay always has the observation frame; the queue only ships curated images
        rows = [cand(key="k1", frames=[detail()], image="raw.jpg"),
                cand(key="k2", name="甲鱼", frames=[detail()], image="raw.jpg")]
        stored = [{"dedupKey": "k1", "image": "curated.jpg"},
                  {"dedupKey": "k2", "image": ""}]
        buckets, _ = build(rows, stored=stored)
        self.assertEqual(buckets["illustrated"], 1)
        # without a published index the raw frame answers it
        buckets, _ = build(rows)
        self.assertEqual(buckets["illustrated"], 2)


class BuildTests(unittest.TestCase):
    def filtered(self, reason, count=1):
        return [{"reason": reason, "text": f"t{index}"} for index in range(count)]

    def test_routing_counts_every_candidate_exactly_once(self):
        rows = [cand(name="炒鸡", tier="candidate", price=78),
                cand(name="蒸钵鸡", key="k2", frames=[detail()]),
                cand(name="网红店", key="k3", frames=[person()])]
        buckets, pool = build(rows)
        self.assertEqual(buckets["outcomes"], {"candidate": 1, "clue": 2})
        self.assertEqual(buckets["priced"], 1)
        self.assertEqual(buckets["clueWithoutAnyAnchor"], 1)
        self.assertEqual(buckets["narrativePoolSize"], 1)
        self.assertEqual(len(pool), 1)
        self.assertEqual(pool[0]["name"], "网红店")
        self.assertEqual(pool[0]["reason"], "no-structural-anchor")
        self.assertEqual(sum(buckets["anchors"][key] for key in ANCHORS + ("none",)), 3)

    def test_crosstab_keeps_the_anchor_combination(self):
        rows = [cand(name="炒鸡", tier="candidate", price=78, frames=[detail()]),
                cand(name="甲鱼", key="k2", frames=[person()])]
        buckets, _ = build(rows)
        self.assertEqual(buckets["crosstab"]["candidate"]["price+visual"], 1)
        self.assertEqual(buckets["crosstab"]["clue"]["none"], 1)

    def test_menu_and_signage_drops_are_counted_separately(self):
        buckets, _ = build([cand()], filtered=self.filtered("menu-price-layout", 3)
                           + self.filtered("menu-aligned-price-and-label-columns", 2)
                           + self.filtered("signage-not-order"))
        self.assertEqual(buckets["dropped"]["menu"], 5)
        self.assertEqual(buckets["dropped"]["signage"], 1)

    def test_per_line_review_notes_collapse_to_one_bucket(self):
        # a reviewed overlay writes a unique sentence per retired line
        notes = self.filtered("audit-reviewed-exclusion: 100.25秒广告段：花旗参固体饮料，不是本店菜", 4)
        buckets, _ = build([cand()], filtered=notes)
        self.assertEqual(buckets["dropped"]["reasons"], {"audit-reviewed-exclusion": 4})

    def test_empty_video_reports_zeros(self):
        buckets, pool = build([])
        self.assertEqual(buckets["outcomes"], {"candidate": 0, "clue": 0})
        self.assertEqual(buckets["narrativePoolSize"], 0)
        self.assertEqual(pool, [])

    def test_records_are_tallied_by_source(self):
        records = [{"source": "ocr"}, {"source": "bilibili-subtitle"}, {"source": "speech"},
                   {"source": "danmaku"}]
        buckets, _ = build([], records=records)
        self.assertEqual(buckets["records"],
                         {"ocr": 1, "bilibili-subtitle": 1, "speech": 1, "other": 1})


class NormaliseReasonTests(unittest.TestCase):
    def test_review_notes_collapse(self):
        self.assertEqual(normalise_reason("audit-reviewed-exclusion: 1.0秒…"),
                         "audit-reviewed-exclusion")

    def test_rule_reasons_are_kept(self):
        self.assertEqual(normalise_reason("menu-price-layout"), "menu-price-layout")
        self.assertEqual(normalise_reason(""), "")
        self.assertEqual(normalise_reason(None), "")


class ReplayHarnessTests(unittest.TestCase):
    def cache(self, root):
        data = {
            "analysisComplete": True,
            "analysisVersion": "test",
            "screenshots": ["shot.jpg"],
            "fields": {"name": "达达炒鸡"},
            "media": {"width": 1080, "height": 1920},
            "ocr": {"items": [{"time": 10.0, "image": "shot.jpg", "subtitleLines": [
                {"text": "炒鸡", "score": 0.9, "box": [[100, 800], [200, 800], [200, 850], [100, 850]]}]}]},
            "subtitle": {"status": "unverified", "usableForDishes": False, "cues": []},
            "dishCandidates": [],
        }
        (root / "analysis-results").mkdir(parents=True, exist_ok=True)
        path = root / "analysis-results" / "BVtest.json"
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        (root / "shot.jpg").write_bytes(b"jpg")
        return path, data

    def test_rebuild_turns_cached_lines_into_timed_records(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            _, data = self.cache(root)
            records, visual = rebuild(data)
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0]["source"], "ocr")
            self.assertEqual(records[0]["time"], 10.0)
            self.assertEqual(visual[0]["frameHeight"], scaled_frame_height(data["media"]))

    def test_unusable_subtitle_cues_are_not_replayed(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            _, data = self.cache(root)
            data["subtitle"] = {"status": "unverified", "usableForDishes": False,
                               "cues": [{"time": 1.0, "text": "炒鸡"}]}
            records, _ = rebuild(data)
            self.assertFalse([row for row in records if row["source"] == "bilibili-subtitle"])

    def test_signature_tracks_exactly_what_a_rule_change_moves(self):
        before = [cand(name="炒鸡", tier="clue", price=78)]
        after = [cand(name="炒鸡", tier="candidate", price=78)]
        difference = diff_of(before, after)
        self.assertFalse(difference["identical"])
        self.assertEqual(difference["addedCount"], 1)
        self.assertEqual(difference["removedCount"], 1)

    def test_summary_and_eligibility(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path, data = self.cache(root)
            self.assertEqual(eligibility(root, data, path), "")
            self.assertEqual(summarise([cand(tier="clue", image="x.jpg")]),
                             {"total": 1, "clue": 1, "priced": 0, "illustrated": 1})
            data["analysisComplete"] = False
            self.assertEqual(eligibility(root, data, path), "incomplete")

    def test_provenance_separates_overlay_from_regression(self):
        self.assertEqual(provenance({"analysisVersion": "test"},
                                    [{"reason": "audit-reviewed-exclusion: x"}])[0],
                         "review-overlay")
        self.assertEqual(provenance({"analysisVersion": "older"}, [])[0], "stale-version")
        self.assertEqual(provenance({"analysisVersion": ANALYSIS_VERSION}, [])[0], "extractor")


if __name__ == "__main__":
    unittest.main()
