"""The shared catalog loader falls back only when the file is absent."""
from pathlib import Path
import tempfile
import unittest

from luo import _sdk_file, onebot_catalog


class CatalogFile(unittest.TestCase):
    def test_missing_uses_baseline_and_invalid_file_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "_sdk_local.json"
            catalog, _ = _sdk_file.load(path)
            self.assertIs(catalog["ACTIONS"], onebot_catalog.ACTIONS)

            path.write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "摘要"):
                _sdk_file.load(path)

    def test_dangling_link_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "_sdk_local.json"
            try:
                path.symlink_to("absent")
            except OSError as error:
                if getattr(error, "winerror", None) == 1314:
                    self.skipTest("Windows user lacks permission to create symlinks")
                raise
            with self.assertRaisesRegex(RuntimeError, "_sdk_local.json"):
                _sdk_file.load(path)
