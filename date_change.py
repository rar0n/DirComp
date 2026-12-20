"""
Change dates: the engine behind the File Op group's Dates button (and
File operations... > Change dates in the right-click menu). The dialog is
in date_change_dialog.py, the app side in date_ops.py.

Which dates can be set:
    Modified, Accessed   -- everywhere (os.utime, to the nanosecond)
    Created              -- Windows only (SetFileTime); Linux has no way
                            to set a file's birth time, and its "Changed"
                            time is always set by the system itself.

Ways to get the new date (Rules.mode):
    MODE_SET    a fixed date and time
    MODE_YEAR   only the year (each item keeps its month, day and time)
    MODE_SHIFT  plus/minus a number of seconds
    MODE_OTHER  the same date of the matching item in the other pane
    MODE_FIELD  another date of the same item (e.g. Modified = Created)
    MODE_NAME   a date read from the item's name (common patterns, or a
                custom strftime-style format; the common ones are year-month-day,
                then day.month.year)

make_plan() reads the current dates and works out the new ones; items
the rule can't give a date (no match in the other pane, no date in the
name) are skipped, not problems. execute() applies a plan, folders after
their contents.
"""

from __future__ import annotations

import os
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime

IS_WINDOWS = sys.platform.startswith("win")

FIELD_MODIFIED, FIELD_ACCESSED, FIELD_CREATED = "m", "a", "c"
# Linux's "Changed" (inode change) time: only a source (MODE_FIELD).
FIELD_CHANGED = "x"
FIELDS = (FIELD_MODIFIED, FIELD_ACCESSED, FIELD_CREATED)
FIELD_NAMES = {FIELD_MODIFIED: "Modified", FIELD_ACCESSED: "Accessed", FIELD_CREATED: "Created",
               FIELD_CHANGED: "Changed"}
# The dates a new date can be copied from on this system.
SOURCES = (FIELD_MODIFIED, FIELD_ACCESSED, FIELD_CREATED) if IS_WINDOWS else (
    FIELD_MODIFIED, FIELD_ACCESSED, FIELD_CHANGED)
# What this system can set.
SETTABLE = (FIELD_MODIFIED, FIELD_ACCESSED, FIELD_CREATED) if IS_WINDOWS else (FIELD_MODIFIED, FIELD_ACCESSED)

MODE_SET, MODE_SHIFT, MODE_OTHER, MODE_FIELD, MODE_NAME, MODE_YEAR = range(6)

NS = 1_000_000_000


@dataclass
class Rules:
    fields: tuple = (FIELD_MODIFIED,)
    mode: int = MODE_SET
    set_ns: int = 0                 # MODE_SET: the new date (epoch ns)
    shift_seconds: int = 0          # MODE_SHIFT
    source_field: str = FIELD_MODIFIED  # MODE_FIELD
    name_format: str = ""           # MODE_NAME: "" = the common patterns
    year: int = 2000                # MODE_YEAR


@dataclass
class Item:
    path: str
    is_dir: bool
    other_pane: bool = False
    old: dict = field(default_factory=dict)   # field -> ns (None: unknown)
    new: dict = field(default_factory=dict)   # field -> ns, only the ones that change
    skipped: str = ""      # why the rule gives this item no date (not an error)
    problem: str = ""      # why it can't be changed

    @property
    def name(self) -> str:
        return os.path.basename(os.path.normpath(self.path))

    @property
    def changed(self) -> bool:
        return bool(self.new) and not self.problem


@dataclass
class Plan:
    items: list

    @property
    def changes(self):
        return [it for it in self.items if it.changed]

    @property
    def problems(self):
        return [it for it in self.items if it.problem]


# ------------------------------------------------------------ reading

def read_dates(path: str) -> dict:
    """{field: ns} for the item itself (a link is not followed)."""
    st = os.lstat(path)
    dates = {FIELD_MODIFIED: st.st_mtime_ns, FIELD_ACCESSED: st.st_atime_ns}
    birth = getattr(st, "st_birthtime_ns", None)
    if birth is None and IS_WINDOWS:
        birth = st.st_ctime_ns  # Windows' ctime is the creation time
    if birth is None and hasattr(st, "st_birthtime"):
        birth = int(st.st_birthtime * NS)
    dates[FIELD_CREATED] = birth
    if not IS_WINDOWS:
        dates[FIELD_CHANGED] = st.st_ctime_ns
    return dates


def format_ns(ns) -> str:
    if ns is None:
        return "?"
    try:
        dt = datetime.fromtimestamp(ns / NS)
    except (OverflowError, OSError, ValueError):
        return "?"
    text = dt.strftime("%Y-%m-%d %H:%M:%S")
    frac = ns % NS
    return text if not frac else text + f".{frac // 1_000_000:03d}"


# ------------------------------------------------------------ dates in names

# Year, month, day, then optionally hour, minute and second, with or
# without separators: 2023-05-01, 20230501, 2023_05_01 14.30.15,
# IMG_20230501_143015, 2023-05-01T14:30 ...
_COMMON_NAME_DATE = re.compile(
    r"(?<!\d)(?P<Y>(?:19|20)\d\d)[-_. ]?(?P<m>[01]\d)[-_. ]?(?P<d>[0-3]\d)"
    r"(?:[-_. T]?(?P<H>[0-2]\d)[-_.:h]?(?P<M>[0-5]\d)(?:[-_.:m]?(?P<S>[0-5]\d))?)?(?!\d)")

# Day, month, year with separators (European order): 01.05.2023,
# 1-5-2023 14.30 ...
_COMMON_NAME_DATE_DMY = re.compile(
    r"(?<!\d)(?P<d>[0-3]?\d)[-_. ](?P<m>[01]?\d)[-_. ](?P<Y>(?:19|20)\d\d)"
    r"(?:[-_. T]?(?P<H>[0-2]\d)[-_.:h]?(?P<M>[0-5]\d)(?:[-_.:m]?(?P<S>[0-5]\d))?)?(?!\d)")

_FORMAT_CODES = {
    "Y": r"(?P<Y>\d{4})", "y": r"(?P<y>\d{2})", "m": r"(?P<m>\d{1,2})", "d": r"(?P<d>\d{1,2})",
    "H": r"(?P<H>\d{1,2})", "M": r"(?P<M>\d{1,2})", "S": r"(?P<S>\d{1,2})",
}


def _format_regex(fmt: str):
    """A strftime-style format (%Y %y %m %d %H %M %S; * = anything) as a
    regex, or None when it holds no date codes."""
    out, used, i = [], set(), 0
    while i < len(fmt):
        ch = fmt[i]
        if ch == "%" and i + 1 < len(fmt):
            code = fmt[i + 1]
            if code in _FORMAT_CODES and code not in used:
                out.append(_FORMAT_CODES[code])
                used.add(code)
            elif code == "%":
                out.append("%")
            else:
                out.append(re.escape("%" + code))
            i += 2
            continue
        out.append(".*?" if ch == "*" else re.escape(ch))
        i += 1
    if not used & {"Y", "y"}:
        return None
    return re.compile("".join(out))


def date_from_name(name: str, fmt: str = ""):
    """(epoch ns, "") of the first date in `name`, or (None, reason)."""
    if fmt:
        rx = _format_regex(fmt)
        if rx is None:
            return None, "the format needs %Y or %y"
        patterns = (rx,)
    else:
        patterns = (_COMMON_NAME_DATE, _COMMON_NAME_DATE_DMY)
    for rx in patterns:
        pos = 0
        while True:
            m = rx.search(name, pos)
            if m is None:
                break
            pos = m.start() + 1  # overlapping: "2023-13-01 2022-02-03" finds the second
            g = {k: v for k, v in m.groupdict().items() if v is not None}
            try:
                year = int(g["Y"]) if "Y" in g else 2000 + int(g["y"])
                dt = datetime(year, int(g.get("m", 1)), int(g.get("d", 1)),
                              int(g.get("H", 0)), int(g.get("M", 0)), int(g.get("S", 0)))
                return int(time.mktime(dt.timetuple())) * NS, ""
            except (ValueError, OverflowError):
                continue  # not a real date (e.g. month 13): try the next one
    return None, "no date in the name"


# ------------------------------------------------------------ planning

def make_plan(entries, rules: Rules, counterpart=None) -> Plan:
    """entries: [(path, is_dir, other_pane)]. `counterpart(path)` gives the
    matching item in the other pane (MODE_OTHER), or None."""
    items = []
    fields = [f for f in rules.fields if f in SETTABLE]
    for path, is_dir, other_pane in entries:
        it = Item(path, is_dir, other_pane)
        items.append(it)
        try:
            it.old = read_dates(path)
        except OSError as e:
            it.problem = f"can't read it: {e.strerror or e}"
            continue
        if not fields:
            continue
        if rules.mode == MODE_SET:
            values = {f: rules.set_ns for f in fields}
        elif rules.mode == MODE_YEAR:
            values = {}
            for f in fields:
                if it.old.get(f) is None:
                    continue
                old_ns = it.old[f]
                dt = datetime.fromtimestamp(old_ns // NS)
                try:
                    dt = dt.replace(year=rules.year)
                except ValueError:  # 29 February in a year without one
                    dt = dt.replace(year=rules.year, day=28)
                values[f] = int(time.mktime(dt.timetuple())) * NS + old_ns % NS
        elif rules.mode == MODE_SHIFT:
            values = {f: it.old[f] + rules.shift_seconds * NS for f in fields if it.old.get(f) is not None}
        elif rules.mode == MODE_OTHER:
            other = counterpart(path) if counterpart else None
            if other is None:
                it.skipped = "no match in the other pane"
                continue
            try:
                theirs = read_dates(other)
            except OSError as e:
                it.skipped = f"can't read its match: {e.strerror or e}"
                continue
            values = {f: theirs[f] for f in fields if theirs.get(f) is not None}
        elif rules.mode == MODE_FIELD:
            src = it.old.get(rules.source_field)
            if src is None:
                it.skipped = f"no {FIELD_NAMES[rules.source_field]} date"
                continue
            values = {f: src for f in fields}
        else:
            ns, why = date_from_name(it.name, rules.name_format)
            if ns is None:
                it.skipped = why
                continue
            values = {f: ns for f in fields}
        for f, ns in values.items():
            try:
                datetime.fromtimestamp(ns / NS)
            except (OverflowError, OSError, ValueError):
                it.problem = f"{FIELD_NAMES[f]}: date out of range"
                break
            if ns != it.old.get(f):
                it.new[f] = ns
    return Plan(items)


# ------------------------------------------------------------ applying

def _long_path(path: str) -> str:
    if IS_WINDOWS and len(path) >= 260 and not path.startswith("\\\\?\\"):
        path = os.path.abspath(path)
        return "\\\\?\\UNC\\" + path[2:] if path.startswith("\\\\") else "\\\\?\\" + path
    return path


def _set_created_windows(path: str, ns: int):
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = wintypes.HANDLE
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    k32.SetFileTime.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.FILETIME), ctypes.c_void_p, ctypes.c_void_p]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    FILE_WRITE_ATTRIBUTES, OPEN_EXISTING = 0x100, 3
    FLAGS = 0x02000000 | 0x00200000  # BACKUP_SEMANTICS (folders), OPEN_REPARSE_POINT (the link itself)
    handle = k32.CreateFileW(_long_path(path), FILE_WRITE_ATTRIBUTES, 7, None, OPEN_EXISTING, FLAGS, None)
    if handle in (None, wintypes.HANDLE(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        ticks = ns // 100 + 116444736000000000  # 100 ns since 1601
        ft = wintypes.FILETIME(ticks & 0xFFFFFFFF, ticks >> 32)
        if not k32.SetFileTime(handle, ctypes.byref(ft), None, None):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        k32.CloseHandle(handle)


def set_dates(path: str, values: dict):
    """Set the given {field: ns} on `path` (not following a link)."""
    if FIELD_MODIFIED in values or FIELD_ACCESSED in values:
        cur = read_dates(path)
        a = values.get(FIELD_ACCESSED, cur[FIELD_ACCESSED])
        m = values.get(FIELD_MODIFIED, cur[FIELD_MODIFIED])
        if os.utime in os.supports_follow_symlinks:
            os.utime(path, ns=(a, m), follow_symlinks=False)
        else:
            os.utime(_long_path(path), ns=(a, m))
    if FIELD_CREATED in values:
        if not IS_WINDOWS:
            raise OSError("the created date can only be set on Windows")
        _set_created_windows(path, values[FIELD_CREATED])


def execute(plan: Plan):
    """Apply every change, folders after what is inside them. Returns
    (done [(path, old {field: ns}, new {field: ns})], errors [text])."""
    done, errors = [], []
    todo = sorted(plan.changes, key=lambda it: -os.path.normpath(it.path).count(os.sep))
    for it in todo:
        try:
            set_dates(it.path, it.new)
        except OSError as e:
            errors.append(f"{it.path}: {e.strerror or e}")
            continue
        done.append((it.path, {f: it.old.get(f) for f in it.new}, dict(it.new)))
    return done, errors
