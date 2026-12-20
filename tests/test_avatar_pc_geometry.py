"""Test the real overlay placement with an in-memory monitor and no native calls."""
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from astra_assistant.app import overlay


@pytest.mark.parametrize("dpi,scale", [(96, 35), (120, 75), (144, 120)])
def test_drag_preserves_anchor_with_reserved_controls_on_short_secondary_monitor(monkeypatch, dpi, scale):
    user = Mock()
    user.GetForegroundWindow.return_value = 0
    user.GetDpiForWindow.return_value = dpi
    user.GetCursorPos.side_effect = lambda ptr: _cursor(ptr, -630, 360)

    def get_monitor(_, ptr):
        for rect in (ptr._obj.monitor, ptr._obj.work):
            rect.left, rect.top, rect.right, rect.bottom = -1280, 0, 0, 640
        return True

    user.GetMonitorInfoW.side_effect = get_monitor
    monkeypatch.setattr(overlay, "user", user)
    surface = overlay.DesktopOverlay(SimpleNamespace())
    surface.hwnd = 5
    surface.thread = SimpleNamespace(is_alive=lambda: True)
    surface.restore("free", scale)
    assert surface.move_to_cursor(.5, .5)
    surface._update()
    host = user.SetWindowPos.call_args.args[2:6]
    x, y, width, height = host
    dx, dy, dw, dh = surface.viewport
    assert x >= -1280 and x + width <= 0 and y >= 0 and y + height <= 640
    assert dy * height >= round(56 * dpi / 96) - .01
    assert abs(x + (dx + dw / 2) * width + 630) <= 1
    assert abs(y + (dy + dh / 2) * height - 360) <= 3
    for _ in range(4):
        surface.set_scale(scale)
        surface._update()
        assert user.SetWindowPos.call_args.args[2:6] == host
    surface.place("walk")
    surface._update()
    _, dy, _, dh = surface.viewport
    assert dy + dh <= 1.000001


def _cursor(ptr, x, y):
    ptr._obj.x, ptr._obj.y = x, y
    return True


@pytest.mark.parametrize("dpi", [96, 120, 144])
@pytest.mark.parametrize("scale", [35, 75, 100, 120])
def test_control_strip_stays_on_monitor_when_changing_pose_and_returning(monkeypatch, dpi, scale):
    # The user moves the overlay onto a monitor left of and higher than primary.
    # Follow an application on primary, then return to the previous free location.
    monitors = {1: (0, 0, 1920, 1080), 2: (-1280, -128, 0, 640)}
    app = [170, 350, 1440, 910]
    user = Mock()
    user.GetForegroundWindow.return_value = 27
    user.IsIconic.return_value = False
    user.GetDpiForWindow.return_value = dpi
    user.GetCursorPos.side_effect = lambda ptr: _cursor(ptr, -640, 218)
    user.MonitorFromPoint.side_effect = lambda pt, _: 2 if pt.x < 0 else 1
    user.MonitorFromWindow.side_effect = lambda hwnd, _: 1 if hwnd == 27 else 2

    def assign(rect, values):
        rect.left, rect.top, rect.right, rect.bottom = values
        return True

    def monitor_info(number, ptr):
        left, top, right, bottom = monitors[number]
        assign(ptr._obj.monitor, monitors[number])
        return assign(ptr._obj.work, (left, top, right, bottom - 48))

    user.GetWindowRect.side_effect = lambda _hwnd, ptr: assign(ptr._obj, app)
    user.GetMonitorInfoW.side_effect = monitor_info
    monkeypatch.setattr(overlay, "user", user)
    monkeypatch.setattr(overlay, "WINDOWS", False)  # no real DWM calls
    surface = overlay.DesktopOverlay(SimpleNamespace())
    surface.hwnd = 5
    surface.thread = SimpleNamespace(is_alive=lambda: True)
    surface.restore("free", scale)
    assert surface.move_to_cursor(.5, .5)

    def update(monitor, expected):
        surface._update()
        assert surface.pose == expected
        left, top, right, bottom = monitors[monitor]
        x, y, w, h = surface._applied
        assert left <= x and x + w <= right and top <= y and y + h <= bottom
        fx, fy, fw, fh = surface.viewport
        assert 0 <= fx and fx + fw <= 1.000001 and fy + fh <= 1.000001
        assert fy * h >= round(56 * dpi / 96) - .01
        assert w * 96 / dpi >= 248  # 232 CSS px + two 8 px margins
        return (round(x + fx*w), round(y + fy*h), round(fw*w), round(fh*h))

    original = update(2, "standing")
    for anchor, pose in (("taskbar", "standing"), ("walk", "walking"),
                         ("taskbar_sit", "sitting"), ("taskbar_lie", "lying")):
        surface.place(anchor)
        _, y, _, height = update(2, pose)
        if pose == "standing" or pose == "walking":
            assert abs(y + round(height * surface.feet) - (640 - 48)) <= 1
        else:
            ratio = overlay.SEAT_RATIO if pose == "sitting" else overlay.LYING_RATIO
            assert abs(y + round(height * ratio) + surface.seat_lift * height - (640 - 48)) <= 1
    surface.place("auto")
    update(1, "walking")
    surface.motion.elapsed = 15
    update(1, "sitting")
    for anchor, pose, ratio in (("window", "sitting", overlay.SEAT_RATIO),
                                ("window_lie", "lying", overlay.LYING_RATIO)):
        surface.place(anchor)
        for edge in (350, 280):
            app[1] = edge
            _, y, _, height = update(1, pose)
            assert abs(y + round(height*ratio) - edge) <= 1
        app[1] = 50  # insufficient headroom, preserve pose at the taskbar
        update(1, pose)
        assert surface.motion.seat in overlay.TASKBAR_REST
    surface.place("free")
    assert update(2, "standing") == original
