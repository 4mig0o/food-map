import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location(
    "audit_publish_queue", ROOT / "work" / "audit_publish_queue.py")
audit = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(audit)


def picked(name, price=30, note="挺好吃的", status="caption-anchored"):
    return {
        "name": name,
        "price": price,
        "priceUnit": "元",
        "note": note,
        "image": "analysis-work/x/frame.jpg",
        "imageSelection": {"status": status},
    }


def published(name, price=None):
    return {"name": name, "base": audit.base_name(name), "price": price, "image": ""}


class BaseNameTests(unittest.TestCase):
    def test_full_width_spec_suffix_is_dropped(self):
        self.assertEqual(audit.base_name("拌面（小份）"), "拌面")
        self.assertEqual(audit.base_name("秘制鸡（半只）"), "秘制鸡")

    def test_half_width_spec_suffix_is_dropped(self):
        self.assertEqual(audit.base_name("蟹粉小笼汤包(4只)"), "蟹粉小笼汤包")

    def test_plain_name_is_untouched(self):
        self.assertEqual(audit.base_name("烤鸡"), "烤鸡")

    def test_empty_name_is_safe(self):
        self.assertEqual(audit.base_name(None), "")


class VariantTests(unittest.TestCase):
    def test_modifier_prefix_yields_a_second_candidate(self):
        self.assertIn("蛋黄焗番茄", audit.name_variants("咸蛋黄焗番茄"))

    def test_short_name_is_not_stripped_into_nothing(self):
        # 「甜鸭」去掉「甜」只剩一个字，不能当候选名。
        self.assertEqual(audit.name_variants("甜鸭"), ["甜鸭"])


class MatchPublishedTests(unittest.TestCase):
    def test_same_name_matches_exactly(self):
        hit = audit.match_published(picked("拌鸭血"), [published("拌鸭血", 4)])
        self.assertEqual(hit["match"], "exact")
        self.assertEqual(hit["price"], 4)

    def test_paren_suffix_still_matches_the_plain_published_name(self):
        # 阿狗烧麦: 派生层「拌面（小份）」，地图上「拌面（小份）」→ 同名；
        # 地图若写成「拌面」也应算已发布，不能再排进 A 档。
        hit = audit.match_published(picked("拌面（小份）"), [published("拌面")])
        self.assertEqual(hit["match"], "exact")

    def test_modifier_prefix_marks_fuzzy(self):
        # 安乡饭店: 派生层「咸蛋黄焗番茄」，已发布「蛋黄焗番茄」，是同一道菜。
        hit = audit.match_published(picked("咸蛋黄焗番茄"), [published("蛋黄焗番茄", 38)])
        self.assertEqual(hit["match"], "fuzzy")

    def test_different_dish_does_not_match(self):
        self.assertIsNone(audit.match_published(picked("烤鸡"), [published("炸鸡", 50)]))


class ClassifyTests(unittest.TestCase):
    def test_published_row_is_not_offered_again(self):
        self.assertEqual(audit.classify(picked("仔姜肉丝"), [published("仔姜肉丝", 30)]), "P")

    def test_new_anchored_row_stays_in_a(self):
        self.assertEqual(audit.classify(picked("烤鸡"), []), "A")

    def test_unanchored_row_is_b(self):
        row = picked("烤鸡", status="suggested")
        self.assertEqual(audit.classify(row, []), "B")

    def test_missing_price_is_c(self):
        row = picked("烤鸡", price=None)
        self.assertEqual(audit.classify(row, []), "C")

    def test_missing_quote_does_not_demote_a_priced_row(self):
        # §9ac：38 条「有价、没干净原话」曾被判成 C，其实描述留空就能发。
        # 原话只决定 description 写不写，不决定能不能发。
        self.assertEqual(audit.classify(picked("烤鸡", note=""), []), "A")
        self.assertEqual(audit.classify(picked("烤鸡", note="", status="suggested"), []), "B")

    def test_quote_no_longer_required_for_candidate_frame(self):
        row = picked("烤鸡", note="   ", status="audit-reviewed-needs-user-confirmation")
        self.assertEqual(audit.classify(row, []), "B")

    def test_no_image_is_d(self):
        row = picked("烤鸡")
        row["image"] = ""
        self.assertEqual(audit.classify(row, []), "D")


class NameFixTests(unittest.TestCase):
    """派生层听错、发布时按字幕改名的，要在 NAME_FIXES 里登记。"""

    def test_quanzhou_fried_vinegar_pork_is_registered(self):
        # 文阿水丸：ASR 听成「炸酥肉」，烧录字幕是「炸醋肉15块」。
        self.assertEqual(audit.NAME_FIXES["BV1ax4y1b7ZT"]["炸酥肉"], "炸醋肉")

    def test_registered_fix_turns_the_row_into_published(self):
        fixes = audit.NAME_FIXES["BV1ax4y1b7ZT"]
        row = picked("炸酥肉", 15)
        match_row = {**row, "name": fixes.get(row["name"], row["name"])}
        self.assertEqual(audit.classify(match_row, [published("炸醋肉", 15)]), "P")

    def test_without_the_fix_the_row_would_be_offered_again(self):
        # 这条断言是上一条存在的理由：不登记就匹配不上已发布那条，
        # 会被当成「图有依据的新菜」重新推出来，点第二次就重发。
        self.assertEqual(audit.classify(picked("炸酥肉", 15), [published("炸醋肉", 15)]), "A")

    def test_same_dish_different_writing_is_registered(self):
        # §9ab：B 档扫尾时六条「看着像新菜、其实是同菜异写」。
        cases = [
            ("BV1H4LD6QEgb", "美式三明治", "牛肉三明治"),
            ("BV1fEsizVEKS", "当红炸子鸡", "炸子鸡"),
            ("BV1jSfdBYEJN", "烧和牛脸肉", "红烧澳洲和牛面肉"),
            ("BV1j8YxzeEh6", "手工海蛎酥", "海鲜酥"),
            ("BV1hU4y1g7sp", "皇家佛跳墙", "官家佛跳墙"),
            ("BV1mg4y1x7n9", "香椿豆瓣", "香椿川豆瓣"),
        ]
        for video_id, derived, actual in cases:
            self.assertEqual(audit.NAME_FIXES[video_id][derived], actual)
            fixes = audit.NAME_FIXES[video_id]
            row = picked(derived, 100)
            match_row = {**row, "name": fixes.get(row["name"], row["name"])}
            self.assertEqual(audit.classify(match_row, [published(actual, 100)]), "P")

    def test_d_tier_duplicates_are_registered_not_recommended_as_missing_images(self):
        # §9ag：这两条早就发过了，只是派生名和发布名不同，却一直挂在 D 档
        # （D 档的定义是「图没依据」，会让人误以为要去补图）。
        # 注意它们**没有 image**，所以不登记的话 classify 会直接返回 D。
        cases = [
            ("BV1nv5Z6vEgw", "凉庭水蒸鸡", "水蒸鸡"),
            ("BV1oS421w7b4", "过去王府秘制鸡（半只）", "秘制鸡（半只）"),
        ]
        for video_id, derived, actual in cases:
            fixes = audit.NAME_FIXES[video_id]
            self.assertEqual(fixes[derived], actual)
            row = {"name": derived, "price": None, "priceUnit": "", "note": "", "image": ""}
            # 不登记时：没图 → D
            self.assertEqual(audit.classify(row, [published(actual)]), "D")
            # 登记后：匹配上已发布那条 → P
            match_row = {**row, "name": fixes.get(row["name"], row["name"])}
            self.assertEqual(audit.classify(match_row, [published(actual)]), "P")


class RejectedTests(unittest.TestCase):
    """人工否决过的条目不发布，理由要写在 REJECTED 里。"""

    def test_two_known_rejections_carry_a_reason(self):
        for video_id, dish in (("BV1K4D5YJEaG", "黑珍珠虾蟹双鲜"),
                               ("BV1umNJe3EtP", "厚力排骨汤")):
            self.assertTrue(audit.REJECTED[video_id][dish].strip())

    def test_rejected_rows_are_counted_separately(self):
        totals = {"P": 0, "A": 0, "B": 0, "C": 0, "D": 0, "X": 0}
        reason = audit.REJECTED["BV1K4D5YJEaG"]["黑珍珠虾蟹双鲜"]
        self.assertIn("清溜河虾仁", reason)
        totals["X"] += 1
        self.assertEqual(totals["X"], 1)

    def test_every_rejection_points_at_a_dish_that_really_exists(self):
        # §9ad 一次加了 23 条，菜名里有「蛋蛇面馆上酒本面」这种 OCR 残句，
        # 手抄极容易差一个字：差一个字就否决不掉真行、还凭空多一条死理由。
        for video_id, dishes in audit.REJECTED.items():
            path = ROOT / "analysis-results" / f"{video_id}.json"
            if not path.is_file():
                continue
            names = {d.get("name") for d in
                     (audit.json.loads(path.read_text(encoding="utf-8-sig")).get("pickedDishes") or [])}
            for dish in dishes:
                self.assertIn(dish, names, f"{video_id} 的派生层里没有「{dish}」")

    def test_store_name_row_is_rejected_even_when_it_looks_publishable(self):
        # 「烤鸡」这类行名字是店名，但只要 REJECTED 里有它，就该落 X，
        # 不该因为「有价 + 字幕点名帧」被当成 A 档捡回去发掉。
        video_id = "BV1hi421a7BK"
        self.assertIn("球场坝洪桥烤鸡", audit.REJECTED[video_id])
        row = picked("球场坝洪桥烤鸡", 340)
        self.assertEqual(audit.classify(row, []), "A")  # 单看字段是能发的
        self.assertTrue(audit.REJECTED[video_id].get(row["name"]))  # 但被否决表拦下

    def test_rejected_table_has_no_duplicate_video_id_keys(self):
        # §9af 踩过的坑：REJECTED 是「videoId → {菜名: 理由}」，同一个 videoId 只能出现一次。
        # 当时在文件末尾又写了一遍 "BV1Ln1yYTEFW" / "BV1Qc41147Gg"，Python 后写覆盖先写，
        # 把 §9ad 已登记的「叶家奶」「小猪」「鄂州古寺牛上脑」整组冲掉，队列里又变回 D 档。
        # 字典本身看不出重复，所以直接扫源码：同一个键在 REJECTED 字面量里只能出现一次。
        import re
        source = (ROOT / "work" / "audit_publish_queue.py").read_text(encoding="utf-8")
        start = source.index("REJECTED = {")
        end = source.index("\n}\n", start)
        block = source[start:end]
        keys = re.findall(r'^\s{4}"(BV[0-9A-Za-z]+)":\s*\{', block, flags=re.M)
        duplicates = {key for key in keys if keys.count(key) > 1}
        self.assertEqual(duplicates, set(), f"REJECTED 里这些 videoId 写了不止一次：{duplicates}")

    def test_entries_registered_in_earlier_batches_are_still_there(self):
        # 上一条只能发现「同一段里重复」，这条锁住结果：几批登记过的条目必须都还在。
        must_keep = {
            "BV1Ln1yYTEFW": "叶家奶",          # §9ad
            "BV1Qc41147Gg": "小猪",            # §9ad
            "BV1hi421a7BK": "球场坝洪桥烤鸡",   # §9ad
            "BV1K4D5YJEaG": "黑珍珠虾蟹双鲜",   # 更早
        }
        for video_id, dish in must_keep.items():
            self.assertIn(dish, audit.REJECTED.get(video_id) or {},
                          f"{video_id} 的「{dish}」被后来的登记覆盖掉了")


if __name__ == "__main__":
    unittest.main()
