"""Unit tests for transparent avatar overlay geometry, Win32 64-bit ctypes bindings, hotkeys, and docking."""
from __future__ import annotations

import ctypes as ct
import sys
import threading
from dataclasses import replace
from types import SimpleNamespace
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astra_assistant.app import overlay
from astra_assistant.app import window_manager


class TestOverlayGeometry(unittest.TestCase):
    """Pure tests for dock_rect, dock_pose, and fullscreen detection."""

    def test_dock_rect_taskbar_and_free(self):
        work = (0, 0, 1920, 1040)
        left, top, width, height = overlay.dock_rect(work, None, (420, 600), "taskbar", 0.97)
        self.assertEqual((width, height), (420, 600))
        self.assertEqual(left, 1920 - 16 - 420)
        self.assertEqual(top, 1040 - round(600 * 0.97))
        self.assertGreaterEqual(top, 0)
        self.assertEqual(overlay.dock_pose(work, None, "taskbar"), "standing")
        self.assertEqual(overlay.dock_pose(work, None, "free"), "standing")

    def test_dock_rect_window_sitting_and_scaling(self):
        work = (0, 0, 1920, 1040)
        # Plenty of headroom (top=480 >= 148)
        target = (300, 480, 1400, 960)
        self.assertEqual(overlay.dock_pose(work, target, "window"), "sitting")
        left, top, width, height = overlay.dock_rect(work, target, (420, 600), "window", 0.97)
        self.assertEqual((width, height), (420, 600))
        self.assertEqual(left, 1400 - 8 - 420)
        self.assertEqual(top, 480 - round(600 * 0.64))

        # Tight headroom (top=200 >= 148, smaller than 0.64 * 600 = 384 -> scales down, never clips y0)
        tight_target = (300, 200, 1400, 900)
        left2, top2, width2, height2 = overlay.dock_rect(work, tight_target, (420, 600), "window", 0.97)
        self.assertGreaterEqual(top2, 0)
        self.assertLess(height2, 600)
        self.assertLess(width2, 420)
        self.assertGreaterEqual(left2, 0)

    def test_dock_rect_window_insufficient_headroom_or_invalid_target_falls_back(self):
        work = (0, 0, 1920, 1040)
        # Maximized/near-top window (headroom < 148)
        near_top = (0, 80, 1920, 1040)
        self.assertEqual(overlay.dock_pose(work, near_top, "window"), "standing")
        rect = overlay.dock_rect(work, near_top, (420, 600), "window", 0.97)
        self.assertEqual(rect, overlay.dock_rect(work, None, (420, 600), "taskbar", 0.97))

        # Minimized Win32 rect (-32000, -32000, -31840, -31972)
        minimized = (-32000, -32000, -31840, -31972)
        self.assertEqual(overlay.dock_pose(work, minimized, "window"), "standing")
        self.assertEqual(
            overlay.dock_rect(work, minimized, (420, 600), "window", 0.97),
            overlay.dock_rect(work, None, (420, 600), "taskbar", 0.97),
        )

    def test_dock_rect_secondary_monitor_negative_origin(self):
        work = (-1920, 0, 0, 1040)
        target = (-1600, 500, -200, 980)
        left, top, width, height = overlay.dock_rect(work, target, (420, 600), "window", 0.97)
        self.assertGreaterEqual(left, -1920)
        self.assertLessEqual(left + width, 0)
        self.assertGreaterEqual(top, 0)

    def test_is_fullscreen_rect(self):
        bounds = (0, 0, 1920, 1080)
        self.assertTrue(overlay.is_fullscreen_rect((0, 0, 1920, 1080), bounds))
        self.assertTrue(overlay.is_fullscreen_rect((-8, 0, 1928, 1088), bounds))
        self.assertFalse(overlay.is_fullscreen_rect((100, 100, 1800, 900), bounds))
        self.assertFalse(overlay.is_fullscreen_rect(None, bounds))


class TestOverlayWin32BindingsAndLifecycle(unittest.TestCase):
    """Verify 64-bit ctypes bindings, thread-safe scheduling, hotkey fallback, and WindowManager anchor API."""

    def test_drag_regions_override_old_dashboard_settings(self):
        webview = SimpleNamespace(settings={}, create_window=MagicMock(side_effect=[object(), object()]))
        legacy = replace(window_manager.config.dashboard_window, easy_drag=True)
        with (
            patch.object(window_manager, "webview", webview),
            patch.object(window_manager, "HAS_WEBVIEW", True),
            patch.object(window_manager.Win32Utils, "get_screen_resolution", return_value=(1920, 1080)),
            patch.object(window_manager.config, "click_through_on_start", False),
            patch.object(overlay, "configure_webview_composition"),
        ):
            window_manager.WindowManager().create_windows(dashboard_settings=legacy)

        avatar, dashboard = webview.create_window.call_args_list
        self.assertFalse(avatar.kwargs["easy_drag"])
        self.assertFalse(dashboard.kwargs["easy_drag"])
        self.assertTrue(webview.settings["DRAG_REGION_DIRECT_TARGET_ONLY"])

    @unittest.skipUnless(sys.platform == "win32", "Windows-only ctypes check")
    def test_ctypes_64bit_signatures_configured(self):
        required_user = [
            "GetForegroundWindow",
            "GetCursorPos",
            "MonitorFromPoint",
            "MonitorFromWindow",
            "GetMonitorInfoW",
            "GetWindowRect",
            "GetWindowThreadProcessId",
            "SetWindowPos",
            "GetClassNameW",
            "ShowWindowAsync",
            "SetWinEventHook",
            "UnhookWinEvent",
            "RegisterHotKey",
            "UnregisterHotKey",
            "PostThreadMessageW",
            "PeekMessageW",
            "GetMessageW",
            "SetTimer",
            "KillTimer",
            "TranslateMessage",
            "DispatchMessageW",
        ]
        for fn_name in required_user:
            fn = getattr(overlay.user, fn_name)
            self.assertIsNotNone(fn.argtypes, f"overlay.user.{fn_name}.argtypes must be set")
            self.assertIsNotNone(fn.restype, f"overlay.user.{fn_name}.restype must be set")

        overlay_get_long = getattr(overlay.user, "GetWindowLongPtrW", overlay.user.GetWindowLongW)
        overlay_set_long = getattr(overlay.user, "SetWindowLongPtrW", overlay.user.SetWindowLongW)
        self.assertIsNotNone(overlay_get_long.argtypes)
        self.assertEqual(overlay_get_long.restype, ct.c_ssize_t)
        self.assertIsNotNone(overlay_set_long.argtypes)
        self.assertEqual(overlay_set_long.restype, ct.c_ssize_t)

        self.assertEqual(overlay.kernel.GetCurrentThreadId.argtypes, ())
        self.assertIsNotNone(overlay.kernel.GetCurrentThreadId.restype)

        get_long = getattr(window_manager.user32, "GetWindowLongPtrW", getattr(window_manager.user32, "GetWindowLongW"))
        set_long = getattr(window_manager.user32, "SetWindowLongPtrW", getattr(window_manager.user32, "SetWindowLongW"))
        self.assertIsNotNone(get_long.argtypes)
        self.assertEqual(get_long.restype, ct.c_ssize_t)
        self.assertIsNotNone(set_long.argtypes)
        self.assertEqual(set_long.restype, ct.c_ssize_t)

    def test_schedule_coalesces_concurrent_calls(self):
        mgr = window_manager.WindowManager()
        ov = mgr.overlay
        ov.tid = 12345
        posted = []

        fake_user = MagicMock()
        fake_user.PostThreadMessageW.side_effect = lambda tid, msg, w, l: (posted.append((tid, msg)), 1)[1]

        with patch.object(overlay, "user", fake_user):
            results = []
            threads = [threading.Thread(target=lambda: results.append(ov._schedule())) for _ in range(10)]
            for th in threads:
                th.start()
            for th in threads:
                th.join()

        self.assertEqual(len(posted), 1)
        self.assertEqual(posted[0], (12345, overlay.WM_REFRESH))
        self.assertEqual(results.count(True), 1)

        # If PostThreadMessageW fails, _scheduled resets to False so future schedules succeed
        ov._scheduled = False
        fake_user.PostThreadMessageW.side_effect = lambda *args: 0
        with patch.object(overlay, "user", fake_user):
            self.assertFalse(ov._schedule())
            self.assertFalse(ov._scheduled)

    def test_hotkey_fallback_alt_z_to_alt_shift_z(self):
        mgr = window_manager.WindowManager()
        ov = mgr.overlay
        calls = []

        fake_user = MagicMock()

        def fake_register(hwnd, hot_id, mod, vk):
            calls.append((hot_id, mod, vk))
            return 0 if mod == overlay.ALT_Z else 1

        fake_user.RegisterHotKey.side_effect = fake_register
        with patch.object(overlay, "user", fake_user):
            label = ov._register_hotkey()

        self.assertEqual(label, "Alt+Shift+Z")
        self.assertEqual(
            calls,
            [
                (overlay.HOTKEY_ID, overlay.ALT_Z, ord("Z")),
                (overlay.HOTKEY_ID, overlay.ALT_SHIFT_Z, ord("Z")),
            ],
        )

    def test_window_manager_anchor_and_state(self):
        avatar_win = MagicMock()
        avatar_win.evaluated = []
        avatar_win.evaluate_js.side_effect = lambda s: avatar_win.evaluated.append(s)
        mgr = window_manager.WindowManager(avatar_window=avatar_win)

        state = mgr.set_avatar_anchor("taskbar", feet=0.95)
        self.assertEqual(state["anchor"], "taskbar")
        self.assertEqual(state["pose"], "standing")
        self.assertEqual(state["hotkey"], "Alt+Z")
        self.assertTrue(any("astra-overlay" in s for s in avatar_win.evaluated))

        with self.assertRaises(ValueError):
            mgr.set_avatar_anchor("invalid_anchor")

    def test_restore_applies_anchor_scale_and_pose(self):
        mgr = window_manager.WindowManager()
        ov = mgr.overlay
        ov.restore("window", 75)
        self.assertEqual(ov.anchor, "window")
        self.assertEqual(ov.scale, 75)
        self.assertEqual(ov.pose, "sitting")
        state = ov.get_state()
        self.assertEqual(state["anchor"], "window")
        self.assertEqual(state["scale"], 75)
        self.assertEqual(state["pose"], "sitting")
        self.assertEqual(state["direction"], -1)

        ov.restore("walk", 120)
        self.assertEqual(ov.pose, "walking")
        self.assertEqual(ov.get_state()["scale"], 120)

    def test_webview_composition_preserves_user_flags_and_is_idempotent(self):
        key = "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"
        with patch.object(overlay, "WINDOWS", True), patch.dict(overlay.os.environ, {key: "--lang=ru"}):
            overlay.configure_webview_composition()
            overlay.configure_webview_composition()
            self.assertEqual(overlay.os.environ[key], "--lang=ru --disable-direct-composition")

    def test_prepare_form_hides_taskbar_via_win32_without_recreating_handle(self):
        class StubHandle:
            def ToInt64(self):
                return 0x1234

        class StubForm:
            def __init__(self):
                self.FormBorderStyle = "Sizable"
                self.TopMost = False
                self.MinimumSize = None
                self.BackColor = None
                self.TransparencyKey = None
                self.Handle = StubHandle()
                self.webview = SimpleNamespace(DefaultBackgroundColor=None, BackColor=None)

            @property
            def ShowInTaskbar(self):
                return True

            @ShowInTaskbar.setter
            def ShowInTaskbar(self, value):
                raise AssertionError("ShowInTaskbar must not be mutated after handle creation")

        border_none = object()
        fake_color = SimpleNamespace(FromArgb=MagicMock(return_value="color-key"))
        fake_size = MagicMock(return_value="size-48x64")
        fake_drawing = SimpleNamespace(Color=fake_color, Size=fake_size)
        fake_border_enum = SimpleNamespace(**{"None": border_none})
        fake_forms = SimpleNamespace(FormBorderStyle=fake_border_enum)
        fake_system = SimpleNamespace(Drawing=fake_drawing, Windows=SimpleNamespace(Forms=fake_forms))

        fake_user = MagicMock()
        fake_user.GetWindowLongPtrW.return_value = overlay.WS_EX_APPWINDOW | 0x00080000
        form = StubForm()
        window = SimpleNamespace(native=form)

        fake_dwm = MagicMock()
        with patch.object(overlay, "WINDOWS", True), patch.object(overlay, "user", fake_user), \
                patch.object(overlay, "dwm", fake_dwm), patch.dict(
            sys.modules,
            {
                "System": fake_system,
                "System.Drawing": fake_drawing,
                "System.Windows": fake_system.Windows,
                "System.Windows.Forms": fake_forms,
            },
        ):
            overlay.prepare_form(window)

        self.assertIs(form.FormBorderStyle, border_none)
        self.assertTrue(form.TopMost)
        self.assertEqual(form.MinimumSize, "size-48x64")
        self.assertEqual(form.BackColor, "color-key")
        self.assertEqual(form.TransparencyKey, "color-key")
        self.assertEqual(form.webview.DefaultBackgroundColor, "color-key")
        self.assertEqual(form.webview.BackColor, "color-key")
        fake_dwm.DwmSetWindowAttribute.assert_called_once()
        hwnd, attribute, value, size = fake_dwm.DwmSetWindowAttribute.call_args.args
        self.assertEqual((hwnd, attribute, value._obj.value, size), (0x1234, 38, 1, ct.sizeof(ct.c_int)))
        fake_user.GetWindowLongPtrW.assert_called_once_with(0x1234, overlay.GWL_EXSTYLE)
        fake_user.SetWindowLongPtrW.assert_called_once_with(
            0x1234,
            overlay.GWL_EXSTYLE,
            0x00080000 | overlay.WS_EX_TOOLWINDOW,
        )
        fake_user.SetWindowPos.assert_called_once_with(
            0x1234,
            None,
            0,
            0,
            0,
            0,
            overlay.SWP_NOMOVE | overlay.SWP_NOSIZE | overlay.SWP_NOZORDER | overlay.SWP_NOACTIVATE | overlay.SWP_FRAMECHANGED,
        )


if __name__ == "__main__":
    unittest.main()
