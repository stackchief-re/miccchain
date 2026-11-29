"""Autostart command and stale-entry logic; the real registry is never written."""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import win32_ui  # noqa: E402


class AutostartCommandTests(unittest.TestCase):
    def test_command_starts_pythonw_with_utf8_and_gui(self):
        command = win32_ui.autostart_command()
        exe = Path(sys.executable)
        pythonw = exe.with_name("pythonw.exe")
        launcher = pythonw if pythonw.exists() else exe
        self.assertIn(f'"{launcher}"', command)
        self.assertIn("-X utf8", command)          # run.bat's PYTHONUTF8=1
        self.assertIn(str(Path(win32_ui.__file__).resolve().parent / "gui.py"), command)


class RefreshAutostartTests(unittest.TestCase):
    def test_matching_entry_is_left_alone(self):
        current = win32_ui.autostart_command()
        with mock.patch.object(win32_ui, "_autostart_value", return_value=current), \
                mock.patch.object(win32_ui, "set_autostart") as write:
            self.assertFalse(win32_ui.refresh_autostart())
            write.assert_not_called()

    def test_absent_entry_is_not_created(self):
        with mock.patch.object(win32_ui, "_autostart_value", return_value=None), \
                mock.patch.object(win32_ui, "set_autostart") as write:
            self.assertFalse(win32_ui.refresh_autostart())   # autostart stays opt-in
            write.assert_not_called()

    def test_stale_entry_is_rewritten(self):
        with mock.patch.object(win32_ui, "_autostart_value",
                               return_value='"C:\\old\\pythonw.exe" -X utf8 "gui.py"'), \
                mock.patch.object(win32_ui, "set_autostart", return_value=True) as write:
            self.assertTrue(win32_ui.refresh_autostart())
            write.assert_called_once_with(True)


if __name__ == "__main__":
    unittest.main()
