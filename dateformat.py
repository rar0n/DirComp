"""
The date format for every date DirComp shows (Settings -> Global Settings ->
Date format, shared by all themes): the File List View's date columns, the
Statistics View's time labels and readouts, the Properties dialog and the
Newer/Older tooltips.

Comparisons never use it: Newer/Older and the Select group compare
canonical() strings (ISO, to the whole second), so a day-first format can't
change what counts as newer. Times stay 24-hour HH:MM[:SS].

A format is a pattern in Qt's notation -- yyyy / yy (year), MMMM / MMM / MM
/ M (month: full name, short name, 2 digits, number), dd / d (day) -- with
any separators between them, each of year, month and day exactly once.
Choices (by id, as saved): the operating system's locale, a preset, or a
pattern typed in by the user ("Custom").

fields_text() writes only some of the fields (year / month / day) in the
format's own order with its own separators -- what the Statistics View's
"Strip most significant calendar units" labels and readouts are built
from, wherever the format puts the year.
"""
from __future__ import annotations

import re
from datetime import datetime

# id (as saved) -> (label in Settings, pattern); LOCALE / CUSTOM have none.
LOCALE = 0
ISO = 1
CUSTOM = 9
PRESETS: dict[int, tuple[str, str]] = {
    ISO: ("ISO", "yyyy-MM-dd"),
    2: ("Year first, dots", "yyyy.MM.dd"),
    3: ("Day first, dots", "dd.MM.yyyy"),
    4: ("Day first, slashes", "dd/MM/yyyy"),
    5: ("US, month first", "MM/dd/yyyy"),
}
DEFAULT = ISO
DEFAULT_CUSTOM = "dd.MM.yyyy"

# Fields in order of significance.
YEAR, MONTH, DAY = "Y", "M", "D"
_FIELD_OF = {"y": YEAR, "M": MONTH, "d": DAY}
_TOKEN_RE = re.compile(r"y+|M+|d+")

_id = DEFAULT
_custom = DEFAULT_CUSTOM
# [(literal before, field, token), ...] plus the trailing literal.
_parts: list = []
_tail = ""
_valid_custom = True
_is_iso = True


def parse(pattern: str):
    """(parts, tail) of a pattern -- parts: [(literal, field, token)] in the
    pattern's order -- or None unless year, month and day each appear
    exactly once."""
    parts = []
    pos = 0
    for m in _TOKEN_RE.finditer(pattern or ""):
        token = m.group(0)
        if token[0] == "y" and len(token) not in (2, 4):
            return None
        if token[0] in "Md" and len(token) > (4 if token[0] == "M" else 2):
            return None
        parts.append((pattern[pos:m.start()], _FIELD_OF[token[0]], token))
        pos = m.end()
    if sorted(p[1] for p in parts) != sorted((YEAR, MONTH, DAY)):
        return None
    return parts, pattern[pos:]


def locale_pattern() -> str:
    """The operating system's short date format, numbers only and with a
    4-digit year (short formats often have 2: "dd.MM.yy")."""
    try:
        from PySide6.QtCore import QLocale
        qt = QLocale.system().dateFormat(QLocale.ShortFormat)
    except Exception:
        return PRESETS[ISO][1]
    qt = re.sub(r"y+", "yyyy", qt)
    qt = re.sub(r"M+", "MM", qt)
    qt = re.sub(r"d+", "dd", qt)
    qt = re.sub(r"[^yMd./\- ]", "", qt).strip()
    return qt if parse(qt) else PRESETS[ISO][1]


def pattern_for(format_id: int, custom: str = "") -> str:
    if format_id == LOCALE:
        return locale_pattern()
    if format_id == CUSTOM:
        return custom if parse(custom) else PRESETS[ISO][1]
    return PRESETS.get(format_id, PRESETS[ISO])[1]


def set_date_format(format_id: int, custom: str | None = None) -> None:
    """Make `format_id` (with `custom` as the Custom pattern) the format in
    use. An invalid Custom pattern falls back to ISO (see custom_valid)."""
    global _id, _custom, _parts, _tail, _valid_custom
    if custom is not None:
        _custom = custom
    _id = format_id if format_id in PRESETS or format_id in (LOCALE, CUSTOM) else DEFAULT
    _valid_custom = parse(_custom) is not None
    _parts, _tail = parse(pattern_for(_id, _custom))
    global _is_iso
    _is_iso = pattern_for(_id, _custom) == "yyyy-MM-dd"


def custom_valid() -> bool:
    return _valid_custom


def current_pattern() -> str:
    return pattern_for(_id, _custom)


def _token_text(dt: datetime, token: str) -> str:
    if token == "yyyy":
        return f"{dt.year:04d}"
    if token == "yy":
        return f"{dt.year % 100:02d}"
    if token == "MMMM":
        return dt.strftime("%B")
    if token == "MMM":
        return dt.strftime("%b")
    if token == "MM":
        return f"{dt.month:02d}"
    if token == "M":
        return str(dt.month)
    if token == "dd":
        return f"{dt.day:02d}"
    return str(dt.day)


def fields_text(dt: datetime, fields) -> str:
    """Only `fields` (of YEAR / MONTH / DAY) of `dt`, in the format's own
    order, separated as the format separates them: with dd.MM.yyyy,
    {MONTH, DAY} -> "31.12", {YEAR, MONTH} -> "12.2026". The literal before
    the format's first field and after its last one (e.g. "yyyy年MM月dd日")
    are kept when that field is written."""
    if not _parts:
        set_date_format(_id)
    wanted = set(fields)
    kept = [i for i, (_lit, field, _tok) in enumerate(_parts) if field in wanted]
    if not kept:
        return ""
    out = []
    for n, i in enumerate(kept):
        lit, _field, token = _parts[i]
        if n == 0:
            if i == 0:
                out.append(lit)
        else:
            # The separator that follows the previous field written.
            prev = kept[n - 1]
            out.append(_parts[prev + 1][0] if prev + 1 < len(_parts) else "")
        out.append(_token_text(dt, token))
    if kept[-1] == len(_parts) - 1:
        out.append(_tail)
    return "".join(out)


def date_text(dt: datetime) -> str:
    return fields_text(dt, (YEAR, MONTH, DAY))


def datetime_text(dt: datetime, seconds: bool = True) -> str:
    return f"{date_text(dt)} {dt.strftime('%H:%M:%S' if seconds else '%H:%M')}"


def from_timestamp(ts: float, seconds: bool = True) -> str:
    """A file time for display (the date columns, Properties, tooltips)."""
    if _is_iso and seconds:
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")  # the quick way
    return datetime_text(datetime.fromtimestamp(ts), seconds)


def canonical(ts: float) -> str:
    """The comparison form of a file time: ISO, to the whole second --
    sorts and compares correctly as text, whatever the display format."""
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def example(format_id: int, custom: str = "") -> str:
    """31 December 2026 in a format, for the Settings drop-down."""
    parsed = parse(pattern_for(format_id, custom))
    if parsed is None:
        return ""
    saved = (_parts, _tail)
    globals()["_parts"], globals()["_tail"] = parsed
    try:
        return date_text(datetime(2026, 12, 31))
    finally:
        globals()["_parts"], globals()["_tail"] = saved


set_date_format(DEFAULT)
