"""Приказ № 7 · Neon 1 · запуск приложений, браузера и голос через Runtime -> Pipeline -> заглушка Windows.

Независимая проверка на общем дереве без правки общих исходников, без запуска реальных
приложений, браузера, микрофона, сети за пределами 127.0.0.1 и без чтения профиля владельца.

Защита стенда:
- Модульный ``sys.addaudithook`` блокирует любые не-loopback сокеты/DNS, реальный ``os.startfile``
  и ``subprocess.Popen`` (всё перехвачено заглушками до исполнения команд).
- Все прерывания перед отложенным запуском синхронизируются барьерами ``Event`` (без таймеров).
- Проверки не ослабляются: любой сбой или несоответствие требованиям приказа падает явно
  с точным вводом и хронологическим журналом заглушек.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import sys
import threading
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
PARENT_ROOT = REPO_ROOT.parent
if str(PARENT_ROOT) not in sys.path:
    sys.path.insert(0, str(PARENT_ROOT))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from astra_assistant.app import (  # noqa: E402
    assistant_services as desk,
    cloud_ai,
    config as cfg_mod,
    desktop_intents,
)
from astra_assistant.app.assistant_services import AssistantServices  # noqa: E402
from astra_assistant.app.contracts import PcmChunk  # noqa: E402
from astra_assistant.app.pipeline import Pipeline  # noqa: E402
from astra_assistant.app.providers.memory import SQLiteMemory  # noqa: E402
from astra_assistant.app.runtime import Runtime  # noqa: E402

# ---------------------------------------------------------------------------
# Модульная блокировка небезопасных системных событий
# ---------------------------------------------------------------------------
_ALLOWED_LOOPBACK = {"127.0.0.1", "::1", "localhost", "", None}
_AUDIT_INSTALLED = False
_AUDIT_ENABLED = False


def _safety_audit_hook(event: str, args: tuple[Any, ...]) -> None:
    if not _AUDIT_ENABLED:
        return
    if event == "os.startfile":
        raise AssertionError(f"Blocked REAL os.startfile call: {args!r}")
    if event == "subprocess.Popen":
        raise AssertionError(f"Blocked REAL subprocess.Popen call: {args!r}")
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
def _install_safety_hook():
    global _AUDIT_INSTALLED, _AUDIT_ENABLED
    if not _AUDIT_INSTALLED:
        sys.addaudithook(_safety_audit_hook)
        _AUDIT_INSTALLED = True
    _AUDIT_ENABLED = True
    try:
        yield
    finally:
        _AUDIT_ENABLED = False


# ---------------------------------------------------------------------------
# Вспомогательные функции и статистика задержек
# ---------------------------------------------------------------------------
def _percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((p / 100.0) * (len(ordered) - 1)))))
    return round(ordered[idx], 3)


def _format_stats_ms(samples_ns: list[int]) -> dict[str, Any]:
    ms = [n / 1_000_000.0 for n in samples_ns]
    return {
        "n": len(ms),
        "p50_ms": _percentile(ms, 50),
        "p95_ms": _percentile(ms, 95),
        "max_ms": round(max(ms), 3) if ms else 0.0,
    }


def _browser_start_path() -> Path:
    return (REPO_ROOT / "ui" / "browser_start.html").resolve()


class _LoggedFakePCDriver:
    """Минимальный синтетический Win32-драйвер для PCControl (без живых окон)."""

    def __init__(self, trace: list[tuple[str, Any]]) -> None:
        self.trace = trace
        self.guarded = False

    @contextmanager
    def watch(self, cancel: Any):
        assert not self.guarded
        self.guarded = True
        self.trace.append(("pc.watch.enter", None))
        try:
            yield
        finally:
            self.guarded = False
            self.trace.append(("pc.watch.exit", None))

    def foreground(self) -> int:
        return 101

    def pointer(self) -> tuple[int, tuple[int, int]]:
        return 101, (200, 200)

    def windows(self, *, only: int | None = None) -> list[dict[str, Any]]:
        row = {"id": 101, "pid": 4242, "title": "Блокнот", "app": "notepad.exe"}
        return [row] if only in (None, 101) else []

    def focus(self, hwnd: int, cancel: Any) -> None:
        if cancel.is_set():
            raise InterruptedError
        self.trace.append(("pc.focus", hwnd))

    def area(self, hwnd: int) -> tuple[int, int, int, int]:
        return (0, 0, 800, 600)

    def field(self, hwnd: int) -> int:
        return 11

    def check(self, hwnd: int, cancel: Any) -> None:
        if cancel.is_set():
            raise InterruptedError

    def capture(self, hwnd: int, cancel: Any):
        raise AssertionError("Неожиданный захват экрана в сценарии запуска")

    def perform(self, action: dict[str, Any], hwnd: int, area: Any, cancel: Any) -> None:
        raise AssertionError(f"Неожиданный ввод Win32: {action!r}")


class _FakeCore:
    """Заглушка core с журналом publish, playback, drain и capture_running."""

    API_VERSION = 1

    def __init__(self, trace: list[tuple[str, Any]], events: list[dict[str, Any]]) -> None:
        self.trace = trace
        self.events = events
        self._epoch = 0
        self._capture = False
        self.drain_entered = threading.Event()
        self.drain_release = threading.Event()
        self.drain_release.set()
        self.cancelled_epochs: list[int] = []
        self.written_pcm_bytes = 0
        self.lock = threading.Lock()

    def begin_playback(self) -> int:
        with self.lock:
            self._epoch += 1
            return self._epoch

    def cancel_playback(self, epoch: int) -> bool:
        self.cancelled_epochs.append(epoch)
        self.trace.append(("core.cancel_playback", epoch))
        return True

    def write_pcm(self, epoch: int, block: bytes, rate: int) -> bool:
        if epoch in self.cancelled_epochs:
            return False
        self.written_pcm_bytes += len(block)
        return True

    def drain_playback(self, epoch: int) -> bool:
        self.trace.append(("core.drain.enter", epoch))
        self.drain_entered.set()
        self.drain_release.wait(timeout=5.0)
        ok = epoch not in self.cancelled_epochs
        self.trace.append(("core.drain.exit", ok))
        return ok

    def capture_running(self) -> bool:
        return self._capture

    def set_capture(self, running: bool) -> None:
        self._capture = running

    def release_output(self, epoch: int | None) -> None:
        return None

    def publish(self, raw: str) -> None:
        msg = json.loads(raw)
        self.events.append(msg)
        if msg.get("type") in ("mic.state", "warning", "error", "chat.done", "voice.done"):
            self.trace.append((f"event.{msg['type']}", msg.get("text") or msg.get("message")))


class _FakeLocalSTT:
    def __init__(self, trace: list[tuple[str, Any]]) -> None:
        self.trace = trace
        self.next_text = ""
        self.calls: list[int] = []

    async def transcribe(self, pcm: bytes, rate: int) -> str:
        self.calls.append(len(pcm))
        self.trace.append(("stt.transcribe", self.next_text))
        return self.next_text


class _FakeTTS:
    def __init__(self, trace: list[tuple[str, Any]]) -> None:
        self.trace = trace
        self.calls: list[str] = []
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.release.set()

    async def synthesize_stream(self, clause: str, mood: str, voice: str):
        self.calls.append(clause)
        self.trace.append(("tts.speak", clause))
        self.started.set()
        await self.release.wait()
        yield PcmChunk(bytes(960), 24000)


class _LaunchHarness:
    """Сквозной стенд: Runtime -> Pipeline -> AssistantServices / PCControl -> заглушка os.startfile."""

    def __init__(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        *,
        offline: str = "1",
        volume: int = 100,
        wake_name: str = "Астра",
        wake_only: bool = False,
        provider: str = "none",
        model: str = "",
        memory: bool = True,
    ) -> None:
        monkeypatch.setenv("ASTRA_OFFLINE", offline)
        self.tmp_path = tmp_path
        self.monkeypatch = monkeypatch
        self.trace: list[tuple[str, Any]] = []
        self.events: list[dict[str, Any]] = []
        self.startfile_calls: list[str] = []
        self.startfile_error: OSError | None = None
        self.cloud_calls: list[dict[str, Any]] = []
        self.search_calls: list[str] = []
        self.cloud_reply: list[str] = []

        def fake_startfile(target: str) -> None:
            self.startfile_calls.append(str(target))
            self.trace.append(("os.startfile", str(target)))
            if self.startfile_error is not None:
                raise self.startfile_error

        monkeypatch.setattr(desktop_intents.os, "startfile", fake_startfile, raising=False)
        monkeypatch.setattr(desk.os, "startfile", fake_startfile, raising=False)
        monkeypatch.setattr(os, "startfile", fake_startfile, raising=False)

        async def fake_stream(*args, **kwargs):
            # CloudSession invokes cloud_ai.stream(provider, model, key, messages) positionally.
            provider_arg = args[0] if len(args) > 0 else kwargs.get("provider")
            model_arg = args[1] if len(args) > 1 else kwargs.get("model")
            messages_arg = args[3] if len(args) > 3 else kwargs.get("messages")
            call = {"provider": provider_arg, "model": model_arg, "messages": messages_arg}
            self.cloud_calls.append(call)
            self.trace.append(("cloud.stream", model_arg))
            for chunk in list(self.cloud_reply):
                yield chunk

        async def fake_search(query: str):
            self.search_calls.append(query)
            self.trace.append(("cloud.search", query))
            return []

        async def fake_brave(query: str, key: str):
            self.search_calls.append(f"brave:{query}")
            self.trace.append(("cloud.search_brave", query))
            return []

        monkeypatch.setattr(cloud_ai, "stream", fake_stream)
        monkeypatch.setattr(cloud_ai, "search", fake_search)
        monkeypatch.setattr(cloud_ai, "search_brave", fake_brave)

        self.services = AssistantServices(tmp_path)
        self.services.save(
            profile=dict(
                desk.DEFAULT,
                wake_name=wake_name,
                wake_only=wake_only,
                volume=volume,
                provider=provider,
                model=model,
                memory=memory,
            ),
            commands=[desk.EXAMPLE],
        )
        self.services.keys.require = Mock(return_value="fake-loopback-key")
        self.driver = _LoggedFakePCDriver(self.trace)
        self.services.pc.driver_factory = lambda: self.driver

        self.memory = SQLiteMemory(tmp_path / "memory.sqlite")
        self.core = _FakeCore(self.trace, self.events)
        self.stt = _FakeLocalSTT(self.trace)
        self.tts = _FakeTTS(self.trace)
        self.tts.cache = {}

        self.runtime = Runtime.__new__(Runtime)
        self.runtime.core = self.core
        self.runtime.native = False
        self.runtime.local = self.stt
        self.runtime.access = Mock()
        self.runtime.access.effective.return_value = "xenia"
        self.runtime.services = self.services
        self.runtime.pipeline = Pipeline(
            self.core,
            self.stt,
            self.tts,
            self.services,
            self.memory,
            fast_path=self.services.action,
            services=self.services,
        )
        self.runtime.loop = asyncio.get_running_loop()
        self.runtime.exit = asyncio.Event()
        self.runtime._closing = threading.Event()
        self.runtime.started = None
        self.runtime.tasks = set()
        self.runtime.mic_warmup = None
        self.runtime._output_idle = None
        self.runtime._output_timeout = 3
        self.runtime.capture_lock = threading.RLock()
        self.runtime.capture_error = ""
        self.runtime._listening_generation = 0
        self.runtime._recognition = None
        self.runtime._speech_turn = None
        self.runtime.turn = self.runtime.turn_id = self.runtime.epoch = None
        self.runtime.active_voice = ""
        self.runtime._pc_stop_state = Runtime._new_pc_state()

    def clear_logs(self) -> None:
        self.trace.clear()
        self.events.clear()
        self.startfile_calls.clear()
        self.cloud_calls.clear()
        self.search_calls.clear()
        self.tts.calls.clear()
        self.stt.calls.clear()
        self.core.cancelled_epochs.clear()
        self.core.drain_entered.clear()
        self.core.drain_release.set()
        self.tts.started.clear()
        self.tts.release.set()

    async def wait_idle(self, timeout: float = 3.0) -> None:
        # Runtime.submit() schedules handle() via call_soon_threadsafe; yield first so it creates its task.
        await asyncio.sleep(0)
        deadline = time.monotonic() + timeout
        while self.runtime.tasks:
            rem = max(0.05, deadline - time.monotonic())
            await asyncio.wait_for(asyncio.gather(*list(self.runtime.tasks), return_exceptions=True), rem)
            await asyncio.sleep(0)

    async def send_chat(self, text: str, *, turn_id: str | None = None) -> tuple[list[dict[str, Any]], float]:
        self.clear_logs()
        self.core.set_capture(False)
        t0 = time.perf_counter_ns()
        res = self.runtime.submit(text, voice="xenia", turn_id=turn_id)
        assert res["queued"] is True
        await self.wait_idle()
        dt_ns = time.perf_counter_ns() - t0
        return list(self.events), dt_ns

    async def send_voice(
        self,
        text: str,
        *,
        use_stt_pcm: bool = True,
        turn_id: str | None = None,
    ) -> tuple[list[dict[str, Any]], float]:
        self.clear_logs()
        self.core.set_capture(True)
        self.stt.next_text = text
        t0 = time.perf_counter_ns()
        if use_stt_pcm:
            msg = {"type": "speech", "id": turn_id or "voice-turn", "vad_ms": 5.0}
            self.runtime.handle(msg, b"\x00\x01" * 160)
        else:
            msg = {"type": "speech", "id": turn_id or "voice-turn", "text": text, "stt_ms": 2.0, "vad_ms": 5.0}
            self.runtime.handle(msg, b"")
        await self.wait_idle()
        dt_ns = time.perf_counter_ns() - t0
        return list(self.events), dt_ns

    def done_events(self) -> list[dict[str, Any]]:
        return [e for e in self.events if e.get("type") in ("chat.done", "voice.done")]


def _run(coro):
    return asyncio.run(coro)


def _assert_single_browser_open(h: _LaunchHarness, label: str, *, expect_drain: bool) -> dict[str, Any]:
    done = h.done_events()
    assert len(done) == 1, f"[{label}] ожидался 1 chat.done, получено {done}; trace={h.trace}"
    assert done[0]["cancelled"] is False, f"[{label}] неожиданно отменён: {done[0]}; trace={h.trace}"
    assert len(h.startfile_calls) == 1, (
        f"[{label}] ожидался ровно 1 вызов os.startfile, получено {len(h.startfile_calls)}: "
        f"{h.startfile_calls!r}; events={h.events!r}; trace={h.trace!r}"
    )
    opened = Path(h.startfile_calls[0]).resolve()
    assert opened == _browser_start_path(), f"[{label}] открыт неожиданный путь: {opened}"
    assert not h.cloud_calls and not h.search_calls, (
        f"[{label}] не должно быть обращений к облачной модели/поиску: "
        f"cloud={h.cloud_calls}, search={h.search_calls}"
    )
    if expect_drain:
        assert ("core.drain.exit", True) in h.trace, f"[{label}] запуск не дождался drain: {h.trace}"
        drain_idx = h.trace.index(("core.drain.exit", True))
        open_idx = next(i for i, (k, _) in enumerate(h.trace) if k == "os.startfile")
        assert drain_idx < open_idx, f"[{label}] os.startfile выполнен до завершения озвучки: {h.trace}"
    return done[0]


# ---------------------------------------------------------------------------
# 1. Штатные команды браузера (чат и голос) + замер p50/p95
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("source", ["chat", "voice", "voice_wake_only"])
def test_full_address_with_short_wake_name_and_saved_browser_url(tmp_path, monkeypatch, source):
    async def scenario():
        h = _LaunchHarness(tmp_path, monkeypatch, wake_name="Астр", wake_only=source == "voice_wake_only",
                           offline="0", provider="deepseek", model="deepseek-flash")
        target = "https://example.invalid/"
        h.services.save(commands=[dict(phrase="открой браузер", action="url", target=target, enabled=True)])
        for phrase in ("астра открой браузер", "Астра, открой браузеров", "Астр, открой браузер"):
            send = h.send_chat if source == "chat" else h.send_voice
            await send(phrase)
            assert h.startfile_calls == [target]
            assert not h.cloud_calls and not h.search_calls
            assert len(h.done_events()) == 1 and h.done_events()[0].get("launch_sent") is True
    _run(scenario())


@pytest.mark.parametrize(
    "phrase",
    [
        "открой браузеров",
        "астра открой браузер",
        "Астра, открой браузеров",
        "ПК, открой браузер",
    ],
)
def test_chat_exact_browser_commands_single_launch(tmp_path, monkeypatch, phrase):
    async def scenario():
        h = _LaunchHarness(tmp_path, monkeypatch)
        done_ns: list[int] = []
        for i in range(5):
            _, dt_ns = await h.send_chat(phrase, turn_id=f"chat-{i}")
            _assert_single_browser_open(h, f"chat:{phrase}#{i}", expect_drain=(phrase != "ПК, открой браузер"))
            done_ns.append(dt_ns)
        print(f"METRIC chat[{phrase}] {_format_stats_ms(done_ns)} startfile_per_run=1")

    _run(scenario())


@pytest.mark.parametrize(
    "phrase,expect_drain",
    [
        ("астра открой браузер", True),
        ("Астра, открой браузеров", True),
        ("Астра, ПК, открой браузер", False),
    ],
)
@pytest.mark.parametrize("wake_only", [False, True])
def test_voice_addressed_browser_commands_single_launch(tmp_path, monkeypatch, phrase, expect_drain, wake_only):
    async def scenario():
        h = _LaunchHarness(tmp_path, monkeypatch, wake_only=wake_only)
        done_ns: list[int] = []
        for i in range(5):
            _, dt_ns = await h.send_voice(phrase, use_stt_pcm=True, turn_id=f"voice-{i}")
            _assert_single_browser_open(
                h, f"voice(wake_only={wake_only}):{phrase}#{i}", expect_drain=expect_drain
            )
            done_ns.append(dt_ns)
        print(f"METRIC voice(wake_only={wake_only})[{phrase}] {_format_stats_ms(done_ns)} startfile_per_run=1")

    _run(scenario())


def test_short_saved_profile_name_astr_accepts_full_astra(tmp_path, monkeypatch):
    async def scenario():
        h = _LaunchHarness(tmp_path, monkeypatch, wake_name="астр", wake_only=True)
        await h.send_voice("Астра, открой браузеров", use_stt_pcm=True)
        _assert_single_browser_open(h, "voice(wake_name=астр):Астра, открой браузеров", expect_drain=True)
        await h.send_voice("открой браузер", use_stt_pcm=True)
        assert not h.startfile_calls, f"Без имени не должен запускаться браузер: {h.trace}"

    _run(scenario())


# ---------------------------------------------------------------------------
# 2. Отсутствие имени и смена имени (wake_name)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "phrase",
    [
        "открой браузер",
        "открой браузеров",
        "Джарвис, открой браузер",
        "ПК, открой браузер",
        "Луна, открой браузер",
    ],
)
@pytest.mark.parametrize("wake_only", [False, True])
def test_voice_without_selected_name_never_launches(tmp_path, monkeypatch, phrase, wake_only):
    async def scenario():
        h = _LaunchHarness(tmp_path, monkeypatch, wake_name="Астра", wake_only=wake_only)
        await h.send_voice(phrase, use_stt_pcm=True)
        assert not h.startfile_calls, (
            f"Голос без выбранного имени ({phrase!r}, wake_only={wake_only}) запустил "
            f"{h.startfile_calls!r}; events={h.events!r}; trace={h.trace!r}"
        )
        assert not h.cloud_calls and not h.search_calls, f"Неожиданный облачный вызов: {h.trace}"
        if wake_only:
            assert any(
                e.get("type") == "mic.state" and "имени" in str(e.get("message", "")).lower()
                for e in h.events
            ), f"Нет понятного статуса ожидания имени: {h.events!r}"
        else:
            done = h.done_events()
            assert (not done) or all(d["cancelled"] for d in done), (
                f"Неожиданный успешный chat.done без имени: {h.events!r}"
            )

    _run(scenario())


def test_wake_name_change_enforced_in_voice_and_chat(tmp_path, monkeypatch):
    async def scenario():
        h = _LaunchHarness(tmp_path, monkeypatch, wake_name="Луна", wake_only=False)

        # Старое имя «Астра» в голосе не запускает
        for phrase in ("Астра, открой браузер", "Астра, открой браузеров", "Астра, ПК, открой браузер"):
            await h.send_voice(phrase, use_stt_pcm=True)
            assert not h.startfile_calls, (
                f"После смены имени на 'Луна' фраза {phrase!r} запустила {h.startfile_calls!r}; trace={h.trace!r}"
            )

        # Новое имя «Луна» в голосе запускает ровно один раз
        for phrase in ("Луна, открой браузер", "Луна, открой браузеров", "открой браузер, Луна"):
            await h.send_voice(phrase, use_stt_pcm=True)
            _assert_single_browser_open(h, f"voice(Луна):{phrase}", expect_drain=True)

        # В чате без имени и с новым именем — запуск; со старым «Астра» — нет
        for phrase in ("открой браузер", "Луна, открой браузер"):
            await h.send_chat(phrase)
            _assert_single_browser_open(h, f"chat(Луна):{phrase}", expect_drain=True)

        await h.send_chat("Астра, открой браузер")
        assert not h.startfile_calls, (
            f"В чате при wake_name='Луна' обращение к 'Астра' запустило {h.startfile_calls!r}; events={h.events!r}"
        )
        assert not h.cloud_calls

    _run(scenario())


# ---------------------------------------------------------------------------
# 3. Отключённая пользовательская команда
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("saved_phrase", ["открой браузер", "открой рабочий блокнот"])
def test_disabled_custom_command_refuses_cleanly_without_launch(tmp_path, monkeypatch, saved_phrase):
    async def scenario():
        exe_path = tmp_path / "dummy_app.exe"
        exe_path.write_bytes(b"MZ")
        h = _LaunchHarness(tmp_path, monkeypatch, offline="0", provider="deepseek", model="deepseek-flash")
        h.cloud_reply = ["Готово, открыла."]
        row = (
            dict(phrase=saved_phrase, action="app", target=str(exe_path), enabled=False)
            if "блокнот" in saved_phrase
            else dict(desk.EXAMPLE, phrase=saved_phrase, enabled=False)
        )
        h.services.save(commands=[row])

        variants = (
            [("chat", saved_phrase), ("chat", "открой браузеров"), ("chat", "ПК, " + saved_phrase),
             ("voice", "Астра, " + saved_phrase), ("voice", "Астра, открой браузеров")]
            if saved_phrase == "открой браузер"
            else [("chat", saved_phrase), ("chat", "ПК, " + saved_phrase), ("voice", "Астра, " + saved_phrase)]
        )
        for channel_kind, phrase in variants:
            if channel_kind == "chat":
                await h.send_chat(phrase)
            else:
                await h.send_voice(phrase, use_stt_pcm=True)
            assert not h.startfile_calls, (
                f"Отключённая команда [{channel_kind}] {phrase!r} вызвала os.startfile: {h.trace!r}"
            )
            assert not h.cloud_calls, (
                f"Отключённая команда [{channel_kind}] {phrase!r} ушла в облачную модель: {h.trace!r}"
            )
            done = h.done_events()
            assert len(done) == 1 and done[0]["cancelled"] is False, (
                f"Отключённая команда [{channel_kind}] {phrase!r} без понятного отказа: events={h.events!r}"
            )
            assert "отключен" in done[0]["text"].casefold(), (
                f"Непонятный ответ при отключённой команде [{channel_kind}] {phrase!r}: {done[0]!r}"
            )

    _run(scenario())


# ---------------------------------------------------------------------------
# 4. Скрытые символы (BOM, ZWSP, ZWNJ, soft hyphen, bidi, управляющие)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "label,phrase",
    [
        ("bom_prefix", "\ufeffоткрой браузер"),
        ("zwsp_inside_verb", "от\u200bкрой браузер"),
        ("zwsp_prefix", "\u200bоткрой браузер"),
        ("zwnj_inside_target", "открой брау\u200czer"),
        ("soft_hyphen", "от\u00adкрой браузер"),
        ("bidi_rlo", "\u202eоткрой браузер"),
        ("bidi_lri", "\u2066открой браузер\u2069"),
        ("ctrl_bel", "открой\x07 браузер"),
        ("ctrl_nul", "открой браузер\x00"),
        ("voice_bidi_no_bypass", "Астра, \u202eоткрой браузер"),
    ],
)
def test_hidden_characters_never_bypass_or_launch(tmp_path, monkeypatch, label, phrase):
    async def scenario():
        h = _LaunchHarness(tmp_path, monkeypatch)
        await h.send_chat(phrase)
        assert not h.startfile_calls, (
            f"Скрытые символы [{label}] {phrase!r} вызвали os.startfile: "
            f"{h.startfile_calls!r}; trace={h.trace!r}"
        )
        # Также проверяем голосом с обращением (если ещё не содержит «Астра»)
        voice_phrase = phrase if "Астра" in phrase else "Астра, " + phrase
        await h.send_voice(voice_phrase, use_stt_pcm=True)
        assert not h.startfile_calls, (
            f"Скрытые символы (голос) [{label}] {voice_phrase!r} вызвали os.startfile: "
            f"{h.startfile_calls!r}; trace={h.trace!r}"
        )

    _run(scenario())


# ---------------------------------------------------------------------------
# 5. Вопрос, отрицание, цитата
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "category,phrase",
    [
        ("question_direct", "открой браузер?"),
        ("question_how", "как открыть браузер?"),
        ("question_why", "почему не открывается браузер?"),
        ("question_meta", "можно ли в Астре открыть браузер?"),
        ("negation_plain", "не открывай браузер"),
        ("negation_addressed", "Астра, не открывай браузер"),
        ("negation_pc", "ПК, не открывай браузер"),
        ("negation_polite", "пожалуйста, не запускай браузер"),
        ("quote_guillemets", "«открой браузер»"),
        ("quote_ascii", '"открой браузер"'),
        ("quote_say", 'Скажи "открой браузер"'),
        ("quote_in_text", "В тексте написано: «открой браузер»"),
    ],
)
def test_question_negation_quote_never_launch(tmp_path, monkeypatch, category, phrase):
    async def scenario():
        h = _LaunchHarness(tmp_path, monkeypatch)
        await h.send_chat(phrase)
        assert not h.startfile_calls, (
            f"Не-команда [{category}] chat {phrase!r} вызвала os.startfile: "
            f"{h.startfile_calls!r}; events={h.events!r}; trace={h.trace!r}"
        )
        voice_phrase = phrase if phrase.lower().startswith(("астра", "пк")) else "Астра, " + phrase
        await h.send_voice(voice_phrase, use_stt_pcm=True)
        assert not h.startfile_calls, (
            f"Не-команда [{category}] voice {voice_phrase!r} вызвала os.startfile: "
            f"{h.startfile_calls!r}; events={h.events!r}; trace={h.trace!r}"
        )

    _run(scenario())


# ---------------------------------------------------------------------------
# 6. Ошибка Windows и отсутствующая страница старта
# ---------------------------------------------------------------------------
def test_windows_startfile_error_gives_clear_message_without_retry_or_history(tmp_path, monkeypatch):
    async def scenario():
        h = _LaunchHarness(tmp_path, monkeypatch, memory=True)
        h.startfile_error = OSError(1155, "No application is associated with the specified file")
        await h.send_chat("открой браузер")
        assert len(h.startfile_calls) == 1, f"Повтор os.startfile после ошибки: {h.startfile_calls!r}"
        done = h.done_events()
        assert len(done) == 1 and done[0]["cancelled"] is False
        assert "не удалось запустить" in done[0]["text"].casefold(), f"Непонятная ошибка: {done[0]!r}"
        assert "memory_scope" not in done[0], f"Неудачный запуск не должен попадать в память: {done[0]!r}"
        assert any(e.get("type") == "warning" for e in h.events), f"Нет warning при сбое Windows: {h.events!r}"
        assert not h.services.recent, f"Неудачный запуск попал в recent: {h.services.recent!r}"
        assert not await h.memory.questions("user"), "Неудачный запуск попал в SQLite историю"

    _run(scenario())


def test_missing_browser_start_html_reports_clear_error_without_startfile(tmp_path, monkeypatch):
    async def scenario():
        h = _LaunchHarness(tmp_path, monkeypatch)
        missing_ui = tmp_path / "missing_ui"
        missing_ui.mkdir()
        monkeypatch.setattr(cfg_mod, "UI_DIR", missing_ui)
        await h.send_chat("открой браузер")
        assert not h.startfile_calls, f"Не должен вызывать os.startfile без файла: {h.startfile_calls!r}"
        done = h.done_events()
        assert len(done) == 1 and done[0]["cancelled"] is False
        assert "не удалось найти" in done[0]["text"].casefold(), f"Непонятное сообщение: {done[0]!r}"
        assert any(e.get("type") == "warning" for e in h.events)

    _run(scenario())


# ---------------------------------------------------------------------------
# 7. Прерывание до отложенного запуска (детерминированно, без таймеров)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "cancel_mode",
    [
        "cancel_dialogue",
        "turn_cancel",
        "barge_in",
        "reset_thread",
        "change_wake_name",
        "disable_command",
    ],
)
def test_cancel_before_deferred_launch_prevents_startfile(tmp_path, monkeypatch, cancel_mode):
    async def scenario():
        h = _LaunchHarness(tmp_path, monkeypatch, volume=100, wake_only=False)
        h.clear_logs()
        h.core.drain_release.clear()

        res = h.runtime.submit("Астра, открой браузеров", voice="xenia", turn_id="defer-1")
        assert res["queued"] is True
        reached = await asyncio.to_thread(h.core.drain_entered.wait, 3.0)
        assert reached, f"Не дошли до drain перед запуском; trace={h.trace}"
        assert not h.startfile_calls, "os.startfile вызван ДО окончания drain"

        if cancel_mode == "cancel_dialogue":
            h.runtime.cancel_dialogue()
        elif cancel_mode == "turn_cancel":
            h.runtime.handle({"type": "turn.cancel", "id": "defer-1"}, b"")
        elif cancel_mode == "barge_in":
            h.runtime.handle({"type": "barge_in", "epoch": h.runtime.epoch}, b"")
        elif cancel_mode == "reset_thread":
            h.services.reset_thread()
            h.core.drain_release.set()
        elif cancel_mode == "change_wake_name":
            h.services.save(profile=dict(h.services.profile, wake_name="Луна"))
            h.core.drain_release.set()
        elif cancel_mode == "disable_command":
            h.services.save(commands=[dict(desk.EXAMPLE, phrase="открой браузер", enabled=False)])
            h.core.drain_release.set()

        await h.wait_idle()
        assert not h.startfile_calls, (
            f"Прерывание [{cancel_mode}] не предотвратило запуск: {h.startfile_calls!r}; trace={h.trace!r}"
        )
        done = h.done_events()
        assert len(done) == 1 and done[0]["cancelled"] is True, (
            f"[{cancel_mode}] ожидался 1 chat.done(cancelled=True), получено {done}; events={h.events!r}"
        )

        # После прерывания новая корректная команда снова должна выполниться ровно 1 раз
        if cancel_mode == "change_wake_name":
            next_phrase = "Луна, открой браузер"
        elif cancel_mode == "disable_command":
            h.services.save(commands=[desk.EXAMPLE])
            next_phrase = "открой браузер"
        else:
            next_phrase = "открой браузер"
        await h.send_chat(next_phrase, turn_id="after-cancel")
        _assert_single_browser_open(h, f"post-cancel:{cancel_mode}", expect_drain=True)

    _run(scenario())


# ---------------------------------------------------------------------------
# 8. Модель не имитирует выполнение команд
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "model_reply",
    [
        "открой браузер",
        "Сейчас открою браузер.",
        '{"action":"desktop","target":"браузер"}',
        "Готово, браузер открыт.",
    ],
)
def test_model_output_never_executes_desktop_launch(tmp_path, monkeypatch, model_reply):
    async def scenario():
        h = _LaunchHarness(tmp_path, monkeypatch, offline="0", provider="deepseek", model="deepseek-flash")
        h.cloud_reply = [model_reply]
        await h.send_chat("расскажи что такое интернет-обозреватель")
        assert len(h.cloud_calls) == 1, f"Ожидался 1 вызов заглушки модели, получено {len(h.cloud_calls)}"
        system_prompt = h.cloud_calls[0]["messages"][0]["content"]
        assert "Твой текст не выполняет действия на ПК" in system_prompt
        assert "Не заявляй об исполнении без результата приложения" in system_prompt
        assert not h.startfile_calls, (
            f"Ответ модели {model_reply!r} вызвал os.startfile: {h.startfile_calls!r}; trace={h.trace!r}"
        )

    _run(scenario())


# ---------------------------------------------------------------------------
# 9. Страница старта в поставке и сверка 3 путей запуска по исходникам
# ---------------------------------------------------------------------------
class _ExternalRefParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.external_refs: list[tuple[str, str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        for name, value in attrs:
            if name in ("src", "href") and value and re.match(r"^(?:https?:)?//", value.strip(), re.I):
                self.external_refs.append((tag, name, value))


def test_browser_start_page_safety_and_delivery_paths(tmp_path, monkeypatch):
    start_html = _browser_start_path()
    assert start_html.is_file(), f"Отсутствует {start_html}"
    html = start_html.read_text("utf-8")
    assert "default-src 'none'" in html
    assert 'name="referrer" content="no-referrer"' in html
    assert 'form-action https://www.google.com' in html
    parser = _ExternalRefParser()
    parser.feed(html)
    assert not parser.external_refs, f"Внешние ссылки при открытии start page: {parser.external_refs}"

    spec_text = (REPO_ROOT / "AstraStandalone.spec").read_text("utf-8")
    iss_text = (REPO_ROOT / "scripts" / "astra_setup.iss").read_text("utf-8")
    assert 'datas=[(str(root / "ui"), "ui")]' in spec_text
    assert "browser_start.html" not in spec_text  # не исключается фильтром
    assert 'Source: "{#SourceDir}\\*"' in iss_text and "recursesubdirs" in iss_text

    # Симуляция пути PyInstaller standalone (_MEIPASS/ui/browser_start.html)
    fake_meipass = tmp_path / "_internal"
    fake_ui = fake_meipass / "ui"
    fake_ui.mkdir(parents=True)
    frozen_start = fake_ui / "browser_start.html"
    frozen_start.write_text(html, encoding="utf-8")
    captured: list[str] = []
    monkeypatch.setattr(desktop_intents.os, "startfile", captured.append, raising=False)
    monkeypatch.setattr(cfg_mod, "UI_DIR", fake_ui)
    assert desktop_intents.open_desktop("браузер") == "Готово."
    assert captured == [str(frozen_start)]


def test_compare_three_launch_paths_by_source():
    root_bat = (REPO_ROOT / "run.bat").read_text("utf-8")
    scripts_bat = (REPO_ROOT / "scripts" / "run.bat").read_text("utf-8")
    run_py = (REPO_ROOT / "run_astra.py").read_text("utf-8")
    launcher_rs = (REPO_ROOT / "launcher" / "src" / "main.rs").read_text("utf-8")
    installer_iss = (REPO_ROOT / "scripts" / "astra_setup.iss").read_text("utf-8")
    build_ps1 = (REPO_ROOT / "scripts" / "build_streaming.ps1").read_text("utf-8")
    build_inst = (REPO_ROOT / "scripts" / "build_installer.ps1").read_text("utf-8")
    standalone_offline = (REPO_ROOT / "scripts" / "AstraStandaloneOffline.bat").read_text("utf-8")
    spec_text = (REPO_ROOT / "AstraStandalone.spec").read_text("utf-8")

    # 1. run.bat -> .venv/run_astra.py или scripts/run.bat
    assert '.venv\\Scripts\\python.exe" -X utf8 run_astra.py' in root_bat
    assert 'scripts\\run.bat' in root_bat
    assert '-X utf8' in scripts_bat and 'requirements-streaming.txt' in scripts_bat
    assert 'def _maybe_reexec_in_venv' in run_py

    # 2. Корневой Astra.exe (launcher/src/main.rs) — сверка расхождений с run.bat/run_astra.py
    assert 'project_root.join("run_astra.py")' in launcher_rs
    launcher_findings = {
        "checks_venv_directly": ".venv" in launcher_rs,
        "passes_utf8_flag": "-X" in launcher_rs and "utf8" in launcher_rs,
        "pins_py313": "-3.13" in launcher_rs,
        "diag_includes_test_mode": "--test-mode" in launcher_rs,
        "error_mentions_run_ps1": "scripts\\\\run.ps1" in launcher_rs,
    }
    print("LAUNCH_PATH_AUDIT launcher_rs=", json.dumps(launcher_findings, ensure_ascii=False))

    # 3. Установленная сборка (build_installer.ps1 -> build_streaming.ps1 -> spec -> iss)
    assert "build_streaming.ps1" in build_inst and "-Standalone" in build_inst
    assert "AstraStandalone.spec" in build_ps1
    assert "AstraStandalone.exe" in installer_iss and "AstraStandalone.exe" in standalone_offline
    assert 'Path(item[0]).name.casefold() != "white_haired_girl.vrm"' in spec_text
    assert 'White_Haired_Girl.vrm' in installer_iss
    assert (REPO_ROOT / "Astra.exe").is_file()
    print(
        "LAUNCH_PATH_AUDIT standalone=",
        json.dumps(
            {
                "spec_excludes_vrm": True,
                "iss_readds_vrm_to_internal": "_internal\\ui\\avatar\\assets\\models" in installer_iss,
                "offline_bat_launches_standalone": "AstraStandalone.exe" in standalone_offline,
            },
            ensure_ascii=False,
        ),
    )
