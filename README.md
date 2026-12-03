# WindowLayout

Save and restore window layouts on macOS. Automatically detects your display configuration and restores your preferred window arrangement when you connect or disconnect monitors.

![macOS](https://img.shields.io/badge/macOS-11%2B-blue) ![Python](https://img.shields.io/badge/Python-3.10%2B-green) ![License](https://img.shields.io/badge/License-MIT-yellow)

## Features

- **Menu bar app** — lives in your menu bar as a small window icon
- **Save named layouts** — save your current window positions with a custom name
- **Restore layouts** — restore any saved layout with one click
- **Auto-restore on display change** — automatically restores your layout when you connect or disconnect monitors
- **Auto-restore on startup** — after a configurable delay (30s), restores the matching layout when your Mac boots up
- **Display detection** — identifies your setup (laptop only, laptop + external, etc.) and groups saved layouts accordingly
- **Multiple profiles** — save different layouts for different display setups (work, home, laptop)
- **Optional app launching** — optionally open saved applications that are closed before restoring a layout
- **Manual update checks** — check for a new app version from the menu without restarting
- **Better window capture** — captures windows from open apps even when a window is not currently active/on-screen
- **Optional diagnostics mode** — shows a per-app capture summary after save, with one-click copy to clipboard

## Installation

### Option A: Download the app (no Python required)

1. Go to the [Releases](../../releases) page
2. Download `WindowLayout.app.zip`
3. Install with Terminal — required to avoid macOS quarantine blocking Accessibility features:

```bash
rm -rf /Applications/WindowLayout.app
ditto ~/Downloads/WindowLayout.app /Applications/WindowLayout.app
xattr -cr /Applications/WindowLayout.app
```

4. Launch from Finder or Spotlight

> **Why Terminal?** macOS tags apps copied via Finder with a quarantine flag (`com.apple.quarantine`). For WindowLayout this silently prevents it from moving other windows even after you grant Accessibility access. The `xattr -cr` command removes the flag. Releases built from the GitHub Actions workflow are signed and notarized — those can be installed with normal drag-and-drop without this workaround.

### Option B: Run the Python script

Requires Python 3.10+ and [PyObjC](https://pyobjc.readthedocs.io/):

```bash
pip install pyobjc
python3 window_layout.py
```

### Option C: Build the app yourself

```bash
pip install pyobjc py2app setuptools Pillow

# Generate the app icon
python3 gen_icon.py

# Build the .app bundle
python3 setup.py py2app
```

The app will be in `dist/WindowLayout.app`.

## Usage

1. **Launch** — A small window icon appears in your menu bar
2. **Save a layout** — Arrange your windows how you like, then click the menu bar icon → **Save layout...** → enter a name, or pick a layout under **Existing layouts…** to update it
3. **Restore a layout** — Click the menu bar icon → select a saved layout
4. **Auto-restore on display change** — When you connect/disconnect a monitor and there's exactly one saved layout matching that display config, it restores automatically
5. **Auto-restore on startup** — If enabled (on by default), WindowLayout waits 30 seconds after launch to let apps open, then repositions windows to match your saved layout. Adjust the delay in the menu under **Startup restore delay...**.
6. **Open closed apps (optional)** — Enable **Open closed apps when restoring** to launch applications saved in a layout before restoring it. It is disabled by default.
7. **Check for updates** — Select **Check for updates...** to check GitHub Releases without restarting the app.
8. **Diagnostics (optional)** — Enable **Diagnostics after save** in the menu to inspect exactly which windows were captured. Use **Copy to clipboard** in the diagnostics dialog to share or troubleshoot.

### Permissions

WindowLayout needs **Accessibility** permissions (System Settings → Privacy & Security → Accessibility) to move and resize windows belonging to other apps. Add WindowLayout to the list with **+** and switch it on. If access is missing, WindowLayout tells you at startup.

> **After every update:** remove WindowLayout from the Accessibility list (**–**) and add it again (**+**). macOS ties the permission to the exact app build, so the old entry stops working after an update even though it still appears switched on.

### Start at login

To launch WindowLayout automatically:

1. Open **System Settings** → **General** → **Login Items**
2. Click **+** and select `WindowLayout.app`

## How it works

- Each saved layout stores the position and size of filtered app windows, including windows from open apps that are not currently active/on-screen, along with a fingerprint of your display configuration (resolution and arrangement)
- When displays change, WindowLayout compares the new fingerprint against saved layouts
- If exactly one layout matches, it's restored automatically; otherwise, matching layouts are highlighted in the menu
- Window restoration moves windows for applications that are already running; it can also launch closed applications when that option is enabled

### macOS Spaces

On macOS 26.4 or later, WindowLayout also remembers which desktop (Space) each window was on and moves it back when restoring. Turn this off with **Restore desktops (Spaces)** in the menu.

- Desktops are identified by display and their order in Mission Control, so turn off **Automatically rearrange Spaces based on most recent use** (System Settings → Desktop & Dock → Mission Control).
- Desktops are not created automatically. If a saved desktop no longer exists, the window keeps its current desktop.
- Full-screen windows, minimized windows, and windows assigned to all desktops are not moved.
- Window IDs change when an application restarts; WindowLayout then matches windows by title and size.
- This uses undocumented macOS APIs and may stop working after a macOS update. If they are unavailable, WindowLayout restores position and size only, and the menu item shows **not supported**.
- Layouts saved with earlier versions don't contain desktop information. Save them again to include it.

## Files

| File | Description |
|------|-------------|
| `window_layout.py` | Main application script |
| `setup.py` | py2app build configuration |
| `gen_icon.py` | Generates the app icon (`WindowLayout.icns`) |
| `~/.window_layouts.json` | Saved layouts (created at runtime) |
| `~/.window_layouts_settings.json` | Settings — auto-restore, desktop restore and diagnostics toggles (created at runtime) |

## Credits

Desktop (Spaces) restore is based on the approach worked out by [Cortado](https://github.com/cortado) in [VDeskLayout](https://github.com/cortado/VDeskLayout) (MIT License), which in turn builds on [spacemove](https://github.com/leeovery/spacemove) by Lee Overy (MIT License). Thanks!

## License

MIT
