# New PySide6 projects: GUI conventions (from DirComp)

Written 2026-12-05 (updated 2026-12-06) for Claude, at the start of a new desktop project for Ragnar.
Follow these by default; he shouldn't have to ask for them again. If a rule
doesn't fit the new app, say so and ask, don't just drop it.
Companion docs: `New-project-workflow-and-git.md` (how we work, git) and
`Qt-perf-and-pitfalls-notes.md` (performance, crash traps). Read the pitfalls
notes before writing tree, list, progress or teardown code.

The DirComp names below (files, methods) are there so you can look up a working
implementation in `rar0n/DirComp` when you need one.

## 0. Platform and stack

- PySide6 (6.11 at the time), Python 3.10, developed on Linux Mint 21.3.
- **Windows 10/11 is a real target from day one**, not an afterthought:
  - Force the Fusion style (see §2). Native Windows styles ignore the palette.
  - Use `os.path` / `pathlib` everywhere, never hand-built `/` paths. Compare
    paths after `os.path.normcase(os.path.normpath(...))` (Windows is
    case-insensitive).
  - ctime means "created" on Windows, "metadata changed" on Linux: label it per
    platform (DirComp: `constants.CHANGED_FIELD_LABEL`).
  - Platform-only features (file-manager clipboard MIME, "Open with",
    Properties, DWM dark title bar) go behind one `IS_WINDOWS` constant and
    fail softly (`try/except`, best effort) on the other OS.
  - Optional dependencies (e.g. `send2trash`) go through a tiny shim module, so
    the app still starts without them and the feature reports why it can't run.
  - Ragnar tests on Windows occasionally; mention anything Windows-specific you
    couldn't test.
- `requirements.txt` plus a small `run_<app>.sh` launcher that activates
  `venv/` if present.

## 1. Code structure

- `main.py` is short: create `QApplication`, install the app-wide event filters
  (§5), show the startup splash, build the window, `load_settings(quiet=True)`,
  show. Its docstring is brief and points to `docs/File-structure.txt`.
- **Startup splash** (DirComp: `splash.py`): short app name, author and
  version, the current startup stage, and a progress bar stepped from the
  build (`_startup_step`). Drawn in the saved theme's colors, read from the
  settings file before the app exists (`settings_ops.read_startup_colors`,
  falling back to Dark). After `show()` run the event loop until it is really
  exposed and painted (one pass only showed an empty outline on a compositing
  desktop), then only `repaint()` it while the main window is built, so that
  window's posted events aren't delivered early. Keep it up at least ~0.6 s.
  A Cancel button at the top right quits at once; how to make it clickable
  safely during the build is in the pitfalls notes (§1f).
- **Settings that would rebuild the window** (theme, GUI colors) are read from
  the settings file before it is built (`_preload_startup_look`), so startup
  builds it only once.
- Split by concern early. DirComp composes the main window from mixins (one
  file per concern, mixins listed before `QMainWindow` in the bases). Don't
  let a builder file grow to thousands of lines; split it before that happens
  (custom widgets, settings tab, theme ops, layout each in their own file).
- `constants.py` for shared values (data roles, style constants, title sizes,
  `APP_NAME`, `APP_SHORT_NAME`, `APP_VERSION`, `APP_AUTHOR`).
- Per-object state that must survive a UI rebuild lives in plain Python
  objects, not in widgets (DirComp: `panes.DirectoryPane`).
- Window title: `"<APP_NAME>  (C) raron <APP_VERSION>"` (DirComp: "DirComp -
  Directory Comparison and Duplicate Finder"; the splash shows the short
  name), where the version is
  date-based `YYYY.MM.DD.N` (N counts the batches that day). Bump it with every
  pushed batch.
- Remove code that is no longer used. Don't keep "old names, kept in case"
  unless something really still imports them.
- Every file gets a top docstring (what it owns, how it talks to the rest).
  `docs/File-structure.txt` lists every file with a one-line comment and is
  kept up to date when files are added or split.

## 2. Theming

**Fusion, palette first.** Call `QApplication.setStyle("Fusion")` once, and
apply the theme palette *before* building any widget. Stylesheets computed at
build time read the palette, so building first and theming afterwards leaves
stale colors until the next rebuild (DirComp: `main.py`, `ThemeOpsMixin._apply_theme_palette_impl`).

**Themes are data.** One dict maps theme name -> base tones
(`gui_fg`, `gui_bg`, `base`, chart/scrollbar/progress tones...). The theme
list is derived from its keys, and the Theme radio buttons are generated from
that list, so adding a theme is adding one dict entry. DirComp has Dark,
Light and "Gloaming Grey" (a spare theme to experiment in). Start a new app
with at least Dark and Light (Dark is the default).

**What is per theme and what is shared.**
- Shared across themes: functional options (the "Global Options" kind:
  behavior toggles, comparison settings, history limits).
- Per theme: every color, plus the "look" settings (font sizes, opacities,
  line thickness, title bold boxes, layout shares...).
- Each theme has its own complete color set: built-in defaults
  (`_builtin_color_set`), merged with the shipped defaults file
  (`_merged_color_set`), captured from live state (`_capture_color_set`),
  loaded back into live state (`_load_color_set_into_live`). Switching theme =
  capture the old set, load the new one.
- **Every new color key must be added in all of those places plus the bulk
  refresh**, or it leaks between themes. Make a checklist comment next to the
  set definition.

**Known Qt quirks.**
- `QApplication.setPalette` reaches top-level widgets asynchronously. Keep the
  current window color in your own attribute (`_theme_window_color`) instead
  of reading `self.palette()` right after a switch.
- Windows title bar: set `DWMWA_USE_IMMERSIVE_DARK_MODE` (attribute 20, then
  19 for older Windows 10 builds) yourself on theme change, otherwise it lags
  one switch behind (`_sync_windows_titlebar_theme`).
- Stylesheet-colored widgets don't look disabled on their own. Give them an
  explicit `:disabled` style that fades the color toward the window background
  (DirComp: `set_disabled_fade_target`, `_press_blend`).

**Color swatches.** One helper makes every swatch (`_make_color_swatch(get_hex, on_pick)`):
- a small fixed-size (22 px) flat button showing the color;
- `get_hex` is a callable reading the live value, and each swatch registers a
  refresh function, so a bulk change (Load Settings, Reload Defaults, theme
  switch) repaints all swatches in one call;
- clicking opens **Qt's own** `QColorDialog` with `DontUseNativeDialog` and the
  current color preloaded. Ragnar prefers it: the native GTK chooser's "+"
  custom-color editor always starts from a fixed color, and Qt's has
  "Pick Screen Color";
- guard the refresh with `try/except RuntimeError`, as the pick may rebuild
  the tab and destroy the button.

**Color tables.** Groups of related colors are a `QTableWidget` with an Item
column (stretch, elided) and narrow Fg / Bg swatch columns, fitted exactly to
its block's width (`_fit_table_to_width`). Group borders get their own
"Group border" color setting, so frames stay visible in every theme.

## 3. The Settings tab (the dynamic layout to reuse)

This is the part Ragnar most wants in every app. The whole tab is one
`QScrollArea` (`setWidgetResizable(True)`, no frame), and the Save Settings /
Load Settings / Reload Defaults row with its status line sits **below** the
scroll area, always visible. Remember the scroll position across rebuilds.

### 3.1 Title levels and frames
Three levels, made by helpers (`_settings_section` / `_settings_subsection` /
`_settings_subsubsection`, all through `_settings_titled_block`):

| Level | Font | What it is |
|---|---|---|
| 1 (section) | 18 pt bold | Big area, e.g. "Global Settings", "Treeview". Title on a line of its own, at the left. |
| 2 (group) | 12 pt bold | A block of related controls or one color table, inside its section's frame. |
| 3 (subgroup) | 10 pt bold | A block nested in a Level 2 block, when closely related things belong together. |

- The title is a real `QLabel` above a title-less `QGroupBox("")`, not the
  group box's own title.
- Every title has an empty band above it as tall as the title itself
  (Level 1: two bands). Only the very first title on the page has none.
- Each next level lives *inside* the frame of the level above. That nesting
  gives the indent; don't indent by hand.
- Keep the levels for structure only: break a Level 3 out to Level 2 when it
  stands on its own, keep closely related blocks together as Level 3.

### 3.2 FlowLayout: blocks side by side when there is room
`custom_widgets.FlowLayout` is the one layout engine, used at every level
(Level 2 blocks in a section, Level 3 blocks in a Level 2 block). Copy it as
is; it took many rounds to get right.
- Blocks sit side by side when there's room and stack when there isn't, as
  the window is resized. Blocks never rotate, but they can move ("Tetris"):
  for each width it picks the arrangement with the **least height**, then the
  least width, then the one closest to the original order (read left to
  right, top to bottom). A small block can tuck in under a short neighbor
  instead of starting a new line.
- It searches both the order of the blocks **and the spot each one takes**,
  not just the greedy spot where a block's own bottom edge ends highest: e.g.
  a block may drop below the first one so a taller block gets the top row, if
  the whole section ends up lower. Blocks are placed in reading order, so each
  arrangement is built once, with a lower bound from the blocks still to come.
- `pin_first=True` (default): the first block always stays top-left
  (e.g. "Theme" first in Global Settings).
- `reorder=False` where order has meaning (Left pane / Right pane).
- `compact` (DirComp: Global Options -> "Settings compacter 2", formerly "Compact Settings layout"): a taller
  arrangement may win if it is narrower by a larger *share* of the width than
  the share of height it adds. Shares, not pixels: in pixels a wide section
  traded lots of height for width its frame takes up anyway. Ragnar keeps it
  as an option but prefers it off.
- It implements `heightForWidth`; nested flows are asked for their height at
  the width being tried. Don't trust `sizeHint().height()` through nested
  `QVBoxLayout`/`QGroupBox` chains; that was the root of earlier spacing bugs.
- The search is costly, so: results are cached per width (or stretch of
  widths between breakpoints) keyed on the blocks' sizes and kept across
  `invalidate()`; each search is seeded with the results for other widths;
  and while its widget is **hidden** (a tab not showing, or before the window
  is shown) it answers with the quick greedy packing and re-lays out on the
  Show event. Without that last one, Qt's size probes of the hidden Settings
  tab were most of the startup time.
- The search has a time budget per width, so keep a section to about a dozen
  blocks.

### 3.3 Width grid (L2BW)
Level 2 blocks come in fixed width classes so they stack in tidy columns
(`_l2_block(title, group, width_class)`, `_apply_l2_widths`):
- one base block's natural width is **L2BW** (in DirComp the Global Settings
  Options block);
- classes: `full` = B, `two_thirds`, `half`, `third`, computed with the flow
  gap g taken out so 2/3 + 1/3, 1/2 + 1/2, or three 1/3 fill a row exactly:
  third = (B - 2g)/3, half = (B - g)/2, 2/3 = 2·third + g;
- groups with label + spin box + slider rows are 1/2 or 2/3, never 1/3;
- tables are fitted to their block's width; content is narrowed to fit the
  class, not the other way round.

### 3.4 Controls inside a block
- **Spin box + slider** for every numeric setting: `SliderSpinBox` /
  `SliderDoubleSpinBox` + `SpinSlider` (a slider with a step button at each
  end, as tall as the spin box, because the spin box arrows are tiny).
  - Every slider's slide area is the same width (`_SPIN_SLIDER_WIDTH`, 200 px),
    and every spin box on the page gets one standard width, so columns line up
    across rows. The standard is what "100%" needs (three digits and a unit);
    a spin box whose values need more ("1024 kB") gets its own width, rather
    than making every box that wide (`_apply_l2_widths`). Keep units
    consistent ("%", not sometimes " %").
  - Placement: the spin box alone at the end of its row gets the slider beside
    it (`spin_slider_inline`); when other controls share the row, the slider
    goes on its own line below, aligned with the title, no indent
    (`spin_slider_cell` + `spin_row_strip`).
  - `slider_step` gives a coarse slider for huge ranges; `live=False` delays
    `valueChanged` until release for expensive handlers.
  - The slider follows the spin box even when code sets it under
    `blockSignals` (setters overridden in `_SliderHost`), and mirrors its
    enabled state and tooltip.
- **Master "Enable" checkbox** first in a block that can be switched off; when
  off, everything else in the block is disabled and visibly greyed (sliders
  tint their track, swatches fade, labels grey).
- **Grid-like alignment:** when several rows of checkboxes or controls sit in
  one block, line them up in columns (a `QGridLayout`, boxed in a
  `QHBoxLayout` with a trailing stretch so the columns keep their natural
  width), e.g. "Abbreviate names" right above "Show larger units at
  transitions". It looks much neater than rows that each run on freely.
- **Dependent options** can sit indented under the option they depend on,
  greyed out while it's off (their values are kept). Grey out an option
  whenever it would change nothing, also when that depends on more than one
  other option (DirComp: "Abbreviate names" needs "Use calendar unit names"
  or "Use week nr.", see `_sync_strip_option_enabled`). Indenting is a choice,
  not a rule: use it where the dependency isn't obvious from the layout.
- **Naming:** lead with the keyword so a column of labels is easy to scan:
  "Selection (Default)", not "Default Selection". Rename freely when a better
  name comes up; renames are cheap early.
- **Tooltips** on every control, written as plain text. A global event filter
  wraps them at about 56 characters on word boundaries
  (`install_wrapped_tooltips`), so no `setToolTip` call wraps by hand.
- **Explanatory notes:** a short italic, grey, word-wrapped line under a block
  where a setting needs explaining (`_make_italic_note`).
- **Same setting in two places** (e.g. a Main-tab checkbox with a Settings-tab
  copy): one widget is the real one, the copy mirrors it both ways under
  `blockSignals` (`_link_checkboxes`, `_link_spinboxes`). Only the real one is
  persisted.

### 3.5 Search line
A search field above the scroll area, always visible (`settings_search.py`):
- It shows only the groups with a match, whole groups and not single options,
  under their section's title, and marks the matching words. The highlight's
  color and opacity are per-theme settings; keep the default faint (10%).
- The Clear button or Esc shows everything again, at the scroll position from
  before the search, with the busy bar on while the page is laid out.
- Switch the layouts off while groups are shown and hidden (pitfalls notes §3,
  Layout), or each change costs a full arrangement search.

## 4. Settings persistence

- One JSON file **next to the program** (portable on a USB stick or synced
  folder), not an OS config dir. It is gitignored.
- A tracked **`default_settings.json`** in the repo holds all defaults, for every
  theme. It is used on first run (no user file yet) and by **Reload Defaults**,
  the one reset button, which resets only the active theme's set. Defaults are
  overlaid onto the built-in values, so an older defaults or user file still
  gets a value for every newer key.
- Persistence is generic: `_settings_widgets()` is the single registry
  `{stable_name: widget}`. Save and load switch on widget type (`QCheckBox`,
  `QSpinBox`, `QDoubleSpinBox`, `QComboBox`, `QLineEdit`, `QButtonGroup` as its
  checked id), so a new persisted control is one line.
- A set of shared keys marks what is common to all themes; everything else is
  stored inside each theme's block.
- Load restores through the widgets' normal setters, so each change re-runs its
  own side effects; no duplicate "apply" logic.
- **Not everything is saved.** Working state chosen in the moment (filter
  text, a per-view metric combo, Invert) starts blank each session. Decide this
  per control and note it in the settings module's docstring.
- Small automatic saves (e.g. folder history) are `quiet` (no status message)
  and must never commit half-finished edits.
- Keep a backward-compatibility branch when the file format changes, so an old
  user file still loads.

**Making or updating the shipped defaults.** `default_settings.json` has the
same format as the user's settings file, so it's made from one:
1. In the app, set every theme the way it should ship (switch theme, adjust,
   repeat), and the global options too, then **Save Settings**.
2. Copy the user file to the defaults name, clearing the per-user parts
   (DirComp: the two folder histories) on the way. In DirComp's folder:
   ```bash
   python3 -c "import json; d=json.load(open('dircomp_settings.json')); d['left_folder_history']=d['right_folder_history']=[]; json.dump(d, open('default_settings.json','w'), indent=2)"
   ```
   A plain copy-and-rename also works, but then your recent folders ship too.
3. Commit `default_settings.json` on a branch as usual.

Who reads what: a first run (no user file) loads the whole defaults file, the
global options included. **Reload Defaults** takes only the active theme's
part (its color set, its per-theme control values and GUI colors) and leaves
the global options and the other themes alone. For a new app, list the
per-user keys to strip in the settings module's docstring; if they grow
beyond a couple, add a small `make_defaults.py` script next to `main.py`
instead of the one-liner.

## 5. App-wide input behavior

**Mouse wheel only acts on a focused control.** On a page that scrolls (the
Settings tab above all), the wheel must scroll the page, not whatever control
happens to be under the cursor. Install event filters on the `QApplication`
right after creating it, before building the window
(DirComp: `install_spinbox_wheel_guard`, `_FocusWheelSlider`):
- spin boxes and combo boxes (editable ones too) are polished to
  `Qt.StrongFocus` (the default `WheelFocus` lets the first wheel tick take
  focus);
- a wheel event over an unfocused one is ignored, so it passes on to the parent
  and the page scrolls;
- sliders use a subclass with the same rule;
- **embedded lists and tables** follow the same rule: a list or table that sits
  inside a scrolling page (e.g. the File Filter List in Global Settings)
  scrolls only after it's clicked or tabbed into. Make it opt-in per view (a
  dynamic property such as `wheelNeedsFocus`, checked in the same filter on
  the view and its viewport), because the app's main content views must keep
  scrolling freely (DirComp: `set_wheel_needs_focus`, used on the File Filter
  List and, in `_style_table_widget`, on every Settings table);
- **settings tables should not scroll at all**: a fixed table (color tables,
  option tables) is sized to show every row, with its scrollbars off
  (DirComp: `_size_table_to_contents`). Only a table or list that can hold
  many rows (editable, or loaded from a file) gets a fixed height with a
  scrollbar, and then the focus rule above;
- exempt: the main content views (file lists, the chart's wheel zoom),
  scrollbars and scroll areas themselves, and an open combo popup list.
  Anything else that changes a value on wheel (custom dials, tab bars if they
  matter) gets the same guard.

**Optional reversed scrolling** ("Unnatural scrolling" global option): a
`QWheelEvent` is read-only, so the filter swallows it, builds a negated copy,
finds the widget under the cursor and walks up `parentWidget()` until one
accepts, with a re-entry guard. Only add this if asked.

## 6. Feedback during work

- Long operations get a cancellable progress bar (see `progress.py`, details in
  the pitfalls notes). Every long operation can be cancelled.
- The status line keeps its counts and appends how long the operation took,
  instead of replacing the text.
- Empty states explain themselves ("Drag a folder here to begin" vs "Nothing to
  plot"), and controls that make no sense right now are disabled, not hidden.
- Target screens: usable down to about 1366×740, minimum window width 800 px;
  Ragnar's main display is 2560×1440. Shrink content areas before making the
  window taller.

## 7. Before handing over a GUI change

- Run it headless: `QT_QPA_PLATFORM=offscreen` (or `xvfb-run`) with a small
  script outside the repo that builds the window, resizes it to a few widths
  (e.g. 800, 1366, 2560) and checks geometry or grabs a screenshot.
- Say exactly what was tested headless and what still needs his eyes on a real
  screen (and on Windows, if relevant).
