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
"""

import os

try:
    from send2trash import send2trash as _send2trash
    SEND2TRASH_AVAILABLE = True
except ImportError:
    SEND2TRASH_AVAILABLE = False

    def _send2trash(path):
        raise RuntimeError("The 'send2trash' package is not installed.")


def send2trash(path):
    if os.name == "nt" and isinstance(path, str):
        path = os.path.normpath(os.path.abspath(path))
    _send2trash(path)
