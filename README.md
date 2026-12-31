# Sietch

**A fast, lightweight file explorer for Linux, with comforts people might like.**

Sietch is built with Python, GTK 4 and libadwaita, so it looks native on GNOME and needs
nothing outside the Debian archive. It has tabs, a folder tree, a preview pane, a Details
view with sortable columns, an editable address bar, and network locations. Each folder
can also carry its own notes, rendered right above and below the file list.

[**Download the latest .deb**](https://github.com/caixote-dev/sietch/releases/latest)

![Sietch showing a folder with its readme.md rendered above the files, a footer note below, and an image in the preview pane](docs/screenshot.png)

## What sets it apart

- **Folders that explain themselves.** Put a `readme.md` in a folder and Sietch shows it,
  rendered, above the files; a `footer.md` goes below. Only the content appears, never the
  file name. It can be hidden (`.readme.md`), collapsed, and given any background color.
  Good for project folders, shared drives and archives you come back to years later.
- **Your own right-click commands, no scripting needed.** Add “Resize to 50%”, “Convert to
  PDF” or “Checksum” in Preferences with simple placeholders, limit them to certain file
  types, and choose whether to see their output. File names with spaces just work.
- **Tiny and self-contained.** The whole package is about 60 KB of plain Python. No
  Electron, no Flatpak runtime, no pip, nothing compiled. It uses the GTK and GIO already
  on your system.
- **A classic, familiar layout.** A folder tree, a preview pane for images, PDFs, text
  and markdown, Details view with up to nine columns, and an address bar you can type into.
- **Undo for everything.** Ctrl+Z reverses renames, moves, copies, new files and even
  moving to Trash.
- **Permissions you can learn from.** Properties shows read/write/execute as checkboxes and
  as numbers (4+2+0 = 6 → `644`), editable either way, with the matching `chmod` command.
- **Built-in extras.** A full-screen image slideshow, recursive search, archive extract and
  compress, file templates, and saved network servers (SMB, SFTP, FTP, WebDAV, NFS).

## Install

### Debian package (recommended)

Download `sietch_*_all.deb` from the [latest release](https://github.com/caixote-dev/sietch/releases/latest),
then install it (apt pulls in the GTK libraries it needs):

```sh
sudo apt install ./sietch_1.0.2_all.deb
```

Requires Debian 13 or Ubuntu 24.10 or newer (GTK 4.12 and libadwaita 1.6). Everything it
depends on comes from the distribution's own archive.

To build the package yourself from a checkout:

```sh
packaging/build-deb.sh
sudo apt install ./dist/sietch_1.0.2_all.deb
```

### Without root

```sh
packaging/install-user.sh      # installs into ~/.local
```

### Run from the source folder

```sh
bin/sietch [PATH|URI ...]
bin/sietch --new-tab ~/Downloads     # open as a tab in the running window
```

### Make it the default file manager

```sh
xdg-mime default org.sietch.Sietch.desktop inode/directory
```

## Features

| Area | What you get |
|---|---|
| Tabs | Ctrl+T, Ctrl+W, Ctrl+Shift+T to reopen; drag a tab out to make a new window; middle-click a folder to open it in a tab; drop files on a tab to copy them there (Shift moves) |
| Windows | Ctrl+N, the arrow next to the new-tab button, or "Open in New Window" from any context menu |
| Split view | F3 or the split button shows a second file pane beside the tabs, starting in the same folder. Click a pane (or press F6) to make it active: the address bar, search, toolbar and shortcuts follow it. **Copy to Other Pane** / **Move to Other Pane** on the right-click menu (Ctrl+Shift+F5 / Ctrl+Shift+F6), drag and drop between panes, and **Swap Panes** in the menu. The split is kept with the session |
| Sidebar | Quick Access (Home, Desktop, Documents…, your pinned folders, Recent, Trash), This Computer with USB drives and partitions (mount/eject), Network. Can be shown as a menu button in the toolbar instead (F4), leaving the sidebar to the folder tree |
| Folder tree | Lazy-loading tree of Home and File System; drop files onto a folder to move them there |
| Network | Browse Network, **Connect to Server…** for `smb://`, `sftp://`, `ftp://`, `davs://` and `nfs://` (saved to the sidebar); credentials are asked through the standard GNOME dialog |
| Views | Details, List, Icons, Large Icons (Ctrl+1…4), with image and PDF thumbnails |
| Columns | Name, Size, Type, Date Modified, Created, Accessed, Permissions, Owner, Group; drag headers to reorder or resize; click a header to sort |
| Sorting | Any column, ascending or descending, folders first (optional), natural number order |
| Slideshow | When a folder (local or on a network share) has images, a **Slideshow** button (F11) and menu entry appear. It shows all images in the current sort order from the selected one, or only the selected images if you picked two or more. Full screen, with play/pause, 2–30 s timing, loop, and keyboard, mouse-wheel and click navigation; the controls hide themselves |
| Preview pane | Alt+P: images, PDF pages, text and code, rendered markdown, folder item counts |
| Document panel | Links to `.md` files in a header, footer or preview open in a side panel inside Sietch, with back/forward and `#section` anchors, so help and folder docs can be read beside the files. Also on the right-click menu of any markdown file (Open in Document Panel). Can be turned off in Preferences ▸ Header & Footer |
| Header/footer | `readme.md` above and `footer.md` below the listing. Matching ignores case, and hidden `.readme.md` counts. Only the content is shown, never the file name. A small chevron collapses the panel and long files scroll inside it. GitHub-style callouts (`> [!NOTE]`, `[!TIP]`, `[!IMPORTANT]`, `[!WARNING]`, `[!CAUTION]`) are drawn as colored boxes. File names and background color (default tint, none/transparent, or any color with opacity) are configurable |
| New | **New** button and right-click menu: New Folder (Ctrl+Shift+N), New File (Ctrl+Alt+N) with a **Based on** template picker. The templates folder is configurable (default `~/Templates`, subfolders included) |
| Custom commands | Add your own right-click commands in Preferences ▸ Commands. Placeholders: `%f` each path (runs per item), `%F` all paths, `%n`/`%N` names, `%d` current folder. Commands can be limited to files, folders, a selection size or extensions. They run silently, show their output, or open in a terminal. No shell is involved, so names with spaces are safe |
| Hidden files | Ctrl+H, or the eye button |
| Search | Type anywhere or press Ctrl+F to filter the folder instantly (`*.pdf` wildcards work). Toggle the button next to the box to search all subfolders |
| File operations | Cut, copy and paste (works with Nautilus and other file managers), **Copy To** and **Move To** on the right-click menu (pick a folder, or one of your recent destinations, open tabs or Quick Access folders), drag and drop (copies; hold Shift to move), rename (F2), Trash, Shift+Delete, progress in the status bar (files done, %, cancel; click for details), and conflict prompts (Replace, Skip, Keep Both, apply to all) |
| Undo | Ctrl+Z undoes rename, move, copy, trash and create |
| Archives | Extract Here for zip and tar.* using only Python itself; 7z, rar and iso work if `p7zip-full`, `bsdtar` or `unar` is installed. Compress to zip, tar.gz, tar.xz, tar.bz2 or 7z |
| Print | Ctrl+P, the print button or the menus print the file list with the Details view's columns, sort order and filter, or save it as PDF (Print to File). The print dialog's **File List** tab can include all subfolders as an indented tree |
| Properties | Alt+Enter: size (folders are counted recursively), dates, owner, and permissions as checkboxes plus their octal value (e.g. 4+2+0 = 6 → 644), editable either way, with the matching `chmod` command |
| Terminal | Ctrl+Alt+T or the right-click menu (uses `x-terminal-emulator` on Debian; configurable) |
| Session | Tabs are restored on start (optional) |

The full shortcut list is in the main menu under **Keyboard Shortcuts**.

## Settings

Open them with Ctrl+, or from the main menu. They are stored in `~/.config/sietch/config.json`.
The header and footer file names are lists, so you can set the header to
`readme.md, index.md` for example.

## Cross-platform notes

Sietch uses only GTK/GIO APIs, so it runs anywhere GTK 4 and libadwaita run.
Network browsing, mounting and Trash rely on GVfs, which only Linux has. On Windows
(MSYS2) and macOS (Homebrew) local browsing works, but network features are limited.

## Development

### Publishing a release

```sh
packaging/release.sh        # builds the .deb and creates GitHub release v<version> with it attached
```

Bump `__version__` in `sietch/__init__.py` first; the script refuses to run with
uncommitted changes or a version that is already released.

### Tests

```sh
GDK_BACKEND=broadway python3 tests/smoke_test.py   # end-to-end tests (or under your normal display)
xvfb-run -a env GDK_BACKEND=x11 python3 tests/keys_test.py   # keyboard shortcuts with real key presses
python3 tests/screenshots.py FOLDER OUTDIR         # render UI states to PNG
python3 tests/readme_screenshot.py                 # regenerate docs/screenshot.png from a made-up demo home
```

Code layout: `sietch/app.py` (application, session), `window.py` (tabs, toolbars,
actions), `folderview.py` (one tab's listing), `sidebar.py`, `addressbar.py`,
`preview.py`, `markdown.py` (renderer with no dependencies), `fileops.py`
(copy/move/trash/undo/clipboard), `archive.py`, `thumbnails.py`, `commands.py` (custom commands, templates), `slideshow.py`, `dialogs.py`.

## License

[MIT](LICENSE): free to use, change and share, including in commercial projects,
as long as the copyright notice is kept.
