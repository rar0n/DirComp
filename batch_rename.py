"""
Batch rename engine: works out the new names for a batch rename and
carries it out. No Qt (the dialog is batch_rename_dialog.py).

The rules, always in this order, each one optional:

1. Find & replace -- Text, Wildcard (* ? like the File Filter) or RegEx
   (\\1 / \\g<name> in the replacement); applied to the name, the
   extension, or the whole name.
2. Pattern -- the new name built from tokens, separately for the name
   and the extension:
       <name>    the name (without extension) after step 1
       <ext>     the extension (without the dot) after step 1
       <n>       a counter: start, step and digits from the dialog,
                 counted in Treeview order
       <date>    the item's date (Modified, Accessed or Changed/Created)
                 in the dialog's date format (see format_date)
       <parent>  the name of the folder the item is in
3. Case -- lower, UPPER or Title, on the name, the extension or both.

A folder has no extension: its whole name is "the name".

Checks (Plan.problems): empty or unchanged-by-OS names, path
separators, two items getting the same name in one folder, a name taken
by an item that is not renamed away, and -- unless Ignore Windows is on
(it can't be on Windows itself) -- characters, reserved names, trailing
dots/spaces and path lengths Windows won't accept.

Carrying it out (execute): deepest items first, so renaming a folder and
items inside it together works; items whose new name is another item's
old name (swaps, shifts) go through a temporary name first.
"""

from __future__ import annotations

import fnmatch
import os
import re
import sys
import uuid
from dataclasses import dataclass, field
from datetime import datetime

import dateformat

IS_WINDOWS = sys.platform.startswith("win")

FIND_TEXT, FIND_WILDCARD, FIND_REGEX = 0, 1, 2
PART_NAME, PART_EXT, PART_BOTH = 0, 1, 2
CASE_NONE, CASE_LOWER, CASE_UPPER, CASE_TITLE = 0, 1, 2, 3
DATE_MODIFIED, DATE_ACCESSED, DATE_CHANGED = 0, 1, 2

_WIN_BAD_CHARS = set('<>:"/\\|?*') | {chr(i) for i in range(32)}
_WIN_RESERVED = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)}
_WIN_MAX_PATH = 259  # MAX_PATH (260) less the terminating NUL
_TOKEN_RE = re.compile(r"<(name|ext|n|date|parent)>", re.IGNORECASE)
_DATE_RE = re.compile(r"'([^']*)'|yyyy|yy|MMMM|MMM|MM|M|dd|d|HH|mm|ss")
_TIME_CODES = {"HH": "%H", "mm": "%M", "ss": "%S"}


@dataclass
class Rules:
    find: str = ""
    replace: str = ""
    find_mode: int = FIND_TEXT
    match_case: bool = False
    find_part: int = PART_NAME
    name_pattern: str = "<name>"
    ext_pattern: str = "<ext>"
    counter_start: int = 1
    counter_step: int = 1
    counter_digits: int = 1
    date_source: int = DATE_MODIFIED
    date_format_id: int = dateformat.ISO  # the drop-down's choice, ids as in dateformat
    date_custom: str = "yyyy-MM-dd"       # the pattern typed in for Custom
    date_format: str = "yyyy-MM-dd"       # the pattern in use
    case: int = CASE_NONE
    case_part: int = PART_NAME
    ignore_windows: bool = False


@dataclass
class Item:
    path: str
    is_dir: bool
    new_name: str = ""
    problem: str = ""
    other_pane: bool = False  # a counterpart in the other pane (the preview tints it)

    @property
    def old_name(self) -> str:
        return os.path.basename(self.path)

    @property
    def folder(self) -> str:
        return os.path.dirname(self.path)

    @property
    def new_path(self) -> str:
        return os.path.join(self.folder, self.new_name)

    @property
    def changed(self) -> bool:
        return self.new_name != self.old_name


@dataclass
class Plan:
    items: list = field(default_factory=list)

    @property
    def changes(self) -> list:
        return [it for it in self.items if it.changed and not it.problem]

    @property
    def problems(self) -> list:
        return [it for it in self.items if it.problem]


def split_name(name: str, is_dir: bool):
    """(name, ext) -- ext without the dot; a folder, or a dot-file like
    ".bashrc", has no extension."""
    if is_dir:
        return name, ""
    stem, dot_ext = os.path.splitext(name)
    if not stem:
        return name, ""
    return stem, dot_ext[1:]


def join_name(stem: str, ext: str) -> str:
    return f"{stem}.{ext}" if ext else stem


def _find_regex(rules: Rules):
    """The compiled find pattern, or None (no find text). Raises re.error."""
    if not rules.find:
        return None
    flags = 0 if rules.match_case else re.IGNORECASE
    if rules.find_mode == FIND_REGEX:
        return re.compile(rules.find, flags)
    if rules.find_mode == FIND_WILDCARD:
        # fnmatch.translate anchors the whole string; strip that so
        # "*" and "?" match inside a name too ("IMG_*" -> any run).
        body = fnmatch.translate(rules.find)
        body = re.sub(r"^\(\?s:(.*)\)\\Z$", r"\1", body)
        return re.compile(body, flags | re.DOTALL)
    return re.compile(re.escape(rules.find), flags)


def _apply_find(rx, rules: Rules, text: str) -> str:
    if rx is None:
        return text
    if rules.find_mode == FIND_REGEX:
        return rx.sub(rules.replace, text)
    return rx.sub(lambda _m: rules.replace, text)


def _apply_case(case: int, text: str) -> str:
    if case == CASE_LOWER:
        return text.lower()
    if case == CASE_UPPER:
        return text.upper()
    if case == CASE_TITLE:
        return text.title()
    return text


def _item_date(path: str, source: int) -> float:
    st = os.stat(path)
    if source == DATE_ACCESSED:
        return st.st_atime
    if source == DATE_CHANGED:
        return getattr(st, "st_birthtime", None) or st.st_ctime
    return st.st_mtime


def format_date(pattern: str, dt: datetime, ignore_windows: bool = False) -> str:
    """`dt` as <date> writes it. The pattern is in the Settings tab's Date
    format notation (dateformat: yyyy, MM, dd ...), plus HH, mm, ss for the
    time and 'text' in quotes as it is; not every field has to be there. A
    pattern with a % in it is taken as Python strftime codes instead.

    What can't be in a file name is replaced: "/" always, so 31/12/2026 is
    written 31-12-2026, and unless `ignore_windows` the characters Windows
    won't accept -- ":" by its look-alike ";" (14;07), others by "-"."""
    if "%" in pattern:
        text = dt.strftime(pattern)
    else:
        def token(m):
            if m.group(1) is not None:
                return m.group(1)
            code = m.group(0)
            return dt.strftime(_TIME_CODES[code]) if code in _TIME_CODES else dateformat._token_text(dt, code)
        text = _DATE_RE.sub(token, pattern)
    bad = {"/", os.sep} if ignore_windows and not IS_WINDOWS else _WIN_BAD_CHARS
    return "".join((";" if ch == ":" else "-") if ch in bad else ch for ch in text)


def _fill(pattern: str, values: dict) -> str:
    return _TOKEN_RE.sub(lambda m: values[m.group(1).lower()], pattern)


def new_name_for(item: Item, index: int, rules: Rules, rx) -> str:
    stem, ext = split_name(item.old_name, item.is_dir)
    if rx is not None:
        if rules.find_part == PART_BOTH:
            stem, ext = split_name(_apply_find(rx, rules, item.old_name), item.is_dir)
        elif rules.find_part == PART_EXT:
            ext = _apply_find(rx, rules, ext) if ext else ext
        else:
            stem = _apply_find(rx, rules, stem)
    values = {"name": stem, "ext": ext, "parent": os.path.basename(item.folder),
              "n": str(rules.counter_start + index * rules.counter_step).zfill(max(1, rules.counter_digits)),
              "date": ""}
    if "<date>" in (rules.name_pattern + rules.ext_pattern).lower():
        try:
            values["date"] = format_date(rules.date_format or "yyyy-MM-dd",
                                         datetime.fromtimestamp(_item_date(item.path, rules.date_source)),
                                         rules.ignore_windows)
        except (OSError, OverflowError, ValueError):
            values["date"] = ""
    stem = _fill(rules.name_pattern, values)
    # A folder has no extension of its own: its ext pattern is unused.
    ext = "" if item.is_dir else _fill(rules.ext_pattern, values)
    if rules.case != CASE_NONE:
        if rules.case_part in (PART_NAME, PART_BOTH):
            stem = _apply_case(rules.case, stem)
        if rules.case_part in (PART_EXT, PART_BOTH):
            ext = _apply_case(rules.case, ext)
    return join_name(stem, ext)


def _windows_problem(name: str, new_path: str) -> str:
    bad = sorted({c for c in name if c in _WIN_BAD_CHARS})
    if bad:
        shown = " ".join(repr(c)[1:-1] if ord(c) < 32 else c for c in bad)
        return f"Windows won't accept {shown} in a name"
    if name[-1] in " .":
        return "Windows won't accept a name ending in a space or a dot"
    if name.split(".")[0].upper().rstrip() in _WIN_RESERVED:
        return f"\"{name.split('.')[0]}\" is a reserved name on Windows"
    if len(os.path.abspath(new_path)) > _WIN_MAX_PATH:
        return "path longer than Windows' 260 characters"
    return ""


def _key(path: str, fold: bool) -> str:
    path = os.path.normpath(path)
    return path.casefold() if fold else path


def make_plan(paths_with_kind, rules: Rules) -> "tuple[Plan, str]":
    """`paths_with_kind`: [(path, is_dir)] in Treeview order (the
    counter's order). Returns (plan, error) -- error is a bad find
    pattern's message (then nothing is renamed). Run check_plan on it
    (again, after adding items) before renaming."""
    plan = Plan([Item(p, d) for p, d in paths_with_kind])
    try:
        rx = _find_regex(rules)
    except re.error as e:
        for it in plan.items:
            it.new_name = it.old_name
        return plan, f"Find: {e}"
    for i, it in enumerate(plan.items):
        try:
            it.new_name = new_name_for(it, i, rules, rx)
        except (re.error, IndexError) as e:  # a bad \\1 in the replacement
            it.new_name = it.old_name
            it.problem = f"Replace: {e}"
    return plan, ""


def check_plan(plan: Plan, ignore_windows: bool):
    """Sets each item's .problem (keeping one make_plan already set)."""
    check_windows = IS_WINDOWS or not ignore_windows
    # Names compare case-insensitively where the drive does (Windows), and
    # where Windows' rules are checked anyway.
    fold = check_windows
    for it in plan.items:
        if it.problem:
            continue
        name = it.new_name
        if not name.strip():
            it.problem = "empty name"
        elif name in (".", ".."):
            it.problem = "not a valid name"
        elif "/" in name or (os.sep in name) or (os.altsep and os.altsep in name):
            it.problem = "a name can't contain / (a path separator)"
        elif check_windows and it.changed:
            it.problem = _windows_problem(name, it.new_path)

    # Clashes: two items getting one name in the same folder, or a name
    # already taken by something that isn't being renamed away.
    # (Whether a name is free goes by the drive's own rules: exact on
    # Linux, case-insensitive on Windows.)
    sources = {_key(it.path, IS_WINDOWS) for it in plan.items if it.changed and not it.problem}
    seen = {}
    for it in plan.items:
        if it.problem or not it.changed:
            continue
        key = _key(it.new_path, fold)
        other = seen.get(key)
        if other is not None:
            it.problem = f"same new name as {other.old_name}"
            if not other.problem:
                other.problem = f"same new name as {it.old_name}"
            continue
        seen[key] = it
        if os.path.lexists(it.new_path) and _key(it.new_path, IS_WINDOWS) not in sources:
            try:
                same = os.path.samefile(it.path, it.new_path)  # a case-only rename
            except OSError:
                same = False
            if not same:
                it.problem = f"\"{it.new_name}\" already exists there"
    # An item whose new name is the old name of an item that can't be
    # renamed (has a problem) would collide too.
    blocked = {_key(it.path, fold) for it in plan.items if it.problem}
    for it in plan.items:
        if not it.problem and it.changed and _key(it.new_path, fold) in blocked:
            it.problem = "its new name belongs to an item that can't be renamed"


def execute(plan: Plan, on_renamed=None, deepest_first: bool = True):
    """Rename everything in plan.changes. Returns (done, errors):
    done = [(old_path, new_path)] in the order they were renamed, errors =
    [text]. `on_renamed(old, new)` is called for each.

    deepest_first: items inside folders before the folders (a rename);
    False for undoing one, which must put the folders back first (the
    inner items were recorded under the folders' old names)."""
    done, errors = [], []
    by_depth = {}
    for it in plan.changes:
        by_depth.setdefault(os.path.normpath(it.path).count(os.sep), []).append(it)
    for depth in sorted(by_depth, reverse=deepest_first):
        _rename_level(by_depth[depth], done, errors, on_renamed)
    return done, errors


def _rename_level(level, done, errors, on_renamed):
    """Items of one depth: those whose new name is another one's old name
    go through a temporary name, so swaps and shifts work."""
    old_keys = {_key(it.path, IS_WINDOWS) for it in level}
    direct = [it for it in level if _key(it.new_path, IS_WINDOWS) not in old_keys
              or _key(it.new_path, IS_WINDOWS) == _key(it.path, IS_WINDOWS)]
    via_temp = [it for it in level if it not in direct]

    def finish(it):
        done.append((it.path, it.new_path))
        if on_renamed:
            on_renamed(it.path, it.new_path)

    for it in direct:
        try:
            os.rename(it.path, it.new_path)
            finish(it)
        except OSError as e:
            errors.append(f"{it.path}: {e}")
    temps = []
    for it in via_temp:
        temp = os.path.join(it.folder, f".dircomp-rename-{uuid.uuid4().hex[:12]}")
        try:
            os.rename(it.path, temp)
            temps.append((it, temp))
        except OSError as e:
            errors.append(f"{it.path}: {e}")
    for it, temp in temps:
        try:
            if os.path.lexists(it.new_path):
                raise FileExistsError(f"\"{it.new_name}\" exists")
            os.rename(temp, it.new_path)
            finish(it)
        except OSError as e:
            errors.append(f"{it.path}: {e}")
            try:
                os.rename(temp, it.path)  # back to its old name
            except OSError:
                errors.append(f"{it.path}: left as {os.path.basename(temp)}")
