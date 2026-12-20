"""
Undo folders: where an operation puts the items it is about to overwrite
(Copy/Move/Paste over an existing name, Sync's older versions), so Undo
can put them back. No Qt.

One undo folder per drive, at the drive's top: <top>/<folder name>
(default ".DirComp-undo"). A move within one drive is only a rename, so
stashing even a huge file is instant and needs no space. Inside, each
operation gets its own folder named by its undo entry's time stamp, and
each stashed item a numbered sub-folder keeping its own name:

    /media/disk/.DirComp-undo/1766190000123456789/3/report.pdf

If the drive's top can't be written (e.g. "/" on Linux), the per-user data
folder (~/.local/share/DirComp/<folder name>, %LOCALAPPDATA% on Windows)
is used when it is on the same drive. Otherwise stash() returns None and
the caller falls back (to the trash, or to no undo for that item).

The undo entry owns its operation folders (UndoJournal "backup_dirs"):
they go when the entry is undone, trimmed or cleared.
"""

from __future__ import annotations

import os
import shutil
import sys

from trash_restore import _mount_top

DEFAULT_FOLDER_NAME = ".DirComp-undo"


def _user_data_base() -> str:
    if sys.platform.startswith("win"):
        return os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "DirComp")
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, "DirComp")


def _device(path: str):
    try:
        return os.lstat(path).st_dev
    except OSError:
        return None


def _nearest_existing(path: str) -> str:
    path = os.path.abspath(path)
    while not os.path.exists(path):
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    return path


def _usable_dir(path: str) -> bool:
    try:
        os.makedirs(path, exist_ok=True)
        probe = os.path.join(path, ".write-test")
        with open(probe, "w"):
            pass
        os.remove(probe)
        return True
    except OSError:
        return False


def undo_dir_candidates(path: str, folder_name: str) -> "list[str]":
    """The undo folders an item at `path` could use, best first."""
    top = _mount_top(path)
    return [os.path.join(top, folder_name), os.path.join(_user_data_base(), folder_name)]


def item_size(path: str) -> int:
    try:
        if os.path.isdir(path) and not os.path.islink(path):
            total = 0
            for root, _dirs, files in os.walk(path):
                for name in files:
                    try:
                        total += os.lstat(os.path.join(root, name)).st_size
                    except OSError:
                        pass
            return total
        return os.lstat(path).st_size
    except OSError:
        return 0


# Settings -> Undo -> "External drives: kept items go to".
EXTERNAL_OWN, EXTERNAL_DIRCOMP_DRIVE, EXTERNAL_NOT_KEPT = 0, 1, 2


def is_external(path: str) -> bool:
    """A USB or other external drive, as far as can be told simply: on
    Linux one mounted under /media, /run/media or /mnt (macOS: /Volumes);
    on Windows any drive but the system drive."""
    if sys.platform.startswith("win"):
        drive = os.path.splitdrive(os.path.abspath(path))[0].upper()
        system = (os.environ.get("SystemDrive") or "C:").upper()
        return bool(drive) and drive != system
    top = _mount_top(path)
    return any(top == p or top.startswith(p + os.sep) for p in ("/media", "/run/media", "/mnt", "/Volumes"))


def is_session_dir_name(name: str) -> bool:
    return name.isdigit() and len(name) >= 15


class UndoStash:
    """The undo folders of one operation (one undo entry)."""

    def __init__(self, stamp: int, folder_name: str = DEFAULT_FOLDER_NAME, external_mode: int = EXTERNAL_OWN):
        self.stamp = str(stamp)
        self.folder_name = folder_name or DEFAULT_FOLDER_NAME
        self.external_mode = external_mode
        self._by_device = {}       # st_dev -> this operation's folder (or None: none usable)
        self.session_dirs = []     # every operation folder made
        self.bytes_by_undo_dir = {}  # undo folder -> bytes stashed there
        self._count = 0

    def _session_dir_for(self, path: str) -> "str | None":
        dev = _device(path)
        if dev is None:
            return None
        if dev in self._by_device:
            return self._by_device[dev]
        found = None
        for undo_dir in undo_dir_candidates(path, self.folder_name):
            # The drive it would be on: that of its nearest existing
            # folder (the user data folder may not exist yet).
            if _device(_nearest_existing(undo_dir)) != dev:
                continue  # another drive: stashing would mean copying
            if _usable_dir(undo_dir) and _device(undo_dir) == dev:
                found = os.path.join(undo_dir, self.stamp)
                break
        self._by_device[dev] = found
        return found

    def stash(self, path: str) -> "dict | None":
        """Move `path` into this operation's undo folder on its drive.
        {"stash": where it is now, "size": bytes} or None (no undo folder
        on that drive, or the move failed -- `path` is then untouched), or
        {"skip": True} for an external drive whose items are not kept.

        External drives (is_external) follow external_mode: their own
        undo folder, DirComp's drive's (the item is copied there, then
        removed -- slower, and only if there is room), or not kept."""
        if self.external_mode != EXTERNAL_OWN and is_external(path):
            if self.external_mode == EXTERNAL_NOT_KEPT:
                return {"skip": True}
            return self._stash_by_copy(path)
        session = self._session_dir_for(path)
        if session is None:
            return None
        self._count += 1
        slot = os.path.join(session, str(self._count))
        target = os.path.join(slot, os.path.basename(os.path.normpath(path)))
        size = item_size(path)
        try:
            os.makedirs(slot, exist_ok=True)
            os.rename(path, target)
        except OSError:
            try:
                os.rmdir(slot)
            except OSError:
                pass
            return None
        if session not in self.session_dirs:
            self.session_dirs.append(session)
        undo_dir = os.path.dirname(session)
        self.bytes_by_undo_dir[undo_dir] = self.bytes_by_undo_dir.get(undo_dir, 0) + size
        return {"stash": target, "size": size}


    def _stash_by_copy(self, path: str) -> "dict | None":
        """Copy `path` into the undo folder on DirComp's own drive (the
        one the user's home is on), then remove it."""
        session = self._session_dir_for(os.path.expanduser("~"))
        if session is None:
            return None
        size = item_size(path)
        try:
            if shutil.disk_usage(os.path.dirname(session)).free < size + 64 * 1024 * 1024:
                return None
        except OSError:
            return None
        self._count += 1
        slot = os.path.join(session, str(self._count))
        target = os.path.join(slot, os.path.basename(os.path.normpath(path)))
        try:
            os.makedirs(slot, exist_ok=True)
            if os.path.isdir(path) and not os.path.islink(path):
                shutil.copytree(path, target, symlinks=True)
                shutil.rmtree(path)
            else:
                shutil.copy2(path, target, follow_symlinks=False)
                os.remove(path)
        except OSError:
            shutil.rmtree(slot, ignore_errors=True)
            return None
        if session not in self.session_dirs:
            self.session_dirs.append(session)
        undo_dir = os.path.dirname(session)
        self.bytes_by_undo_dir[undo_dir] = self.bytes_by_undo_dir.get(undo_dir, 0) + size
        return {"stash": target, "size": size}


def restore_stashed(stash: str, original: str) -> "str | None":
    """Move a stashed item back. None when done, else why not."""
    if not os.path.lexists(stash):
        return "its saved copy in the undo folder is gone"
    if os.path.lexists(original):
        return "its name is taken again"
    try:
        os.makedirs(os.path.dirname(original), exist_ok=True)
        shutil.move(stash, original)
    except OSError as e:
        return str(e)
    try:
        os.rmdir(os.path.dirname(stash))  # its numbered slot
    except OSError:
        pass
    return None


def remove_session_dirs_in(undo_dir: str, keep=frozenset()) -> int:
    """Delete the operation folders in `undo_dir` that are not in `keep`;
    the undo folder itself too once empty. Only DirComp's own (time-stamp
    named) folders are touched. Returns how many went."""
    try:
        names = os.listdir(undo_dir)
    except OSError:
        return 0
    gone = 0
    for name in names:
        path = os.path.join(undo_dir, name)
        if is_session_dir_name(name) and os.path.normpath(path) not in keep and os.path.isdir(path):
            shutil.rmtree(path, ignore_errors=True)
            gone += 1
    try:
        os.rmdir(undo_dir)
    except OSError:
        pass
    return gone
