import json
import tempfile
import unittest
from pathlib import Path
from zipfile import ZipFile

import recovery_points as points


class RecoveryPointTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.parent = Path(temp.name)
        self.root = self.parent / "project"
        self.directory = self.parent / "points"
        data = self.root / "data"
        data.mkdir(parents=True)
        (data / "restaurants.json").write_bytes(b"[]\n")
        (data / "confirmed-restaurants.json").write_bytes(b"{}")

    def test_round_trip_optional_files_and_existing_destination(self):
        point = points.create(self.root, self.directory)
        output = self.parent / "restored"
        points.restore(point, output)
        self.assertEqual((output / "restaurants.json").read_bytes(), b"[]\n")
        self.assertEqual({p.name for p in output.iterdir()}, points.REQUIRED)
        with self.assertRaises(FileExistsError):
            points.restore(point, output)
        self.assertEqual(points.retention(self.directory)["keep"], [point.name])

    def test_corruption_fails_without_partial_restore(self):
        point = points.create(self.root, self.directory)
        damaged = self.directory / "food-map-corrupt.zip"
        with ZipFile(point) as source, ZipFile(damaged, "w") as target:
            for name in source.namelist():
                target.writestr(name, b"[1]" if name == "restaurants.json" else source.read(name))
        output = self.parent / "restored"
        with self.assertRaises(ValueError):
            points.restore(damaged, output)
        self.assertFalse(output.exists())
        with self.assertRaises(ValueError):
            points.retention(self.directory)

    def test_pending_transaction_and_live_writer(self):
        with points.storage.write_session(self.root), self.assertRaises(RuntimeError):
            points.create(self.root, self.directory)
        (self.root / points.storage.TRANSACTION).write_text("{}")
        with self.assertRaises(RuntimeError):
            points.create(self.root, self.directory)
        self.assertFalse(list(self.directory.glob("*.zip")))

    def test_plan_keeps_latest_three_and_fourteen_daily_points(self):
        point = points.create(self.root, self.directory)
        with ZipFile(point) as seed:
            raw = {n: seed.read(n) for n in seed.namelist()}
        point.unlink()
        for day in range(1, 17):
            for hour in (8, 9, 10):
                archive = self.directory / f"food-map-{day}-{hour}.zip"
                manifest = json.loads(raw["manifest.json"])
                manifest["createdAt"] = f"2026-11-{day:02}T{hour:02}:00:00+00:00"
                with ZipFile(archive, "w") as target:
                    for name, payload in raw.items():
                        target.writestr(name, json.dumps(manifest) if name == "manifest.json" else payload)
        result = points.retention(self.directory)
        self.assertEqual(len(result["keep"]), 16)
        self.assertIn("food-map-3-10.zip", result["keep"])
        self.assertIn("food-map-2-10.zip", result["eligible"])
        self.assertEqual(len(list(self.directory.glob("*.zip"))), 48)
