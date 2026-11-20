import unittest

from dish_eat import eat_windows, inside, taste_window, window_of
from dish_pick import credible, named_after, pick, score


def segment(start, end, text):
    return {"start": start, "end": end, "text": text}


def candidate(name, price=None, image="", table=None, image_time=None, source_time=None):
    row = {"name": name, "baseName": name, "price": price, "image": image}
    if table:
        row["tableId"] = table
    if image_time is not None:
        row["imageTime"] = image_time
    if source_time is not None:
        row["sourceTime"] = source_time
    return row


class EatWindowTests(unittest.TestCase):
    def test_opens_on_an_action_verb(self):
        windows = eat_windows([segment(40.0, 42.0, "我尝一口这个鸡肉")])
        self.assertEqual(len(windows), 1)
        self.assertTrue(inside(41.0, windows))

    def test_verdict_alone_does_not_open_a_window(self):
        # A menu read aloud or a closing summary mentions food without eating.
        self.assertEqual(eat_windows([segment(10.0, 12.0, "麻辣鲜香很不错")]), [])

    def test_verdict_extends_an_action_window(self):
        windows = eat_windows([segment(40.0, 41.0, "我尝一下"), segment(44.0, 45.0, "肉质很嫩")])
        self.assertEqual(len(windows), 1)
        self.assertTrue(inside(44.0, windows))

    def test_price_talk_is_not_eating(self):
        self.assertEqual(eat_windows([segment(10.0, 12.0, "这个吃的一共45元")]), [])

    def test_question_is_not_eating(self):
        self.assertEqual(eat_windows([segment(10.0, 12.0, "这个你吃了吗")]), [])

    def test_asr_collapse_is_not_eating(self):
        self.assertEqual(eat_windows([segment(10.0, 12.0, "吃吃吃吃吃")]), [])

    def test_windows_are_padded_before_the_first_word(self):
        windows = eat_windows([segment(40.0, 42.0, "我尝一口")])
        self.assertLess(windows[0]["start"], 40.0)

    def test_window_of_returns_the_covering_window(self):
        windows = [{"start": 10.0, "end": 20.0, "actions": 1, "verdicts": 1, "texts": []}]
        self.assertIsNotNone(window_of(15.0, windows))
        self.assertIsNone(window_of(30.0, windows))


class TasteWindowTests(unittest.TestCase):
    def test_a_window_that_already_judges_is_kept(self):
        windows = [{"start": 40.0, "end": 60.0, "actions": 2, "verdicts": 3, "texts": []}]
        self.assertEqual(taste_window(45.0, windows)["start"], 40.0)

    def test_naming_window_hands_over_to_the_next_judgement(self):
        # 达达炒鸡: 你请我吃炒鸡 at 27.75 (no verdict), 味道是麻辣 at 41-59.
        windows = [
            {"start": 26.85, "end": 39.0, "actions": 7, "verdicts": 0, "texts": []},
            {"start": 41.0, "end": 59.02, "actions": 1, "verdicts": 2, "texts": []},
        ]
        self.assertEqual(taste_window(27.75, windows)["start"], 41.0)

    def test_a_distant_judgement_is_not_borrowed(self):
        windows = [
            {"start": 10.0, "end": 12.0, "actions": 1, "verdicts": 0, "texts": []},
            {"start": 200.0, "end": 220.0, "actions": 2, "verdicts": 3, "texts": []},
        ]
        self.assertEqual(taste_window(11.0, windows)["start"], 10.0)

    def test_no_window_at_all_is_none(self):
        self.assertIsNone(taste_window(30.0, []))


class NameTests(unittest.TestCase):
    def test_shop_named_after_one_dish(self):
        self.assertTrue(named_after("炒鸡", "达达炒鸡"))
        self.assertTrue(named_after("烧鹅", "甘牌烧鹅"))
        self.assertTrue(named_after("抻面", "老四季抻面"))

    def test_single_shared_character_is_not_enough(self):
        self.assertFalse(named_after("鸡翅", "鸡"))

    def test_generic_word_does_not_count(self):
        self.assertFalse(named_after("招牌美食", "达达炒鸡"))

    def test_stem_strips_the_shop_suffix(self):
        self.assertTrue(named_after("饺子", "老边饺子馆"))

    def test_brand_prefix_is_not_a_signature_dish(self):
        # 达达炒鸡 is 达达 + 炒鸡; 达达的粉丝 shares the brand and nothing else.
        self.assertFalse(named_after("达达的粉丝", "达达炒鸡"))

    def test_name_that_is_the_brand_is_not_credible(self):
        self.assertFalse(credible(candidate("达达"), shop="达达炒鸡"))

    def test_function_words_mean_the_ocr_cut_a_sentence(self):
        for name in ("达达的粉丝", "我点了两份", "这个是招牌"):
            self.assertFalse(credible(candidate(name), shop="某某店"), name)

    def test_junk_names_are_not_credible(self):
        for name in ("未成年人禁止饮酒", "真探唐仁杰", "来吃海南鸡饭", "1234", "面"):
            self.assertFalse(credible(candidate(name)), name)

    def test_real_names_are_credible(self):
        for name in ("炒鸡", "黄金脆带鱼", "酸菜炒牛百叶", "小份"):
            self.assertTrue(credible(candidate(name)), name)


class ShopFragmentTests(unittest.TestCase):
    """A shop called 余师傅鱼生王 must not yield 师傅 as a dish."""

    def test_signboard_pieces_are_not_dishes(self):
        cases = [("师傅", "余师傅鱼生王"), ("东师傅", "余师傅鱼生王"), ("山庄", "湖畔山庄"),
                 ("波牛肉", "阿波牛肉店(灯洲商业城安置房店)"), ("好再来饭", "好再来饭店"),
                 ("叶家饭", "叶家饭店(叶剑英元帅纪念园店)")]
        for name, shop in cases:
            self.assertFalse(credible(candidate(name), shop=shop), f"{name} @ {shop}")

    def test_the_signature_dish_survives(self):
        # 甘牌烧鹅 sells 烧鹅, 达达炒鸡 sells 炒鸡: these are inside the shop name
        # and are exactly the dishes that must be kept.
        cases = [("烧鹅", "甘牌烧鹅(Kam's Roast Goose)"), ("炒鸡", "达达炒鸡"),
                 ("烀饼", "忠意烀饼"), ("羊汤", "老边饺子馆·馅饼羊汤"),
                 ("桃花面", "四宏刀拨面桃花面")]
        for name, shop in cases:
            self.assertTrue(credible(candidate(name), shop=shop), f"{name} @ {shop}")

    def test_counting_people_is_not_a_dish(self):
        # 涮羊肉四人 2229 is what four people paid.
        self.assertFalse(credible(candidate("涮羊肉四人"), shop="新京熹·北京涮羊肉(三里屯店)"))


class ScoreTests(unittest.TestCase):
    def test_menu_row_is_penalised(self):
        plain = score(candidate("炒鸡", price=138.0), [], [])
        table = score(candidate("炒鸡", price=138.0, table="t-1"), [], [])
        self.assertLess(table[0], plain[0])
        self.assertIn("table", table[1])

    def test_eating_beats_a_menu_row(self):
        windows = [{"start": 40.0, "end": 60.0, "actions": 2, "verdicts": 2, "texts": []}]
        eaten = score(candidate("炒鸡", price=138.0, image_time=48.0), windows, [])
        menu = score(candidate("小锅", price=78.0, table="t-1", image_time=90.0), windows, [])
        self.assertGreater(eaten[0], menu[0])


class PickTests(unittest.TestCase):
    def test_dada_chicken_yields_one_dish_not_four_sizes(self):
        # The real case: 108 candidates, a four-row menu, one pan of chicken.
        segments = [
            segment(40.0, 42.0, "我尝一口这个炒鸡"),
            segment(44.0, 46.0, "跟山东的味道是麻辣"),
            segment(54.2, 55.3, "味道确实不错"),
        ]
        windows = eat_windows(segments)
        rows = [
            candidate("炒鸡", price=138.0, source_time=45.0),
            candidate("小锅", price=78.0, table="t-60.5-4", source_time=60.5),
            candidate("中锅", price=108.0, table="t-60.5-4", source_time=60.5),
            candidate("大锅", price=138.0, table="t-60.5-4", source_time=60.5),
            candidate("蒸鸡", price=188.0, table="t-60.5-4", source_time=60.5),
        ]
        picked = pick(rows, windows, segments, shop="达达炒鸡")
        self.assertEqual([row["name"] for row in picked], ["炒鸡"])

    def test_rows_without_an_anchor_are_not_picked(self):
        segments = [segment(40.0, 42.0, "我尝一口这个菜")]
        windows = eat_windows(segments)
        rows = [candidate("某菜", price=None, source_time=41.0)]
        self.assertEqual(pick(rows, windows, segments, shop="某某店"), [])

    def test_note_alone_cannot_promote_a_row(self):
        segments = [segment(40.0, 46.0, "我尝一口，味道确实不错，肉质很嫩")]
        windows = eat_windows(segments)
        rows = [candidate("凭空菜", price=None, source_time=41.0)]
        self.assertEqual(pick(rows, windows, segments, shop="某某店"), [])

    def test_duplicate_names_collapse(self):
        segments = [segment(40.0, 42.0, "我尝一口这个炒鸡")]
        windows = eat_windows(segments)
        rows = [candidate("炒鸡", price=138.0, source_time=41.0),
                candidate("炒鸡", price=138.0, source_time=41.0)]
        self.assertEqual(len(pick(rows, windows, segments, shop="达达炒鸡")), 1)

    def test_pick_records_its_reasons(self):
        segments = [segment(40.0, 42.0, "我尝一口这个炒鸡")]
        windows = eat_windows(segments)
        rows = [candidate("炒鸡", price=138.0, source_time=41.0)]
        picked = pick(rows, windows, segments, shop="达达炒鸡")
        self.assertIn("eat", picked[0]["pickReasons"])
        self.assertGreaterEqual(picked[0]["pickScore"], 6)


if __name__ == "__main__":
    unittest.main()


class ZeroYieldFallbackTests(unittest.TestCase):
    """有图也有话说、但没有吃播窗口的视频，不该交白卷（澳洲牛奶公司实测）。

    `eat` 不成立、又没有价格和店名加成时，一行最高只有 picture+note=4 分，
    比阈值 6 少 2 分，于是一家真实存在的店会拿到 0 道菜。兜底只在"整支视频
    一条都没选出来"时启动，并且要求同时有图和评价，回来之后一律标待复核。
    """

    def test_picture_and_note_rows_are_kept_when_nothing_else_passes(self):
        rows = [candidate("蛋白炖鲜奶", image="a.jpg", image_time=12.0)]
        segments = [segment(11.0, 13.0, "进嘴是奶香甜味其保")]
        picked = pick(rows, [], segments, shop="澳洲牛奶公司")
        self.assertEqual([row["name"] for row in picked], ["蛋白炖鲜奶"])
        self.assertEqual(picked[0]["pickFallback"], "picture-and-note")

    def test_picture_without_a_sentence_stays_out(self):
        rows = [candidate("牛油多士", image="a.jpg", image_time=12.0)]
        self.assertEqual(pick(rows, [], [], shop="澳洲牛奶公司"), [])

    def test_fallback_does_not_run_when_the_normal_pass_found_something(self):
        rows = [candidate("蛋白炖鲜奶", image="a.jpg", image_time=12.0),
                candidate("炒蛋", price=40.0, image="b.jpg", image_time=60.0)]
        segments = [segment(11.0, 13.0, "进嘴是奶香甜味其保"),
                    segment(59.0, 61.0, "吃起来很嫩的")]
        picked = pick(rows, [], segments, shop="澳洲牛奶公司")
        self.assertEqual([row["name"] for row in picked], ["炒蛋"])
        self.assertNotIn("pickFallback", picked[0])
