"""Safety & regression tests for async Win11 Notepad XAML title updates after verified edits."""
from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image
import pytest

from astra_assistant.app import pc_windows
from astra_assistant.app.pc_commands import ControlError
from astra_assistant.app.pc_notepad import Document


def _make_async_notepad_env(*, title="Без имени — Блокнот", text="", selection=(0, 0),
                            field_hwnd=501, cls="RichEditD2DPT"):
    desk = pc_windows.WindowsDesktop.__new__(pc_windows.WindowsDesktop)
    desk.independent = None
    desk.targets = {100: (101, 20, 1.0, title)}
    desk._hosted = {}
    desk._notepads = {100}
    desk._editing = None
    desk._recent_edit = None
    desk._observed_field = (100, field_hwnd)
    desk._pending_edit = None
    state = {
        "fg": 100,
        "title": title,
        "text": text,
        "selection": selection,
        "field": field_hwnd,
        "field_tid": 202,
        "field_pid": 20,
        "born": 1.0,
        "cls": cls,
        "popup": 100,
        "owned_dialogs": {},
        "cloaked": False,
        "iconic": False,
    }
    desk._cloaked = lambda h: state["cloaked"]
    desk.foreground = lambda: state["fg"]

    def enum_windows(cb, _):
        for h in list(state["owned_dialogs"]):
            cb(h, None)

    desk.user = SimpleNamespace(
        SetThreadDpiAwarenessContext=lambda ctx: 1,
        GetLastActivePopup=lambda h: state["popup"],
        GetWindow=lambda h, cmd: state["owned_dialogs"].get(h, 0) if cmd == 4 else 0,
        GetGUIThreadInfo=lambda tid, ptr: (
            setattr(ptr._obj, "active", state["fg"]),
            setattr(ptr._obj, "focus", state["field"]),
            1,
        )[-1],
        ShowWindowAsync=lambda h, cmd: 1,
    )
    desk.gui = SimpleNamespace(
        error=OSError,
        IsWindow=lambda h: True,
        IsWindowVisible=lambda h: True,
        IsWindowEnabled=lambda h: True,
        IsIconic=lambda h: state["iconic"],
        IsChild=lambda parent, child: parent == 100 and child == state["field"],
        GetWindowText=lambda h: state["title"],
        GetClassName=lambda h: state["cls"] if h == state["field"] else "Notepad",
        GetWindowRect=lambda h: (0, 0, 800, 600),
        GetClientRect=lambda h: (0, 0, 800, 600),
        ClientToScreen=lambda h, pt: pt,
        WindowFromPoint=lambda pt: 100,
        GetAncestor=lambda h, f: 100,
        SetForegroundWindow=lambda h: state.__setitem__("fg", h),
        EnumWindows=enum_windows,
        EnumChildWindows=lambda parent, cb, _: cb(state["field"], None),
        GetWindowLong=lambda h, idx: 4,  # ES_MULTILINE
    )
    desk.process = SimpleNamespace(
        GetWindowThreadProcessId=lambda h: (
            (101, 20) if h == 100 else ((201, 30) if h == 200 else (state["field_tid"], state["field_pid"]))
        )
    )
    desk.input = SimpleNamespace(
        api=SimpleNamespace(
            MonitorFromWindow=lambda h, f: 1,
            GetMonitorInfo=lambda m: {"Monitor": (0, 0, 1920, 1080)},
            GetCursorPos=lambda: (10, 10),
        ),
        perform=lambda action, guard, cancel: None,
    )

    class _FakeEditor:
        def __init__(self, handle):
            self.handle = handle
            self.newline = "\n"

        def read(self, *, stable=False):
            return state["text"], state["selection"]

        def replace_selection(self, value):
            a, b = state["selection"]
            state["text"] = state["text"][:a] + value + state["text"][b:]
            pos = a + len(value)
            state["selection"] = (pos, pos)

    return desk, state, _FakeEditor


# ---------------------------------------------------------------------------
# 1. Positive flows: Win11 async XAML title update after verified perform()
# ---------------------------------------------------------------------------


def test_async_title_update_after_perform_allows_prefix_final_and_capture():
    desk, state, fake_ed = _make_async_notepad_env(title="Без имени — Блокнот", text="", selection=(0, 0))
    cancel = threading.Event()
    area = (0, 0, 800, 600)

    with patch.object(pc_windows._Editor, "native", side_effect=fake_ed), \
            patch("psutil.Process", return_value=SimpleNamespace(create_time=lambda: 1.0)), \
            patch("PIL.ImageGrab.grab", side_effect=lambda **kw: Image.new("RGB", (800, 600), "white")):
        # Perform completes while XAML title is still "Без имени — Блокнот"
        desk.perform({"action": "type", "text": "Привет, Astra!"}, 100, area, cancel)
        assert desk._editing is None
        assert desk._recent_edit is not None
        assert state["text"] == "Привет, Astra!"
        assert desk.targets[100][3] == "Без имени — Блокнот"

        # Intermediate XAML prefix arrives asynchronously -> accepted, _recent_edit kept
        state["title"] = "*Привет — Блокнот"
        desk.check(100, cancel)
        assert desk.targets[100][3] == "*Привет — Блокнот"
        assert desk._recent_edit is not None

        # Final XAML caption arrives -> capture() and check() succeed, _recent_edit cleared
        state["title"] = "*Привет, Astra! — Блокнот"
        frame, cap_area = desk.capture(100, cancel)
        try:
            assert cap_area == area and frame.size == (800, 600)
        finally:
            frame.close()
        assert desk.targets[100][3] == "*Привет, Astra! — Блокнот"
        assert desk._recent_edit is None


def test_async_title_update_works_in_independent_mode_after_verified_edit():
    desk, state, fake_ed = _make_async_notepad_env(title="Без имени — Блокнот", text="", selection=(0, 0))
    state["fg"] = 999  # User stays in another window during independent mode
    cancel = threading.Event()
    area = (0, 0, 800, 600)

    def fake_indep_perform(action, hwnd, area_, guard, cancel_):
        guard()
        fake_ed(state["field"]).replace_selection(action["text"])
        guard()

    desk.independent = SimpleNamespace(
        current=100,
        field=lambda h: state["field"],
        perform=fake_indep_perform,
    )

    with patch.object(pc_windows._Editor, "native", side_effect=fake_ed), \
            patch("psutil.Process", return_value=SimpleNamespace(create_time=lambda: 1.0)):
        desk.perform({"action": "type", "text": "Привет, Astra!"}, 100, area, cancel)
        assert desk._editing is None
        assert desk._recent_edit is not None

        state["title"] = "*Привет, Astra! — Блокнот"
        desk.check(100, cancel)
        assert desk.targets[100][3] == "*Привет, Astra! — Блокнот"
        assert desk._recent_edit is None


# ---------------------------------------------------------------------------
# 2. Fail-closed security invariants for _recent_edit
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("tamper", [
    "tab_switch",
    "text_modified",
    "window_switch",
    "popup_dialog",
    "owned_modal",
    "ttl_expired",
    "unrelated_title",
    "no_recent_edit_pending_only",
])
def test_recent_edit_fail_closed_on_all_security_violations(tamper, monkeypatch):
    desk, state, fake_ed = _make_async_notepad_env(title="Без имени — Блокнот", text="", selection=(0, 0))
    cancel = threading.Event()
    area = (0, 0, 800, 600)
    clock = {"now": 1000.0}
    monkeypatch.setattr(pc_windows.time, "monotonic", lambda: clock["now"])

    with patch.object(pc_windows._Editor, "native", side_effect=fake_ed), \
            patch("psutil.Process", return_value=SimpleNamespace(create_time=lambda: 1.0)), \
            patch("PIL.ImageGrab.grab", side_effect=lambda **kw: Image.new("RGB", (800, 600), "white")):
        desk.perform({"action": "type", "text": "Привет, Astra!"}, 100, area, cancel)
        assert desk._recent_edit is not None

        state["title"] = "*Привет, Astra! — Блокнот"
        if tamper == "tab_switch":
            state["field"] = 502  # Switched to another tab (different RichEdit HWND)
        elif tamper == "text_modified":
            state["text"] = "Привет, Astra! (изменено вручную)"
        elif tamper == "window_switch":
            state["fg"] = 999
        elif tamper == "popup_dialog":
            state["popup"] = 777
        elif tamper == "owned_modal":
            state["owned_dialogs"] = {888: 100}
        elif tamper == "ttl_expired":
            clock["now"] += 2.6  # > 2.5s window
        elif tamper == "unrelated_title":
            state["title"] = "Совсем другой документ — Блокнот"
        elif tamper == "no_recent_edit_pending_only":
            desk._recent_edit = None
            desk._pending_edit = 100

        with pytest.raises(ControlError):
            desk.check(100, cancel)
        if tamper == "ttl_expired":
            assert desk._recent_edit is None
        if tamper == "no_recent_edit_pending_only":
            with pytest.raises(ControlError):
                desk.capture(100, cancel)


def test_recent_edit_cleared_on_failed_edit_and_non_notepad_perform():
    desk, state, fake_ed = _make_async_notepad_env(title="Без имени — Блокнот", text="", selection=(0, 0))
    cancel = threading.Event()
    area = (0, 0, 800, 600)

    with patch.object(pc_windows._Editor, "native", side_effect=fake_ed), \
            patch("psutil.Process", return_value=SimpleNamespace(create_time=lambda: 1.0)):
        desk.perform({"action": "type", "text": "Привет"}, 100, area, cancel)
        assert desk._recent_edit is not None

        # Non-notepad perform clears _recent_edit immediately
        desk.targets[200] = (201, 30, 2.0, "Браузер")
        state["fg"] = 200
        state["title"] = "Браузер"
        desk.perform({"action": "move", "x": 10, "y": 10}, 200, area, cancel)
        assert desk._recent_edit is None

        # Failed Notepad edit never leaves a stale _recent_edit
        state["fg"] = 100
        state["title"] = "Без имени — Блокнот"
        desk._recent_edit = ("stale", "x", "y", time.monotonic())
        with patch.object(desk, "notepad_document", side_effect=[
            Document((100, 101, 20, 1.0, 202), 501, "Привет", (6, 6), rich_edit=True),
            ControlError("broken"),
        ]):
            with pytest.raises(ControlError):
                desk.perform({"action": "type", "text": "!"}, 100, area, cancel)
        assert desk._recent_edit is None


# ---------------------------------------------------------------------------
# 3. focus() asterisk (*) tolerance vs strict rejection of real title change
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("stored,actual", [
    ("Заметки — Блокнот", "*Заметки — Блокнот"),
    ("*Заметки — Блокнот", "Заметки — Блокнот"),
])
def test_focus_allows_unsaved_asterisk_and_syncs_target(stored, actual):
    desk, state, _ = _make_async_notepad_env(title=stored)
    state["title"] = actual
    with patch("psutil.Process", return_value=SimpleNamespace(create_time=lambda: 1.0)):
        desk.focus(100, threading.Event())
    assert desk.targets[100][3] == actual


@pytest.mark.parametrize("bad_actual", [
    "Другой файл — Блокнот",
    "Без имени — Блокнот",
    "*",
    "",
])
def test_focus_rejects_real_title_change_fail_closed(bad_actual):
    desk, state, _ = _make_async_notepad_env(title="Заметки — Блокнот")
    state["title"] = bad_actual
    with patch("psutil.Process", return_value=SimpleNamespace(create_time=lambda: 1.0)):
        with pytest.raises(ControlError, match="окно изменилось"):
            desk.focus(100, threading.Event())
    assert desk.targets[100][3] == "Заметки — Блокнот"
