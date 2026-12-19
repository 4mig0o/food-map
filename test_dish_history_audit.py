import unittest
from pathlib import Path
from unittest.mock import patch

import audit_dish_history as audit


class HistoryAuditTests(unittest.TestCase):
    def setUp(self):
        self.dish = dict(name="虾饺", variant="一份", image="main.jpg", images=["extra.jpg"],
                         price=96, priceCurrency="HKD", sourceTime=37, verificationStatus="verified")

    def test_different_variant_and_similar_name_not_merged(self):
        kinds = [delta[3] for delta in audit.changes([self.dish], [
            dict(self.dish, variant="单个"), dict(self.dish, name="鲜虾饺")])]
        self.assertCountEqual(kinds, ["规格消失或合并疑点", "新增", "新增"])

    def test_identical_time_never_confirms_rename(self):
        change = next(row for row in audit.changes([self.dish], [dict(self.dish, name="叉烧包")])
                      if row[1])
        self.assertEqual(change[3], "改名或合并疑点")

    def test_ambiguous_duplicates(self):
        self.assertEqual(next(audit.changes([self.dish] * 2, [self.dish]))[3], "同名多项或标识不全")

    def test_price_and_evidence(self):
        old = dict(self.dish, price=None, priceStatus="not_mentioned", sourceTime=11)
        fields = {entry[3]: entry[4] for entry in audit.changes([old], [self.dish])}
        self.assertEqual({"价格", "证据"}, set(fields))
        verdict, why = audit.assess("价格", fields["价格"], [old], [self.dish], True)
        self.assertEqual(verdict, audit.CHECK)
        self.assertIn("未提及", why)

    def test_currency_and_spec_changes(self):
        old = dict(self.dish, priceCurrency="CNY", quantity=2)
        self.assertEqual({c[3] for c in audit.changes([old], [self.dish])}, {"价格", "规格"})

    def test_image_evidence_required(self):
        args = ("附图", ["images"], [self.dish], [dict(self.dish, images=[])])
        self.assertEqual(audit.assess(*args, True)[0], audit.HIGH)
        self.assertEqual(audit.assess(*args, False)[0], audit.CHECK)

    def test_source_directory_protected(self):
        with self.assertRaises(ValueError):
            audit.locations(Path.cwd(), Path.cwd() / "reports")

    def test_equal_after_reorder_and_time_conversion(self):
        a, b = self.dish, dict(self.dish, name="蛋挞")
        self.assertFalse(list(audit.changes([a, b], [b, a])))
        self.assertEqual(audit.iso("2026-10-19T03:37:05.314871+00:00"),
                         audit.stamp(Path("restaurants-20261019-113705-314871.json")))

    def test_backup_only_and_missing_photo(self):
        raw = dict(current={"BV1": dict(hash="new", name="样例")}, mirrors={"BV1": "new"},
                   states={"old": [self.dish], "new": [dict(self.dish, images=[])]},
                   events={"BV1": [dict(at="2026", source="restaurants-backup", hash="old",
                                        ref="store", copies=9),
                                   dict(at="", source="restaurants", hash="new", ref="now")]},
                   progress={}, samples={}, counts={}, issues=[])
        with patch.object(audit, "photo_status", return_value="缺文件"):
            stats = audit.analyze(Path("."), raw)
            self.assertEqual(stats["stores"][0]["formalBackups"], 9)
            self.assertEqual(stats["stores"][0]["verdict"], audit.CHECK)
            raw["events"]["BV1"].append(dict(at="2025", source="history", hash="old", ref="history"))
            self.assertEqual(audit.analyze(Path("."), raw)["stores"][0]["verdict"], audit.CHECK)
        with patch.object(audit, "photo_status", return_value="存在"):
            self.assertEqual(audit.analyze(Path("."), raw)["stores"][0]["verdict"], audit.HIGH)


if __name__ == "__main__":
    unittest.main()
