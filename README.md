# DirComp - Directory Compare and Duplicate Finder
File structure overview and sync utility

Python app for Windows and Linux.

## 2 main modes, 1 extra
- Compare Folders
- Duplicate Finder
#### and
- 1-pane mode (File explorer-like)


## **IMPORTANT NOTE !**
**Use this at your own risk!**
I take no responsibility if you delete any files or folders you didn't want to, or otherwise mess up anything using this program!
Back up your files! (And also your folders!)


### Compare Folders (My Dark based colorful theme)

<img width="1650" height="1085" alt="image" src="https://github.com/user-attachments/assets/1b866c08-97e7-45ab-9a49-74d5400bf2eb" />


### Duplicate Finder  (Gloaming Grey theme)

<img width="1777" height="1130" alt="image" src="https://github.com/user-attachments/assets/501ed0df-9f47-47fa-b920-3a8fe683fcc6" />


### 1-pane mode (File Explorer-like) (Light theme)
(Panel buttons hidden)

<img width="965" height="948" alt="image" src="https://github.com/user-attachments/assets/7ab84885-2fab-4a30-b01c-d4778082a152" />



## Features (WIP)

### Mainly
- **Compare Folders** (side-by-side)
- **Duplicate Finder** (within a folder)
- Color coded for at-a-glance visual comparison
- Both modes base comparisons on either
  - Name, size and date
  - Name and size
  - Name only (as in filename)
    - The 3 above also may ignore file extension(s)
  - Fingerprint (MD5, SHA-1, SHA-256 or BLAKE2b)
  - Hash value  (MD5, SHA-1, SHA-256 or BLAKE2b)
- Statistics View histograms with range/band selection
  - Timeline
  - Filesize
  - Filename filter (filename extensions etc.)
- File Filter
  - Wildcards
  - RegEx (Regular expressions)
  - File filter groups (groups several as one item)
  - Some booleans for terms (and, not, or is implied unless others used)
  - Invert the whole thing

### Nice-to-have
- **1-pane mode** (File Explorer ish, basically half of "Compare Folders")
- **Undo** (It may take space and some use trash, so if you empty it = only partial undo)
- **Settings search**
- Lots of customization
  - Hide Statistics View
  - Hide Buttons panel
  - Hide the entire right pane!
  - GUI accessibility
    - Font size and GUI element sizes (buttons mostly)
  - Colors. Lots of colors!
- Batch rename
- Batch re-date
- Link folders to sync (opening one in a pane loads the other in the other pane)
- Sticky scroll (VSCode like but for folders)
  - Pin outermost or innermost folders, up to a portion of the Treeview
- Indentation lines in different styles
  - Optional indentation line breaks for collapsed folders or sticky scroll pinned folders
  - A line for the top level too
  - Color gradients for deeper levels.
- Save selected items as a plain text list
- Dynamically re-organized Settings tab groups
  - (Better GUI utilization with different GUI sizes)
  - Should work on a pretty small-ish screen on say 1366x768 (if you also set a small font, compact buttons and resize window)

### Road map / planned wish list / Maybe
Basically done, but who knows
- Finish this readme?
- Layout tweaks (always)
- Other?

### Vibe coded

Yes. I don't know Python that well. Claude does though :-)

Started with Claude 5.something free over a couple of months (August 2026), continued for a couple more with a sub, mostly Claude Sonnet 5.5 at medium effort. Currently using Claude Opus 5.5.
This is not a one-shot slop (if I may say so myself). Ok so it might have been a bit janky in the beginning, but it's a lot less now imho. I'm happy with how this has turned out so far.

Note: Most of the source code comments is Claude's.


## Install

Requires Python 3.10 or newer.

### Getting the program

Either download the repository as a ZIP file from the GitHub page
(green **Code** button, then **Download ZIP**) and extract it into a folder,
or use `git` to clone it into a local folder:

```bash
git clone https://github.com/rar0n/DirComp.git
cd DirComp
```

With a clone, `git pull` later fetches updates.




### Linux

1. Get the program into a folder (see above). `cd` to that folder or just
   right-click the folder and select "Open in Terminal".
2. Install dependencies into a venv (virtual environment):
   ```bash
   python3 -m venv venv
   source venv/bin/activate
   pip install -r requirements.txt
   ```
   (If `python3 -m venv` complains about `ensurepip`, you may need
   `sudo apt install python3-venv`.)

### Windows

1. Install [Python](https://www.python.org/downloads/windows/) if you haven't.
   In the installer, tick **"Add python.exe to PATH"**.
2. Get the program into a folder (see above). In File Explorer, open the folder,
   type `cmd` (or `powershell`) in the address bar and press Enter, to open a
   terminal there.
3. Create the venv and install dependencies. The venv is created the same way
   in both shells, only activating it differs:

   **Command Prompt:**
   ```bat
   python -m venv venv
   venv\Scripts\activate
   pip install -r requirements.txt
   ```

   **PowerShell:**
   ```powershell
   python -m venv venv
   .\venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   ```
   (If PowerShell refuses to run the activate script with an error about
   execution policies, run `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`
   once, or just use Command Prompt.)

   If `python` isn't found, try `py -m venv venv` instead.

(The venv prompt shows `(venv)` when it's active. Activate it again in each new terminal.)

#### Long paths (over 260 characters)

By default Windows limits paths to 260 characters. DirComp (Python) can go
past that if Windows' **long paths** option is on (Windows 10 version 1607 and
later). Turn it on, with admin rights, in one of these ways:

- **Registry:** in `HKEY_LOCAL_MACHINE\SYSTEM\CurrentControlSet\Control\FileSystem`,
  set the DWORD `LongPathsEnabled` to `1`. From an admin PowerShell:
  ```powershell
  New-ItemProperty -Path "HKLM:\SYSTEM\CurrentControlSet\Control\FileSystem" -Name "LongPathsEnabled" -Value 1 -PropertyType DWORD -Force
  ```
- **Group Policy editor** (`gpedit.msc`, Pro editions): Computer Configuration >
  Administrative Templates > System > Filesystem > **Enable Win32 long paths**.

Restart DirComp afterwards (a sign-out or reboot may be needed). The Recycle
Bin and Explorer still can't handle such paths: DirComp asks before deleting
them, and Settings -> Undo -> **"Always use DirComp undo folders"** sends
every Delete to DirComp's own undo folders instead of the Recycle Bin.


## Usage

Run it by starting `main.py` from its folder, in a terminal.
You must activate the virtual environment (venv) first:

Linux:
```bash
source venv/bin/activate
python3 main.py
```
Windows (Command Prompt):
```bat
venv\Scripts\activate
python main.py
```
Windows (PowerShell):
```powershell
.\venv\Scripts\Activate.ps1
python main.py
```

# INSTRUCTIONS
Atm these short instructions will have to do

## TL;DR
### The "self tutorial"
I suggest you make 2 dummy test folders with unimportant files and folders in them, some of which are copies of each other's contents.
Add each folder to it's own left / right pane, and just play with the software to see how it works.


## **IMPORTANT NOTE ! (Again)**
**Use this at your own risk!**
I take no responsibility if you delete any files or folders you didn't want to, or otherwise mess up anything using this program!
Back up your files!

### NOTE!
File listings depend on:
- **Hidden items** made from selections (using the "Select" group **Hide** button)
- **Global File Filter** (lower left) Names, wildcards, RegEx, hashes and groups; any selections are OR-ed, `not:` leaves out, `and:` must match too, optionally everything inverted
- **Recursive Folder Selections** (lower right or settings tab) Whether or not to scan inside non-expanded folders in the upper tree view

**These can all be reset by the central "Show all" button in "Both Panes" button group**
- The Hide button toggles to **Unhide** when nothing is selected and something is hidden (also its color change regardless - depending on settings)


## Main modes

- ### Compare Folders
  Basically, you set two "root" folders, one in each pane (left / right pane) view, and can compare their contents, copy / move files or folders between them, etc.

  The entries in the drop-down history list above the treeview can be deleted by hovering over them and press "DEL", or "Clear History" button under "Global Settings" - "Options", in Settings tab. You have to press "Save Settings" button in Setttings tab for this to be persistent. Otherwise the old contents can be reloaded on next program start, or next time you reload settings (Almost any setting is saved in the settings file, except the cache which use a SQL file)

  You can also save a folder in a "Snapshot" file (metadata only), and later load it (To e.g. compare differences, but ofc any cut/copy/paste to/from a Snapshot isn't possible)


- ### Duplicate Finder

  The right-side pane is re-used, listing duplicates found in the left pane's folder in the Treeview.
  2 modes:
  - In folders - Shows the parent folders of any duplicate files
  - In file sets - Shows just the file listed pr. duplicate set.

  Selecting in the right pane selects all the copies in the left pane. With Synchronize Views on, selecting in the left pane also selects and scrolls to the same file (or its file set) in the right pane.

  In this mode, the right pane's button groups is swapped for most of the **Comparison Options** settings.

- ### 1-pane mode

  Only the left pane, in a window half as wide, and nothing is compared. Turn it on with the option in Global File Filter or the Settings tab. Click Compare Folders (or untick the option) to leave it. Clicking the mode button that is already pressed in also switches to it.



## GUI
Each pane (left and right) shows files or folders in 2 different views

- Treeview
  - Just your standard tree view of files and folders
- Statistics View
  - 2 modes: Files or Folders
  - A bar chart with some different types of statistics (date timeline, file sizes, File Filter matches)


- ### Button panels
  The buttons at the bottom part is divided into a few groups (Most functions are also in the context menu). Buttons can be hidden.
  - Select
  - File Op
  - Clipboard
  - Both Panes (central group applying to both panes)


 - #### Select buttons
    **Note** It is implied that the files are compared to the same relative locations on the other pane / folder
 
   Most select buttons are **additive**, each select button adds to the current selection.
   - Sometimes a button might not toggle back it's outset look.
   If you want to select from a "blank slate" (nothing selected at first), then press Clear (in this group) first!
   This group differs slightly in the two main modes:

   ##### Compare Folders mode
   - Missing, Matching, Newer, Older, Larger, Smaller
     - Buttons to select files in the current pane that matches the comparison with corresponding files in the other pane.

   ##### Duplicate Finder mode
    - Duplicates (Select all files in all duplicate file sets (A duplicate file set is just a collection of files that are identical to each other)
    - Extra copies (As above, except un-select 1 copy of each duplicate set, so as to not delete all of them for example)
    - Sel. Dups (From an existing selection, select all duplicate file sets, ignoring un-selected items)
    - Sel. Extras (As above, but leave 1 file in each duplicate set un-selected, to spare 1 copy)

   ##### Common:
     Your basic Select All, Clear, Invert (selection) and a couple of auxillaries:
     - Item Parent - Select an item's (file or folder) parent folder
     - All Parents - Select an items parents all the way up to the top of the pane's root folder. Same as pressing Item Parent repeatedly
     - Item Childs - Replaces a selected folder with its content, one level down per press. Files and empty folders stay selected
     - All Childs - Replaces a selected folder with all files (and empty folders) inside it, at all levels. Same as pressing Item Childs repeatedly
     - Hide selected - hides the selected items (a selected folder is hidden with everything inside it)
       - Similar to File Filter, it hides items from the pane's Treeview.
       - It's a separate hide mechanic, cleared when nothing is selected and the button toggles to "Unhide".
         - Alternatively pressing "Show all" button in the "Both Panes" group.
       - This can be used to refine a file / folder set you want to work on or exclude (In case you don't want to sync certain folders for example)


  - #### Clipboard buttons
    There's the basic cut/copy/paste, with some additional variant or some of them.
    - **Relative Paste** Pastes items in the same relative folder location (recreates folder structure above)
    - **Paste Folders** Pastes only the folders, no files (Recreating folder structure down)
    - **Copy flat** Disregards folder structure altogether (naming conflicts may occur, resolved by sequental nr)
    Other buttons:
    - Move--> - Simply moves the selection to the other pane (Relative move - recreates path)
    - Copy--> - As above but copies it (Relative copy)

  - #### File Op
    The basic New Folder, Rename, Dates (re-dates) and Delete.
    - Right-click > File operations also has **Hash** / **Fingerprint** (skips files already hashed) and **Force rehash**, for the selected items or the folder you right-click in. Needs one of those two comparison types
    - **Compare Hash / Fingerprint...** (same menu) checks the file you right-click against a value you paste in, e.g. from a download page. Works with any comparison type

  - #### Drag'n'drop
    Drag from inside the selection to drag'n'drop it: within a pane it moves, to the other pane or another program it copies. Hold **Ctrl** to copy or **Shift** to move instead. A drag that starts outside the selection selects rows

  - #### Both Panes buttons
    Functions that act on both panes:
    - Sync - Make left pane equal to right pane
      - Be very careful!! Be **SURE** that the left and right folders should be copies of each other! Newest file wins if the same file exists in both panes
      - Older files are moved to the trash (or DirComp undo-folders, if set) before being replaced. With "Overwrite files (no undo)" on (Settings -> Sync Settings, or in the Sync dialog), they are overwritten in place instead: needs less free space, but there is no undo
    - Swap - Just swaps left and right. If done in "Duplicate Finder", swaps in the hidden right pane to the left
    - Unhide both - Unhides any items previously hidden with the "Hide selected" button (both panes)
      - Does not clear the File Filter setting
      - This only shows items previously hidden by your selection
    - Show all - Removes all filtering at once: unhides both panes, clears the File Filter, and turns "Recursive Folder Selections" on ("Expand To Selection" is left as-is)


  - ### Global File Filter (lower left)
    #### This filters which files is shown in the Treeview, and thus also in Statistics View
    **Quick how-to:** Type in the field, or pick an entry from the drop-down, and press Enter or Apply. Clear shows everything again.

    To show...
    - names with "photo" in them: `photo`
    - only jpg and png files: `*.jpg / *.png`
    - everything except temporary files: `not:*.tmp`
    - jpg files, but no thumbnails: `*.jpg / not:*thumb*`
    - jpg files with "2024" in the name: `*.jpg / and:2024`
    - only what is in the folders named "Holiday something": `folder:Holiday*`
    - only the jpg files in those folders: `*.jpg / and:folder:Holiday*`
    - names that start with 4 digits: `re:^\d{4}`
    - files with a known hash (hash them first): `hash:3fa9c1`

    With Path ticked (it is by default), names of the folders a file is in count too: `photo` also shows everything in a "Photos" folder.

    To use a filter often, press +List and pick it from the drop-down later. To give several file types one name, add an entry like `Images = *.jpg / *.png` to the File Filter List in the Settings tab, save the settings, and use `group:Images`.

    **All the details:**
    - Terms are separated by `/`, and a file is shown if any of them matches:
      - `photo` - anywhere in the name
      - `*.jpg`, `img_??.*` - wildcards, for the whole name
      - `re:^IMG_\d{4}` - a RegEx, anywhere in the name (`regex:` works too)
      - `hash:3fa9c1` - the start (at least 4 characters) of a file's hash or fingerprint, whichever type is in use. Only finds files that are already hashed; the status line says how many aren't. 2-way Sync waits until all files are hashed.
      - `group:Images` - a group from the File Filter List
      - `not:*thumb*` - leaves out what matches, also with the other types: `not:re:...`, `not:hash:...`, `not:group:...`
      - `and:*.jpg` - must match too: `photo / and:*.jpg` shows only the jpg files among the photo matches. Also works with the other types.
      - `folder:test*` - looks at folder names only, and goes for everything in those folders. Also as `not:folder:...`, `folder:re:...` etc.
    - Path ("Include path", on by default) - The terms also look at the names of the folders a file is in (below the pane's root folder): `not:*thumb*` leaves out everything in a folder "thumbs", and `photo` shows everything in "Photos 2024". Off: file names only, and folders without matching files are hidden.
    - A folder is shown if something in it is shown, or if its own name passes the filter
    - The drop-down's entries come from the File Filter List in the Settings tab. A group is one entry there: `Images = *.jpg / *.png / *.gif`
      - Collate as group makes a new group of the selected entries, Split group adds a group's terms as entries of their own. Both leave the originals. Save Settings keeps the changes.
    - +List adds the filter as a new entry in the File Filter List and saves the settings. Give it a name there to make it a group: `Name = ...`
    - If a filter can't be used (a RegEx error, say) the field turns red, its tooltip says why, and the previous filter stays
    - RegExes that take too long are stopped. This works best with the Python package `regex` (in `requirements.txt`); without it, some RegExes are refused.
    - Optionally invert the whole filter
    - Clear button clears it
    - Also here in every mode: Statistics View, Buttons and 1-pane mode (show or hide parts)

  - ### Quick Options (lower right)
    This is just an excerpt from the Settings tab
    - Synchronize Views - Scrolling and selections are synchonized between views, if possible.
      - In Compare Folders mode, file operations within a pane (Delete, Rename, New Folder, Dates, moving and copying to another folder in it) are also done to the items in the same place in the other pane. Delete asks first, and can be limited to the one pane.
    - Symmetrical (ish) GUI - Whether or not (most of) the buttons on the right pane have mirrored placements from the left pane.
    - Recursive Folder Selections - Sets wither all folders are scanned (on), or only the already expanded ones (off)
      - Expand to Selection - If the above is on, selects if the folder is expanded in the Treeview, if something inside it is selected (E.G via a Select button)
    - Binary sizes - Use binary units like GiB (Gigabinary Bytes, etc).
    - Nice bins - Statistics View's bin have normal calendar units or file size units
      - Bin count - Max how many bins to attempt to fit in view, depending on above setting

  - ### Comparison Type
    #### Only shown in "Duplicate Finder" mode
    - Similar to Quick Options, it's just a set of handy options shown here as well as in Settings tab


## Settings tab
The search line at the top shows only the groups with a setting that matches; Clear (or Esc) shows everything again.

Sets Theme, lots of custom colors for highigths and other stuff. Basically a zillion-and-one settings there now :P (Lots of colors and theming)


### Comparison Options
(Settings tab - Global Settngs)

Which files are considered "counterparts" or "identical" of each other is set here (Though not necessarily exactly identical, depending on these settings).
- Name, size and date - they all must match
- Name and size
- Name
  - With any of the Name types, you may ignore file extension(s).
- Hash value (Slow, a selection of hashing algorithms available. Most accurate)
  - Hash value is the slowest by far initially as it needs to hash the complete files.
- Fingerprint (Quickly hash only a subset + file size)

Name, size and date is the most basic method. It might mistake same-named files for the same file (but shows date or size difference). It might be sufficient, depending on use case.
Perhaps you only want a visual comparison of file sets that differs only with file extensions, for example.

Fingerprint is a shortened hash value, very fast but it's only hashing the file size and start and end chunks of a file (conceivably it could be altered in the middle while still having the same file size and fingerprint value, and a difference will be unnoticed and ignored as such).



## Known issues

Nothing major, but starting the program has become a bit slow lately, 2-3 seconds ish (not measured).
- Behold: The Splash screen!
