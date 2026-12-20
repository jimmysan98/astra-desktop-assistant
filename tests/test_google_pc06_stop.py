"""Order #6 stop & queued-PC-command verification suite (Neon 2).

Verifies that explicit user Stop (``DesktopAPI.stop_pc_control`` -> ``Runtime.stop_pc``)
revokes both an active PC task AND any already-accepted queued/waiting PC commands
without breaking fast restart, ordinary chat, new recordings, or Win32 release guards.

Safety & isolation invariants:
- Module-level ``sys.addaudithook`` blocks non-loopback sockets, external DNS, and
  ``os.startfile``.
- Only synthetic in-memory windows, fake Win32 input/hooks, fake STT/TTS, temporary
  profiles, and local 127.0.0.1 loopback DeepSeek server.
- Synchronisation uses explicit Events/barriers — never fixed sleeps as protection.
- No machine-speed timing thresholds in assertions; latencies and call logs are
  measured and printed explicitly (including 20x with Stop and 20x without Stop).
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager, nullcontext
import json
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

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
    pc_win_input,
)
from astra_assistant.app.assistant_services import AssistantServices  # noqa: E402
from astra_assistant.app.desktop_api import DesktopAPI  # noqa: E402
from astra_assistant.app.pipeline import Pipeline  # noqa: E402
from astra_assistant.app.runtime import Runtime  # noqa: E402

from scripts.bench_google_pc import (  # noqa: E402
    FakeWin32Env,
    MOUSEEVENTF_LEFTDOWN,
    MOUSEEVENTF_LEFTUP,
    TARGET_HWND,
    TEST_KEY,
    _FakePsutilProcess,
    _safety_audit_hook,
    _stats_ns,
)
from scripts.bench_deepseek_pc import make_labeled_window  # noqa: E402
from tests.test_google_avatar_controls import (  # noqa: E402
    FakeWebViewWindow,
    LiveTestHarness,
    _SilentTTS,
    drain_json_messages,
    open_ws_role,
    wait_for_event,
)
from tests.test_google_pc05_restart import (  # noqa: E402
    BarrierDeepSeekServer,
    LoggedFakeDesktop,
)


# ---------------------------------------------------------------------------
# Module-wide safety audit hook (loopback-only, no os.startfile)
# ---------------------------------------------------------------------------
_AUDIT_INSTALLED = False


@pytest.fixture(scope="module", autouse=True)
def _install_safety_hook():
    global _AUDIT_INSTALLED
    if not _AUDIT_INSTALLED:
        sys.addaudithook(_safety_audit_hook)
        _AUDIT_INSTALLED = True
    yield


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _make_runtime_new_harness(root: Path) -> SimpleNamespace:
    """Build a minimal Runtime.__new__ setup matching COORDINATION/verify_pc05_astra.py."""
    services = AssistantServices(root)
    services.profile.update(volume=0, memory=False)
    driver_log: list[str] = []

    class LoggedDriver:
        def __init__(self) -> None:
            self.guarded = False

        @contextmanager
        def watch(self, cancel: Any):
            driver_log.append("driver.watch.enter")
            self.guarded = True
            try:
                yield
            finally:
                self.guarded = False
                driver_log.append("driver.watch.exit")

        def foreground(self) -> int:
            driver_log.append("driver.foreground")
            return TARGET_HWND

        def windows(self, *, only: int | None = None) -> list[dict[str, Any]]:
            driver_log.append(f"driver.windows(only={only})")
            row = {"id": TARGET_HWND, "title": "Отчёт — Блокнот", "app": "notepad.exe", "pid": 4242}
            return [row] if (only is None or only == TARGET_HWND) else []

        def focus(self, hwnd: int, cancel: Any) -> None:
            driver_log.append(f"driver.focus({hwnd})")
            if cancel.is_set():
                raise InterruptedError

        def area(self, hwnd: int) -> tuple[int, int, int, int]:
            driver_log.append(f"driver.area({hwnd})")
            return (0, 0, 800, 600)

        def field(self, hwnd: int) -> int:
            return 123

        def check(self, hwnd: int, cancel: Any) -> None:
            driver_log.append(f"driver.check({hwnd})")
            if cancel.is_set():
                raise InterruptedError

        def capture(self, hwnd: int, cancel: Any):
            driver_log.append(f"driver.capture({hwnd})")
            if cancel.is_set():
                raise InterruptedError
            return make_labeled_window(800, 600, mode="mixed"), (0, 0, 800, 600)

        def perform(self, action: dict[str, Any], hwnd: int, area: Any, cancel: Any) -> None:
            driver_log.append(f"driver.perform({action.get('action')})")
            if cancel.is_set():
                raise InterruptedError

    driver = LoggedDriver()
    services.pc.driver_factory = lambda: driver
    launches: list[str] = []

    def fake_execute(row: dict[str, Any]) -> str:
        launches.append(row["target"])
        driver_log.append(f"launch:{row['target']}")
        return "Готово."

    services.execute = fake_execute
    events: list[dict[str, Any]] = []
    core = Mock()
    core.begin_playback.side_effect = iter(range(1, 500))
    core.capture_running.return_value = False
    core.publish.side_effect = lambda data: events.append(json.loads(data))

    runtime = Runtime.__new__(Runtime)
    runtime.core = core
    runtime.native = True
    runtime.access = Mock()
    runtime.access.effective.return_value = "auto"
    runtime.pipeline = Pipeline(core, Mock(), _SilentTTS(), services, Mock(), services=services)
    runtime.pipeline.avatar_controls = True
    runtime.loop = asyncio.get_running_loop()
    runtime.services = services
    runtime.exit = asyncio.Event()
    runtime._closing = threading.Event()
    runtime.tasks = set()
    runtime._output_idle = runtime._recognition = runtime.turn = runtime.epoch = None
    runtime._speech_turn = None
    runtime._listening_generation = 0

    api = DesktopAPI()
    api._runtime = runtime
    return SimpleNamespace(
        runtime=runtime,
        services=services,
        api=api,
        core=core,
        driver=driver,
        launches=launches,
        events=events,
        driver_log=driver_log,
    )


def _terminal_for(events: list[dict[str, Any]], turn_id: str) -> list[dict[str, Any]]:
    return [ev for ev in events if ev.get("type") == "chat.done" and ev.get("id") == turn_id]


def _avatar_active_values(events: list[dict[str, Any]]) -> list[bool]:
    vals: list[bool] = []
    for ev in events:
        if ev.get("type") == "avatar.overlay":
            ctrl = ev.get("controls") or {}
            if "active" in ctrl:
                vals.append(bool(ctrl["active"]))
    return vals


async def _drain_runtime_tasks(runtime: Runtime, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while runtime.tasks:
        rem = max(0.05, deadline - time.monotonic())
        await asyncio.wait_for(asyncio.gather(*list(runtime.tasks), return_exceptions=True), rem)


# ---------------------------------------------------------------------------
# 1. 20x queued Stop + 20x fast restart WITHOUT Stop + post-Stop command passes
# ---------------------------------------------------------------------------
def test_20x_queued_stop_and_20x_fast_restart_with_metrics(tmp_path: Path) -> None:
    """20 controlled repetitions with explicit Stop and 20 without Stop.

    Verifies:
    - 20/20 with Stop: 0 launches, 0 driver actions/captures/reviews for queued 'next',
      single chat.done(id='next', cancelled=True), stop_pc_control() == True,
      avatar active returns to False, no dangling pending review.
    - 20/20 without Stop: normal fast restart executes 'next' exactly once.
    - A new PC command sent AFTER Stop succeeds (even when queued right after Stop
      while 'first' is still closing).
    """
    stop_latencies_ns: list[int] = []
    restart_latencies_ns: list[int] = []
    post_cancel_actions_total = 0
    sample_stop_log: list[str] = []
    sample_restart_log: list[str] = []

    async def run_one(case_dir: Path, press_stop: bool, send_after_stop: bool = False) -> tuple[int, list[str]]:
        nonlocal post_cancel_actions_total
        env = _make_runtime_new_harness(case_dir)
        entered, cleaning, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        orig_execute = env.services.pc._execute

        async def gated_execute(query, *args, **kwargs):
            if query == "окна":
                env.driver_log.append("first.entered")
                entered.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    env.driver_log.append("first.cleaning")
                    cleaning.set()
                    await release.wait()
                    env.driver_log.append("first.released")
            else:
                env.driver_log.append(f"exec:{query}")
                return await orig_execute(query, *args, **kwargs)

        env.services.pc._execute = gated_execute
        try:
            env.runtime.handle({"type": "chat.send", "id": "first", "text": "ПК, окна"}, b"")
            await asyncio.wait_for(entered.wait(), 2.0)

            env.runtime.handle({"type": "chat.send", "id": "next", "text": "ПК, открой Блокнот"}, b"")
            await asyncio.wait_for(cleaning.wait(), 2.0)

            assert _avatar_active_values(env.events)[-1] is True

            if press_stop:
                env.driver_log.append("SIGNAL:stop_pc_control")
                t0 = time.perf_counter_ns()
                stopped = env.api.stop_pc_control()
                assert stopped is True
                next_task = env.runtime.turn
                if send_after_stop:
                    # Immediately enqueue a new command AFTER explicit Stop while first is still closing
                    env.driver_log.append("SEND:after_stop")
                    env.runtime.handle({"type": "chat.send", "id": "after", "text": "ПК, открой Блокнот"}, b"")
                # Wait until 'next' finishes cancellation (before or right as first releases)
                await asyncio.wait_for(asyncio.gather(next_task, return_exceptions=True), 2.0)
                dt_ns = time.perf_counter_ns() - t0
                actions_before_release = len(env.launches)
                release.set()
                await asyncio.wait_for(asyncio.gather(*list(env.runtime.tasks), return_exceptions=True), 3.0)

                if send_after_stop:
                    assert actions_before_release == 0
                    assert env.launches == ["блокнот"]
                    after_done = _terminal_for(env.events, "after")
                    assert len(after_done) == 1 and after_done[0]["cancelled"] is False
                else:
                    if env.launches:
                        post_cancel_actions_total += len(env.launches)
                    assert env.launches == [], f"Post-cancel launches occurred: {env.launches}"

                first_done = _terminal_for(env.events, "first")
                next_done = _terminal_for(env.events, "next")
                assert len(first_done) == 1 and first_done[0]["cancelled"] is True
                assert len(next_done) == 1 and next_done[0]["cancelled"] is True
                assert not any(ev.get("type") == "pc.review" for ev in env.events)
                assert not any(ev.get("type") == "chat.screen" for ev in env.events)
                assert _avatar_active_values(env.events)[-1] is False
                assert env.services.pc.active is False
                assert env.services.pc._pending is None
                assert env.api.stop_pc_control() is False
                return dt_ns, list(env.driver_log)
            else:
                env.driver_log.append("RELEASE:no_stop")
                t0 = time.perf_counter_ns()
                release.set()
                await asyncio.wait_for(asyncio.gather(*list(env.runtime.tasks), return_exceptions=True), 3.0)
                dt_ns = time.perf_counter_ns() - t0
                assert env.launches == ["блокнот"]
                first_done = _terminal_for(env.events, "first")
                next_done = _terminal_for(env.events, "next")
                assert len(first_done) == 1 and first_done[0]["cancelled"] is True
                assert len(next_done) == 1 and next_done[0]["cancelled"] is False
                assert _avatar_active_values(env.events)[-1] is False
                assert env.services.pc.active is False
                return dt_ns, list(env.driver_log)
        finally:
            release.set()
            await env.services.aclose()

    async def run_all():
        for i in range(20):
            d_stop = tmp_path / f"stop_{i}"
            d_stop.mkdir()
            dt, log = await run_one(d_stop, press_stop=True, send_after_stop=False)
            stop_latencies_ns.append(dt)
            if i == 0:
                sample_stop_log.extend(log)

            d_restart = tmp_path / f"restart_{i}"
            d_restart.mkdir()
            dt_r, log_r = await run_one(d_restart, press_stop=False, send_after_stop=False)
            restart_latencies_ns.append(dt_r)
            if i == 0:
                sample_restart_log.extend(log_r)

        # Explicitly verify post-Stop command accepted while first is still closing
        d_after = tmp_path / "after_stop_while_closing"
        d_after.mkdir()
        await run_one(d_after, press_stop=True, send_after_stop=True)

    asyncio.run(run_all())

    assert post_cancel_actions_total == 0
    stop_stats = _stats_ns(stop_latencies_ns)
    restart_stats = _stats_ns(restart_latencies_ns)
    print(f"\n[PC06_METRIC] queued_stop_20x: {json.dumps(stop_stats)}")
    print(f"[PC06_METRIC] fast_restart_20x: {json.dumps(restart_stats)}")
    print(f"[PC06_LOG] sample_stop_call_log: {sample_stop_log}")
    print(f"[PC06_LOG] sample_restart_call_log: {sample_restart_log}")
    print(f"[PC06_METRIC] post_cancel_actions_total: {post_cancel_actions_total}")


# ---------------------------------------------------------------------------
# 2. Queued cloud DeepSeek command: 0 captures, 0 HTTP calls, 0 reviews on Stop
# ---------------------------------------------------------------------------
def test_queued_cloud_deepseek_command_revoked_without_capture_model_or_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When 'next' is a free-form DeepSeek PC task waiting behind closing 'first',
    explicit Stop must prevent any window enumeration, screenshot, model request,
    review card, or input — while a subsequent DeepSeek task after Stop succeeds.
    """
    monkeypatch.setenv("ASTRA_OFFLINE", "0")

    async def scenario():
        server = BarrierDeepSeekServer()
        await server.start()
        try:
            server.configure(responses=[
                '{"action":"click","x":120,"y":90}',
                '{"action":"done","text":"Кнопка нажата."}',
            ])
            env = _make_runtime_new_harness(tmp_path)
            env.services.profile.update(provider="deepseek", model="deepseek-flash", volume=0, memory=False)
            env.services.keys.require = Mock(return_value=TEST_KEY)

            entered, cleaning, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
            orig_execute = env.services.pc._execute

            async def gated_execute(query, *args, **kwargs):
                if query == "окна":
                    entered.set()
                    try:
                        await asyncio.Event().wait()
                    finally:
                        cleaning.set()
                        await release.wait()
                else:
                    return await orig_execute(query, *args, **kwargs)

            env.services.pc._execute = gated_execute

            with patch.dict(cloud_ai._BASE, {"deepseek": server.base_url}):
                try:
                    env.runtime.handle({"type": "chat.send", "id": "c-first", "text": "ПК, окна"}, b"")
                    await asyncio.wait_for(entered.wait(), 2.0)

                    env.runtime.handle(
                        {"type": "chat.send", "id": "c-next", "text": "ПК, найди кнопку Печать"}, b""
                    )
                    await asyncio.wait_for(cleaning.wait(), 2.0)

                    env.driver_log.append("SIGNAL:stop_pc_control")
                    assert env.api.stop_pc_control() is True
                    release.set()
                    await asyncio.wait_for(asyncio.gather(*list(env.runtime.tasks), return_exceptions=True), 3.0)

                    # Zero side effects from c-next
                    assert server.requests == [], f"Unexpected DeepSeek requests after Stop: {server.requests}"
                    assert not any(ev.get("type") == "pc.review" for ev in env.events)
                    assert not any("driver." in item for item in env.driver_log), env.driver_log
                    next_done = _terminal_for(env.events, "c-next")
                    assert len(next_done) == 1 and next_done[0]["cancelled"] is True
                    assert _avatar_active_values(env.events)[-1] is False
                    assert env.services.pc.active is False

                    # A new DeepSeek task sent AFTER Stop must proceed normally
                    def auto_approve(data: str) -> None:
                        msg = json.loads(data)
                        env.events.append(msg)
                        if msg.get("type") == "pc.review":
                            assert env.api.resolve_pc_review(msg["token"], 0) is True

                    env.core.publish.side_effect = auto_approve
                    env.runtime.handle(
                        {"type": "chat.send", "id": "c-after", "text": "ПК, найди кнопку Печать"}, b""
                    )
                    await asyncio.wait_for(asyncio.gather(*list(env.runtime.tasks), return_exceptions=True), 4.0)

                    after_done = _terminal_for(env.events, "c-after")
                    assert len(after_done) == 1 and after_done[0]["cancelled"] is False
                    assert "Кнопка нажата." in after_done[0]["text"]
                    assert len(server.requests) == 2
                    assert "driver.perform(click)" in env.driver_log
                    assert _avatar_active_values(env.events)[-1] is False
                finally:
                    release.set()
                    await env.services.aclose()
        finally:
            await server.stop()

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# 3. Three rapid commands: with Stop vs without Stop + 4th command after Stop
# ---------------------------------------------------------------------------
def test_three_rapid_commands_stop_vs_restart_and_fourth_after_stop(tmp_path: Path) -> None:
    """Three rapid PC commands (first -> second -> third):
    - With Stop before 'third' starts: all 3 cancelled once, 0 actions; 4th after Stop passes.
    - Without Stop: first & second cancelled once, third executes once.
    """
    async def run_branch(case_dir: Path, press_stop: bool) -> None:
        env = _make_runtime_new_harness(case_dir)
        entered, cleaning, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        orig_execute = env.services.pc._execute

        async def gated_execute(query, *args, **kwargs):
            if query == "окна":
                entered.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    cleaning.set()
                    await release.wait()
            else:
                return await orig_execute(query, *args, **kwargs)

        env.services.pc._execute = gated_execute
        try:
            env.runtime.handle({"type": "chat.send", "id": "cmd1", "text": "ПК, окна"}, b"")
            await asyncio.wait_for(entered.wait(), 2.0)

            env.runtime.handle({"type": "chat.send", "id": "cmd2", "text": "ПК, открой Блокнот"}, b"")
            await asyncio.wait_for(cleaning.wait(), 2.0)

            env.runtime.handle({"type": "chat.send", "id": "cmd3", "text": "ПК, открой Калькулятор"}, b"")

            if press_stop:
                assert env.api.stop_pc_control() is True
                release.set()
                await asyncio.wait_for(asyncio.gather(*list(env.runtime.tasks), return_exceptions=True), 3.0)

                assert env.launches == []
                for cid in ("cmd1", "cmd2", "cmd3"):
                    done = _terminal_for(env.events, cid)
                    assert len(done) == 1 and done[0]["cancelled"] is True, (cid, done)
                assert _avatar_active_values(env.events)[-1] is False
                assert env.services.pc.active is False

                # 4th command after Stop executes cleanly
                env.runtime.handle({"type": "chat.send", "id": "cmd4", "text": "ПК, открой Блокнот"}, b"")
                await asyncio.wait_for(asyncio.gather(*list(env.runtime.tasks), return_exceptions=True), 3.0)
                assert env.launches == ["блокнот"]
                done4 = _terminal_for(env.events, "cmd4")
                assert len(done4) == 1 and done4[0]["cancelled"] is False
            else:
                release.set()
                await asyncio.wait_for(asyncio.gather(*list(env.runtime.tasks), return_exceptions=True), 3.0)
                assert env.launches == ["калькулятор"]
                for cid in ("cmd1", "cmd2"):
                    done = _terminal_for(env.events, cid)
                    assert len(done) == 1 and done[0]["cancelled"] is True, (cid, done)
                done3 = _terminal_for(env.events, "cmd3")
                assert len(done3) == 1 and done3[0]["cancelled"] is False
                assert _avatar_active_values(env.events)[-1] is False
        finally:
            release.set()
            await env.services.aclose()

    async def run_both():
        d1, d2 = tmp_path / "three_stop", tmp_path / "three_restart"
        d1.mkdir()
        d2.mkdir()
        await run_branch(d1, press_stop=True)
        await run_branch(d2, press_stop=False)

    asyncio.run(run_both())


# ---------------------------------------------------------------------------
# 4. Cross-thread Stop while command is still queued in submit() (before handle())
# ---------------------------------------------------------------------------
def test_cross_thread_stop_while_command_still_in_submit_queue(tmp_path: Path) -> None:
    """Stop called from main/WebView thread BEFORE loop processes Runtime.submit callback."""
    async def _exercise() -> None:
        avatar_win = FakeWebViewWindow("avatar")
        dash_win = FakeWebViewWindow("dashboard")
        with LiveTestHarness(tmp_path, avatar_win=avatar_win, dashboard_win=dash_win) as h:
            assert h.bridge is not None and h.runtime is not None
            launches: list[str] = []
            h.runtime.services.execute = lambda row: launches.append(row["target"]) or "Готово."
            h.runtime.services.pc.driver_factory = lambda: SimpleNamespace(watch=lambda cancel: nullcontext())

            cfg = h.bridge.get_ws_config()
            db_ws = await open_ws_role(cfg["url"], cfg["token"], "dashboard")
            try:
                await drain_json_messages(db_ws, timeout=0.05)

                loop_paused = threading.Event()
                loop_resume = threading.Event()

                def hold_loop():
                    loop_paused.set()
                    assert loop_resume.wait(timeout=5.0)

                # Pause event loop deterministically so submit() sits in call_soon_threadsafe queue
                h.runtime.loop.call_soon_threadsafe(hold_loop)
                assert loop_paused.wait(timeout=3.0)
                try:
                    queued = h.bridge.process_user_message("ПК, открой Блокнот")
                    assert queued["queued"] is True
                    tid_queued = queued["id"]

                    # User hits Stop BEFORE handle() has even run on the event loop
                    t0 = time.perf_counter_ns()
                    assert h.bridge.stop_pc_control() is True
                finally:
                    loop_resume.set()

                done_queued = await wait_for_event(
                    db_ws,
                    lambda ev: ev.get("type") == "chat.done" and ev.get("id") == tid_queued,
                    timeout=5.0,
                )
                dt_ns = time.perf_counter_ns() - t0
                assert done_queued["cancelled"] is True
                assert launches == []
                assert h.bridge.get_avatar_pc_state()["active"] is False

                # Verify no duplicate chat.done and no pc.review for tid_queued
                extra = await drain_json_messages(db_ws, timeout=0.1)
                assert not any(ev.get("type") == "chat.done" and ev.get("id") == tid_queued for ev in extra)
                assert not any(ev.get("type") == "pc.review" for ev in extra)

                # Command submitted AFTER Stop succeeds normally
                tid_after = h.bridge.process_user_message("ПК, открой Блокнот")["id"]
                done_after = await wait_for_event(
                    db_ws,
                    lambda ev: ev.get("type") == "chat.done" and ev.get("id") == tid_after,
                    timeout=5.0,
                )
                assert done_after["cancelled"] is False
                assert launches == ["блокнот"]
                assert h.bridge.get_avatar_pc_state()["active"] is False
                print(f"\n[PC06_METRIC] submit_queue_cross_thread_stop_ms: {dt_ns / 1e6:.3f}")
            finally:
                await db_ws.close()

    asyncio.run(_exercise())


# ---------------------------------------------------------------------------
# 5. Win32 _native drag release: guard stays held until MOUSEEVENTF_LEFTUP,
#    queued command never runs, no input after Stop except mandatory LEFTUP
# ---------------------------------------------------------------------------
def test_win32_native_drag_release_keeps_guard_until_leftup_and_blocks_queued(tmp_path: Path) -> None:
    """Real WinInput on FakeWin32Env during drag:
    - First command presses LEFTDOWN and pauses before LEFTUP release.
    - Second PC command is accepted while first holds _native.
    - Explicit Stop revokes second (0 actions) and triggers LEFTUP cleanup on first.
    - While _native is still releasing LEFTUP, protection is NOT lowered: an early
      new PC command is rejected ('ещё останавливается') with 0 SendInput calls.
    - Once LEFTUP finishes and _native completes, a new PC command succeeds.
    """
    async def _exercise() -> None:
        avatar_win = FakeWebViewWindow("avatar")
        dash_win = FakeWebViewWindow("dashboard")
        with LiveTestHarness(tmp_path, avatar_win=avatar_win, dashboard_win=dash_win) as h:
            assert h.bridge is not None and h.runtime is not None
            env_win = FakeWin32Env(1920, 1080)
            desk = LoggedFakeDesktop(env_win)

            leftdown_seen = threading.Event()
            allow_leftup = threading.Event()
            leftup_done = threading.Event()
            send_events_log: list[tuple[str, int, int]] = []
            cancel_marker_idx: list[int] = []

            orig_send_input = desk.inner.input.user.SendInput

            def hooked_send_input(count, array, size):
                flags_list = [int(array[i].event.mouse.flags) for i in range(count) if array[i].kind == 0]
                if MOUSEEVENTF_LEFTUP in flags_list and leftdown_seen.is_set() and not leftup_done.is_set():
                    assert allow_leftup.wait(timeout=5.0), "Timed out waiting for allow_leftup barrier"
                res = orig_send_input(count, array, size)
                for fl in flags_list:
                    send_events_log.append(("mouse", fl, len(send_events_log)))
                    if fl == MOUSEEVENTF_LEFTDOWN and not leftdown_seen.is_set():
                        leftdown_seen.set()
                    if fl == MOUSEEVENTF_LEFTUP and leftdown_seen.is_set():
                        leftup_done.set()
                return res

            desk.inner.input.user.SendInput = hooked_send_input
            h.runtime.services.pc.driver_factory = lambda: desk

            cfg = h.bridge.get_ws_config()
            db_ws = await open_ws_role(cfg["url"], cfg["token"], "dashboard")
            av_ws = await open_ws_role(cfg["url"], cfg["token"], "avatar")
            try:
                with patch.object(psutil, "Process", side_effect=_FakePsutilProcess):
                    await drain_json_messages(db_ws, timeout=0.05)
                    await drain_json_messages(av_ws, timeout=0.05)

                    # Start drag command and approve its review card
                    r1 = h.bridge.process_user_message("ПК, перетащи 20 20 в 220 120")["id"]
                    rev1 = await wait_for_event(db_ws, lambda ev: ev.get("type") == "pc.review", timeout=4.0)
                    assert h.bridge.resolve_pc_review(rev1["token"], 0) is True
                    assert await asyncio.to_thread(leftdown_seen.wait, 4.0), "Drag never sent MOUSEEVENTF_LEFTDOWN"

                    # Pause event loop briefly so r2 is guaranteed queued while r1 holds _native,
                    # then invoke explicit Stop before r2 can start.
                    loop_hold = threading.Event()
                    loop_go = threading.Event()
                    h.runtime.loop.call_soon_threadsafe(lambda: (loop_hold.set(), loop_go.wait(5.0)))
                    assert loop_hold.wait(timeout=3.0)
                    try:
                        r2 = h.bridge.process_user_message("ПК, клик 50 50")["id"]
                        cancel_marker_idx.append(len(send_events_log))
                        desk.mark_cancel("STOP_DURING_DRAG_WITH_QUEUED_R2")
                        assert h.bridge.stop_pc_control() is True
                    finally:
                        loop_go.set()

                    seen: list[dict[str, Any]] = []
                    done_by_id: dict[str, dict[str, Any]] = {}
                    deadline = time.monotonic() + 5.0
                    while len(done_by_id) < 2 and time.monotonic() < deadline:
                        ev = await wait_for_event(
                            db_ws,
                            lambda m: m.get("type") in {"chat.done", "pc.review"},
                            timeout=max(0.1, deadline - time.monotonic()),
                        )
                        seen.append(ev)
                        if ev.get("type") == "chat.done" and ev.get("id") in {r1, r2}:
                            done_by_id[ev["id"]] = ev

                    assert set(done_by_id) == {r1, r2}, done_by_id
                    assert done_by_id[r2]["cancelled"] is True
                    assert not any(ev.get("type") == "pc.review" for ev in seen)

                    # _native MUST still be active (guard NOT dropped before LEFTUP finishes!)
                    native = h.runtime.services.pc._native
                    assert native is not None and not native.done()

                    # A new PC command sent while LEFTUP has not completed must be blocked by _native guard
                    sends_before_early = len(send_events_log)
                    r_early = h.bridge.process_user_message("ПК, клик 60 60")["id"]
                    done_early = await wait_for_event(
                        db_ws,
                        lambda ev: ev.get("type") == "chat.done" and ev.get("id") == r_early,
                        timeout=5.0,
                    )
                    assert "ещё останавливается" in done_early["text"]
                    assert len(send_events_log) == sends_before_early

                    # Now allow the Win32 drag thread to finish MOUSEEVENTF_LEFTUP
                    allow_leftup.set()
                    assert await asyncio.to_thread(leftup_done.wait, 4.0), "Drag thread did not send MOUSEEVENTF_LEFTUP"
                    wait_end = time.monotonic() + 3.0
                    while not native.done() and time.monotonic() < wait_end:
                        await asyncio.sleep(0.01)
                    assert native.done()

                    # Check post-cancel SendInput log: ONLY MOUSEEVENTF_LEFTUP is permitted after cancel!
                    post_cancel_mouse = send_events_log[cancel_marker_idx[0]:]
                    assert post_cancel_mouse, "Expected mandatory MOUSEEVENTF_LEFTUP after cancel"
                    non_release = [ev for ev in post_cancel_mouse if ev[1] != MOUSEEVENTF_LEFTUP]
                    assert non_release == [], f"Unexpected input after cancel besides LEFTUP: {post_cancel_mouse}"
                    assert h.bridge.get_avatar_pc_state()["active"] is False
                    assert h.runtime.services.pc._pending is None

                    av_events = await drain_json_messages(av_ws, timeout=0.1)
                    active_vals = [
                        bool((m.get("controls") or {})["active"])
                        for m in av_events
                        if m.get("type") == "avatar.overlay" and "active" in (m.get("controls") or {})
                    ]
                    assert active_vals and active_vals[-1] is False, active_vals

                    # After _native finishes, a fresh PC command succeeds cleanly
                    r_ok = h.bridge.process_user_message("ПК, клик 60 60")["id"]
                    rev_ok = await wait_for_event(db_ws, lambda ev: ev.get("type") == "pc.review", timeout=4.0)
                    assert h.bridge.resolve_pc_review(rev_ok["token"], 0) is True
                    done_ok = await wait_for_event(
                        db_ws,
                        lambda ev: ev.get("type") == "chat.done" and ev.get("id") == r_ok,
                        timeout=5.0,
                    )
                    assert done_ok["cancelled"] is False
                    assert done_ok["text"] == "Готово."
                    assert h.bridge.get_avatar_pc_state()["active"] is False
                    print(f"\n[PC06_LOG] drag_post_cancel_send_input: {post_cancel_mouse}")
            finally:
                allow_leftup.set()
                await db_ws.close()
                await av_ws.close()

    asyncio.run(_exercise())


# ---------------------------------------------------------------------------
# 6. Chat switch revokes active review token and queued PC command
# ---------------------------------------------------------------------------
def test_chat_switch_cancels_active_review_and_queued_command_without_stale_token(tmp_path: Path) -> None:
    """Switching chat while 'first' has a pending review (or is closing) and 'second'
    is queued must revoke old tokens, cancel both without actions, and allow a fresh
    PC command in the new chat.
    """
    async def scenario():
        env = _make_runtime_new_harness(tmp_path)
        review_shown = asyncio.Event()
        review_token: list[str] = []

        def on_publish(raw: str) -> None:
            msg = json.loads(raw)
            env.events.append(msg)
            if msg.get("type") == "pc.review":
                review_token.append(msg["token"])
                review_shown.set()

        env.core.publish.side_effect = on_publish

        try:
            env.runtime.handle({"type": "chat.send", "id": "sw-1", "text": "ПК, клик 50 50"}, b"")
            await asyncio.wait_for(review_shown.wait(), 2.0)
            tok1 = review_token[0]

            # Queue second PC command while first is in review (now closing)
            env.runtime.handle({"type": "chat.send", "id": "sw-2", "text": "ПК, открой Блокнот"}, b"")

            # Switch conversation immediately
            assert env.api.new_conversation() is True
            assert env.api.resolve_pc_review(tok1, 0) is False
            assert env.api.pc_preview(tok1) is None

            await asyncio.wait_for(asyncio.gather(*list(env.runtime.tasks), return_exceptions=True), 3.0)

            assert env.launches == []
            assert not any(item.startswith("driver.perform") for item in env.driver_log)
            assert env.services.pc._pending is None
            assert env.services.pc.active is False
            assert _avatar_active_values(env.events)[-1] is False

            for cid in ("sw-1", "sw-2"):
                done = _terminal_for(env.events, cid)
                assert len(done) == 1 and done[0]["cancelled"] is True, (cid, done)

            # New PC command in the new chat passes normally
            env.runtime.handle({"type": "chat.send", "id": "sw-3", "text": "ПК, открой Блокнот"}, b"")
            await asyncio.wait_for(asyncio.gather(*list(env.runtime.tasks), return_exceptions=True), 3.0)
            assert env.launches == ["блокнот"]
            done3 = _terminal_for(env.events, "sw-3")
            assert len(done3) == 1 and done3[0]["cancelled"] is False
        finally:
            await env.services.aclose()

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# 7. Voice (queued text speech, buffered PCM in wake_only=False/True, speech.start)
#    + new voice recording after Stop + ordinary voice unaffected
# ---------------------------------------------------------------------------
def test_voice_queued_and_buffered_pc_stopped_while_new_recording_and_ordinary_voice_pass(
    tmp_path: Path,
) -> None:
    async def scenario():
        env = _make_runtime_new_harness(tmp_path)
        env.core.capture_running.return_value = True
        env.services.profile.update(wake_only=False, wake_name="Астра", volume=0, memory=False)

        # --- 7a: Textual speech PC command queued behind closing first -> cancelled by Stop ---
        entered, cleaning, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        orig_execute = env.services.pc._execute

        async def gated_execute(query, *args, **kwargs):
            if query == "окна":
                entered.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    cleaning.set()
                    await release.wait()
            else:
                return await orig_execute(query, *args, **kwargs)

        env.services.pc._execute = gated_execute
        try:
            env.runtime.handle({"type": "chat.send", "id": "v-first", "text": "ПК, окна"}, b"")
            await asyncio.wait_for(entered.wait(), 2.0)

            env.runtime.handle(
                {"type": "speech", "id": "v-queued", "text": "Астра, ПК, открой Блокнот"}, b""
            )
            await asyncio.wait_for(cleaning.wait(), 2.0)

            assert env.api.stop_pc_control() is True
            release.set()
            await asyncio.wait_for(asyncio.gather(*list(env.runtime.tasks), return_exceptions=True), 3.0)

            assert env.launches == []
            done_vq = _terminal_for(env.events, "v-queued")
            assert len(done_vq) == 1 and done_vq[0]["cancelled"] is True

            # --- 7b: Buffered PCM speech (wake_only=False) transcribing PC cmd when Stop pressed ---
            stt_entered, stt_release = asyncio.Event(), asyncio.Event()
            stt_text = {"val": "Астра, ПК, открой Блокнот"}

            async def fake_transcribe(pcm, rate):
                stt_entered.set()
                await stt_release.wait()
                return stt_text["val"]

            env.runtime.pipeline.stt.transcribe = fake_transcribe
            env.runtime.local = SimpleNamespace(transcribe=fake_transcribe, process=None)

            env.runtime.handle({"type": "speech", "id": "v-pcm-pc"}, b"\x00\x01" * 160)
            await asyncio.wait_for(stt_entered.wait(), 2.0)
            env.api.stop_pc_control()
            stt_release.set()
            await asyncio.wait_for(asyncio.gather(*list(env.runtime.tasks), return_exceptions=True), 3.0)

            assert env.launches == []
            done_pcm_pc = _terminal_for(env.events, "v-pcm-pc")
            assert len(done_pcm_pc) == 1 and done_pcm_pc[0]["cancelled"] is True
            assert env.services.pc.active is False

            # --- 7c: Buffered PCM speech (wake_only=False) transcribing ORDINARY chat when Stop pressed ---
            stt_entered.clear()
            stt_release.clear()
            stt_text["val"] = "Астра, который час"
            env.runtime.handle({"type": "speech", "id": "v-pcm-chat"}, b"\x00\x01" * 160)
            await asyncio.wait_for(stt_entered.wait(), 2.0)
            # Stale Stop during ordinary voice query must NOT cancel ordinary chat!
            assert env.api.stop_pc_control() is False
            stt_release.set()
            await asyncio.wait_for(asyncio.gather(*list(env.runtime.tasks), return_exceptions=True), 3.0)

            done_pcm_chat = _terminal_for(env.events, "v-pcm-chat")
            assert len(done_pcm_chat) == 1 and done_pcm_chat[0]["cancelled"] is False
            assert done_pcm_chat[0]["text"]  # local time reply produced

            # --- 7d: Buffered PCM speech with wake_only=True (_recognize_address) ---
            env.services.profile["wake_only"] = True
            stt_entered.clear()
            stt_release.clear()
            stt_text["val"] = "Астра, ПК, открой Блокнот"
            events_before_wo = len(env.events)
            env.runtime.handle({"type": "speech", "id": "v-wo-pc"}, b"\x00\x01" * 160)
            await asyncio.wait_for(stt_entered.wait(), 2.0)
            env.api.stop_pc_control()
            stt_release.set()
            await _drain_runtime_tasks(env.runtime)
            assert env.launches == []
            wo_done = [ev for ev in env.events[events_before_wo:] if ev.get("type") == "chat.done"]
            assert len(wo_done) == 1 and wo_done[0]["cancelled"] is True

            # Ordinary wake_only=True voice query is NOT cancelled by Stop during STT
            stt_entered.clear()
            stt_release.clear()
            stt_text["val"] = "Астра, который час"
            events_before_wo2 = len(env.events)
            env.runtime.handle({"type": "speech", "id": "v-wo-chat"}, b"\x00\x01" * 160)
            await asyncio.wait_for(stt_entered.wait(), 2.0)
            env.api.stop_pc_control()
            stt_release.set()
            await _drain_runtime_tasks(env.runtime)
            wo2_done = [ev for ev in env.events[events_before_wo2:] if ev.get("type") == "chat.done"]
            assert len(wo2_done) == 1 and wo2_done[0]["cancelled"] is False
            assert wo2_done[0]["text"]

            # --- 7e: New voice PC recording AFTER Stop passes (voice scroll) ---
            env.services.profile["wake_only"] = False
            env.driver_log.clear()
            env.runtime.handle(
                {"type": "speech", "id": "v-after-scroll", "text": "Астра, на компьютере прокрути вниз"},
                b"",
            )
            await asyncio.wait_for(asyncio.gather(*list(env.runtime.tasks), return_exceptions=True), 3.0)
            done_scroll = _terminal_for(env.events, "v-after-scroll")
            assert len(done_scroll) == 1 and done_scroll[0]["cancelled"] is False
            assert done_scroll[0]["text"] == "Готово."
            assert "driver.perform(scroll)" in env.driver_log

            # --- 7f: speech.start revokes queued PC command too, then next speech passes ---
            entered.clear()
            cleaning.clear()
            release.clear()
            env.runtime.handle({"type": "chat.send", "id": "ss-1", "text": "ПК, окна"}, b"")
            await asyncio.wait_for(entered.wait(), 2.0)
            env.runtime.handle({"type": "chat.send", "id": "ss-2", "text": "ПК, открой Блокнот"}, b"")
            await asyncio.wait_for(cleaning.wait(), 2.0)

            env.runtime.handle({"type": "speech.start"}, b"")
            release.set()
            await asyncio.wait_for(asyncio.gather(*list(env.runtime.tasks), return_exceptions=True), 3.0)
            assert env.launches == []
            done_ss2 = _terminal_for(env.events, "ss-2")
            assert len(done_ss2) == 1 and done_ss2[0]["cancelled"] is True

            env.runtime.handle(
                {"type": "speech", "id": "ss-after", "text": "Астра, ПК, открой Блокнот"}, b""
            )
            await asyncio.wait_for(asyncio.gather(*list(env.runtime.tasks), return_exceptions=True), 3.0)
            assert env.launches == ["блокнот"]
            done_ss_after = _terminal_for(env.events, "ss-after")
            assert len(done_ss_after) == 1 and done_ss_after[0]["cancelled"] is False
        finally:
            release.set()
            stt_release.set()
            await env.services.aclose()

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# 8. Ordinary chat queued behind closing PC task (or active alone) is NOT
#    cancelled by stop_pc_control()
# ---------------------------------------------------------------------------
def test_stop_pc_control_never_cancels_queued_or_active_ordinary_chat(tmp_path: Path) -> None:
    """Explicit PC Stop must NOT cancel an unrelated ordinary chat turn waiting behind
    a closing PC task or running on its own.
    """
    async def scenario():
        env = _make_runtime_new_harness(tmp_path)
        entered, cleaning, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
        orig_execute = env.services.pc._execute

        async def gated_execute(query, *args, **kwargs):
            if query == "окна":
                entered.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    cleaning.set()
                    await release.wait()
            else:
                return await orig_execute(query, *args, **kwargs)

        env.services.pc._execute = gated_execute
        try:
            # 8a: Ordinary chat waiting behind closing PC task
            env.runtime.handle({"type": "chat.send", "id": "pc-1", "text": "ПК, окна"}, b"")
            await asyncio.wait_for(entered.wait(), 2.0)

            env.runtime.handle({"type": "chat.send", "id": "chat-next", "text": "который час"}, b"")
            await asyncio.wait_for(cleaning.wait(), 2.0)

            # User clicks Stop while PC task is closing and ordinary chat is waiting
            assert env.api.stop_pc_control() is True
            release.set()
            await asyncio.wait_for(asyncio.gather(*list(env.runtime.tasks), return_exceptions=True), 3.0)

            done_pc1 = _terminal_for(env.events, "pc-1")
            done_chat = _terminal_for(env.events, "chat-next")
            assert len(done_pc1) == 1 and done_pc1[0]["cancelled"] is True
            assert len(done_chat) == 1 and done_chat[0]["cancelled"] is False
            assert done_chat[0]["text"], "Ordinary chat should have produced its reply"
            assert _avatar_active_values(env.events)[-1] is False

            # 8b: Standalone active ordinary chat (slow local LLM stream) is untouched by stop_pc_control
            llm_entered, llm_release = asyncio.Event(), asyncio.Event()

            async def fake_llm_stream(*args, **kwargs):
                llm_entered.set()
                await llm_release.wait()
                yield "Обычный ответ без ПК."

            env.runtime.pipeline.llm = SimpleNamespace(stream=fake_llm_stream)
            env.runtime.handle({"type": "chat.send", "id": "chat-only", "text": "привет расскажи историю"}, b"")
            await asyncio.wait_for(llm_entered.wait(), 2.0)

            assert env.api.stop_pc_control() is False
            llm_release.set()
            await asyncio.wait_for(asyncio.gather(*list(env.runtime.tasks), return_exceptions=True), 3.0)

            done_only = _terminal_for(env.events, "chat-only")
            assert len(done_only) == 1 and done_only[0]["cancelled"] is False
            assert "Обычный ответ без ПК." in done_only[0]["text"]
            assert env.services.pc.active is False
            assert env.services.pc._pending is None
        finally:
            release.set()
            await env.services.aclose()

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# 9. Cross-thread LiveTestHarness: 20x Stop & 20x fast restart over real WS
# ---------------------------------------------------------------------------
def test_cross_thread_live_harness_20x_stop_and_20x_restart(tmp_path: Path) -> None:
    """Exercises real multi-threaded Runtime._worker + DesktopAPI + WebSocket hub
    (both dashboard and avatar channels) across 20 Stop and 20 Restart repetitions.
    """
    stop_ns: list[int] = []
    restart_ns: list[int] = []
    post_cancel_actions = 0
    sample_stop_log: list[str] = []
    sample_restart_log: list[str] = []

    async def _exercise() -> None:
        nonlocal post_cancel_actions
        avatar_win = FakeWebViewWindow("avatar")
        dash_win = FakeWebViewWindow("dashboard")
        with LiveTestHarness(tmp_path, avatar_win=avatar_win, dashboard_win=dash_win) as h:
            assert h.bridge is not None and h.runtime is not None
            rt = h.runtime
            svc = rt.services
            call_log: list[str] = []
            launches: list[str] = []

            def fake_exec(row: dict[str, Any]) -> str:
                launches.append(row["target"])
                call_log.append(f"launch:{row['target']}")
                return "Готово."

            svc.execute = fake_exec
            svc.pc.driver_factory = lambda: SimpleNamespace(watch=lambda cancel: nullcontext())
            orig_exec = svc.pc._execute

            gate: dict[str, Any] = {}

            async def gated_exec(query, *args, **kwargs):
                if query == "окна":
                    call_log.append("first.entered")
                    gate["entered"].set()
                    try:
                        await asyncio.Event().wait()
                    finally:
                        call_log.append("first.cleaning")
                        gate["cleaning"].set()
                        await gate["release"].wait()
                        call_log.append("first.released")
                else:
                    call_log.append(f"exec:{query}")
                    return await orig_exec(query, *args, **kwargs)

            svc.pc._execute = gated_exec

            cfg = h.bridge.get_ws_config()
            db_ws = await open_ws_role(cfg["url"], cfg["token"], "dashboard")
            av_ws = await open_ws_role(cfg["url"], cfg["token"], "avatar")
            try:
                await drain_json_messages(db_ws, timeout=0.05)
                await drain_json_messages(av_ws, timeout=0.05)

                def arm_gate() -> tuple[threading.Event, threading.Event, asyncio.Event]:
                    e_th = threading.Event()
                    c_th = threading.Event()
                    rel_holder: list[asyncio.Event] = []
                    ready = threading.Event()

                    def create_on_rt_loop() -> None:
                        rel_holder.append(asyncio.Event())
                        gate["entered"] = e_th
                        gate["cleaning"] = c_th
                        gate["release"] = rel_holder[0]
                        ready.set()

                    rt.loop.call_soon_threadsafe(create_on_rt_loop)
                    assert ready.wait(timeout=3.0)
                    return e_th, c_th, rel_holder[0]

                for mode in ("stop", "restart"):
                    for i in range(20):
                        call_log.clear()
                        launches.clear()
                        e_th, c_th, rel_ev = arm_gate()

                        id1 = h.bridge.process_user_message("ПК, окна")["id"]
                        assert await asyncio.to_thread(e_th.wait, 3.0)
                        id2 = h.bridge.process_user_message("ПК, открой Блокнот")["id"]
                        assert await asyncio.to_thread(c_th.wait, 3.0)

                        if mode == "stop":
                            call_log.append("SIGNAL:stop_pc_control")
                            t0 = time.perf_counter_ns()
                            assert h.bridge.stop_pc_control() is True
                            # Wait for id2 terminal event BEFORE releasing id1, proving immediate cancel!
                            done2 = await wait_for_event(
                                db_ws,
                                lambda m: m.get("type") == "chat.done" and m.get("id") == id2,
                                timeout=4.0,
                            )
                            stop_ns.append(time.perf_counter_ns() - t0)
                            assert done2["cancelled"] is True
                            rt.loop.call_soon_threadsafe(rel_ev.set)
                            done1 = await wait_for_event(
                                db_ws,
                                lambda m: m.get("type") == "chat.done" and m.get("id") == id1,
                                timeout=4.0,
                            )
                            assert done1["cancelled"] is True
                            if launches:
                                post_cancel_actions += len(launches)
                            assert launches == []
                            assert h.bridge.get_avatar_pc_state()["active"] is False
                            if i == 0:
                                sample_stop_log.extend(call_log)
                        else:
                            call_log.append("RELEASE:no_stop")
                            t0 = time.perf_counter_ns()
                            rt.loop.call_soon_threadsafe(rel_ev.set)
                            seen_ids: dict[str, dict[str, Any]] = {}
                            while len(seen_ids) < 2:
                                ev = await wait_for_event(
                                    db_ws,
                                    lambda m: m.get("type") == "chat.done" and m.get("id") in {id1, id2},
                                    timeout=4.0,
                                )
                                seen_ids[ev["id"]] = ev
                            restart_ns.append(time.perf_counter_ns() - t0)
                            assert seen_ids[id1]["cancelled"] is True
                            assert seen_ids[id2]["cancelled"] is False
                            assert launches == ["блокнот"]
                            assert h.bridge.get_avatar_pc_state()["active"] is False
                            if i == 0:
                                sample_restart_log.extend(call_log)

                        # Drain any trailing avatar.overlay and confirm final active is False
                        av_msgs = await drain_json_messages(av_ws, timeout=0.02)
                        active_vals = [
                            bool((m.get("controls") or {})["active"])
                            for m in av_msgs
                            if m.get("type") == "avatar.overlay" and "active" in (m.get("controls") or {})
                        ]
                        if active_vals:
                            assert active_vals[-1] is False, (mode, i, active_vals)
            finally:
                if "release" in gate:
                    rt.loop.call_soon_threadsafe(gate["release"].set)
                await db_ws.close()
                await av_ws.close()

    asyncio.run(_exercise())

    assert post_cancel_actions == 0
    print(f"\n[PC06_METRIC] live_ws_queued_stop_20x: {json.dumps(_stats_ns(stop_ns))}")
    print(f"[PC06_METRIC] live_ws_fast_restart_20x: {json.dumps(_stats_ns(restart_ns))}")
    print(f"[PC06_LOG] live_ws_stop_call_log: {sample_stop_log}")
    print(f"[PC06_LOG] live_ws_restart_call_log: {sample_restart_log}")
    print(f"[PC06_METRIC] live_ws_post_cancel_actions: {post_cancel_actions}")
