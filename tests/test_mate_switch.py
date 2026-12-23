"""The only way she chats is on for everyone, and switches kept in their own file never block a rollback."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace as NS

from luo import controls


class OwnFiles(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.app = NS(home=Path(folder.name), controls=dict(controls.DEFAULTS))

    def save(self, **flags):
        controls.save(self.app, flags, controls.version(self.app.controls))
        self.assertEqual(controls.load(self.app.home), self.app.controls)
        return json.loads((self.app.home/'controls.json').read_text())

    def test_one_way_to_chat_for_new_and_old_data_alike(self):
        self.assertIs(controls.load(self.app.home)['mate'], True)
        self.assertNotIn('mate', self.save(tone=False))
        # Data from a release that still had the switch: its file is neither obeyed nor removed.
        old = self.app.home/'mate.json'
        old.write_text('{"mate":false}')
        old.chmod(0o600)
        self.assertIs(controls.load(self.app.home)['mate'], True)
        self.save(tone=True)
        self.assertEqual(old.read_text(), '{"mate":false}')
        with self.assertRaises(ValueError):
            self.save(mate=False)
        self.assertIs(controls.load(self.app.home)['mate'], True)

    def test_second_write_failure_rolls_back_and_can_retry(self):
        self.save(tone=False)
        path = self.app.home/'controls.json'
        before = path.read_bytes()
        write = controls.emoji_library._write
        order = []
        def fail_shield(path, value):
            order.append(path.name)
            if path.name == 'shield.json':
                raise OSError('fixture')
            write(path, value)
        with patch.object(controls.emoji_library, '_write', fail_shield):
            with self.assertRaises((ValueError, OSError)):
                self.save(shield=False, tone=True)
        self.assertEqual(order, ['controls.json', 'shield.json', 'controls.json'])
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(controls.load(self.app.home), self.app.controls)
        self.save(shield=False, tone=True)

    def test_first_save_failure_restores_absent_file(self):
        write = controls.emoji_library._write
        def fail_shield(path, value):
            if path.name == 'shield.json':
                raise ValueError('fixture')
            write(path, value)
        with patch.object(controls.emoji_library, '_write', fail_shield):
            with self.assertRaises(ValueError):
                self.save(shield=False, tone=False)
        self.assertFalse((self.app.home/'controls.json').exists())
        self.assertEqual(controls.load(self.app.home), self.app.controls)
        self.save(shield=False, tone=False)

    def test_shield_is_on_until_switched_off_and_stays_out_of_the_shared_file(self):
        self.assertIs(controls.load(self.app.home)['shield'], True)
        self.assertNotIn('shield', self.save(tone=False))
        self.assertFalse((self.app.home/'shield.json').exists())
        self.assertNotIn('shield', self.save(shield=False))
        self.save(tone=True)
        self.assertIs(controls.load(self.app.home)['shield'], False)
        self.save(shield=True)
        self.assertIs(controls.load(self.app.home)['shield'], True)
        with self.assertRaises(ValueError):
            self.save(shield='yes')

    def test_both_side_files_roll_back_together(self):
        write = controls.emoji_library._write
        def fail_shield(path, value):
            if path.name == 'shield.json':
                raise OSError('fixture')
            write(path, value)
        with patch.object(controls.emoji_library, '_write', fail_shield):
            with self.assertRaises((ValueError, OSError)):
                self.save(mate=True, shield=False, tone=False)
        self.assertEqual(controls.load(self.app.home), self.app.controls)

    def test_stale_form_keeps_it_and_bad_values_fail(self):
        self.save(mate=True)
        form = {k: v for k, v in self.app.controls.items() if k != 'mate'}
        controls.save(self.app, form, controls.version(self.app.controls))
        self.assertIs(controls.load(self.app.home)['mate'], True)
        with self.assertRaises(ValueError):
            self.save(mate=1)


if __name__ == '__main__':
    unittest.main()
