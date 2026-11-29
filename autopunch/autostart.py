"""Optional 'Start with Windows' using the per-user Run registry key (no admin rights needed)."""
import os
import sys

from . import paths

try:
    import winreg  # type: ignore
except ImportError:  # not Windows
    winreg = None

_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_NAME = "HRAutoPunch"


def supported() -> bool:
    return winreg is not None


def _command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}" --background'
    pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    exe = pythonw if os.path.exists(pythonw) else sys.executable
    return f'"{exe}" "{os.path.join(paths.app_dir(), "main.py")}" --background'


def enabled() -> bool:
    if not supported():
        return False
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _KEY) as key:
            value, _ = winreg.QueryValueEx(key, _NAME)
        return value == _command()
    except OSError:
        return False


def set_enabled(flag: bool) -> None:
    if not supported():
        return
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _KEY, 0, winreg.KEY_SET_VALUE) as key:
        if flag:
            winreg.SetValueEx(key, _NAME, 0, winreg.REG_SZ, _command())
        else:
            try:
                winreg.DeleteValue(key, _NAME)
            except OSError:
                pass
