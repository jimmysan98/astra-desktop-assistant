"""Hydrogen Sprint 1.5 QA suite: custom wake_name phrases («Луна», «Алиса»,
«Белая Звезда»), legacy wake-word isolation (HYD-S14-01), hyphenated compound
words vs spaced dashes (HYD-S14-02), exact matching for commands & wake_name,
duplicate normalization & rollback, disabled commands with zero OS calls, and
voice queue refusal / failure handling.

Strict safety & isolation invariants:
- ASTRA_OFFLINE=1, ASTRA_ALLOW_CLOUD=0 across the entire suite.
- Loopback-only sys.addaudithook ({"127.0.0.1", "::1", "localhost", "", None}),
  cleanly toggled via _AUDIT_ACTIVE in module fixture teardown.
- USER_CONFIG_FILE isolated on BOTH astra_assistant.app.config and
  astra_assistant.app.voice_access inside pytest tmp_path.
- AssistantServices root (desktop.json) and ASTRA_MEMORY_DB isolated in tmp_path.
- os.startfile, subprocess.Popen, subprocess.run, webbrowser.open*,
  portable_core._wasapi, portable_core._endpoint, PortableCore.minimize_all,
  ctypes.windll.user32.keybd_event, and sounddevice are mocked with zero real
  OS/GUI/audio/network side effects.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
import sys
import types
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
import webbrowser

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))

from astra_assistant.app import (  # noqa: E402
    assistant_services as svc_mod,
    bridge as bridge_mod,
    desktop_api,
    portable_core,
    voice_access,
)
from astra_assistant.app.assistant_services import (  # noqa: E402
    DEFAULT,
    AssistantServices,
    normalize,
    validate_commands,
)
from astra_assistant.app.flow_engine import FlowEngine  # noqa: E402
from astra_assistant.app.pipeline import Pipeline, local_action  # noqa: E402
from astra_assistant.app.providers.memory import SQLiteMemory  # noqa: E402
from astra_assistant.app.providers.ru_commands import parse_volume  # noqa: E402
from astra_assistant.app.runtime import Runtime  # noqa: E402


_APP_CONFIG_MOD = sys.modules["astra_assistant.app.config"]
_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost", "", None}
_AUDIT_INSTALLED = False
_AUDIT_ACTIVE = False


def _loopback_only_audit(event: str, args: tuple) -> None:
    if not _AUDIT_ACTIVE:
        return
    if event == "socket.getaddrinfo":
        host = args[0]
        if isinstance(host, bytes):
            host = host.decode("ascii", errors="ignore")
        if host not in _LOOPBACK_HOSTS:
            raise AssertionError(f"Outbound DNS lookup forbidden: {host!r}")
    elif event in ("socket.connect", "socket.sendto"):
        addr = args[1]
        if isinstance(addr, tuple) and addr:
            host = addr[0]
            if isinstance(host, bytes):
                host = host.decode("ascii", errors="ignore")
            if host not in _LOOPBACK_HOSTS:
                raise AssertionError(f"Outbound socket traffic forbidden: {event} -> {host!r}")


@pytest.fixture(scope="module", autouse=True)
def _install_loopback_audit_hook():
    global _AUDIT_INSTALLED, _AUDIT_ACTIVE
    if not _AUDIT_INSTALLED:
        sys.addaudithook(_loopback_only_audit)
        _AUDIT_INSTALLED = True
    _AUDIT_ACTIVE = True
    try:
        yield
    finally:
        _AUDIT_ACTIVE = False


class _FakeEndpoint:
    def __init__(self, level: float = 0.5, muted: bool = False):
        self.level = level
        self.muted = muted
        self.calls: list[tuple] = []

    def GetMasterVolumeLevelScalar(self) -> float:
        self.calls.append(("get_volume",))
        return self.level

    def SetMasterVolumeLevelScalar(self, scalar: float, _ctx) -> None:
        self.level = scalar
        self.calls.append(("set_volume", scalar))

    def SetMute(self, muted: int, _ctx) -> None:
        self.muted = bool(muted)
        self.calls.append(("set_mute", bool(muted)))

    def GetMute(self) -> int:
        self.calls.append(("get_mute",))
        return int(self.muted)


class _OsSpies:
    def __init__(self):
        self.startfile = Mock(name="os.startfile")
        self.popen = Mock(name="subprocess.Popen")
        self.run = Mock(name="subprocess.run")
        self.browser_open = Mock(name="webbrowser.open")
        self.browser_open_new = Mock(name="webbrowser.open_new")
        self.browser_open_new_tab = Mock(name="webbrowser.open_new_tab")
        self.wasapi = Mock(name="portable_core._wasapi")
        self.endpoint = _FakeEndpoint(level=0.5, muted=False)
        self.minimize_all = Mock(name="PortableCore.minimize_all")
        self.keybd_event = Mock(name="user32.keybd_event")

    def assert_zero_launch_calls(self) -> None:
        assert self.startfile.mock_calls == []
        assert self.popen.mock_calls == []
        assert self.run.mock_calls == []
        assert self.browser_open.mock_calls == []
        assert self.browser_open_new.mock_calls == []
        assert self.browser_open_new_tab.mock_calls == []
        assert self.wasapi.mock_calls == []
        assert self.keybd_event.mock_calls == []

    def assert_zero_system_calls(self) -> None:
        self.assert_zero_launch_calls()
        assert self.minimize_all.mock_calls == []
        assert self.endpoint.calls == []


@pytest.fixture(autouse=True)
def os_spies(tmp_path, monkeypatch) -> _OsSpies:
    cfg_file = tmp_path / "config.json"
    monkeypatch.setattr(_APP_CONFIG_MOD, "USER_CONFIG_FILE", cfg_file)
    monkeypatch.setattr(voice_access, "USER_CONFIG_FILE", cfg_file)
    if "app.config" in sys.modules:
        monkeypatch.setattr(sys.modules["app.config"], "USER_CONFIG_FILE", cfg_file)
    if "app.voice_access" in sys.modules:
        monkeypatch.setattr(sys.modules["app.voice_access"], "USER_CONFIG_FILE", cfg_file)

    monkeypatch.setenv("ASTRA_MEMORY_DB", str(tmp_path / "memory.sqlite"))
    monkeypatch.setenv("ASTRA_OFFLINE", "1")
    monkeypatch.setenv("ASTRA_ALLOW_CLOUD", "0")
    monkeypatch.setenv("ASTRA_PRELOAD_CHAT", "0")
    monkeypatch.setenv("ASTRA_PRELOAD_VOICE", "0")
    monkeypatch.setenv("ASTRA_IDLE_SECONDS", "2")

    spies = _OsSpies()

    monkeypatch.setattr(os, "startfile", spies.startfile, raising=False)
    monkeypatch.setattr(svc_mod.os, "startfile", spies.startfile, raising=False)
    monkeypatch.setattr(desktop_api.os, "startfile", spies.startfile, raising=False)
    monkeypatch.setattr(subprocess, "Popen", spies.popen)
    monkeypatch.setattr(subprocess, "run", spies.run)
    monkeypatch.setattr(webbrowser, "open", spies.browser_open)
    monkeypatch.setattr(webbrowser, "open_new", spies.browser_open_new)
    monkeypatch.setattr(webbrowser, "open_new_tab", spies.browser_open_new_tab)
    monkeypatch.setattr(portable_core, "_wasapi", spies.wasapi)

    @contextmanager
    def _fake_endpoint():
        yield spies.endpoint

    monkeypatch.setattr(portable_core, "_endpoint", _fake_endpoint)
    monkeypatch.setattr(portable_core.PortableCore, "minimize_all", staticmethod(spies.minimize_all))
    monkeypatch.setattr(
        portable_core,
        "ctypes",
        SimpleNamespace(windll=SimpleNamespace(user32=SimpleNamespace(keybd_event=spies.keybd_event))),
    )

    forbidden_sd = types.ModuleType("sounddevice")

    def _forbidden_sd(*args, **kwargs):
        raise AssertionError("sounddevice must remain mocked in Sprint 1.5 tests")

    forbidden_sd.query_hostapis = _forbidden_sd
    forbidden_sd.query_devices = _forbidden_sd
    forbidden_sd._terminate = _forbidden_sd
    forbidden_sd._initialize = _forbidden_sd
    monkeypatch.setitem(sys.modules, "sounddevice", forbidden_sd)

    return spies


@pytest.fixture
def safe_core(os_spies) -> portable_core.PortableCore:
    return portable_core.PortableCore()


def _cmd(phrase: str, action: str = "say", target: str = "Сработало", enabled: bool = True) -> dict:
    return {"phrase": phrase, "action": action, "target": target, "enabled": enabled}


def _make_api(svc: AssistantServices, *, core=None) -> desktop_api.DesktopAPI:
    api = desktop_api.DesktopAPI()
    api.dashboard_win = None
    api._runtime = SimpleNamespace(
        services=svc,
        native=None,
        capture_lock=svc.lock,
        core=core or portable_core.PortableCore(),
        pipeline=Mock(),
        submit=Mock(return_value={"queued": True, "id": "cmd-s15"}),
    )
    return api


class _FakeLLM:
    def __init__(self, reply: str = "Ответ облачной заглушки"):
        self.reply = reply
        self.calls: list[dict] = []

    async def stream(self, text, mode, context, **kwargs):
        self.calls.append({"text": text, "mode": mode, "context": list(context), **kwargs})
        yield self.reply


def _run_pipeline(
    svc: AssistantServices,
    core: portable_core.PortableCore,
    mem_path: Path,
    *,
    text: str = "",
    pcm: bytes = b"",
    stt_text: str = "",
    llm_reply: str = "Ответ заглушки",
):
    published: list[dict] = []
    core.publish = lambda raw: published.append(json.loads(raw))
    llm = _FakeLLM(reply=llm_reply)
    stt = SimpleNamespace(transcribe=AsyncMock(return_value=stt_text))
    tts = SimpleNamespace(synthesize_stream=Mock())

    async def _drive():
        mem = SQLiteMemory(mem_path)
        pipe = Pipeline(core, stt, tts, llm, mem, fast_path=svc.action, services=svc)
        timings = await pipe.run("s15-turn", 1, text=text, pcm=pcm)
        return timings

    timings = asyncio.run(_drive())
    return timings, published, llm.calls


# ---------------------------------------------------------------------------
# 1. Custom wake_name phrases («Луна», «Алиса», «Белая Звезда»)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("wake_name", "utterance", "expected_rest"),
    [
        ("Луна", "Луна, Привет МИР", "Привет МИР"),
        ("Луна", "ЛУНА: включи елку", "включи елку"),
        ("Луна", "Луна… найди файл отчёт", "найди файл отчёт"),
        ("Луна", "Луна — поставь громкость на 40", "поставь громкость на 40"),
        ("Луна", "Луна - выключи звук", "выключи звук"),
        ("Алиса", "АЛИСА! Открой Заметки", "Открой Заметки"),
        ("Алиса", "Алиса, поставь громкость 35", "поставь громкость 35"),
        ("Алиса", "Алиса — который час", "который час"),
        ("Белая Звезда", "Белая Звезда, включи ёлку", "включи ёлку"),
        ("Белая Звезда", "белая-звезда: включи елку", "включи елку"),
        ("Белая Звезда", "Белая   Звезда — найди файл отчет", "найди файл отчет"),
        ("Белая Звезда", "БЕЛАЯ ЗВЕЗДА… громкость 60", "громкость 60"),
        ("Звёздная Лиса", "звездная лиса, привет", "привет"),
    ],
)
def test_s15_custom_wake_addressed_punctuation_case_and_yo_ye(
    tmp_path, os_spies, wake_name, utterance, expected_rest
):
    svc = AssistantServices(root=tmp_path)
    svc.save(profile=dict(DEFAULT, wake_name=wake_name))

    called, rest = svc.addressed(utterance)
    assert called is True
    assert rest == expected_rest
    os_spies.assert_zero_system_calls()


@pytest.mark.parametrize(
    ("wake_name", "bare_utterance"),
    [
        ("Луна", "Луна"),
        ("Луна", "  ЛУНА! "),
        ("Алиса", "Алиса."),
        ("Алиса", "алиса?"),
        ("Белая Звезда", "Белая Звезда"),
        ("Белая Звезда", "белая-звезда…"),
    ],
)
def test_s15_custom_wake_bare_returns_listening_without_running_commands(
    tmp_path, safe_core, os_spies, wake_name, bare_utterance
):
    exe = tmp_path / "stub_app.exe"
    exe.write_text("stub", encoding="utf-8")
    svc = AssistantServices(root=tmp_path)
    svc.save(
        profile=dict(DEFAULT, wake_name=wake_name),
        commands=[
            _cmd("запусти игру", "app", str(exe), True),
            _cmd("хочу играть", "steam", "570", True),
        ],
    )

    assert svc.addressed(bare_utterance) == (True, "")
    assert svc.action(bare_utterance, safe_core) == "Слушаю."
    os_spies.assert_zero_system_calls()


@pytest.mark.parametrize(
    ("wake_name", "cmd_utterance", "tool_utterance"),
    [
        ("Луна", "Луна, включи елку!", "Луна: найди файл отчет"),
        ("Алиса", "АЛИСА — включи ёлку", "Алиса… найди файл отчёт"),
        ("Белая Звезда", "белая-звезда: включи елку.", "Белая Звезда - найди файл отчет"),
    ],
)
def test_s15_custom_wake_executes_user_commands_and_tools(
    tmp_path, safe_core, os_spies, wake_name, cmd_utterance, tool_utterance
):
    doc = tmp_path / "Отчёт_квартал.txt"
    doc.write_text("data", encoding="utf-8")

    svc = AssistantServices(root=tmp_path)
    svc.save(
        profile=dict(DEFAULT, wake_name=wake_name, folder=str(tmp_path)),
        commands=[_cmd("включи ёлку", "say", "Гирлянда включена", True)],
    )

    assert svc.action(cmd_utterance, safe_core) == "Гирлянда включена"

    memory = SimpleNamespace(add=AsyncMock())
    tool_res = asyncio.run(svc.tools(tool_utterance, Mock(), memory, "user"))
    assert tool_res is not None
    assert tool_res[0] == "Нашла файлы"
    assert str(doc) in tool_res[1]

    mem_res = asyncio.run(svc.tools(f"{wake_name}, запомни: купить молоко", Mock(), memory, "user"))
    assert mem_res == ("Запомнила.", "")
    memory.add.assert_awaited_once_with("купить молоко", "user")
    os_spies.assert_zero_system_calls()


@pytest.mark.parametrize("wake_name", ["Луна", "Алиса", "Белая Звезда"])
def test_s15_custom_wake_volume_and_local_action_via_services(
    tmp_path, safe_core, os_spies, wake_name
):
    svc = AssistantServices(root=tmp_path)
    svc.save(profile=dict(DEFAULT, wake_name=wake_name))

    called, rest = svc.addressed(f"{wake_name}, поставь громкость на 45")
    assert called is True
    assert parse_volume(rest) == 45
    assert svc.action(f"{wake_name}, поставь громкость на 45", safe_core) == "Готово."
    assert os_spies.endpoint.level == pytest.approx(0.45)

    assert svc.action(f"{wake_name} — выключи звук", safe_core) == "Готово."
    assert os_spies.endpoint.muted is True

    time_reply = svc.action(f"{wake_name}: который час", safe_core)
    assert isinstance(time_reply, str) and time_reply.startswith("Сейчас ")

    # Direct local_action on stripped phrase works identically
    assert local_action("включи звук", safe_core) == "Готово."
    assert os_spies.endpoint.muted is False
    os_spies.assert_zero_launch_calls()
    assert os_spies.minimize_all.mock_calls == []


@pytest.mark.parametrize(
    ("wake_name", "wake_only", "stt_text", "expected"),
    [
        ("Луна", True, "Луна, включи свет", "command"),
        ("Луна", True, "включи свет", "cancelled"),
        ("Алиса", True, "Алиса — включи свет", "command"),
        ("Алиса", False, "включи свет", "command"),
        ("Белая Звезда", True, "Белая Звезда: включи свет", "command"),
        ("Белая Звезда", True, "Белая Звезда", "listening"),
        ("Белая Звезда", False, "Белая Звезда - включи свет", "command"),
    ],
)
def test_s15_custom_wake_pipeline_run_wake_only_modes(
    tmp_path, safe_core, os_spies, wake_name, wake_only, stt_text, expected
):
    svc = AssistantServices(root=tmp_path)
    svc.save(
        profile=dict(DEFAULT, wake_name=wake_name, wake_only=wake_only, volume=0),
        commands=[_cmd("включи свет", "say", "Свет включён", True)],
    )
    mem_db = tmp_path / "pipe_wake.sqlite"

    if expected == "cancelled":
        with pytest.raises(asyncio.CancelledError):
            _run_pipeline(svc, safe_core, mem_db, pcm=b"\x01\x00" * 160, stt_text=stt_text)
    else:
        timings, published, llm_calls = _run_pipeline(
            svc, safe_core, mem_db, pcm=b"\x01\x00" * 160, stt_text=stt_text
        )
        assert timings.status == "text_only"
        expected_text = "Слушаю." if expected == "listening" else "Свет включён"
        assert any(
            ev["type"] == "chat.done" and ev["text"] == expected_text and ev["cancelled"] is False
            for ev in published
        )
        assert llm_calls == []

    os_spies.assert_zero_system_calls()


def test_s15_custom_wake_pipeline_typed_text_executes_when_wake_only_true(
    tmp_path, safe_core, os_spies
):
    svc = AssistantServices(root=tmp_path)
    svc.save(
        profile=dict(DEFAULT, wake_name="Луна", wake_only=True, volume=0),
        commands=[_cmd("включи свет", "say", "Текстовая команда", True)],
    )
    _, published, llm_calls = _run_pipeline(
        svc, safe_core, tmp_path / "pipe_typed.sqlite", text="включи свет"
    )
    assert any(ev["type"] == "chat.done" and ev["text"] == "Текстовая команда" for ev in published)
    assert llm_calls == []
    os_spies.assert_zero_system_calls()


# ---------------------------------------------------------------------------
# 2. Legacy wake words («Астра», «Джарвис», «Astra», «Jarvis») when wake_name="Луна"
#    Honest status of HYD-S14-01
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("legacy_wake", ["Астра", "Джарвис", "Astra", "Jarvis"])
def test_s15_legacy_wake_rejected_in_addressed_user_commands_tools_and_wake_only_pipeline(
    tmp_path, safe_core, os_spies, legacy_wake
):
    exe = tmp_path / "game_stub.exe"
    exe.write_text("stub", encoding="utf-8")
    (tmp_path / "отчет_март.txt").write_text("ok", encoding="utf-8")

    svc = AssistantServices(root=tmp_path)
    svc.save(
        profile=dict(DEFAULT, wake_name="Луна", wake_only=True, volume=0, folder=str(tmp_path)),
        commands=[
            _cmd("хочу играть", "say", "Игра", True),
            _cmd("запусти игру", "app", str(exe), True),
        ],
    )

    # addressed() rejects all legacy wake names
    assert svc.addressed(legacy_wake) == (False, legacy_wake)
    assert svc.addressed(f"{legacy_wake}, хочу играть") == (False, f"{legacy_wake}, хочу играть")

    # User commands in action() do not trigger on legacy wake names
    assert svc.action(f"{legacy_wake}, хочу играть", safe_core) is None
    assert svc.action(f"{legacy_wake}, запусти игру", safe_core) is None

    # tools() ignores legacy wake names
    assert asyncio.run(svc.tools(f"{legacy_wake}, найди файл отчет", Mock(), None, "user")) is None

    # Pipeline.run with wake_only=True cancels audio with legacy wake names even for local_action phrases
    with pytest.raises(asyncio.CancelledError):
        _run_pipeline(
            svc,
            safe_core,
            tmp_path / f"legacy_{legacy_wake}.sqlite",
            pcm=b"\x01\x00" * 160,
            stt_text=f"{legacy_wake}, выключи звук",
        )

    os_spies.assert_zero_system_calls()


@pytest.mark.parametrize("legacy_wake", ["Астра", "Джарвис", "Astra", "Jarvis"])
def test_s15_hyd_s14_01_legacy_wake_ignored_in_local_action_when_luna(
    tmp_path, safe_core, os_spies, legacy_wake
):
    svc = AssistantServices(root=tmp_path)
    svc.save(profile=dict(DEFAULT, wake_name="Луна", wake_only=False))

    assert svc.action(f"{legacy_wake}, выключи звук", safe_core) is None
    assert svc.action(f"Луна, {legacy_wake}, выключи звук", safe_core) is None
    os_spies.assert_zero_system_calls()


@pytest.mark.parametrize("legacy_bare", ["Астра", "Джарвис", "Astra", "Jarvis"])
def test_s15_hyd_s14_01_bare_legacy_wake_ignored_when_luna(
    tmp_path, safe_core, os_spies, legacy_bare
):
    svc = AssistantServices(root=tmp_path)
    svc.save(profile=dict(DEFAULT, wake_name="Луна", wake_only=False))

    assert svc.action(legacy_bare, safe_core) is None
    os_spies.assert_zero_system_calls()


@pytest.mark.parametrize("legacy_wake", ["Астра", "Джарвис", "Astra", "Jarvis"])
def test_s15_hyd_s14_01_legacy_wake_ignored_in_parse_volume_when_luna(
    tmp_path, safe_core, os_spies, legacy_wake
):
    svc = AssistantServices(root=tmp_path)
    svc.save(profile=dict(DEFAULT, wake_name="Луна", wake_only=False))

    assert parse_volume(f"{legacy_wake}, поставь громкость на 40", allow_default_wake=False) is None
    assert parse_volume(f"{legacy_wake}, поставь громкость на 40", allow_default_wake=True) == 40
    assert local_action(f"{legacy_wake}, выключи звук", safe_core, allow_default_wake=False) is None
    assert svc.action(f"{legacy_wake}, поставь громкость на 40", safe_core) is None
    os_spies.assert_zero_system_calls()


def test_s15_hyd_s14_01_legacy_wake_falls_through_in_pipeline_when_wake_only_false(
    tmp_path, safe_core, os_spies
):
    svc = AssistantServices(root=tmp_path)
    svc.save(profile=dict(DEFAULT, wake_name="Луна", wake_only=False, volume=0))

    _, published, llm_calls = _run_pipeline(
        svc,
        safe_core,
        tmp_path / "pipe_legacy_fixed.sqlite",
        pcm=b"\x01\x00" * 160,
        stt_text="Астра, выключи звук",
        llm_reply="Не поняла обращение",
    )
    assert len(llm_calls) == 1
    assert any(ev["type"] == "chat.done" and ev["text"] == "Не поняла обращение" for ev in published)
    os_spies.assert_zero_system_calls()


# ---------------------------------------------------------------------------
# 3. Hyphenated compound words («Луна-парк») vs spaced dashes (HYD-S14-02)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("wake_name", "compound_phrase"),
    [
        ("Луна", "Луна-парк, откройся"),
        ("Луна", "Луна-парк"),
        ("Луна", "Луна-ход, привет"),
        ("Астра", "Астра-клуб, громкость 50"),
    ],
)
def test_s15_hyd_s14_02_hyphenated_compound_words_do_not_match(
    tmp_path, os_spies, wake_name, compound_phrase
):
    svc = AssistantServices(root=tmp_path)
    svc.save(profile=dict(DEFAULT, wake_name=wake_name))

    assert svc.addressed(compound_phrase) == (False, compound_phrase)
    os_spies.assert_zero_system_calls()


def test_s15_hyd_s14_02_luna_park_does_not_trigger_park_command(
    tmp_path, safe_core, os_spies
):
    svc = AssistantServices(root=tmp_path)
    svc.save(
        profile=dict(DEFAULT, wake_name="Луна"),
        commands=[_cmd("парк", "say", "Команда парка", True)],
    )
    assert svc.action("Луна-парк", safe_core) is None
    os_spies.assert_zero_system_calls()


@pytest.mark.parametrize(
    ("wake_name", "utterance", "expected_rest"),
    [
        ("Луна", "Луна — открой", "открой"),
        ("Луна", "Луна - открой", "открой"),
        ("Луна", "Луна, открой", "открой"),
        ("Белая Звезда", "Белая Звезда — открой", "открой"),
        ("Белая Звезда", "Белая Звезда - открой", "открой"),
        ("Астра", "Астра — громкость 50", "громкость 50"),
    ],
)
def test_s15_spaced_dash_and_comma_separators_work(
    tmp_path, os_spies, wake_name, utterance, expected_rest
):
    svc = AssistantServices(root=tmp_path)
    svc.save(profile=dict(DEFAULT, wake_name=wake_name))

    assert svc.addressed(utterance) == (True, expected_rest)
    os_spies.assert_zero_system_calls()


@pytest.mark.parametrize(
    ("wake_name", "non_wake_phrase"),
    [
        ("Луна", "Лунатик открыл дверь"),
        ("Луна", "лунапарк работает до девяти"),
        ("Астра", "Астрахань красивый город"),
        ("Алиса", "Алисандра читает книгу"),
        ("Белая Звезда", "Белая Звездачка летит"),
    ],
)
def test_s15_non_hyphen_substring_words_do_not_trigger_wake(
    tmp_path, safe_core, os_spies, wake_name, non_wake_phrase
):
    svc = AssistantServices(root=tmp_path)
    svc.save(
        profile=dict(DEFAULT, wake_name=wake_name),
        commands=[_cmd("открыл дверь", "say", "Нельзя", True)],
    )

    assert svc.addressed(non_wake_phrase) == (False, non_wake_phrase)
    assert svc.action(non_wake_phrase, safe_core) is None
    os_spies.assert_zero_system_calls()


# ---------------------------------------------------------------------------
# 4. Duplicate commands rejection & rollback preservation
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("row_a", "row_b"),
    [
        (_cmd("открой блокнот", "say", "1", True), _cmd("открой блокнот", "say", "2", True)),
        (_cmd("Открой Блокнот", "say", "1", True), _cmd("открой блокнот", "say", "2", True)),
        (_cmd("Открой блокнот", "say", "1", True), _cmd("  Открой   блокнот! ", "say", "2", True)),
        (_cmd("открой блокнот.", "say", "1", True), _cmd("открой блокнот!\r\n", "say", "2", True)),
        (_cmd("включи ёлку", "say", "1", True), _cmd("включи елку", "say", "2", True)),
        (_cmd("Покажи отчёт.", "say", "1", True), _cmd("покажи   отчет!", "say", "2", True)),
        (_cmd("тихий режим", "say", "вкл", True), _cmd("Тихий режим!", "say", "выкл", False)),
        (_cmd("тихий режим", "say", "1", False), _cmd("тихий   режим.", "say", "2", False)),
    ],
)
def test_s15_duplicate_commands_rejected_with_rollback_in_services_and_desktop_api(
    tmp_path, os_spies, row_a, row_b
):
    svc = AssistantServices(root=tmp_path)
    baseline = [_cmd("рабочая команда", "say", "База", True)]
    svc.save(commands=baseline)
    api = _make_api(svc)

    # 1) Direct validate_commands raises ValueError
    with pytest.raises(ValueError, match="уникальная"):
        validate_commands([row_a, row_b])

    # 2) AssistantServices.save(commands=...) rejects and preserves in-memory + disk state
    with pytest.raises(ValueError, match="уникальная"):
        svc.save(commands=[row_a, row_b])
    assert list(svc.commands.values()) == baseline

    # 3) DesktopAPI.save_commands(...) returns error and preserves previous commands
    res = api.save_commands([row_a, row_b])
    assert "error" in res
    assert api.get_commands() == baseline

    # 4) Reloading desktop.json from disk confirms intact baseline commands
    reloaded = AssistantServices(root=tmp_path)
    assert list(reloaded.commands.values()) == baseline
    os_spies.assert_zero_system_calls()


def test_s15_save_profile_rejects_embedded_commands_and_preserves_valid_commands(
    tmp_path, os_spies
):
    svc = AssistantServices(root=tmp_path)
    baseline = [_cmd("база", "say", "Ок", True)]
    svc.save(commands=baseline)
    api = _make_api(svc)

    # DesktopAPI.save_profile validates exact DEFAULT profile keys (cannot inject duplicate commands)
    bad_profile = dict(svc.profile, commands=[_cmd("дубль", "say", "1"), _cmd("дубль", "say", "2")])
    assert api.save_profile(bad_profile) == {"error": "Неполные параметры профиля."}
    assert api.get_commands() == baseline

    # Valid profile update via DesktopAPI.save_profile preserves commands on disk across restart
    assert api.save_profile(dict(svc.profile, wake_name="Луна")) == {"ok": True}
    reloaded = AssistantServices(root=tmp_path)
    assert reloaded.profile["wake_name"] == "Луна"
    assert list(reloaded.commands.values()) == baseline
    os_spies.assert_zero_system_calls()


# ---------------------------------------------------------------------------
# 5. Disabled commands (enabled=False): voice, Pipeline, run_command, restart
#    Strict zero OS/app/browser launch verification (mock_calls == 0)
# ---------------------------------------------------------------------------

def _disabled_command_set(tmp_path: Path) -> list[dict]:
    exe = tmp_path / "fake_notepad.exe"
    exe.write_text("stub", encoding="utf-8")
    return [
        _cmd("запусти блокнот", "app", str(exe), enabled=False),
        _cmd("открой сайт", "url", "https://127.0.0.1:9000/docs", enabled=False),
        _cmd("запусти доту", "steam", "570", enabled=False),
        _cmd("скажи секрет", "say", "Секретная фраза", enabled=False),
    ]


@pytest.mark.parametrize(
    "phrase",
    ["запусти блокнот", "открой сайт", "запусти доту", "скажи секрет"],
)
def test_s15_disabled_commands_blocked_in_voice_action_and_manual_run(
    tmp_path, safe_core, os_spies, phrase
):
    svc = AssistantServices(root=tmp_path)
    svc.save(profile=dict(DEFAULT, wake_name="Луна"), commands=_disabled_command_set(tmp_path))
    api = _make_api(svc, core=safe_core)

    # Voice fast-path action() — both with wake name and bare phrase
    assert svc.action(f"Луна, {phrase}", safe_core) is None
    assert svc.action(phrase, safe_core) is None

    # Manual DesktopAPI.run_command() — exact error, no speak_only submit, no execution
    assert api.run_command(phrase) == {"error": "Команда не найдена или отключена."}
    assert api.run_command(f"  {phrase.upper()}! ") == {"error": "Команда не найдена или отключена."}
    assert api._runtime.submit.mock_calls == []
    os_spies.assert_zero_system_calls()


@pytest.mark.parametrize(
    ("phrase", "wake_only"),
    [
        ("запусти блокнот", False),
        ("запусти блокнот", True),
        ("открой сайт", False),
        ("запусти доту", False),
        ("скажи секрет", True),
    ],
)
def test_s15_disabled_commands_in_pipeline_stay_local_without_launching_apps(
    tmp_path, safe_core, os_spies, phrase, wake_only, monkeypatch
):
    svc = AssistantServices(root=tmp_path)
    svc.save(
        profile=dict(DEFAULT, wake_name="Луна", wake_only=wake_only, volume=0),
        commands=_disabled_command_set(tmp_path),
    )
    spoken = f"Луна, {phrase}" if wake_only else phrase
    # This fixture never opens hardware. Simulate a live utterance as in the
    # PC launch tests. Disabled phrases must not reach a model or the desktop.
    monkeypatch.setattr(safe_core, "capture_running", lambda: True)

    timings, published, llm_calls = _run_pipeline(
        svc,
        safe_core,
        tmp_path / f"disabled_pipe_{normalize(phrase).replace(' ', '_')}_{wake_only}.sqlite",
        pcm=b"\x01\x00" * 160,
        stt_text=spoken,
        llm_reply="Обычный ответ чата",
    )

    assert timings.status == "text_only"
    assert not llm_calls
    done, = [ev for ev in published if ev["type"] == "chat.done"]
    assert done["text"] == "Команда отключена." and done["cancelled"] is False
    assert not any(ev["type"] == "pc.review" for ev in published)
    user, = [ev for ev in published if ev["type"] == "chat.user"]
    assert user["local_preview"] and not svc.recent
    os_spies.assert_zero_system_calls()


def test_disabled_command_in_stale_audio_is_dropped_before_routing(tmp_path, safe_core, os_spies, monkeypatch):
    svc = AssistantServices(root=tmp_path)
    svc.save(profile=dict(DEFAULT, volume=0), commands=_disabled_command_set(tmp_path))
    assert not safe_core.capture_running()
    monkeypatch.setattr(_FakeLLM, "stream", Mock(side_effect=AssertionError("Stale speech reached the model")))
    with pytest.raises(asyncio.CancelledError):
        _run_pipeline(svc, safe_core, tmp_path / "stopped_voice.sqlite",
                      pcm=bytes(320), stt_text="Астра, запусти блокнот")
    _FakeLLM.stream.assert_not_called()
    os_spies.assert_zero_system_calls()


def test_s15_disabled_commands_persist_flag_across_restart_and_stay_inactive(
    tmp_path, safe_core, os_spies
):
    disabled_rows = _disabled_command_set(tmp_path)
    enabled_row = _cmd("проверка связи", "say", "Активная команда", enabled=True)

    svc = AssistantServices(root=tmp_path)
    api = _make_api(svc, core=safe_core)
    assert api.save_commands([*disabled_rows, enabled_row]) == {"ok": True}

    # Verify raw desktop.json persisted enabled=False for every disabled command
    raw = json.loads((tmp_path / "desktop.json").read_text(encoding="utf-8"))
    by_phrase = {row["phrase"]: row for row in raw["commands"]}
    for row in disabled_rows:
        assert by_phrase[row["phrase"]]["enabled"] is False
    assert by_phrase["проверка связи"]["enabled"] is True

    # Reload from disk into fresh AssistantServices + DesktopAPI
    reloaded = AssistantServices(root=tmp_path)
    reloaded_api = _make_api(reloaded, core=safe_core)

    for row in disabled_rows:
        phrase = row["phrase"]
        assert reloaded.commands[normalize(phrase)]["enabled"] is False
        assert reloaded.action(phrase, safe_core) is None
        assert reloaded.action(f"Астра, {phrase}", safe_core) is None
        assert reloaded_api.run_command(phrase) == {"error": "Команда не найдена или отключена."}

    # Neighbouring enabled command remains active; zero OS launches occurred
    assert reloaded.action("проверка связи", safe_core) == "Активная команда"
    assert reloaded_api._runtime.submit.mock_calls == []
    os_spies.assert_zero_system_calls()


def test_s15_disabled_command_shadowing_builtin_action_does_not_fall_through(
    tmp_path, safe_core, os_spies
):
    svc = AssistantServices(root=tmp_path)
    svc.save(
        profile=dict(DEFAULT, wake_name="Луна"),
        commands=[
            _cmd("выключи звук", "say", "Перекрытая команда", enabled=False),
            _cmd("сверни окна", "say", "Перекрытые окна", enabled=False),
        ],
    )
    assert svc.action("Луна, выключи звук", safe_core) is None
    assert svc.action("выключи звук", safe_core) is None
    assert svc.action("Луна, сверни окна", safe_core) is None
    os_spies.assert_zero_system_calls()


# ---------------------------------------------------------------------------
# 6. Exact matching for user commands and wake_name boundaries
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("utterance", "should_match"),
    [
        ("открой заметки", True),
        ("Луна, открой заметки!", True),
        ("  Открой   Заметки. ", True),
        ("открой заметки быстро", False),
        ("Луна, открой заметки пожалуйста", False),
        ("я открой заметки", False),
        ("открой заметк", False),
        ("открой заметки?", False),
        ("хочу играть в доту", False),
        ("я хочу играть", False),
    ],
)
def test_s15_exact_match_commands_rejects_extra_words_and_substrings(
    tmp_path, safe_core, os_spies, utterance, should_match
):
    svc = AssistantServices(root=tmp_path)
    svc.save(
        profile=dict(DEFAULT, wake_name="Луна"),
        commands=[
            _cmd("открой заметки", "say", "Заметки открыты", True),
            _cmd("хочу играть", "steam", "570", True),
        ],
    )

    result = svc.action(utterance, safe_core)
    if should_match:
        assert result == "Заметки открыты"
    else:
        assert result is None
    os_spies.assert_zero_system_calls()


@pytest.mark.parametrize(
    ("wake_name", "utterance", "expected_called", "expected_rest"),
    [
        ("Луна", "Луна, открой заметки", True, "открой заметки"),
        ("Луна", "привет, Луна", False, "привет, Луна"),
        ("Луна", "открой заметки, Луна", False, "открой заметки, Луна"),
        ("Луна", "Лун, открой заметки", False, "Лун, открой заметки"),
        ("Луна", "Луна2, открой заметки", False, "Луна2, открой заметки"),
        ("Белая Звезда", "Белая Звезда, открой заметки", True, "открой заметки"),
        ("Белая Звезда", "Белая, открой заметки", False, "Белая, открой заметки"),
        ("Белая Звезда", "Звезда, открой заметки", False, "Звезда, открой заметки"),
        ("Белая Звезда", "Очень Белая Звезда, открой заметки", False, "Очень Белая Звезда, открой заметки"),
    ],
)
def test_s15_exact_match_wake_name_boundaries(
    tmp_path, os_spies, wake_name, utterance, expected_called, expected_rest
):
    svc = AssistantServices(root=tmp_path)
    svc.save(profile=dict(DEFAULT, wake_name=wake_name))

    assert svc.addressed(utterance) == (expected_called, expected_rest)
    os_spies.assert_zero_system_calls()


# ---------------------------------------------------------------------------
# 7. Voice queue refusal & failure handling (AstraBridge, Pipeline, Runtime, DesktopAPI)
# ---------------------------------------------------------------------------

def test_s15_voice_queue_bridge_refuses_when_runtime_missing_or_not_queued(monkeypatch, os_spies):
    monkeypatch.setattr(bridge_mod, "HAS_JARVIS", False)
    bridge = bridge_mod.AstraBridge(flow_engine=FlowEngine())

    # 1) Runtime is missing -> speak_text returns queued=False and _flow_speak raises RuntimeError
    assert bridge.speak_text("Привет") == {"queued": False, "error": "Голосовой сервис не запущен"}
    with pytest.raises(RuntimeError, match="Голосовой сервис не запущен"):
        bridge._flow_speak({"text": "Привет"}, {})

    # 2) Queue explicitly refuses (queued=False) -> _flow_speak raises RuntimeError with queue reason
    bridge._runtime = SimpleNamespace(
        submit=Mock(return_value={"queued": False, "error": "Очередь переполнена"})
    )
    assert bridge.speak_text("Привет") == {"queued": False, "error": "Очередь переполнена"}
    with pytest.raises(RuntimeError, match="Очередь переполнена"):
        bridge._flow_speak({"text": "Привет"}, {})

    os_spies.assert_zero_system_calls()


def test_s15_voice_queue_pipeline_handles_tts_failure_cleanly(tmp_path, safe_core, os_spies):
    svc = AssistantServices(root=tmp_path)
    svc.save(
        profile=dict(DEFAULT, wake_name="Луна", volume=100),
        commands=[_cmd("проверка озвучки", "say", "Тестовая фраза", True)],
    )
    published: list[dict] = []
    safe_core.publish = lambda raw: published.append(json.loads(raw))
    cancel_spy = Mock(wraps=safe_core.cancel_playback)
    safe_core.cancel_playback = cancel_spy

    async def _failing_tts(_clause, _mood, _voice):
        raise RuntimeError("mock tts queue failure")
        yield  # pragma: no cover

    async def _drive():
        mem = SQLiteMemory(tmp_path / "tts_fail.sqlite")
        pipe = Pipeline(
            safe_core,
            Mock(),
            SimpleNamespace(synthesize_stream=_failing_tts),
            _FakeLLM(),
            mem,
            fast_path=svc.action,
            services=svc,
        )
        return await pipe.run("tts-fail-1", 1, text="Луна, проверка озвучки")

    timings = asyncio.run(_drive())
    assert timings.status == "text_only"
    assert cancel_spy.call_count >= 1
    assert any(
        ev["type"] == "warning" and "Озвучка недоступна" in ev["message"]
        for ev in published
    )
    assert any(
        ev["type"] == "chat.done" and ev["text"] == "Тестовая фраза" and ev["cancelled"] is False
        for ev in published
    )
    os_spies.assert_zero_system_calls()


def test_s15_voice_queue_runtime_gates_inactive_mic_unaddressed_stale_gen_stt_error_and_closed_loop(
    tmp_path, os_spies
):
    svc = AssistantServices(root=tmp_path)
    svc.save(
        profile=dict(DEFAULT, wake_name="Луна", wake_only=True, volume=0),
        commands=[_cmd("проверка", "say", "Очередь приняла", True)],
    )

    published: list[dict] = []
    rt = Runtime(None, lambda *_: None)
    orig_publish = rt.core.publish

    def _capture_publish(raw: str):
        published.append(json.loads(raw))
        return orig_publish(raw)

    rt.core.publish = _capture_publish
    rt.core.capture_running = Mock(return_value=False)
    rt.start()
    try:
        async def _drive():
            # 1) Speech while microphone is inactive -> ignored, no turn queued
            rt.handle({"type": "speech", "text": "Луна, проверка", "vad_ms": 5.0}, b"")
            assert rt.turn is None

            # 2) Unaddressed speech & legacy 'Астра' under wake_name='Луна' -> refused cleanly
            rt.core.capture_running.return_value = True
            rt.local.transcribe = AsyncMock(side_effect=["просто шум", "Астра, проверка"])
            await rt._recognize_address({"type": "speech", "vad_ms": 5.0}, b"\x01\x00" * 160, rt._listening_generation)
            await rt._recognize_address({"type": "speech", "vad_ms": 5.0}, b"\x01\x00" * 160, rt._listening_generation)
            assert rt.turn is None
            waiting_msgs = [
                ev for ev in published
                if ev["type"] == "mic.state" and ev["message"] == "Жду обращения по имени"
            ]
            assert len(waiting_msgs) == 2

            # 3) Stale listening generation (mic toggled mid-recognition) -> dropped without queuing turn
            published.clear()
            stale_gen = rt._listening_generation
            rt._listening_generation += 1
            rt.local.transcribe = AsyncMock(return_value="Луна, проверка")
            await rt._recognize_address({"type": "speech", "vad_ms": 5.0}, b"\x01\x00" * 160, stale_gen)
            assert rt.turn is None

            # 4) STT failure inside _recognize_address -> emits recognition error, no crash, no turn
            published.clear()
            rt.local.transcribe = AsyncMock(side_effect=RuntimeError("mock stt crash"))
            await rt._recognize_address({"type": "speech", "vad_ms": 5.0}, b"\x01\x00" * 160, rt._listening_generation)
            assert rt.turn is None
            assert any(
                ev["type"] == "mic.state" and ev["message"] == "Не удалось распознать речь"
                for ev in published
            )

            # 5) Empty and oversized (>8192 UTF-8 bytes) submit payloads rejected immediately
            with pytest.raises(ValueError, match="1..8192"):
                rt.submit("   ", speak_only=True)
            with pytest.raises(ValueError, match="1..8192"):
                rt.submit("а" * 5000, speak_only=True)

        fut = asyncio.run_coroutine_threadsafe(_drive(), rt.loop)
        fut.result(timeout=10.0)
    finally:
        rt.close()

    # 6) After Runtime.close(): capture(True) refuses cleanly and submit() fails on closed loop
    assert rt.capture(True) is False
    assert rt.capture_error == "Ядро остановлено."
    with pytest.raises(RuntimeError):
        rt.submit("Привет после остановки", speak_only=True)

    os_spies.assert_zero_system_calls()


def test_s15_voice_queue_desktop_api_run_command_refuses_when_runtime_none(os_spies):
    api = desktop_api.DesktopAPI()
    api._runtime = None
    assert api.run_command("скажи привет") == {"error": "Локальный сервис не запущен."}
    os_spies.assert_zero_system_calls()


@pytest.mark.parametrize("bad_return", [{"queued": False, "error": "Очередь переполнена"}, {}, None, False])
def test_s15_voice_queue_run_command_say_handles_not_queued_response(tmp_path, os_spies, bad_return):
    svc = AssistantServices(root=tmp_path)
    svc.save(commands=[_cmd("скажи привет", "say", "Привет!", True)])
    api = _make_api(svc)
    api._runtime.submit = Mock(return_value=bad_return)

    res = api.run_command("скажи привет")
    assert res == {"error": "Не удалось поставить фразу в очередь."}
    os_spies.assert_zero_system_calls()


@pytest.mark.parametrize("exc", [RuntimeError("Event loop is closed"), ValueError("Expected 1..8192 UTF-8 bytes")])
def test_s15_voice_queue_run_command_say_handles_submit_exceptions(tmp_path, os_spies, exc):
    svc = AssistantServices(root=tmp_path)
    svc.save(commands=[_cmd("скажи привет", "say", "Привет!", True)])
    api = _make_api(svc)
    api._runtime.submit = Mock(side_effect=exc)

    res = api.run_command("скажи привет")
    assert res == {"error": "Голосовой сервис недоступен."}
    os_spies.assert_zero_system_calls()
