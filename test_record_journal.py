"""Crash replay for a point edit, including a second interruption during recovery."""
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import restaurant_storage as storage


class RecordJournalTests(unittest.TestCase):
    def test_replay_at_every_document_boundary(self):
        names = ("restaurants.json", "confirmed-restaurants.json", "dish-review-history.json")
        rows = [{"sourceVideoId": f"BV{i:010}", "dishes": [str(i)]} for i in range(30)]
        edited = copy.deepcopy(rows)
        bv = edited[4]["sourceVideoId"]
        edited[4]["dishes"] = ["replacement"]
        history = {bv: [{"dishes": rows[4]["dishes"]}]}
        for interrupted in names:
            with self.subTest(file=interrupted), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                def seed(name, value):
                    storage.write_json(root / "data" / name, value)
                seed(names[0], rows)
                seed(names[1], storage.compatibility_copy(rows))
                seed(names[2], {})
                write = storage.write_json
                def fail(path, value):
                    if path.name == interrupted:
                        raise OSError("test interruption")
                    write(path, value)
                with patch.object(storage, "write_json", fail):
                    with self.assertRaises(OSError):
                        storage.save_restaurants(root, edited, {names[2]: history})
                    with self.assertRaises(OSError):
                        storage.recover(root)
                journal = storage.read_json(root / storage.TRANSACTION)["recordUpdatesV1"]
                self.assertEqual(set(journal), set(names))
                for updates in journal.values():
                    self.assertEqual(list(updates), [bv])
                self.assertTrue(storage.recover(root))
                self.assertFalse(storage.recover(root))
                for name, expected in zip(names, (edited, storage.compatibility_copy(edited), history)):
                    self.assertEqual(storage.read_json(root / "data" / name), expected)

    def test_structural_edits_keep_legacy_replay(self):
        a = {"sourceVideoId": "BV0000000001"}
        b = {"sourceVideoId": "BV0000000002"}
        self.assertIsNone(storage.record_updates("restaurants.json", [a,b], [b,a]))
        self.assertIsNone(storage.record_updates("restaurants.json", [a,b], [a]))
        self.assertIsNone(storage.record_updates("confirmed-restaurants.json", {"a":a}, {"b":b}))
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            storage.write_json(root / storage.TRANSACTION, {"restaurants.json": [a]})
            self.assertTrue(storage.recover(root))
            self.assertEqual(storage.read_json(root / "data/restaurants.json"), [a])
