import unittest

from dish_table import (aggregate, cell, cells, detect_frame, extract, frame_width,
                        inline_split, price_of, price_rows, windows)


def box(text, x, y, w=50, h=26, score=0.9, time=None, image=""):
    return {"text": text, "score": score, "time": time, "image": image,
            "box": [[x, y], [x + w, y], [x + w, y + h], [x, y + h]]}


def frame(pairs, x=400, price_x=490, top=380, step=22, dy=12, missing=(), scores=None):
    """A two-column menu: label at x, price at price_x, one row every `step`."""
    lines = []
    for index, (label, price) in enumerate(pairs):
        y = top + index * step
        score = (scores or {}).get(label, 0.9)
        if label not in missing:
            lines.append(box(label, x, y, 50, score=score))
        if str(price) not in missing:
            lines.append(box("%s元" % price, price_x, y + dy, 60, score=score))
    return lines


MENU = [("小锅", 78), ("中锅", 108), ("大锅", 138)]


class PriceParsingTests(unittest.TestCase):
    def test_amounts_and_units(self):
        self.assertEqual(price_of("78元"), 78.0)
        self.assertEqual(price_of("108"), 108.0)
        self.assertEqual(price_of("￥38.5"), 38.5)
        self.assertEqual(price_of("138元/只"), 138.0)
        self.assertEqual(price_of("138元／只"), 138.0)

    def test_phone_numbers_and_ids_are_not_prices(self):
        self.assertIsNone(price_of("5597930688"))
        self.assertIsNone(price_of("15597930688"))
        self.assertIsNone(price_of("送餐电话：15597930688"))

    def test_inline_cell_splits_into_label_and_price(self):
        self.assertEqual(inline_split("小锅10元"), ("小锅", 10.0))
        self.assertEqual(inline_split("蒸体鸡188元/只"), ("蒸体鸡", 188.0))
        self.assertEqual(inline_split("138元"), (None, None))
        self.assertEqual(inline_split("中锅"), (None, None))


class CellTests(unittest.TestCase):
    def test_vertical_sliver_is_not_a_cell(self):
        # a lone 达 is 33 wide and 77 tall: no menu cell looks like that
        self.assertIsNone(cell(box("达", 660, 870, 33, 77), 1440))

    def test_speck_and_banner_are_rejected(self):
        self.assertIsNone(cell(box("小", 10, 10, 8, 8), 1440))
        self.assertIsNone(cell(box("满屏广告一整行字", 0, 600, 800, 40), 1440))

    def test_frame_width_follows_the_scaled_height(self):
        self.assertEqual(frame_width(1440), 810)
        self.assertEqual(frame_width(0), 0)


class DetectTests(unittest.TestCase):
    def test_clean_two_column_table(self):
        table = detect_frame(frame(MENU), 1440)
        self.assertIsNotNone(table)
        self.assertEqual([(row["label"], row["price"]) for row in table["rows"]],
                         [("小锅", 78.0), ("中锅", 108.0), ("大锅", 138.0)])
        self.assertEqual(table["rowCount"], 3)

    def test_prices_without_labels_are_not_a_table(self):
        # the real 达达炒鸡 frame at 27.5 s: four prices, no name column at all
        lines = [box("%s元" % price, 650, 264 + index * 40, 100, 104)
                 for index, price in enumerate((78, 108, 138, 188))]
        self.assertIsNone(detect_frame(lines, 1440))

    def test_one_row_is_not_a_table(self):
        self.assertIsNone(detect_frame(frame([("小锅", 78)]), 1440))

    def test_inconsistent_price_column_is_not_a_table(self):
        lines = [box("小锅", 400, 380, 50), box("78元", 490, 392, 60),
                 box("中锅", 400, 402, 50), box("108元", 150, 414, 60)]
        self.assertIsNone(detect_frame(lines, 1440))

    def test_inline_cell_is_a_row_on_its_own(self):
        lines = [box("小锅10元", 393, 340, 74, 53), box("中锅", 400, 368, 28),
                 box("10元", 429, 380, 30), box("大灯", 397, 390, 28),
                 box("138元", 423, 397, 36)]
        table = detect_frame(lines, 1440)
        self.assertIn(("小锅", 10.0), [(row["label"], row["price"]) for row in table["rows"]])


class MissingLabelTests(unittest.TestCase):
    """The cascade bug: nearest-neighbour pairs 中锅 with 78元 when 小锅 is unread."""

    def test_missing_top_label_does_not_shift_the_rest(self):
        table = detect_frame(frame(MENU, missing=("小锅",)), 1440)
        self.assertEqual([(row["label"], row["price"]) for row in table["rows"]],
                         [("中锅", 108.0), ("大锅", 138.0)])

    def test_missing_bottom_label_keeps_the_top_pairs(self):
        table = detect_frame(frame(MENU, missing=("大锅",)), 1440)
        self.assertEqual([(row["label"], row["price"]) for row in table["rows"]],
                         [("小锅", 78.0), ("中锅", 108.0)])

    def test_missing_middle_label_keeps_both_sides(self):
        table = detect_frame(frame(MENU, missing=("中锅",)), 1440)
        self.assertEqual([(row["label"], row["price"]) for row in table["rows"]],
                         [("小锅", 78.0), ("大锅", 138.0)])


def records(frames):
    out = []
    for time, lines in frames:
        for line in lines:
            out.append({**line, "time": time, "image": "frame-%s.jpg" % time})
    return out


class AggregateTests(unittest.TestCase):
    def test_slots_vote_across_frames(self):
        weak = frame(MENU)
        # one frame reads 78 as 18 and 小锅 as 小自, another reads everything
        weak[0] = box("小自", 400, 380, 28, 26, score=0.65)
        weak[1] = box("18元", 432, 387, 41, 37, score=0.82)
        tables = extract(records([(10.0, frame(MENU)), (10.5, weak), (11.0, frame(MENU))]), 1440)
        groups = aggregate(tables)
        self.assertEqual(len(groups), 1)
        rows = groups[0]["rows"]
        self.assertEqual([row["price"] for row in rows], [78.0, 108.0, 138.0])
        self.assertEqual(f"小锅", rows[0]["label"])
        self.assertEqual(rows[0]["labelVariants"], {"小锅": 2, "小自": 1})
        self.assertEqual(rows[0]["priceStatus"], "conflict")
        self.assertEqual(rows[0]["priceVariants"], {18.0: 1, 78.0: 2})
        self.assertEqual(rows[2]["priceStatus"], "ok")

    def test_partial_frames_do_not_shift_slots(self):
        partial = frame([("大锅", 138)], top=402)
        tables = extract(records([(10.0, frame(MENU)), (10.5, partial)]), 1440)
        rows = aggregate(tables)[0]["rows"]
        self.assertEqual([row["slot"] for row in rows], [0, 1, 2])
        self.assertEqual([row["label"] for row in rows], ["小锅", "中锅", "大锅"])

    def test_frames_far_apart_are_different_menus(self):
        tables = extract(records([(10.0, frame(MENU)), (30.0, frame(MENU))]), 1440)
        self.assertEqual(len(windows(tables)), 2)
        self.assertEqual(len(aggregate(tables)), 2)

    def test_labels_vote_by_count_before_score(self):
        noisy = frame(MENU)
        noisy[0] = box("蒸鸡", 400, 380, 50, score=0.95)
        tables = extract(records([(10.0, frame(MENU)), (10.5, frame(MENU)), (11.0, noisy)]), 1440)
        rows = aggregate(tables)[0]["rows"]
        self.assertEqual(rows[0]["label"], "小锅", "two clean reads beat one confident misread")


class MaturityGateTests(unittest.TestCase):
    """Measured on the corpus: all 35 noise windows were one frame, two amounts."""

    def test_one_frame_with_two_rows_is_not_a_table(self):
        tables = extract(records([(0.0, frame([("小锅", 78), ("中锅", 108)]))]), 1440)
        self.assertEqual(aggregate(tables), [])

    def test_one_frame_with_three_rows_is_a_table(self):
        tables = extract(records([(62.0, frame(MENU))]), 1440)
        self.assertEqual(len(aggregate(tables)), 1)

    def test_two_frames_carry_a_two_row_table(self):
        pair = [("香辣花甲", 58), ("香炸带鱼", 88)]
        tables = extract(records([(5.5, frame(pair)), (6.0, frame(pair))]), 1440)
        groups = aggregate(tables)
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0]["rows"]), 2)

    def test_a_bill_read_twice_is_still_one_frame(self):
        # 上/下两行都是 905.4，标签只剩 $：形态与「大班楼总账」完全一致
        lines = [box("$ 905.4", 290, 300, 452, 212), box("$* 905.4", 300, 560, 452, 212)]
        self.assertEqual(aggregate(extract(records([(0.0, lines)]), 1440)), [])


class MergedColumnTests(unittest.TestCase):
    """A two-price menu (大煲/小煲) whose columns OCR reads as one cell."""

    def frame_with_merge(self):
        return [box("猪尾巴", 400, 380, 50), box("4020", 490, 392, 67, 32),
                box("牛肚", 400, 402, 50), box("58", 490, 414, 26, 20),
                box("酸甜猪脚", 400, 424, 50), box("35", 490, 436, 26, 20),
                box("凉拌粉", 400, 446, 50), box("18", 490, 458, 26, 20)]

    def test_a_merged_price_cell_is_dropped(self):
        groups = aggregate(extract(records([(16.8, self.frame_with_merge())]), 1440))
        self.assertEqual(len(groups), 1)
        labels = [row["label"] for row in groups[0]["rows"]]
        self.assertNotIn("猪尾巴", labels, "4020 is 40/20, not a 4020-yuan dish")
        self.assertEqual(groups[0]["droppedMerged"], [{"label": "猪尾巴", "price": 4020.0}])

    def test_a_plausible_price_spread_is_kept(self):
        # 达达炒鸡 78/108/138/188 is a real spread; 5x the lower quartile is not
        groups = aggregate(extract(records([(62.0, frame(MENU))]), 1440))
        self.assertEqual(groups[0]["droppedMerged"], [])

    def test_two_merges_do_not_poison_the_reference(self):
        # [35, 40, 4020, 4020]: the median is itself a merge, the lower quartile is not
        lines = [box("招牌卤味", 400, 380, 50), box("40", 490, 392, 26, 20),
                 box("猪尾巴", 400, 402, 50), box("4020", 490, 414, 59, 30),
                 box("手牛肉", 400, 424, 50), box("4020", 490, 436, 59, 30),
                 box("手至牛肉", 400, 446, 50), box("35", 490, 458, 26, 20)]
        groups = aggregate(extract(records([(111.8, lines), (112.3, lines)]), 1440))
        self.assertEqual([row["label"] for row in groups[0]["rows"]], ["招牌卤味", "手至牛肉"])


class PriceRowContractTests(unittest.TestCase):
    def test_contract_fields(self):
        tables = extract(records([(62.0, frame(MENU))]), 1440)
        rows = price_rows(aggregate(tables))
        self.assertEqual(len(rows), 3)
        row = rows[0]
        for key in ("tableId", "slot", "label", "labelVariants", "price", "priceVariants",
                    "priceStatus", "priceUnit", "time", "timeRange", "frames", "frameKey",
                    "labelBox", "priceBox", "score", "linkStatus", "pendingParent"):
            self.assertIn(key, row)
        self.assertEqual(row["priceUnit"], "元")
        self.assertEqual(row["linkStatus"], "unlinked")
        self.assertIsNone(row["pendingParent"])

    def test_slots_are_ordered_top_to_bottom(self):
        tables = extract(records([(62.0, frame(MENU))]), 1440)
        rows = price_rows(aggregate(tables))
        self.assertEqual([row["slot"] for row in rows], [0, 1, 2])
        self.assertEqual([row["price"] for row in rows], [78.0, 108.0, 138.0])


class CellFilterTests(unittest.TestCase):
    def test_cells_drops_lines_without_a_usable_box(self):
        kept = cells([{"text": "小锅", "box": [[0, 0], [1, 0], [1, 1], [0, 1]]},
                      {"text": "中锅"}, {"text": "", "box": [[400, 380], [450, 380], [450, 406], [400, 406]]}],
                     1440)
        self.assertEqual(kept, [])


if __name__ == "__main__":
    unittest.main()
