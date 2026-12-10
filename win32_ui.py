"""Win32 shell helpers: crisp per-DPI icons and the single-instance mutex.

Tk loads one fixed-size icon and Windows then rescales it, which looks soapy on
125/150% displays; the helpers here hand the window and the notification area
HICONs of the exact pixel size the current DPI asks for. The mutex keeps a
second copy of micchain from opening a second audio route to the same cable.

Everything is best-effort: a missing API or a failed call falls back to Tk's own
icon (or to "start anyway"), because none of it is worth refusing to run for.
"""

from __future__ import annotations

import ctypes
import sys
import winreg
from pathlib import Path
from typing import Any

# Win32 bits used to hand a window its own icons at the exact pixel size.
WM_SETICON = 0x0080
ICON_SMALL = 0
ICON_BIG = 1
IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0010
SM_CXICON = 11
SM_CYICON = 12
SM_CXSMICON = 49
SM_CYSMICON = 50
DEFAULT_METRICS = {SM_CXICON: 32, SM_CYICON: 32, SM_CXSMICON: 16, SM_CYSMICON: 16}

ERROR_ALREADY_EXISTS = 183


def window_dpi(hwnd: int) -> int:
    try:
        dpi = int(ctypes.windll.user32.GetDpiForWindow(ctypes.c_void_p(hwnd)))
        if dpi > 0:
            return dpi
    except Exception:  # noqa: BLE001 - older Windows
        pass
    return 96


def system_metric(index: int, dpi: int) -> int:
    """Metric in real pixels for this DPI (GetSystemMetricsForDpi when available)."""
    try:
        value = int(ctypes.windll.user32.GetSystemMetricsForDpi(index, dpi))
        if value > 0:
            return value
    except Exception:  # noqa: BLE001
        pass
    return round(DEFAULT_METRICS[index] * dpi / 96)


def system_dpi() -> int:
    """DPI of the desktop: the tray lives there, not in our window."""
    try:
        dpi = int(ctypes.windll.user32.GetDpiForSystem())
        if dpi > 0:
            return dpi
    except Exception:  # noqa: BLE001 - older Windows
        pass
    return 96


def tray_pixels() -> int:
    """Side of the square the notification area draws, in real pixels."""
    return system_metric(SM_CXSMICON, system_dpi())


def load_hicon(path: Path, cx: int, cy: int) -> int | None:
    """Load the .ico frame that fits cx*cy best; Windows picks it itself."""
    try:
        user32 = ctypes.windll.user32
        user32.LoadImageW.restype = ctypes.c_void_p
        user32.LoadImageW.argtypes = [
            ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_uint,
            ctypes.c_int, ctypes.c_int, ctypes.c_uint,
        ]
        handle = user32.LoadImageW(None, str(path), IMAGE_ICON, cx, cy, LR_LOADFROMFILE)
        return int(handle) if handle else None
    except Exception:  # noqa: BLE001
        return None


def load_icon_frame(path: Path, size: int) -> Any:
    """Crisp RGBA frame from the .ico for a tray icon of roughly `size` pixels."""
    try:
        from PIL import Image  # pillow is optional: only the tray needs it
    except Exception:  # noqa: BLE001
        return None
    try:
        with Image.open(str(path)) as src:
            available = sorted(src.info.get("sizes") or {src.size})
            chosen = min(
                (s for s in available if s[0] >= size),
                default=available[-1],
                key=lambda s: s[0],
            )
            src.size = chosen
            src.load()
            return src.convert("RGBA")
    except Exception:  # noqa: BLE001
        return None


def enable_dpi_awareness() -> None:
    """Make Tk lay out in real pixels; otherwise Windows scales the window as a bitmap
    and the layout no longer matches the requested size."""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)   # system DPI aware
        return
    except Exception:  # noqa: BLE001
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()        # pre-8.1 fallback
    except Exception:  # noqa: BLE001
        pass


# The handle must outlive main(): dropping it would release the mutex.
_MUTEX_HANDLE: Any = None


def acquire_single_instance() -> bool:
    """True if this is the only micchain instance. Keeps the mutex handle alive."""
    global _MUTEX_HANDLE
    try:
        kernel32 = ctypes.windll.kernel32
        _MUTEX_HANDLE = kernel32.CreateMutexW(None, False, "Local\\micchain.single-instance")
        return kernel32.GetLastError() != ERROR_ALREADY_EXISTS
    except Exception:  # noqa: BLE001 - never block startup because of this
        return True


def run_elevated(executable: Path, arguments: str | None = None) -> bool:
    """Start an installer with a UAC prompt. True when Windows launched it.

    ShellExecuteW with "runas" is the only way to raise an already running,
    non-elevated process: the installer needs administrator rights to load a
    driver, and it must be started from a folder the elevated process can read.
    """
    try:
        result = ctypes.windll.shell32.ShellExecuteW(
            None, "runas", str(executable), arguments, str(executable.parent), 1
        )
        return int(result) > 32        # >32 is an HINSTANCE, <=32 is an error code
    except Exception:  # noqa: BLE001
        return False


# --------------------------------------------------------------------------- #
# Autostart (HKCU\...\Run)
# --------------------------------------------------------------------------- #
# run.bat only sets the UTF-8 environment, cd's to the project and starts
# pythonw; the logon entry does the same directly, so no console window flashes
# at startup. HKCU needs no administrator rights, and Windows lists the entry
# under Task Manager > Startup apps, where it can be disabled as well.
AUTOSTART_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
AUTOSTART_NAME = "micchain"


def autostart_command() -> str:
    """What Windows runs at logon: this venv's pythonw, UTF-8 mode, gui.py.

    gui.py resolves its own folder from __file__, so the working directory does
    not matter; that is the one thing run.bat's `cd /d "%~dp0"` is needed for.
    """
    exe = Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe")
    launcher = pythonw if pythonw.exists() else exe
    return f'"{launcher}" -X utf8 "{Path(__file__).resolve().parent / "gui.py"}"'


def _autostart_value() -> str | None:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_KEY) as key:
            return str(winreg.QueryValueEx(key, AUTOSTART_NAME)[0])
    except OSError:            # no key, no value, no permission
        return None


def autostart_enabled() -> bool:
    return _autostart_value() is not None


def set_autostart(enabled: bool) -> bool:
    """Add or remove the Run entry; True when the registry now matches."""
    try:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, AUTOSTART_KEY, 0,
                                winreg.KEY_SET_VALUE) as key:
            if enabled:
                winreg.SetValueEx(key, AUTOSTART_NAME, 0, winreg.REG_SZ,
                                  autostart_command())
            else:
                try:
                    winreg.DeleteValue(key, AUTOSTART_NAME)
                except FileNotFoundError:
                    pass
        return True
    except OSError:
        return False


def refresh_autostart() -> bool:
    """Rewrite an entry left behind by a moved folder. True when it changed.

    Never creates the entry: autostart stays opt-in, but an enabled one keeps
    working after the project folder is moved.
    """
    current = _autostart_value()
    if current is None or current == autostart_command():
        return False
    return set_autostart(True)
