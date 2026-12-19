import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from build_visitor_site import ROOT, audit, check, asset_path, same_readings, export_coordinates, encode
from release_snapshot import preview_root, public_proof, verify


class ReleaseTest(unittest.TestCase):
    def test_cross_platform_projection_keeps_one_release_snapshot(self):
        local = {"longitude": 101.80982366966741, "latitude": None, "price": 71.7}
        runner = dict(local, longitude=101.8098236696674)
        self.assertEqual(encode(export_coordinates(local)), encode(export_coordinates(runner)))
        self.assertEqual(local["longitude"], 101.80982366966741)
        self.assertEqual(export_coordinates(local)["price"], 71.7)
        self.assertNotEqual(export_coordinates(local), export_coordinates(dict(local, longitude=101.8098237)))

    def test_paths(self):
        for bad in ("../foo.jpg", "assets/images/../data.jpg", "assets/images/b.json",
                    "assets/images/a\\x.jpg", "assets/images/http:x.jpg"):
            with self.assertRaises(ValueError):
                asset_path(ROOT, bad)

    def test_mode(self):
        self.assertEqual(preview_root("http://127.0.0.1:4175"), "http://127.0.0.1:4175/")
        self.assertEqual(preview_root("http://192.168.1.5/"), "http://192.168.1.5/")
        with self.assertRaises(ValueError):
            preview_root("http://example.org/")
        manifest = {"snapshot": "v", "images": {"a": "b"}}
        public_proof(manifest, manifest)
        for proof in (None, {}, dict(manifest, images={}), dict(manifest, snapshot="w")):
            with self.assertRaises(ValueError):
                public_proof(manifest, proof)

    def test_git_blocks_only_release(self):
        report = dict(missing=[], invalid=[], untracked=["a"], changed=[], gitChecked=True, readingsTracked=True)
        check(report, False)
        with self.assertRaises(ValueError):
            check(report, True)
        report.update(untracked=[], changed=["b"])
        with self.assertRaises(ValueError):
            check(report, True)

    def test_reading_newlines_but_no_content_drift(self):
        self.assertTrue(same_readings(b'{\r\n"x": 1\r\n}', b'{\n"x": 1\n}'))
        self.assertFalse(same_readings(b'{"x":1}', b'{"x":2}'))
        self.assertFalse(same_readings(b'{"x":"a\\nb"}', b'{"x":"ab"}'))

    def test_readings_must_match_index_for_public_build(self):
        report = dict(missing=[], invalid=[], untracked=[], changed=[], gitChecked=True,
                      readingsTracked=True, readingsMatch=False)
        check(report, False)
        with self.assertRaisesRegex(ValueError, "阅读稿"):
            check(report, True)
        check(dict(report, readingsMatch=True), True)

    def test_missing_and_corrupt(self):
        with TemporaryDirectory() as tmp, patch("build_visitor_site.git_index", return_value={}):
            root = Path(tmp).resolve()
            img = "assets/images/a.jpg"
            (root / img).parent.mkdir(parents=True)
            (root / img).write_bytes(b"not a jpeg")
            rows = [dict(id="one", dishes=[dict(image=img)], coverImage="assets/images/b.jpg", quotes=[])]
            result = audit(rows, root, root)
            self.assertIn(img, result["invalid"])
            self.assertIn("assets/images/b.jpg", result["missing"])
            self.assertEqual(result["affected"][img], ["one"])
            with self.assertRaises(ValueError):
                check(result, False)

    def test_pairing(self):
        row = dict(id="a", name="店", quotes=["一句话"], dishes=[dict(price=2)])
        with self.assertRaises(ValueError):
            verify([row], [row], {"a": row})
        row.update(quoteMeta=[dict(startTime=1, endTime=2, method="text-transcript")])
        verify([row], [row], {"a": row})
        with self.assertRaises(ValueError):
            verify([row], [row], {"a": dict(row, dishes=[dict(price=3)])})
