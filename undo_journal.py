"""
UndoJournal: the undo history on disk. No Qt, no knowledge of panes:
UndoOpsMixin records entries here and reads them back to undo them.

One entry = one user action (a Rename, later a Paste, Move, Delete, Sync,
batch rename or date edit), stored as its own small JSON file, so the
history survives a restart and is never part of the settings file:

    {"format": 1, "op": "rename", "label": "Rename 'a.txt' to 'b.txt'",
     "time": 1766184000.0, "actions": [ {...}, ... ],
     "backup_dirs": []}

`actions` are op-specific (see UndoOpsMixin._UNDO_HANDLERS), undone in
reverse order. `backup_dirs`: folders this entry owns (copies of
overwritten files, for the later Sync/Paste undo); they are deleted
along with the entry when it is undone, trimmed or cleared.

Where: Undo/ next to the program; if that folder can't be written, the
per-user data folder (XDG_DATA_HOME or ~/.local/share, or %LOCALAPPDATA%
on Windows) + DirComp/Undo. Nothing is created until the first entry.

File names are the entry's time in nanoseconds, so sorting by name is
sorting by age (newest last). Writes go to a temporary file renamed over
the final name, so a crash never leaves half an entry. Every public
method swallows OS errors: undo is best-effort and must never stop the
file operation it records.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import time

FORMAT_VERSION = 1
_DIRNAME = "Undo"
_APP_DIRNAME = "DirComp"
_SUFFIX = ".json"


def _program_undo_dir() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), _DIRNAME)


def _user_undo_dir() -> str:
    if sys.platform.startswith("win"):
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    else:
        base = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return os.path.join(base, _APP_DIRNAME, _DIRNAME)


def _writable_dir(path: str) -> bool:
    """`path` exists (or can be made) and a file can be written in it."""
    try:
        os.makedirs(path, exist_ok=True)
        probe = os.path.join(path, ".write-test")
        with open(probe, "w") as f:
            f.write("")
        os.remove(probe)
        return True
    except OSError:
        return False


class UndoJournal:
    def __init__(self, directory: "str | None" = None):
        # None: chosen on first use (program folder, else the user's).
        self._dir = directory
        self._last_stamp = 0

    # ------------------------------------------------------------ where

    def _existing_dir(self) -> "str | None":
        """The folder entries are read from (None: no history yet)."""
        if self._dir:
            return self._dir if os.path.isdir(self._dir) else None
        for d in (_program_undo_dir(), _user_undo_dir()):
            if os.path.isdir(d):
                return d
        return None

    def _write_dir(self) -> "str | None":
        if self._dir:
            return self._dir if _writable_dir(self._dir) else None
        for d in (_program_undo_dir(), _user_undo_dir()):
            if _writable_dir(d):
                self._dir = d
                return d
        return None

    # ------------------------------------------------------------ read

    def _files(self) -> "list[str]":
        d = self._existing_dir()
        if not d:
            return []
        try:
            names = [n for n in os.listdir(d) if n.endswith(_SUFFIX) and n[:-len(_SUFFIX)].isdigit()]
        except OSError:
            return []
        names.sort(key=lambda n: int(n[:-len(_SUFFIX)]))
        return [os.path.join(d, n) for n in names]

    def entries(self) -> "list[dict]":
        """Every readable entry, oldest first. Each dict also carries
        "_file" (its path). Unreadable or foreign-format files are left
        out (and left alone)."""
        result = []
        for path in self._files():
            try:
                with open(path, encoding="utf-8") as f:
                    entry = json.load(f)
            except (OSError, ValueError):
                continue
            if not isinstance(entry, dict) or entry.get("format") != FORMAT_VERSION:
                continue
            entry["_file"] = path
            result.append(entry)
        return result

    def count(self) -> int:
        return len(self._files())

    def newest(self) -> "dict | None":
        entries = self.entries()
        return entries[-1] if entries else None

    # ------------------------------------------------------------ write

    def add(self, op: str, label: str, actions: list, max_levels: int,
            backup_dirs: "list[str] | None" = None, extra: "dict | None" = None) -> bool:
        """Record one entry, then trim the history to `max_levels`
        entries (0 = undo off: nothing recorded, the history cleared).
        True if it was written."""
        if max_levels <= 0:
            self.clear()
            return False
        if not actions:
            return False
        d = self._write_dir()
        if not d:
            return False
        stamp = max(time.time_ns(), self._last_stamp + 1)
        self._last_stamp = stamp
        entry = {"format": FORMAT_VERSION, "op": op, "label": label, "time": time.time(),
                 "actions": actions, "backup_dirs": list(backup_dirs or []), **(extra or {})}
        final = os.path.join(d, f"{stamp}{_SUFFIX}")
        tmp = final + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(entry, f, ensure_ascii=False, indent=1)
            os.replace(tmp, final)
        except (OSError, TypeError, ValueError):
            try:
                os.remove(tmp)
            except OSError:
                pass
            return False
        self.trim(max_levels)
        return True

    def trim(self, max_levels: int):
        """Drop the oldest entries beyond `max_levels`."""
        entries = self.entries()
        for entry in entries[:max(0, len(entries) - max(0, max_levels))]:
            self.remove(entry)

    def remove(self, entry: dict):
        """Forget one entry (it was undone, or is too old), with the
        backup folders it owns."""
        for backup in entry.get("backup_dirs") or []:
            shutil.rmtree(backup, ignore_errors=True)
            try:
                os.rmdir(os.path.dirname(backup))  # the drive's undo folder, once empty
            except OSError:
                pass
        path = entry.get("_file")
        if path:
            try:
                os.remove(path)
            except OSError:
                pass

    def update(self, entry: dict) -> bool:
        """Write a changed entry back to its own file."""
        path = entry.get("_file")
        if not path:
            return False
        data = {k: v for k, v in entry.items() if k != "_file"}
        tmp = path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
            os.replace(tmp, path)
            return True
        except (OSError, TypeError, ValueError):
            return False

    def clear(self):
        """Forget the whole history, and remove the Undo folder itself (it
        is made again by the next entry)."""
        for entry in self.entries():
            self.remove(entry)
        d = self._existing_dir()
        if d:
            shutil.rmtree(d, ignore_errors=True)
        if self._dir and not os.path.isdir(self._dir):
            self._dir = None  # chosen again on the next write
