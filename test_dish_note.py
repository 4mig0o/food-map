import unittest

from dish_note import as_segments, anchor_time, clauses, note_for, score_clause


def candidate(name="炒鸡", **kwargs):
    base = {"name": name, "baseName": name, "price": None}
    base.update(kwargs)
    return base


def segment(start, end, text):
    return {"start": start, "end": end, "text": text}


class ClauseTests(unittest.TestCase):
    def test_splits_on_chinese_punctuation(self):
        rows = clauses(segment(0, 10, "味道不错，肉质偏嫩。分量也足"))
        self.assertEqual([r[0] for r in rows], ["味道不错", "肉质偏嫩", "分量也足"])

    def test_interpolates_time_by_position(self):
        # A 30 s paragraph must not put every clause at 0-30 s; the comment that
        # belongs to the plate is the one near the plate.
        rows = clauses(segment(0, 30, "一二三四五，六七八九十"))
        self.assertLess(rows[0][1], rows[1][1])
        self.assertGreater(rows[0][2], 0)

    def test_drops_fragments_shorter_than_four_characters(self):
        rows = clauses(segment(0, 5, "好，行吗，味道不错"))
        self.assertEqual([r[0] for r in rows], ["味道不错"])

    def test_cuts_overlong_run(self):
        rows = clauses(segment(0, 10, "很好吃" * 20))
        self.assertTrue(all(len(r[0]) <= 28 for r in rows))


class ScoreTests(unittest.TestCase):
    def test_strong_word_alone_is_enough(self):
        self.assertGreater(score_clause("味道确实不错")[0], 0)

    def test_single_character_needs_company(self):
        self.assertGreater(score_clause("有点辣")[0], 0)      # judgement frame
        self.assertEqual(score_clause("辣")[0], 0)           # bare adjective
        self.assertEqual(score_clause("鲜")[0], 0)           # alone proves nothing

    def test_two_weak_words_count(self):
        self.assertGreater(score_clause("又辣又香")[0], 0)

    def test_price_sentence_is_not_a_review(self):
        self.assertEqual(score_clause("这个卖45元味道不错")[0], 0)

    def test_logistics_is_not_a_review(self):
        self.assertEqual(score_clause("老板说晚上八点关门味道不错")[0], 0)

    def test_question_is_not_a_review(self):
        self.assertEqual(score_clause("她们家好吃吗")[0], 0)

    def test_asr_collapse_is_rejected(self):
        self.assertEqual(score_clause("很鲜鲜鲜鲜的味道")[0], 0)


class NoteTests(unittest.TestCase):
    def test_reads_the_paragraph_that_describes_the_dish(self):
        segments = [
            segment(0, 30, "网红店可以去，今天来毕节吃达达炒鸡"),
            segment(44, 46, "跟山东的味道是麻辣"),
            segment(46, 47.7, "里面那个辣是鲜辣椒香的"),
            segment(54.2, 55.3, "味道确实不错"),
            segment(60, 63, "小锅78，中锅108，大锅138"),
        ]
        result = note_for(candidate(imageTime=48.0), segments)
        self.assertEqual(result["status"], "ok")
        self.assertIn("麻辣", result["text"])
        self.assertIn("不错", result["text"])
        self.assertNotIn("网红店", result["text"])
        self.assertNotIn("78", result["text"])

    def test_uses_the_picture_time_not_the_caption_time(self):
        # 达达炒鸡: name at 27.75 s, comment at 44-55 s, menu at 60 s.
        segments = [segment(44, 46, "跟山东的味道是麻辣"), segment(54.2, 55.3, "味道确实不错")]
        at_caption = note_for(candidate(sourceTime=27.75), segments)
        at_picture = note_for(candidate(sourceTime=27.75, imageTime=48.0), segments)
        self.assertEqual(at_caption["status"], "empty")
        self.assertEqual(at_picture["status"], "ok")

    def test_no_anchor_reports_instead_of_guessing(self):
        result = note_for(candidate(), [segment(0, 5, "味道不错")])
        self.assertEqual(result["status"], "no-anchor")

    def test_empty_when_nothing_sensory_is_spoken(self):
        result = note_for(candidate(imageTime=10.0), [segment(9, 12, "我们两个人一共花了150")])
        self.assertEqual(result["status"], "empty")

    def test_spans_are_chronological(self):
        segments = [segment(60, 61, "味道确实不错"), segment(45, 46, "跟山东的味道是麻辣")]
        result = note_for(candidate(imageTime=50.0), segments)
        self.assertEqual(result["spans"], sorted(result["spans"]))

    def test_limit_caps_the_review_length(self):
        segments = [segment(45 + i, 46 + i, "味道不错") for i in range(6)]
        result = note_for(candidate(imageTime=48.0), segments, limit=2)
        self.assertLessEqual(len(result["spans"]), 2)


class SegmentAdapterTests(unittest.TestCase):
    def test_subtitle_lines_end_where_the_next_begins(self):
        rows = as_segments([{"time": 10.0, "text": "味道不错"}, {"time": 12.0, "text": "肉质偏嫩"}])
        self.assertEqual(rows[0]["end"], 12.0)
        self.assertEqual(rows[1]["end"], 14.0)   # last line gets a nominal 2 s

    def test_unsorted_cues_are_ordered(self):
        rows = as_segments([{"time": 12.0, "text": "b"}, {"time": 10.0, "text": "a"}])
        self.assertEqual([r["text"] for r in rows], ["a", "b"])

    def test_note_can_read_subtitles(self):
        cues = [{"time": 46.0, "text": "里面那个辣是鲜辣椒香的"}, {"time": 48.0, "text": "味道确实不错"}]
        result = note_for(candidate(imageTime=47.0), as_segments(cues))
        self.assertEqual(result["status"], "ok")
        self.assertIn("不错", result["text"])


class AnchorTests(unittest.TestCase):
    def test_picture_time_wins_over_caption(self):
        self.assertEqual(anchor_time({"imageTime": 48.0, "sourceTime": 27.75}), 48.0)

    def test_falls_back_to_caption(self):
        self.assertEqual(anchor_time({"sourceTime": 27.75}), 27.75)

    def test_falls_back_to_the_widest_window(self):
        windows = [{"start": 10.0, "end": 12.0}, {"start": 20.0, "end": 30.0}]
        self.assertEqual(anchor_time({}, windows), 25.0)


if __name__ == "__main__":
    unittest.main()


class WithinWindowTests(unittest.TestCase):
    """评价只能落在吃这道菜的那一段里（达达炒鸡实测）。

    锚点取「主图时间」时，±15 s 会穿出吃播窗口：58 s 锚点把 63 s 的
    「干脆炒鸡拿来在卖吧」带进了评价。那是博主在读菜单，不是尝味道。
    """

    def test_clause_outside_the_window_is_dropped(self):
        rows = [segment(41, 45, "味道是麻辣里边那个辣是鲜辣椒香的"),
                segment(63, 66, "干脆炒鸡拿来在卖吧")]
        block = note_for(candidate(imageTime=58.0), rows, anchor=58.0, within=(41.0, 59.0))
        self.assertIn("麻辣", block["text"])
        self.assertNotIn("拿来在卖", block["text"])

    def test_pad_keeps_a_clause_that_starts_just_after_the_window(self):
        rows = [segment(41, 45, "味道是麻辣里边那个辣是鲜辣椒香的"),
                segment(60.0, 61.0, "味道确实不错")]
        block = note_for(candidate(imageTime=58.0), rows, anchor=58.0, within=(41.0, 59.0))
        self.assertIn("味道确实不错", block["text"])

    def test_without_window_behaviour_is_unchanged(self):
        rows = [segment(63, 66, "干脆炒鸡拿来在卖吧")]
        block = note_for(candidate(imageTime=58.0), rows, anchor=58.0)
        self.assertIn("拿来在卖", block["text"])
