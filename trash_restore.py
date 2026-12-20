"""
Finding and restoring what Delete sent to the trash, for Undo. No Qt.

send2trash says nothing about where an item went, so Delete takes a
TrashWatch before trashing and asks it afterwards which new trash entries
appeared (TrashWatch.new_entries): {original path: (data path, info path)}.
Those exact paths go into the undo entry; Undo moves the data back and
removes the info file (restore).

Linux / BSD (freedesktop.org trash spec): the home trash
($XDG_DATA_HOME/Trash) and, for items on another drive, that drive's
<top>/.Trash/<uid> or <top>/.Trash-<uid>; each item is files/<name> with
info/<name>.trashinfo holding its original Path (URL-encoded, relative to
<top> in a drive's own trash).

Windows: <drive>:\\$Recycle.Bin\\<user SID>\\ holds $R<id> (the item) and
$I<id> (a small header with the original path). Not tested on Windows yet.

macOS: not supported (no record of the original path is readable).
"""

from __future__ import annotations

import os
import shutil
import struct
import sys
from urllib.parse import unquote

IS_WINDOWS = sys.platform.startswith("win")
SUPPORTED = IS_WINDOWS or not sys.platform.startswith("darwin")


def _mount_top(path: str) -> str:
    """The top folder of the drive `path` is on."""
    path = os.path.abspath(path)
    try:
        dev = os.lstat(path).st_dev
    except OSError:
        path = os.path.dirname(path)
        try:
            dev = os.lstat(path).st_dev
        except OSError:
            return os.path.dirname(path)
    while True:
        parent = os.path.dirname(path)
        if parent == path:
            return path
        try:
            if os.lstat(parent).st_dev != dev:
                return path
        except OSError:
            return path
        path = parent


def _home_trash() -> str:
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "Trash")


def _trash_dirs_for(paths) -> "list[tuple[str, str]]":
    """[(trash dir, top or "")] that items at `paths` may go to: the home
    trash ("" = paths in it are absolute) and each drive's own trashes."""
    if IS_WINDOWS:
        result = []
        for drive in sorted({os.path.splitdrive(os.path.abspath(p))[0] for p in paths}):
            if not drive:
                continue
            bin_dir = os.path.join(drive + os.sep, "$Recycle.Bin")
            try:
                for sid in os.listdir(bin_dir):
                    d = os.path.join(bin_dir, sid)
                    if os.path.isdir(d):
                        result.append((d, ""))
            except OSError:
                pass
        return result
    result = [(_home_trash(), "")]
    uid = os.getuid() if hasattr(os, "getuid") else 0
    for top in sorted({_mount_top(p) for p in paths}):
        for d in (os.path.join(top, ".Trash", str(uid)), os.path.join(top, f".Trash-{uid}")):
            if (d, top) not in result:
                result.append((d, top))
    return result


def _info_names(trash_dir: str) -> "set[str]":
    folder = trash_dir if IS_WINDOWS else os.path.join(trash_dir, "info")
    try:
        names = os.listdir(folder)
    except OSError:
        return set()
    if IS_WINDOWS:
        return {n for n in names if n.startswith("$I")}
    return {n for n in names if n.endswith(".trashinfo")}


def _read_trashinfo(info_path: str, top: str) -> "str | None":
    try:
        with open(info_path, encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.startswith("Path="):
                    path = unquote(line[5:].strip())
                    return os.path.normpath(path if os.path.isabs(path) else os.path.join(top, path))
    except OSError:
        pass
    return None


def _read_windows_i(info_path: str) -> "str | None":
    try:
        with open(info_path, "rb") as f:
            data = f.read()
        version = struct.unpack_from("<q", data, 0)[0]
        if version == 1:
            raw = data[24:24 + 520]
        else:
            n = struct.unpack_from("<i", data, 24)[0]
            raw = data[28:28 + 2 * n]
        return os.path.normpath(raw.decode("utf-16-le").split("\x00", 1)[0])
    except (OSError, struct.error, UnicodeDecodeError):
        return None


class TrashWatch:
    """Remembers what the relevant trashes held before a Delete."""

    def __init__(self, paths):
        self._dirs = _trash_dirs_for(paths)
        self._before = {d: _info_names(d) for d, _top in self._dirs}

    def new_entries(self) -> "dict[str, tuple[str, str]]":
        """{original path (normalized): (data path, info path)} for the
        entries that appeared since. With the same path trashed twice, the
        newest wins."""
        found = {}
        for d, top in self._dirs:
            for name in sorted(_info_names(d) - self._before.get(d, set())):
                if IS_WINDOWS:
                    info = os.path.join(d, name)
                    original = _read_windows_i(info)
                    data = os.path.join(d, "$R" + name[2:])
                else:
                    info = os.path.join(d, "info", name)
                    original = _read_trashinfo(info, top)
                    data = os.path.join(d, "files", name[:-len(".trashinfo")])
                if original and os.path.lexists(data):
                    found[os.path.normcase(original)] = (data, info)
        return found

    def match(self, paths) -> "dict[str, tuple[str, str]]":
        """{path: (data path, info path)} for those of `paths` found among
        the new entries. The Windows Recycle Bin may note an item under its
        8.3 short path (send2trash's fallback backend passes that), so
        entries not matched as they are get their folder expanded to its
        long form and their name compared as a possible short name."""
        found = self.new_entries()
        result, left = {}, []
        for path in paths:
            key = os.path.normcase(os.path.normpath(os.path.abspath(path)))
            hit = found.pop(key, None)
            if hit:
                result[path] = hit
            else:
                left.append(path)
        if left and found and IS_WINDOWS:
            unclaimed = []
            for original, hit in found.items():
                folder = os.path.normcase(os.path.normpath(_long_name(os.path.dirname(original))))
                unclaimed.append((folder, os.path.basename(original), hit))
            for path in left:
                full = os.path.normpath(os.path.abspath(path))
                folder = os.path.normcase(os.path.dirname(full))
                name = os.path.basename(full)
                cands = [u for u in unclaimed if u[0] == folder and _same_item_name(u[1], name)]
                if len(cands) == 1:
                    result[path] = cands[0][2]
                    unclaimed.remove(cands[0])
        return result


def _long_name(path: str) -> str:
    """Windows: the long form of an existing path (8.3 short names like
    PROGRA~1 expanded); else, or on failure, path as is."""
    if not IS_WINDOWS:
        return path
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(32768)
        if ctypes.windll.kernel32.GetLongPathNameW(path, buf, len(buf)):
            return buf.value
    except (OSError, AttributeError):
        pass
    return path


def _same_item_name(short: str, long: str) -> bool:
    """`short` (a name from the Recycle Bin's $I file) may be the 8.3 short
    name of `long`: same extension, and the stem's start before "~"."""
    if os.path.normcase(short) == os.path.normcase(long):
        return True
    s_stem, s_ext = os.path.splitext(short)
    l_stem, l_ext = os.path.splitext(long)
    if "~" not in s_stem or s_ext.lower() != l_ext[:4].lower():
        return False
    head = s_stem.split("~", 1)[0].lower()
    squeezed = "".join(c for c in l_stem if c not in " .").lower()
    return squeezed.startswith(head)


def restore(original: str, data: str, info: str) -> "str | None":
    """Move a trashed item back to `original`. None when done, else why
    not."""
    if not os.path.lexists(data):
        return "no longer in the trash (emptied or restored since)"
    if os.path.lexists(original):
        return "its name is taken again"
    parent = os.path.dirname(original)
    try:
        os.makedirs(parent, exist_ok=True)
        shutil.move(data, original)
    except OSError as e:
        return str(e)
    try:
        os.remove(info)
    except OSError:
        pass
    return None
