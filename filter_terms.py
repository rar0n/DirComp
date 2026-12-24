"""
The Global File Filter's terms: reading the text of the field (and the
entries of the Settings tab's File Filter List) and matching files against
it. No Qt, and nothing about panes: NameFilterMixin (name_filter_ops.py)
does the rest.

The text is a list of terms separated by constants.FILTER_SEPARATOR ("/",
which no file name can contain). A term is one of:

  photo             anywhere in the name
  *.jpg, img_??.*   wildcards: "*" any run of characters, "?" exactly one;
                    the whole name must match
  re:^IMG_\\d{4}     a RegEx (also regex:), anywhere in the name
  hash:3fa9c1       files whose known hash starts with this
  group:Images      a group from the File Filter List
  folder:<term>     a name, wildcards, RegEx or group, for folder names only
  not:<term>        any of the above: what matches is left out
  and:<term>        any of the above: what doesn't match is left out

A file matches when any plain term matches it (or there are only not: and
and: terms), every and: term does, and no not: term does.

With "Include path" on, a term matches a file by the file's own name or by
the name of any folder it is in, below the pane's root folder; off, by the
file's name only. A folder itself goes by its own name in place of a file's.
folder: terms look at folder names in either case, and only at those.

Upper/lower case doesn't matter in the prefixes and group
names; in names and RegExes that is the "Ignore case" option's choice.

An entry of the File Filter List is such a text, or a group: "Images =
*.jpg / *.png". A group counts as one term, with rules of its own -- except
that a group of not: and and: terms only leaves things out, exactly as if its
terms had been written in its place. A group can hold other groups.

A RegEx can take practically forever on an unlucky name. With the optional
"regex" package each match has a time limit; without it, the patterns known
to cause that are refused. Either way a pattern that spends too long in all
is given up (FilterSpec.failed).
"""

from __future__ import annotations

import re
from time import perf_counter

from constants import FILTER_SEPARATOR

try:
    import regex  # its matches can be given a time limit
except ImportError:
    regex = None

_PREFIX = re.compile(r"(not|and|folder|regex|re|hash|group):\s*", re.IGNORECASE)
_GROUP_ENTRY = re.compile(r"(.+?)\s+=\s+(.+)", re.DOTALL)
_GROUP_ENTRY_TIGHT = re.compile(r"([^=]+?)\s*=\s*(.+)", re.DOTALL)
MIN_HASH_DIGITS = 4

# One RegEx match may take this long, and all the slow ones (longer than
# _SLOW) of a filter together this long (seconds).
_MATCH_LIMIT = 0.5
_SLOW = 0.002
_TOTAL_LIMIT = 2.0


class FilterError(ValueError):
    """The text can't be used as a filter; str() says why, for the user."""


def split_terms(text: str) -> list:
    return [t.strip() for t in text.split(FILTER_SEPARATOR) if t.strip()]


# ------------------------------------------------------ File Filter List

def split_entry(entry: str):
    """(group name, its terms) for a group entry, else (None, entry)."""
    entry = entry.strip()
    if not _PREFIX.match(entry):
        match = _GROUP_ENTRY.fullmatch(entry)
        # "=" without spaces can be part of a name; several terms can't.
        if match is None and FILTER_SEPARATOR in entry:
            match = _GROUP_ENTRY_TIGHT.fullmatch(entry)
        if match and FILTER_SEPARATOR not in match[1]:
            return match[1].strip(), match[2].strip()
    return None, entry


def entry_label(entry: str) -> str:
    """What the drop-downs and the Statistics View call an entry."""
    return split_entry(entry)[0] or entry


def entry_term(entry: str) -> str:
    """What picking an entry puts in the field."""
    name = split_entry(entry)[0]
    return f"group:{name}" if name else entry


def groups_in(entries) -> dict:
    """{name in lower case: terms} of the group entries (the first of a name
    counts)."""
    groups = {}
    for entry in entries:
        name, terms = split_entry(entry)
        if name:
            groups.setdefault(name.casefold(), terms)
    return groups


def clean_entries(entries) -> list:
    """The entries tidied: no surrounding spaces, blanks or repeats (the
    first one stays), order kept. A second group of a name gets a number."""
    seen, names, result = set(), set(), []
    for raw in entries:
        name, terms = split_entry(str(raw))
        terms = f" {FILTER_SEPARATOR} ".join(split_terms(terms))
        if not terms:
            continue
        # In a RegEx, case can carry meaning (\d, \D).
        same = terms if "re:" in terms.lower() or "regex:" in terms.lower() else terms.casefold()
        key = (name.casefold() if name else None, same)
        if key in seen:
            continue
        seen.add(key)
        if name:
            base, n = name, 2
            while name.casefold() in names:
                name = f"{base} ({n})"
                n += 1
            names.add(name.casefold())
            terms = f"{name} = {terms}"
        result.append(terms)
    return result


# --------------------------------------------------------------- Matching

class _Clock:
    """Time the RegExes of one filter have spent on slow matches."""

    def __init__(self):
        self.failed = False
        self._spent = 0.0

    def note(self, seconds, timed_out=False):
        if seconds > _SLOW:
            self._spent += seconds
        if timed_out or self._spent > _TOTAL_LIMIT:
            self.failed = True


def _can_explode(pattern: str) -> bool:
    """A repeat inside a repeat, or a choice inside one -- "(a+)+",
    "(a|ab)*" -- where the time can double with each character."""
    try:
        from re import _parser as parser
    except ImportError:  # Python 3.10
        import sre_parse as parser

    def walk(part, inside):
        if isinstance(part, tuple) and part and str(part[0]) in ("MAX_REPEAT", "MIN_REPEAT", "BRANCH"):
            if inside:
                return True
            if str(part[0]) != "BRANCH":
                _low, high, sub = part[1]
                return walk(sub, high > 10)
        if isinstance(part, (tuple, list)) or hasattr(part, "data"):
            return any(walk(p, inside) for p in part)
        return False

    return walk(parser.parse(pattern), False)


def _regex_matcher(pattern: str, ignore_case: bool, clock: _Clock):
    if not pattern:
        raise FilterError("re: needs a pattern after it")
    engine = regex or re
    try:
        compiled = engine.compile(pattern, engine.IGNORECASE if ignore_case else 0)
        risky = regex is None and _can_explode(pattern)
    except (engine.error, re.error, OverflowError, RecursionError) as error:
        raise FilterError(f"RegEx error in {pattern}: {error}") from None
    if risky:
        raise FilterError(f"RegEx {pattern} could freeze the program (a repeat or choice inside a "
                          "repeat); with the Python package \"regex\" installed it can be used")
    limit = {} if regex is None else {"timeout": _MATCH_LIMIT}

    def match(name):
        if clock.failed:
            return False
        start = perf_counter()
        try:
            found = compiled.search(name, **limit) is not None
        except TimeoutError:
            clock.note(perf_counter() - start, timed_out=True)
            return False
        clock.note(perf_counter() - start)
        return found
    return match


def _hash_matcher(text: str, digest_of, values: list):
    """Unlike the two others a predicate on (node, its folders)."""
    value = re.sub(r"[\s:\-]", "", text).lower()
    if len(value) < MIN_HASH_DIGITS or not re.fullmatch(r"[0-9a-f]+", value):
        raise FilterError(f"hash: needs at least {MIN_HASH_DIGITS} of the hash's characters (0-9, a-f)")
    values.append(value)

    def match(node, _folders):
        if node["is_dir"]:
            return False
        digest = digest_of(node)
        return digest is not None and digest.startswith(value)
    return match


def _name_matcher(term: str, ignore_case: bool):
    if "*" in term or "?" in term:
        pattern = "".join(".*" if ch == "*" else "." if ch == "?" else re.escape(ch)
                          for ch in re.sub(r"\*+", "*", term))
        compiled = re.compile(pattern, re.DOTALL | (re.IGNORECASE if ignore_case else 0))
        return lambda name: compiled.fullmatch(name) is not None
    if ignore_case:
        low = term.lower()
        return lambda name: low in name.lower()
    return lambda name: term in name


class FilterSpec:
    """`text` ready for matching. `groups`: see groups_in. `digest_of(file
    node)`: its known hash in lower case, or None. `include_path`: see the
    module docstring. Raises FilterError."""

    def __init__(self, text: str, ignore_case: bool = True, groups=None, digest_of=lambda node: None,
                 include_path: bool = False):
        self.terms = split_terms(text)
        self.hash_values = []   # what the hash: terms look for
        self.group_terms = {}   # name as written -> terms, of the groups used
        self._clock = _Clock()
        self._ignore_case = ignore_case
        self._groups = groups or {}
        self._digest_of = digest_of
        self.include_path = include_path
        self._folder_matchers = []  # of the folder: terms
        self._includes, self._excludes = self._read(self.terms, ())

    @property
    def uses_hash(self) -> bool:
        return bool(self.hash_values)

    @property
    def failed(self) -> bool:
        """A RegEx took too long; results since then mean nothing."""
        return self._clock.failed

    @property
    def uses_folders(self) -> bool:
        """matches needs to know the folders a node is in."""
        return self.include_path or bool(self._folder_matchers)

    def _on_names(self, match, folders_only):
        """`match` (a predicate on a name) as one on (node, its folders),
        looking at the names the term is meant for."""
        known = {}  # folder name -> result: they come up again and again

        def on_folder(name):
            result = known.get(name)
            if result is None:
                result = known[name] = match(name)
            return result

        def in_folders(node, folders):
            return (node["is_dir"] and on_folder(node["name"])) or any(on_folder(f) for f in folders)

        if folders_only:
            self._folder_matchers.append(in_folders)
            return in_folders
        if self.include_path:
            return lambda node, folders: match(node["name"]) or any(on_folder(f) for f in folders)
        return lambda node, _folders: not node["is_dir"] and match(node["name"])

    def _read(self, terms, open_groups, in_folder=False):
        """(matchers of the plain terms, matchers of what is left out).
        `in_folder`: the terms of a group used as folder:group:..."""
        includes, excludes = [], []
        for term in terms:
            negate, require, folder, kind, rest = False, False, in_folder, None, term
            while (prefix := _PREFIX.match(rest)) is not None:
                kind, rest = prefix[1].lower(), rest[prefix.end():]
                if kind not in ("not", "and", "folder"):
                    break
                negate ^= kind == "not"
                require |= kind == "and"
                folder |= kind == "folder"
                last, kind = kind, None
            if not rest and kind is None:
                raise FilterError(f"{last}: needs a term after it")
            if kind in ("re", "regex"):
                matcher = self._on_names(_regex_matcher(rest, self._ignore_case, self._clock), folder)
            elif kind == "hash":
                if folder:
                    raise FilterError("folder: can't be used with hash:, folders have no hash")
                matcher = _hash_matcher(rest, self._digest_of, self.hash_values)
            elif kind == "group":
                sub_in, sub_out = self._read_group(rest, open_groups, folder)
                if not negate and not sub_in:
                    excludes += sub_out
                    continue
                matcher = self._combined(sub_in, sub_out)
            else:
                matcher = self._on_names(_name_matcher(rest, self._ignore_case), folder)
            if negate:
                excludes.append(matcher)
            elif require:
                excludes.append(self._opposite(matcher))
            else:
                includes.append(matcher)
        return includes, excludes

    def _read_group(self, name, open_groups, in_folder):
        key = name.casefold()
        if key not in self._groups:
            raise FilterError(f"There is no group \"{name}\" in the File Filter List" if name
                              else "group: needs a group's name after it")
        if key in open_groups:
            raise FilterError(f"The group \"{name}\" contains itself")
        self.group_terms[name] = self._groups[key]
        return self._read(split_terms(self._groups[key]), open_groups + (key,), in_folder)

    @staticmethod
    def _combined(includes, excludes):
        return lambda node, folders: ((not includes or any(m(node, folders) for m in includes))
                                      and not any(m(node, folders) for m in excludes))

    @staticmethod
    def _opposite(matcher):
        return lambda node, folders: not matcher(node, folders)

    def matches(self, node, folders=()) -> bool:
        """`node`: a snapshot node (its "name", "is_dir"; "full_path" and
        the rest only matter to digest_of). `folders`: the names of the
        folders it is in (only needed when uses_folders)."""
        return ((not self._includes or any(m(node, folders) for m in self._includes))
                and not any(m(node, folders) for m in self._excludes))

    def judges_folder(self, node, folders=()) -> bool:
        """Whether matches means anything for a folder's own row: with
        Include path off only if a folder: term is about it. Otherwise only
        its contents decide if it is shown."""
        return self.include_path or any(m(node, folders) for m in self._folder_matchers)


def entry_specs(entries, ignore_case, digest_of, include_path=False) -> list:
    """A FilterSpec for each entry of the File Filter List (None for one
    that can't be used)."""
    groups = groups_in(entries)
    specs = []
    for entry in entries:
        try:
            specs.append(FilterSpec(split_entry(entry)[1], ignore_case, groups, digest_of, include_path))
        except FilterError:
            specs.append(None)
    return specs


def entry_error(entry: str, entries) -> str:
    """Why `entry` can't be used, or ""."""
    try:
        FilterSpec(split_entry(entry)[1], True, groups_in(entries))
    except FilterError as error:
        return str(error)
    return ""
