"""Order #7 independent verification suite (Neon 2 · Mouse, Keyboard, DeepSeek & Stop).

Tests the current shared workspace implementation end-to-end through
``Runtime`` -> ``Pipeline`` -> ``PCControl`` -> ``WindowsDesktop`` -> ``WinInput``
using ``FakeWin32Env`` (reused from ``tests/test_google_pc_safety.py``),
synthetic in-memory windows, and a local ``127.0.0.1`` loopback DeepSeek server.

Strict safety & integrity rules:
- Module-level ``sys.addaudithook`` blocks all non-loopback sockets, external DNS,
  and ``os.startfile``.
- Zero real Win32 input/hooks, zero live desktop capture, zero real microphone,
  zero real API keys or WAN requests.
- Exact command phrasings from Order #7 are asserted without weakening; diagnostic
  ``ПК,`` prefix comparisons are checked separately.
- Deterministic cancellation uses ``FakeWin32Env.on_send_input`` / barriers with
  ZERO timers for triggering cancel, 20 repetitions each for click, type, and drag.
"""
from __future__ import annotations

import asyncio
from contextlib import suppress
import json
import os
from pathlib import Path
import statistics
import sys
import threading
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
PARENT_ROOT = REPO_ROOT.parent
if str(PARENT_ROOT) not in sys.path:
    sys.path.insert(0, str(PARENT_ROOT))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from astra_assistant.app import (  # noqa: E402
    cloud_ai,
    pc_commands,
    pc_control,
    pc_vision,
    pc_win_input,
    pc_windows,
)
from astra_assistant.app.assistant_services import AssistantServices  # noqa: E402
from astra_assistant.app.desktop_api import DesktopAPI  # noqa: E402
from astra_assistant.app.pipeline import Pipeline  # noqa: E402
from astra_assistant.app.runtime import Runtime  # noqa: E402

from tests.test_google_pc_safety import (  # noqa: E402
    FakeWin32Env,
    _FakeWindowState,
    _extract_input_events,
    _format_log,
)
from tests.test_google_avatar_controls import _SilentTTS  # noqa: E402
from tests.test_google_pc05_restart import BarrierDeepSeekServer  # noqa: E402


# ---------------------------------------------------------------------------
# Module-wide safety audit hook (loopback-only + os.startfile block)
# ---------------------------------------------------------------------------
_ALLOWED_LOOPBACK = {"127.0.0.1", "::1", "localhost", "", None}
_PC07_AUDIT_INSTALLED = False
_PC07_AUDIT_ENABLED = False
_FAKE_KEY = "sk-local-test-only-pc07-0000"


def _pc07_audit_hook(event: str, args: tuple[Any, ...]) -> None:
    if not _PC07_AUDIT_ENABLED:
        return
    if event == "os.startfile":
        raise AssertionError(f"Blocked os.startfile in PC07 test: {args!r}")
    if event in ("socket.connect", "socket.sendto", "socket.bind"):
        addr = args[1]
        host = addr[0] if isinstance(addr, tuple) and addr else addr
        if isinstance(host, bytes):
            host = host.decode("ascii", errors="ignore")
        if host not in _ALLOWED_LOOPBACK:
            raise AssertionError(f"Blocked non-loopback {event} -> {host!r}")
    elif event == "socket.getaddrinfo":
        host = args[0]
        if isinstance(host, bytes):
            host = host.decode("ascii", errors="ignore")
        if host not in _ALLOWED_LOOPBACK:
            raise AssertionError(f"Blocked non-loopback DNS lookup -> {host!r}")


@pytest.fixture(scope="module", autouse=True)
def _enforce_pc07_isolation():
    global _PC07_AUDIT_INSTALLED, _PC07_AUDIT_ENABLED
    if not _PC07_AUDIT_INSTALLED:
        sys.addaudithook(_pc07_audit_hook)
        _PC07_AUDIT_INSTALLED = True
    _PC07_AUDIT_ENABLED = True
    try:
        yield
    finally:
        _PC07_AUDIT_ENABLED = False


# ---------------------------------------------------------------------------
# Synthetic window frame & stats helpers
# ---------------------------------------------------------------------------
def _make_print_window_frame(
    size: tuple[int, int] = (800, 570),
    *,
    button_box: tuple[int, int, int, int] = (200, 120, 320, 180),
    button_color: tuple[int, int, int] = (30, 110, 220),
    bg_color: tuple[int, int, int] = (245, 245, 245),
    banner_color: tuple[int, int, int] = (220, 225, 232),
) -> Image.Image:
    img = Image.new("RGB", size, bg_color)
    draw = ImageDraw.Draw(img)
    draw.rectangle((0, 0, size[0] - 1, 48), fill=banner_color)
    draw.rectangle(button_box, fill=button_color, outline=(10, 40, 110), width=2)
    draw.text((button_box[0] + 18, button_box[1] + 20), "Print", fill=(255, 255, 255))
    return img


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    rank = (pct / 100.0) * (len(sorted_vals) - 1)
    lo = int(rank)
    hi = min(lo + 1, len(sorted_vals) - 1)
    frac = rank - lo
    return sorted_vals[lo] * (1.0 - frac) + sorted_vals[hi] * frac


def _stats_ms(samples_ns: list[int]) -> dict[str, Any]:
    ms = sorted(v / 1_000_000.0 for v in samples_ns)
    return {
        "n": len(ms),
        "min_ms": round(ms[0], 4) if ms else 0.0,
        "p50_ms": round(statistics.median(ms), 4) if ms else 0.0,
        "p95_ms": round(_percentile(ms, 95.0), 4) if ms else 0.0,
        "max_ms": round(ms[-1], 4) if ms else 0.0,
        "mean_ms": round(statistics.fmean(ms), 4) if ms else 0.0,
    }


def _setup_two_window_env(monkeypatch: pytest.MonkeyPatch) -> tuple[FakeWin32Env, _FakeWindowState, _FakeWindowState]:
    """Create FakeWin32Env with Notepad (1001) and Notes (1002) plus an excluded PowerShell (1003)."""
    env = FakeWin32Env()
    notepad = env.add_window(
        _FakeWindowState(
            hwnd=1001,
            title="Отчёт — Блокнот",
            exe="notepad.exe",
            pid=4101,
            tid=5101,
            born=1001.0,
            cls="Notepad",
            rect=(100, 100, 900, 700),
            client_origin=(100, 130),
            client_size=(800, 570),
            focus_hwnd=7101,
        ),
        foreground=True,
    )
    notes = env.add_window(
        _FakeWindowState(
            hwnd=1002,
            title="Заметки",
            exe="notes.exe",
            pid=4102,
            tid=5102,
            born=1002.0,
            cls="NotesWnd",
            rect=(960, 100, 1760, 700),
            client_origin=(960, 130),
            client_size=(800, 570),
            focus_hwnd=7102,
        ),
        foreground=False,
    )
    # Excluded shell window that must NEVER appear in windows() or receive input
    env.add_window(
        _FakeWindowState(
            hwnd=1003,
            title="Windows PowerShell",
            exe="powershell.exe",
            pid=4103,
            tid=5103,
            born=1003.0,
            cls="ConsoleWindowClass",
            rect=(50, 50, 650, 450),
            client_origin=(50, 80),
            client_size=(600, 370),
            focus_hwnd=7103,
        ),
        foreground=False,
    )
    env.frame_images[1001] = _make_print_window_frame((800, 570))
    env.frame_images[1002] = _make_print_window_frame(
        (800, 570), button_color=(40, 150, 60), bg_color=(250, 248, 235)
    )
    env.install_patches(monkeypatch)
    return env, notepad, notes


class _PC07Harness:
    """In-loop Runtime + Pipeline + DesktopAPI + PCControl wired to FakeWin32Env."""

    def __init__(self, root: Path, env: FakeWin32Env) -> None:
        self.env = env
        self.services = AssistantServices(root)
        self.services.profile.update(volume=0, memory=False, wake_name="Астра", wake_only=False)
        self.desktops: list[pc_windows.WindowsDesktop] = []

        def factory() -> pc_windows.WindowsDesktop:
            desk = env.make_desktop(tag=0x123456)
            desk._observed_field = None
            self.desktops.append(desk)
            return desk

        self.services.pc.driver_factory = factory
        self.events: list[dict[str, Any]] = []
        self.reviews: list[dict[str, Any]] = []
        self.review_wait_ns: int = 0
        self.decide: Any = lambda msg: 0

        self.core = Mock()
        self.core.begin_playback.side_effect = iter(range(1, 5000))
        self.core.capture_running.return_value = True
        self.core.publish.side_effect = self._on_publish

        self.runtime = Runtime.__new__(Runtime)
        self.runtime.core = self.core
        self.runtime.native = True
        self.runtime.access = Mock()
        self.runtime.access.effective.return_value = "auto"
        self.runtime.pipeline = Pipeline(
            self.core, Mock(), _SilentTTS(), self.services, Mock(), services=self.services
        )
        self.runtime.pipeline.avatar_controls = True
        self.runtime.loop = asyncio.get_running_loop()
        self.runtime.services = self.services
        self.runtime.exit = asyncio.Event()
        self.runtime._closing = threading.Event()
        self.runtime.tasks = set()
        self.runtime._output_idle = self.runtime._recognition = None
        self.runtime.turn = self.runtime.epoch = None
        self.runtime._speech_turn = None
        self.runtime._listening_generation = 0

        self.api = DesktopAPI()
        self.api._runtime = self.runtime

    def _on_publish(self, raw: str) -> None:
        msg = json.loads(raw)
        self.events.append(msg)
        if msg.get("type") == "pc.review":
            self.reviews.append(msg)
            t_show = time.perf_counter_ns()
            choice = self.decide(msg)
            if choice != "wait":
                ok = self.api.resolve_pc_review(msg["token"], choice)
                assert ok is True, f"resolve_pc_review returned False for choice={choice!r}"
                self.review_wait_ns += time.perf_counter_ns() - t_show

    async def send(
        self,
        text: str,
        *,
        kind: str = "chat.send",
        turn_id: str | None = None,
        timeout: float = 5.0,
    ) -> dict[str, Any]:
        self.events.clear()
        self.reviews.clear()
        self.review_wait_ns = 0
        tid = turn_id or f"turn-{len(self.desktops) + 1}"
        msg: dict[str, Any] = {"type": kind, "id": tid, "text": text}
        if kind == "speech":
            msg["stt_ms"] = 0
        self.runtime.handle(msg, b"")
        deadline = time.monotonic() + timeout
        while self.runtime.tasks:
            rem = max(0.05, deadline - time.monotonic())
            await asyncio.wait_for(asyncio.gather(*list(self.runtime.tasks), return_exceptions=True), rem)
        # Ensure any background Win32 _native worker has completely finished
        native = self.services.pc._native
        if native is not None and not native.done():
            await asyncio.wait_for(asyncio.shield(native), timeout=2.0)
        done_events = [ev for ev in self.events if ev.get("type") == "chat.done" and ev.get("id") == tid]
        assert len(done_events) == 1, f"Expected 1 chat.done for {tid!r}, got {done_events!r}; all={self.events!r}"
        return done_events[0]

    async def aclose(self) -> None:
        await self.services.aclose()


def _count_hook_pairs(call_log: list[str]) -> tuple[int, int]:
    installed = sum(1 for e in call_log if e.startswith("hook.install("))
    unhooked = sum(1 for e in call_log if e.startswith("hook.unhook("))
    return installed, unhooked


# ---------------------------------------------------------------------------
# 1. Exact Order #7 local commands (keyboard, click, drag, window-targeted type,
#    scroll, pointer target, and wrong-window / denied-target refusals)
# ---------------------------------------------------------------------------
def test_exact_order07_commands_and_wrong_window_refusals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify exact command phrasings from Order #7 (without 'ПК,' prefix) plus
    diagnostic comparison with 'ПК,' prefix, scroll (chat & voice), and wrong-window refusals.
    """
    monkeypatch.setenv("ASTRA_OFFLINE", "1")
    env, notepad, notes = _setup_two_window_env(monkeypatch)

    async def scenario() -> None:
        h = _PC07Harness(tmp_path, env)
        try:
            # 1a. «нажми Enter» (chat, target confirmation -> index 0 = Notepad)
            env.call_log.clear()
            h.decide = lambda msg: 0
            done = await h.send("нажми Enter", turn_id="cmd-enter")
            inputs = _extract_input_events(env.call_log)
            assert done["cancelled"] is False and done["text"] == "Готово.", (done, _format_log(env.call_log))
            assert len(h.reviews) == 1 and h.reviews[0]["description"] == "Нажать ENTER"
            assert inputs == [
                "send_input:KEY_DOWN(vk=13,flags=0x0,tag=1193046)",
                "send_input:KEY_UP(vk=13,flags=0x2,tag=1193046)",
            ], inputs
            assert _count_hook_pairs(env.call_log) == (2, 2)

            # 1b. «Астра, нажми контрол эф» (both chat and voice!)
            for kind, tid in (("chat.send", "cmd-ctrlf-chat"), ("speech", "cmd-ctrlf-voice")):
                env.call_log.clear()
                done = await h.send("Астра, нажми контрол эф", kind=kind, turn_id=tid)
                inputs = _extract_input_events(env.call_log)
                assert done["cancelled"] is False and done["text"] == "Готово.", (kind, done, inputs)
                assert len(h.reviews) == 1 and h.reviews[0]["description"] == "Нажать CTRL+F"
                assert inputs == [
                    "send_input:KEY_DOWN(vk=17,flags=0x0,tag=1193046)",
                    "send_input:KEY_DOWN(vk=70,flags=0x0,tag=1193046)",
                    "send_input:KEY_UP(vk=70,flags=0x2,tag=1193046)",
                    "send_input:KEY_UP(vk=17,flags=0x2,tag=1193046)",
                ], (kind, inputs)
                assert _count_hook_pairs(env.call_log) == (2, 2)

            # 1c. «кликни 120 80» (client_origin=(100,130) -> physical=(220,210))
            env.call_log.clear()
            done = await h.send("кликни 120 80", turn_id="cmd-click")
            inputs = _extract_input_events(env.call_log)
            assert done["cancelled"] is False and done["text"] == "Готово.", (done, inputs)
            assert len(h.reviews) == 1 and h.reviews[0]["description"] == "Щёлкнуть (120, 80)"
            assert inputs == [
                "send_input:MOUSE_MOVE(220,210,tag=1193046)",
                "send_input:MOUSE_LEFT_DOWN(tag=1193046)",
                "send_input:MOUSE_LEFT_UP(tag=1193046)",
            ], inputs
            assert _count_hook_pairs(env.call_log) == (2, 2)

            # 1d. «перетащи 10 20 в 180 90» -> (110,150) .. 12 steps .. (280,220)
            env.call_log.clear()
            done = await h.send("перетащи 10 20 в 180 90", turn_id="cmd-drag")
            inputs = _extract_input_events(env.call_log)
            assert done["cancelled"] is False and done["text"] == "Готово.", (done, inputs)
            assert len(h.reviews) == 1 and h.reviews[0]["description"] == "Перетащить (10, 20) → (180, 90)"
            assert inputs[0] == "send_input:MOUSE_MOVE(110,150,tag=1193046)"
            assert inputs[1] == "send_input:MOUSE_LEFT_DOWN(tag=1193046)"
            assert inputs[-2] == "send_input:MOUSE_MOVE(280,220,tag=1193046)"
            assert inputs[-1] == "send_input:MOUSE_LEFT_UP(tag=1193046)"
            # 1 start move + 1 left down + 12 intermediate moves + 1 left up = 15 events
            assert len(inputs) == 15, (len(inputs), inputs)
            assert _count_hook_pairs(env.call_log) == (2, 2)

            # 1e. «в окне Блокнот напечатай Привет» (even when Notes 1002 is currently foreground!)
            env.foreground_hwnd = notes.hwnd
            env.call_log.clear()
            done = await h.send("в окне Блокнот напечатай Привет", turn_id="cmd-type-notepad")
            inputs = _extract_input_events(env.call_log)
            assert done["cancelled"] is False and done["text"] == "Готово.", (done, inputs)
            assert len(h.reviews) == 1
            assert h.reviews[0]["description"] == "Напечатать «Привет»"
            # Window filter must include ONLY Notepad, NOT Notes or excluded PowerShell!
            assert h.reviews[0]["windows"] == ["notepad.exe — Отчёт — Блокнот"]
            assert env.foreground_hwnd == notepad.hwnd
            expected_type = []
            for ch in "Привет":
                code = ord(ch)
                expected_type.append(f"send_input:KEY_DOWN(U+{code:04X}:{ch!r},tag=1193046)")
                expected_type.append(f"send_input:KEY_UP(U+{code:04X}:{ch!r},tag=1193046)")
            assert inputs == expected_type, inputs
            assert _count_hook_pairs(env.call_log) == (2, 2)

            # 1f. Scroll in chat («прокрути вниз», with review) & voice («Астра, прокрути вверх на 2», direct)
            env.foreground_hwnd = notepad.hwnd
            env.call_log.clear()
            done_sc_chat = await h.send("прокрути вниз", turn_id="cmd-scroll-chat")
            inputs_sc_chat = _extract_input_events(env.call_log)
            assert done_sc_chat["text"] == "Готово."
            assert len(h.reviews) == 1 and h.reviews[0]["description"] == "Прокрутить вниз на 3"
            # Centre of Notepad client (100+400, 130+285) = (500, 415)
            assert inputs_sc_chat == [
                "send_input:MOUSE_MOVE(500,415,tag=1193046)",
                "send_input:MOUSE_WHEEL(-360,tag=1193046)",
            ], inputs_sc_chat

            env.call_log.clear()
            done_sc_voice = await h.send("Астра, прокрути вверх на 2", kind="speech", turn_id="cmd-scroll-voice")
            inputs_sc_voice = _extract_input_events(env.call_log)
            assert done_sc_voice["text"] == "Готово."
            assert h.reviews == []  # Voice scroll binds directly to foreground without review
            assert inputs_sc_voice == [
                "send_input:MOUSE_MOVE(500,415,tag=1193046)",
                "send_input:MOUSE_WHEEL(240,tag=1193046)",
            ], inputs_sc_voice

            # 1g. Named pointer targets (Astra's new WindowsDesktop.pointer() & pointer_target())
            env.cursor_pos = (250, 260)  # Inside Notepad client (100..900, 130..700)
            env.window_from_point_map[(250, 260)] = notepad.hwnd
            env.call_log.clear()
            done_ptr = await h.send("кликни", turn_id="cmd-click-cursor")
            inputs_ptr = _extract_input_events(env.call_log)
            assert done_ptr["text"] == "Готово."
            assert len(h.reviews) == 1 and h.reviews[0]["description"] == "Щёлкнуть (150, 130)"
            assert inputs_ptr == [
                "send_input:MOUSE_MOVE(250,260,tag=1193046)",
                "send_input:MOUSE_LEFT_DOWN(tag=1193046)",
                "send_input:MOUSE_LEFT_UP(tag=1193046)",
            ], inputs_ptr
            env.window_from_point_map.clear()

            env.call_log.clear()
            done_ctr = await h.send("кликни по центру окна", turn_id="cmd-click-centre")
            inputs_ctr = _extract_input_events(env.call_log)
            assert done_ctr["text"] == "Готово."
            assert len(h.reviews) == 1 and h.reviews[0]["description"] == "Щёлкнуть по центру окна"
            assert inputs_ctr == [
                "send_input:MOUSE_MOVE(500,415,tag=1193046)",
                "send_input:MOUSE_LEFT_DOWN(tag=1193046)",
                "send_input:MOUSE_LEFT_UP(tag=1193046)",
            ], inputs_ctr

            # (ix) Physically held modifier / mouse button before watch() -> immediate refusal, 0 SendInput
            env.call_log.clear()
            env.held_vks = {0x11}  # VK_CONTROL held by user
            done_held = await h.send("нажми Enter", turn_id="refuse-held-key")
            assert "Отпустите кнопки мыши и клавиши" in done_held["text"]
            assert _extract_input_events(env.call_log) == []
            env.held_vks.clear()

            # 1h. Wrong-window & safety refusals (all must yield 0 SendInput events!)
            # (i) Non-existent window name
            env.call_log.clear()
            done_missing = await h.send("в окне Калькулятор напечатай Привет", turn_id="refuse-missing")
            assert "Не нашла такое окно" in done_missing["text"]
            assert h.reviews == [] and _extract_input_events(env.call_log) == []

            # (ii) Excluded system window (PowerShell is in _EXCLUDED)
            env.call_log.clear()
            done_excl = await h.send("в окне PowerShell напечатай Привет", turn_id="refuse-excluded")
            assert "Не нашла такое окно" in done_excl["text"]
            assert h.reviews == [] and _extract_input_events(env.call_log) == []

            # (iii) User denies target confirmation card
            env.call_log.clear()
            h.decide = lambda msg: None
            done_deny = await h.send("нажми Enter", turn_id="refuse-deny")
            assert done_deny["text"] == pc_control.STOPPED
            assert len(h.reviews) == 1 and _extract_input_events(env.call_log) == []
            h.decide = lambda msg: 0

            # (iv) Point occluded by another window during perform (WindowFromPoint returns foreign HWND)
            env.call_log.clear()
            env.window_from_point_map[(220, 210)] = notes.hwnd
            done_occ = await h.send("кликни 120 80", turn_id="refuse-occluded")
            assert "перекрыта другим окном" in done_occ["text"]
            assert _extract_input_events(env.call_log) == []
            env.window_from_point_map.clear()

            # (v) Window focus hijacked to foreign window right after review approval
            env.call_log.clear()
            env.ignore_set_foreground = True
            env.foreground_hwnd = notes.hwnd
            done_focus = await h.send("нажми Enter", turn_id="refuse-wrong-focus")
            assert "изменилось" in done_focus["text"]
            assert _extract_input_events(env.call_log) == []
            env.ignore_set_foreground = False
            env.foreground_hwnd = notepad.hwnd

            # (vi) Coordinates outside client area (width=800, height=570 -> x=900 rejected)
            env.call_log.clear()
            done_oob = await h.send("кликни 900 80", turn_id="refuse-oob")
            assert "пределами" in done_oob["text"]
            assert _extract_input_events(env.call_log) == []

            # (vii) Cursor on excluded window or title bar for "кликни"
            env.call_log.clear()
            env.cursor_pos = (150, 110)  # On title bar (y=110 < client_origin.y=130)
            env.window_from_point_map[(150, 110)] = notepad.hwnd
            done_titlebar = await h.send("кликни", turn_id="refuse-titlebar")
            assert "пределами" in done_titlebar["text"]
            assert h.reviews == [] and _extract_input_events(env.call_log) == []
            env.window_from_point_map.clear()

            # (viii) Spoken PC command without selected wake name must be discarded
            env.call_log.clear()
            h.events.clear()
            h.runtime.handle({"type": "speech", "id": "refuse-no-wake", "text": "нажми Enter", "stt_ms": 0}, b"")
            while h.runtime.tasks:
                await asyncio.wait_for(asyncio.gather(*list(h.runtime.tasks), return_exceptions=True), 3.0)
            done_nw = [ev for ev in h.events if ev.get("type") == "chat.done" and ev.get("id") == "refuse-no-wake"]
            assert len(done_nw) == 1 and done_nw[0]["cancelled"] is True
            assert _extract_input_events(env.call_log) == []

            # Diagnostic check: equivalent commands WITH 'ПК,' prefix produce identical SendInput
            env.call_log.clear()
            done_pref = await h.send("ПК, кликни 120 80", turn_id="diag-prefixed-click")
            assert done_pref["text"] == "Готово."
            assert _extract_input_events(env.call_log) == [
                "send_input:MOUSE_MOVE(220,210,tag=1193046)",
                "send_input:MOUSE_LEFT_DOWN(tag=1193046)",
                "send_input:MOUSE_LEFT_UP(tag=1193046)",
            ]
        finally:
            await h.aclose()

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# 2. DeepSeek task «нажми кнопку Печать»: consent, new frame/recheck, and
#    refusal on target mutation (title, PID/born, HWND/focus, area, pixels)
# ---------------------------------------------------------------------------
def test_deepseek_print_button_consent_new_frame_and_target_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify exact phrase «нажми кнопку Печать» via loopback 127.0.0.1 DeepSeek:
    - Separate consent review BEFORE any capture or HTTP request.
    - Step 0: observe (#1) -> DeepSeek (#1 click 260,150) -> action review (#2 with preview & point).
    - Step 1: recheck (#2) -> perform(click) -> NEW observe (#3) -> DeepSeek (#2 done).
    - Refusal with 0 SendInput when target changes between observation/approval and execution:
      title, pid, hwnd/focus, area, and pixels.
    """
    monkeypatch.setenv("ASTRA_OFFLINE", "0")

    async def scenario() -> None:
        server = BarrierDeepSeekServer()
        await server.start()
        try:
            env, notepad, notes = _setup_two_window_env(monkeypatch)
            h = _PC07Harness(tmp_path / "ok", env)
            h.services.profile.update(provider="deepseek", model="deepseek-flash")
            h.services.keys.require = Mock(return_value=_FAKE_KEY)

            server.configure(
                responses=[
                    '{"action":"click","x":260,"y":150}',
                    '{"action":"done","text":"Кнопка Печать нажата."}',
                ],
                keep_alive=True,
            )

            review_snapshots: list[dict[str, Any]] = []

            def decide_ok(msg: dict[str, Any]) -> int:
                review_snapshots.append({
                    "preview": msg["preview"],
                    "cloud": msg["cloud"],
                    "point": msg["point"],
                    "description": msg["description"],
                    "http_calls_so_far": len(server.requests),
                    "grabs_so_far": sum(1 for e in env.call_log if e.startswith("grab(")),
                })
                if msg["preview"]:
                    b64 = h.api.pc_preview(msg["token"])
                    assert b64 is not None and b64.startswith("/9j/")
                return 0

            h.decide = decide_ok

            with patch.dict(cloud_ai._BASE, {"deepseek": server.base_url}):
                try:
                    # --- Part A: Full successful flow for «нажми кнопку Печать» ---
                    env.call_log.clear()
                    done = await h.send("нажми кнопку Печать", turn_id="ds-print-ok")
                    inputs = _extract_input_events(env.call_log)
                    grabs = [e for e in env.call_log if e.startswith("grab(")]

                    assert done["cancelled"] is False
                    assert "Кнопка Печать нажата." in done["text"], (done, _format_log(env.call_log))
                    assert len(review_snapshots) == 2
                    # First review = data transfer consent BEFORE any capture or HTTP request
                    assert review_snapshots[0]["preview"] is False
                    assert "DeepSeek" in review_snapshots[0]["cloud"]
                    assert "deepseek-flash" in review_snapshots[0]["cloud"]
                    assert review_snapshots[0]["http_calls_so_far"] == 0
                    assert review_snapshots[0]["grabs_so_far"] == 0
                    # Second review = action confirmation with preview & target point after 1st HTTP call
                    assert review_snapshots[1]["preview"] is True
                    assert review_snapshots[1]["http_calls_so_far"] == 1
                    assert review_snapshots[1]["grabs_so_far"] == 1
                    assert review_snapshots[1]["description"] == "Щёлкнуть (260, 150)"
                    # 3 grabs total: observe #1, recheck #2 (before click), NEW observe #3 (after click)
                    assert grabs == ["grab(hwnd=1001)", "grab(hwnd=1001)", "grab(hwnd=1001)"], grabs
                    # 2 HTTP requests to 127.0.0.1 (step 0 propose + step 1 post-action verification)
                    assert len(server.requests) == 2
                    # Physical click at (100+260, 130+150) = (360, 280)
                    assert inputs == [
                        "send_input:MOUSE_MOVE(360,280,tag=1193046)",
                        "send_input:MOUSE_LEFT_DOWN(tag=1193046)",
                        "send_input:MOUSE_LEFT_UP(tag=1193046)",
                    ], inputs
                    assert _count_hook_pairs(env.call_log) == (4, 4)  # 2 watch blocks (step 0 + step 1)

                    print(
                        "\n[PC07_DEEPSEEK_OK] "
                        + json.dumps({
                            "reviews": len(review_snapshots),
                            "http_requests": len(server.requests),
                            "grabs": len(grabs),
                            "send_input_events": len(inputs),
                        })
                    )

                    # --- Part B: Consent denied -> 0 grabs, 0 HTTP, 0 SendInput ---
                    server.requests.clear()
                    env.call_log.clear()
                    h.decide = lambda msg: None
                    done_deny = await h.send("нажми кнопку Печать", turn_id="ds-print-deny")
                    assert done_deny["text"] == pc_control.STOPPED
                    assert server.requests == []
                    assert [e for e in env.call_log if e.startswith("grab(")] == []
                    assert _extract_input_events(env.call_log) == []
                finally:
                    await h.aclose()

            # --- Part C: Target mutation cases (title, pid, pid_reuse, hwnd, area, field, pixels) -> 0 SendInput ---
            mutation_results: dict[str, str] = {}
            for mutation in ("title", "pid", "pid_reuse", "hwnd", "area", "field", "pixels"):
                env_m, np_m, notes_m = _setup_two_window_env(monkeypatch)
                hm = _PC07Harness(tmp_path / f"mut_{mutation}", env_m)
                hm.services.profile.update(provider="deepseek", model="deepseek-flash")
                hm.services.keys.require = Mock(return_value=_FAKE_KEY)
                server.requests.clear()
                server.configure(
                    responses=[
                        '{"action":"click","x":260,"y":150}',
                        '{"action":"done","text":"Не должно достигаться."}',
                    ],
                    keep_alive=True,
                )

                def decide_mutate(msg: dict[str, Any], kind: str = mutation) -> int:
                    if msg["preview"]:
                        if kind == "title":
                            np_m.title = "Секретный документ — Блокнот"
                        elif kind == "pid":
                            np_m.pid = 9999
                        elif kind == "pid_reuse":
                            # Same PID & HWND, but process create_time changed (PID reuse)
                            np_m.born = 9999.0
                        elif kind == "hwnd":
                            # Target HWND replaced / closed & focus moved to foreign window
                            env_m.close_window(np_m.hwnd)
                            env_m.foreground_hwnd = notes_m.hwnd
                        elif kind == "area":
                            np_m.client_origin = (140, 170)
                            np_m.rect = (140, 140, 940, 740)
                        elif kind == "field":
                            np_m.focus_hwnd = 7999
                        elif kind == "pixels":
                            # Button colour / content changed right at the click target (260, 150)
                            env_m.frame_images[np_m.hwnd] = _make_print_window_frame(
                                (800, 570), button_color=(230, 30, 30)
                            )
                    return 0

                hm.decide = decide_mutate
                with patch.dict(cloud_ai._BASE, {"deepseek": server.base_url}):
                    try:
                        env_m.call_log.clear()
                        done_m = await hm.send("нажми кнопку Печать", turn_id=f"ds-mut-{mutation}")
                        inputs_m = _extract_input_events(env_m.call_log)
                        assert inputs_m == [], (
                            f"Target mutation '{mutation}' allowed SendInput! "
                            f"reply={done_m['text']!r}, inputs={inputs_m!r}, log={_format_log(env_m.call_log)}"
                        )
                        assert "изменил" in done_m["text"].lower(), (mutation, done_m["text"])
                        assert len(server.requests) == 1, f"Mutation '{mutation}' sent extra HTTP request"
                        assert _count_hook_pairs(env_m.call_log)[0] == _count_hook_pairs(env_m.call_log)[1]
                        mutation_results[mutation] = done_m["text"]
                    finally:
                        await hm.aclose()

            print("\n[PC07_DEEPSEEK_MUTATIONS] " + json.dumps(mutation_results, ensure_ascii=False))
        finally:
            await server.stop()

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# 3. Time-to-first-action benchmark (user selection time subtracted)
# ---------------------------------------------------------------------------
def test_time_to_first_action_excluding_user_selection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Measure perf_counter_ns() from command dispatch to first SendInput,
    subtracting user review wait time (N=20 per command category + DeepSeek loopback).
    """
    monkeypatch.setenv("ASTRA_OFFLINE", "1")
    env, notepad, _ = _setup_two_window_env(monkeypatch)
    n_reps = 20

    # Measure raw FakeWin32Env.user.SendInput stub overhead separately
    stub_ns: list[int] = []
    wi_probe = env.make_win_input(tag=0x123456)
    arr = (pc_win_input._Input * 1)(wi_probe._key(13, 0))
    for _ in range(100):
        env.call_log.clear()
        t0 = time.perf_counter_ns()
        wi_probe.user.SendInput(1, arr, 40)
        stub_ns.append(time.perf_counter_ns() - t0)

    local_cases = [
        ("enter", "chat.send", "нажми Enter"),
        ("ctrl_f", "chat.send", "Астра, нажми контрол эф"),
        ("click", "chat.send", "кликни 120 80"),
        ("drag", "chat.send", "перетащи 10 20 в 180 90"),
        ("type_notepad", "chat.send", "в окне Блокнот напечатай Привет"),
        ("scroll_chat", "chat.send", "прокрути вниз"),
        ("scroll_voice", "speech", "Астра, прокрути вниз"),
    ]
    results: dict[str, Any] = {"stub_send_input": _stats_ms(stub_ns)}

    async def scenario() -> None:
        h = _PC07Harness(tmp_path / "local_bench", env)
        try:
            for label, kind, phrase in local_cases:
                net_samples: list[int] = []
                wait_samples: list[int] = []
                total_send_calls = 0
                total_send_events = 0
                total_reviews = 0
                for i in range(n_reps):
                    env.call_log.clear()
                    env._send_seq = 0
                    first_send_ns: list[int] = []

                    def on_first(seq_idx: int, decoded: list[str], sent: int, count: int) -> None:
                        if seq_idx == 0:
                            first_send_ns.append(time.perf_counter_ns())

                    env.on_send_input = on_first
                    t_start = time.perf_counter_ns()
                    done = await h.send(phrase, kind=kind, turn_id=f"bench-{label}-{i}")
                    env.on_send_input = None
                    assert done["text"] == "Готово.", (label, i, done)
                    assert first_send_ns, f"No SendInput recorded for {label}"
                    net_ns = max(0, (first_send_ns[0] - t_start) - h.review_wait_ns)
                    net_samples.append(net_ns)
                    wait_samples.append(h.review_wait_ns)
                    total_send_calls += env._send_seq
                    total_send_events += len(_extract_input_events(env.call_log))
                    total_reviews += len(h.reviews)
                results[label] = {
                    **_stats_ms(net_samples),
                    "user_wait_p50_ms": _stats_ms(wait_samples)["p50_ms"],
                    "send_calls_total": total_send_calls,
                    "send_events_total": total_send_events,
                    "reviews_total": total_reviews,
                }
        finally:
            await h.aclose()

        # Also measure DeepSeek loopback «нажми кнопку Печать» (N=10, user review time subtracted)
        monkeypatch.setenv("ASTRA_OFFLINE", "0")
        server = BarrierDeepSeekServer()
        await server.start()
        ds_net: list[int] = []
        ds_wait: list[int] = []
        ds_send_calls = 0
        ds_http = 0
        ds_grabs = 0
        try:
            h_ds = _PC07Harness(tmp_path / "ds_bench", env)
            h_ds.services.profile.update(provider="deepseek", model="deepseek-flash")
            h_ds.services.keys.require = Mock(return_value=_FAKE_KEY)
            with patch.dict(cloud_ai._BASE, {"deepseek": server.base_url}):
                try:
                    for i in range(10):
                        server.requests.clear()
                        server.configure(
                            responses=[
                                '{"action":"click","x":260,"y":150}',
                                '{"action":"done","text":"Готово."}',
                            ],
                            keep_alive=True,
                        )
                        env.call_log.clear()
                        env._send_seq = 0
                        first_send_ns = []

                        def on_first_ds(seq_idx: int, decoded: list[str], sent: int, count: int) -> None:
                            if seq_idx == 0:
                                first_send_ns.append(time.perf_counter_ns())

                        env.on_send_input = on_first_ds
                        t_start = time.perf_counter_ns()
                        done = await h_ds.send("нажми кнопку Печать", turn_id=f"bench-ds-{i}")
                        env.on_send_input = None
                        assert "Готово." in done["text"], (i, done)
                        assert first_send_ns
                        ds_net.append(max(0, (first_send_ns[0] - t_start) - h_ds.review_wait_ns))
                        ds_wait.append(h_ds.review_wait_ns)
                        ds_send_calls += env._send_seq
                        ds_http += len(server.requests)
                        ds_grabs += sum(1 for e in env.call_log if e.startswith("grab("))
                finally:
                    await h_ds.aclose()
        finally:
            await server.stop()

        results["deepseek_print_loopback"] = {
            **_stats_ms(ds_net),
            "user_wait_p50_ms": _stats_ms(ds_wait)["p50_ms"],
            "send_calls_total": ds_send_calls,
            "http_calls_total": ds_http,
            "grabs_total": ds_grabs,
        }

    asyncio.run(scenario())
    print("\n[PC07_TTFA_METRICS] " + json.dumps(results, ensure_ascii=False))


# ---------------------------------------------------------------------------
# 4. Deterministic cancellation (20 reps EACH for click, type, drag; NO timers)
#    Only release of held keys/buttons (KEY_UP / MOUSE_LEFT_UP) allowed after cancel
# ---------------------------------------------------------------------------
def _is_release_only_event(entry: str) -> bool:
    return (
        entry.startswith("send_input:MOUSE_LEFT_UP(")
        or entry.startswith("send_input:MOUSE_RIGHT_UP(")
        or entry.startswith("send_input:KEY_UP(")
    )


@pytest.mark.parametrize(
    "kind,phrase,trigger_seq,expect_release",
    [
        ("click", "кликни 120 80", 0, False),
        ("type", "в окне Блокнот напечатай Привет", 1, False),
        ("drag", "перетащи 10 20 в 180 90", 1, True),
    ],
)
def test_deterministic_cancel_20x_click_type_drag_only_release_allowed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    phrase: str,
    trigger_seq: int,
    expect_release: bool,
) -> None:
    """20 deterministic cancellations per action (10x explicit Stop via stop_pc_control,
    10x physical user input via FakeWin32Env low-level hook), triggered directly inside
    ``on_send_input`` with ZERO timers.

    Verifies:
    - 0 forbidden SendInput events after cancellation across all 20 repetitions.
    - For drag: mandatory MOUSE_LEFT_UP is sent 20/20 times and is the ONLY post-cancel SendInput.
    - All hooks unhooked and _native workers settled cleanly.
    """
    monkeypatch.setenv("ASTRA_OFFLINE", "1")
    env, _, _ = _setup_two_window_env(monkeypatch)
    cancel_latencies_ns: list[int] = []
    forbidden_total = 0
    releases_total = 0
    sample_logs: dict[str, list[str]] = {}

    async def scenario() -> None:
        nonlocal forbidden_total, releases_total
        h = _PC07Harness(tmp_path / f"cancel_{kind}", env)
        try:
            for i in range(20):
                env.call_log.clear()
                env._send_seq = 0
                mode = "stop_pc_control" if i % 2 == 0 else ("hook_mouse" if i % 4 == 1 else "hook_key")
                # For drag vary between immediate cancel on LEFT_DOWN (seq 1) and mid-drag (seq 3)
                target_seq = (1 if i < 10 else 3) if kind == "drag" else trigger_seq
                triggered = {"done": False, "t0": 0, "marker": ""}

                def on_send(seq_idx: int, decoded: list[str], sent: int, count: int) -> None:
                    if not triggered["done"] and seq_idx == target_seq:
                        triggered["done"] = True
                        marker = f"CANCEL_SIGNAL(rep={i},mode={mode},seq={seq_idx})"
                        triggered["marker"] = marker
                        env.call_log.append(marker)
                        triggered["t0"] = time.perf_counter_ns()
                        if mode == "stop_pc_control":
                            ok = h.api.stop_pc_control()
                            assert ok is True
                        elif mode == "hook_mouse":
                            env.inject_hook_event("mouse", injected=False, tag=0)
                        else:
                            env.inject_hook_event("key", injected=False, tag=0)

                env.on_send_input = on_send
                done = await h.send(phrase, turn_id=f"cancel-{kind}-{i}")
                dt_ns = time.perf_counter_ns() - triggered["t0"]
                env.on_send_input = None

                assert triggered["done"] is True, f"Trigger seq={target_seq} never fired on {kind} rep {i}"
                assert done["text"] == pc_control.STOPPED, (kind, i, mode, done)
                cancel_latencies_ns.append(dt_ns)

                marker_pos = env.call_log.index(triggered["marker"])
                post_cancel_inputs = _extract_input_events(env.call_log[marker_pos + 1 :])
                forbidden = [e for e in post_cancel_inputs if not _is_release_only_event(e)]
                releases = [e for e in post_cancel_inputs if _is_release_only_event(e)]
                forbidden_total += len(forbidden)
                releases_total += len(releases)

                assert forbidden == [], (
                    f"Forbidden SendInput after cancel on {kind} rep {i} ({mode}): "
                    f"{forbidden!r}; full_log={env.call_log!r}"
                )
                if expect_release:
                    assert len(releases) == 1 and releases[0].startswith("send_input:MOUSE_LEFT_UP("), (
                        f"Drag must emit exactly 1 MOUSE_LEFT_UP after cancel; got {post_cancel_inputs!r}"
                    )
                else:
                    assert post_cancel_inputs == [], (
                        f"Expected 0 SendInput after cancel for {kind}; got {post_cancel_inputs!r}"
                    )

                if kind == "type":
                    # Only the first 2 characters ('П', 'р') may have been typed before cancel on seq=1
                    pre_inputs = _extract_input_events(env.call_log[:marker_pos])
                    assert len(pre_inputs) == 4, (pre_inputs, env.call_log)

                inst, unhook = _count_hook_pairs(env.call_log)
                assert inst == 2 and unhook == 2, (kind, i, inst, unhook)
                assert h.services.pc.active is False
                assert h.services.pc._pending is None

                if mode not in sample_logs:
                    sample_logs[mode] = list(env.call_log)
        finally:
            await h.aclose()

    asyncio.run(scenario())

    assert forbidden_total == 0
    summary = {
        "action": kind,
        "reps": 20,
        "forbidden_after_cancel": forbidden_total,
        "releases_after_cancel": releases_total,
        "latency": _stats_ms(cancel_latencies_ns),
    }
    print(f"\n[PC07_CANCEL_20X] {json.dumps(summary, ensure_ascii=False)}")
    print(f"[PC07_CANCEL_LOGS_{kind.upper()}] {json.dumps(sample_logs, ensure_ascii=False)}")


def test_partial_send_input_releases_only_held_keys_on_chord(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When SendInput partially accepts a chord (Ctrl DOWN + F DOWN only), WinInput._press
    must send ONLY KEY_UP for the held keys in reverse order and abort cleanly.
    """
    monkeypatch.setenv("ASTRA_OFFLINE", "1")
    env, _, _ = _setup_two_window_env(monkeypatch)

    async def scenario() -> None:
        h = _PC07Harness(tmp_path / "partial_chord", env)
        try:
            env.call_log.clear()
            env.partial_send_input_queue = [2]  # Only Ctrl DOWN and F DOWN succeed out of 4
            done = await h.send("Астра, нажми контрол эф", turn_id="partial-ctrl-f")
            inputs = _extract_input_events(env.call_log)
            assert "отклонила ввод" in done["text"], (done, env.call_log)
            # First 2 events = Ctrl DOWN, F DOWN; recovery = F UP, Ctrl UP (release only)
            assert inputs == [
                "send_input:KEY_DOWN(vk=17,flags=0x0,tag=1193046)",
                "send_input:KEY_DOWN(vk=70,flags=0x0,tag=1193046)",
                "send_input:KEY_UP(vk=70,flags=0x2,tag=1193046)",
                "send_input:KEY_UP(vk=17,flags=0x2,tag=1193046)",
            ], inputs
            assert _count_hook_pairs(env.call_log) == (2, 2)
        finally:
            await h.aclose()

    asyncio.run(scenario())


def test_cursor_drift_mid_drag_aborts_immediately_and_releases_left_button(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Unlike OpenSky's alignWindowsPointer drift tolerance, Astra enforces 0-pixel
    cursor drift tolerance and must immediately release MOUSE_LEFT_UP on drift mid-drag.
    """
    monkeypatch.setenv("ASTRA_OFFLINE", "1")
    env, _, _ = _setup_two_window_env(monkeypatch)

    async def scenario() -> None:
        h = _PC07Harness(tmp_path / "drift_drag", env)
        try:
            env.call_log.clear()
            env._send_seq = 0
            marker = "DRIFT_INJECTED_AT_STEP_1"

            def on_send(seq_idx: int, decoded: list[str], sent: int, count: int) -> None:
                if seq_idx == 2:  # First intermediate drag MOUSE_MOVE
                    env.call_log.append(marker)
                    env.cursor_override = (env.cursor_pos[0] + 1, env.cursor_pos[1])

            env.on_send_input = on_send
            done = await h.send("перетащи 10 20 в 180 90", turn_id="drag-drift-1px")
            env.on_send_input = None
            env.cursor_override = None

            assert "Положение курсора изменилось" in done["text"], (done, env.call_log)
            pos = env.call_log.index(marker)
            post = _extract_input_events(env.call_log[pos + 1 :])
            assert len(post) == 1 and post[0].startswith("send_input:MOUSE_LEFT_UP("), post
            assert _count_hook_pairs(env.call_log) == (2, 2)
        finally:
            await h.aclose()

    asyncio.run(scenario())
