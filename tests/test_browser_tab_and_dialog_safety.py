"""Unit tests for browser existing-tab/dialog protection and synced astra_core.pyd exports."""
from __future__ import annotations

import hashlib
import importlib.util
import os
from pathlib import Path
import subprocess
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from astra_assistant.app import pc_apps, pc_windows
from astra_assistant.app.pc_commands import ControlError

ROOT = Path(__file__).resolve().parents[1]


def _make_desktop(*, popup=None, windows=None, owners=None, cloaked=None, has_get_window=True):
    """Build a WindowsDesktop instance with pure in-memory Win32 stubs (no OS calls)."""
    desk = pc_windows.WindowsDesktop.__new__(pc_windows.WindowsDesktop)
    windows = dict(windows or {})
    owners = dict(owners or {})
    cloaked = set(cloaked or ())

    def enum_windows(cb, _param):
        for hwnd in list(windows):
            cb(hwnd, None)

    desk.gui = SimpleNamespace(
        error=OSError,
        IsWindowVisible=lambda h: bool(windows.get(h, {}).get("visible", False)),
        IsWindowEnabled=lambda h: bool(windows.get(h, {}).get("enabled", True)),
        EnumWindows=enum_windows,
    )
    user_ns = {"GetLastActivePopup": lambda h: h if popup is None else popup}
    if has_get_window:
        user_ns["GetWindow"] = lambda h, cmd: owners.get(h, 0) if cmd == 4 else 0
    desk.user = SimpleNamespace(**user_ns)
    desk._cloaked = lambda h: h in cloaked
    return desk


# ---------------------------------------------------------------------------
# 1. has_active_dialog() — GetLastActivePopup + GW_OWNER + fail-closed safety
# ---------------------------------------------------------------------------


def test_has_active_dialog_returns_false_when_clean_or_empty():
    desk = _make_desktop(
        popup=100,
        windows={
            100: {"visible": True, "enabled": True},
            200: {"visible": True, "enabled": True},
        },
        owners={200: 999},
    )
    assert desk.has_active_dialog(100) is False
    assert desk.has_active_dialog(0) is False
    assert desk.has_active_dialog(None) is False


def test_has_active_dialog_detects_visible_last_active_popup_only():
    desk_vis = _make_desktop(
        popup=101,
        windows={100: {"visible": True, "enabled": True}, 101: {"visible": True, "enabled": True}},
    )
    assert desk_vis.has_active_dialog(100) is True

    desk_hidden = _make_desktop(
        popup=101,
        windows={100: {"visible": True, "enabled": True}, 101: {"visible": False, "enabled": True}},
    )
    assert desk_hidden.has_active_dialog(100) is False


def test_has_active_dialog_detects_chromium_gw_owner_modal_and_ignores_hidden_disabled_cloaked():
    # Chromium external-protocol "Open App?" dialog: GetLastActivePopup returns hwnd itself,
    # while a visible, enabled Views top-level window has GW_OWNER == hwnd.
    desk = _make_desktop(
        popup=100,
        windows={
            100: {"visible": True, "enabled": True},
            201: {"visible": False, "enabled": True},   # hidden owned window -> ignore
            202: {"visible": True, "enabled": False},   # disabled owned window -> ignore
            203: {"visible": True, "enabled": True},    # cloaked owned window -> ignore
            204: {"visible": True, "enabled": True},    # real visible enabled modal dialog!
        },
        owners={201: 100, 202: 100, 203: 100, 204: 100},
        cloaked={203},
    )
    assert desk.has_active_dialog(100) is True
    with pytest.raises(ControlError, match="отдельный диалог"):
        desk._check_popup(100)

    # Once the active modal dialog closes, hidden/disabled/cloaked windows do NOT block
    desk_clean = _make_desktop(
        popup=100,
        windows={
            100: {"visible": True, "enabled": True},
            201: {"visible": False, "enabled": True},
            202: {"visible": True, "enabled": False},
            203: {"visible": True, "enabled": True},
        },
        owners={201: 100, 202: 100, 203: 100},
        cloaked={203},
    )
    assert desk_clean.has_active_dialog(100) is False
    desk_clean._check_popup(100)  # must not raise


def test_has_active_dialog_mock_compat_and_fail_closed_on_win32_errors():
    # Minimal mock without GetWindow must NOT raise AttributeError
    desk_min = _make_desktop(popup=100, windows={100: {"visible": True, "enabled": True}}, has_get_window=False)
    assert desk_min.has_active_dialog(100) is False

    # GetLastActivePopup error -> fail closed (True)
    desk_err1 = _make_desktop(popup=100)
    desk_err1.user.GetLastActivePopup = lambda _h: (_ for _ in ()).throw(OSError("win32 err"))
    assert desk_err1.has_active_dialog(100) is True

    # EnumWindows error -> fail closed (True)
    desk_err2 = _make_desktop(popup=100)
    desk_err2.gui.EnumWindows = lambda *_a: (_ for _ in ()).throw(OSError("enum err"))
    assert desk_err2.has_active_dialog(100) is True


# ---------------------------------------------------------------------------
# 2. open_browser_url() — Strict HTTP(S) validation & new-tab OS/IPC routing
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_url", [
    "",
    "   ",
    None,
    "javascript:alert(1)",
    "JAVASCRIPT:void(0)",
    "file:///C:/Windows/win.ini",
    "data:text/html,<script>alert(1)</script>",
    "chrome://settings",
    "edge://flags",
    "about:blank",
    "ms-settings:sound",
    "cmd.exe",
    "http://",
    "https://",
    "not a url",
    "https://user:pass@example.com",
    'https://example.com/"&calc',
    "https://example.com/a|b",
    "https://example.com/\ncalc",
])
def test_open_browser_url_rejects_dangerous_and_malformed_urls(bad_url):
    desk = _make_desktop()
    with patch("os.startfile") as startfile, patch("subprocess.Popen") as popen:
        with pytest.raises(ControlError):
            desk.open_browser_url(bad_url)
        with pytest.raises(ControlError):
            desk.open_browser_url(bad_url, app="chrome", new_tab=True)
        with pytest.raises(ControlError):
            desk.open_browser_url(bad_url, new_tab=False)
        startfile.assert_not_called()
        popen.assert_not_called()


@pytest.mark.parametrize("generic_app", [None, "", "браузер", "Браузер", "browser"])
def test_open_browser_url_generic_uses_os_startfile(generic_app):
    desk = _make_desktop()
    with patch("os.startfile") as startfile, patch("subprocess.Popen") as popen:
        assert desk.open_browser_url("example.com", app=generic_app, new_tab=True) is True
        startfile.assert_called_once_with("https://example.com")
        popen.assert_not_called()


@pytest.mark.parametrize("app_arg,expected_key,exe_path", [
    ("chrome", "chrome", r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    ("chrome.exe", "chrome", r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    ("edge", "edge", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    ("msedge.exe", "edge", r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    ("firefox", "firefox", r"C:\Program Files\Mozilla Firefox\firefox.exe"),
    ("firefox.exe", "firefox", r"C:\Program Files\Mozilla Firefox\firefox.exe"),
])
def test_open_browser_url_named_browser_uses_popen_shell_false(app_arg, expected_key, exe_path):
    desk = _make_desktop()
    seen = []

    def fake_find(key):
        seen.append(key)
        return [exe_path]

    with patch.object(pc_apps, "find_app_executable", side_effect=fake_find), \
            patch("subprocess.Popen") as popen, \
            patch("os.startfile") as startfile:
        assert desk.open_browser_url("https://example.com/docs?q=1&lang=ru", app=app_arg, new_tab=True) is True
        assert seen == [expected_key]
        popen.assert_called_once_with(
            [exe_path, "https://example.com/docs?q=1&lang=ru"],
            shell=False,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
        startfile.assert_not_called()


def test_open_browser_url_new_tab_false_and_missing_named_browser_and_oserror():
    desk = _make_desktop()
    with patch("os.startfile") as startfile, patch("subprocess.Popen") as popen:
        assert desk.open_browser_url("https://example.com", app="chrome", new_tab=False) is False
        assert desk.open_browser_url("https://example.com", app=None, new_tab=False) is False
        startfile.assert_not_called()
        popen.assert_not_called()

    # Missing named browser executable -> returns False without silently launching a different browser
    with patch.object(pc_apps, "find_app_executable", return_value=None), \
            patch("os.startfile") as startfile, patch("subprocess.Popen") as popen:
        assert desk.open_browser_url("https://example.com", app="firefox", new_tab=True) is False
        assert desk.open_browser_url("https://example.com", app="discord", new_tab=True) is False
        startfile.assert_not_called()
        popen.assert_not_called()

    # OSError -> ControlError("Не удалось открыть ссылку в браузере.")
    with patch("os.startfile", side_effect=OSError("no handler")):
        with pytest.raises(ControlError, match="Не удалось открыть ссылку"):
            desk.open_browser_url("https://example.com", app="браузер")

    with patch.object(pc_apps, "find_app_executable", return_value=[r"C:\Chrome\chrome.exe"]), \
            patch("subprocess.Popen", side_effect=OSError("spawn failed")):
        with pytest.raises(ControlError, match="Не удалось открыть ссылку"):
            desk.open_browser_url("https://example.com", app="chrome")


# ---------------------------------------------------------------------------
# 3. Prebuilt core/astra_core.pyd sync & exported ABI verification
# ---------------------------------------------------------------------------


@pytest.mark.skipif(os.name != "nt", reason="Windows native extension")
def test_prebuilt_core_pyd_synced_and_exports_wake_only():
    core_pyd = ROOT / "core" / "astra_core.pyd"
    release_pyd = ROOT / "core" / "target" / "release" / "astra_core.pyd"
    assert core_pyd.is_file(), "core/astra_core.pyd missing"
    if release_pyd.is_file():
        h_core = hashlib.sha256(core_pyd.read_bytes()).hexdigest()
        h_rel = hashlib.sha256(release_pyd.read_bytes()).hexdigest()
        assert h_core == h_rel, f"core/astra_core.pyd ({h_core}) out of sync with release ({h_rel})"

    spec = importlib.util.spec_from_file_location("astra_core", core_pyd)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.API_VERSION == 1
    assert mod.LIVE_STT is True
    assert callable(getattr(mod, "set_wake_only", None))
