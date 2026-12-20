"""Order #5 restart & cancellation race suite (Neon 2 · Stop & Repeat Command).

Uses fake window/Win32 driver, fake microphone/STT, synthetic 1920x1080 frames,
temporary profile, and local 127.0.0.1 loopback DeepSeek server.

Strict safety & test rules:
- sys.addaudithook blocks all non-loopback sockets, external DNS, and os.startfile.
- Zero real API keys, zero real OS input/hooks, zero real microphone/screen capture.
- No machine-speed timing thresholds in assertions (timings are measured and printed
  with sample size N alongside the real fake-driver call log and exact cancel point).
"""
from __future__ import annotations

import asyncio
from contextlib import suppress
import json
import os
from pathlib import Path
import sys
import threading
import time
from typing import Any
from unittest.mock import patch

from PIL import ImageGrab
import psutil
import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
PARENT_ROOT = REPO_ROOT.parent
if str(PARENT_ROOT) not in sys.path:
    sys.path.insert(0, str(PARENT_ROOT))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from astra_assistant.app import (  # noqa: E402
    cloud_ai,
    pc_control,
    pc_vision,
    pc_windows,
)
from astra_assistant.app.assistant_services import AssistantServices  # noqa: E402
from astra_assistant.app.pipeline import Pipeline  # noqa: E402

from scripts.bench_google_pc import (  # noqa: E402
    FakeWin32Env,
    MOUSEEVENTF_LEFTUP,
    TARGET_HWND,
    TEST_KEY,
    _DummyMemory,
    _DummySTT,
    _FakePsutilProcess,
    _safety_audit_hook,
    _stats_ns,
)
from scripts.bench_deepseek_pc import make_labeled_window  # noqa: E402
from scripts.bench_google_pc03 import KeepAliveAuditServer  # noqa: E402
from tests.test_google_avatar_controls import (  # noqa: E402
    FakeWebViewWindow,
    LiveTestHarness,
    _ControlledSTT,
    _SilentTTS,
    build_pkg_fake_desktop,
    drain_json_messages,
    open_ws_role,
    wait_for_event,
)


class BarrierDeepSeekServer(KeepAliveAuditServer):
    """Loopback 127.0.0.1 server with per-request release barriers for late-response races."""

    def __init__(self) -> None:
        super().__init__()
        self.barrier_steps: dict[int, tuple[asyncio.Event, asyncio.Event]] = {}

    def set_barrier(self, req_idx: int) -> tuple[asyncio.Event, asyncio.Event]:
        entered = asyncio.Event()
        release = asyncio.Event()
        self.barrier_steps[req_idx] = (entered, release)
        return entered, release

    def configure(self, **kwargs: Any) -> None:
        super().configure(**kwargs)
        self.barrier_steps.clear()

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._next_conn_id += 1
        conn_id = self._next_conn_id
        self.active_connections += 1
        self.total_connections += 1
        self.conn_requests[conn_id] = 0
        try:
            while True:
                try:
                    head = await reader.readuntil(b"\r\n\r\n")
                except (asyncio.IncompleteReadError, ConnectionResetError, OSError):
                    break
                recv_ns = time.perf_counter_ns()
                lines = head.decode("ascii", "replace").splitlines()
                headers: dict[str, str] = {}
                for ln in lines[1:]:
                    if ": " in ln:
                        k, v = ln.split(": ", 1)
                        headers[k.lower()] = v
                content_len = int(headers.get("content-length", "0"))
                body = await reader.readexactly(content_len) if content_len > 0 else b""
                payload = json.loads(body.decode("utf-8")) if body else {}

                req_idx = len(self.requests)
                self.conn_requests[conn_id] += 1
                self.requests.append({
                    "req_idx": req_idx,
                    "conn_id": conn_id,
                    "received_ns": recv_ns,
                    "model": payload.get("model"),
                    "body_bytes": len(body),
                })

                reply_json = self.responses[min(req_idx, len(self.responses) - 1)]
                if req_idx in self.barrier_steps:
                    entered, release = self.barrier_steps[req_idx]
                    entered.set()
                    await release.wait()

                mode = self.step_modes.get(req_idx, self.default_mode)
                if mode == "hang_mid_stream":
                    ev1 = (
                        b"data: "
                        + json.dumps({"choices": [{"index": 0, "delta": {"content": reply_json[:10]}}]},
                                     ensure_ascii=False).encode("utf-8")
                        + b"\n\n: keep-alive\n\n"
                    )
                    chunk = f"{len(ev1):x}\r\n".encode("ascii") + ev1 + b"\r\n"
                    writer.write(
                        b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
                        b"Transfer-Encoding: chunked\r\nConnection: keep-alive\r\n\r\n"
                        + chunk
                    )
                    await writer.drain()
                    self.in_hang.set()
                    await reader.read(1024)
                    break

                mid = max(1, len(reply_json) // 2)
                sse = (
                    b": keep-alive\n\n"
                    + b"data: " + json.dumps(
                        {"choices": [{"index": 0, "delta": {"content": reply_json[:mid]}}]},
                        ensure_ascii=False,
                    ).encode("utf-8") + b"\n\n"
                    + b"data: " + json.dumps(
                        {"choices": [{"index": 0, "delta": {"content": reply_json[mid:]}}]},
                        ensure_ascii=False,
                    ).encode("utf-8") + b"\n\n"
                    + b"data: " + json.dumps(
                        {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
                    ).encode("utf-8") + b"\n\n"
                    + b"data: [DONE]\n\n"
                )
                resp = (
                    f"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
                    f"Content-Length: {len(sse)}\r\nConnection: keep-alive\r\n\r\n"
                ).encode("ascii") + sse
                writer.write(resp)
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionResetError, BrokenPipeError, OSError):
            pass
        finally:
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()
            self.active_connections -= 1


class LoggedFakeDesktop:
    """Wraps build_pkg_fake_desktop with a chronological call log and optional phase barriers."""

    def __init__(self, env: FakeWin32Env) -> None:
        self.env = env
        self.inner = build_pkg_fake_desktop(env)
        self.log: list[tuple[int, str]] = []
        self._lock = threading.Lock()
        self.windows_barrier: tuple[threading.Event, threading.Event] | None = None
        self.focus_barrier: tuple[threading.Event, threading.Event] | None = None

    def record(self, entry: str) -> None:
        with self._lock:
            self.log.append((time.perf_counter_ns(), entry))

    def mark_cancel(self, label: str = "CANCEL_SIGNAL") -> int:
        ts = time.perf_counter_ns()
        with self._lock:
            self.log.append((ts, label))
        return ts

    def watch(self, cancel: threading.Event):
        self.record("watch.enter")
        cm = self.inner.watch(cancel)
        outer = self

        class _LoggedCM:
            def __enter__(self_cm):
                res = cm.__enter__()
                outer.record("watch.active")
                return res

            def __exit__(self_cm, *exc):
                try:
                    return cm.__exit__(*exc)
                finally:
                    outer.record("watch.exit")

        return _LoggedCM()

    def windows(self, *, only: Any = None):
        self.record(f"windows(only={only})")
        if self.windows_barrier is not None:
            entered, release = self.windows_barrier
            self.windows_barrier = None
            entered.set()
            release.wait(timeout=5.0)
        return self.inner.windows(only=only)

    def foreground(self):
        self.record("foreground")
        return self.inner.foreground()

    def check(self, hwnd: int, cancel: threading.Event, *, active: bool = True):
        self.record(f"check(hwnd={hwnd},active={active})")
        return self.inner.check(hwnd, cancel, active=active)

    def focus(self, hwnd: int, cancel: threading.Event):
        self.record(f"focus(hwnd={hwnd})")
        if self.focus_barrier is not None:
            entered, release = self.focus_barrier
            self.focus_barrier = None
            entered.set()
            release.wait(timeout=5.0)
        return self.inner.focus(hwnd, cancel)

    def field(self, hwnd: int):
        return self.inner.field(hwnd)

    def area(self, hwnd: int):
        self.record(f"area(hwnd={hwnd})")
        return self.inner.area(hwnd)

    def capture(self, hwnd: int, cancel: threading.Event):
        self.record(f"capture(hwnd={hwnd})")
        return self.inner.capture(hwnd, cancel)

    def perform(self, action: dict[str, Any], hwnd: int, area: tuple, cancel: threading.Event):
        self.record(f"perform.start({action.get('action')},x={action.get('x')},y={action.get('y')})")
        try:
            res = self.inner.perform(action, hwnd, area, cancel)
            self.record(f"perform.done({action.get('action')})")
            return res
        except BaseException as exc:
            self.record(f"perform.abort({type(exc).__name__})")
            raise


# ---------------------------------------------------------------------------
# 1. Cancel during pc.review + immediate second command (with & without stop)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("explicit_stop", [False, True])
def test_cancel_during_review_and_immediate_restart_runs_second_task(
    tmp_path: Path, explicit_stop: bool
) -> None:
    async def _exercise() -> None:
        avatar_win = FakeWebViewWindow("avatar")
        dash_win = FakeWebViewWindow("dashboard")
        with LiveTestHarness(tmp_path, avatar_win=avatar_win, dashboard_win=dash_win) as h:
            assert h.bridge is not None and h.runtime is not None
            env = FakeWin32Env(1920, 1080)
            desk = LoggedFakeDesktop(env)
            h.runtime.services.pc.driver_factory = lambda: desk

            cfg = h.bridge.get_ws_config()
            av_ws = await open_ws_role(cfg["url"], cfg["token"], "avatar")
            db_ws = await open_ws_role(cfg["url"], cfg["token"], "dashboard")
            try:
                with patch.object(psutil, "Process", side_effect=_FakePsutilProcess):
                    r1 = h.bridge.process_user_message("ПК, клик 120 80")
                    id1 = r1["id"]
                    rev1 = await wait_for_event(db_ws, lambda m: m["type"] == "pc.review", timeout=4.0)
                    tok1 = rev1["token"]

                    # Cancel task 1 and IMMEDIATELY submit task 2 without waiting
                    desk.mark_cancel("CANCEL_TASK1_START_TASK2")
                    if explicit_stop:
                        assert h.bridge.stop_pc_control() is True
                    r2 = h.bridge.process_user_message("ПК, клик 400 300")
                    id2 = r2["id"]

                    # Task 2 must NOT fail with "Предыдущая команда ПК ещё останавливается"
                    # and must reach its own pc.review card.
                    db_seen: list[dict[str, Any]] = []
                    rev2: dict[str, Any] | None = None
                    done2: dict[str, Any] | None = None
                    deadline = time.perf_counter() + 4.0
                    while time.perf_counter() < deadline:
                        msg = await wait_for_event(
                            db_ws,
                            lambda m: m["type"] in {"pc.review", "chat.done"},
                            timeout=max(0.2, deadline - time.perf_counter()),
                            collected=db_seen,
                        )
                        if msg["type"] == "pc.review" and msg.get("id") == id2:
                            rev2 = msg
                            break
                        if msg["type"] == "chat.done" and msg.get("id") == id2:
                            done2 = msg
                            break

                    assert rev2 is not None, (
                        f"Task 2 failed to reach pc.review after immediate restart (explicit_stop={explicit_stop}). "
                        f"done2={done2!r}, seen={db_seen!r}"
                    )
                    tok2 = rev2["token"]
                    assert tok2 != tok1
                    # Old token from Task 1 MUST NOT approve Task 2
                    assert h.bridge.resolve_pc_review(tok1, 0) is False
                    assert len(env.events) == 0

                    # While Task 2 is waiting on pc.review, avatar state MUST remain active=True
                    assert h.bridge.get_avatar_pc_state()["active"] is True
                    av_mid = await drain_json_messages(av_ws, timeout=0.2)
                    active_mid = [
                        m["controls"]["active"]
                        for m in av_mid
                        if m["type"] == "avatar.overlay" and "active" in m.get("controls", {})
                    ]
                    assert active_mid and active_mid[-1] is True, (
                        f"Task 1 completion overwrote Task 2 avatar active status! active_mid={active_mid!r}"
                    )

                    # Approve Task 2 -> only Task 2's click (400, 300) executes
                    assert h.bridge.resolve_pc_review(tok2, 0) is True
                    done2 = await wait_for_event(
                        db_ws, lambda m: m["type"] == "chat.done" and m.get("id") == id2, timeout=4.0
                    )
                    assert done2["text"] == "Готово."
                    assert env.cursor_pos == (400, 300)
                    assert env.foreign_window_inputs == 0
                    assert h.bridge.get_avatar_pc_state()["active"] is False
                    assert any(m["type"] == "chat.done" and m.get("id") == id1 for m in db_seen)
            finally:
                await av_ws.close()
                await db_ws.close()

    asyncio.run(_exercise())


# ---------------------------------------------------------------------------
# 2. Cancel during DeepSeek stream wait + immediate second PC command
# ---------------------------------------------------------------------------

def test_cancel_during_deepseek_wait_and_immediate_restart_runs_second_task(tmp_path: Path) -> None:
    async def _exercise() -> None:
        server = BarrierDeepSeekServer()
        await server.start()
        img = make_labeled_window(1920, 1080, mode="mixed")
        try:
            avatar_win = FakeWebViewWindow("avatar")
            dash_win = FakeWebViewWindow("dashboard")
            with LiveTestHarness(tmp_path, avatar_win=avatar_win, dashboard_win=dash_win) as h:
                assert h.bridge is not None and h.runtime is not None
                h.runtime.services.profile["provider"] = "deepseek"
                h.runtime.services.profile["model"] = "deepseek-flash"

                env = FakeWin32Env(1920, 1080)
                desk = LoggedFakeDesktop(env)
                h.runtime.services.pc.driver_factory = lambda: desk

                cfg = h.bridge.get_ws_config()
                av_ws = await open_ws_role(cfg["url"], cfg["token"], "avatar")
                db_ws = await open_ws_role(cfg["url"], cfg["token"], "dashboard")
                pre_imgs = [img.copy() for _ in range(4)]
                try:
                    server.configure(
                        responses=['{"action":"click","x":111,"y":111}'],
                        default_mode="hang_mid_stream",
                        keep_alive=True,
                    )
                    with (
                        patch.dict(os.environ, {"ASTRA_OFFLINE": "0"}),
                        patch.dict(cloud_ai._BASE, {"deepseek": server.base_url}),
                        patch.object(h.runtime.services.keys, "require", return_value=TEST_KEY),
                        patch.object(ImageGrab, "grab", side_effect=lambda *_a, **_kw: pre_imgs.pop()),
                        patch.object(psutil, "Process", side_effect=_FakePsutilProcess),
                    ):
                        r1 = h.bridge.process_user_message("ПК, найди кнопку Печать")
                        id1 = r1["id"]
                        rev1 = await wait_for_event(db_ws, lambda m: m["type"] == "pc.review", timeout=4.0)
                        assert h.bridge.resolve_pc_review(rev1["token"], 0) is True
                        await asyncio.wait_for(server.in_hang.wait(), timeout=4.0)
                        await asyncio.sleep(0.01)

                        # Task 1 is hanging mid-stream in DeepSeek. Immediately start Task 2!
                        desk.mark_cancel("CANCEL_DEEPSEEK_START_TASK2")
                        r2 = h.bridge.process_user_message("ПК, клик 520 340")
                        id2 = r2["id"]

                        rev2: dict[str, Any] | None = None
                        done2: dict[str, Any] | None = None
                        seen: list[dict[str, Any]] = []
                        deadline = time.perf_counter() + 5.0
                        while time.perf_counter() < deadline:
                            msg = await wait_for_event(
                                db_ws,
                                lambda m: m["type"] in {"pc.review", "chat.done"},
                                timeout=max(0.2, deadline - time.perf_counter()),
                                collected=seen,
                            )
                            if msg["type"] == "pc.review" and msg.get("id") == id2:
                                rev2 = msg
                                break
                            if msg["type"] == "chat.done" and msg.get("id") == id2:
                                done2 = msg
                                break

                        assert rev2 is not None, (
                            f"Task 2 failed after cancelling hung DeepSeek Task 1! done2={done2!r}, seen={seen!r}"
                        )
                        assert await server.wait_zero_connections(2.0) == 0
                        assert len(env.events) == 0

                        assert h.bridge.resolve_pc_review(rev2["token"], 0) is True
                        done2 = await wait_for_event(
                            db_ws, lambda m: m["type"] == "chat.done" and m.get("id") == id2, timeout=4.0
                        )
                        assert done2["text"] == "Готово."
                        assert env.cursor_pos == (520, 340)
                        assert env.foreign_window_inputs == 0
                        assert any(m["type"] == "chat.done" and m.get("id") == id1 for m in seen)
                finally:
                    for leftover in pre_imgs:
                        leftover.close()
                    await av_ws.close()
                    await db_ws.close()
        finally:
            img.close()
            await server.stop()

    asyncio.run(_exercise())


# ---------------------------------------------------------------------------
# 3. Cancel during blocked native Win32 barrier: safe reject then clean recovery
# ---------------------------------------------------------------------------

def test_cancel_during_native_barrier_blocks_overlap_and_recovers_cleanly(tmp_path: Path) -> None:
    async def _exercise() -> None:
        avatar_win = FakeWebViewWindow("avatar")
        dash_win = FakeWebViewWindow("dashboard")
        with LiveTestHarness(tmp_path, avatar_win=avatar_win, dashboard_win=dash_win) as h:
            assert h.bridge is not None and h.runtime is not None
            env = FakeWin32Env(1920, 1080)
            desk = LoggedFakeDesktop(env)
            h.runtime.services.pc.driver_factory = lambda: desk

            cfg = h.bridge.get_ws_config()
            av_ws = await open_ws_role(cfg["url"], cfg["token"], "avatar")
            db_ws = await open_ws_role(cfg["url"], cfg["token"], "dashboard")
            try:
                entered = threading.Event()
                release = threading.Event()
                desk.focus_barrier = (entered, release)

                with patch.object(psutil, "Process", side_effect=_FakePsutilProcess):
                    r1 = h.bridge.process_user_message("ПК, клик 120 80")
                    id1 = r1["id"]
                    rev1 = await wait_for_event(db_ws, lambda m: m["type"] == "pc.review", timeout=4.0)
                    assert h.bridge.resolve_pc_review(rev1["token"], 0) is True
                    assert await asyncio.to_thread(entered.wait, 4.0)

                    # Native focus() thread is blocked at barrier; cancel Task 1 now
                    env.cancel_event = h.runtime.services.pc._stop
                    desk.mark_cancel("CANCEL_WHILE_FOCUS_BLOCKED")
                    assert h.bridge.stop_pc_control() is True
                    done1 = await wait_for_event(
                        db_ws, lambda m: m["type"] == "chat.done" and m.get("id") == id1, timeout=4.0
                    )
                    assert pc_control.STOPPED in done1["text"]

                    # While native worker is STILL blocked, Task 2 MUST refuse safely (no concurrent Win32)
                    r2 = h.bridge.process_user_message("ПК, клик 250 250")
                    id2 = r2["id"]
                    done2 = await wait_for_event(
                        db_ws, lambda m: m["type"] == "chat.done" and m.get("id") == id2, timeout=4.0
                    )
                    assert "ещё останавливается" in done2["text"]
                    assert len(env.events) == 0

                    # Release native barrier: Task 1 MUST NOT execute perform() after cancel
                    release.set()
                    native = h.runtime.services.pc._native
                    if native is not None:
                        deadline = time.perf_counter() + 4.0
                        while not native.done() and time.perf_counter() < deadline:
                            await asyncio.sleep(0.01)
                        assert native.done(), "Native worker did not finish after barrier release"
                    await asyncio.sleep(0.05)
                    assert len(env.events) == 0
                    assert env.actions_after_cancel_non_cleanup == 0

                    # Now Task 3 succeeds cleanly
                    env.cancel_event = None
                    r3 = h.bridge.process_user_message("ПК, клик 600 420")
                    id3 = r3["id"]
                    rev3 = await wait_for_event(
                        db_ws, lambda m: m["type"] == "pc.review" and m.get("id") == id3, timeout=4.0
                    )
                    assert h.bridge.resolve_pc_review(rev3["token"], 0) is True
                    done3 = await wait_for_event(
                        db_ws, lambda m: m["type"] == "chat.done" and m.get("id") == id3, timeout=4.0
                    )
                    assert done3["text"] == "Готово."
                    assert env.cursor_pos == (600, 420)
            finally:
                release.set()
                await av_ws.close()
                await db_ws.close()

    asyncio.run(_exercise())


# ---------------------------------------------------------------------------
# 4. Late STT result after mic stop & rapid mic restart (both wake modes)
# ---------------------------------------------------------------------------

def test_late_stt_result_after_mic_stop_and_rapid_mic_restart_is_ignored(tmp_path: Path) -> None:
    async def _exercise() -> None:
        # Part A: wake_only=True (_recognize_address) — stop + immediate restart before STT returns
        stt_entered_a = threading.Event()
        stt_release_a = threading.Event()

        class _ThreadBarrierSTT:
            def __init__(self, text: str, entered: threading.Event, release: threading.Event, *, fail: bool = False):
                self._text = text
                self._entered = entered
                self._release = release
                self._fail = fail

            async def transcribe(self, pcm: bytes, sample_rate: int = 16000) -> str:
                self._entered.set()
                await asyncio.to_thread(self._release.wait, 4.0)
                if self._fail:
                    raise RuntimeError("stt boom")
                return self._text

        stt_a = _ThreadBarrierSTT("Астра, ПК, клик 111 111", stt_entered_a, stt_release_a)
        avatar_win = FakeWebViewWindow("avatar")
        dash_win = FakeWebViewWindow("dashboard")
        with LiveTestHarness(tmp_path / "a", avatar_win=avatar_win, dashboard_win=dash_win, stt=stt_a) as h:
            assert h.bridge is not None and h.runtime is not None
            h.runtime.services.profile["wake_only"] = True
            env = FakeWin32Env(1920, 1080)
            desk = LoggedFakeDesktop(env)
            h.runtime.services.pc.driver_factory = lambda: desk

            cfg = h.bridge.get_ws_config()
            av_ws = await open_ws_role(cfg["url"], cfg["token"], "avatar")
            db_ws = await open_ws_role(cfg["url"], cfg["token"], "dashboard")
            try:
                assert h.bridge.toggle_offline_stt(True) is True
                h.runtime.loop.call_soon_threadsafe(
                    h.runtime.handle, {"type": "speech", "vad_ms": 100.0}, b"\x00\x01" * 160
                )
                assert await asyncio.to_thread(stt_entered_a.wait, 3.0)

                # Stop mic AND immediately restart mic (generation increments, capture_running becomes True again!)
                assert h.bridge.toggle_offline_stt(False) is True
                assert h.bridge.toggle_offline_stt(True) is True
                stt_release_a.set()

                db_after = await drain_json_messages(db_ws, timeout=0.35)
                assert not any(m["type"] == "pc.review" for m in db_after), f"Late wake STT opened pc.review: {db_after}"
                assert len(env.events) == 0

                # Also verify audio.error during STT does NOT emit false mic: True on avatar
                stt_entered_err = threading.Event()
                stt_release_err = threading.Event()
                h.runtime.local._stt = _ThreadBarrierSTT("", stt_entered_err, stt_release_err, fail=True)
                await drain_json_messages(av_ws, timeout=0.15)
                h.runtime.loop.call_soon_threadsafe(
                    h.runtime.handle, {"type": "speech", "vad_ms": 100.0}, b"\x00\x01" * 160
                )
                assert await asyncio.to_thread(stt_entered_err.wait, 3.0)
                # Simulate microphone disconnect (audio.error)
                h.capture.running = False
                h.runtime.loop.call_soon_threadsafe(
                    h.runtime.handle, {"type": "audio.error", "message": "Микрофон отключён"}, b""
                )
                await wait_for_event(
                    av_ws, lambda m: m.get("controls") == {"mic": False}, timeout=3.0
                )
                stt_release_err.set()
                av_err_tail = await drain_json_messages(av_ws, timeout=0.35)
                mic_after_err = [
                    m["controls"]["mic"]
                    for m in av_err_tail
                    if m["type"] == "avatar.overlay" and "mic" in m.get("controls", {})
                ]
                assert True not in mic_after_err, (
                    f"DEFECT (app/runtime.py:199): after audio.error + STT exception, avatar got false mic=True: "
                    f"{mic_after_err!r}"
                )
            finally:
                stt_release_a.set()
                await av_ws.close()
                await db_ws.close()

        # Part B: wake_only=False (Pipeline.run buffered STT) — mic stopped BEFORE STT starts
        #         and queued speech event after stop+restart
        stt_entered_b = threading.Event()
        stt_release_b = threading.Event()
        stt_b = _ThreadBarrierSTT("Астра, ПК, клик 111 111", stt_entered_b, stt_release_b)
        with LiveTestHarness(tmp_path / "b", avatar_win=FakeWebViewWindow("avatar"),
                             dashboard_win=FakeWebViewWindow("dashboard"), stt=stt_b) as h:
            assert h.bridge is not None and h.runtime is not None
            h.runtime.services.profile["wake_only"] = False
            env = FakeWin32Env(1920, 1080)
            desk = LoggedFakeDesktop(env)
            h.runtime.services.pc.driver_factory = lambda: desk

            cfg = h.bridge.get_ws_config()
            av_ws = await open_ws_role(cfg["url"], cfg["token"], "avatar")
            db_ws = await open_ws_role(cfg["url"], cfg["token"], "dashboard")
            try:
                assert h.bridge.toggle_offline_stt(True) is True
                await wait_for_event(av_ws, lambda m: m.get("controls") == {"mic": True}, timeout=2.0)

                # Start buffered speech turn, wait for it to enter STT
                h.runtime.loop.call_soon_threadsafe(
                    h.runtime.handle, {"type": "speech", "vad_ms": 90.0}, b"\x00\x01" * 160
                )
                assert await asyncio.to_thread(stt_entered_b.wait, 3.0)

                # Stop mic AND immediately restart mic before STT releases
                assert h.bridge.toggle_offline_stt(False) is True
                assert h.bridge.toggle_offline_stt(True) is True
                stt_release_b.set()

                db_after_b = await drain_json_messages(db_ws, timeout=0.35)
                assert not any(m["type"] == "pc.review" for m in db_after_b), (
                    f"Late buffered speech opened pc.review after mic stop+restart: {db_after_b!r}"
                )
                assert len(env.events) == 0

                # Also verify calling Pipeline.run with pcm when mic is already OFF does NOT emit false mic=True
                assert h.bridge.toggle_offline_stt(False) is True
                await drain_json_messages(av_ws, timeout=0.2)
                assert h.runtime.core.capture_running() is False

                stt_quick = _ControlledSTT(text="Астра, ПК, клик 111 111")
                h.runtime.pipeline.stt = stt_quick
                with suppress(asyncio.CancelledError):
                    await h.runtime.pipeline.run("late-pcm-off", 99, pcm=b"\x00\x01" * 160)

                av_off = await drain_json_messages(av_ws, timeout=0.25)
                mic_off_seq = [
                    m["controls"]["mic"]
                    for m in av_off
                    if m["type"] == "avatar.overlay" and "mic" in m.get("controls", {})
                ]
                assert True not in mic_off_seq, (
                    f"DEFECT (app/pipeline.py:339): Pipeline.run with pcm emitted false controls.mic=True "
                    f"while microphone was OFF: {mic_off_seq!r}"
                )
            finally:
                stt_release_b.set()
                await av_ws.close()
                await db_ws.close()

    asyncio.run(_exercise())


# ---------------------------------------------------------------------------
# 5. Late DeepSeek model response after cancel never opens review or sends input
# ---------------------------------------------------------------------------

def test_late_model_response_after_cancel_never_triggers_review_or_input(tmp_path: Path) -> None:
    async def _exercise() -> None:
        server = BarrierDeepSeekServer()
        await server.start()
        img = make_labeled_window(1920, 1080, mode="mixed")
        try:
            avatar_win = FakeWebViewWindow("avatar")
            dash_win = FakeWebViewWindow("dashboard")
            with LiveTestHarness(tmp_path, avatar_win=avatar_win, dashboard_win=dash_win) as h:
                assert h.bridge is not None and h.runtime is not None
                h.runtime.services.profile["provider"] = "deepseek"
                h.runtime.services.profile["model"] = "deepseek-flash"

                env = FakeWin32Env(1920, 1080)
                desk = LoggedFakeDesktop(env)
                h.runtime.services.pc.driver_factory = lambda: desk

                cfg = h.bridge.get_ws_config()
                av_ws = await open_ws_role(cfg["url"], cfg["token"], "avatar")
                db_ws = await open_ws_role(cfg["url"], cfg["token"], "dashboard")
                pre_imgs = [img.copy() for _ in range(8)]
                try:
                    # Request 0 (Task 1) blocked at server barrier; Request 1 (Task 2) returns (555, 444);
                    # Request 2 (Task 2 step 1) returns done.
                    server.configure(
                        responses=[
                            '{"action":"click","x":111,"y":111}',
                            '{"action":"click","x":555,"y":444}',
                            '{"action":"done","text":"Вторая задача выполнена."}',
                        ],
                        keep_alive=True,
                    )
                    req0_entered, req0_release = server.set_barrier(0)

                    with (
                        patch.dict(os.environ, {"ASTRA_OFFLINE": "0"}),
                        patch.dict(cloud_ai._BASE, {"deepseek": server.base_url}),
                        patch.object(h.runtime.services.keys, "require", return_value=TEST_KEY),
                        patch.object(ImageGrab, "grab", side_effect=lambda *_a, **_kw: pre_imgs.pop()),
                        patch.object(psutil, "Process", side_effect=_FakePsutilProcess),
                    ):
                        # Start Task 1 -> approve cloud consent -> hits req 0 barrier
                        r1 = h.bridge.process_user_message("ПК, первая облачная задача")
                        id1 = r1["id"]
                        rev1_c = await wait_for_event(db_ws, lambda m: m["type"] == "pc.review", timeout=4.0)
                        assert h.bridge.resolve_pc_review(rev1_c["token"], 0) is True
                        await asyncio.wait_for(req0_entered.wait(), timeout=4.0)

                        # Cancel Task 1 AND start Task 2 immediately
                        desk.mark_cancel("CANCEL_BEFORE_LATE_MODEL_REPLY")
                        r2 = h.bridge.process_user_message("ПК, вторая облачная задача")
                        id2 = r2["id"]

                        # Wait for Task 2's consent card and approve it
                        rev2_c = await wait_for_event(
                            db_ws,
                            lambda m: m["type"] == "pc.review" and m.get("id") == id2,
                            timeout=4.0,
                        )
                        assert h.bridge.resolve_pc_review(rev2_c["token"], 0) is True

                        # Release Task 1's late model response NOW while Task 2 is running!
                        req0_release.set()

                        # Wait for Task 2's action preview card
                        rev2_a = await wait_for_event(
                            db_ws,
                            lambda m: m["type"] == "pc.review" and m.get("id") == id2 and m.get("preview") is True,
                            timeout=5.0,
                        )
                        # Must be Task 2's coordinates (555, 444), NEVER Task 1's late (111, 111)
                        assert "555" in rev2_a["description"] and "444" in rev2_a["description"], (
                            f"Unexpected action description: {rev2_a}"
                        )
                        assert "111" not in rev2_a["description"]
                        assert h.bridge.resolve_pc_review(rev2_a["token"], 0) is True

                        done2 = await wait_for_event(
                            db_ws, lambda m: m["type"] == "chat.done" and m.get("id") == id2, timeout=5.0
                        )
                        assert "Выполнено действий — 1." in done2["text"]
                        assert await server.wait_zero_connections(2.0) == 0
                        # Only 1 click (3 INPUT records: MOVE, LEFTDOWN, LEFTUP) at scaled (555, 444), zero at (111, 111)
                        assert len(env.events) == 3
                        assert env.cursor_pos != (111, 111)
                        assert env.foreign_window_inputs == 0

                        # Part B: model finishes propose() at the exact instant of stop_pc_control()
                        env.reset_counters()
                        orig_propose = pc_vision.propose

                        async def racing_propose(*a: Any, **kw: Any) -> dict[str, Any]:
                            res = await orig_propose(*a, **kw)
                            # Simulate stop arriving right as propose() returns its parsed action
                            h.bridge.stop_pc_control()
                            return res

                        server.configure(
                            responses=['{"action":"click","x":111,"y":111}'],
                            keep_alive=True,
                        )
                        with patch.object(pc_vision, "propose", side_effect=racing_propose):
                            r3 = h.bridge.process_user_message("ПК, гонка возврата модели")
                            id3 = r3["id"]
                            rev3_c = await wait_for_event(
                                db_ws, lambda m: m["type"] == "pc.review" and m.get("id") == id3, timeout=4.0
                            )
                            assert h.bridge.resolve_pc_review(rev3_c["token"], 0) is True
                            db_r3: list[dict[str, Any]] = []
                            done3 = await wait_for_event(
                                db_ws,
                                lambda m: m["type"] == "chat.done" and m.get("id") == id3,
                                timeout=4.0,
                                collected=db_r3,
                            )
                        assert pc_control.STOPPED in done3["text"]
                        assert not any(m["type"] == "pc.review" and m.get("preview") for m in db_r3)
                        assert len(env.events) == 0
                finally:
                    req0_release.set()
                    for leftover in pre_imgs:
                        leftover.close()
                    await av_ws.close()
                    await db_ws.close()
        finally:
            img.close()
            await server.stop()

    asyncio.run(_exercise())


# ---------------------------------------------------------------------------
# 6. First card token rejected immediately after chat switch (new_conversation)
# ---------------------------------------------------------------------------

def test_first_card_token_rejected_immediately_after_chat_switch(tmp_path: Path) -> None:
    """Reproduces race where new_conversation() returns before loop runs _cancel_dialogue,
    allowing an immediate resolve_pc_review(token1, 0) from Chat 1 to slip through!
    """
    async def _exercise() -> None:
        avatar_win = FakeWebViewWindow("avatar")
        dash_win = FakeWebViewWindow("dashboard")
        with LiveTestHarness(tmp_path, avatar_win=avatar_win, dashboard_win=dash_win) as h:
            assert h.bridge is not None and h.runtime is not None
            env = FakeWin32Env(1920, 1080)
            desk = LoggedFakeDesktop(env)
            h.runtime.services.pc.driver_factory = lambda: desk

            cfg = h.bridge.get_ws_config()
            db_ws = await open_ws_role(cfg["url"], cfg["token"], "dashboard")
            try:
                with patch.object(psutil, "Process", side_effect=_FakePsutilProcess):
                    r1 = h.bridge.process_user_message("ПК, клик 120 80")
                    id1 = r1["id"]
                    rev1 = await wait_for_event(
                        db_ws, lambda m: m["type"] == "pc.review" and m.get("id") == id1, timeout=4.0
                    )
                    token1 = rev1["token"]

                    # Hold Runtime's event loop on a brief barrier so async _cancel_dialogue
                    # cannot run before our synchronous resolve_pc_review(token1, 0) call!
                    loop_paused = threading.Event()
                    loop_resume = threading.Event()

                    def pause_loop() -> None:
                        loop_paused.set()
                        loop_resume.wait(timeout=3.0)

                    h.runtime.loop.call_soon_threadsafe(pause_loop)
                    assert await asyncio.to_thread(loop_paused.wait, 3.0)

                    try:
                        # Switch chat synchronously while event loop is busy
                        assert h.bridge.new_conversation([], "chat-2") is True
                        # Immediately attempt to approve Chat 1's card token!
                        accepted = h.bridge.resolve_pc_review(token1, 0)
                        preview_leaked = h.bridge.pc_preview(token1)
                    finally:
                        loop_resume.set()

                    assert accepted is False, (
                        "DEFECT (app/runtime.py:166 & app/pc_control.py:104,235): "
                        "resolve_pc_review(token1, 0) returned True immediately after new_conversation()!"
                    )
                    assert preview_leaked is None

                    done1 = await wait_for_event(
                        db_ws, lambda m: m["type"] == "chat.done" and m.get("id") == id1, timeout=4.0
                    )
                    assert done1.get("cancelled") is True or pc_control.STOPPED in done1.get("text", "")
                    assert len(env.events) == 0, f"Chat 1 action executed after chat switch! events={env.events!r}"

                    # Now Chat 2 runs cleanly with its own token
                    r2 = h.bridge.process_user_message("ПК, клик 330 220")
                    id2 = r2["id"]
                    rev2 = await wait_for_event(
                        db_ws, lambda m: m["type"] == "pc.review" and m.get("id") == id2, timeout=4.0
                    )
                    token2 = rev2["token"]
                    assert token2 != token1
                    assert h.bridge.resolve_pc_review(token1, 0) is False
                    assert h.bridge.resolve_pc_review(token2, 0) is True
                    done2 = await wait_for_event(
                        db_ws, lambda m: m["type"] == "chat.done" and m.get("id") == id2, timeout=4.0
                    )
                    assert done2["text"] == "Готово."
                    assert env.cursor_pos == (330, 220)
            finally:
                await db_ws.close()

    asyncio.run(_exercise())


# ---------------------------------------------------------------------------
# 7. Task 1 finishing while Task 2 is active must not clobber avatar active=True
# ---------------------------------------------------------------------------

def test_first_task_finishing_while_second_task_active_keeps_avatar_active_true(tmp_path: Path) -> None:
    """Barrier test directly exercising Pipeline.run overlap when Task 1 exits pc.run
    right after Task 2 entered the PC branch (before Task 2 sets pc._stop).
    """
    async def _exercise() -> None:
        events: list[dict[str, Any]] = []

        class _CaptureCore:
            def publish(self, raw: str) -> None:
                events.append(json.loads(raw))

            def capture_running(self) -> bool:
                return False

            def write_pcm(self, epoch: int, pcm: bytes, rate: int) -> bool:
                return True

            def cancel_playback(self, epoch: int) -> bool:
                return True

        services = AssistantServices(root=tmp_path)
        pipe = Pipeline(_CaptureCore(), _DummySTT(), _SilentTTS(), services, _DummyMemory(),
                        fast_path=services.action, services=services)
        pipe.avatar_controls = True

        t1_done_gate = asyncio.Event()
        t2_entered_pc = asyncio.Event()
        t2_release = asyncio.Event()
        call_num = 0

        async def stub_pc_run(query: str, *_a: Any, **_kw: Any) -> str:
            nonlocal call_num
            call_num += 1
            if call_num == 1:
                # Task 1 exits ONLY AFTER Task 2 has already entered Pipeline's PC branch
                await t2_entered_pc.wait()
                return pc_control.STOPPED
            # Task 2 has entered pc.run (pc.active is still False until pc._stop is set!)
            t2_entered_pc.set()
            await t1_done_gate.wait()
            await t2_release.wait()
            return "Готово."

        with patch.object(services.pc, "run", side_effect=stub_pc_run):
            task1 = asyncio.create_task(pipe.run("t1", 1, text="ПК, клик 10 10"))
            await asyncio.sleep(0)
            task2 = asyncio.create_task(pipe.run("t2", 2, text="ПК, клик 20 20"))
            await asyncio.wait_for(t2_entered_pc.wait(), timeout=3.0)
            # Let Task 1 run its `finally:` while Task 2 is active in PC branch
            await asyncio.wait_for(task1, timeout=3.0)
            t1_done_gate.set()

            active_while_t2_running = [
                e["controls"]["active"]
                for e in events
                if e["type"] == "avatar.overlay" and "active" in e.get("controls", {})
            ]
            assert active_while_t2_running and active_while_t2_running[-1] is True, (
                f"DEFECT (app/pipeline.py:384): Task 1's finally emitted controls.active=False "
                f"while Task 2 was already active! sequence={active_while_t2_running!r}"
            )

            t2_release.set()
            await asyncio.wait_for(task2, timeout=3.0)

        active_after_both = [
            e["controls"]["active"]
            for e in events
            if e["type"] == "avatar.overlay" and "active" in e.get("controls", {})
        ]
        assert active_after_both[-1] is False
        await services.aclose()

    asyncio.run(_exercise())


# ---------------------------------------------------------------------------
# 8. Avatar WebSocket disconnect during rapid restart: no stale events & clean resync
# ---------------------------------------------------------------------------

def test_avatar_disconnect_during_rapid_restart_drops_stale_events_and_resyncs(tmp_path: Path) -> None:
    async def _exercise() -> None:
        avatar_win = FakeWebViewWindow("avatar")
        dash_win = FakeWebViewWindow("dashboard")
        with LiveTestHarness(tmp_path, avatar_win=avatar_win, dashboard_win=dash_win) as h:
            assert h.bridge is not None and h.runtime is not None
            env = FakeWin32Env(1920, 1080)
            desk = LoggedFakeDesktop(env)
            h.runtime.services.pc.driver_factory = lambda: desk

            cfg = h.bridge.get_ws_config()
            db_ws = await open_ws_role(cfg["url"], cfg["token"], "dashboard")
            av_ws1 = await open_ws_role(cfg["url"], cfg["token"], "avatar")
            try:
                with patch.object(psutil, "Process", side_effect=_FakePsutilProcess):
                    # Task 1 starts while avatar #1 is connected
                    assert h.bridge.toggle_offline_stt(True) is True
                    r1 = h.bridge.process_user_message("ПК, клик 100 100")
                    await wait_for_event(
                        db_ws, lambda m: m["type"] == "pc.review" and m.get("id") == r1["id"], timeout=4.0
                    )
                    await wait_for_event(
                        av_ws1, lambda m: m.get("controls") == {"active": True}, timeout=3.0
                    )

                    # Drop avatar connection #1
                    await av_ws1.close()
                    await asyncio.sleep(0.05)

                    # Perform rapid restarts while avatar is offline:
                    # Cancel Task 1 -> start Task 2 -> cancel Task 2 -> flip mic -> start Task 3
                    assert h.bridge.stop_pc_control() is True
                    r2 = h.bridge.process_user_message("ПК, клик 200 200")
                    rev2 = await wait_for_event(
                        db_ws, lambda m: m["type"] == "pc.review" and m.get("id") == r2["id"], timeout=4.0
                    )
                    tok2 = rev2["token"]
                    assert h.bridge.stop_pc_control() is True
                    assert h.bridge.toggle_offline_stt(False) is True
                    assert h.bridge.toggle_offline_stt(True) is True

                    r3 = h.bridge.process_user_message("ПК, клик 350 250")
                    rev3 = await wait_for_event(
                        db_ws, lambda m: m["type"] == "pc.review" and m.get("id") == r3["id"], timeout=4.0
                    )
                    tok3 = rev3["token"]

                    # Reconnect avatar #2 and sync state
                    av_ws2 = await open_ws_role(cfg["url"], cfg["token"], "avatar")
                    try:
                        state = h.bridge.get_avatar_pc_state()
                        assert state == {"mic": True, "active": True}

                        # No stale active=False or mic=False from Tasks 1-2 may replay onto av_ws2
                        stale = await drain_json_messages(av_ws2, timeout=0.2)
                        assert stale == [], f"Stale events replayed after avatar reconnect: {stale!r}"

                        # Stale token from Task 2 must fail
                        assert h.bridge.resolve_pc_review(tok2, 0) is False

                        # Stop Task 3 & turn mic off -> exact fresh transitions delivered to av_ws2
                        assert h.bridge.stop_pc_control() is True
                        assert h.bridge.toggle_offline_stt(False) is True
                        await wait_for_event(
                            db_ws, lambda m: m["type"] == "chat.done" and m.get("id") == r3["id"], timeout=4.0
                        )
                        fresh = await drain_json_messages(av_ws2, timeout=0.25)
                        ctrls = [m["controls"] for m in fresh if m["type"] == "avatar.overlay" and "controls" in m]
                        assert {"active": False} in ctrls
                        assert {"mic": False} in ctrls
                        assert h.bridge.resolve_pc_review(tok3, 0) is False
                        assert h.bridge.get_avatar_pc_state() == {"mic": False, "active": False}
                        assert len(env.events) == 0
                    finally:
                        await av_ws2.close()
            finally:
                await db_ws.close()

    asyncio.run(_exercise())


# ---------------------------------------------------------------------------
# 9. Local cancel latency measurements (no speed-dependent asserts) + call log
# ---------------------------------------------------------------------------

def test_cancel_latency_measurement_and_stub_call_log(tmp_path: Path) -> None:
    """Measures local cancel latency across N=10 samples per scenario without speed asserts,
    and prints the real stub driver call log alongside the exact CANCEL_SIGNAL timestamp.
    """
    async def _exercise() -> None:
        server = BarrierDeepSeekServer()
        await server.start()
        img = make_labeled_window(1920, 1080, mode="mixed")
        try:
            avatar_win = FakeWebViewWindow("avatar")
            dash_win = FakeWebViewWindow("dashboard")
            with LiveTestHarness(tmp_path, avatar_win=avatar_win, dashboard_win=dash_win) as h:
                assert h.bridge is not None and h.runtime is not None
                h.runtime.services.profile["provider"] = "deepseek"
                h.runtime.services.profile["model"] = "deepseek-flash"

                env = FakeWin32Env(1920, 1080)
                desk = LoggedFakeDesktop(env)
                h.runtime.services.pc.driver_factory = lambda: desk

                cfg = h.bridge.get_ws_config()
                db_ws = await open_ws_role(cfg["url"], cfg["token"], "dashboard")
                ns_review: list[int] = []
                ns_deepseek: list[int] = []
                ns_drag: list[int] = []
                sample_drag_log: list[str] = []
                sample_ds_log: list[str] = []

                try:
                    with (
                        patch.dict(os.environ, {"ASTRA_OFFLINE": "0"}),
                        patch.dict(cloud_ai._BASE, {"deepseek": server.base_url}),
                        patch.object(h.runtime.services.keys, "require", return_value=TEST_KEY),
                        patch.object(psutil, "Process", side_effect=_FakePsutilProcess),
                    ):
                        # A. Cancel during pc.review (N=10)
                        for _ in range(10):
                            env.reset_counters()
                            r = h.bridge.process_user_message("ПК, клик 120 80")
                            await wait_for_event(
                                db_ws, lambda m: m["type"] == "pc.review" and m.get("id") == r["id"], timeout=4.0
                            )
                            t0 = time.perf_counter_ns()
                            assert h.bridge.stop_pc_control() is True
                            done = await wait_for_event(
                                db_ws, lambda m: m["type"] == "chat.done" and m.get("id") == r["id"], timeout=4.0
                            )
                            ns_review.append(time.perf_counter_ns() - t0)
                            assert pc_control.STOPPED in done["text"]
                            assert len(env.events) == 0

                        # B. Cancel during hung DeepSeek mid-stream (N=10)
                        for i in range(10):
                            env.reset_counters()
                            desk.log.clear()
                            pre_imgs = [img.copy() for _ in range(2)]
                            server.configure(
                                responses=['{"action":"click","x":400,"y":240}'],
                                default_mode="hang_mid_stream",
                                keep_alive=True,
                            )
                            with patch.object(ImageGrab, "grab", side_effect=lambda *_a, **_kw: pre_imgs.pop()):
                                r = h.bridge.process_user_message("ПК, нажми Сохранить")
                                rev = await wait_for_event(
                                    db_ws, lambda m: m["type"] == "pc.review" and m.get("id") == r["id"], timeout=4.0
                                )
                                assert h.bridge.resolve_pc_review(rev["token"], 0) is True
                                await asyncio.wait_for(server.in_hang.wait(), timeout=4.0)
                                env.cancel_event = h.runtime.services.pc._stop
                                t0 = desk.mark_cancel("CANCEL_SIGNAL(stop_pc_control)")
                                assert h.bridge.stop_pc_control() is True
                                done = await wait_for_event(
                                    db_ws, lambda m: m["type"] == "chat.done" and m.get("id") == r["id"], timeout=4.0
                                )
                                ns_deepseek.append(time.perf_counter_ns() - t0)
                            for leftover in pre_imgs:
                                leftover.close()
                            assert pc_control.STOPPED in done["text"]
                            assert len(env.events) == 0
                            assert env.actions_after_cancel_non_cleanup == 0
                            assert await server.wait_zero_connections(2.0) == 0
                            if i == 0:
                                base_ns = desk.log[0][0]
                                sample_ds_log = [f"+{(ts - base_ns) / 1e6:7.3f}ms  {entry}" for ts, entry in desk.log]

                        # C. Cancel mid-drag (N=10) — verifies 0 non-cleanup events & 10/10 LEFTUP
                        for i in range(10):
                            env.reset_counters()
                            desk.log.clear()
                            loop = asyncio.get_running_loop()
                            mid_drag = asyncio.Event()

                            def on_send(e: FakeWin32Env, idx: int, rec: dict[str, Any]) -> None:
                                if idx == 5:
                                    # Hold the synthetic move until the client signals Stop.
                                    # A timer may run after the drag on a busy machine.
                                    e.cancel_event = h.runtime.services.pc._stop
                                    loop.call_soon_threadsafe(mid_drag.set)
                                    assert e.cancel_event.wait(4.0), "Stop never reached the drag worker"

                            env.on_send_input = on_send
                            r = h.bridge.process_user_message("ПК, перетащи 120 120 в 760 540")
                            rev = await wait_for_event(
                                db_ws, lambda m: m["type"] == "pc.review" and m.get("id") == r["id"], timeout=4.0
                            )
                            assert h.bridge.resolve_pc_review(rev["token"], 0) is True
                            await asyncio.wait_for(mid_drag.wait(), timeout=4.0)
                            assert not env.cancel_event.is_set()
                            t0 = desk.mark_cancel("CANCEL_SIGNAL(stop_pc_control)")
                            assert h.bridge.stop_pc_control() is True
                            done = await wait_for_event(
                                db_ws, lambda m: m["type"] == "chat.done" and m.get("id") == r["id"], timeout=4.0
                            )
                            ns_drag.append(time.perf_counter_ns() - t0)
                            assert pc_control.STOPPED in done["text"]
                            # chat.done may precede LEFTUP. Drain the worker before
                            # checking its log or resetting counters for the next run.
                            released = asyncio.Event()
                            native = h.runtime.services.pc._native
                            assert native is not None
                            h.runtime.loop.call_soon_threadsafe(
                                native.add_done_callback, lambda _: loop.call_soon_threadsafe(released.set)
                            )
                            await asyncio.wait_for(released.wait(), timeout=4.0)
                            assert [ev["flags"] for ev in env.events[5:]] == [MOUSEEVENTF_LEFTUP]
                            assert env.actions_after_cancel_non_cleanup == 0
                            if i == 0:
                                base_ns = desk.log[0][0]
                                sample_drag_log = [
                                    f"+{(ts - base_ns) / 1e6:7.3f}ms  {entry}" for ts, entry in desk.log
                                ]
                                sample_drag_log.append(
                                    f"  [SendInput events={len(env.events)}, final_flags={env.events[-1]['flags']}, "
                                    f"non_cleanup_after_cancel={env.actions_after_cancel_non_cleanup}]"
                                )

                    metrics = {
                        "cancel_during_review": _stats_ns(ns_review),
                        "cancel_during_deepseek_midstream": _stats_ns(ns_deepseek),
                        "cancel_during_mid_drag_to_chat_done": _stats_ns(ns_drag),
                    }
                    print("\n[PC05_METRICS]", json.dumps(metrics, ensure_ascii=False))
                    print("[PC05_LOG_DEEPSEEK_CANCEL]\n" + "\n".join(sample_ds_log))
                    print("[PC05_LOG_DRAG_CANCEL]\n" + "\n".join(sample_drag_log))
                finally:
                    await db_ws.close()
        finally:
            img.close()
            await server.stop()

    asyncio.run(_exercise())


# ---------------------------------------------------------------------------
# 10. P1 regression: external CancelledError during PCControl.run() finally
#     must NEVER leave self._stop stuck or abandon work cleanup
# ---------------------------------------------------------------------------

def test_external_cancel_during_pccontrol_finally_never_sticks_stop_lock(tmp_path: Path) -> None:
    """Deterministically reproduces P1 bug in app/pc_control.py:176-184:
    1) stop() wakes PCControl.run(), entering its `finally:` cleanup wait.
    2) While `work` is in its own async cleanup (e.g. pc_connections().close()),
       an external task.cancel() interrupts PCControl.run()'s `finally:`.
    3) Previously, `await asyncio.gather(...)` raised CancelledError before
       `self._stop = self._pending = None`, permanently wedging all future PC commands!
    """
    async def _exercise() -> None:
        services = AssistantServices(root=tmp_path)
        env = FakeWin32Env(1920, 1080)
        desk = LoggedFakeDesktop(env)
        services.pc.driver_factory = lambda: desk

        entered_work = asyncio.Event()
        cleanup_entered = asyncio.Event()
        cleanup_release = asyncio.Event()
        cleanup_finished = asyncio.Event()

        orig_execute = services.pc._execute

        async def stub_execute(*a: Any, **kw: Any) -> str:
            try:
                entered_work.set()
                await asyncio.sleep(10)
                return "unreachable"
            finally:
                cleanup_entered.set()
                await cleanup_release.wait()
                cleanup_finished.set()

        try:
            with patch.object(services.pc, "_execute", side_effect=stub_execute):
                task1 = asyncio.create_task(
                    services.pc.run("клик 120 80", services, services.thread_id, lambda *_a, **_kw: None)
                )
                await asyncio.wait_for(entered_work.wait(), timeout=3.0)

                # Step 1: stop() wakes `stopped` -> PCControl.run() enters `finally:` and cancels `work`
                assert services.pc.stop() is True
                await asyncio.wait_for(cleanup_entered.wait(), timeout=3.0)

                # Step 2: External task1.cancel() arrives RIGHT WHILE PCControl.run() is awaiting `work` in `finally:`!
                task1.cancel()
                await asyncio.sleep(0)  # deliver CancelledError into PCControl.run()'s finally

                # Step 3: Let `work` finish its async cleanup
                cleanup_release.set()
                with suppress(asyncio.CancelledError):
                    await asyncio.wait_for(task1, timeout=3.0)

            assert cleanup_finished.is_set(), (
                "P1 DEFECT (app/pc_control.py:181): external CancelledError aborted `work` cleanup prematurely!"
            )
            assert services.pc._stop is None, (
                f"P1 DEFECT (app/pc_control.py:181-184): self._stop permanently stuck as {services.pc._stop!r} "
                f"after external CancelledError during finally!"
            )
            assert services.pc._pending is None

            # Subsequent PC command MUST succeed (not permanently rejected with "ещё останавливается")
            with patch.object(psutil, "Process", side_effect=_FakePsutilProcess):
                reply2 = await services.pc.run("окна", services, services.thread_id, lambda *_a, **_kw: None)
            assert "Открытые окна" in reply2, f"Future PC command blocked by stuck _stop: {reply2!r}"
            assert services.pc._stop is None
        finally:
            cleanup_release.set()
            await services.aclose()

    asyncio.run(_exercise())

