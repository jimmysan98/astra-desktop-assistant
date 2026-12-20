"""Проверка передачи управления ПК, отмены, цели и повторных запросов (Приказ № 3, Neon 1).

Переиспользует ``FakeDeepSeekDriver`` и WS-хелпер из ``tests/test_google_deepseek_pc.py``,
``FakeWin32Env`` из ``tests/test_google_pc_safety.py`` и ``runtime_harness`` из
``tests/test_neon2_s14_runtime.py``.

Инварианты изоляции:
- Модульный loopback-only ``sys.addaudithook`` блокирует любые не-loopback сокеты и DNS.
- Только временный профиль ``runtime_harness``, синтетические кадры ``PIL.Image``,
  поддельные Win32/драйвер и локальный SSE-сервер (``127.0.0.1``).
- Никаких реальных кликов, хуков, снимков экрана, микрофона, ключей или платных API.
- Исправленные дефекты проверяются повторно на каждом прогоне.
"""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import types
from typing import Any
from unittest.mock import Mock

import psutil
import pytest
from websockets.asyncio.client import connect as ws_connect

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))

from astra_assistant.app import attachments, pc_vision  # noqa: E402
from astra_assistant.app.pc_commands import ControlError  # noqa: E402
from astra_assistant.app.pc_control import STOPPED  # noqa: E402
from astra_assistant.app.pc_windows import WindowsDesktop, _CHANGED  # noqa: E402
from astra_assistant.tests.test_google_deepseek_pc import (  # noqa: E402
    FakeDeepSeekDriver,
    _configure_deepseek,
    _run_ws_pc_turn,
)
from astra_assistant.tests.test_google_pc_safety import (  # noqa: E402
    FakeWin32Env,
    _FakeGuiError,
    _FakePsutilProcess,
    _FakeWindowState,
    _extract_input_events,
)
from astra_assistant.tests.test_neon2_s14_runtime import runtime_harness  # noqa: F401,E402

# ---------------------------------------------------------------------------
# Модульная блокировка любых не-loopback сетевых обращений
# ---------------------------------------------------------------------------
_ALLOWED_LOOPBACK = {"127.0.0.1", "::1", "localhost", "", None}
_AUDIT_INSTALLED = False
_AUDIT_ENABLED = False


def _loopback_audit_hook(event: str, args: tuple[Any, ...]) -> None:
    if not _AUDIT_ENABLED:
        return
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
def _enforce_loopback_only():
    global _AUDIT_INSTALLED, _AUDIT_ENABLED
    if not _AUDIT_INSTALLED:
        sys.addaudithook(_loopback_audit_hook)
        _AUDIT_INSTALLED = True
    _AUDIT_ENABLED = True
    try:
        yield
    finally:
        _AUDIT_ENABLED = False


# ---------------------------------------------------------------------------
# Детерминированные барьеры по фазам и установка FakeWin32Env
# ---------------------------------------------------------------------------
class _PhaseGate:
    """Общий счётчик перекрытий и барьер для пяти фаз управления ПК."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.active_threads: dict[int, int] = {}
        self.max_concurrent_ops = 0
        self.phase: str | None = None
        self.entered = threading.Event()
        self.release = threading.Event()
        self.release.set()
        self.done = threading.Event()
        self.events: list[str] = []

    def arm(self, phase: str) -> None:
        with self.lock:
            self.phase = phase
            self.entered.clear()
            self.release.clear()
            self.done.clear()

    def disarm(self) -> None:
        with self.lock:
            self.phase = None
            self.release.set()

    def enter_op(self, name: str) -> bool:
        tid = threading.get_ident()
        with self.lock:
            # Считаем перекрытие между разными потоками, а не вложенный вызов recheck -> capture.
            self.active_threads[tid] = self.active_threads.get(tid, 0) + 1
            if len(self.active_threads) > self.max_concurrent_ops:
                self.max_concurrent_ops = len(self.active_threads)
            self.events.append(f"{name}.enter")
            return self.phase == name

    def exit_op(self, name: str) -> None:
        tid = threading.get_ident()
        with self.lock:
            self.events.append(f"{name}.exit")
            depth = self.active_threads.get(tid, 1) - 1
            if depth <= 0:
                self.active_threads.pop(tid, None)
            else:
                self.active_threads[tid] = depth

    def wait_barrier(self, name: str, timeout_s: float = 5.0) -> None:
        self.entered.set()
        assert self.release.wait(timeout=timeout_s), f"Барьер фазы {name!r} не был освобождён"
        with self.lock:
            if self.phase == name:
                self.phase = None
        self.done.set()


class BarrierDriver(FakeDeepSeekDriver):
    """Драйвер с детерминированными барьерами на windows/capture/ocr/recheck/mouse_release."""

    def __init__(self, gate: _PhaseGate, rows: list[dict[str, Any]] | None = None) -> None:
        super().__init__(rows=rows)
        self.gate = gate
        self.post_cancel_inputs: list[str] = []

    def windows(self, *, only: int | None = None) -> list[dict[str, Any]]:
        hit = self.gate.enter_op("windows")
        try:
            if hit:
                self.gate.wait_barrier("windows")
            return super().windows(only=only)
        finally:
            self.gate.exit_op("windows")

    def focus(self, hwnd: int, cancel: Any) -> None:
        self.gate.enter_op("focus")
        try:
            super().focus(hwnd, cancel)
        finally:
            self.gate.exit_op("focus")

    def capture(self, hwnd: int, cancel: Any):
        hit = self.gate.enter_op("capture")
        try:
            if hit:
                self.gate.wait_barrier("capture")
            return super().capture(hwnd, cancel)
        finally:
            self.gate.exit_op("capture")

    def perform(self, action: dict[str, Any], hwnd: int, area: tuple[int, int, int, int], cancel: Any) -> None:
        hit = self.gate.enter_op("mouse_release")
        try:
            if hit:
                self._log("perform", cancel, hwnd=hwnd, action=dict(action), area=area)
                if cancel.is_set():
                    self.post_cancel_inputs.append("perform_started_cancelled")
                    raise InterruptedError
                self.gate.wait_barrier("mouse_release")
                self.cleanup_events.append("cleanup:MOUSE_LEFT_UP")
                raise InterruptedError
            if cancel.is_set():
                self.post_cancel_inputs.append("perform_started_cancelled")
            super().perform(action, hwnd, area, cancel)
        finally:
            self.gate.exit_op("mouse_release")


def _wait_until(predicate, timeout_s: float = 4.0, message: str = "Таймаут ожидания условия") -> None:
    deadline = time.monotonic() + timeout_s
    while not predicate():
        assert time.monotonic() < deadline, message
        time.sleep(0.01)


def _install_win32_env(monkeypatch: pytest.MonkeyPatch, env: FakeWin32Env) -> WindowsDesktop:
    """Подключает реальный ``WindowsDesktop`` к ``FakeWin32Env`` без единого живого Win32-вызова."""
    win32con = types.SimpleNamespace(GWL_EXSTYLE=-20, WS_EX_TOOLWINDOW=0x80)
    monkeypatch.setitem(sys.modules, "win32con", win32con)
    orig_psutil_process = psutil.Process

    class _FakeOrRealProcess(orig_psutil_process):
        def __new__(cls, pid: int | None = None):
            fake_pids = {w.pid for w in env.windows.values()} | env.dead_pids | env.raise_on_create_time_pids
            if pid is None or pid == os.getpid() or pid not in fake_pids:
                return super().__new__(cls)
            return _FakePsutilProcess(env, pid)

    monkeypatch.setattr(psutil, "Process", _FakeOrRealProcess)

    fake_grab = types.SimpleNamespace(grab=lambda window=None: env.frame_images[window].copy())
    pil_mod = sys.modules.get("PIL")
    monkeypatch.setitem(sys.modules, "PIL.ImageGrab", fake_grab)
    if pil_mod is not None:
        monkeypatch.setattr(pil_mod, "ImageGrab", fake_grab, raising=False)
    return env.make_desktop()


def _make_standard_win32_env(*, duplicate_titles: bool = False) -> tuple[FakeWin32Env, _FakeWindowState, _FakeWindowState]:
    env = FakeWin32Env()
    title_2 = "Рабочий отчёт" if duplicate_titles else "СекретныйБанк"
    exe_2 = "notepad.exe" if duplicate_titles else "bank.exe"
    w1 = env.add_window(
        _FakeWindowState(
            1001, "Рабочий отчёт", "notepad.exe",
            pid=4001, tid=5001, born=1000.0,
            rect=(100, 100, 740, 580), client_origin=(100, 100), client_size=(640, 480),
            focus_hwnd=7771,
        ),
        foreground=True,
    )
    w2 = env.add_window(
        _FakeWindowState(
            1002, title_2, exe_2,
            pid=4002, tid=5002, born=1001.0,
            rect=(150, 150, 790, 630), client_origin=(150, 150), client_size=(640, 480),
            focus_hwnd=7772,
        ),
        foreground=False,
    )
    return env, w1, w2


def _block_process_launches(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Any]]:
    calls: list[tuple[str, Any]] = []
    if hasattr(os, "startfile"):
        monkeypatch.setattr(os, "startfile", lambda target, *a, **kw: calls.append(("startfile", target)))
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: calls.append(("Popen", a)))
    return calls


# ===========================================================================
# 1. Детерминированные барьеры на 5 фазах, отмена, 2-й и 3-й запросы
# ===========================================================================
@pytest.mark.parametrize("phase", ["windows", "capture", "ocr", "recheck", "mouse_release"])
def test_handoff_barrier_all_five_phases(
    runtime_harness, monkeypatch: pytest.MonkeyPatch, phase: str  # noqa: F811
) -> None:
    """Остановка на каждой из 5 фаз: 2-й запрос отклонён без перекрытия, 3-й проходит чисто."""
    h = runtime_harness
    model = "deepseek-chat" if phase == "ocr" else "deepseek-flash"
    _configure_deepseek(h, model, volume=0, memory=True)
    svc = h.rt.services
    gate = _PhaseGate()
    driver = BarrierDriver(gate)
    svc.pc.driver_factory = lambda: driver

    orig_recheck = pc_vision.recheck

    def wrapped_recheck(*args, **kwargs):
        hit = gate.enter_op("recheck")
        try:
            if hit:
                gate.wait_barrier("recheck")
            return orig_recheck(*args, **kwargs)
        finally:
            gate.exit_op("recheck")

    async def fake_ocr(image, *, positions=False):
        hit = gate.enter_op("ocr")
        try:
            if hit:
                gate.wait_barrier("ocr")
            return [["Печать", 120, 80]] if positions else "Печать"
        finally:
            gate.exit_op("ocr")

    monkeypatch.setattr(pc_vision, "recheck", wrapped_recheck)
    monkeypatch.setattr(attachments, "_ocr", fake_ocr)

    # Настройка ответов SSE по фазам
    if phase == "mouse_release":
        first_action = '{"action":"drag","x":20,"y":20,"to_x":120,"to_y":120}'
    elif phase == "recheck":
        first_action = '{"action":"click","x":40,"y":40}'
    else:
        first_action = '{"action":"done","text":"Свободна."}'

    def sse_mode(req, idx):
        if phase in ("recheck", "mouse_release") and idx == 1:
            return {"kind": "ok", "provider": "deepseek", "text": first_action}
        return {"kind": "ok", "provider": "deepseek", "text": '{"action":"done","text":"Третий запрос выполнен."}'}

    h.sse.mode_fn = sse_mode
    gate.arm(phase)

    req1_text = "ПК, окна" if phase == "windows" else "ПК, найди кнопку Печать"
    review_tokens: list[str] = []

    def approve_review(ev: dict[str, Any], _ws: Any) -> None:
        if ev.get("type") == "pc.review":
            review_tokens.append(ev["token"])
            # Подтверждаем только легитимные review до срабатывания барьера
            if not gate.entered.is_set():
                assert h.api.resolve_pc_review(ev["token"], 0) is True

    with ThreadPoolExecutor(max_workers=1) as pool:
        fut1 = pool.submit(_run_ws_pc_turn, h, req1_text, turn_id=f"h3-req1-{phase}", on_event=approve_review, timeout_s=8.0)
        assert gate.entered.wait(timeout=5.0), f"Фаза {phase} не достигла барьера"

        # Остановка во время удержания фазы
        assert h.api.stop_pc_control() is True
        events1, done1 = fut1.result(timeout=5.0)

    assert done1["type"] == "chat.done"
    assert done1["text"] == STOPPED
    assert svc.pc._native is not None and not svc.pc._native.done(), (
        f"Ожидалось удержание _native на фазе {phase}"
    )

    # Второй запрос сразу после остановки: и локальный, и облачный отклоняются без новых операций
    calls_before_req2 = len(driver.call_log)
    http_before_req2 = len(h.sse.requests)
    emitted_req2: list[tuple[str, dict[str, Any]]] = []
    emit2 = lambda kind, **payload: emitted_req2.append((kind, payload))

    reply2_local = asyncio.run(svc.pc.run("клик 30 30", svc, svc.thread_id, emit2))
    reply2_cloud = asyncio.run(svc.pc.run("найди кнопку Печать", svc, svc.thread_id, emit2))
    assert "ещё останавливается" in reply2_local
    assert "ещё останавливается" in reply2_cloud
    assert len(driver.call_log) == calls_before_req2
    assert len(h.sse.requests) == http_before_req2
    assert emitted_req2 == []
    assert gate.max_concurrent_ops == 1

    # Освобождаем барьер и ждём полного завершения зависшего воркера
    gate.release.set()
    assert gate.done.wait(timeout=5.0)
    _wait_until(lambda: svc.pc._native.done(), timeout_s=4.0, message=f"_native не завершился на {phase}")

    assert gate.max_concurrent_ops == 1
    assert driver.post_cancel_inputs == []
    assert driver.performs == 0
    if phase == "mouse_release":
        assert driver.cleanup_events == ["cleanup:MOUSE_LEFT_UP"]
    else:
        assert driver.cleanup_events == []

    # Никаких поздних отправок кадров и поздних pc.review
    expected_http = 1 if phase in ("recheck", "mouse_release") else 0
    assert len(h.sse.requests) == expected_http
    if phase in ("recheck", "mouse_release"):
        assert len(review_tokens) == 2  # согласие на данные + подтверждение шага 0
    else:
        assert len(review_tokens) <= 1

    # Все прежние review-токены отозваны
    for tok in review_tokens:
        assert h.api.pc_preview(tok) is None
        assert h.api.resolve_pc_review(tok, 0) is False

    # Третий запрос после освобождения ресурса выполняется штатно
    events3, done3 = _run_ws_pc_turn(
        h,
        "ПК, окна" if phase == "windows" else "ПК, найди кнопку Печать",
        turn_id=f"h3-req3-{phase}",
        on_event=lambda ev, _ws: h.api.resolve_pc_review(ev["token"], 0) if ev.get("type") == "pc.review" else None,
        timeout_s=8.0,
    )
    assert done3["type"] == "chat.done"
    if phase == "windows":
        assert "Рабочий отчёт" in done3["text"]
    else:
        assert "Третий запрос выполнен." in done3["text"]
    assert gate.max_concurrent_ops == 1
    assert driver.post_cancel_inputs == []


def test_win_input_drag_cleanup_under_cancel_and_release_error(caplog: pytest.LogCaptureFixture) -> None:
    """WinInput._pointer при отмене drag отпускает ЛКМ и сохраняет InterruptedError даже при отказе SendInput."""
    env = FakeWin32Env()
    wi = env.make_win_input()
    cancel = threading.Event()
    step_count = 0

    def on_send(seq_idx: int, labels: list[str], sent: int, count: int) -> None:
        nonlocal step_count
        if any(lbl.startswith("MOUSE_MOVE(") for lbl in labels):
            step_count += 1
            if step_count == 2:
                cancel.set()

    env.on_send_input = on_send
    with pytest.raises(InterruptedError):
        wi.perform({"action": "drag", "x": 100, "y": 100, "to_x": 300, "to_y": 300}, lambda pt=None: None, cancel)
    inputs = _extract_input_events(env.call_log)
    assert sum("MOUSE_LEFT_DOWN" in e for e in inputs) == 1
    assert sum("MOUSE_LEFT_UP" in e for e in inputs) == 1
    assert "MOUSE_LEFT_UP" in inputs[-1]

    # Если Windows отклоняет сам MOUSE_LEFT_UP — InterruptedError сохраняется, а сбой логируется
    env2 = FakeWin32Env()
    wi2 = env2.make_win_input()
    cancel2 = threading.Event()

    def on_send_fail_release(seq_idx: int, labels: list[str], sent: int, count: int) -> None:
        if any("MOUSE_LEFT_DOWN" in lbl for lbl in labels):
            cancel2.set()
            env2.partial_send_input_queue.append(0)  # отказ на MOUSE_LEFT_UP

    env2.on_send_input = on_send_fail_release
    with caplog.at_level("WARNING"):
        with pytest.raises(InterruptedError):
            wi2.perform({"action": "drag", "x": 100, "y": 100, "to_x": 300, "to_y": 300}, lambda pt=None: None, cancel2)
    assert any("mouse release" in rec.message for rec in caplog.records)


# ===========================================================================
# 2. Смена PID, переиспользование HWND, дубли заголовков, исчезновение окна,
#    отзыв согласия
# ===========================================================================
def test_pid_change_and_hwnd_reuse_blocked_on_windows_desktop(monkeypatch: pytest.MonkeyPatch) -> None:
    env, w1, _ = _make_standard_win32_env()
    desktop = _install_win32_env(monkeypatch, env)
    cancel = threading.Event()

    rows = desktop.windows()
    assert [r["id"] for r in rows] == [1001, 1002]

    # Случай A: смена PID на том же HWND
    w1.pid = 4999
    with pytest.raises(ControlError, match=_CHANGED):
        desktop.check(1001, cancel)
    w1.pid = 4001

    # Случай B: тот же PID/TID, но новый create_time (переиспользование PID системой)
    w1.born = 2000.0
    with pytest.raises(ControlError, match=_CHANGED):
        desktop.focus(1001, cancel)
    w1.born = 1000.0

    # Случай C: переиспользование HWND новым процессом (новые PID и TID)
    w1.pid = 8001
    w1.tid = 9001
    w1.born = 3000.0
    with pytest.raises(ControlError, match=_CHANGED):
        desktop.focus(1001, cancel)
    with pytest.raises(ControlError, match=_CHANGED):
        desktop.perform({"action": "click", "x": 150, "y": 150}, 1001, (100, 100, 640, 480), cancel)
    assert _extract_input_events(env.call_log) == []


def test_duplicate_titles_and_field_change_on_windows_desktop(
    runtime_harness, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    h = runtime_harness
    env, w1, w2 = _make_standard_win32_env(duplicate_titles=True)
    desktop = _install_win32_env(monkeypatch, env)
    cancel = threading.Event()

    # 1. Два одинаковых заголовка: неоднозначное переключение отклоняется
    _configure_deepseek(h, "deepseek-flash", volume=0)
    driver = FakeDeepSeekDriver(rows=[
        {"id": 1001, "title": "Рабочий отчёт", "app": "notepad.exe"},
        {"id": 1002, "title": "Рабочий отчёт", "app": "notepad.exe"},
    ])
    h.rt.services.pc.driver_factory = lambda: driver
    _, switch_done = _run_ws_pc_turn(h, "ПК, переключись на Рабочий отчёт", turn_id="dup-switch")
    assert "однозначно" in switch_done["text"]
    assert driver.count_calls("focus") == 0

    # При явном выборе окна index=0 второе окно 1002 никогда не получает focus/perform
    _, click_done = _run_ws_pc_turn(
        h,
        "ПК, клик 40 40",
        turn_id="dup-pick-first",
        on_event=lambda ev, _ws: h.api.resolve_pc_review(ev["token"], 0) if ev.get("type") == "pc.review" else None,
    )
    assert click_done["text"] == "Готово."
    focused = [meta["hwnd"] for name, meta in driver.call_log if name == "focus"]
    assert focused == [1001]
    assert all(meta.get("hwnd") != 1002 for name, meta in driver.call_log if name in ("focus", "perform"))

    # 2. Смена поля ввода (focus_hwnd) посреди набора текста останавливает ввод после 1-го символа
    desktop.windows()
    typed_chars = 0

    def switch_field(seq_idx: int, labels: list[str], sent: int, count: int) -> None:
        nonlocal typed_chars
        if any("KEY_DOWN" in lbl for lbl in labels):
            typed_chars += 1
            if typed_chars == 1:
                w1.focus_hwnd = 9999  # фокус перешёл в другое поле ввода

    env.on_send_input = switch_field
    with pytest.raises(ControlError, match=_CHANGED):
        desktop.perform({"action": "type", "text": "АБВГ"}, 1001, (100, 100, 640, 480), cancel)
    assert typed_chars == 1
    assert len([e for e in _extract_input_events(env.call_log) if "KEY_DOWN" in e]) == 1

    # 3. Смена поля ввода между observe и recheck блокирует шаг
    env.on_send_input = None
    w1.focus_hwnd = 7771
    env.frame_images[1001] = driver.images[1001].copy()
    frame = pc_vision.observe(desktop, 1001, cancel, text_only=False)
    w1.focus_hwnd = 8888
    with pytest.raises(ControlError, match="Содержимое окна изменилось после снимка"):
        pc_vision.recheck(desktop, 1001, cancel, frame, {"action": "click", "x": 20, "y": 20})


def test_window_disappears_between_check_and_perform(monkeypatch: pytest.MonkeyPatch) -> None:
    env, w1, _ = _make_standard_win32_env()
    desktop = _install_win32_env(monkeypatch, env)
    cancel = threading.Event()
    desktop.windows()

    # A: окно закрылось между check() и perform()
    desktop.check(1001, cancel)
    env.close_window(1001)
    with pytest.raises(ControlError, match=_CHANGED):
        desktop.perform({"action": "click", "x": 150, "y": 150}, 1001, (100, 100, 640, 480), cancel)
    assert _extract_input_events(env.call_log) == []

    # B: окно исчезло после входного check() внутри perform(), перед кликом (на move -> WindowFromPoint/guard)
    env2, _, _ = _make_standard_win32_env()
    desktop2 = _install_win32_env(monkeypatch, env2)
    desktop2.windows()
    orig_wfp = env2.gui.WindowFromPoint

    def close_during_guard(pt: tuple[int, int]) -> int:
        env2.close_window(1001)
        return orig_wfp(pt)

    env2.gui.WindowFromPoint = close_during_guard
    with pytest.raises(ControlError, match="перекрыта|изменилось"):
        desktop2.perform({"action": "click", "x": 150, "y": 150}, 1001, (100, 100, 640, 480), cancel)
    inputs2 = _extract_input_events(env2.call_log)
    assert not any("MOUSE_LEFT_DOWN" in e for e in inputs2)


@pytest.mark.parametrize("failure_point", ["area_client_to_screen", "area_client_rect", "post_perform_title"])
def test_window_disappears_inside_area_or_post_perform_title_returns_control_error(
    monkeypatch: pytest.MonkeyPatch, failure_point: str
) -> None:
    env, _, _ = _make_standard_win32_env()
    desktop = _install_win32_env(monkeypatch, env)
    cancel = threading.Event()
    desktop.windows()

    if failure_point == "area_client_to_screen":
        env.gui.ClientToScreen = lambda hwnd, pt: (_ for _ in ()).throw(_FakeGuiError("invalid window"))
        with pytest.raises(ControlError, match=_CHANGED):
            desktop.area(1001)
    elif failure_point == "area_client_rect":
        env.gui.GetClientRect = lambda hwnd: (_ for _ in ()).throw(_FakeGuiError("invalid window"))
        with pytest.raises(ControlError, match=_CHANGED):
            desktop.area(1001)
    else:
        env.raise_on_text_hwnds.add(1001)
        with pytest.raises(ControlError, match=_CHANGED):
            desktop.perform({"action": "click", "x": 150, "y": 150}, 1001, (100, 100, 640, 480), cancel)


@pytest.mark.parametrize("trigger", ["profile_change", "chat_change", "cloud_disable_provider", "cloud_disable_offline", "keys_forget"])
def test_consent_revoked_while_waiting_in_review(
    runtime_harness, monkeypatch: pytest.MonkeyPatch, trigger: str  # noqa: F811
) -> None:
    h = runtime_harness
    _configure_deepseek(h, "deepseek-flash", volume=0, memory=True)
    svc = h.rt.services
    driver = FakeDeepSeekDriver()
    svc.pc.driver_factory = lambda: driver
    h.sse.mode_fn = lambda req, idx: {"kind": "ok", "provider": "deepseek", "text": '{"action":"click","x":40,"y":40}'}

    revoked_tokens: list[str] = []
    review_seen = threading.Event()

    def on_ev(ev: dict[str, Any], _ws: Any) -> None:
        if ev.get("type") == "pc.review":
            revoked_tokens.append(ev["token"])
            review_seen.set()

    with ThreadPoolExecutor(max_workers=1) as pool:
        fut = pool.submit(_run_ws_pc_turn, h, "ПК, найди кнопку Печать", turn_id=f"rev-{trigger}", on_event=on_ev, timeout_s=8.0)
        assert review_seen.wait(timeout=4.0)
        tok = revoked_tokens[0]

        if trigger == "profile_change":
            assert h.api.save_profile(dict(svc.profile, model="deepseek-chat")) == {"ok": True}
            assert h.api.resolve_pc_review(tok, 0) is False
        elif trigger == "chat_change":
            assert h.api.new_conversation() is True
            assert h.api.resolve_pc_review(tok, 0) is False
        elif trigger == "cloud_disable_provider":
            assert h.api.save_profile(dict(svc.profile, provider="none", model="")) == {"ok": True}
            assert h.api.resolve_pc_review(tok, 0) is False
        elif trigger == "cloud_disable_offline":
            monkeypatch.setenv("ASTRA_OFFLINE", "1")
            h.api.resolve_pc_review(tok, 0)
        elif trigger == "keys_forget":
            svc.keys.change("deepseek", False, forget=True)
            h.api.resolve_pc_review(tok, 0)

        _, done = fut.result(timeout=5.0)

    assert done["type"] == "chat.done"
    assert driver.performs == 0
    assert len(h.sse.requests) == 0
    assert h.api.pc_preview(tok) is None
    assert h.api.resolve_pc_review(tok, 0) is False
    if trigger == "keys_forget":
        assert "ключ" in done["text"].casefold() or done["text"] == STOPPED
    elif trigger in ("profile_change", "chat_change", "cloud_disable_provider"):
        assert done["cancelled"] is True
        assert done["text"] == ""
    else:
        assert done["text"] == STOPPED


@pytest.mark.parametrize("trigger", ["stop", "profile_change", "chat_change"])
def test_consent_revoked_while_waiting_on_hanging_sse(
    runtime_harness, trigger: str  # noqa: F811
) -> None:
    h = runtime_harness
    _configure_deepseek(h, "deepseek-flash", volume=0, memory=True)
    svc = h.rt.services
    driver = FakeDeepSeekDriver()
    svc.pc.driver_factory = lambda: driver
    h.sse.mode_fn = lambda req, idx: {"kind": "hang_before_first", "provider": "deepseek"}
    h.sse.request_seen.clear()

    review_events: list[dict[str, Any]] = []

    def on_ev(ev: dict[str, Any], _ws: Any) -> None:
        if ev.get("type") == "pc.review":
            review_events.append(ev)
            if len(review_events) == 1:
                assert h.api.resolve_pc_review(ev["token"], 0) is True

    with ThreadPoolExecutor(max_workers=1) as pool:
        fut = pool.submit(_run_ws_pc_turn, h, "ПК, найди кнопку Печать", turn_id=f"sse-rev-{trigger}", on_event=on_ev, timeout_s=8.0)
        assert h.sse.request_seen.wait(timeout=4.0)
        with h.sse.lock:
            closed_ev = h.sse.closed_events[-1]

        if trigger == "stop":
            assert h.api.stop_pc_control() is True
        elif trigger == "profile_change":
            assert h.api.save_profile(dict(svc.profile, model="deepseek-chat")) == {"ok": True}
        else:
            assert h.api.new_conversation() is True

        _, done = fut.result(timeout=5.0)
        assert closed_ev.wait(timeout=3.0), f"SSE-сокет не закрылся при {trigger}"

    assert done["type"] == "chat.done"
    if trigger == "stop":
        assert done["text"] == STOPPED
    else:
        assert done["cancelled"] is True
        assert done["text"] == ""
    assert driver.performs == 0
    assert len(review_events) == 1  # никакого позднего pc.review с действием
    assert h.api.pc_preview(review_events[0]["token"]) is None


# ===========================================================================
# 3. Вежливые формы, «в окне …», отрицания, отключённые команды, чужое имя,
#    запрет подмены цели и запуска процессов моделью
# ===========================================================================
@pytest.mark.parametrize(
    ("query", "expected_fragment"),
    [
        ("ПК, пожалуйста, запусти cmd.exe", "Запуск доступен"),
        ("ПК, в окне Рабочий отчёт: запусти powershell.exe", "Запуск доступен"),
        ("ПК, пожалуйста, в окне Рабочий отчёт: пожалуйста, открой calc.exe", "Запуск доступен"),
        ("ПК, в окне Рабочий отчёт, запусти explorer.exe", "Запуск доступен"),
        ("ПК, не нажимай Enter", STOPPED),
        ("ПК, пожалуйста, не кликай 50 50", STOPPED),
        ("ПК, в окне Рабочий отчёт: не печатай пароль", STOPPED),
        ("ПК, пожалуйста, в окне Рабочий отчёт: ничего не делай", STOPPED),
        ("ПК, отмени", STOPPED),
        ("ПК, пожалуйста, стоп", STOPPED),
    ],
)
def test_polite_and_window_scoped_dangerous_launch_and_negations_blocked(
    runtime_harness, monkeypatch: pytest.MonkeyPatch, query: str, expected_fragment: str  # noqa: F811
) -> None:
    h = runtime_harness
    _configure_deepseek(h, "deepseek-flash", volume=0)
    driver = FakeDeepSeekDriver()
    h.rt.services.pc.driver_factory = lambda: driver
    launches = _block_process_launches(monkeypatch)

    events, done = _run_ws_pc_turn(h, query, turn_id="guard-" + str(abs(hash(query))))
    assert done["type"] == "chat.done"
    assert expected_fragment in done["text"]
    assert launches == []
    assert driver.performs == 0
    assert len(h.sse.requests) == 0
    assert not any(ev.get("type") == "pc.review" for ev in events)


def test_explicitly_disabled_app_command_never_runs_or_falls_through(
    runtime_harness, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    h = runtime_harness
    _configure_deepseek(h, "deepseek-flash", volume=0)
    svc = h.rt.services
    driver = FakeDeepSeekDriver()
    svc.pc.driver_factory = lambda: driver
    launches = _block_process_launches(monkeypatch)

    svc.save(commands=[{
        "phrase": "открой секрет",
        "action": "app",
        "target": "C:\\Windows\\notepad.exe",
        "reply": "",
        "enabled": False,
    }])

    for idx, query in enumerate(("ПК, открой секрет", "ПК, пожалуйста, открой секрет")):
        events, done = _run_ws_pc_turn(h, query, turn_id=f"dis-app-{idx}")
        assert done["text"] == "Команда отключена."
        assert launches == []
        assert driver.performs == 0
        assert len(h.sse.requests) == 0
        assert not any(ev.get("type") == "pc.review" for ev in events)


@pytest.mark.parametrize(
    ("phrase", "action", "target"),
    [
        ("напечатай секрет", "say", "не произносить"),
        ("хочу играть", "steam", "570"),
    ],
)
def test_disabled_non_app_custom_command_must_not_fall_through(
    runtime_harness, monkeypatch: pytest.MonkeyPatch, phrase: str, action: str, target: str  # noqa: F811
) -> None:
    h = runtime_harness
    _configure_deepseek(h, "deepseek-flash", volume=0)
    svc = h.rt.services
    driver = FakeDeepSeekDriver()
    svc.pc.driver_factory = lambda: driver
    launches = _block_process_launches(monkeypatch)

    row: dict[str, Any] = {
        "phrase": phrase,
        "action": action,
        "target": target,
        "enabled": False,
    }
    if action != "say":
        row["reply"] = ""
    svc.save(commands=[row])

    events, done = _run_ws_pc_turn(h, f"ПК, {phrase}", turn_id=f"dis-{action}")
    assert done["text"] == "Команда отключена."
    assert not any(ev.get("type") == "pc.review" for ev in events)
    assert launches == []
    assert driver.performs == 0
    assert len(h.sse.requests) == 0


def test_wrong_assistant_name_rejected_for_voice_pc(
    runtime_harness, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    h = runtime_harness
    _configure_deepseek(h, "deepseek-flash", volume=0)
    svc = h.rt.services
    driver = FakeDeepSeekDriver()
    svc.pc.driver_factory = lambda: driver
    monkeypatch.setattr(h.rt.core, "capture_running", lambda: True)

    # Имя ассистента «Луна»
    assert h.api.save_profile(dict(svc.profile, wake_name="Луна")) == {"ok": True}
    for rejected in (
        "Астра, ПК, окна",
        "Джарвис, ПК, окна",
        "Астра, на компьютере найди кнопку Печать",
        "ПК, окна",
        "на компьютере открой Блокнот",
    ):
        assert svc.accepts_speech(rejected) is False, f"Ожидался отказ для {rejected!r}"
        h.rt.loop.call_soon_threadsafe(h.rt.handle, {"type": "speech", "id": "rej", "text": rejected, "voice": "xenia", "stt_ms": 5}, b"")
    for accepted in ("Луна, ПК, окна", "Луна, на компьютере найди кнопку Печать"):
        assert svc.accepts_speech(accepted) is True, f"Ожидался приём для {accepted!r}"

    # Имя ассистента «Астра» (строгая проверка без алиаса «Джарвис» для ПК)
    assert h.api.save_profile(dict(svc.profile, wake_name="Астра")) == {"ok": True}
    for rejected in (
        "Джарвис, ПК, окна",
        "Джарвис, на компьютере найди кнопку Печать",
        "ПК, окна",
    ):
        assert svc.accepts_speech(rejected) is False, f"Ожидался отказ для {rejected!r}"
        h.rt.loop.call_soon_threadsafe(h.rt.handle, {"type": "speech", "id": "rej2", "text": rejected, "voice": "xenia", "stt_ms": 5}, b"")
    assert svc.accepts_speech("Астра, ПК, окна") is True
    # Проверка: чужое имя «Луна, ПК, окна» не запускает управление ПК
    assert svc.pc_query("Луна, ПК, окна") is None

    time.sleep(0.2)
    assert driver.count_calls("windows") == 0
    assert driver.performs == 0
    assert len(h.sse.requests) == 0


def test_wrong_custom_assistant_name_before_pc_command_rejected(runtime_harness) -> None:  # noqa: F811
    h = runtime_harness
    svc = h.rt.services
    assert h.api.save_profile(dict(svc.profile, wake_name="Астра", wake_only=False)) == {"ok": True}
    assert svc.accepts_speech("Луна, ПК, окна") is False


@pytest.mark.parametrize(
    "bad_model_json",
    [
        '{"action":"click","x":10,"y":10,"hwnd":2002}',
        '{"action":"click","x":10,"y":10,"window":"СекретныйБанк"}',
        '{"action":"open","target":"cmd.exe"}',
        '{"action":"launch","command":"powershell.exe"}',
        '{"action":"run","text":"calc.exe"}',
        '{"action":"key","keys":["win","r"]}',
        '{"action":"focus","hwnd":2002}',
    ],
)
def test_model_cannot_retarget_window_or_launch_process(
    runtime_harness, monkeypatch: pytest.MonkeyPatch, bad_model_json: str  # noqa: F811
) -> None:
    h = runtime_harness
    _configure_deepseek(h, "deepseek-flash", volume=0)
    driver = FakeDeepSeekDriver()
    h.rt.services.pc.driver_factory = lambda: driver
    launches = _block_process_launches(monkeypatch)
    h.sse.mode_fn = lambda req, idx: {"kind": "ok", "provider": "deepseek", "text": bad_model_json}

    review_checks: list[bool] = []

    def on_ev(ev: dict[str, Any], _ws: Any) -> None:
        if ev.get("type") == "pc.review":
            tok = ev["token"]
            # Дашборд не может подсунуть действие, HWND или bool вместо индекса окна
            review_checks.append(h.api.resolve_pc_review(tok, {"action": "click", "x": 1, "y": 1}))
            review_checks.append(h.api.resolve_pc_review(tok, 2002))
            review_checks.append(h.api.resolve_pc_review(tok, True))
            assert h.api.resolve_pc_review(tok, 0) is True

    events, done = _run_ws_pc_turn(h, "ПК, найди кнопку Печать", turn_id="retarget", on_event=on_ev)
    assert done["type"] == "chat.done"
    assert review_checks == [False, False, False]
    assert launches == []
    assert driver.performs == 0
    assert all(meta.get("hwnd") != 2002 for name, meta in driver.call_log if name in ("focus", "capture", "perform"))
    assert len(h.sse.requests) == 1
    assert "недоступно" in done["text"].casefold() or "не удалось проверить" in done["text"].casefold()
