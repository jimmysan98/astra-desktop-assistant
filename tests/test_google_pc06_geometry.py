"""Order #6 geometry regression tests (in-memory monitors only, no native Win32 calls)."""
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from astra_assistant.app import overlay


def _assign(rect, values):
    rect.left, rect.top, rect.right, rect.bottom = values
    return True


def _cursor(ptr, x, y):
    ptr._obj.x, ptr._obj.y = x, y
    return True


def _make_surface(monkeypatch, *, monitor=(0, 0, 1920, 1080), taskbar=48, dpi=96, foreground=0):
    state = {"monitor": monitor, "taskbar": taskbar, "dpi": dpi}
    user = Mock()
    user.GetForegroundWindow.return_value = foreground
    user.IsIconic.return_value = False
    user.GetDpiForWindow.side_effect = lambda _hwnd: state["dpi"]
    user.MonitorFromWindow.return_value = 1
    user.MonitorFromPoint.return_value = 1

    def monitor_info(_mon, ptr):
        l, t, r, b = state["monitor"]
        _assign(ptr._obj.monitor, (l, t, r, b))
        return _assign(ptr._obj.work, (l, t, r, b - state["taskbar"]))

    user.GetMonitorInfoW.side_effect = monitor_info
    monkeypatch.setattr(overlay, "user", user)
    monkeypatch.setattr(overlay, "WINDOWS", False)
    surface = overlay.DesktopOverlay(SimpleNamespace())
    surface.hwnd = 5
    surface.thread = SimpleNamespace(is_alive=lambda: True)
    return surface, user, state


def test_scale_cycles_restore_exact_free_origin_near_edges(monkeypatch):
    surface, _user, _state = _make_surface(monkeypatch, monitor=(0, 0, 1920, 1080), taskbar=48, dpi=96)
    surface._free_origin = (1480, 420)
    origins = []
    for scale in (100, 120, 100, 120, 100):
        surface.set_scale(scale)
        surface._update()
        origins.append(surface._figure_origin)
    assert origins == [(1480, 420), (1416, 312), (1480, 420), (1416, 312), (1480, 420)], origins
    assert surface._free_origin == (1480, 420)

    # Top-left clamping should also preserve the user's preferred origin.
    surface._free_origin = (1490, 56)
    surface.set_scale(100)
    surface._update()
    assert surface._figure_origin == (1490, 56)
    surface.set_scale(120)
    surface._update()
    assert surface._figure_origin == (1416, 56)
    surface.set_scale(100)
    surface._update()
    assert surface._figure_origin == (1490, 56)


def test_explicit_drag_updates_saved_origin_and_survives_scale_cycle(monkeypatch):
    surface, user, _state = _make_surface(monkeypatch, monitor=(0, 0, 1920, 1080), taskbar=48, dpi=96)
    surface._free_origin = (1480, 420)
    surface.set_scale(100)
    surface._update()
    assert surface._figure_origin == (1480, 420)

    user.GetCursorPos.side_effect = lambda ptr: _cursor(ptr, 700, 500)
    assert surface.move_to_cursor(0.5, 0.5)
    surface._update()
    dragged = surface._figure_origin
    assert dragged == (490, 200)
    assert surface._free_origin == dragged

    surface.set_scale(120)
    surface._update()
    surface.set_scale(100)
    surface._update()
    assert surface._figure_origin == dragged
    assert surface._free_origin == dragged


def test_free_to_docked_to_free_preserves_original_origin_during_temp_clamp(monkeypatch):
    surface, _user, _state = _make_surface(monkeypatch, monitor=(0, 0, 1920, 1080), taskbar=48, dpi=96)
    surface._free_origin = (1480, 420)
    surface.set_scale(100)
    surface._update()
    surface.set_scale(120)
    surface._update()
    assert surface._figure_origin == (1416, 312)

    surface.place("taskbar_sit")
    surface._update()
    surface.place("walk")
    surface._update()
    surface.place("free")
    surface.set_scale(100)
    surface._update()
    assert surface._figure_origin == (1480, 420)
    assert surface._free_origin == (1480, 420)


def test_negative_monitor_coords_and_dpi_96_144_96_round_trip(monkeypatch):
    surface, _user, state = _make_surface(monkeypatch, monitor=(-1920, -120, 0, 960), taskbar=48, dpi=96)
    surface._free_origin = (-440, -60)  # Between 96 DPI headroom (-64) and 144 DPI headroom (-36)
    seq = []
    for dpi in (96, 144, 96):
        state["dpi"] = dpi
        surface.set_scale(100)
        surface._update()
        host = surface._applied
        l, t, r, b = state["monitor"]
        assert l <= host[0] and host[0] + host[2] <= r
        assert t <= host[1] and host[1] + host[3] <= b
        fx, fy, fw, fh = surface.viewport
        assert 0 <= fx and fx + fw <= 1.000001
        assert 0 <= fy and fy + fh <= 1.000001
        assert fy * host[3] >= round(56 * dpi / 96) - 0.01
        seq.append(surface._figure_origin)
    assert seq[0] == (-440, -60)
    assert seq[2] == (-440, -60), f"Origin drifted after 96->144->96 DPI: {seq}"
    assert seq[1][1] == -120 + round(56 * 144 / 96)  # Clamped only while DPI=144


def test_short_work_area_800x260_dpi_144_keeps_host_inside_and_wide_enough(monkeypatch):
    # Monitor 800x260 (work area 800x212 with 48 px taskbar) and 800x308 (work area 800x260) at 144 DPI.
    for mon_h in (260, 308):
        work_h = mon_h - 48
        surface, _user, _state = _make_surface(monkeypatch, monitor=(0, 0, 800, mon_h), taskbar=48, dpi=144)
        for scale in (35, 75, 100, 120):
            surface.set_scale(scale)
            for anchor in ("free", "taskbar", "walk", "taskbar_sit", "taskbar_lie"):
                surface.place(anchor)
                surface._update()
                x, y, w, h = surface._applied
                assert 0 <= x and x + w <= 800, f"X out of bounds: {mon_h} {scale} {anchor} {surface._applied}"
                assert 0 <= y and y + h <= mon_h, f"Y out of bounds: {mon_h} {scale} {anchor} {surface._applied}"
                fx, fy, fw, fh = surface.viewport
                assert 0 <= fx and fx + fw <= 1.000001
                assert 0 <= fy and fy + fh <= 1.000001
                headroom = min(round(56 * 144 / 96), work_h // 3)
                assert fy * h >= headroom - 0.01, f"Headroom lost: {mon_h} {scale} {anchor} fy*h={fy*h} < {headroom}"
                # Full PC bar (232 CSS px + 16 px margins = 248 CSS px) at 144 DPI needs 372 px host width.
                assert w * 96 / 144 >= 248 - 0.01, f"Host too narrow for full PC bar: {mon_h} {scale} {anchor} w={w} ({w*96/144:.1f} CSS px)"
                if anchor == "taskbar_sit":
                    assert abs((y + fy * h) + round(fh * h * overlay.SEAT_RATIO) + surface.seat_lift * fh * h - work_h) <= 1.5
                elif anchor == "taskbar_lie":
                    assert abs((y + fy * h) + round(fh * h * overlay.LYING_RATIO) - work_h) <= 1.5


def test_control_viewport_clamps_tall_figure_within_monitor_bounds():
    bounds = (0, 0, 800, 260)
    # Figure height equals entire monitor height; host must never spill past bounds.
    host, vp = overlay.control_viewport((100, 0, 180, 260), (420, 260), bounds, 84)
    assert host[0] >= 0 and host[0] + host[2] <= 800
    assert host[1] >= 0 and host[1] + host[3] <= 260, host
    fx, fy, fw, fh = vp
    assert 0 <= fx and fx + fw <= 1.000001
    assert 0 <= fy and fy + fh <= 1.000001


def test_dpi_change_before_window_move_does_not_jump_origin(monkeypatch):
    # First update at 96 DPI, then monitor reports 144 DPI (simulating WM_DPICHANGED / new monitor DPI),
    # then back to 96 DPI: free_origin remains unchanged and host stays inside monitor.
    surface, _user, state = _make_surface(monkeypatch, monitor=(0, 0, 1920, 1080), taskbar=48, dpi=96)
    surface._free_origin = (600, 300)
    surface.set_scale(100)
    surface._update()
    assert surface._figure_origin == (600, 300)
    state["dpi"] = 144
    surface._applied = None
    surface._update()
    assert surface._figure_origin == (600, 300)
    state["dpi"] = 96
    surface._applied = None
    surface._update()
    assert surface._figure_origin == (600, 300)
