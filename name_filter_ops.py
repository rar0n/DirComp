"""
NameFilterMixin: the Global File Filter's matching rules, in one place.

What the text means -- terms, wildcards, re:, hash:, not:, group: -- is in
filter_terms.py. Here: which files and folders of a pane pass (Invert flips
the whole result; "Include path" lets the terms look at the folders a file is
in too), the field's error mark and tooltip, and the note about
files a hash: term can't judge because they aren't hashed. Applies to file
names and folder names alike.

A text that can't be used (a RegEx error, an unknown group ...) turns the
field red, and the filter that worked last stays in effect (_filter_spec).

A folder row is kept when it passes itself OR something inside it does, so
the path down to every hit stays reachable. With Include path on it passes by
its own name and those of the folders it is in, just like a file -- so one
that is left out takes everything in it with it, and one that matches brings
it along. Off, it only passes itself through a folder: term. "Inside it" is:
  - Recursive Folder Selections on: looks through the whole folder tree
    (the snapshot).
  - Off: only looks inside folders that are currently expanded -- what is
    visible. A collapsed folder then stays only if its own name passes.

Everything that used to compare file extensions (ListingMixin._build_entries,
the Statistics View's visibility check, the Duplicate Finder's scope) asks
this module instead.

Hide selected (HideOpsMixin) is a second gate in the same place: a NameFilter
carries the pane's `keeps(path)` predicate (None while nothing is hidden),
and file_passes/dir_passes apply it on top of the filter. node_passes is the
filter alone (Sync and the hidden-item count need it that way).
"""

import os

from PySide6.QtCore import QTimer
from PySide6.QtGui import QColor, QPalette

from constants import CMP_HASH, FILTER_SEPARATOR, HASH_ALGORITHMS
from filter_terms import FilterError, FilterSpec, groups_in
from hash_compare import DIGEST_LENGTHS

class _FolderNames:
    """node -> the names of the folders it is in, below the first of `roots`
    (normalized) that holds it."""

    def __init__(self, roots):
        self.roots = roots
        self._known = {}  # folder path -> names

    def __call__(self, node) -> tuple:
        parent = os.path.dirname(node["full_path"])
        names = self._known.get(parent)
        if names is None:
            norm, names = os.path.normpath(parent), ()
            for root in self.roots:
                base = root.rstrip(os.sep)
                if norm == root or norm.startswith(base + os.sep):
                    names = tuple(p for p in norm[len(base):].split(os.sep) if p)
                    break
            self._known[parent] = names
        return names


_NO_FILTER = FilterSpec("")
_ERROR_BASE, _ERROR_TEXT = "#8B1A1A", "#FFFFFF"


class NameFilter:
    """One snapshot of the filter settings, built by
    NameFilterMixin._name_filter(). Cheap to make; make one per listing."""

    def __init__(self, spec, invert, recursive, expanded_getter, memo, folders_of, keeps=None, digest_of=None):
        self.spec = spec
        self.keeps = keeps
        self.terms = spec.terms
        self._digest_of = digest_of
        self._folders_of = folders_of
        self.invert = invert
        self.recursive = recursive
        self._expanded_getter = expanded_getter
        self._expanded = None
        self._memo = memo

    @property
    def active(self) -> bool:
        """Any search terms (the File Filter itself; hiding not included)."""
        return bool(self.terms)

    @property
    def hiding(self) -> bool:
        """Hide selected has hidden something in this filter's pane(s)."""
        return self.keeps is not None

    def file_passes(self, node) -> bool:
        """A file row stays listed: it passes the filter and isn't hidden."""
        if not self.node_passes(node):
            return False
        return self.keeps is None or self.keeps(node["full_path"])

    def file_to_hash(self, node) -> bool:
        """The file is listed, or might be once it is hashed (a hash: term
        can't tell yet) -- what the Hash button and menu go by, or nothing
        could be hashed while such a filter is on."""
        if self.file_passes(node):
            return True
        return (self.spec.uses_hash and self._digest_of(node) is None
                and (self.keeps is None or self.keeps(node["full_path"])))

    def node_passes(self, node) -> bool:
        """Does the file or folder itself pass the filter (Invert applied).
        True when the filter is empty. With Include path off a folder only
        passes by itself through a folder: term."""
        if not self.terms:
            return True
        folders = self._folders_of(node) if self.spec.uses_folders else ()
        if node["is_dir"] and not self.spec.judges_folder(node, folders):
            return False
        return self.spec.matches(node, folders) ^ self.invert

    def _is_expanded(self, path: str) -> bool:
        if self._expanded is None:
            self._expanded = self._expanded_getter()
        return os.path.normpath(path) in self._expanded

    def dir_passes(self, node) -> bool:
        """Whether a folder row stays listed: its own name passes, or
        anything in its scope (see module docstring) does."""
        if self.keeps is not None and not self.keeps(node["full_path"]):
            return False
        if not self.terms:
            return True
        if self.node_passes(node):
            return True
        # Whole-tree results only depend on the node and the filter, so
        # they are remembered (the memo is dropped when the filter changes).
        memo = self._memo if self.recursive else None
        if memo is not None:
            key = (id(node), self._folders_of.roots)
            hit = memo.get(key)
            if hit is not None and hit[0] is node:
                return hit[1]
        result = self._has_passing_descendant(node)
        if memo is not None:
            memo[key] = (node, result)
        return result

    def _has_passing_descendant(self, node) -> bool:
        if not self.recursive and not self._is_expanded(node["full_path"]):
            return False
        stack = list((node["children"] or {}).values())
        while stack:
            child = stack.pop()
            if self.keeps is not None and not self.keeps(child["full_path"]):
                continue  # hidden, and so is everything inside it
            if self.node_passes(child):
                return True
            if child["is_dir"] and child["children"] and (
                    self.recursive or self._is_expanded(child["full_path"])):
                stack.extend(child["children"].values())
        return False


class NameFilterMixin:
    def _folder_item_count(self, node, name_filter=None) -> int:
        """The "N items" a folder row shows: its entries that are actually
        listed under the current settings -- List Directories / List Files
        and the name filter (a subfolder counts if ListingMixin._build_entries
        would list it). With "Folder counts include subfolders" on, the
        entries of every listed subfolder count too (files and folders
        alike), at any depth."""
        children = node["children"] or {}
        include_sub = getattr(self, "_folder_counts_include_subfolders", False)
        list_dirs = self.list_directories_cb.isChecked()
        list_files = self.list_files_cb.isChecked()
        nf = name_filter if name_filter is not None else self._name_filter()
        if not include_sub and list_dirs and list_files and not nf.active and not nf.hiding:
            return len(children)
        count = 0
        stack = [node]
        while stack:
            current = stack.pop()
            for child in (current["children"] or {}).values():
                if child["is_dir"]:
                    if not (list_dirs and nf.dir_passes(child)):
                        continue
                    count += 1
                    if include_sub:
                        stack.append(child)
                elif list_files and nf.file_passes(child):
                    count += 1
            if not include_sub:
                break
        return count

    # -------------------------------------------------- The filter's text

    def _filter_digest(self, node):
        """The known hash a hash: term compares a file with: of the type in
        use, or the Hash value type while the comparison type is none of the
        hash ones. None = not hashed."""
        key = self._comparison_key() if self._hash_type_selected() else self._hash_key_for(CMP_HASH)
        stored = node.get("hash")
        if stored and stored[0] == key:
            return stored[1]
        entry = self.__dict__.get("_hash_cache", {}).get(os.path.normpath(node["full_path"]))
        if entry and entry[0] == node["size"] and entry[1] == int(node["mtime"]):
            return entry[2].get(key)
        return None

    def _filter_spec(self) -> FilterSpec:
        """The field's text as a FilterSpec -- or, while it can't be used,
        the last one that worked (self._filter_error says why)."""
        entry = getattr(self, "file_filter_entry", None)
        text = entry.text() if entry is not None else ""
        key = (text, self._filter_ignore_case(), tuple(self._file_filter_types), self._filter_include_path())
        if getattr(self, "_filter_spec_key", None) != key:
            self._filter_spec_key = key
            self._filter_error = ""
            try:
                self._filter_spec_now = FilterSpec(text, key[1], groups_in(key[2]), self._filter_digest, key[3])
            except FilterError as error:
                self._filter_error = str(error)
                self._filter_spec_now = getattr(self, "_filter_last_good", _NO_FILTER)
        return self._filter_spec_now

    def _after_filtered_listing(self):
        """The panes have been listed: keep the filter as the one to fall
        back on, or -- when one of its RegExes took too long -- go back to
        the one before it and list again."""
        spec = self._filter_spec()
        if spec.failed:
            self._filter_error = "The RegEx takes too long on these names"
            self._filter_spec_now = getattr(self, "_filter_last_good", _NO_FILTER)
            self._name_filter_memo = None
            self._note_filter_applied()
            QTimer.singleShot(0, lambda: self.update_listings(rescan_disk=False))
            return
        if not self._filter_error:
            self._filter_last_good = spec
        self._note_unhashed(spec)

    def _unhashed_count(self, nodes) -> int:
        """The files among `nodes` that a hash: term can't judge."""
        return sum(1 for n in nodes if not n["is_dir"] and not n.get("placeholder")
                   and not self._ignored_kind(n) and self._filter_digest(n) is None)

    def _note_unhashed(self, spec):
        """hash: terms: say in each pane how many files aren't hashed, and
        when a whole value of another algorithm was given."""
        other = ""
        if spec.uses_hash:
            algorithm = HASH_ALGORITHMS[self._hash_key_for(CMP_HASH)[1]]
            lengths = {length: name for name, length in DIGEST_LENGTHS.items()}
            for value in spec.hash_values:
                if lengths.get(len(value), algorithm) != algorithm and len(value) != DIGEST_LENGTHS.get(algorithm):
                    other = f" (the hash given looks like {lengths[len(value)]}, but {algorithm} is in use)"
        for pane in (self.left, self.right):
            text = ""
            if spec.uses_hash and pane.snapshot_index:
                count = self._unhashed_count(pane.snapshot_index.values())
                if count:
                    text = (f"File Filter: {count} file{'s are' if count != 1 else ' is'} not hashed, "
                            f"so hash: can't find {'them' if count != 1 else 'it'}{other}")
                elif other:
                    text = f"File Filter: {other.strip(' ()')}"
            if text:
                self._set_secondary_status(pane, text)
            elif pane.secondary_status[0].startswith("File Filter: "):
                self._set_secondary_status(pane, "")

    def _prepare_hash_filter(self):
        """Before listing with a hash: term: have the stored hashes at hand
        (they are only read for the hash comparison types otherwise), and
        forget folder results from before the latest hashing."""
        if self._filter_spec().uses_hash:
            self._name_filter_memo = None
            self._ensure_hash_cache_loaded(for_filter=True)

    # ------------------------------------------- The field: error, tooltip

    def _update_filter_field(self):
        """The field's tooltip (with what the groups in it hold), and its red
        color while its text can't be used."""
        entry = getattr(self, "file_filter_entry", None)
        if entry is None:
            return
        try:
            spec = self._filter_spec()
            self._show_term_field(entry, self._filter_error, spec,
                                  "File Filter: show only what matches one of these terms",
                                  " The previous filter is still in use.")
        except RuntimeError:
            pass  # replaced by a UI rebuild

    @staticmethod
    def _show_term_field(entry, error, spec, what, error_note=""):
        """Tooltip and color of a field with filter terms (the Global File
        Filter's and Prefer names)."""
        tip = (f"{what} (separated by {FILTER_SEPARATOR}; * and ? are wildcards, re: a RegEx, hash: the "
               "start of a hash, group: a group from the File Filter List, folder: folder names, not: leaves out what matches, "
               "and: must match too).")
        if error:
            tip = f"{error}.{error_note}\n\n{tip}"
        elif spec is not None and spec.group_terms:
            tip += "\n\n" + "\n".join(f"{name}: {terms}" for name, terms in spec.group_terms.items())
        entry.setToolTip(tip)
        palette = QPalette()
        if error:
            palette.setColor(QPalette.Base, QColor(_ERROR_BASE))
            palette.setColor(QPalette.Text, QColor(_ERROR_TEXT))
        entry.setPalette(palette)
        entry.setProperty("dircomp_filter_error", bool(error))

    def _on_filter_text_edited(self):
        """While typing: a red field turns normal as soon as its text can be
        used; it only turns red when the filter is applied."""
        entry = self.file_filter_entry
        self._filter_spec()
        if not self._filter_error or entry.property("dircomp_filter_error"):
            self._update_filter_field()

    def _filter_groups_changed(self):
        """The File Filter List was saved or loaded: a filter that uses a
        group follows it."""
        entry = getattr(self, "file_filter_entry", None)
        if entry is None or "group:" not in entry.text().lower():
            return
        self._note_filter_applied()
        if any(getattr(p, "snapshot_root", None) is not None for p in (self.left, self.right)):
            QTimer.singleShot(0, lambda: self.update_listings(rescan_disk=False))

    def _filter_ignore_case(self) -> bool:
        cb = getattr(self, "ignore_case_filter_cb", None)
        return cb.isChecked() if cb is not None else True

    def _filter_include_path(self) -> bool:
        cb = getattr(self, "include_path_cb", None)
        return cb.isChecked() if cb is not None else True

    def _filter_folders_of(self, pane=None) -> _FolderNames:
        """For a filter on `pane` (None: either pane, the left one first)."""
        panes = [pane] if pane is not None else [getattr(self, "left", None), getattr(self, "right", None)]
        roots = tuple(os.path.normpath(p.snapshot_root["full_path"]) for p in panes
                      if p is not None and p.snapshot_root is not None)
        known = getattr(self, "_filter_folder_names", None)
        if known is None or known.roots != roots:
            known = self._filter_folder_names = _FolderNames(roots)
        return known

    def _filter_invert(self) -> bool:
        cb = getattr(self, "invert_filter_cb", None)
        return cb.isChecked() if cb is not None else False

    def _filter_expanded_paths(self, pane) -> set:
        """Normalized paths of the expanded folders of `pane` (both panes
        when None). While a pane's tree is being rebuilt it is empty, so
        the set captured before the rebuild stands in for it."""
        panes = [pane] if pane is not None else [getattr(self, "left", None), getattr(self, "right", None)]
        expanded = set()
        for p in panes:
            if p is None:
                continue
            frozen = getattr(p, "_filter_rebuild_expanded", None)
            if frozen is not None:
                paths = frozen
            elif getattr(p, "tree", None) is not None:
                paths = self._collect_expanded_paths(p.tree)
            else:
                paths = ()
            expanded.update(os.path.normpath(x) for x in paths)
        return expanded

    def _name_filter(self, pane=None, hiding=True) -> NameFilter:
        """The current filter settings as a NameFilter -- with `pane`'s
        Hide selected gate (with `pane` None: each path's own pane's, see
        HideOpsMixin._keep_predicate) unless `hiding` is False."""
        spec = self._filter_spec()
        invert = self._filter_invert()
        recursive = self._recursive_folder_contents_enabled()
        keeps = self._keep_predicate(pane) if hiding else None
        # Memoized folder results depend on the hidden items too: which
        # pane's (or none), and the hide state's generation.
        hide_key = (id(pane) if pane is not None else None, self._hide_generation()) if keeps else None
        key = (spec, invert, hide_key)
        cache = getattr(self, "_name_filter_memo", None)
        if cache is None or cache[0] != key:
            cache = self._name_filter_memo = (key, {})
        return NameFilter(spec, invert, recursive, lambda: self._filter_expanded_paths(pane),
                          cache[1], self._filter_folders_of(pane), keeps, self._filter_digest)
