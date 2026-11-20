import unittest

from dish_tier import anchors, classify, kept, layout_anchor, picture, settle, summarize


def candidate(name, price=None, time=10.0, frames=(), basis=None, variant=""):
    return {
        "name": name, "baseName": name, "variant": variant, "dedupKey": name + "|" + variant,
        "price": price, "nameEvidenceTime": time, "nameBasis": basis,
        "imageCandidates": [{"image": "f%d.jpg" % index, "time": moment, "kind": kind,
                             "faceRatio": face}
                            for index, (moment, kind, face) in enumerate(frames)],
    }


def window(first, last, rows):
    return {"firstTime": first, "lastTime": last,
            "rows": [{"label": label, "price": price} for label, price in rows]}


DETAIL = ("detail-candidate", 0.0)
PERSON = ("person-shot", 0.08)


class PictureTests(unittest.TestCase):
    def test_faceless_detail_frame_counts(self):
        self.assertTrue(picture(candidate("烧饼", time=10.0, frames=[(10.0, *DETAIL)])))

    def test_zero_face_ratio_is_a_reading_not_a_missing_value(self):
        # `0 or 1` would turn a faceless frame into "unknown"; that bug cost 624 rows
        self.assertIs(picture(candidate("烧饼", time=10.0, frames=[(10.5, *DETAIL)])), True)

    def test_person_shot_is_not_a_picture(self):
        self.assertIs(picture(candidate("烧饼", time=10.0, frames=[(10.0, *PERSON)])), False)

    def test_a_picture_next_to_the_caption_still_counts(self):
        # 麻酱烧饼: caption frame is a person shot, 0.5 s later the dish is on screen
        frames = [(10.0, *PERSON), (10.5, *DETAIL)]
        self.assertTrue(picture(candidate("麻酱烧饼", time=10.0, frames=frames)))

    def test_a_picture_far_away_does_not_count(self):
        frames = [(10.0, *PERSON), (16.0, *DETAIL)]
        self.assertFalse(picture(candidate("烧饼", time=10.0, frames=frames)))

    def test_unscored_frames_are_unknown_not_absent(self):
        self.assertIsNone(picture(candidate("烧饼", time=10.0, frames=[(10.0, None, None)])))

    def test_no_frames_at_all_is_unknown(self):
        self.assertIsNone(picture(candidate("烧饼", time=10.0)))

    def test_scored_video_with_no_picture_is_false_not_unknown(self):
        # 达达炒鸡's 小锅/中锅/大锅: the frames were classified, the presentation
        # filter just kept none of them. That is a real "no picture here".
        self.assertIs(picture(candidate("小锅", time=10.0), frames_scored=True), False)
        self.assertEqual(classify(candidate("小锅", time=10.0), frames_scored=True)[0],
                         "narrative")

    def test_a_selected_main_image_is_a_picture(self):
        # quality only ever selects a faceless detail frame; its timestamp can be
        # later than the caption, so the ±2 s window must not override it
        dish = candidate("削面", price=12, time=10.0)
        dish["image"] = "picked.jpg"
        self.assertIs(picture(dish), True)
        self.assertEqual(classify(dish)[0], "candidate")


class SettleTests(unittest.TestCase):
    def test_settle_writes_the_bucket_and_the_two_value_tier(self):
        dish = candidate("香辣花甲", price=58, time=10.0, frames=[(10.0, *DETAIL)])
        bucket, marks = settle(dish)
        self.assertEqual(bucket, "candidate")
        self.assertEqual(dish["reviewTier"], "candidate")
        self.assertEqual(dish["tierBucket"], "candidate")
        self.assertTrue(dish["autoSelectable"])
        self.assertEqual(dish["structureAnchors"], marks)

    def test_a_name_with_a_table_slot_stays_on_the_candidate_shelf(self):
        # structure-only = a dish the video vouches for, but with no picture to
        # auto-select. It is not junk, so it must not fall into 待核线索.
        dish = candidate("小锅", time=10.0, frames=[(10.0, *PERSON)])
        settle(dish, [window(9.0, 11.0, [("小锅", 78)])])
        self.assertEqual(dish["tierBucket"], "structure-only")
        self.assertEqual(dish["reviewTier"], "candidate")
        self.assertFalse(dish["autoSelectable"])
        self.assertEqual(dish["reviewReasons"], ["structural-anchor-without-picture"])

    def test_unresolved_does_not_demote(self):
        dish = candidate("香辣花甲", price=58, time=10.0)
        dish["reviewTier"] = "candidate"
        settle(dish)
        self.assertEqual(dish["tierBucket"], "unresolved")
        self.assertEqual(dish["reviewTier"], "candidate")

    def test_narrative_is_demoted_to_clue(self):
        dish = candidate("晚上大概几点关门", time=10.0, frames=[(10.0, *DETAIL)])
        settle(dish)
        self.assertEqual(dish["reviewTier"], "clue")
        self.assertFalse(dish["autoSelectable"])
        self.assertEqual(dish["reviewReasons"], ["no-structural-anchor"])

    def test_a_caption_length_name_never_becomes_a_candidate(self):
        long_name = "今天我们来吃这家开了二十年历史的老店"[:17]
        self.assertEqual(len(long_name), 17)
        dish = candidate(long_name, price=58, time=10.0, frames=[(10.0, *DETAIL)])
        settle(dish)
        self.assertEqual(dish["tierBucket"], "narrative")
        self.assertEqual(dish["reviewTier"], "clue")


class LayoutTests(unittest.TestCase):
    def test_exact_label(self):
        self.assertTrue(layout_anchor(candidate("香辣花甲", time=10.0),
                                      [window(9.0, 11.0, [("香辣花甲", 58)])]))

    def test_size_label_matches_the_variant(self):
        dish = candidate("炒鸡", time=10.0, variant="中锅")
        self.assertTrue(layout_anchor(dish, [window(9.0, 11.0, [("中锅", 108)])]))

    def test_table_off_screen_does_not_count(self):
        self.assertFalse(layout_anchor(candidate("香辣花甲", time=30.0),
                                       [window(9.0, 11.0, [("香辣花甲", 58)])]))

    def test_one_character_label_is_not_evidence(self):
        self.assertFalse(layout_anchor(candidate("鸡", time=10.0),
                                       [window(9.0, 11.0, [("鸡", 108)])]))


class ClassifyTests(unittest.TestCase):
    def test_price_and_picture_is_a_candidate(self):
        dish = candidate("香辣花甲", price=58, time=10.0, frames=[(10.0, *DETAIL)])
        self.assertEqual(classify(dish)[0], "candidate")

    def test_price_without_picture_is_structure_only(self):
        dish = candidate("香辣花甲", price=58, time=10.0, frames=[(10.0, *PERSON)])
        self.assertEqual(classify(dish)[0], "structure-only")

    def test_no_structure_is_narrative(self):
        self.assertEqual(classify(candidate("晚上大概几点关门", time=10.0,
                                            frames=[(10.0, *DETAIL)]))[0], "narrative")

    def test_unscored_picture_keeps_the_row_alive(self):
        dish = candidate("香辣花甲", price=58, time=10.0)
        self.assertEqual(classify(dish)[0], "unresolved")
        self.assertTrue(kept(dish))

    def test_narrative_never_reaches_a_person(self):
        self.assertFalse(kept(candidate("七八点左右", time=10.0)))

    def test_layout_alone_with_a_picture_is_a_candidate(self):
        dish = candidate("中锅", time=10.0, frames=[(10.0, *DETAIL)])
        self.assertEqual(classify(dish, [window(9.0, 11.0, [("中锅", 108)])])[0], "candidate")

    def test_introduced_alone_is_not_enough(self):
        # 34 rows have S4 as their only anchor and none of them is a real dish
        dish = candidate("这个叫炒鸡", time=10.0, frames=[(10.0, *DETAIL)], basis="introduced-label")
        self.assertEqual(classify(dish)[0], "narrative")

    def test_introduced_is_still_reported(self):
        dish = candidate("这个叫炒鸡", price=58, time=10.0, frames=[(10.0, *DETAIL)],
                         basis="introduced-label")
        self.assertEqual(summarize(anchors(dish)), "price+visual+introduced")

    def test_summary_reads_the_anchor_names(self):
        dish = candidate("香辣花甲", price=58, time=10.0, frames=[(10.0, *DETAIL)])
        self.assertEqual(summarize(anchors(dish)), "price+visual")


if __name__ == "__main__":
    unittest.main()
