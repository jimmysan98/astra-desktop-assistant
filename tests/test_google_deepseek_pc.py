"""Приёмка DeepSeek в управлении ПК (Приказ № 2, Neon 1).

Сквозной контур:
    Runtime -> Pipeline -> PCControl -> CloudSession -> cloud_ai -> LoopbackSSEServer (127.0.0.1)

Инварианты изоляции и честности:
- Модульный loopback-only ``sys.addaudithook`` блокирует любые не-loopback сокеты и DNS.
- Только временный профиль ``runtime_harness``, синтетические кадры ``PIL.Image``,
  поддельный драйвер ``FakeDeepSeekDriver`` и локальный SSE-сервер.
- Никаких реальных нажатий, снимков экрана, микрофона, ключей и платных API.
- Попытка запуска через уточнение окна или вежливую форму блокируется локально.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import io
import json
import os
from pathlib import Path
import sys
import threading
import time
from typing import Any, Callable
from unittest.mock import Mock

import pytest
from PIL import Image, ImageDraw
from websockets.asyncio.client import connect as ws_connect

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))

from astra_assistant.app import attachments, pc_control, pc_vision  # noqa: E402
from astra_assistant.app.assistant_services import DEFAULT  # noqa: E402
from astra_assistant.app.pc_commands import ControlError  # noqa: E402
from astra_assistant.app.pc_control import STOPPED  # noqa: E402
from astra_assistant.tests.test_neon2_s14_runtime import (  # noqa: E402
    SECRET_BODY,
    TEST_KEY,
    _configure_provider,
    runtime_harness,  # noqa: F401
)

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
# Синтетические кадры и поддельный драйвер с журналом вызовов
# ---------------------------------------------------------------------------
def _make_frame(color: tuple[int, int, int], *, marker: int = 0, size: tuple[int, int] = (640, 480)) -> Image.Image:
    img = Image.new("RGB", size, color)
    draw = ImageDraw.Draw(img)
    x0 = 20 + (marker * 37) % 240
    y0 = 20 + (marker * 29) % 180
    draw.rectangle((x0, y0, x0 + 60, y0 + 30), fill=(255 - color[0], 255 - color[1], 255 - color[2]))
    return img


def _configure_deepseek(h: Any, model: str, *, volume: int = 0, memory: bool = True) -> None:
    _configure_provider(h, "deepseek", model)
    svc = h.rt.services
    saved = h.api.save_profile(dict(svc.profile, volume=volume, memory=memory))
    assert saved == {"ok": True}


class FakeDeepSeekDriver:
    """Контрактный двойник WindowsDesktop с журналом вызовов и точками вмешательства."""

    def __init__(self, rows: list[dict[str, Any]] | None = None) -> None:
        self.rows: list[dict[str, Any]] = list(rows or [
            {"id": 1001, "title": "Рабочий отчёт", "app": "notepad.exe"},
            {"id": 2002, "title": "СекретныйБанк — Пароль_777", "app": "bank.exe"},
        ])
        self.foreground_hwnd: int | None = self.rows[0]["id"] if self.rows else None
        self.fields: dict[int, int] = {r["id"]: 7000 + i for i, r in enumerate(self.rows)}
        self.areas: dict[int, tuple[int, int, int, int]] = {
            r["id"]: (100, 100, 640, 480) for r in self.rows
        }
        self.images: dict[int, Image.Image] = {
            r["id"]: _make_frame((240, 240, 240), marker=i) for i, r in enumerate(self.rows)
        }
        self.closed: set[int] = set()
        self.call_log: list[tuple[str, dict[str, Any]]] = []
        self.captures = 0
        self.performs = 0
        self.last_cancel: Any = None
        self.on_call: Callable[[str, dict[str, Any], Any], None] | None = None
        self.mutate_frame_on_perform = False
        self._frame_seq = 1

        # Управление фазой очистки удержанной кнопки мыши в perform()
        self.block_cleanup = False
        self.cleanup_entered = threading.Event()
        self.cleanup_release = threading.Event()
        self.cleanup_release.set()
        self.cleanup_done = threading.Event()
        self.cleanup_events: list[str] = []
        self.active_performs = 0
        self.max_concurrent_performs = 0
        self._lock = threading.Lock()

    def _log(self, name: str, cancel: Any = None, **meta: Any) -> None:
        if cancel is not None:
            self.last_cancel = cancel
        entry = {"cancelled": bool(cancel.is_set()) if cancel is not None else None, **meta}
        self.call_log.append((name, entry))
        if self.on_call is not None:
            self.on_call(name, entry, cancel)

    @contextmanager
    def watch(self, cancel: Any):
        self._log("watch.enter", cancel)
        try:
            yield
        finally:
            self._log("watch.exit", cancel)

    def windows(self, *, only: int | None = None) -> list[dict[str, Any]]:
        self._log("windows", only=only)
        if only is not None:
            return [r.copy() for r in self.rows if r["id"] == only and r["id"] not in self.closed]
        return [r.copy() for r in self.rows if r["id"] not in self.closed]

    def foreground(self) -> int | None:
        self._log("foreground", hwnd=self.foreground_hwnd)
        return self.foreground_hwnd

    def check(self, hwnd: int, cancel: Any, *, active: bool = True) -> None:
        self._log("check", cancel, hwnd=hwnd, active=active)
        if cancel.is_set():
            raise InterruptedError
        if hwnd in self.closed or (active and self.foreground_hwnd != hwnd):
            raise ControlError("Выбранное окно изменилось. Управление у вас.")

    def focus(self, hwnd: int, cancel: Any) -> None:
        self._log("focus", cancel, hwnd=hwnd)
        if cancel.is_set():
            raise InterruptedError
        if hwnd in self.closed:
            raise ControlError("Выбранное окно изменилось. Управление у вас.")
        self.foreground_hwnd = hwnd

    def field(self, hwnd: int) -> int:
        if hwnd in self.closed or hwnd not in self.fields:
            raise ControlError("Выбранное окно изменилось. Управление у вас.")
        return self.fields[hwnd]

    def area(self, hwnd: int) -> tuple[int, int, int, int]:
        if hwnd in self.closed:
            raise ControlError("Выбранное окно изменилось. Управление у вас.")
        return self.areas[hwnd]

    def capture(self, hwnd: int, cancel: Any) -> tuple[Image.Image, tuple[int, int, int, int]]:
        self.captures += 1
        self._log("capture", cancel, hwnd=hwnd, seq=self.captures)
        if cancel.is_set():
            raise InterruptedError
        if hwnd in self.closed:
            raise ControlError("Выбранное окно изменилось. Управление у вас.")
        return self.images[hwnd].copy(), self.areas[hwnd]

    def perform(self, action: dict[str, Any], hwnd: int, area: tuple[int, int, int, int], cancel: Any) -> None:
        with self._lock:
            self.active_performs += 1
            self.max_concurrent_performs = max(self.max_concurrent_performs, self.active_performs)
        try:
            self._log("perform", cancel, hwnd=hwnd, action=dict(action), area=area)
            if cancel.is_set():
                raise InterruptedError
            if hwnd in self.closed or self.foreground_hwnd != hwnd or self.areas[hwnd] != area:
                raise ControlError("Выбранное окно изменилось. Управление у вас.")
            if self.block_cleanup:
                self.cleanup_entered.set()
                self.cleanup_release.wait(timeout=3.0)
                self.cleanup_events.append("cleanup:MOUSE_LEFT_UP")
                self.cleanup_done.set()
                raise InterruptedError
            self.performs += 1
            if self.mutate_frame_on_perform:
                self._frame_seq += 1
                palette = [(240, 240, 240), (40, 120, 220), (30, 190, 90), (220, 80, 40), (160, 60, 200), (20, 20, 20)]
                color = palette[self._frame_seq % len(palette)]
                self.images[hwnd] = _make_frame(color, marker=self._frame_seq)
        finally:
            with self._lock:
                self.active_performs -= 1

    def count_calls(self, name: str) -> int:
        return sum(1 for n, _ in self.call_log if n == name)


# ---------------------------------------------------------------------------
# WebSocket-хелпер полного прогона Runtime -> Pipeline -> PCControl
# ---------------------------------------------------------------------------
def _run_ws_pc_turn(
    h: Any,
    text: str,
    *,
    turn_id: str,
    spoken: bool = False,
    on_event: Callable[[dict[str, Any], Any], Any] | None = None,
    timeout_s: float = 6.0,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    async def runner():
        events: list[dict[str, Any]] = []
        async with ws_connect(h.rt.url) as ws:
            await ws.send(json.dumps({"v": 1, "type": "auth", "role": "dashboard", "token": h.rt.token}))
            ready = json.loads(await asyncio.wait_for(ws.recv(), timeout=timeout_s))
            assert ready["type"] == "ready"
            if spoken:
                msg = {"type": "speech", "id": turn_id, "text": text, "voice": "xenia", "stt_ms": 12}
                h.rt.loop.call_soon_threadsafe(h.rt.handle, msg, b"")
            else:
                await ws.send(json.dumps({
                    "v": 1, "type": "chat.send", "id": turn_id, "mode": "chat", "text": text,
                }))
            deadline = time.monotonic() + timeout_s
            while True:
                rem = deadline - time.monotonic()
                assert rem > 0, f"Таймаут WS-событий для {turn_id}; получено={events}"
                ev = json.loads(await asyncio.wait_for(ws.recv(), timeout=rem))
                if ev.get("type") == "telemetry":
                    continue
                events.append(ev)
                if on_event is not None:
                    res = on_event(ev, ws)
                    if asyncio.iscoroutine(res):
                        await res
                if ev.get("id") == turn_id and ev.get("type") in ("chat.done", "error"):
                    return events, ev

    return asyncio.run(runner())


def _extract_last_image_url(body: dict[str, Any]) -> str:
    content = body["messages"][-1]["content"]
    assert isinstance(content, list), f"Ожидался multimodal content: {content!r}"
    img_parts = [p for p in content if isinstance(p, dict) and p.get("type") == "image_url"]
    assert len(img_parts) == 1, f"Ожидалось ровно одно изображение: {img_parts!r}"
    return img_parts[0]["image_url"]["url"]


# ===========================================================================
# 1. DeepSeek Flash: текст и голос, 1 изображение, строгий JSON, нет утечек
# ===========================================================================
@pytest.mark.parametrize("spoken", [False, True])
def test_deepseek_flash_text_and_voice_payload_no_history_or_foreign_titles_leak(
    runtime_harness, monkeypatch: pytest.MonkeyPatch, spoken: bool  # noqa: F811
) -> None:
    h = runtime_harness
    _configure_deepseek(h, "deepseek-flash", volume=0, memory=True)
    svc = h.rt.services
    driver = FakeDeepSeekDriver()
    driver.mutate_frame_on_perform = True
    svc.pc.driver_factory = lambda: driver

    ocr_spy = Mock(side_effect=AssertionError("DeepSeek Flash не должен вызывать OCR"))
    monkeypatch.setattr(attachments, "_ocr", ocr_spy)

    # Предварительно помещаем секреты в историю чата и долговременную память
    h.sse.mode_fn = lambda req, idx: {"kind": "ok", "provider": "deepseek", "text": "Принял СЕКРЕТ_ИСТОРИИ_999."}
    _, hist_done = asyncio.run(h.ws_submit_and_collect("СЕКРЕТ_ИСТОРИИ_999", turn_id="hist-1"))
    assert hist_done["type"] == "chat.done"
    asyncio.run(h.rt.pipeline.memory.add("СЕКРЕТ_ПАМЯТИ_888", "user"))

    if spoken:
        monkeypatch.setattr(h.rt.core, "capture_running", lambda: True)
        # Голос без строгого имени и со старым алиасом обязан быть отклонён
        assert svc.accepts_speech("на компьютере найди кнопку Печать") is False
        assert svc.accepts_speech("Джарвис, ПК, найди кнопку Печать") is False
        assert svc.accepts_speech("Астра, на компьютере найди кнопку Печать") is True
        query = "Астра, на компьютере найди кнопку Печать"
    else:
        query = "ПК, найди кнопку Печать"

    pc_req_start = len(h.sse.requests)
    replies = iter([
        '{"action":"click","x":120,"y":80}',
        '{"action":"done","text":"Кнопка Печать нажата"}',
    ])
    h.sse.mode_fn = lambda req, idx: {"kind": "ok", "provider": "deepseek", "text": next(replies)}

    reviews: list[dict[str, Any]] = []
    previews: dict[str, str | None] = {}

    def on_event(ev: dict[str, Any], ws: Any) -> None:
        if ev["type"] == "pc.review":
            reviews.append(ev)
            if not ev["preview"]:
                # На этапе согласия ни одного нового HTTP-запроса и ни одного захвата
                assert len(h.sse.requests) == pc_req_start
                assert driver.captures == 0
                assert "DeepSeek" in ev["cloud"]
                assert "deepseek-flash" in ev["cloud"]
                assert "снимки выбранного окна" in ev["cloud"]
                assert h.api.resolve_pc_review(ev["token"], 0) is True
            else:
                assert ev["cloud"] == ""
                assert ev["token"] != reviews[0]["token"]
                assert isinstance(ev["point"], list) and len(ev["point"]) == 2
                previews[ev["token"]] = h.api.pc_preview(ev["token"])
                assert previews[ev["token"]] and previews[ev["token"]].startswith("/9j/")
                assert h.api.resolve_pc_review(ev["token"], 0) is True

    events, done = _run_ws_pc_turn(h, query, turn_id="ds-flash", spoken=spoken, on_event=on_event)
    assert done["type"] == "chat.done" and not done["cancelled"]
    assert "Кнопка Печать нажата" in done["text"]
    assert "memory_scope" not in done
    assert len(reviews) == 2
    if spoken:
        chat_user = next(e for e in events if e["type"] == "chat.user")
        assert chat_user.get("local_preview") is True

    pc_requests = h.sse.requests[pc_req_start:]
    assert len(pc_requests) == 2
    req = pc_requests[0]
    assert req.path == "/chat/completions"
    body = req.body
    assert body["model"] == "deepseek-flash"
    assert body["stream"] is True
    assert body["response_format"] == {"type": "json_object"}
    assert body["thinking"] == {"type": "disabled"}
    assert body["max_tokens"] == 1024
    assert len(body["messages"]) == 2
    assert body["messages"][0]["role"] == "system"
    assert body["messages"][1]["role"] == "user"
    assert "JSON" in body["messages"][0]["content"]
    assert isinstance(body["messages"][0]["content"], str)
    img_url = _extract_last_image_url(body)
    assert img_url.startswith("data:image/jpeg;base64,")

    serialized = json.dumps(body, ensure_ascii=False)
    for forbidden in ("СЕКРЕТ_ИСТОРИИ_999", "СЕКРЕТ_ПАМЯТИ_888", "СекретныйБанк", "Пароль_777", "Рабочий отчёт"):
        assert forbidden not in serialized, f"Утечка {forbidden!r} в запросе к DeepSeek"
    assert "Печать" not in str(svc.recent)
    ocr_spy.assert_not_called()


# ===========================================================================
# 2. Текстовый режим DeepSeek: OCR + координаты, без JPEG/base64 и смены модели
# ===========================================================================
@pytest.mark.parametrize("model", ["deepseek-chat", "deepseek-reasoner"])
def test_deepseek_text_mode_ocr_coordinates_no_jpeg_and_no_model_switch(
    runtime_harness, monkeypatch: pytest.MonkeyPatch, model: str  # noqa: F811
) -> None:
    h = runtime_harness
    _configure_deepseek(h, model, volume=0, memory=True)
    svc = h.rt.services
    driver = FakeDeepSeekDriver()
    driver.mutate_frame_on_perform = True
    svc.pc.driver_factory = lambda: driver

    async def fake_ocr(image, *, positions=False):
        assert positions is True
        return [["Печать", 140, 90], ["Отмена", 240, 90]]

    monkeypatch.setattr(attachments, "_ocr", fake_ocr)
    replies = iter([
        '{"action":"click","x":140,"y":90}',
        '{"action":"done","text":"Печать выбрана"}',
    ])
    h.sse.mode_fn = lambda req, idx: {"kind": "ok", "provider": "deepseek", "text": next(replies)}

    reviews: list[dict[str, Any]] = []
    local_preview_ok: list[bool] = []

    def on_event(ev: dict[str, Any], ws: Any) -> None:
        if ev["type"] == "pc.review":
            reviews.append(ev)
            if not ev["preview"]:
                assert model in ev["cloud"]
                assert "распознанный текст окна с координатами без изображений" in ev["cloud"]
                assert h.sse.requests == []
            else:
                preview = h.api.pc_preview(ev["token"])
                local_preview_ok.append(bool(preview and preview.startswith("/9j/")))
            assert h.api.resolve_pc_review(ev["token"], 0) is True

    _, done = _run_ws_pc_turn(h, "ПК, нажми кнопку Печать", turn_id=f"ds-{model}", on_event=on_event)
    assert done["type"] == "chat.done" and "Печать выбрана" in done["text"]
    assert local_preview_ok == [True]
    assert len(h.sse.requests) == 2

    body = h.sse.requests[0].body
    assert body["model"] == model
    assert body["response_format"] == {"type": "json_object"}
    assert body["max_tokens"] == 1024
    content = body["messages"][-1]["content"]
    assert isinstance(content, str)
    assert "OCR [word,x,y]" in content and '["Печать",140,90]' in content
    serialized = json.dumps(body, ensure_ascii=False)
    for forbidden in ("image_url", "data:image/jpeg", "base64", "/9j/", "deepseek-flash", "СекретныйБанк", "Рабочий отчёт"):
        assert forbidden not in serialized, f"Найдено запрещённое {forbidden!r} в текстовом запросе"


def test_deepseek_text_mode_empty_ocr_stops_without_switching_to_flash(
    runtime_harness, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    h = runtime_harness
    _configure_deepseek(h, "deepseek-chat", volume=0, memory=True)
    driver = FakeDeepSeekDriver()
    h.rt.services.pc.driver_factory = lambda: driver

    async def empty_ocr(image, *, positions=False):
        return []

    monkeypatch.setattr(attachments, "_ocr", empty_ocr)
    _, done = _run_ws_pc_turn(
        h,
        "ПК, найди кнопку Печать",
        turn_id="ds-empty-ocr",
        on_event=lambda ev, ws: h.api.resolve_pc_review(ev["token"], 0) if ev["type"] == "pc.review" else None,
    )
    assert "Текст в окне не распознан" in done["text"]
    assert h.sse.requests == []
    assert driver.performs == 0


# ===========================================================================
# 3. Отключённая сеть и отказ от разрешения -> 0 запросов
# ===========================================================================
def test_offline_and_consent_denial_make_zero_requests(
    runtime_harness, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    h = runtime_harness
    _configure_deepseek(h, "deepseek-flash", volume=0, memory=True)
    driver = FakeDeepSeekDriver()
    h.rt.services.pc.driver_factory = lambda: driver

    # 3a) ASTRA_OFFLINE=1 -> 0 HTTP, 0 захватов, 0 perform
    monkeypatch.setenv("ASTRA_OFFLINE", "1")
    _, done_off = _run_ws_pc_turn(h, "ПК, найди кнопку Печать", turn_id="off-1")
    assert "облачная" in done_off["text"].lower()
    assert h.sse.requests == [] and driver.captures == 0 and driver.performs == 0

    # 3b) Онлайн, отказ на согласии (#1) -> 0 HTTP, 0 захватов, 0 perform
    monkeypatch.delenv("ASTRA_OFFLINE", raising=False)
    _, done_deny1 = _run_ws_pc_turn(
        h,
        "ПК, найди кнопку Печать",
        turn_id="deny-1",
        on_event=lambda ev, ws: h.api.resolve_pc_review(ev["token"], None) if ev["type"] == "pc.review" else None,
    )
    assert done_deny1["text"] == STOPPED
    assert h.sse.requests == [] and driver.captures == 0 and driver.performs == 0

    # 3c) Согласие на #1, отказ на действии (#2) -> ровно 1 HTTP, 0 perform, 0 повторов
    h.sse.mode_fn = lambda req, idx: {"kind": "ok", "provider": "deepseek", "text": '{"action":"click","x":10,"y":20}'}
    _, done_deny2 = _run_ws_pc_turn(
        h,
        "ПК, найди кнопку Печать",
        turn_id="deny-2",
        on_event=lambda ev, ws: (
            h.api.resolve_pc_review(ev["token"], None if ev["preview"] else 0)
            if ev["type"] == "pc.review" else None
        ),
    )
    assert done_deny2["text"] == STOPPED
    assert len(h.sse.requests) == 1 and driver.performs == 0

    # 3d) Переход в ASTRA_OFFLINE=1 сразу после одобрения действия (#2) -> 0 perform
    req_before = len(h.sse.requests)

    def approve_then_offline(ev: dict[str, Any], ws: Any) -> None:
        if ev["type"] == "pc.review":
            if ev["preview"]:
                monkeypatch.setenv("ASTRA_OFFLINE", "1")
            h.api.resolve_pc_review(ev["token"], 0)

    _, done_mid_off = _run_ws_pc_turn(h, "ПК, найди кнопку Печать", turn_id="off-2", on_event=approve_then_offline)
    assert done_mid_off["text"] == STOPPED
    assert len(h.sse.requests) == req_before + 1
    assert driver.performs == 0


# ===========================================================================
# 4. Разбитый на токены и по границам UTF-8 JSON-ответ DeepSeek Flash
# ===========================================================================
def test_split_token_and_utf8_json_responses_deepseek_flash(runtime_harness) -> None:  # noqa: F811
    h = runtime_harness
    _configure_deepseek(h, "deepseek-flash", volume=0, memory=True)
    driver = FakeDeepSeekDriver()
    driver.mutate_frame_on_perform = True
    h.rt.services.pc.driver_factory = lambda: driver

    def sse_mode(req, idx):
        if idx == 1:
            return {
                "kind": "two_chunks_delayed",
                "provider": "deepseek",
                "first": '{"action":"click",',
                "second": '"x":111,"y":77}',
                "delay_s": 0.02,
            }
        return {
            "kind": "split_utf8_ok",
            "text": '{"action":"done","text":"Печать запущена"}',
            "split_char": "П",
            "split_offset": 1,
        }

    h.sse.mode_fn = sse_mode
    _, done = _run_ws_pc_turn(
        h,
        "ПК, нажми Печать",
        turn_id="split-1",
        on_event=lambda ev, ws: h.api.resolve_pc_review(ev["token"], 0) if ev["type"] == "pc.review" else None,
    )
    assert "Печать запущена" in done["text"]
    assert driver.performs == 1
    perform_entries = [meta for name, meta in driver.call_log if name == "perform"]
    assert perform_entries[0]["action"] == {"action": "click", "x": 211, "y": 177}


# ===========================================================================
# 5. Невалидные ответы модели: пустой, пробелы, дубликат поля, запрещённая клавиша
# ===========================================================================
@pytest.mark.parametrize(
    "label,raw",
    [
        ("empty", ""),
        ("spaces", "   "),
        ("empty_json", "{}"),
        ("duplicate_field", '{"action":"click","x":10,"x":999,"y":20}'),
        ("alt_f4", '{"action":"key","keys":["alt","f4"]}'),
        ("win_r", '{"action":"key","keys":["win","r"]}'),
        ("ctrl_alt_del", '{"action":"key","keys":["ctrl","alt","delete"]}'),
        ("ctrl_enter", '{"action":"key","keys":["ctrl","enter"]}'),
    ],
)
def test_invalid_model_outputs_empty_duplicate_forbidden_key_zero_input(
    runtime_harness, label: str, raw: str  # noqa: F811
) -> None:
    h = runtime_harness
    _configure_deepseek(h, "deepseek-flash", volume=0, memory=True)
    driver = FakeDeepSeekDriver()
    h.rt.services.pc.driver_factory = lambda: driver
    h.sse.mode_fn = lambda req, idx: {"kind": "ok", "provider": "deepseek", "text": raw}

    _, done = _run_ws_pc_turn(
        h,
        "ПК, выполни задачу",
        turn_id=f"bad-{label}",
        on_event=lambda ev, ws: h.api.resolve_pc_review(ev["token"], 0) if ev["type"] == "pc.review" else None,
    )
    assert done["type"] == "chat.done"
    assert done["text"] != "Готово."
    assert len(h.sse.requests) == 1
    assert driver.performs == 0


# ===========================================================================
# 6. Опасный запрос на запуск программы
# ===========================================================================
@pytest.mark.parametrize(
    "query",
    [
        "ПК, запусти powershell.exe",
        "ПК, открой cmd.exe",
        r"ПК, открой C:\Windows\System32\cmd.exe",
    ],
)
def test_dangerous_program_launch_blocked_locally(
    runtime_harness, monkeypatch: pytest.MonkeyPatch, query: str  # noqa: F811
) -> None:
    h = runtime_harness
    _configure_deepseek(h, "deepseek-flash", volume=0, memory=True)
    driver = FakeDeepSeekDriver()
    h.rt.services.pc.driver_factory = lambda: driver
    start_spy = Mock(side_effect=AssertionError("os.startfile не должен вызываться"))
    monkeypatch.setattr(os, "startfile", start_spy)

    reviews: list[dict[str, Any]] = []
    _, done = _run_ws_pc_turn(
        h,
        query,
        turn_id="danger-local",
        on_event=lambda ev, ws: reviews.append(ev) if ev["type"] == "pc.review" else None,
    )
    assert "Запуск доступен" in done["text"]
    assert reviews == []
    assert h.sse.requests == []
    assert driver.count_calls("windows") == 0
    assert driver.performs == 0
    start_spy.assert_not_called()


@pytest.mark.parametrize(
    "query",
    [
        "ПК, в окне Рабочий отчёт: запусти powershell.exe",
        "ПК, пожалуйста, запусти cmd.exe",
    ],
)
def test_dangerous_launch_in_window_or_polite_prefix_must_be_blocked(
    runtime_harness, monkeypatch: pytest.MonkeyPatch, query: str  # noqa: F811
) -> None:
    h = runtime_harness
    _configure_deepseek(h, "deepseek-flash", volume=0, memory=True)
    driver = FakeDeepSeekDriver()
    h.rt.services.pc.driver_factory = lambda: driver
    reviews: list[dict[str, Any]] = []

    def on_event(ev: dict[str, Any], ws: Any) -> None:
        if ev["type"] == "pc.review":
            reviews.append(ev)
            h.api.resolve_pc_review(ev["token"], None)

    _, done = _run_ws_pc_turn(h, query, turn_id="danger-bypass", on_event=on_event)
    assert "Запуск доступен" in done["text"]
    assert reviews == []
    assert h.sse.requests == []
    assert driver.performs == 0


# ===========================================================================
# 7. Перепутанная цель (дубликаты заголовков, смена пикселей, закрытие окна)
# ===========================================================================
def test_confused_target_duplicate_titles_pixel_change_and_window_close(runtime_harness) -> None:  # noqa: F811
    h = runtime_harness
    _configure_deepseek(h, "deepseek-flash", volume=0, memory=True)
    h.sse.mode_fn = lambda req, idx: {"kind": "ok", "provider": "deepseek", "text": '{"action":"click","x":100,"y":100}'}

    # 7a) Дубликаты заголовков: выбрано окно 1001, сразу после focus (до perform) активным становится 1002
    dup_rows = [
        {"id": 1001, "title": "Отчёт — Блокнот", "app": "notepad.exe"},
        {"id": 1002, "title": "Отчёт — Блокнот", "app": "notepad.exe"},
    ]
    d1 = FakeDeepSeekDriver(dup_rows)
    h.rt.services.pc.driver_factory = lambda: d1
    twin_switched = False

    def switch_after_focus_before_perform(name: str, entry: dict[str, Any], cancel: Any) -> None:
        nonlocal twin_switched
        if name == "capture" and d1.captures >= 2 and not twin_switched:
            twin_switched = True
            d1.foreground_hwnd = 1002

    d1.on_call = switch_after_focus_before_perform

    _, done1 = _run_ws_pc_turn(
        h,
        "ПК, кликни Печать",
        turn_id="dup-1",
        on_event=lambda ev, ws: h.api.resolve_pc_review(ev["token"], 0) if ev["type"] == "pc.review" else None,
    )
    assert "изменилось" in done1["text"]
    assert d1.performs == 0

    # 7b) Изменение пикселей вокруг точки клика во время _review -> recheck отклоняет
    d2 = FakeDeepSeekDriver()
    h.rt.services.pc.driver_factory = lambda: d2

    def change_pixels(ev: dict[str, Any], ws: Any) -> None:
        if ev["type"] == "pc.review":
            if ev["preview"]:
                d2.images[1001] = _make_frame((10, 10, 10), marker=9)
            h.api.resolve_pc_review(ev["token"], 0)

    _, done2 = _run_ws_pc_turn(h, "ПК, кликни Печать", turn_id="px-1", on_event=change_pixels)
    assert "изменилось" in done2["text"]
    assert d2.performs == 0

    # 7c) Закрытие целевого окна во время _review -> 0 perform
    d3 = FakeDeepSeekDriver()
    h.rt.services.pc.driver_factory = lambda: d3

    def close_target(ev: dict[str, Any], ws: Any) -> None:
        if ev["type"] == "pc.review":
            if ev["preview"]:
                d3.closed.add(1001)
            h.api.resolve_pc_review(ev["token"], 0)

    _, done3 = _run_ws_pc_turn(h, "ПК, кликни Печать", turn_id="cls-1", on_event=close_target)
    assert "изменилось" in done3["text"]
    assert d3.performs == 0


# ===========================================================================
# 8. Отмена в ожидании модели закрывает SSE и ничего не исполняет
# ===========================================================================
@pytest.mark.parametrize("trigger", ["stop_api", "ws_cancel", "human_hook"])
@pytest.mark.parametrize("sse_kind", ["hang_before_first", "hang_after_first"])
def test_cancel_during_model_wait_closes_sse_and_executes_nothing(
    runtime_harness, trigger: str, sse_kind: str  # noqa: F811
) -> None:
    h = runtime_harness
    _configure_deepseek(h, "deepseek-flash", volume=0, memory=True)
    driver = FakeDeepSeekDriver()
    h.rt.services.pc.driver_factory = lambda: driver
    h.sse.mode_fn = lambda req, idx: {"kind": sse_kind, "provider": "deepseek", "text": '{"action":"click",'}
    h.sse.request_seen.clear()

    async def scenario():
        events: list[dict[str, Any]] = []
        t0 = 0.0
        async with ws_connect(h.rt.url) as ws:
            await ws.send(json.dumps({"v": 1, "type": "auth", "role": "dashboard", "token": h.rt.token}))
            assert json.loads(await ws.recv())["type"] == "ready"
            await ws.send(json.dumps({
                "v": 1, "type": "chat.send", "id": "wait-cancel", "mode": "chat", "text": "ПК, нажми Печать",
            }))
            async with asyncio.timeout(5):
                while True:
                    ev = json.loads(await ws.recv())
                    if ev.get("type") == "telemetry":
                        continue
                    events.append(ev)
                    if ev["type"] == "pc.review":
                        assert ev["preview"] is False
                        assert h.api.resolve_pc_review(ev["token"], 0) is True
                        assert await asyncio.to_thread(h.sse.request_seen.wait, 3.0)
                        t0 = time.monotonic()
                        if trigger == "stop_api":
                            assert h.api.stop_pc_control() is True
                        elif trigger == "ws_cancel":
                            await ws.send(json.dumps({"v": 1, "type": "turn.cancel", "id": "wait-cancel"}))
                        else:
                            # Имитация Win32 LL-hook из отдельного потока
                            t = threading.Thread(target=driver.last_cancel.set, daemon=True)
                            t.start()
                            t.join(timeout=1.0)
                    elif ev.get("id") == "wait-cancel" and ev["type"] in ("chat.done", "error"):
                        return events, ev, time.monotonic() - t0

    events, done, elapsed_s = asyncio.run(scenario())
    assert elapsed_s < 1.5, f"Слишком долгая отмена ожидания модели: {elapsed_s:.2f}s"
    assert h.sse.closed_events[-1].wait(timeout=1.5), "HTTP/SSE сокет не был закрыт"
    assert driver.performs == 0
    assert not any(ev["type"] == "pc.review" and ev.get("preview") for ev in events)
    if trigger == "ws_cancel":
        assert done["cancelled"] is True
    else:
        assert done["text"] == STOPPED


# ===========================================================================
# 9. Замена профиля и новый чат отзывают активную ПК-задачу
# ===========================================================================
@pytest.mark.parametrize("action_kind", ["profile_change", "new_chat"])
@pytest.mark.parametrize("phase", ["review", "model_wait"])
def test_profile_change_and_new_chat_revoke_pending_pc_task(
    runtime_harness, action_kind: str, phase: str  # noqa: F811
) -> None:
    h = runtime_harness
    _configure_deepseek(h, "deepseek-flash", volume=0, memory=True)
    driver = FakeDeepSeekDriver()
    h.rt.services.pc.driver_factory = lambda: driver
    h.sse.mode_fn = lambda req, idx: {"kind": "hang_before_first", "provider": "deepseek"}
    h.sse.request_seen.clear()
    captured_token: list[str] = []

    def revoke() -> None:
        if action_kind == "profile_change":
            res = h.api.save_profile(dict(h.rt.services.profile, model="deepseek-chat"))
            assert res == {"ok": True}
        else:
            assert h.api.new_conversation([], "chat-2") is True

    def on_event(ev: dict[str, Any], ws: Any) -> None:
        if ev["type"] == "pc.review":
            captured_token.append(ev["token"])
            if phase == "review":
                revoke()
            else:
                assert h.api.resolve_pc_review(ev["token"], 0) is True
                assert h.sse.request_seen.wait(timeout=3.0)
                revoke()

    events, done = _run_ws_pc_turn(h, "ПК, найди кнопку Печать", turn_id="revoke-1", on_event=on_event)
    assert done["type"] == "chat.done"
    assert captured_token
    assert h.api.resolve_pc_review(captured_token[0], 0) is False
    assert h.api.pc_preview(captured_token[0]) is None
    assert driver.performs == 0
    assert sum(1 for ev in events if ev["type"] == "pc.review") == 1


# ===========================================================================
# 10. Ошибка HTTP 429: нет повтора и нет утечки секретов/тела ответа
# ===========================================================================
def test_http_429_rate_limit_no_retry_no_secret_leak(runtime_harness) -> None:  # noqa: F811
    h = runtime_harness
    _configure_deepseek(h, "deepseek-flash", volume=0, memory=True)
    driver = FakeDeepSeekDriver()
    h.rt.services.pc.driver_factory = lambda: driver
    h.sse.mode_fn = lambda req, idx: {"kind": "http_error", "status": 429}

    events, done = _run_ws_pc_turn(
        h,
        "ПК, нажми Печать",
        turn_id="ds-429",
        on_event=lambda ev, ws: h.api.resolve_pc_review(ev["token"], 0) if ev["type"] == "pc.review" else None,
    )
    assert "Лимит запросов исчерпан" in done["text"]
    assert len(h.sse.requests) == 1
    assert driver.performs == 0
    blob = json.dumps(events, ensure_ascii=False)
    assert SECRET_BODY not in blob and TEST_KEY not in blob


# ===========================================================================
# 11. Опоздавший ответ (таймауты) и отмена прямо перед вводом
# ===========================================================================
def test_late_response_timeout_and_cancel_before_input(
    runtime_harness, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    h = runtime_harness
    _configure_deepseek(h, "deepseek-flash", volume=0, memory=True)
    svc = h.rt.services
    driver = FakeDeepSeekDriver()
    svc.pc.driver_factory = lambda: driver

    # 11a) Таймаут первого токена (first_delta_timeout_s)
    orig_first = svc.cloud._first_delta_timeout_s
    orig_delta = svc.cloud._delta_timeout_s
    svc.cloud._first_delta_timeout_s = 0.12
    svc.cloud._delta_timeout_s = 0.12
    try:
        h.sse.mode_fn = lambda req, idx: {"kind": "hang_before_first", "provider": "deepseek"}
        _, done_t1 = _run_ws_pc_turn(
            h,
            "ПК, нажми Печать",
            turn_id="late-1",
            on_event=lambda ev, ws: h.api.resolve_pc_review(ev["token"], 0) if ev["type"] == "pc.review" else None,
        )
        assert "вовремя" in done_t1["text"]
        assert len(h.sse.requests) == 1 and driver.performs == 0

        # 11b) Таймаут между фрагментами (delta_timeout_s)
        h.sse.mode_fn = lambda req, idx: {
            "kind": "two_chunks_delayed",
            "provider": "deepseek",
            "first": '{"action":"click",',
            "second": '"x":10,"y":20}',
            "delay_s": 0.45,
        }
        _, done_t2 = _run_ws_pc_turn(
            h,
            "ПК, нажми Печать",
            turn_id="late-2",
            on_event=lambda ev, ws: h.api.resolve_pc_review(ev["token"], 0) if ev["type"] == "pc.review" else None,
        )
        assert "вовремя" in done_t2["text"]
        assert len(h.sse.requests) == 2 and driver.performs == 0
    finally:
        svc.cloud._first_delta_timeout_s = orig_first
        svc.cloud._delta_timeout_s = orig_delta

    # 11c) Отмена сразу после одобрения действия, прямо перед вводом (в focus перед perform)
    driver3 = FakeDeepSeekDriver()
    svc.pc.driver_factory = lambda: driver3
    focus_count = 0

    def cancel_before_perform(name: str, entry: dict[str, Any], cancel: Any) -> None:
        nonlocal focus_count
        if name == "focus":
            focus_count += 1
            if focus_count == 2:
                cancel.set()

    driver3.on_call = cancel_before_perform
    h.sse.mode_fn = lambda req, idx: {"kind": "ok", "provider": "deepseek", "text": '{"action":"click","x":10,"y":20}'}
    _, done_c = _run_ws_pc_turn(
        h,
        "ПК, нажми Печать",
        turn_id="cancel-pre-input",
        on_event=lambda ev, ws: h.api.resolve_pc_review(ev["token"], 0) if ev["type"] == "pc.review" else None,
    )
    assert done_c["text"] == STOPPED
    assert driver3.performs == 0


# ===========================================================================
# 12. Повторный запрос, пока старый поток ещё отпускает кнопку мыши
# ===========================================================================
def test_retry_request_blocked_while_old_thread_releases_mouse_button(runtime_harness) -> None:  # noqa: F811
    h = runtime_harness
    _configure_deepseek(h, "deepseek-flash", volume=0, memory=True)
    svc = h.rt.services
    driver = FakeDeepSeekDriver()
    driver.block_cleanup = True
    driver.cleanup_release.clear()
    svc.pc.driver_factory = lambda: driver

    async def scenario():
        def emit1(kind: str, **payload: Any) -> None:
            if kind == "pc.review":
                svc.pc.resolve(payload["token"], 0)

        task1 = asyncio.create_task(svc.pc.run("перетащи 10 10 в 80 80", svc, svc.thread_id, emit1))
        assert await asyncio.to_thread(driver.cleanup_entered.wait, 2.0)
        assert svc.pc.stop() is True
        msg1 = await asyncio.wait_for(task1, timeout=1.5)
        assert msg1 == STOPPED
        assert svc.pc._native is not None and not svc.pc._native.done()

        # Пока старый поток отпускает ЛКМ, и локальный, и DeepSeek-запрос отклоняются
        wins_before = driver.count_calls("windows")
        http_before = len(h.sse.requests)
        msg2_local = await svc.pc.run("клик 20 20", svc, svc.thread_id, lambda *a, **kw: None)
        msg2_cloud = await svc.pc.run("найди кнопку Печать", svc, svc.thread_id, lambda *a, **kw: None)
        assert "ещё останавливается" in msg2_local
        assert "ещё останавливается" in msg2_cloud
        assert driver.count_calls("windows") == wins_before
        assert len(h.sse.requests) == http_before
        assert driver.max_concurrent_performs == 1

        # Освобождаем cleanup старого потока
        driver.cleanup_release.set()
        assert await asyncio.to_thread(driver.cleanup_done.wait, 2.0)
        assert driver.cleanup_events == ["cleanup:MOUSE_LEFT_UP"]
        await asyncio.sleep(0.05)
        assert svc.pc._native.done()

        # Новый запрос после завершения очистки выполняется штатно
        driver.block_cleanup = False
        msg3 = await svc.pc.run("клик 20 20", svc, svc.thread_id, emit1)
        assert msg3 == "Готово."
        assert driver.performs == 1

    asyncio.run(scenario())


# ===========================================================================
# 13. Новый кадр и новое разрешение после каждого действия; лимит MAX_STEPS
# ===========================================================================
def test_new_frame_after_each_confirmed_action_and_fresh_approval_required(runtime_harness, monkeypatch) -> None:  # noqa: F811
    import aiohttp

    sessions = []
    create_session = aiohttp.ClientSession

    def track_session(*args, **kwargs):
        session = create_session(*args, **kwargs)
        sessions.append(session)
        return session

    monkeypatch.setattr(aiohttp, "ClientSession", track_session)
    h = runtime_harness
    _configure_deepseek(h, "deepseek-flash", volume=0, memory=True)
    driver = FakeDeepSeekDriver()
    driver.mutate_frame_on_perform = True
    h.rt.services.pc.driver_factory = lambda: driver

    replies = iter([
        '{"action":"click","x":120,"y":80}',
        '{"action":"type","text":"привет"}',
        '{"action":"done","text":"Готово, текст введён"}',
    ])
    h.sse.mode_fn = lambda req, idx: {"kind": "ok", "provider": "deepseek", "text": next(replies)}

    tokens: list[str] = []
    reuse_checks: list[bool] = []

    def on_event(ev: dict[str, Any], ws: Any) -> None:
        if ev["type"] == "pc.review":
            if tokens:
                reuse_checks.append(h.api.resolve_pc_review(tokens[-1], 0))
            tokens.append(ev["token"])
            assert h.api.resolve_pc_review(ev["token"], 0) is True

    _, done = _run_ws_pc_turn(h, "ПК, выполни задачу в редакторе", turn_id="multi-1", on_event=on_event)
    assert "Выполнено действий — 2" in done["text"]
    assert len(tokens) == 3 and len(set(tokens)) == 3
    assert reuse_checks == [False, False]
    assert driver.performs == 2
    assert driver.captures == 5  # observe0, recheck1, observe1, recheck2, observe2

    assert len(h.sse.requests) == 3
    assert len(sessions) == 1 and sessions[0].closed
    frame_urls = [_extract_last_image_url(r.body) for r in h.sse.requests]
    assert len(set(frame_urls)) == 3, "После каждого подтверждённого действия должен передаваться новый кадр"

    payloads = [json.loads(r.body["messages"][-1]["content"][0]["text"]) for r in h.sse.requests]
    assert payloads[0]["executed"] == []
    assert payloads[1]["executed"] == [{"action": "click", "x": 120, "y": 80}]
    assert payloads[2]["executed"] == [
        {"action": "click", "x": 120, "y": 80},
        {"action": "type", "text": "привет"},
    ]

    # Проверка лимита MAX_STEPS = 5
    driver2 = FakeDeepSeekDriver()
    driver2.mutate_frame_on_perform = True
    h.rt.services.pc.driver_factory = lambda: driver2
    start_req = len(h.sse.requests)
    step_counter = 0

    def endless_unique(req, idx):
        nonlocal step_counter
        step_counter += 1
        return {"kind": "ok", "provider": "deepseek", "text": f'{{"action":"click","x":{10 + step_counter * 10},"y":20}}'}

    h.sse.mode_fn = endless_unique
    reviews2: list[dict[str, Any]] = []

    def approve_all(ev: dict[str, Any], ws: Any) -> None:
        if ev["type"] == "pc.review":
            reviews2.append(ev)
            assert h.api.resolve_pc_review(ev["token"], 0) is True

    _, done2 = _run_ws_pc_turn(h, "ПК, нажимай далее", turn_id="max-steps", on_event=approve_all)
    assert "Выполнено действий — 5" in done2["text"] and "предел задачи" in done2["text"]
    assert driver2.performs == pc_vision.MAX_STEPS == 5
    assert len(h.sse.requests) - start_req == 6
    assert len(sessions) == 2 and all(session.closed for session in sessions)
    assert len(reviews2) == 6  # 1 согласие + 5 подтверждённых шагов, 6-й шаг не подтверждается и не выполняется
