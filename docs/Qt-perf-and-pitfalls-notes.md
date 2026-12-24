# DirComp: performance tweaks and Qt pitfalls (reference for later apps)

Stack: PySide6 6.11, Python 3.10, Linux Mint 21.3. Most items come from comments in `listing_ops.py`, `selection_ops.py`, `pane_builder.py` and `theme_ops.py`.

Updated 2026-12-24. For GUI conventions (theming, the Settings tab layout, wheel guard, persistence) see `New-project-GUI-conventions.md`; for workflow and git see `New-project-workflow-and-git.md`.

## 1. Big trees (QTreeWidget) - speed

**Hide the tree during any bulk work.** `setUpdatesEnabled(False)` is not enough. While the widget is visible, `QTreeWidgetItem.setData()`, `tree.clear()`, `setExpanded()` and selection changes do per-row bookkeeping that `setUpdatesEnabled(False)` does not suppress. The pattern:
```python
was_visible = tree.isVisible()
if was_visible: tree.setVisible(False)
tree.setUpdatesEnabled(False)
try:
    ...bulk work...
finally:
    tree.setUpdatesEnabled(True)
    if was_visible: tree.setVisible(True)
```
Used for: full listing rebuild, expand/collapse all, Select All/Matching/Invert, and restoring expanded folders after a rebuild.

`_restore_expanded_paths` applies this itself (not only its `update_listing` caller). A call site that did not hide the tree (flipping Compare folders with everything expanded) took ~290 s for ~800 folders / ~12k files, against ~2 s hidden. Any new bulk caller gets the guard for free that way.

**Recoloring only? Block the model's signals.** `_apply_tag` makes 12 brush setter calls per row and each emits `dataChanged`. For a pure recolor walk (`_retag_listing_tree`), `tree.model().blockSignals(True)` around the walk plus one `tree.viewport().update()` afterwards cut ~12.6 s to ~0.7 s for 12.5k rows. Hiding the tree did not help there. Only safe when nothing changes size/text/position, and nothing listens to `itemChanged`/`dataChanged` (true today).

**Lazy population.** Folders get a placeholder child (the expand arrow) and are populated on expand. In bulk expand, populate directly and untracked instead of relying on `setExpanded(True)` to trigger it.

**Guard flags so per-item listeners stand down during a bulk operation:**
- `pane._bulk_expand_pending`: expanded/collapsed listeners (type counts, timeline recompute) would each do an O(visible items) walk per signal, which is O(n²) over a big tree. Skip them during the bulk op, then do one refresh at the end.
- `_bulk_select_guard`: same idea for selection-changed handlers during Select All and similar.
- `_sync_guard`: prevents ping-pong between panes when "Synchronize Views" mirrors selection, expansion or scroll.

**Throttle expensive derived views.** The statistics timeline refresh is throttled during bulk work (`_maybe_refresh_pane_timeline_throttled`). One unthrottled catch-up call runs at the end.

**Don't rebuild what didn't change.**
- `retag_only`: if the directory contents are identical and only the diff status changed, re-color and re-tag the existing items in place. It skips `_build_entries` and the tree teardown. It reads the data roles already stored on the items (name, IS_DIR_ROLE, etc.). One trap: a pane whose own contents didn't change still needs its tags refreshed when the other pane changed, otherwise the change is silently invisible.
- Reuse the snapshot: filters work from the cached snapshot (`refresh_snapshot=False`) instead of rescanning the disk.
- Non-recursive load is fast because it lists a single directory and defers subfolders.
- The mode switch rebuilds only the Main tab (`_rebuild_main_tab`), swapping it inside a holder page so the QTabWidget itself is untouched. Building the Settings tab, and re-running its FlowLayout searches, was about 80% of a full rebuild. Anything on the Settings tab that connects to, or pushes values onto, a Main-tab widget must go through `_wire_to_main_tab` (or `_link_main_checkbox` / `_connect_main_toggled`). Then it is redone for the new widgets.
- Any full rebuild (`_capture_ui_state` / `_restore_ui_state`) carries over every control in `_settings_widgets()`. Freshly built widgets start at hardcoded defaults, so without this a rebuild silently resets settings.

**Progress and cancel.** `_CancellableProgress` has `tick()`, which returns False on cancel, plus `pump()` (processEvents, throttled) and `flush_to_max()`. Tick from inside the loops. Use one shared active token so nested operations don't stack dialogs. Long copy/paste enumerates once, then confirms, then works.

**Avoid `QTreeWidgetItemIterator` after rebuilds.** It misbehaved on trees that were rebuilt or hidden, so a plain visible-items walker (`_iter_visible_items`) replaced it.

## 1b. Read the filesystem once: the in-memory snapshot (biggest single win)

`diff_engine.py` / `_build_snapshot`: on load, Refresh, or after a transfer, walk the folder **once** (one `os.scandir` per folder) into a nested-dict mirror. Every node holds name, full_path, is_dir, mtime, ctime, atime, size and children. Directory sizes are summed bottom-up during that same pass. A flat `{normpath: node}` index gives O(1) lookup by path (`_snapshot_lookup`).

Everything that used to touch the disk now reads the dicts instead:
- diff tagging (`_diff_tag`), folder content ranking, sizes and counts (`_path_size`, `_count_all`);
- all Select-group searches;
- the statistics/timeline data (`statistics_ops.py`);
- folder expand: children come from the snapshot, not a fresh listing.

So selections, expand/collapse, filters and metric changes never re-read the disk. Only load, Refresh and file operations rebuild the snapshot. Related rules:
- **Retag instead of rescan.** If nothing on disk changed (a metric change or a filter toggle, say), retag the existing items from the snapshot (`retag_only`).
- **Memoize recursive folder comparison.** `_dir_content_rank` is cached by `(dir_a, dir_b, date_field)`. Computing a parent already fills the cache for every child, so each child row is O(1) later. Without this, Select All took over a minute on about 5000 items, because every nested row redid the same subtree walk. Clear the cache whenever a snapshot is rebuilt (`_invalidate_dir_rank_cache`). Include every input that changes the answer in the key.
- **Use an explicit stack, not recursive generators**, for flattening deep trees (`_flatten_files`, `_flatten_folders`). A deep `yield from` chain can exhaust the C stack on top of Qt's own dispatch depth. Recursion is fine for the snapshot build itself.
- **Rank ties need a real tie-break.** Two different folder rankings that "agree" from both sides gave tags that don't exist (`diff_date_larger_dir`), and the row got no background at all. That was the "black folders" bug. Always map every rank/direction combination to a tag that exists.
- **Recursive mode reads the snapshot; non-recursive mode reads only what's visible.** Counts and the timeline follow that scope. That is why non-recursive load is fast: it shows one directory and defers the rest.

## 1c. Progress helper details (`progress.py`)
- **Pump the event loop by time (about 50 ms), not by item count.** A run of slow items otherwise gives no repaint and no chance for Cancel.
- **Refresh the text label much less often (about 1 s).** The bar itself updates every tick, but label repaints are the costly part. Always show the first tick.
- `total=None` gives busy mode (range 0,0). Flip a dynamic QSS property and do unpolish/polish so busy and determinate bars look different.
- `pump()` keeps the UI alive without counting. Use it for ancestor-only traversal so the bar hits 100% only on real matches.
- `start_phase(total)` reuses one token across phases (enumerate, then copy), carrying cancellation over but resetting the count.
- `flush_to_max()` snaps the bar to full (with one `processEvents`) before it collapses, when the total was an estimate.

## 1d. Custom-widget notes (`custom_widgets.py`)
- Scrollbar handle magnifier: the row-to-pixel mapping is a **closed-form integral** of a cosine density, not a per-row loop. An O(total_rows) scan per repaint would kill huge trees. Do this in any custom paint over large data.
- Selected-row delegate reads its tint settings on every paint, so setting changes need no rebuild.
- Spin boxes set under `blockSignals()` leave signal-driven sliders stale. Override `setValue/setRange/...` in Python and notify from there, as well as listening to `valueChanged`.
- Reversing the wheel direction: `QWheelEvent` fields are read-only. Swallow it, build a negated copy, find the widget under the cursor with `QApplication.widgetAt`, and walk up via `parentWidget()` until something accepts. `sendEvent` does not run Qt's native bubbling, and the event target can be the `QWindow`. Use a `_resending` guard against loops.

## 1e. Snapshot-era checklist for a new app
1. Scan once, store plain dicts, and give every later feature a dict lookup.
2. Rebuild the snapshot only on load, refresh or mutation.
3. Cache derived results and invalidate them with the snapshot.
4. Keep widgets thin: rows are built lazily from the snapshot.

## 1f. Startup and the splash (`splash.py`, `main.py`)
- **Read settings that force a window rebuild before the window is built.** Building with defaults and then loading the settings rebuilt the whole window once or twice at every start. `settings_ops._preload_startup_look` now reads those values (Symmetrical GUI, theme, GUI colors, default button colors) ahead: rebuilds went from 1-2 to 0, and building the window from 4.0 s to 1.6 s (headless Linux). A new setting that triggers a rebuild belongs there too.
- A removed rebuild can have been hiding something. Here it had also refreshed the empty panes, which then showed rows of zero counts (guarded in `theme_ops._refresh_color_dependent_widgets`). Compare screenshots and a dump of the settings before and after.
- **A clickable Cancel during a build that runs on the GUI thread** needs the event loop, but running it also delivers the half-built window's own timers, layout requests and input. `_HoldBack`, an app-wide event filter installed only during those brief `processEvents` calls, eats these for everything but the splash. The click reaches the splash's native `QWindow` before its widgets, so let that object through as well.
- Call `custom_widgets.busy_tick()` from inside long build steps, otherwise a click waits for the whole step.
- **Quit from there with `os._exit(0)`** (after flushing stdout/stderr, which are `None` under `pythonw`). `sys.exit` raises an exception, which doesn't get out of a Qt signal handler. This is only safe while nothing has been written or opened and no threads or child processes run.

## 2. The hard segfaults (tree teardown)

Symptom: a hard crash, with no Python exception, when navigating or refreshing. It was intermittent, and worse with deeply auto-expanded trees and with a live selection.

Causes and fixes, in the order they were found:
1. **Deep recursive destructor chain** when `tree.clear()` destroys a fully expanded, deep tree. Fix: `_detach_all_children(tree)` runs before `clear()`. It has two passes. (a) Collect every item with a read-only traversal, parents before descendants. (b) Call `takeChildren()` on each item in **reverse** order (bottom-up), so no call ever has an intact subtree beneath it. Top-down just moved the deep recursion one level in.
2. **Live selection or current item at teardown.** Both real crashes were on the pane that still had a selection. The `QItemSelectionModel` is a separate object that `tree.blockSignals(True)` does not cover. Fix: capture the selected paths first (to restore later), then `tree.setCurrentItem(None)` and `tree.clearSelection()`, then detach, then `clear()`. "Current" is tracked separately from "selected", so both calls are needed.
3. **Signals from other objects.** `tree.blockSignals(True)` covers only the tree's own signals. The vertical scrollbar's `valueChanged` re-entered `_on_scroll_sync` mid-rebuild and crashed on a half-built tree. Fix: `blockSignals` on the scrollbar too. Restore both in `finally`.
4. **Reentrancy.** A second `update_listing` call for the same tree while the first was mid-rebuild, for example from a queued timer or a slot that ran synchronously. Fix: `_tree_rebuild_pending` flag, and a skip of the reentrant call.
5. **Don't force-delete items with `shiboken6.delete()`.** It seemed logical, but it caused a worse, non-deterministic crash after several filter cycles. Something else still held references, so a dangling access became a use-after-free. Leave the detached items to normal refcounting.
6. **Orphaned Qt objects** (widgets created without a parent, then dropped) are a known PySide6/shiboken crash trap (see the comment near `pane_builder.py:907`). Always parent them.
7. **Virtual methods and paint events.** Don't do heavy work or mutate the tree inside them. Defer with `QTimer.singleShot(0, ...)`.

Also: restore the scroll position after a rebuild (`scroll_value` captured beforehand), or the viewport jumps.

## 3. Theming and layout quirks

**Theming**
- Force the **Fusion** style (`QApplication.setStyle("Fusion")`, once). Native styles, the Windows ones especially, draw from the OS light/dark setting and ignore the palette, so a Dark theme stayed light on Windows.
- **Apply the palette before building widgets.** Stylesheets computed at build time read the palette; building first and theming afterwards leaves them in the wrong colors until the next full rebuild.
- `QApplication.setPalette` reaches top-level widgets **asynchronously**. Reading `self.palette()` right after a theme switch can still give the previous theme's color, which made button colors lag one toggle behind. Keep the current window color in your own attribute (`_theme_window_color`) and read that.
- **Windows title bar**: Qt's automatic dark/light title bar runs off the same delayed palette handling, so it lagged one switch behind (until minimize/restore). Set `DWMWA_USE_IMMERSIVE_DARK_MODE` yourself through `ctypes` on every theme change: attribute 20, then 19 for older Windows 10 builds; best effort, swallow failures, no-op on other platforms (`_sync_windows_titlebar_theme`).
- Per-theme color sets: `_builtin_color_set`, `_merged_color_set`, `_capture_color_set`, `_load_color_set_into_live`. Each color key must be added in every one of those plus the bulk-refresh call, or it leaks between themes.
- **Stylesheet colors hide the disabled state.** A widget with a stylesheet background looks the same enabled or disabled. Give it an explicit `:disabled` rule that fades the color toward the window background (`set_disabled_fade_target`, `_press_blend`); for sliders, tint the groove in `paintEvent`.
- `setStyleSheet()` replaces the whole string. When refreshing one property (a swatch's color), repeat every other rule (border, margin) in the same call, or they silently drop.
- **Color dialog**: `QColorDialog.getColor()` opens the native GTK chooser on GTK desktops, whose custom-color editor always starts from a fixed color. Construct `QColorDialog(current, parent)` with `DontUseNativeDialog` instead: it starts from the current color and has "Pick Screen Color".
- A handler that can trigger a full UI rebuild may destroy the widget that called it. Wrap follow-up work on that widget in `try/except RuntimeError` (the C++ object is gone).

**Layout**
- **QGridLayout spreads stretch** across all rows and columns. Box the grid in a QHBoxLayout with a trailing stretch to keep the buttons compact.
- Implicit versus explicit hide in tab pages: a widget hidden explicitly stays hidden when its parent is shown, so track your own visibility state.
- Resize-driven layouts re-arrange the same widgets, never rebuild them. (DirComp's old narrow/wide switch is gone: `responsive_layout.py` now picks, per pane width, the group arrangement and column counts with the least height. That one is DirComp-specific; the Settings tab's `FlowLayout` is the general version.)
- **Height-for-width layouts**: `sizeHint().height()` through nested `QVBoxLayout`/`QGroupBox` chains is unreliable (it gave too-big gaps under titles). Ask `heightForWidth()` at the width actually being tried, and let a reflowable block narrow to the space left beside its neighbor instead of only placing it at full width or wrapping it whole.
- **Qt invalidates a layout far more often than its items change size** (whenever something inside it is moved or re-polished). A layout with a costly arrangement step (the Settings tab's FlowLayout search) should key its cache on the items' actual sizes, not clear it in `invalidate()`. Opening the Settings tab otherwise ran the same search three times.
- **Showing or hiding many widgets in such a layout: switch the layouts off meanwhile.** Every `setVisible()` made Qt re-arrange the section at once, for a set of blocks that only existed until the next call: clearing the settings search ran 53 arrangement searches and took 3 s. `page.setUpdatesEnabled(False)` stops only the painting, not this. Call `layout.setEnabled(False)` on every layout involved, make all the changes, then `setEnabled(True)` and `invalidate()` from the innermost layout outward, and `activate()` the outermost one (in a `finally`). It now takes under 0.1 s, as the full arrangement is still in the cache (`settings_search._apply_settings_search`).
- **A busy bar can't move while the GUI thread is blocked.** Paint it with `repaint()` before the work starts (`_show_layout_busy(paint_now=True)`), including any mirrored copy on the tab that is showing. If the wait is still noticeable, profile it (`cProfile` around the one call) before polishing the bar.
- **An exception inside a Qt layout callback (`heightForWidth`, `setGeometry`) can segfault the whole app**, not just print a traceback. Keep those methods exception-proof, and when patching one in a test script, match its signature exactly.

**Input**
- **Wheel on unfocused controls**: Qt's default `WheelFocus` lets the first wheel tick over a spin box or combo box take focus and the next one change it. Polish them to `StrongFocus` and ignore wheel events while unfocused; an ignored wheel event bubbles to the parent, so the page scrolls.
- App-wide event filters (wheel guard, tooltip wrapper) go on the `QApplication` right after creating it, before any window is built, so every widget is polished through them.
- A table that should show everything: size it to its contents and turn its scrollbars off, so it has nothing to scroll and the wheel passes to the page.
- **Testing wheel behavior headless**: `QApplication.sendEvent(widget, QWheelEvent(...))` is not spontaneous, so an ignored event does NOT bubble to the parent and the page seems not to scroll. Use `QTest.wheelEvent(window.windowHandle(), pos, QPoint(0, -120))`, which goes through the window system like a real wheel.

- **Testing pop-up menus headless**: patching `QMenu.exec` hung. Start a `QTimer` first and act on `QApplication.activePopupWidget()` from it.

- **A user's RegEx can freeze the GUI**: Python's `re` can't be interrupted, and "(a|a)+$" on a 60-character name practically never ends. The `regex` package takes a `timeout` per match; also cap the total over all names (`filter_terms._Clock`).
- **Coloring one input field** (an error, say): give it its own `QPalette` with Base/Text and reset with `setPalette(QPalette())`. A stylesheet would also change its frame and height.

## 4. Linux file-manager features

- Clipboard interop: MIME type `x-special/gnome-copied-files` (`copy\n` or `cut\n` plus `file://` URIs) plus `text/uri-list`.
- Open with: parse `mimeinfo.cache` and the `.desktop` files, and expand `%f/%F/%u/%U` in `Exec`.
- Properties: `gdbus call ... org.freedesktop.FileManager1.ShowItemProperties`, with a built-in dialog as fallback.
- Windows equivalents (shell verbs for Open with and Properties) are written but untested.

## 5. General lessons

- Fix root causes and check whether an "improvement" (force delete, top-down detach) just moves the crash.
- Any tree teardown or rebuild needs: block signals on every related object, clear selection and current item, detach bottom-up, and use a reentrancy flag.
- Any bulk operation needs: hide, disable updates, use guard flags, throttle derived views, refresh once at the end.

## Also noted from the remaining files
- `statistics_ops.py`: `_on_tree_expand_collapse_for_timeline` skips work when recursive, or when `_tree_rebuild_pending` or `_bulk_expand_pending` is set. `_maybe_refresh_pane_timeline_throttled` (0.2 s) is used inside bulk walks, with one unthrottled refresh at the end. `_sync_timeline_selection` skips under `_bulk_select_guard` and during rebuilds. `_scroll_tree_to_first_selected` uses `_iter_visible_items`. `QTreeWidgetItemIterator` crashed reliably when a tree was rebuilt right after the search. `scrollToItem` silently expands collapsed ancestors, so only scroll to rows that are already visible.
- `hash_cache_store.py`: SQLite in WAL mode keeps data in a `-wal` file beside the database. Count it (and `-shm`) in a shown size, and run a WAL checkpoint after clearing, or the space isn't given back.
- `binning.py`: pure-float bin-axis strategies with no file or Qt knowledge, so it is reusable. Bins snap to calendar or decade grids so panning never changes bin width. It has a log mode for size.
- `panes.py`: a plain state bag per pane (no Qt parent tree). Keep per-pane state there, so a cosmetic UI rebuild doesn't lose it.
