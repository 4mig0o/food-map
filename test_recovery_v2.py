"""V2 recovery contract and backward compatibility."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import recovery_points as rp
import review_progress


class RecoveryV2(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / "product"
        self.points = self.base / "points"
        self.output = self.base / "output"
        self.video = "BV1aWpMzJEew"
        self.media = ["assets/images/" + name + ".jpg" for name in ("cover", "main", "extra", "old")]
        for name in self.media:
            p = self.root / name
            p.parent.mkdir(exist_ok=True, parents=True)
            p.write_bytes(name.encode())
        self.row = dict(sourceVideoId=self.video, coverImage=self.media[0],
                        dishes=[dict(image=self.media[1], images=[self.media[2]])])
        self.put("restaurants.json", [self.row])
        self.put("confirmed-restaurants.json", {self.video: self.row})
        self.put("store-overall-review-readings.json", {"text": "甲，乙。"})
        self.put("dish-review-history.json", {self.video: [{"dishes": [{"image": self.media[3]}]}]})
        self.progress, self.entry = review_progress.prepare_record(self.root, self.row, "completed", "1")
        self.put("dish-review-progress.json", self.progress)

    def put(self, name, obj):
        p = self.root / "data" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf8")

    def make(self, mode="light"):
        return rp.create(self.root, self.points, mode)

    def test_both_modes_restore_exact_data_and_hashes(self):
        for mode in ("full", "light"):
            with self.subTest(mode=mode):
                point = self.make(mode)
                info = rp.inspect_point(point)
                self.assertEqual((info["format"], info["mode"], info["snapshotCount"]), (2, mode, 1))
                self.assertEqual(info["images"], {n: rp._sha(n.encode()) for n in self.media})
                out = self.output / mode
                out.mkdir(parents=True)
                rp.restore(point, out, project=True)
                for name, digest in info["sha256"].items():
                    if digest:
                        self.assertEqual((self.root / "data" / name).read_bytes(),
                                         (out / "data" / name).read_bytes())
                for name in self.media:
                    self.assertEqual((out / name).exists(), mode == "full")
                    if mode == "full":
                        self.assertEqual((out / name).read_bytes(), name.encode())
                with self.assertRaises(FileExistsError):
                    rp.restore(point, out)

    def test_v1_legacy_flat_layout(self):
        old = self.base / "old.zip"
        entries = dict.fromkeys(rp.FILES)
        with ZipFile(old, "w") as z:
            for name in rp.REQUIRED:
                data = (self.root / "data" / name).read_bytes()
                z.writestr(name, data)
                entries[name] = rp._sha(data)
            z.writestr("manifest.json", json.dumps(dict(format=1, sha256=entries)))
        self.assertEqual(rp.restore(old, self.output)["format"], 1)
        self.assertEqual({p.name for p in self.output.iterdir()}, rp.REQUIRED)

    def test_retired_missing_images_report_only(self):
        old = {"sourceVideoId": "BV1dejR6xERT", "dishes": [{"image": "assets/images/missing.jpg"}]}
        review_progress.prepare_record(self.root, old, "completed", "0")
        info = rp.restore(self.make("full"), self.output)
        self.assertEqual(info["missingHistoricalImages"],
                         [{"videoId": old["sourceVideoId"], "path": "assets/images/missing.jpg"}])
        self.assertEqual(json.loads((self.output / "data/restaurants.json").read_bytes()), [self.row])

    def test_required_images_missing_even_light_fails(self):
        for name in self.media:
            p = self.root / name
            p.unlink()
            with self.assertRaises(FileNotFoundError):
                self.make()
            p.write_bytes(name.encode())
        self.assertFalse(list(self.points.glob("*.zip")))

    def test_missing_snapshot_and_wrong_snapshot_contents(self):
        p = next((self.root / "data/review-samples").glob("*.json"))
        sample = json.loads(p.read_bytes())
        sample["at"] = "changed"
        p.write_text(json.dumps(sample))
        with self.assertRaisesRegex(ValueError, "snapshot"):
            self.make()
        p.unlink()
        with self.assertRaisesRegex(ValueError, "snapshot"):
            self.make()

    def test_invalid_paths_and_cross_video(self):
        for name in ("assets/images/../../outside.jpg", "assets/images/NUL.jpg", "/tmp/h.jpg",
                     "assets/images/C:/h.jpg", "assets/images/a.jpg:x.jpg", r"assets/images/..\x.jpg",
                     "assets/images/covers/BV1dejR6xERT.jpg"):
            self.row["dishes"][0]["images"] = [name]
            self.put("restaurants.json", [self.row])
            with self.assertRaises(ValueError):
                self.make()

    def test_archive_cannot_escape_or_silently_drop_images(self):
        good = self.make("full")
        for kind in ("path", "remove", "damage", "case"):
            bad = self.base / f"{kind}.zip"
            with ZipFile(good) as z, ZipFile(bad, "w") as out:
                info = json.loads(z.read("manifest.json"))
                if kind == "path":
                    info["sha256"]["../escaped"] = rp._sha(b"{}")
                    out.writestr("../escaped", b"{}")
                if kind == "case":
                    out.writestr("Restaurants.json", b"[]")
                if kind == "remove":
                    del info["images"][self.media[2]]
                for name in z.namelist():
                    if name == "manifest.json" or (kind == "remove" and name == self.media[2]):
                        continue
                    data = z.read(name)
                    out.writestr(name, b"corrupt" if kind == "damage" and name == self.media[2] else data)
                out.writestr("manifest.json", json.dumps(info))
            with self.assertRaises(ValueError):
                rp.restore(bad, self.output)
            self.assertFalse(self.output.exists())
            self.assertFalse((self.base / "escaped").exists())

    def test_rollback_on_io_failure(self):
        point = self.make("full")
        self.output.mkdir()
        with patch.object(rp, "_write", side_effect=OSError("disk full")), self.assertRaises(OSError):
            rp.restore(point, self.output)
        self.assertEqual(list(self.output.iterdir()), [])
        with patch.object(os, "fsync", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.make()
        self.assertEqual(list(self.points.iterdir()), [point])

    def test_local_discovery_covers_validated_without_fetching_remote(self):
        self.put("discovered-videos.json", [{"cover": "https://example.invalid/cover.jpg"}])
        self.make()
        self.put("discovered-videos-extra.json", [{"cover": "assets/images/../../outside.jpg"}])
        with self.assertRaises(ValueError):
            self.make()

    def test_snapshot_chain(self):
        review_progress.record(self.root, self.row, "pending", "2")
        self.assertEqual(rp.inspect_point(self.make())["snapshotCount"], 2)
        (self.root / "data/review-samples" /
         f"{self.video}-{self.entry['snapshot']}.json").unlink()
        with self.assertRaisesRegex(ValueError, "snapshot"):
            self.make()

    def test_linked_source(self):
        if os.name == "nt":
            # Junctions do not require Windows developer mode or elevation.
            import _winapi
            junction = self.root / "assets"
            external = self.base / "external"
            junction.rename(external)
            _winapi.CreateJunction(str(external), str(junction))
            with self.assertRaises(ValueError):
                self.make()
            return
        p = self.root / self.media[2]
        p.unlink()
        try:
            p.symlink_to(self.root / self.media[1])
        except OSError:
            self.skipTest("Symlink creation unavailable")
        with self.assertRaises(ValueError):
            self.make()


if __name__ == "__main__":
    unittest.main()
