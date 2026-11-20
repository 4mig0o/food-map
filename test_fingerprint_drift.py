"""分层指纹：它要能区分「文件内容变了」和「文件只是被搬过」，并且能归因。

这两个性质都是实测踩出来的，不是设计偏好：

* 模型文件复制/解压后 mtime 变、字节不变 → 旧实现让全库 181 支缓存 0 命中；
* 改一句 tier 注释也会让全库变成「需要重新分析」，而其实只需原地重定级。
"""

import json
import os
import tempfile
import time
import unittest
from pathlib import Path

import fingerprint_drift
from video_analyzer import (ANALYSIS_VERSION, CACHED_FINGERPRINT_PARTS, FINGERPRINT_PART_NAMES,
                            analysis_fingerprint, file_digest, fingerprint_parts)


class FingerprintTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for name in ("dish_evidence.py", "dish_context.py", "dish_quality.py",
                     "dish_images.py", "dish_table.py", "dish_tier.py",
                     "dish_eat.py", "dish_note.py", "dish_pick.py", "dish_shot.py"):
            (self.root / name).write_text("# rule %s\n" % name, encoding="utf-8")
        (self.root / "models" / "rapidocr").mkdir(parents=True)
        (self.root / "models" / "yunet").mkdir(parents=True)
        (self.root / "models" / "rapidocr" / "det.onnx").write_bytes(b"onnx-det" * 100)
        (self.root / "models" / "yunet" / "face.onnx").write_bytes(b"onnx-face" * 100)
        (self.root / "models" / "whisper-base").mkdir()
        (self.root / "models" / "whisper-base" / "model.bin").write_bytes(b"w" * 1000)
        self.previous_drift_root = fingerprint_drift.ROOT
        fingerprint_drift.ROOT = self.root

    def tearDown(self):
        fingerprint_drift.ROOT = self.previous_drift_root
        self.tmp.cleanup()

    def parts(self):
        return fingerprint_parts(self.root)

    # ── 稳定性 ────────────────────────────────────────────────────────────

    def test_five_named_parts(self):
        self.assertEqual(set(self.parts()), set(FINGERPRINT_PART_NAMES))

    def test_derived_part_is_excluded_from_composite(self):
        before = analysis_fingerprint(self.root)
        derived_before = self.parts()["derived"]
        (self.root / "dish_pick.py").write_text("# rule changed\n", encoding="utf-8")
        # 派生模块只影响 pickedDishes，重算即可，不该作废整份缓存
        self.assertEqual(before, analysis_fingerprint(self.root))
        self.assertNotEqual(derived_before, self.parts()["derived"])
        self.assertNotIn("derived", CACHED_FINGERPRINT_PARTS)

    def test_model_mtime_does_not_change_fingerprint(self):
        """复制/解压/恢复备份会改 mtime，字节没变就不该让缓存失效。"""
        before = analysis_fingerprint(self.root)
        model = self.root / "models" / "rapidocr" / "det.onnx"
        stamp = time.time() + 3600
        os.utime(model, (stamp, stamp))
        self.assertEqual(before, analysis_fingerprint(self.root))

    def test_model_content_change_does_change_fingerprint(self):
        before = analysis_fingerprint(self.root)
        (self.root / "models" / "rapidocr" / "det.onnx").write_bytes(b"onnx-det-v2" * 100)
        self.assertNotEqual(before, analysis_fingerprint(self.root))

    def test_rule_content_change_moves_only_its_part(self):
        before = self.parts()
        (self.root / "dish_tier.py").write_text("# tier v2\n", encoding="utf-8")
        after = self.parts()
        self.assertEqual(before["tier"] == after["tier"], False)
        for name in ("core", "extract", "models", "derived"):
            self.assertEqual(before[name], after[name], name)

    def test_file_digest_survives_mtime(self):
        path = self.root / "dish_tier.py"
        first = file_digest(path)
        os.utime(path, (time.time() + 60, time.time() + 60))
        self.assertEqual(first, file_digest(path))

    # ── 归因 ──────────────────────────────────────────────────────────────

    def result_for(self, parts):
        return {"analysisVersion": ANALYSIS_VERSION, "analysisFingerprint": "x",
                "analysisFingerprintParts": dict(parts)}

    def test_fresh_when_all_parts_match(self):
        verdict = fingerprint_drift.classify(self.result_for(self.parts()), self.parts())
        self.assertEqual(verdict["level"], "fresh")
        self.assertEqual(verdict["changed"], [])

    def test_re_tier_when_only_tier_part_moved(self):
        stored = self.parts()
        (self.root / "dish_tier.py").write_text("# tier v2\n", encoding="utf-8")
        verdict = fingerprint_drift.classify(self.result_for(stored), self.parts())
        self.assertEqual(verdict["level"], "re-tier")
        self.assertEqual(verdict["changed"], ["tier"])

    def test_re_extract_when_extract_part_moved(self):
        stored = self.parts()
        (self.root / "dish_evidence.py").write_text("# evidence v2\n", encoding="utf-8")
        verdict = fingerprint_drift.classify(self.result_for(stored), self.parts())
        self.assertEqual(verdict["level"], "re-extract")
        self.assertIn("extract", verdict["changed"])

    def test_re_run_when_a_model_moved(self):
        stored = self.parts()
        (self.root / "models" / "yunet" / "face.onnx").write_bytes(b"onnx-face-v2" * 100)
        verdict = fingerprint_drift.classify(self.result_for(stored), self.parts())
        self.assertEqual(verdict["level"], "re-run")

    def test_untracked_when_parts_are_missing(self):
        verdict = fingerprint_drift.classify({"analysisFingerprint": "old"}, self.parts())
        self.assertEqual(verdict["level"], "untracked")

    def test_legacy_cache_with_matching_composite_is_fresh(self):
        composite = analysis_fingerprint(self.root)
        verdict = fingerprint_drift.classify({"analysisFingerprint": composite}, self.parts())
        self.assertEqual(verdict["level"], "fresh")

    def test_version_bump_forces_re_run(self):
        stored = self.parts()
        verdict = fingerprint_drift.classify(
            {**self.result_for(stored), "analysisVersion": "2020-01-01-old"}, self.parts())
        self.assertEqual(verdict["level"], "re-run")
        self.assertIn("分析版本", verdict["reason"])


class DriftReportTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        for name in ("dish_evidence.py", "dish_context.py", "dish_quality.py",
                     "dish_images.py", "dish_table.py", "dish_tier.py"):
            (self.root / name).write_text("# rule\n", encoding="utf-8")
        self.previous_drift_root = fingerprint_drift.ROOT
        fingerprint_drift.ROOT = self.root

    def tearDown(self):
        fingerprint_drift.ROOT = self.previous_drift_root
        self.tmp.cleanup()

    def test_scan_reads_the_corpus(self):
        (self.root / "analysis-results").mkdir()
        (self.root / "analysis-results" / "BV1xx.json").write_text(json.dumps(
            {"analysisVersion": ANALYSIS_VERSION,
             "analysisFingerprintParts": fingerprint_parts(self.root),
             "dishCandidates": [], "pickedDishes": []}),
            encoding="utf-8")
        rows = fingerprint_drift.scan(self.root)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["level"], "fresh")
        self.assertEqual(rows[0]["id"], "BV1xx")


if __name__ == "__main__":
    unittest.main()
