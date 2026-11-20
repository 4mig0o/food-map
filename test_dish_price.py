import unittest

from dish_price import (apply, default_currency, spoken_price, _value)


def segment(start, end, text):
    return {"start": start, "end": end, "text": text}


def price(name, *lines, anchor=None, currency=""):
    return spoken_price(name, list(lines), anchor=anchor, currency=currency)


class AfterNameTests(unittest.TestCase):
    def test_bare_figure_directly_after_the_name(self):
        # 荣记粉面: 大杂54, no currency word at all.
        found = price("大杂", segment(36.0, 37.0, "i 咖喱味比较重大杂54"))
        self.assertEqual(found["status"], "ok")
        self.assertEqual(found["price"], 54.0)

    def test_currency_in_brackets_is_read(self):
        found = price("鸡翅尖", segment(104.0, 105.0, "鸡翅尖30（港币）直深唐 点 KAILAS"))
        self.assertEqual((found["price"], found["currency"]), (30.0, "HKD"))

    def test_suffix_before_the_figure(self):
        # 金东大小厨: 猪润炒蚬半份啊218 - the portion word sits in between.
        found = price("猪润炒蚬", segment(26.0, 27.0, "猪润炒蚬半份啊218"), currency="HKD")
        self.assertEqual(found["price"], 218.0)

    def test_decimal_price(self):
        found = price("咕噜肉", segment(122.0, 123.0, "RAFFI 凑活吃 KAILAS咕噜肉90.1￥"))
        self.assertEqual((found["price"], found["currency"]), (90.1, "CNY"))

    def test_branding_between_name_and_figure_does_not_glue_digits(self):
        # The watermark leaves a frame counter next to the figure; joining them
        # would turn 3 into 13.
        found = price("辣汁", segment(29.0, 30.0, "1 真探唐仁杰 3块钱单点的辣汁"), currency="HKD")
        self.assertEqual(found["price"], 3.0)


class BeforeNameTests(unittest.TestCase):
    def test_figure_precedes_the_name(self):
        found = price("辣汁", segment(29.0, 30.0, "3块钱单点的辣汁"), currency="CNY")
        self.assertEqual((found["price"], found["currency"]), (3.0, "CNY"))

    def test_another_dish_between_the_figure_and_the_name_blocks_it(self):
        # 18块猪排 毒蛇面道: the 18 belongs to the pork chop, and the name that
        # follows is the next dish on the line.
        found = price("蛇面", segment(10.0, 11.0, "18块猪排 毒蛇面道18块猪排"))
        self.assertEqual(found["status"], "empty")


class RejectionTests(unittest.TestCase):
    def test_bill_is_not_a_dish_price(self):
        for text in ("三个人港币887", "这顿港币是887", "人均大几十块钱", "总账一共1326"):
            self.assertEqual(price("大杂", segment(0, 5, text))["status"], "empty", text)

    def test_count_is_not_a_price(self):
        found = price("三彩官宴", segment(0, 5, "堂煮 三彩官宴 3种味道香芋"))
        self.assertEqual(found["status"], "empty")

    def test_masked_figure_is_skipped(self):
        self.assertEqual(price("烧鹅", segment(0, 5, "半只烧鹅10？？（港币）"))["status"], "empty")
        self.assertEqual(price("烧鹅", segment(0, 5, "烧鹅*23"))["status"], "empty")

    def test_hardware_watermark_is_not_a_price(self):
        # PNS-160 / VS-160 are burned into the corner of half this corpus.
        found = price("大杂", segment(0, 5, "PNS-160 真探唐仁杰 KAILAS"))
        self.assertEqual(found["status"], "empty")

    def test_four_digit_integer_without_marker_is_not_a_price(self):
        self.assertEqual(price("大杂", segment(0, 5, "大杂2023"))["status"], "empty")
        self.assertIsNone(_value("2023"))
        # ...but with a marker it is a real price: 油盐焗腌仔蟹680.
        self.assertEqual(price("油盐焗腌仔蟹", segment(0, 5, "油盐焗腌仔蟹680"), currency="HKD")["price"],
                         680.0)

    def test_ambiguous_figures_are_refused(self):
        # Two different figures equally close to the anchor is a coin flip.
        found = price("大杂", segment(0, 10, "大杂54或者大杂62"))
        self.assertEqual(found["status"], "ambiguous")
        self.assertIsNone(found["price"])

    def test_name_absent_returns_empty(self):
        self.assertEqual(price("炒鸡", segment(0, 5, "大杂54"))["status"], "empty")


class VariantTests(unittest.TestCase):
    def test_cooking_verb_dropped_in_speech(self):
        # 炸鱼皮 is spoken as 鱼皮23（港币）/一碟.
        found = price("炸鱼皮", segment(16.0, 17.0, "oodpandacodpanda鱼皮23（港币）/一碟"))
        self.assertEqual((found["price"], found["currency"]), (23.0, "HKD"))

    def test_generic_noun_is_not_used_as_a_key(self):
        # 烧鹅 -> 鹅 would match every other sentence.
        found = price("烧鹅", segment(0, 5, "鹅30"))
        self.assertEqual(found["status"], "empty")


class CurrencyTests(unittest.TestCase):
    def test_hong_kong_location_card(self):
        rows = [segment(0, 1, "香港 澳洲牛奶公司 11D"), segment(5, 6, "我们两个人在香港")]
        self.assertEqual(default_currency(rows), "HKD")

    def test_mainland_default(self):
        self.assertEqual(default_currency([segment(0, 1, "上海 春和面馆")]), "CNY")

    def test_yen_marker_beats_the_default(self):
        # 爱文生 is in Hong Kong but quotes RMB-converted prices.
        rows = [segment(0, 1, "香港 爱文生大排档"), segment(39, 40, "乳鸽71.7￥一只")]
        found = spoken_price("乳鸽", rows)
        self.assertEqual((found["price"], found["currency"]), (71.7, "CNY"))

    def test_yuan_word_follows_the_video_currency(self):
        # 鸡翅尖30块 in a Hong Kong video is thirty dollars, not thirty yuan.
        rows = [segment(0, 1, "香港 荣记粉面"), segment(5, 6, "鸡翅尖30块")]
        self.assertEqual(spoken_price("鸡翅尖", rows)["currency"], "HKD")


class AnchorTests(unittest.TestCase):
    def test_nearest_occurrence_wins(self):
        rows = [segment(0, 1, "大杂54"), segment(100, 101, "大杂62")]
        self.assertEqual(spoken_price("大杂", rows, anchor=99.0)["price"], 62.0)

    def test_radius_limits_the_search(self):
        rows = [segment(0, 1, "大杂54"), segment(500, 501, "大杂62")]
        self.assertEqual(spoken_price("大杂", rows, anchor=500.0, radius=5.0)["price"], 62.0)


class ApplyTests(unittest.TestCase):
    def test_fills_only_the_gap(self):
        rows = [{"name": "大杂", "price": None}, {"name": "烧鹅", "price": 330.0}]
        filled = apply(rows, [segment(0, 1, "大杂54")])
        self.assertEqual(filled, 1)
        self.assertEqual(rows[0]["price"], 54.0)
        self.assertEqual(rows[0]["priceSource"], "spoken")
        # An existing OCR price is never overwritten.
        self.assertEqual(rows[1]["price"], 330.0)
        self.assertNotIn("priceSource", rows[1])

    def test_records_why_nothing_was_filled(self):
        rows = [{"name": "大杂", "price": None}]
        apply(rows, [segment(0, 1, "三个人港币887")])
        self.assertEqual(rows[0]["spokenPriceStatus"], "empty")
        self.assertIsNone(rows[0]["price"])


if __name__ == "__main__":
    unittest.main()
