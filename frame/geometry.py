"""Where the frame's window goes (p7 §14.2): saved per monitor set, restored clamped to what is attached now.

ONE unit: physical pixels in screen coordinates. pywebview's move() takes physical pixels and its resize() logical
ones (the §14.2 probe put 800x500 down as 1200x750 on the 144-DPI monitor), so neither is used to restore. The rect
logic is pure and tested without a window; the Win32 layer under it reads and writes WINDOWPLACEMENT and converts
its workspace coordinates to screen coordinates, so what is saved is what GetWindowRect reports."""
import ctypes
import ctypes.wintypes as W
import json
import os
import pathlib

MIN_W, MIN_H = 480, 320     # a corrupt or absurd saved size still comes back as a usable window


# ---- pure ---------------------------------------------------------------------------------------------------------
def key_of(monitors):
    """A monitor set's key: every attached monitor's device and rect, sorted. The same desk gives the same key."""
    return "|".join(sorted(f"{m['device']}@{','.join(map(str, m['rect']))}" for m in monitors))


def _overlap(a, b):
    return max(min(a[2], b[2]) - max(a[0], b[0]), 0) * max(min(a[3], b[3]) - max(a[1], b[1]), 0)


def _distance2(rect, area):
    cx, cy = (rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2
    dx = max(area[0] - cx, 0, cx - area[2])
    dy = max(area[1] - cy, 0, cy - area[3])
    return dx * dx + dy * dy


def clamp(rect, works):
    """rect moved, and shrunk only if it must be, to lie wholly inside ONE work area: the one it overlaps most, else
    the one nearest its centre. A window left on an unplugged monitor comes back on one that is there."""
    area = max(works, key=lambda a: _overlap(rect, a))
    if not _overlap(rect, area):
        area = min(works, key=lambda a: _distance2(rect, a))
    aw, ah = area[2] - area[0], area[3] - area[1]
    w = min(max(rect[2] - rect[0], MIN_W), aw)
    h = min(max(rect[3] - rect[1], MIN_H), ah)
    left = min(max(rect[0], area[0]), area[2] - w)
    top = min(max(rect[1], area[1]), area[3] - h)
    return (left, top, left + w, top + h)


def default_rect(monitors):
    """First launch: 70% of the primary monitor's work area, centred."""
    work = next((m for m in monitors if m["primary"]), monitors[0])["work"]
    w, h = (work[2] - work[0]) * 7 // 10, (work[3] - work[1]) * 7 // 10
    left, top = work[0] + (work[2] - work[0] - w) // 2, work[1] + (work[3] - work[1] - h) // 2
    return (left, top, left + w, top + h)


def choose(saved, monitors):
    """What to restore, as (rect, maximized): this monitor set's own entry, else the last one saved on any set, else
    the default. Always clamped to the work areas attached now."""
    entry = saved.get("sets", {}).get(key_of(monitors)) or saved.get("last")
    rect, maximized = (tuple(entry["rect"]), bool(entry.get("maximized"))) if entry else (default_rect(monitors), False)
    return clamp(rect, [tuple(m["work"]) for m in monitors]), maximized


def remember(saved, monitors, rect, maximized):
    entry = {"rect": list(rect), "maximized": bool(maximized)}
    saved.setdefault("sets", {})[key_of(monitors)] = entry
    saved["last"] = entry
    return saved


# ---- the file -------------------------------------------------------------------------------------------------------
def load(path):
    """The saved geometry, or {} when there is none. A file that will not parse is renamed aside, not silently
    overwritten, so the next save does not destroy the evidence of what broke it."""
    path = pathlib.Path(path)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except ValueError:
        path.replace(path.with_suffix(".corrupt.json"))
        return {}


def save(path, saved):
    path = pathlib.Path(path)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(saved, indent=2), encoding="utf-8")
    os.replace(tmp, path)


# ---- Win32 --------------------------------------------------------------------------------------------------------
u32 = ctypes.windll.user32
u32.MonitorFromWindow.restype = W.HMONITOR


class _MONITORINFOEXW(ctypes.Structure):
    _fields_ = [("cbSize", W.DWORD), ("rcMonitor", W.RECT), ("rcWork", W.RECT),
                ("dwFlags", W.DWORD), ("szDevice", W.WCHAR * 32)]


class _WINDOWPLACEMENT(ctypes.Structure):
    _fields_ = [("length", W.UINT), ("flags", W.UINT), ("showCmd", W.UINT), ("ptMinPosition", W.POINT),
                ("ptMaxPosition", W.POINT), ("rcNormalPosition", W.RECT)]


_R = lambda r: (r.left, r.top, r.right, r.bottom)
SW_HIDE, SW_SHOWMAXIMIZED = 0, 3


def monitors():
    """Every attached monitor: device name, rect and work area, physical pixels. The process must already be
    per-monitor-v2 DPI aware (frame/__main__.py sets it first), or these are scaled and wrong."""
    out = []

    @ctypes.WINFUNCTYPE(W.BOOL, W.HMONITOR, W.HDC, ctypes.POINTER(W.RECT), W.LPARAM)
    def each(hmon, _hdc, _rc, _lp):
        mi = _MONITORINFOEXW()
        mi.cbSize = ctypes.sizeof(mi)
        u32.GetMonitorInfoW(hmon, ctypes.byref(mi))
        out.append({"device": mi.szDevice, "rect": _R(mi.rcMonitor), "work": _R(mi.rcWork),
                    "primary": bool(mi.dwFlags & 1)})
        return True
    u32.EnumDisplayMonitors(None, None, each, 0)
    return out


def _workspace_offset(mons):
    """WINDOWPLACEMENT is in workspace coordinates, which are offset from screen coordinates by the primary
    monitor's taskbar when it sits on the top or left edge."""
    p = next(m for m in mons if m["primary"])
    return p["work"][0] - p["rect"][0], p["work"][1] - p["rect"][1]


def read(hwnd, mons):
    """(normal rect in screen coordinates, maximized). The normal rect, not the maximized one, so a maximized window
    comes back maximized over the right size underneath."""
    wp = _WINDOWPLACEMENT()
    wp.length = ctypes.sizeof(wp)
    u32.GetWindowPlacement(W.HWND(hwnd), ctypes.byref(wp))
    dx, dy = _workspace_offset(mons)
    r = _R(wp.rcNormalPosition)
    return (r[0] + dx, r[1] + dy, r[2] + dx, r[3] + dy), wp.showCmd == SW_SHOWMAXIMIZED


def place_hidden(hwnd, rect, mons):
    """Sets the normal rect of a window that is not shown yet, without showing it: the caller shows it through
    pywebview so the form's own idea of its visibility stays true."""
    dx, dy = _workspace_offset(mons)
    wp = _WINDOWPLACEMENT()
    wp.length = ctypes.sizeof(wp)
    u32.GetWindowPlacement(W.HWND(hwnd), ctypes.byref(wp))
    wp.showCmd = SW_HIDE
    wp.rcNormalPosition = W.RECT(rect[0] - dx, rect[1] - dy, rect[2] - dx, rect[3] - dy)
    return bool(u32.SetWindowPlacement(W.HWND(hwnd), ctypes.byref(wp)))


def move_shown(hwnd, rect):
    """Moves a shown, non-maximized window without activating it or changing its z-order."""
    SWP_NOZORDER, SWP_NOACTIVATE = 0x0004, 0x0010
    return bool(u32.SetWindowPos(W.HWND(hwnd), None, rect[0], rect[1], rect[2] - rect[0], rect[3] - rect[1],
                                 SWP_NOZORDER | SWP_NOACTIVATE))


def window_rect(hwnd):
    rc = W.RECT()
    u32.GetWindowRect(W.HWND(hwnd), ctypes.byref(rc))
    return _R(rc)
