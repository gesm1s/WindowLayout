#!/usr/bin/env python3
"""
WindowLayout – save and restore window layouts via a menu bar icon.
Automatically detects display configuration (work / home / laptop).
Requirements: pip install pyobjc
"""

import ctypes
import json
import hashlib
import logging
import os
import subprocess
import tempfile
import time
import threading
import urllib.request

APP_VERSION = "1.4.1"
GITHUB_REPO = "gesm1s/WindowLayout"

import objc
import AppKit
import Quartz
from Quartz import CGDisplayBounds
from ApplicationServices import (
    AXUIElementCreateApplication,
    AXUIElementCopyAttributeValue,
    AXUIElementSetAttributeValue,
    AXValueCreate,
    AXValueGetValue,
    AXIsProcessTrusted,
    kAXValueTypeCGPoint,
    kAXValueTypeCGSize,
)

LOG_FILE = os.path.expanduser("~/.window_layout.log")
_log_handler = logging.FileHandler(LOG_FILE)
_log_handler.setFormatter(logging.Formatter(
    "%(asctime)s %(levelname)s %(message)s", datefmt="%Y-%m-%d %H:%M:%S"
))
log = logging.getLogger("WindowLayout")
log.setLevel(logging.DEBUG)
log.addHandler(_log_handler)

SAVE_FILE = os.path.expanduser("~/.window_layouts.json")
SETTINGS_FILE = os.path.expanduser("~/.window_layouts_settings.json")
DEFAULT_STARTUP_RESTORE_DELAY = 30
MAX_STARTUP_RESTORE_DELAY = 3600
RESTORE_RETRIES = 1
RESTORE_RETRY_DELAY = 0.3
RESTORE_PASSES = 2
RESTORE_PASS_DELAY = 1.0
DISPLAY_SETTLE_DELAY = 5.0
SUBPROCESS_TIMEOUT = 3

SKIP_APPS = frozenset((
    "Dock", "Window Server", "SystemUIServer", "Control Center",
    "Notification Center", "WindowLayout", "loginwindow", "Spotlight",
    "AutoFill", "Autoutfyll", "Open and Save Panel Service",
    "CursorUIViewService", "GlobalProtect",
))

# Apps where localizedName() differs from the name in CGWindowListCopyWindowInfo
APP_NAME_ALIASES = {
    "Visual Studio Code": "Code",
    "Code": "Visual Studio Code",
}


# ── Display detection ────────────────────────────────────────────

def get_display_config():
    max_displays = 16
    (err, display_ids, count) = Quartz.CGGetOnlineDisplayList(max_displays, None, None)
    if err != 0:
        return []
    screens = []
    for did in display_ids[:count]:
        bounds = CGDisplayBounds(did)
        screens.append({
            "id": did,
            "width": int(bounds.size.width),
            "height": int(bounds.size.height),
            "x": int(bounds.origin.x),
            "y": int(bounds.origin.y),
            "is_builtin": Quartz.CGDisplayIsBuiltin(did),
        })
    screens.sort(key=lambda s: (s["x"], s["y"]))
    return screens


def display_fingerprint(screens=None):
    if screens is None:
        screens = get_display_config()
    desc = "|".join(
        f"{s['width']}x{s['height']}@{s['x']},{s['y']}"
        for s in screens
    )
    return hashlib.sha256(desc.encode()).hexdigest()[:12]


def describe_displays(screens=None):
    if screens is None:
        screens = get_display_config()
    if len(screens) <= 1:
        return "Laptop only"
    external = [s for s in screens if not s["is_builtin"]]
    parts = [f"{s['width']}x{s['height']}" for s in external]
    return f"Laptop + {', '.join(parts)}" if parts else f"{len(screens)} displays"


# ── Spaces (desktops) ────────────────────────────────────────────
# Uses private SkyLight APIs, resolved at run time. If Apple removes them, every
# function here degrades to "unavailable" and restore only sets window geometry.
# Moving uses SLSBridgedMoveWindowsToManagedSpaceOperation (macOS 26.4+). This approach
# was worked out by Cortado (https://github.com/cortado) in VDeskLayout (https://github.com/cortado/VDeskLayout,
# MIT License), building on spacemove by Lee Overy (https://github.com/leeovery/spacemove,
# MIT License). The operation is asynchronous and completes on the main run loop, so
# callers must not block it.

SPACE_MOVE_TIMEOUT = 1.5
_SPACE_TYPE_FULLSCREEN = 4


class _SkyLight:
    def __init__(self):
        self.ok = False
        self.can_move = False
        try:
            sl = ctypes.cdll.LoadLibrary(
                "/System/Library/PrivateFrameworks/SkyLight.framework/SkyLight")
            ax = ctypes.cdll.LoadLibrary(
                "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")
            cf = ctypes.cdll.LoadLibrary(
                "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
            sl.SLSMainConnectionID.restype = ctypes.c_int32
            sl.SLSMainConnectionID.argtypes = []
            sl.SLSCopyManagedDisplaySpaces.restype = ctypes.c_void_p
            sl.SLSCopyManagedDisplaySpaces.argtypes = [ctypes.c_int32]
            sl.SLSCopySpacesForWindows.restype = ctypes.c_void_p
            sl.SLSCopySpacesForWindows.argtypes = [ctypes.c_int32, ctypes.c_int32, ctypes.c_void_p]
            ax._AXUIElementGetWindow.restype = ctypes.c_int32
            ax._AXUIElementGetWindow.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
            cf.CFRelease.restype = None
            cf.CFRelease.argtypes = [ctypes.c_void_p]
            self.sl, self.ax, self.cf = sl, ax, cf
            self.cid = sl.SLSMainConnectionID()
            self.ok = True
        except (OSError, AttributeError) as e:
            log.warning("Spaces: SkyLight unavailable: %s", e)
            return
        try:
            cls = objc.lookUpClass("SLSBridgedMoveWindowsToManagedSpaceOperation")
            if (cls.instancesRespondToSelector_(b"initWithWindows:spaceID:")
                    and cls.instancesRespondToSelector_(b"performWithWMBridgeDelegate")):
                self.move_cls = cls
                self.can_move = True
        except objc.nosuchclass_error:
            pass
        log.info("Spaces: SkyLight loaded, bridged move %s",
                 "available" if self.can_move else "NOT available")

    def take_array(self, ptr):
        """Converts a +1 retained CFArray pointer to a Python list and releases it."""
        if not ptr:
            return []
        try:
            return list(objc.objc_object(c_void_p=ptr))
        finally:
            self.cf.CFRelease(ptr)


_skylight = None


def _sky():
    global _skylight
    if _skylight is None:
        _skylight = _SkyLight()
    return _skylight


def spaces_supported():
    sky = _sky()
    return sky.ok and sky.can_move


def _display_uuid(did):
    uuid = Quartz.CGDisplayCreateUUIDFromDisplayID(did)
    return Quartz.CFUUIDCreateString(None, uuid) if uuid else None


def get_desktops():
    """Returns (desktops, visible). Desktops are normal Spaces in Mission Control order:
    {"id", "display", "index" (1-based per display), "number" (global)}.
    visible maps display identifier -> the Space currently shown on it."""
    sky = _sky()
    if not sky.ok:
        return [], {}
    desktops, visible = [], {}
    number = 0
    for display in sky.take_array(sky.sl.SLSCopyManagedDisplaySpaces(sky.cid)):
        ident = str(display.get("Display Identifier", "?"))
        if ident == "Main":
            ident = _display_uuid(Quartz.CGMainDisplayID()) or ident
        current = display.get("Current Space") or {}
        if current.get("ManagedSpaceID") is not None:
            visible[ident] = int(current["ManagedSpaceID"])
        index = 0
        for space in display.get("Spaces") or []:
            sid = space.get("ManagedSpaceID")
            if sid is None or space.get("type") == _SPACE_TYPE_FULLSCREEN:
                continue
            index += 1
            number += 1
            desktops.append({"id": int(sid), "display": ident, "index": index, "number": number})
    return desktops, visible


def window_spaces(window_id):
    """Space IDs the window is on. Empty for minimized/hidden windows."""
    sky = _sky()
    if not sky.ok or not window_id:
        return []
    arr = AppKit.NSArray.arrayWithObject_(AppKit.NSNumber.numberWithUnsignedInt_(window_id))
    ptr = sky.sl.SLSCopySpacesForWindows(sky.cid, 0x7, objc.pyobjc_id(arr))
    return [int(s) for s in sky.take_array(ptr)]


def space_ref_for_window(window_id, desktops):
    """A reboot-stable reference to the single normal desktop the window is on, or None."""
    spaces = window_spaces(window_id)
    if len(spaces) != 1:
        return None
    for d in desktops:
        if d["id"] == spaces[0]:
            return {"display": d["display"], "index": d["index"], "number": d["number"]}
    return None


def resolve_space(ref, desktops):
    """Space ID for a saved reference: same display and index, else same global number."""
    if not ref:
        return None
    for d in desktops:
        if d["display"] == ref.get("display") and d["index"] == ref.get("index"):
            return d["id"]
    for d in desktops:
        if d["number"] == ref.get("number"):
            return d["id"]
    return None


def ax_window_id(element):
    sky = _sky()
    if not sky.ok:
        return None
    wid = ctypes.c_uint32(0)
    try:
        err = sky.ax._AXUIElementGetWindow(objc.pyobjc_id(element), ctypes.byref(wid))
    except Exception:
        return None
    return wid.value if err == 0 and wid.value else None


def move_window_to_space(window_id, space_id):
    """Moves a window to a Space and waits until the WindowServer confirms it.
    Must run off the main thread (the move completes on the main run loop)."""
    sky = _sky()
    if not sky.can_move:
        return False
    try:
        op = sky.move_cls.alloc().initWithWindows_spaceID_(
            [AppKit.NSNumber.numberWithUnsignedInt_(window_id)], space_id)
        if op is None:
            return False
        op.performWithWMBridgeDelegate()
    except Exception as e:
        log.debug("Space move failed for window %s: %s", window_id, e)
        return False
    deadline = time.time() + SPACE_MOVE_TIMEOUT
    while time.time() < deadline:
        if space_id in window_spaces(window_id):
            return True
        time.sleep(0.03)
    return space_id in window_spaces(window_id)


# ── Windows ──────────────────────────────────────────────────────

def get_all_windows():
    option = Quartz.kCGWindowListExcludeDesktopElements
    win_list = Quartz.CGWindowListCopyWindowInfo(option, Quartz.kCGNullWindowID)
    desktops, _ = get_desktops()
    windows = []
    seen = set()
    for w in win_list:
        if w.get("kCGWindowLayer", 99) != 0:
            continue
        owner = w.get("kCGWindowOwnerName", "")
        if not owner or owner in SKIP_APPS:
            continue
        bounds = w.get("kCGWindowBounds", {})
        width = int(bounds.get("Width", 0))
        height = int(bounds.get("Height", 0))
        if width < 200 or height < 200:
            continue
        if width == 500 and height == 500:
            continue
        x = int(bounds.get("X", 0))
        y = int(bounds.get("Y", 0))
        key = (owner, x, y, width, height)
        if key in seen:
            continue
        seen.add(key)
        window_id = int(w.get("kCGWindowNumber", 0))
        windows.append({
            "app": owner,
            "title": w.get("kCGWindowName", ""),
            "x": x, "y": y, "w": width, "h": height,
            "window_id": window_id,
            "space": space_ref_for_window(window_id, desktops),
        })
    return windows


def format_window_capture_summary(windows, max_lines=30):
    grouped = {}
    for win in windows:
        grouped.setdefault(win.get("app", "Unknown"), []).append(win)
    lines = [f"Total: {len(windows)} windows", ""]
    for app in sorted(grouped):
        app_wins = grouped[app]
        lines.append(f"{app}: {len(app_wins)}")
        for win in app_wins[:3]:
            title = (win.get("title") or "(untitled)").strip()
            if len(title) > 60:
                title = title[:57] + "..."
            space = win.get("space")
            desk = f" desktop {space['number']}" if space else ""
            lines.append(f"  - {title} [{win['x']},{win['y']} {win['w']}x{win['h']}]{desk}")
        if len(app_wins) > 3:
            lines.append(f"  - ... +{len(app_wins) - 3} more")
    if len(lines) > max_lines:
        lines = lines[:max_lines - 1] + ["... (truncated)"]
    return "\n".join(lines)


# ── Window restore ───────────────────────────────────────────────

_ax_available = None  # None = untested, True/False = cached result


def check_ax_permission():
    """Test if we have Accessibility permission."""
    global _ax_available
    try:
        _ax_available = bool(AXIsProcessTrusted())
        if _ax_available:
            log.info("Accessibility permission: GRANTED")
        else:
            log.warning("Accessibility permission: DENIED")
            log.warning("   Fix: System Settings > Privacy & Security > Accessibility > remove and re-add WindowLayout")
    except Exception as e:
        # Fall back to probe method
        _ax_available = _probe_ax_permission()
    _log_handler.flush()
    return _ax_available


AX_SETTINGS_URL = "x-apple.systempreferences:com.apple.preference.security?Privacy_Accessibility"


def show_ax_permission_alert():
    alert = AppKit.NSAlert.alloc().init()
    alert.setMessageText_("WindowLayout needs Accessibility access")
    alert.setInformativeText_(
        "Open System Settings → Privacy & Security → Accessibility.\n\n"
        "If WindowLayout is already in the list, select it and remove it (–), then add it "
        "again (+) from the Applications folder. After an update the old entry stops "
        "working, even if it is still switched on.\n\n"
        "Until then, WindowLayout can't move or resize windows."
    )
    alert.addButtonWithTitle_("Open Settings")
    alert.addButtonWithTitle_("Later")
    if _run_modal(alert) == AppKit.NSAlertFirstButtonReturn:
        AppKit.NSWorkspace.sharedWorkspace().openURL_(AppKit.NSURL.URLWithString_(AX_SETTINGS_URL))


def _probe_ax_permission():
    """Fallback: test AX permission by probing Finder."""
    for app in AppKit.NSWorkspace.sharedWorkspace().runningApplications():
        if app.bundleIdentifier() == "com.apple.finder":
            app_ref = AXUIElementCreateApplication(app.processIdentifier())
            err, _ = AXUIElementCopyAttributeValue(app_ref, "AXWindows", None)
            if err == -25211:
                log.warning("Accessibility permission: DENIED (probe)")
                log.warning("   Fix: System Settings > Privacy & Security > Accessibility > enable WindowLayout")
                return False
            else:
                log.info("Accessibility permission: GRANTED (probe)")
                return True
    log.info("Accessibility permission: assumed OK (Finder not found)")
    return True


def _find_running_app_pid(app_name):
    for app in AppKit.NSWorkspace.sharedWorkspace().runningApplications():
        if app.localizedName() == app_name:
            return app.processIdentifier()
    # Try alias if direct match fails
    alias = APP_NAME_ALIASES.get(app_name)
    if alias:
        for app in AppKit.NSWorkspace.sharedWorkspace().runningApplications():
            if app.localizedName() == alias:
                return app.processIdentifier()
    return None


def _restore_window_ax(pid, x, y, w, h, app_name="?", window_id=None):
    """Sets position/size via AX. Returns the CG window ID of the window that was set
    (or -1 if unknown), or None on failure. With window_id, only that window is used."""
    try:
        app_ref = AXUIElementCreateApplication(pid)
        err, windows = AXUIElementCopyAttributeValue(app_ref, "AXWindows", None)
        if err != 0:
            log.debug("AX no windows for %s (pid %s, err=%s)", app_name, pid, err)
            return None
        if not windows or len(windows) == 0:
            log.debug("AX empty window list for %s (pid %s)", app_name, pid)
            return None

        best_win = None
        if window_id:
            best_win = next((c for c in windows if ax_window_id(c) == window_id), None)
            if best_win is None:
                log.debug("AX window %s not found for %s", window_id, app_name)
                return None
        else:
            # Find the window that best matches the target size (w×h).
            # This avoids accidentally targeting notification popups or small dialogs.
            best_win = windows[0]
            best_score = float('inf')
            for candidate in windows:
                try:
                    cerr, csize_val = AXUIElementCopyAttributeValue(candidate, "AXSize", None)
                    if cerr == 0 and csize_val:
                        ok, csize = AXValueGetValue(csize_val, kAXValueTypeCGSize, None)
                        if ok:
                            score = abs(csize.width - w) + abs(csize.height - h)
                            if score < best_score:
                                best_score = score
                                best_win = candidate
                except Exception:
                    pass
        win = best_win
        used_id = window_id or ax_window_id(win) or -1
        pos_val = AXValueCreate(kAXValueTypeCGPoint, Quartz.CGPointMake(x, y))
        size_val = AXValueCreate(kAXValueTypeCGSize, Quartz.CGSizeMake(w, h))
        err1 = AXUIElementSetAttributeValue(win, "AXPosition", pos_val)
        err2 = AXUIElementSetAttributeValue(win, "AXSize", size_val)
        if err1 == 0 and err2 == 0:
            return used_id
        if err1 == 0 and err2 != 0:
            log.debug("AX pos OK but size failed for %s (size err=%s) — position-only restore", app_name, err2)
            return used_id  # partial success: at least position was set
        log.debug("AX set failed for %s: pos=%s size=%s", app_name, err1, err2)
        return None
    except Exception as e:
        log.debug("AX exception for %s (pid %s): %s", app_name, pid, e)
        return None


def _applescript_string(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _restore_window_applescript(app, x, y, w, h):
    app_str = _applescript_string(app)
    script = (
        'tell application "System Events"\n'
        f'  if exists process {app_str} then\n'
        f'    tell process {app_str}\n'
        f'      if (count of windows) > 0 then\n'
        f'        try\n'
        f'          set position of window 1 to {{{x}, {y}}}\n'
        f'          set size of window 1 to {{{w}, {h}}}\n'
        f'          return "ok"\n'
        f'        on error\n'
        f'          return "error"\n'
        f'        end try\n'
        f'      else\n'
        f'        return "notfound"\n'
        f'      end if\n'
        f'    end tell\n'
        f'  else\n'
        f'    return "notfound"\n'
        f'  end if\n'
        f'end tell'
    )
    log.debug("AS trying: %s", app)
    _log_handler.flush()
    proc = None
    try:
        proc = subprocess.Popen(
            ["osascript", "-e", script],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        stdout_bytes, stderr_bytes = proc.communicate(timeout=SUBPROCESS_TIMEOUT)
        stdout = stdout_bytes.decode("utf-8", errors="replace") if stdout_bytes else ""
        return stdout.strip().lower() == "ok"
    except subprocess.TimeoutExpired:
        log.warning("AppleScript timed out for %s — killing process", app)
        _log_handler.flush()
        if proc:
            proc.kill()
            proc.wait()
        return False
    except Exception as e:
        log.warning("AppleScript error for %s: %s", app, e)
        if proc:
            try:
                proc.kill()
                proc.wait()
            except Exception:
                pass
        return False


def _find_live_window(app, window_id, title, w, h, claimed):
    """Finds the current window for a saved entry: same window ID if it still exists,
    else the unclaimed window of the same app with the same title, closest size.
    Returns (window_id, pid) or None."""
    infos = Quartz.CGWindowListCopyWindowInfo(
        Quartz.kCGWindowListExcludeDesktopElements, Quartz.kCGNullWindowID) or []
    names = {app, APP_NAME_ALIASES.get(app)}
    candidates = []
    for info in infos:
        if info.get("kCGWindowLayer", 99) != 0 or info.get("kCGWindowOwnerName") not in names:
            continue
        wid = int(info.get("kCGWindowNumber", 0))
        bounds = info.get("kCGWindowBounds", {})
        cw, ch = int(bounds.get("Width", 0)), int(bounds.get("Height", 0))
        if wid in claimed or cw < 200 or ch < 200:
            continue
        pid = int(info.get("kCGWindowOwnerPID", 0))
        if wid == window_id:
            return wid, pid
        candidates.append((wid, pid, info.get("kCGWindowName") or "", cw, ch))
    if not candidates:
        return None

    def score(c):
        # Windows without a Space are hidden helpers (Electron, Teams) or minimized.
        return (0 if title and c[2] == title else 1,
                0 if window_spaces(c[0]) else 1,
                abs(c[3] - w) + abs(c[4] - h))

    best = min(candidates, key=score)
    return best[0], best[1]


def _restore_window_with_space(app, title, x, y, w, h, window_id, space, ctx):
    """Restores geometry and desktop for one window. Returns True/False, or None when
    the window can't be identified (the caller then falls back to the legacy restore)."""
    live = _find_live_window(app, window_id, title, w, h, ctx["claimed"])
    if live is None:
        return None
    wid, pid = live
    ctx["claimed"].add(wid)

    desktops, visible = ctx["desktops"], ctx["visible"]
    by_id = {d["id"]: d for d in desktops}
    target = resolve_space(space, desktops) if ctx["move_spaces"] else None
    current = window_spaces(wid)
    # Only windows on exactly one normal desktop are moved: never sticky, full-screen or minimized ones.
    movable = target is not None and len(current) == 1 and current[0] in by_id

    if movable and current[0] == target and target not in visible.values() and ctx["pass"] > 0:
        log.debug("Space OK: %s (window %s) already on desktop %s", app, wid, by_id[target]["number"])
        return True

    if movable and current[0] not in visible.values():
        # AX only sees windows on a visible desktop: bring it to the target display's visible desktop first.
        staging = visible.get(by_id[target]["display"]) or next(iter(visible.values()), None)
        if staging is None or not move_window_to_space(wid, staging):
            log.debug("Could not bring %s (window %s) to a visible desktop", app, wid)

    used = _restore_window_ax(pid, x, y, w, h, app_name=app, window_id=wid)
    if used is not None:
        log.debug("AX OK: %s (window %s) -> (%d,%d %dx%d)", app, wid, x, y, w, h)

    if movable and target not in window_spaces(wid):
        if move_window_to_space(wid, target):
            log.debug("Space OK: %s (window %s) -> desktop %s", app, wid, by_id[target]["number"])
        else:
            log.warning("Space move FAILED: %s (window %s) -> desktop %s", app, wid, by_id[target]["number"])
    _log_handler.flush()
    if used is None and not movable:
        return None
    return used is not None


def new_space_context(move_spaces, pass_index):
    desktops, visible = get_desktops()
    return {
        "desktops": desktops,
        "visible": visible,
        "claimed": set(),
        "move_spaces": move_spaces and spaces_supported(),
        "pass": pass_index,
    }


def restore_window(app, title, x, y, w, h, cancel_check=None, window_id=None, space=None, space_ctx=None):
    for attempt in range(RESTORE_RETRIES):
        if cancel_check and cancel_check():
            log.debug("Restore cancelled for %s", app)
            return False
        if window_id is not None and space_ctx is not None:
            result = _restore_window_with_space(app, title, x, y, w, h, window_id, space, space_ctx)
            if result is not None:
                return result

        pid = _find_running_app_pid(app)
        if pid:
            if _restore_window_ax(pid, x, y, w, h, app_name=app) is not None:
                log.debug("AX OK: %s -> (%d,%d %dx%d)", app, x, y, w, h)
                _log_handler.flush()
                return True

        if pid and _restore_window_applescript(app, x, y, w, h):
            log.debug("AS OK: %s -> (%d,%d %dx%d)", app, x, y, w, h)
            _log_handler.flush()
            return True

        if attempt < RESTORE_RETRIES - 1:
            time.sleep(RESTORE_RETRY_DELAY)

    log.warning("FAILED: %s (all %d attempts)", app, RESTORE_RETRIES)
    _log_handler.flush()
    return False


# ── Storage ──────────────────────────────────────────────────────

def load_layouts():
    if os.path.exists(SAVE_FILE):
        with open(SAVE_FILE, encoding="utf-8") as f:
            return json.load(f)
    return {}

def _atomic_json_write(path, data):
    dir_ = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(dir=dir_, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception:
        os.unlink(tmp)
        raise

def save_layouts(data):
    _atomic_json_write(SAVE_FILE, data)

def load_settings():
    if os.path.exists(SETTINGS_FILE):
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            return json.load(f)
    return {
        "auto_restore": True,
        "diagnostics": False,
        "open_closed_apps": False,
        "restore_spaces": True,
        "startup_restore_delay": DEFAULT_STARTUP_RESTORE_DELAY,
    }

def save_settings(data):
    _atomic_json_write(SETTINGS_FILE, data)


# ── Dialogs ──────────────────────────────────────────────────────

def _run_modal(alert, first_responder=None):
    # A menu bar (accessory) app is not active by default, so its dialogs would not
    # receive keyboard input until clicked.
    AppKit.NSApp.activateIgnoringOtherApps_(True)
    if first_responder is not None:
        alert.layout()
        alert.window().setInitialFirstResponder_(first_responder)
        alert.window().makeFirstResponder_(first_responder)
    return alert.runModal()

def show_alert(message, info=""):
    alert = AppKit.NSAlert.alloc().init()
    alert.setMessageText_(message)
    if info:
        alert.setInformativeText_(info)
    _run_modal(alert)


class _LayoutPicker(AppKit.NSObject):
    """Fills the name field when an existing layout is picked from the popup."""

    def initWithField_(self, field):
        self = objc.super(_LayoutPicker, self).init()
        if self is None:
            return None
        self.field = field
        return self

    @objc.IBAction
    def pick_(self, sender):
        if sender.indexOfSelectedItem() > 0:
            self.field.setStringValue_(sender.titleOfSelectedItem())
        self.field.window().makeFirstResponder_(self.field)


def show_layout_name_dialog(title, message, layout_names, default_text=""):
    alert = AppKit.NSAlert.alloc().init()
    alert.setMessageText_(title)
    alert.setInformativeText_(message)
    alert.addButtonWithTitle_("Save")
    alert.addButtonWithTitle_("Cancel")
    names = sorted(layout_names, key=str.casefold)
    width = 300
    container = AppKit.NSView.alloc().initWithFrame_(
        AppKit.NSMakeRect(0, 0, width, 58 if names else 24))
    field = AppKit.NSTextField.alloc().initWithFrame_(AppKit.NSMakeRect(0, 0, width, 24))
    field.setPlaceholderString_("New layout name")
    field.setStringValue_(default_text)
    container.addSubview_(field)
    picker = None
    if names:
        # A popup menu always shows full names, unlike the NSComboBox list.
        popup = AppKit.NSPopUpButton.alloc().initWithFrame_pullsDown_(
            AppKit.NSMakeRect(0, 32, width, 26), False)
        popup.addItemWithTitle_("Existing layouts…")
        for name in names:
            popup.menu().addItemWithTitle_action_keyEquivalent_(name, None, "")
        picker = _LayoutPicker.alloc().initWithField_(field)
        popup.setTarget_(picker)
        popup.setAction_("pick:")
        container.addSubview_(popup)
    alert.setAccessoryView_(container)
    result = _run_modal(alert, field)  # picker stays referenced until here (popup targets are weak)
    if result == AppKit.NSAlertFirstButtonReturn:
        return field.stringValue()
    return None

def show_confirm(title, message, confirm_title="Delete"):
    alert = AppKit.NSAlert.alloc().init()
    alert.setMessageText_(title)
    alert.setInformativeText_(message)
    alert.addButtonWithTitle_(confirm_title)
    alert.addButtonWithTitle_("Cancel")
    return _run_modal(alert) == AppKit.NSAlertFirstButtonReturn

def show_text_input_dialog(title, message, default_text):
    alert = AppKit.NSAlert.alloc().init()
    alert.setMessageText_(title)
    alert.setInformativeText_(message)
    alert.addButtonWithTitle_("Save")
    alert.addButtonWithTitle_("Cancel")
    field = AppKit.NSTextField.alloc().initWithFrame_(AppKit.NSMakeRect(0, 0, 120, 24))
    field.setStringValue_(default_text)
    alert.setAccessoryView_(field)
    if _run_modal(alert, field) == AppKit.NSAlertFirstButtonReturn:
        return field.stringValue()
    return None

def show_notification(title, subtitle, message):
    notification = AppKit.NSUserNotification.alloc().init()
    notification.setTitle_(title)
    notification.setSubtitle_(subtitle)
    notification.setInformativeText_(message)
    AppKit.NSUserNotificationCenter.defaultUserNotificationCenter().deliverNotification_(notification)

def _check_for_update(callback):
    def _run():
        try:
            url = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
            req = urllib.request.Request(url, headers={"User-Agent": f"WindowLayout/{APP_VERSION}"})
            with urllib.request.urlopen(req, timeout=10) as r:
                data = json.load(r)
            tag = data.get("tag_name", "").lstrip("v")
            def _ver(s):
                try:
                    return tuple(int(x) for x in s.split("."))
                except Exception:
                    return (0,)
            callback(tag if tag and _ver(tag) > _ver(APP_VERSION) else None, None)
        except Exception as e:
            log.warning("Update check failed: %s", e)
            _log_handler.flush()
            callback(None, str(e))
    threading.Thread(target=_run, daemon=True).start()

def copy_to_clipboard(text):
    pb = AppKit.NSPasteboard.generalPasteboard()
    pb.clearContents()
    pb.setString_forType_(text, AppKit.NSPasteboardTypeString)

def show_diagnostics_dialog(report_text):
    alert = AppKit.NSAlert.alloc().init()
    alert.setMessageText_("Saved windows (diagnostics)")
    alert.setInformativeText_(report_text)
    alert.addButtonWithTitle_("Copy to clipboard")
    alert.addButtonWithTitle_("Close")
    if _run_modal(alert) == AppKit.NSAlertFirstButtonReturn:
        copy_to_clipboard(report_text)
        show_notification("WindowLayout", "Diagnostics", "Report copied to clipboard")


# ── App delegate ─────────────────────────────────────────────────

class AppDelegate(AppKit.NSObject):

    def applicationDidFinishLaunching_(self, notification):
        log.info("=== WindowLayout started ===")
        _log_handler.flush()
        try:
            check_ax_permission()
            self.layouts = load_layouts()
            self.settings = load_settings()
            self._last_fingerprint = display_fingerprint()
            self._restore_generation = 0
            self._last_auto_restored_fp = None
            self._pending_update = None

            self.status_item = AppKit.NSStatusBar.systemStatusBar().statusItemWithLength_(
                AppKit.NSVariableStatusItemLength
            )
            btn = self.status_item.button()
            icon = AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_(
                "macwindow.on.rectangle", "WindowLayout"
            )
            if icon:
                btn.setImage_(icon)
            else:
                btn.setTitle_("WL")

            self.rebuild_menu()

            AppKit.NSNotificationCenter.defaultCenter().addObserver_selector_name_object_(
                self,
                objc.selector(self.displayConfigChanged_, signature=b"v@:@"),
                AppKit.NSApplicationDidChangeScreenParametersNotification,
                None,
            )

            self._schedule_startup_restore()
            self.performSelector_withObject_afterDelay_("checkForUpdates:", None, 5.0)
            if _ax_available is False:
                self.performSelector_withObject_afterDelay_("showAxPermissionAlert:", None, 1.0)
        except Exception as e:
            log.exception("INIT FAILED: %s", e)
            _log_handler.flush()

    def showAxPermissionAlert_(self, _ignored):
        show_ax_permission_alert()

    def _startup_restore_delay(self):
        try:
            delay = int(self.settings.get("startup_restore_delay", DEFAULT_STARTUP_RESTORE_DELAY))
        except (TypeError, ValueError):
            return DEFAULT_STARTUP_RESTORE_DELAY
        return max(0, min(delay, MAX_STARTUP_RESTORE_DELAY))

    def _schedule_startup_restore(self):
        AppKit.NSObject.cancelPreviousPerformRequestsWithTarget_selector_object_(
            self, "startupRestore:", None,
        )
        if self.settings.get("auto_restore", True):
            delay = self._startup_restore_delay()
            log.info("Scheduling startup restore in %d seconds", delay)
            self.performSelector_withObject_afterDelay_("startupRestore:", None, delay)
            _log_handler.flush()

    def startupRestore_(self, _ignored):
        fp = display_fingerprint()
        log.info("Startup restore check: fp=%s", fp)
        matching = [n for n, v in self.layouts.items() if v.get("display_fingerprint") == fp]
        if len(matching) == 1:
            log.info("Startup: restoring '%s'", matching[0])
            self._last_auto_restored_fp = fp
            self._do_restore(matching[0], notify=True)
        else:
            log.info("Startup: %d matches, skipping", len(matching))
        _log_handler.flush()

    def _refresh_icon(self):
        btn = self.status_item.button()
        icon = AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_(
            "macwindow.on.rectangle", "WindowLayout"
        )
        if icon:
            btn.setImage_(icon)
        else:
            btn.setTitle_("WL")
        btn.setToolTip_(
            f"WindowLayout v{APP_VERSION}" +
            (f" — oppdatering tilgjengelig: v{self._pending_update}" if self._pending_update else "")
        )

    def checkForUpdates_(self, _):
        self._start_update_check(manual=False)

    def _start_update_check(self, manual):
        log.info("Checking for updates (manual=%s)", manual)
        _log_handler.flush()

        def _completed(version, error):
            AppKit.NSOperationQueue.mainQueue().addOperationWithBlock_(
                lambda: self._on_update_check_completed(version, error, manual)
            )

        _check_for_update(_completed)

    def _on_update_check_completed(self, version, error, manual):
        if error:
            if manual:
                show_alert("Could not check for updates", error)
            return
        if version:
            self._on_update_found(version)
        elif manual:
            show_alert("No update available", f"WindowLayout v{APP_VERSION} is up to date.")

    def _on_update_found(self, version):
        self._pending_update = version
        self.rebuild_menu()
        n = AppKit.NSUserNotification.alloc().init()
        n.setTitle_("WindowLayout – oppdatering tilgjengelig")
        n.setInformativeText_(f"Versjon {version} er klar. Klikk på menyikonet for å oppdatere.")
        AppKit.NSUserNotificationCenter.defaultUserNotificationCenter().deliverNotification_(n)

    @objc.IBAction
    def updateNow_(self, sender):
        version = self._pending_update
        if not version:
            return
        alert = AppKit.NSAlert.alloc().init()
        alert.setMessageText_(f"Oppdater WindowLayout til v{version}?")
        alert.setInformativeText_(
            "Appen lastes ned og installeres automatisk. WindowLayout starter på nytt.\n\n"
            "Etter oppdateringen må du gi tilgang på nytt: Systeminnstillinger → Personvern og sikkerhet → "
            "Tilgjengelighet. Fjern WindowLayout fra listen (–) og legg den til igjen (+). "
            "Den gamle oppføringen slutter å virke når appen erstattes."
        )
        alert.addButtonWithTitle_("Oppdater nå")
        alert.addButtonWithTitle_("Senere")
        if _run_modal(alert) != AppKit.NSAlertFirstButtonReturn:
            return
        threading.Thread(target=lambda: self._do_update(version), daemon=True).start()

    def _do_update(self, version):
        ZIP_URL = f"https://github.com/{GITHUB_REPO}/releases/download/v{version}/WindowLayout.zip"
        dest = "/Applications/WindowLayout.app"

        def _notify(subtitle, msg=""):
            AppKit.NSOperationQueue.mainQueue().addOperationWithBlock_(
                lambda: show_notification("WindowLayout", subtitle, msg)
            )

        try:
            tmp = tempfile.mkdtemp(prefix="windowlayout_update_")
            zip_path = os.path.join(tmp, "WindowLayout.zip")

            _notify("Laster ned...", f"v{version}")
            urllib.request.urlretrieve(ZIP_URL, zip_path)

            _notify("Pakker ut...")
            extract_dir = os.path.join(tmp, "extracted")
            os.makedirs(extract_dir)
            subprocess.run(["ditto", "-xk", zip_path, extract_dir], check=True)

            _notify("Installerer...")
            new_app = os.path.join(extract_dir, "WindowLayout.app")
            subprocess.run(["rm", "-rf", dest], check=True)
            subprocess.run(["ditto", new_app, dest], check=True)
            subprocess.run(["xattr", "-cr", dest], check=True)

            _notify("Ferdig! Starter på nytt...")
            time.sleep(1.5)
            subprocess.Popen(["open", dest])
            os._exit(0)
        except Exception as e:
            log.exception("Auto-update failed: %s", e)
            _notify("Oppdatering feilet", str(e))

    def rebuild_menu(self):
        self.layouts = load_layouts()
        menu = AppKit.NSMenu.alloc().init()
        screens = get_display_config()
        fp = display_fingerprint(screens)
        desc = describe_displays(screens)

        if self._pending_update:
            upd = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                f"🆕  Oppdater til v{self._pending_update}...", "updateNow:", "")
            upd.setTarget_(self)
            upd.setImage_(AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_(
                "arrow.down.circle", None))
            menu.addItem_(upd)
            menu.addItem_(AppKit.NSMenuItem.separatorItem())

        check_updates = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "Check for updates...", "checkForUpdatesManually:", "",
        )
        check_updates.setTarget_(self)
        check_updates.setImage_(AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_(
            "arrow.clockwise", None,
        ))
        menu.addItem_(check_updates)
        menu.addItem_(AppKit.NSMenuItem.separatorItem())

        header = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(desc, None, "")
        header.setEnabled_(False)
        header.setImage_(AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_("display", None))
        menu.addItem_(header)
        menu.addItem_(AppKit.NSMenuItem.separatorItem())

        save_item = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("Save layout...", "saveLayout:", "")
        save_item.setTarget_(self)
        save_item.setImage_(AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_("square.and.arrow.down", None))
        menu.addItem_(save_item)
        menu.addItem_(AppKit.NSMenuItem.separatorItem())

        matching = [n for n, v in self.layouts.items() if v.get("display_fingerprint") == fp]
        other = [n for n in self.layouts if n not in matching]

        if matching:
            s = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("── Matching current displays ──", None, "")
            s.setEnabled_(False)
            menu.addItem_(s)
            for name in matching:
                count = len(self.layouts[name].get("windows", []))
                item = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                    f"{name}  ({count} windows)", "restoreLayout:", "")
                item.setTarget_(self)
                item.setRepresentedObject_(name)
                item.setImage_(AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_("arrow.counterclockwise", None))
                menu.addItem_(item)

        if other:
            s = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("── Other layouts ──", None, "")
            s.setEnabled_(False)
            menu.addItem_(s)
            for name in other:
                info = self.layouts[name]
                label = info.get("display_description", "")
                count = len(info.get("windows", []))
                item = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
                    f"{name}  ({label}, {count} windows)", "restoreLayout:", "")
                item.setTarget_(self)
                item.setRepresentedObject_(name)
                item.setImage_(AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_("arrow.counterclockwise", None))
                menu.addItem_(item)

        if self.layouts:
            menu.addItem_(AppKit.NSMenuItem.separatorItem())
            del_menu = AppKit.NSMenu.alloc().init()
            for name in self.layouts:
                d = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(name, "deleteLayout:", "")
                d.setTarget_(self)
                d.setRepresentedObject_(name)
                del_menu.addItem_(d)
            dp = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("Delete layout", None, "")
            dp.setImage_(AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_("trash", None))
            menu.addItem_(dp)
            menu.setSubmenu_forItem_(del_menu, dp)

        menu.addItem_(AppKit.NSMenuItem.separatorItem())
        ai = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("Auto-restore on startup", "toggleAutoRestore:", "")
        ai.setTarget_(self)
        ai.setState_(AppKit.NSControlStateValueOn if self.settings.get("auto_restore", True) else AppKit.NSControlStateValueOff)
        menu.addItem_(ai)

        delay = self._startup_restore_delay()
        startup_delay = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            f"Startup restore delay... ({delay} seconds)", "setStartupRestoreDelay:", "",
        )
        startup_delay.setTarget_(self)
        startup_delay.setImage_(AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_(
            "clock", None,
        ))
        menu.addItem_(startup_delay)

        open_closed = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "Open closed apps when restoring", "toggleOpenClosedApps:", "",
        )
        open_closed.setTarget_(self)
        open_closed.setState_(AppKit.NSControlStateValueOn if self.settings.get("open_closed_apps", False) else AppKit.NSControlStateValueOff)
        menu.addItem_(open_closed)

        supported = spaces_supported()
        spaces_item = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(
            "Restore desktops (Spaces)" if supported else "Restore desktops (Spaces) — not supported",
            "toggleRestoreSpaces:" if supported else None, "",
        )
        spaces_item.setTarget_(self)
        spaces_item.setEnabled_(supported)
        spaces_item.setState_(AppKit.NSControlStateValueOn if supported and self.settings.get("restore_spaces", True) else AppKit.NSControlStateValueOff)
        menu.addItem_(spaces_item)

        di = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("Diagnostics after save", "toggleDiagnostics:", "")
        di.setTarget_(self)
        di.setState_(AppKit.NSControlStateValueOn if self.settings.get("diagnostics", False) else AppKit.NSControlStateValueOff)
        menu.addItem_(di)

        menu.addItem_(AppKit.NSMenuItem.separatorItem())
        vi = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_(f"WindowLayout v{APP_VERSION}", None, "")
        vi.setEnabled_(False)
        vi.setImage_(AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_("info.circle", None))
        menu.addItem_(vi)

        qi = AppKit.NSMenuItem.alloc().initWithTitle_action_keyEquivalent_("Quit", "terminate:", "q")
        qi.setImage_(AppKit.NSImage.imageWithSystemSymbolName_accessibilityDescription_("xmark.circle", None))
        menu.addItem_(qi)

        self.menu = menu
        self.status_item.setMenu_(self.menu)
        self._refresh_icon()

    # ── Actions ──────────────────────────────────────────────────

    @objc.IBAction
    def saveLayout_(self, sender):
        try:
            screens = get_display_config()
            desc = describe_displays(screens)
            name = show_layout_name_dialog(
                "Save window layout",
                f"Display config: {desc}\nChoose an existing layout to update, or enter a new name:",
                self.layouts,
            )
            log.info("saveLayout_: dialog returned %r", name)
            _log_handler.flush()
            if name and name.strip():
                name = name.strip()
                if name in self.layouts and not show_confirm(
                    f'Update "{name}"?',
                    "The saved windows in this layout will be replaced.",
                    "Update",
                ):
                    return
                windows = get_all_windows()
                log.info("saveLayout_: got %d windows, saving as %r", len(windows), name)
                _log_handler.flush()
                self.layouts[name] = {
                    "windows": windows,
                    "display_fingerprint": display_fingerprint(screens),
                    "display_description": desc,
                    "display_config": screens,
                }
                save_layouts(self.layouts)
                log.info("saveLayout_: saved OK")
                _log_handler.flush()
                self.rebuild_menu()
                show_alert(f'Layout "{name}" saved', f"{len(windows)} windows · {desc}")
                if self.settings.get("diagnostics", False):
                    show_diagnostics_dialog(format_window_capture_summary(windows))
        except Exception as e:
            log.exception("saveLayout_ FAILED: %s", e)
            _log_handler.flush()
            show_alert("Save failed", str(e))

    def _do_restore(self, name, notify=False):
        info = self.layouts.get(name, {})
        layout = info.get("windows", info if isinstance(info, list) else [])
        open_closed_apps = self.settings.get("open_closed_apps", False)
        restore_spaces = self.settings.get("restore_spaces", True)
        self._restore_generation += 1
        gen = self._restore_generation
        log.info("_do_restore '%s': %d windows, notify=%s, open_closed_apps=%s, restore_spaces=%s, gen=%d",
                 name, len(layout), notify, open_closed_apps, restore_spaces, gen)
        _log_handler.flush()

        def _cancelled():
            return self._restore_generation != gen

        def _work():
            if _cancelled():
                log.info("Restore '%s' cancelled before start (gen %d)", name, gen)
                _log_handler.flush()
                return
            if open_closed_apps:
                apps_seen = set()
                for win in layout:
                    app = win["app"]
                    if app not in apps_seen:
                        try:
                            # -g: launching or reopening an app must not activate it, or macOS
                            # switches to the desktop where that app's windows are.
                            result = subprocess.run(
                                ["open", "-g", "-a", app], capture_output=True, timeout=SUBPROCESS_TIMEOUT,
                            )
                            if result.returncode != 0:
                                log.warning("Could not open %s: %s", app, result.stderr.decode("utf-8", errors="replace"))
                        except subprocess.TimeoutExpired:
                            log.warning("Timed out opening %s", app)
                        apps_seen.add(app)
                time.sleep(2.0)
            for p in range(RESTORE_PASSES):
                if _cancelled():
                    log.info("Restore '%s' cancelled at pass %d (gen %d)", name, p + 1, gen)
                    _log_handler.flush()
                    return
                log.debug("Restore pass %d/%d for '%s'", p + 1, RESTORE_PASSES, name)
                _log_handler.flush()
                space_ctx = new_space_context(restore_spaces, p)
                for win in layout:
                    restore_window(win["app"], win["title"], win["x"], win["y"], win["w"], win["h"],
                                   cancel_check=_cancelled, window_id=win.get("window_id"),
                                   space=win.get("space"), space_ctx=space_ctx)
                if p < RESTORE_PASSES - 1:
                    time.sleep(RESTORE_PASS_DELAY)
            log.info("_do_restore '%s' completed (gen %d)", name, gen)
            _log_handler.flush()
            msg = f'Layout "{name}" restored ({len(layout)} windows).'
            if notify:
                AppKit.NSOperationQueue.mainQueue().addOperationWithBlock_(
                    lambda: show_notification("WindowLayout", "Auto-restored", msg)
                )
            else:
                AppKit.NSOperationQueue.mainQueue().addOperationWithBlock_(lambda: show_alert(msg))

        # Always off the main thread: moving windows between Spaces completes on the main run loop.
        threading.Thread(target=_work, daemon=True).start()

    @objc.IBAction
    def restoreLayout_(self, sender):
        self._do_restore(sender.representedObject())

    @objc.IBAction
    def deleteLayout_(self, sender):
        name = sender.representedObject()
        if show_confirm(f'Delete "{name}"?', "This cannot be undone."):
            self.layouts.pop(name, None)
            save_layouts(self.layouts)
            self.rebuild_menu()

    @objc.IBAction
    def toggleAutoRestore_(self, sender):
        self.settings["auto_restore"] = not self.settings.get("auto_restore", True)
        save_settings(self.settings)
        self._schedule_startup_restore()
        self.rebuild_menu()

    @objc.IBAction
    def setStartupRestoreDelay_(self, sender):
        delay = self._startup_restore_delay()
        value = show_text_input_dialog(
            "Startup restore delay",
            f"Enter a delay from 0 to {MAX_STARTUP_RESTORE_DELAY} seconds.",
            str(delay),
        )
        if value is None:
            return
        try:
            delay = int(value.strip())
        except ValueError:
            show_alert("Invalid delay", "Enter a whole number of seconds.")
            return
        if not 0 <= delay <= MAX_STARTUP_RESTORE_DELAY:
            show_alert("Invalid delay", f"Enter a value from 0 to {MAX_STARTUP_RESTORE_DELAY} seconds.")
            return
        self.settings["startup_restore_delay"] = delay
        save_settings(self.settings)
        self._schedule_startup_restore()
        self.rebuild_menu()

    @objc.IBAction
    def toggleOpenClosedApps_(self, sender):
        self.settings["open_closed_apps"] = not self.settings.get("open_closed_apps", False)
        save_settings(self.settings)
        self.rebuild_menu()

    @objc.IBAction
    def toggleRestoreSpaces_(self, sender):
        self.settings["restore_spaces"] = not self.settings.get("restore_spaces", True)
        save_settings(self.settings)
        self.rebuild_menu()

    @objc.IBAction
    def checkForUpdatesManually_(self, sender):
        self._start_update_check(manual=True)

    @objc.IBAction
    def toggleDiagnostics_(self, sender):
        self.settings["diagnostics"] = not self.settings.get("diagnostics", False)
        save_settings(self.settings)
        self.rebuild_menu()

    # ── Display change (using performSelector for reliable delayed dispatch) ──

    def displayConfigChanged_(self, notification):
        log.info("Display config changed")
        _log_handler.flush()
        # Cancel any pending delayed restore, reschedule with fresh delay
        AppKit.NSObject.cancelPreviousPerformRequestsWithTarget_selector_object_(
            self, "delayedDisplayRestore:", None,
        )
        self.performSelector_withObject_afterDelay_(
            "delayedDisplayRestore:", None, DISPLAY_SETTLE_DELAY,
        )

    def delayedDisplayRestore_(self, _ignored):
        fp = display_fingerprint()
        log.info("Display settled: fp=%s, last=%s", fp, self._last_fingerprint)
        _log_handler.flush()
        if fp != self._last_fingerprint:
            self._last_fingerprint = fp
            self.rebuild_menu()

        if not self.settings.get("auto_restore", True):
            log.info("Auto-restore disabled")
            _log_handler.flush()
            return

        matching = [n for n, v in self.layouts.items() if v.get("display_fingerprint") == fp]
        log.info("Matching layouts: %s", matching)
        _log_handler.flush()

        if len(matching) == 1:
            if fp == self._last_auto_restored_fp:
                log.info("Skipping auto-restore for '%s' – already restored to this display config", matching[0])
                _log_handler.flush()
                return
            log.info("Auto-restoring '%s'", matching[0])
            _log_handler.flush()
            self._last_auto_restored_fp = fp
            self._do_restore(matching[0], notify=True)
        else:
            log.info("No unique match (%d), skipping", len(matching))
            _log_handler.flush()


# ── Main ─────────────────────────────────────────────────────────

def main():
    app = AppKit.NSApplication.sharedApplication()
    app.setActivationPolicy_(AppKit.NSApplicationActivationPolicyAccessory)
    delegate = AppDelegate.alloc().init()
    app.setDelegate_(delegate)
    app.run()

if __name__ == "__main__":
    main()
