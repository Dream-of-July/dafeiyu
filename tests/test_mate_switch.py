"""The group member switch survives restarts and never blocks a rollback."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace as NS

from luo import controls


class MateSwitch(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.app = NS(home=Path(folder.name), controls=dict(controls.DEFAULTS))

    def save(self, **flags):
        controls.save(self.app, flags, controls.version(self.app.controls))
        self.assertEqual(controls.load(self.app.home), self.app.controls)
        return json.loads((self.app.home/'controls.json').read_text())

    def test_off_by_default_and_kept_out_of_the_shared_file(self):
        self.assertIs(controls.load(self.app.home)['mate'], False)
        self.assertNotIn('mate', self.save(tone=False))
        self.assertFalse((self.app.home/'mate.json').exists())
        self.assertNotIn('mate', self.save(mate=True))
        self.assertIs(controls.load(self.app.home)['mate'], True)
        self.save(tone=True)
        self.assertIs(controls.load(self.app.home)['mate'], True)
        self.save(mate=False)
        self.assertIs(controls.load(self.app.home)['mate'], False)

    def test_second_write_failure_rolls_back_and_can_retry(self):
        self.save(tone=False)
        path = self.app.home/'controls.json'
        before = path.read_bytes()
        write = controls.emoji_library._write
        order = []
        def fail_mate(path, value):
            order.append(path.name)
            if path.name == 'mate.json':
                raise OSError('fixture')
            write(path, value)
        with patch.object(controls.emoji_library, '_write', fail_mate):
            with self.assertRaises((ValueError, OSError)):
                self.save(mate=True, tone=True)
        self.assertEqual(order, ['controls.json', 'mate.json', 'controls.json'])
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(controls.load(self.app.home), self.app.controls)
        self.save(mate=True, tone=True)

    def test_first_save_failure_restores_absent_file(self):
        write = controls.emoji_library._write
        def fail_mate(path, value):
            if path.name == 'mate.json':
                raise ValueError('fixture')
            write(path, value)
        with patch.object(controls.emoji_library, '_write', fail_mate):
            with self.assertRaises(ValueError):
                self.save(mate=True, tone=False)
        self.assertFalse((self.app.home/'controls.json').exists())
        self.assertEqual(controls.load(self.app.home), self.app.controls)
        self.save(mate=True, tone=False)

    def test_stale_form_keeps_it_and_bad_values_fail(self):
        self.save(mate=True)
        form = {k: v for k, v in self.app.controls.items() if k != 'mate'}
        controls.save(self.app, form, controls.version(self.app.controls))
        self.assertIs(controls.load(self.app.home)['mate'], True)
        with self.assertRaises(ValueError):
            self.save(mate=1)


if __name__ == '__main__':
    unittest.main()
