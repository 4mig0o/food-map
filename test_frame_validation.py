"""Fast frame checks retain traversal and symlink protections."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import server


class FrameValidationTests(unittest.TestCase):
    def test_shared_directory_resolved_once(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            frames = root / 'frames'
            frames.mkdir()
            for index in range(50):
                (frames / f'{index}.jpg').touch()
            resolve = Path.resolve
            with patch.object(server, 'ROOT', root), patch.object(Path, 'resolve', autospec=True, side_effect=resolve) as spy:
                self.assertTrue(server.analysis_frames_available([f'frames/{index}.jpg' for index in range(50)]))
                self.assertEqual(spy.call_count, 1)

    def test_invalid_missing_and_traversal(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            with patch.object(server, 'ROOT', root):
                for value in (None, '', 'missing.jpg', '../outside.jpg'):
                    self.assertFalse(server.analysis_frames_available([value]))

    def test_external_symlink_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryDirectory() as outside:
            root = Path(folder).resolve()
            target = Path(outside) / 'outside.jpg'
            target.touch()
            try:
                (root / 'file.jpg').symlink_to(target)
                (root / 'frames').symlink_to(Path(outside), target_is_directory=True)
            except OSError:
                self.skipTest('Symlink creation is not available')
            with patch.object(server, 'ROOT', root):
                self.assertFalse(server.analysis_frames_available(['file.jpg']))
                self.assertFalse(server.analysis_frames_available(['frames/outside.jpg']))


if __name__ == '__main__':
    unittest.main()
