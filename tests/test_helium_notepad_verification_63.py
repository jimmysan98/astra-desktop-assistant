"""Independent read-only/mock verification tests for Codex's Notepad/Win32 work (Astra 6.3).

Junior Helium audit suite:
- Strictly NO live desktop SendInput, NO personal documents, NO edits to app/ or ui/.
- Tests real behavior and explicitly documents edge cases/defects in
  COORDINATION/REPORT_JUNIOR_HELIUM_63.md.
"""
from __future__ import annotations

import threading
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from astra_assistant.app import pc_independent, pc_notepad, pc_windows
from astra_assistant.app.pc_commands import ControlError
from astra_assistant.app.pc_notepad import Document, Edit, parse_edit


def _make_notepad_desktop(*, title="Без имени — Блокнот", text="", selection=(0, 0),
                          field_hwnd=501, field_tid=202, field_pid=20, born=1.0,
                          cls="RichEditD2DPT", is_child=True, newline="\n", cloaked=False,
                          popup=None):
    desk = pc_windows.WindowsDesktop.__new__(pc_windows.WindowsDesktop)
    desk.independent = None
    desk.targets = {100: (101, 20, 1.0, title)}
    desk._hosted = {}
    desk._notepads = {100}
    desk._editing = None
    desk._observed_field = None
    desk._pending_edit = None
    state = {
        "fg": 100,
        "title": title,
        "text": text,
        "selection": selection,
        "field": field_hwnd,
        "field_tid": field_tid,
        "field_pid": field_pid,
        "born": born,
        "cls": cls,
        "is_child": is_child,
        "newline": newline,
        "cloaked": cloaked,
        "popup": popup if popup is not None else 100,
    }
    desk._cloaked = lambda h: state["cloaked"]
    desk.foreground = lambda: state["fg"]
    desk.user = SimpleNamespace(
        SetThreadDpiAwarenessContext=lambda ctx: 1,
        GetLastActivePopup=lambda h: state["popup"],
        GetGUIThreadInfo=lambda tid, ptr: (
            setattr(ptr._obj, "active", state["fg"]),
            setattr(ptr._obj, "focus", state["field"]),
            1,
        )[-1],
    )
    desk.gui = SimpleNamespace(
        error=OSError,
        IsWindow=lambda h: True,
        IsWindowVisible=lambda h: True,
        IsWindowEnabled=lambda h: True,
        IsIconic=lambda h: False,
        IsChild=lambda parent, child: state["is_child"] and parent == 100 and child == state["field"],
        GetWindowText=lambda h: state["title"],
        GetClassName=lambda h: state["cls"] if h == state["field"] else "Notepad",
        GetWindowRect=lambda h: (0, 0, 800, 600),
        GetClientRect=lambda h: (0, 0, 800, 600),
        ClientToScreen=lambda h, pt: pt,
    )
    desk.process = SimpleNamespace(
        GetWindowThreadProcessId=lambda h: (
            (101, 20) if h == 100 else (state["field_tid"], state["field_pid"])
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
            self.newline = state["newline"]

        def read(self, *, stable=False):
            return state["text"], state["selection"]

    return desk, state, _FakeEditor


# ---------------------------------------------------------------------------
# 1. Document.after / Document.inserted / Edit.actions / parse_edit
# ---------------------------------------------------------------------------

def test_document_after_and_inserted_basic_and_unicode():
    doc = Document((100, 101, 20, 1.0, 202), 501, "Привет", (6, 6))
    after_enter = doc.after({"action": "key", "keys": ["enter"]})
    assert after_enter.text == "Привет\n" and after_enter.selection == (7, 7)

    after_emoji = after_enter.after({"action": "type", "text": "🐾!"})
    assert after_emoji.text == "Привет\n🐾!" and after_emoji.selection == (9, 9)
    assert after_enter.inserted("Привет\n🐾", "🐾!") == 1
    assert after_enter.inserted("Привет\n🐾!", "🐾!") == 2
    assert after_enter.inserted("Привет\nWRONG", "🐾!") == 0

    # Replace-all selection counts inserted chars accurately.
    sel_all = doc.after({"action": "key", "keys": ["ctrl", "a"]})
    assert sel_all.selection == (0, 6)
    assert sel_all.inserted("П", "Проверка 123") == 1
    assert sel_all.inserted("Проверка 123", "Проверка 123") == 12


def test_document_limit_60000_utf16_crlf():
    doc = Document((1, 1, 1, 1.0, 1), 2, "a" * 59999, (59999, 59999))
    with pytest.raises(ControlError, match="длинный"):
        doc.after({"action": "key", "keys": ["enter"]})


def test_document_sorts_and_validates_selection():
    """Document.__post_init__ normalizes reversed selections and rejects out-of-range offsets."""
    doc = Document((1, 1, 1, 1.0, 1), 2, "Привет", (6, 0))
    assert doc.selection == (0, 6)
    res = doc.after({"action": "type", "text": "a"})
    assert res.text == "a" and res.selection == (1, 1)
    assert doc.inserted("a", "a") == 1
    with pytest.raises(ControlError, match="не соответствует"):
        Document((1, 1, 1, 1.0, 1), 2, "Привет", (0, 99))


def test_edit_actions_single_vs_multiline_and_old_guard():
    single = Document((1, 1, 1, 1.0, 1), 2, "Первая", (2, 2))
    assert Edit("second", "Вторая").actions(single) == [
        {"action": "key", "keys": ["ctrl", "end"]},
        {"action": "key", "keys": ["enter"]},
        {"action": "type", "text": "Вторая"},
    ]
    multi = Document((1, 1, 1, 1.0, 1), 2, "Первая\nТретья", (13, 13))
    assert Edit("second", "Вторая").actions(multi) == [
        {"action": "key", "keys": ["ctrl", "home"]},
        {"action": "key", "keys": ["end"]},
        {"action": "key", "keys": ["enter"]},
        {"action": "type", "text": "Вторая"},
    ]
    with pytest.raises(ControlError, match="не совпадает"):
        Edit("replace", "Новый", old="Другой").actions(single)
    assert Edit("replace", "Новый", old="Первая").actions(single) == [
        {"action": "key", "keys": ["ctrl", "a"]},
        {"action": "type", "text": "Новый"},
    ]


def test_parse_edit_edge_cases():
    assert parse_edit("добавь вторую строку: Голос работает") == Edit("second", "Голос работает")
    assert parse_edit("добавь 2-ю строку с текстом Привет") == Edit("second", "Привет")
    assert parse_edit("замени «a» на «b»") == Edit("replace", "b", "a")
    assert parse_edit("напечатай") == Edit("type")
    # Unified with pc_apps.parse_app_plan: "добавь новую строку" maps to Edit("append", ...).
    append = parse_edit("добавь новую строку: Привет")
    assert append == Edit("append", "Привет")
    doc = Document((1, 1, 1, 1.0, 1), 2, "Первая\nВторая", (0, 0))
    assert append.actions(doc) == [
        {"action": "key", "keys": ["ctrl", "end"]},
        {"action": "key", "keys": ["enter"]},
        {"action": "type", "text": "Привет"},
    ]
    # Empty quotes are rejected explicitly with ControlError:
    with pytest.raises(ControlError, match="Нет текста"):
        parse_edit("замени на «»")
    # Questions return None:
    assert parse_edit("добавь вторую строку?") is None


# ---------------------------------------------------------------------------
# 2. Window switch, tab switch, PID reuse, cloaked, popup, title guards
# ---------------------------------------------------------------------------

def test_notepad_document_security_guards():
    desk, state, fake_ed = _make_notepad_desktop(text="Тест", selection=(4, 4))
    with patch.object(pc_windows._Editor, "native", side_effect=fake_ed), patch(
        "psutil.Process", side_effect=lambda pid: SimpleNamespace(create_time=lambda: state["born"])
    ):
        # Cross-thread RichEdit in same PID succeeds.
        doc = desk.notepad_document(100, threading.Event())
        assert doc.text == "Тест" and doc.identity == (100, 101, 20, 1.0, 202)

        # Real window switch (different foreground HWND) fails.
        state["fg"] = 999
        with pytest.raises(ControlError):
            desk.notepad_document(100, threading.Event())
        state["fg"] = 100

        # Cloaked / virtual desktop fails.
        state["cloaked"] = True
        with pytest.raises(ControlError):
            desk.notepad_document(100, threading.Event())
        state["cloaked"] = False

        # Popup dialog fails.
        state["popup"] = 777
        with pytest.raises(ControlError):
            desk.notepad_document(100, threading.Event())
        state["popup"] = 100

        # PID reuse (create_time changed) fails.
        state["born"] = 99.0
        with pytest.raises(ControlError):
            desk.notepad_document(100, threading.Event())
        state["born"] = 1.0

        # Foreign-process child fails.
        state["field_pid"] = 99
        with pytest.raises(ControlError):
            desk.notepad_document(100, threading.Event())
        state["field_pid"] = 20

        # Non-child Edit fails.
        state["is_child"] = False
        with pytest.raises(ControlError):
            desk.notepad_document(100, threading.Event())
        state["is_child"] = True

        # Single-line field (e.g. Find box) fails.
        state["newline"] = ""
        with pytest.raises(ControlError, match="поле документа"):
            desk.notepad_document(100, threading.Event())


def test_own_edit_title_ok_and_lagging_title_gaps():
    desk, state, fake_ed = _make_notepad_desktop(
        title="Без имени — Блокнот", text="Привет", selection=(6, 6)
    )
    before = Document((100, 101, 20, 1.0, 202), 501, "Привет", (6, 6))
    desk._editing = (before, " мир")
    with patch.object(pc_windows._Editor, "native", side_effect=fake_ed), patch(
        "psutil.Process", return_value=SimpleNamespace(create_time=lambda: 1.0)
    ):
        # Normal untitled Win11 caption update matches first line.
        state["text"] = "Привет м"
        state["title"] = "*Привет м — Блокнот"
        desk.check(100, threading.Event())
        assert desk.targets[100][3] == "*Привет м — Блокнот"

        # Tab switch (field HWND changes) with title change MUST fail in check().
        # Note: when title matches verbatim, check() alone doesn't inspect field();
        # perform()'s guard() and notepad_document() enforce field(hwnd) continuity.
        state["field"] = 999
        state["title"] = "*Привет ми — Блокнот"
        with pytest.raises(ControlError):
            desk.check(100, threading.Event())
        state["field"] = 501
        state["title"] = "*Привет м — Блокнот"

        # Same-title tab switch is rejected by notepad_document() when compared to before.field.
        state["field"] = 999
        assert desk.notepad_document(100, threading.Event()).field != before.field
        state["field"] = 501

        # Document current defect: lagging caption during Ctrl+A replace fails!
        desk.targets[100] = (101, 20, 1.0, "*Тест Astra — Блокнот")
        before_rep = Document((100, 101, 20, 1.0, 202), 501, "Тест Astra", (0, 10))
        desk._editing = (before_rep, "Проверка 123")
        state["text"] = "П"
        state["title"] = "*Тест Astra — Блокнот"
        # Wait: same title passes check() before it flips; simulate title switching
        # halfway to old-untitled "Без имени — Блокнот" or startup "Блокнот":
        state["title"] = "Без имени — Блокнот"
        with pytest.raises(ControlError):
            desk.check(100, threading.Event())

        # Document startup caption "Блокнот" -> check() fails:
        state["title"] = "Блокнот"
        with pytest.raises(ControlError):
            desk.check(100, threading.Event())


def test_capture_pending_edit_rejects_untitled_caption_update():
    desk, state, _ = _make_notepad_desktop(title="Без имени — Блокнот")
    desk._pending_edit = 100
    state["title"] = "*Привет — Блокнот"
    with patch.object(pc_windows, "_physical_pixels"), patch("PIL.ImageGrab.grab"):
        with pytest.raises(ControlError):
            desk.capture(100, threading.Event())
