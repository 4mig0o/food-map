"""§0.2.30：分析完成后的漏菜自检（cross_line_audit）单元测试。"""
import unittest

import cross_line_audit as audit


class CrossLineAuditTests(unittest.TestCase):
    def test_reports_a_dish_whose_price_sits_on_the_next_line(self):
        """用户 2026-11-11 截图发现的隔山肉，自检必须能报出来。"""
        candidates = [{"name": "隔山肉猪大肠小肚", "priceStatus": "unknown",
                       "nameEvidenceTime": 190.05, "reviewTier": "clue",
                       "contextUncertain": False}]
        items = [
            {"time": 190.05, "text": "真探唐仁杰 隔山肉猪大肠小肚"},
            {"time": 190.55, "text": "真探唐仁杰 65块一斤"},
        ]
        got = audit.audit_cross_line_prices(candidates, items)
        self.assertEqual(got["count"], 1)
        self.assertEqual(got["suspected"][0]["name"], "隔山肉猪大肠小肚")
        self.assertIn("65块一斤", got["suspected"][0]["priceText"])

    def test_ignores_context_uncertain_names(self):
        """contextUncertain=True 的候选是 OCR 残片，不报（2026-11-11 收紧）。"""
        candidates = [{"name": "医小家王", "priceStatus": "unknown",
                       "nameEvidenceTime": 236.6, "contextUncertain": True}]
        items = [{"time": 237.0, "text": "真探唐仁杰 41块钱"}]
        self.assertEqual(audit.audit_cross_line_prices(candidates, items)["count"], 0)

    def test_ignores_dishes_already_published(self):
        """已发布的菜（含变体名）不是漏菜。"""
        candidates = [
            {"name": "蛋白炖鲜奶", "priceStatus": "unknown", "nameEvidenceTime": 69.5},
            {"name": "牛油多士", "priceStatus": "unknown", "nameEvidenceTime": 118.5},
            {"name": "东西拼老上海熏鱼", "priceStatus": "unknown", "nameEvidenceTime": 23.9},
        ]
        items = [{"time": 70.0, "text": "真探唐仁杰 35块"},
                 {"time": 119.0, "text": "真探唐仁杰 18块"},
                 {"time": 24.0, "text": "真探唐仁杰 老上海熏鱼98块"}]
        published = {"蛋白炖鲜奶", "鲜油多士", "老上海熏鱼"}
        self.assertEqual(audit.audit_cross_line_prices(candidates, items, published)["count"], 0)

    def test_ignores_a_dish_that_already_has_a_price(self):
        candidates = [{"name": "福绵鸭", "priceStatus": "known",
                       "nameEvidenceTime": 125.5}]
        items = [{"time": 127.0, "text": "41块"}]
        self.assertEqual(audit.audit_cross_line_prices(candidates, items)["count"], 0)

    def test_ignores_menu_board_and_poster_lines(self):
        candidates = [{"name": "白切鸡", "priceStatus": "unknown", "nameEvidenceTime": 10.0}]
        items = [
            {"time": 10.0, "text": "58 58 38 稻香 火腩 香墨鱼饼 土猪肉 莲藕煲 68 56 38 138 68"},
            {"time": 10.5, "text": "价18元／只 满了80元 绞子1份 不含酒水、其他"},
        ]
        self.assertEqual(audit.audit_cross_line_prices(candidates, items)["count"], 0)

    def test_ignores_whole_meal_amounts(self):
        candidates = [{"name": "腰花", "priceStatus": "unknown", "nameEvidenceTime": 55.0}]
        items = [{"time": 55.5, "text": "共57块"}, {"time": 56.0, "text": "人均50块钱"}]
        self.assertEqual(audit.audit_cross_line_prices(candidates, items)["count"], 0)

    def test_ignores_ocr_fragment_names(self):
        """「医小家王」这类残片：含「家王」但没有食材/做法字，2026-11-11 收紧后不报。"""
        candidates = [{"name": "医小家王", "priceStatus": "unknown",
                       "nameEvidenceTime": 236.6, "contextUncertain": False}]
        items = [{"time": 237.0, "text": "41块钱"}]
        self.assertEqual(audit.audit_cross_line_prices(candidates, items)["count"], 0)

    def test_ignores_names_with_digits_or_punctuation(self):
        candidates = [{"name": "65块", "priceStatus": "unknown", "nameEvidenceTime": 10.0},
                      {"name": "a b", "priceStatus": "unknown", "nameEvidenceTime": 10.0}]
        items = [{"time": 10.5, "text": "65块一斤"}]
        self.assertEqual(audit.audit_cross_line_prices(candidates, items)["count"], 0)

    def test_window_is_three_seconds(self):
        candidates = [{"name": "隔山肉猪大肠小肚", "priceStatus": "unknown", "nameEvidenceTime": 10.0}]
        near = [{"time": 12.5, "text": "65块一斤"}]
        far = [{"time": 14.0, "text": "65块一斤"}]
        self.assertEqual(audit.audit_cross_line_prices(candidates, near)["count"], 1)
        self.assertEqual(audit.audit_cross_line_prices(candidates, far)["count"], 0)

    def test_empty_inputs_are_safe(self):
        self.assertEqual(audit.audit_cross_line_prices([], [])["count"], 0)
        self.assertEqual(audit.audit_cross_line_prices(None, None)["count"], 0)


if __name__ == "__main__":
    unittest.main()
