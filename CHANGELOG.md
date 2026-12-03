# Changelog

All notable changes to WindowLayout are documented here.

## [Unreleased]

No user-facing changes since v1.4.1.

## [1.4.1] – 2026-12-03

### Added
- If WindowLayout lacks Accessibility access at startup, it explains how to fix it. After an update you have to remove WindowLayout from the Accessibility list and add it again. The update dialog says this too.

### Fixed
- Opening closed applications during a restore no longer switches you to another desktop.
- You can type a layout name in the save dialog straight away, without clicking first.
- The save dialog shows full names for existing layouts. Pick one from **Existing layouts…** to update it.

## [1.4.0] – 2026-12-01

 ### Added
- Layouts remember which desktop (Space) each window is on, and restoring moves windows back to it (macOS 26.4 or later). Can be turned off with **Restore desktops (Spaces)**. Based on [VDeskLayout](https://github.com/cortado/VDeskLayout) by [Cortado](https://github.com/cortado).

### Changed
- Restoring identifies each saved window by window ID, then title and size, instead of using the closest-sized window in the application.
- Manual restore runs in the background; the confirmation is shown when it finishes.

## [1.3.3] – 2026-08-17

### Added
- Added an option to open closed applications before restoring a layout.
- Added a menu action to check for updates without restarting the app.
- Added a configurable startup restore delay.

## [1.3.2] – 2026-08-17

### Fixed
- The save dialog lets you select and update an existing layout after confirmation.
- Restoring a layout no longer opens applications that are closed.

## [1.3.1] – 2026-05-28

### Added
- The version number is shown at the bottom of the menu.

## [1.3.0] – 2026-05-28

### Added
- Checks GitHub for updates five seconds after startup.
- Shows a macOS notification and menu bar tooltip when a new version is available.
- Adds an "Update now" menu item when a new version is available.
- Downloads, installs, and restarts the app automatically when updating.

## [1.2.1] – 2026-05-06

### Fixed
- Build fix.

## [1.2.0] – 2026-05-06

### Improved
- Improved window position restoration.
- Improved window detection and diagnostics mode.

## [1.1.1] – 2026-03-13

### Fixed
- Fixed the menu bar icon disappearing after a display change.

## [1.1.0] – 2026-03-12

### Added
- Added automatic layout restoration 30 seconds after startup.
- Added a setting to enable or disable automatic restoration.

## [1.0.0] – 2026-03-12

### Added
- Initial release of the WindowLayout menu bar app for saving and restoring window layouts.

[Unreleased]: https://github.com/gesm1s/WindowLayout/compare/v1.4.1...HEAD
[1.4.1]: https://github.com/gesm1s/WindowLayout/compare/v1.4.0...v1.4.1
[1.4.0]: https://github.com/gesm1s/WindowLayout/compare/v1.3.3...v1.4.0
[1.3.3]: https://github.com/gesm1s/WindowLayout/compare/v1.3.2...v1.3.3
[1.3.2]: https://github.com/gesm1s/WindowLayout/compare/v1.3.1...v1.3.2
[1.3.1]: https://github.com/gesm1s/WindowLayout/compare/v1.3.0...v1.3.1
[1.3.0]: https://github.com/gesm1s/WindowLayout/compare/v1.2.1...v1.3.0
[1.2.1]: https://github.com/gesm1s/WindowLayout/compare/v1.2.0...v1.2.1
[1.2.0]: https://github.com/gesm1s/WindowLayout/compare/v1.1.1...v1.2.0
[1.1.1]: https://github.com/gesm1s/WindowLayout/compare/v1.1.0...v1.1.1
[1.1.0]: https://github.com/gesm1s/WindowLayout/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/gesm1s/WindowLayout/releases/tag/v1.0.0
