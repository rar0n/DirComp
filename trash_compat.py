"""
Optional dependency shim: send2trash is used by delete_selected (see
transfer_ops.py) to send files to the desktop trash instead of permanently
deleting them. It's optional -- if it's not installed, the app still runs;
Delete just raises a clear error instead of silently doing nothing.

On Windows the path is normalized first: folders picked through Qt use
forward slashes ("E:/Home/x"), and send2trash's fallback backend (used
when pywin32 isn't installed) puts the "\\\\?\\" long-path prefix in front
of the path. With that prefix Windows does no slash conversion, so a path
with any "/" in it fails with "[Errno 3] The system cannot find the path
specified".

Long paths on Windows: the Recycle Bin can't take an item whose path (or
the path of anything inside it) is MAX_PATH (260) characters or longer --
Windows deletes it permanently instead, without a word. So send2trash()
here refuses such items (LongPathError); Delete asks first and deletes
them permanently only if told to (delete_permanently).
"""

import os
import shutil
import stat
import sys

IS_WINDOWS = sys.platform.startswith("win")
WIN_MAX_PATH = 260

try:
    from send2trash import send2trash as _send2trash
    SEND2TRASH_AVAILABLE = True
except ImportError:
    SEND2TRASH_AVAILABLE = False

    def _send2trash(path):
        raise RuntimeError("The 'send2trash' package is not installed.")


class LongPathError(OSError):
    pass


def _win_full(path: str) -> str:
    path = os.path.normpath(os.path.abspath(path))
    if path.startswith("\\\\?\\UNC\\"):
        return "\\\\" + path[8:]
    return path[4:] if path.startswith("\\\\?\\") else path


def _win_long(path: str) -> str:
    """path with the \\\\?\\ prefix, so Windows APIs take it past 260."""
    path = _win_full(path)
    return "\\\\?\\UNC\\" + path[2:] if path.startswith("\\\\") else "\\\\?\\" + path


def too_long_for_trash(path: str) -> bool:
    """Windows only: True if path, or anything inside it (a folder), has a
    path of 260 characters or more -- the Recycle Bin can't take it."""
    if not IS_WINDOWS:
        return False
    full = _win_full(path)
    if len(full) >= WIN_MAX_PATH:
        return True
    if not os.path.isdir(_win_long(full)) or os.path.islink(full):
        return False
    long_root = _win_long(full)
    cut = len(long_root)
    for root, dirs, files in os.walk(long_root):
        base = len(full) + (len(root) - cut)
        for name in dirs + files:
            if base + 1 + len(name) >= WIN_MAX_PATH:
                return True
    return False


def windows_long_paths_enabled() -> "bool | None":
    """Windows' "long paths" option (registry LongPathsEnabled, Windows 10
    and later): True/False, or None when it can't be read (or not Windows)."""
    if not IS_WINDOWS:
        return None
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SYSTEM\CurrentControlSet\Control\FileSystem") as key:
            return bool(winreg.QueryValueEx(key, "LongPathsEnabled")[0])
    except OSError:
        return None


def send2trash(path):
    if IS_WINDOWS and isinstance(path, str):
        if too_long_for_trash(path):
            raise LongPathError(
                "path of 260 characters or more (or something inside it) -- the Recycle Bin "
                "can't take it, so it was left where it is")
        path = _win_full(path)
    _send2trash(path)


def delete_permanently(path):
    """Delete a file or folder for good (long paths too, on Windows)."""
    target = _win_long(path) if IS_WINDOWS else path

    def _writable_retry(func, p, _exc):
        # Read-only files can't be deleted on Windows: clear the flag.
        os.chmod(p, stat.S_IWRITE)
        func(p)

    if os.path.isdir(target) and not os.path.islink(target):
        if sys.version_info >= (3, 12):
            shutil.rmtree(target, onexc=_writable_retry)
        else:
            shutil.rmtree(target, onerror=_writable_retry)
    else:
        try:
            os.remove(target)
        except PermissionError:
            os.chmod(target, stat.S_IWRITE)
            os.remove(target)
