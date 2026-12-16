"""Which monitor a point is on, so popups open on the same screen as the widget.

Tk only reports the primary screen's size (winfo_screenwidth/height). On a multi-monitor desktop a
window on another monitor has coordinates outside that box (negative when the monitor is left of or
above the primary one), so clamping a popup to it throws the popup onto the wrong screen.

- Windows: the real work area of the monitor under the point (MonitorFromPoint + GetMonitorInfo).
- Elsewhere: X11 reports the whole virtual desktop as one screen, so the primary box is already right
  there. On macOS a point outside the primary box is assumed to be on a monitor of the same size,
  tiled next to it, which keeps popups on the widget's monitor even if the guess is a little off.
"""
from __future__ import annotations

from typing import Optional

from .core import IS_WIN

Rect = tuple[int, int, int, int]  # left, top, right, bottom


def _win_monitor(x: int, y: int, nearest: bool = True) -> Optional[Rect]:
    """Work area (screen minus taskbar) of the monitor containing (x, y). None off every monitor
    unless nearest=True, or if the call fails."""
    try:
        import ctypes
        from ctypes import wintypes

        class MONITORINFO(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                        ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

        user32 = ctypes.WinDLL("user32")  # own instance: argtypes here don't leak into tray.py's calls
        user32.MonitorFromPoint.restype = wintypes.HMONITOR
        user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
        user32.GetMonitorInfoW.restype = wintypes.BOOL
        user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MONITORINFO)]
        hmon = user32.MonitorFromPoint(wintypes.POINT(int(x), int(y)), 2 if nearest else 0)  # 2 = NEAREST
        if not hmon:
            return None
        mi = MONITORINFO()
        mi.cbSize = ctypes.sizeof(MONITORINFO)
        if not user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
            return None
        r = mi.rcWork
        return (r.left, r.top, r.right, r.bottom)
    except Exception:  # noqa: BLE001 - never let screen geometry break the UI
        return None


def guess(screen_w: int, screen_h: int, x: int, y: int) -> Rect:
    """The primary screen if (x, y) is on it; otherwise a same-sized monitor tiled next to it."""
    sw, sh = max(1, int(screen_w)), max(1, int(screen_h))
    left, top = (int(x) // sw) * sw, (int(y) // sh) * sh
    return (left, top, left + sw, top + sh)


def work_area(tkwidget, x: int, y: int) -> Rect:
    """Bounds of the monitor that (x, y) is on, in Tk's screen coordinates."""
    if IS_WIN:
        r = _win_monitor(x, y)
        if r and r[2] > r[0] and r[3] > r[1]:
            return r
    return guess(tkwidget.winfo_screenwidth(), tkwidget.winfo_screenheight(), x, y)


def on_screen(tkwidget, x: int, y: int) -> bool:
    """Whether a saved window position is still on a connected monitor."""
    if IS_WIN:
        r = _win_monitor(x, y, nearest=False)
        if r is not None:
            return True
    sw, sh = tkwidget.winfo_screenwidth(), tkwidget.winfo_screenheight()
    return 0 <= x < sw - 40 and 0 <= y < sh - 40


def fit(area: Rect, x: int, y: int, w: int, h: int, margin: int = 8) -> tuple[int, int]:
    """Move a w×h window at (x, y) the least amount needed to sit inside area."""
    left, top, right, bottom = area
    x = max(left + margin, min(int(x), right - w - margin))
    y = max(top + margin, min(int(y), bottom - h - margin))
    return x, y


def near_pointer(area: Rect, x: int, y: int, w: int, h: int, gap: int = 16) -> tuple[int, int]:
    """Where a w×h popup goes for a pointer at (x, y): to its right, or to its left if that runs off
    the monitor; just below it, moved up if that runs off the bottom."""
    left, _top, right, _bottom = area
    px = x + gap if x + gap + w <= right - 4 or x - gap - w < left else x - gap - w
    return fit(area, px, y + 12, w, h, margin=4)


def beside(area: Rect, wx: int, wy: int, ww: int, w: int, h: int, gap: int = 12) -> tuple[int, int]:
    """Where a w×h window goes next to a window at (wx, wy) that is ww wide: to its left if it fits on
    the same monitor, else to its right, top-aligned with it."""
    left, _top, right, _bottom = area
    x = wx - w - gap
    if x < left and wx + ww + gap + w <= right:
        x = wx + ww + gap
    return fit(area, x, wy, w, h)
