"""Hydrogen Sprint 1.4 QA suite: custom wake_name, wake_only, Latin/Yo-Ye,
punctuation, negations, substring safety, duplicates, empty list, restart,
deleted search folder, disabled commands, DesktopAPI.run_command, unsafe targets,
DesktopAPI.choose_command_file, exact microphone name persistence, _runtime=None
guards, and overlay/anchor validation.

Strict safety & isolation invariants:
- Loopback-only sys.addaudithook ({"127.0.0.1", "::1", "localhost", "", None}),
  cleanly toggled per module so it never interferes with other test modules.
- USER_CONFIG_FILE isolated on BOTH sys.modules["astra_assistant.app.config"]
  and astra_assistant.app.voice_access inside pytest tmp_path.
- ASTRA_MEMORY_DB isolated inside pytest tmp_path.
- os.startfile, webbrowser, sounddevice, dashboard_win.create_file_dialog /
  webview.FileDialog, and PortableCore WASAPI/OS calls are mocked (no real
  EXE/games/keys/audio devices/network/GUI).
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sys
import types
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
import webbrowser

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))

from astra_assistant.app import (  # noqa: E402
    assistant_services as svc_mod,
    desktop_api,
    portable_core,
    voice_access,
)
from astra_assistant.app.assistant_services import (  # noqa: E402
    DEFAULT,
    AssistantServices,
    find_files,
    normalize,
    validate_commands,
)
from astra_assistant.app.contracts import PcmChunk  # noqa: E402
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


class _FakeWasapiStream:
    def __init__(self, direction: str, rate: int, device_name: str = ""):
        self.direction = direction
        self.samplerate = rate
        self.device_name = device_name
        self.writes: list[bytes] = []
        self.closed = False

    def start(self) -> None:
        pass

    def write(self, pcm: bytes) -> None:
        self.writes.append(bytes(pcm))

    def close(self) -> None:
        self.closed = True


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


@pytest.fixture(autouse=True)
def _isolate_env_and_os_hooks(tmp_path, monkeypatch):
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

    def _forbidden_startfile(target):
        raise AssertionError(f"os.startfile must remain mocked: {target!r}")

    def _forbidden_browser(*args, **kwargs):
        raise AssertionError(f"webbrowser must remain mocked: {args!r}")

    monkeypatch.setattr(os, "startfile", _forbidden_startfile, raising=False)
    monkeypatch.setattr(svc_mod.os, "startfile", _forbidden_startfile, raising=False)
    monkeypatch.setattr(desktop_api.os, "startfile", _forbidden_startfile, raising=False)
    monkeypatch.setattr(webbrowser, "open", _forbidden_browser)
    monkeypatch.setattr(webbrowser, "open_new", _forbidden_browser)
    monkeypatch.setattr(webbrowser, "open_new_tab", _forbidden_browser)

    monkeypatch.setattr(portable_core, "_wasapi", _FakeWasapiStream)

    forbidden_sd = types.ModuleType("sounddevice")

    def _forbidden_sd(*args, **kwargs):
        raise AssertionError("sounddevice must remain mocked explicitly")

    forbidden_sd.query_hostapis = _forbidden_sd
    forbidden_sd.query_devices = _forbidden_sd
    forbidden_sd._terminate = _forbidden_sd
    forbidden_sd._initialize = _forbidden_sd
    monkeypatch.setitem(sys.modules, "sounddevice", forbidden_sd)


def _fake_sounddevice(devices: list[dict], default_input: int = 0) -> tuple[types.ModuleType, dict[str, int]]:
    calls = {"terminate": 0, "initialize": 0}
    hostapis = [
        {"name": "MME", "devices": [], "default_input_device": -1},
        {
            "name": "Windows WASAPI",
            "devices": list(range(len(devices))),
            "default_input_device": default_input,
        },
    ]
    mod = types.ModuleType("sounddevice")
    mod.query_hostapis = lambda: hostapis
    mod.query_devices = lambda: devices
    mod._terminate = lambda: calls.__setitem__("terminate", calls["terminate"] + 1)
    mod._initialize = lambda: calls.__setitem__("initialize", calls["initialize"] + 1)
    return mod, calls


@pytest.fixture
def safe_portable_core(monkeypatch):
    endpoint = _FakeEndpoint(level=0.5, muted=False)
    minimize_spy = Mock()
    keybd_spy = Mock()

    @contextmanager
    def _fake_endpoint():
        yield endpoint

    monkeypatch.setattr(portable_core, "_endpoint", _fake_endpoint)
    monkeypatch.setattr(portable_core.PortableCore, "minimize_all", staticmethod(minimize_spy))
    monkeypatch.setattr(
        portable_core,
        "ctypes",
        SimpleNamespace(windll=SimpleNamespace(user32=SimpleNamespace(keybd_event=keybd_spy))),
    )
    core = portable_core.PortableCore()
    return core, endpoint, minimize_spy, keybd_spy


def _cmd(phrase: str, action: str = "say", target: str = "Сработало", enabled: bool = True) -> dict:
    return {"phrase": phrase, "action": action, "target": target, "enabled": enabled}


def _make_api(svc: AssistantServices, *, core=None, dashboard_win=None) -> desktop_api.DesktopAPI:
    api = desktop_api.DesktopAPI()
    api.dashboard_win = dashboard_win
    api._runtime = SimpleNamespace(
        services=svc,
        native=None,
        capture_lock=svc.lock,
        core=core or Mock(capture_running=Mock(return_value=False)),
        pipeline=Mock(),
        submit=Mock(return_value={"queued": True, "id": "cmd-1"}),
    )
    return api


# ---------------------------------------------------------------------------
# 1. Custom wake_name: validation, aliases, hyphens/spaces/case/Yo-Ye
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "wake_name",
    [
        "Луна",
        "Алиса",
        "Белая Звезда",
        "Белая-Звезда",
        "Звёздная Лиса",
        "Три Слова Имя",
    ],
)
def test_wake_name_valid_persists_across_restart(tmp_path, wake_name):
    svc = AssistantServices(root=tmp_path)
    svc.save(profile=dict(DEFAULT, wake_name=wake_name))
    reloaded = AssistantServices(root=tmp_path)
    assert reloaded.profile["wake_name"] == wake_name


@pytest.mark.parametrize(
    "bad_wake_name",
    [
        "",
        "   ",
        " Луна",
        "Луна ",
        "Белая  Звезда",
        "Белая--Звезда",
        "Луна 2",
        "Луна!",
        "Четыре Слова В Имени",
        "А" * 41,
    ],
)
def test_wake_name_invalid_rejected(tmp_path, bad_wake_name):
    svc = AssistantServices(root=tmp_path)
    with pytest.raises(ValueError, match="Имя ассистента"):
        svc.save(profile=dict(DEFAULT, wake_name=bad_wake_name))


@pytest.mark.parametrize(
    ("wake_name", "utterance"),
    [
        ("Луна", "Луна, хочу играть"),
        ("Алиса", "АЛИСА! хочу играть."),
        ("Белая Звезда", "белая-звезда: хочу играть"),
        ("Белая-Звезда", "Белая   Звезда, хочу играть"),
        ("Звёздная Лиса", "звездная лиса, хочу играть"),
    ],
)
def test_custom_wake_name_addressed_and_executes_command(tmp_path, safe_portable_core, wake_name, utterance):
    core, *_ = safe_portable_core
    svc = AssistantServices(root=tmp_path)
    svc.save(
        profile=dict(DEFAULT, wake_name=wake_name),
        commands=[_cmd("хочу играть", "say", "Игра запущена")],
    )
    called, rest = svc.addressed(utterance)
    assert called is True
    assert normalize(rest) == "хочу играть"
    assert svc.action(utterance, core) == "Игра запущена"


@pytest.mark.parametrize("default_name", ["Астра", "Джарвис", "Astra", "Jarvis"])
def test_custom_wake_name_luna_ignores_default_names_in_addressed_commands_and_tools(tmp_path, safe_portable_core, default_name):
    core, *_ = safe_portable_core
    (tmp_path / "test_doc.txt").write_text("ok", encoding="utf-8")
    svc = AssistantServices(root=tmp_path)
    svc.save(
        profile=dict(DEFAULT, wake_name="Луна", folder=str(tmp_path)),
        commands=[_cmd("хочу играть", "say", "Игра")],
    )

    assert svc.addressed(default_name) == (False, default_name)
    assert svc.addressed(f"{default_name}, хочу играть") == (False, f"{default_name}, хочу играть")
    assert svc.action(f"{default_name}, хочу играть", core) is None
    assert asyncio.run(svc.tools(f"{default_name}, найди файл test_doc", Mock(), None, "user")) is None


def test_wake_name_bare_returns_listening_and_preserves_casing(tmp_path, safe_portable_core):
    core, *_ = safe_portable_core
    svc = AssistantServices(root=tmp_path)
    svc.save(profile=dict(DEFAULT, wake_name="Луна"))
    assert svc.addressed("Луна, Привет МИР") == (True, "Привет МИР")
    assert svc.action("  Луна! ", core) == "Слушаю."


# ---------------------------------------------------------------------------
# 2. wake_only=True / wake_only=False across save_profile, Pipeline, Runtime
# ---------------------------------------------------------------------------

def test_wake_only_save_profile_updates_portable_core_and_persists(tmp_path, safe_portable_core):
    core, *_ = safe_portable_core
    svc = AssistantServices(root=tmp_path)
    api = _make_api(svc, core=core)

    res = api.save_profile(dict(svc.profile, wake_name="Алиса", wake_only=True))
    assert res == {"ok": True}
    assert core.wake_only is True

    reloaded = AssistantServices(root=tmp_path)
    assert reloaded.profile["wake_name"] == "Алиса"
    assert reloaded.profile["wake_only"] is True


@pytest.mark.parametrize(("wake_only", "expected_status"), [(True, "cancelled"), (False, "ok")])
def test_wake_only_pipeline_audio_gating(tmp_path, safe_portable_core, wake_only, expected_status):
    core, *_ = safe_portable_core
    svc = AssistantServices(root=tmp_path)
    svc.save(
        profile=dict(DEFAULT, wake_name="Луна", wake_only=wake_only, volume=0),
        commands=[_cmd("хочу играть", "say", "Сработало")],
    )

    async def _run():
        stt = SimpleNamespace(transcribe=AsyncMock(return_value="хочу играть"))
        tts = SimpleNamespace(synthesize_stream=Mock())
        mem = SQLiteMemory(tmp_path / "wake_pipe.sqlite")
        pipe = Pipeline(core, stt, tts, svc, mem, fast_path=svc.action, services=svc)
        published: list[dict] = []
        core.publish = lambda raw: published.append(json.loads(raw))

        if wake_only:
            with pytest.raises(asyncio.CancelledError):
                await pipe.run("w1", 1, pcm=b"\x01\x00" * 160)
            assert not any(ev["type"] == "chat.user" for ev in published)
            assert any(ev["type"] == "chat.done" and ev["cancelled"] is True for ev in published)
        else:
            timings = await pipe.run("w1", 1, pcm=b"\x01\x00" * 160)
            assert timings.status == "text_only"
            assert any(ev["type"] == "chat.done" and ev["text"] == "Сработало" for ev in published)

    asyncio.run(_run())


def test_wake_only_pipeline_luna_blocks_astra_audio_and_allows_luna_audio(tmp_path, safe_portable_core):
    core, *_ = safe_portable_core
    svc = AssistantServices(root=tmp_path)
    svc.save(
        profile=dict(DEFAULT, wake_name="Луна", wake_only=True, volume=0),
        commands=[_cmd("хочу играть", "say", "Запуск Луны")],
    )

    async def _run():
        mem = SQLiteMemory(tmp_path / "wake_luna.sqlite")
        published: list[dict] = []
        core.publish = lambda raw: published.append(json.loads(raw))

        pipe_astra = Pipeline(
            core,
            SimpleNamespace(transcribe=AsyncMock(return_value="Астра, хочу играть")),
            Mock(),
            svc,
            mem,
            fast_path=svc.action,
            services=svc,
        )
        with pytest.raises(asyncio.CancelledError):
            await pipe_astra.run("t_astra", 1, pcm=b"\x01\x00" * 160)
        assert not any(ev["type"] == "chat.user" for ev in published)

        published.clear()
        pipe_luna = Pipeline(
            core,
            SimpleNamespace(transcribe=AsyncMock(return_value="Луна, хочу играть")),
            Mock(),
            svc,
            mem,
            fast_path=svc.action,
            services=svc,
        )
        await pipe_luna.run("t_luna", 2, pcm=b"\x01\x00" * 160)
        assert any(ev["type"] == "chat.done" and ev["text"] == "Запуск Луны" and not ev["cancelled"] for ev in published)

    asyncio.run(_run())


def test_wake_only_typed_chat_without_pcm_still_executes(tmp_path, safe_portable_core):
    core, *_ = safe_portable_core
    svc = AssistantServices(root=tmp_path)
    svc.save(
        profile=dict(DEFAULT, wake_name="Луна", wake_only=True, volume=0),
        commands=[_cmd("хочу играть", "say", "Печатный ввод")],
    )

    async def _run():
        mem = SQLiteMemory(tmp_path / "wake_typed.sqlite")
        published: list[dict] = []
        core.publish = lambda raw: published.append(json.loads(raw))
        pipe = Pipeline(core, Mock(), Mock(), svc, mem, fast_path=svc.action, services=svc)
        await pipe.run("typed1", 1, text="хочу играть")
        assert any(ev["type"] == "chat.done" and ev["text"] == "Печатный ввод" for ev in published)

    asyncio.run(_run())


def test_wake_only_runtime_recognize_address_gates_speech(tmp_path, monkeypatch):
    svc = AssistantServices(root=tmp_path)
    svc.save(
        profile=dict(DEFAULT, wake_name="Луна", wake_only=True, volume=0),
        commands=[_cmd("проверка", "say", "Принято")],
    )

    published: list[dict] = []
    rt = Runtime(None, lambda *_: None)
    rt.local.transcribe = AsyncMock(side_effect=["просто шум без имени", "Луна, проверка"])
    rt.core.capture_running = Mock(return_value=True)
    orig_publish = rt.core.publish

    def _capture_publish(raw: str):
        published.append(json.loads(raw))
        return orig_publish(raw)

    rt.core.publish = _capture_publish
    rt.start()
    try:
        async def _drive():
            # 1) Missing wake name -> waits for invocation without starting turn
            await rt._recognize_address({"type": "speech", "vad_ms": 10.0}, b"\x01\x00" * 160, rt._listening_generation)
            assert any(ev["type"] == "mic.state" and ev["message"] == "Жду обращения по имени" for ev in published)
            assert rt.turn is None

            # 2) Valid wake name "Луна" -> executes turn cleanly
            published.clear()
            await rt._recognize_address({"type": "speech", "vad_ms": 10.0}, b"\x01\x00" * 160, rt._listening_generation)
            assert rt.turn is not None
            await asyncio.wait_for(rt.turn, timeout=5.0)
            assert any(ev["type"] == "chat.done" and ev["text"] == "Принято" for ev in published)

        fut = asyncio.run_coroutine_threadsafe(_drive(), rt.loop)
        fut.result(timeout=10.0)
    finally:
        rt.close()


# ---------------------------------------------------------------------------
# 3. Latin wake words (Astra/Jarvis), Yo/Ye, commas & punctuation
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("utterance", "expected_kind"),
    [
        ("Astra, хочу играть", "command"),
        ("JARVIS! хочу играть.", "command"),
        ("Astra, найди файл отчет", "tool"),
        ("Jarvis, поставь громкость на 45", "volume"),
    ],
)
def test_latin_wake_words_work_with_default_astra(tmp_path, safe_portable_core, utterance, expected_kind):
    core, endpoint, *_ = safe_portable_core
    doc = tmp_path / "отчет_март.txt"
    doc.write_text("ok", encoding="utf-8")

    svc = AssistantServices(root=tmp_path)
    svc.save(
        profile=dict(DEFAULT, wake_name="Астра", folder=str(tmp_path)),
        commands=[_cmd("хочу играть", "say", "Команда выполнена")],
    )

    if expected_kind == "command":
        assert svc.action(utterance, core) == "Команда выполнена"
    elif expected_kind == "tool":
        res = asyncio.run(svc.tools(utterance, Mock(), None, "user"))
        assert res is not None and str(doc) in res[1]
    else:
        assert svc.action(utterance, core) == "Готово."
        assert endpoint.level == pytest.approx(0.45)


def test_yo_ye_equivalence_across_wake_commands_tools_and_find_files(tmp_path, safe_portable_core):
    core, *_ = safe_portable_core
    f_yo = tmp_path / "Отчёт_итоговый.docx"
    f_ye = tmp_path / "Чертеж_елка.txt"
    f_yo.write_text("1", encoding="utf-8")
    f_ye.write_text("2", encoding="utf-8")

    svc = AssistantServices(root=tmp_path)
    svc.save(
        profile=dict(DEFAULT, wake_name="Звёздная", folder=str(tmp_path)),
        commands=[_cmd("включи ёлку", "say", "Гирлянда горит")],
    )

    assert svc.action("звездная, включи елку!", core) == "Гирлянда горит"
    assert find_files("отчет", folder=str(tmp_path)) == [str(f_yo)]
    assert find_files("ёлка", folder=str(tmp_path)) == [str(f_ye)]

    res = asyncio.run(svc.tools("Звездная, найди файл отчет", Mock(), None, "user"))
    assert res is not None and str(f_yo) in res[1]


@pytest.mark.parametrize(
    "utterance",
    [
        "Астра, хочу играть",
        "Астра: хочу играть.",
        "Астра! хочу играть!",
        "Астра… хочу играть",
        "Астра — хочу играть",
    ],
)
def test_commas_and_punctuation_after_wake_and_inside_phrases(tmp_path, safe_portable_core, utterance):
    core, endpoint, *_ = safe_portable_core
    svc = AssistantServices(root=tmp_path)
    svc.save(commands=[_cmd("хочу играть", "say", "Ок"), _cmd("раз, два, три", "say", "Счет")])

    assert svc.action(utterance, core) == "Ок"
    assert svc.action("Астра, раз, два, три!", core) == "Счет"
    assert svc.action("Астра, поставь, пожалуйста, громкость на 25", core) == "Готово."
    assert endpoint.level == pytest.approx(0.25)


# ---------------------------------------------------------------------------
# 4. Negation phrases & partial-word substring safety
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "negated",
    [
        "не хочу играть",
        "Астра, не хочу играть",
        "не ставь громкость 50",
        "не ставь громкость на 50",
        "не выключай звук",
        "не открывай почту",
        "не запускай блокнот",
        "не сворачивай окна",
        "не ищи файл отчет",
        "нет, выключи звук",
    ],
)
def test_negation_phrases_never_execute_commands_or_tools(tmp_path, safe_portable_core, negated):
    core, endpoint, minimize_spy, keybd_spy = safe_portable_core
    exe = tmp_path / "notepad.exe"
    exe.write_text("stub", encoding="utf-8")
    (tmp_path / "отчет.txt").write_text("doc", encoding="utf-8")

    svc = AssistantServices(root=tmp_path)
    svc.save(
        profile=dict(DEFAULT, folder=str(tmp_path)),
        commands=[
            _cmd("хочу играть", "steam", "570"),
            _cmd("открой почту", "url", "https://127.0.0.1/mail"),
            _cmd("запусти блокнот", "app", str(exe)),
        ],
    )

    assert parse_volume(negated) is None
    assert local_action(negated, core) is None
    assert svc.action(negated, core) is None
    assert asyncio.run(svc.tools(negated, Mock(), None, "user")) is None
    assert endpoint.calls == []
    minimize_spy.assert_not_called()
    keybd_spy.assert_not_called()


@pytest.mark.parametrize(
    ("wake_name", "utterance"),
    [
        ("Астра", "Астрахань красивый город"),
        ("Луна", "Лунатик открыл дверь"),
        ("Алиса", "Алисандра читает книгу"),
        ("Белая Звезда", "Белая Звездачка летит"),
        ("Астра", "хочу играть в доту"),
        ("Астра", "я хочу играть"),
    ],
)
def test_partial_word_and_substring_phrases_do_not_trigger(tmp_path, safe_portable_core, wake_name, utterance):
    core, *_ = safe_portable_core
    svc = AssistantServices(root=tmp_path)
    svc.save(
        profile=dict(DEFAULT, wake_name=wake_name),
        commands=[_cmd("хочу играть", "steam", "570")],
    )
    called, _ = svc.addressed(utterance)
    assert called is False
    assert svc.action(utterance, core) is None


# ---------------------------------------------------------------------------
# 5. Duplicates, empty list, restart, deleted search folder, disabled & run_command
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("row_a", "row_b"),
    [
        (_cmd("хочу играть", "say", "1"), _cmd("хочу играть", "say", "2")),
        (_cmd("Хочу Играть", "steam", "570"), _cmd("  хочу   играть! ", "steam", "730")),
        (_cmd("открыть почту.", "say", "а"), _cmd("открыть почту!\r\n", "say", "б")),
        (_cmd("включи ёлку", "say", "1"), _cmd("включи елку", "say", "2")),
        (_cmd("покажи отчёт", "say", "1"), _cmd("покажи отчет!", "url", "https://127.0.0.1/r")),
    ],
)
def test_duplicate_commands_rejected_across_variants(tmp_path, row_a, row_b):
    svc = AssistantServices(root=tmp_path)
    baseline = [_cmd("база", "say", "ок")]
    svc.save(commands=baseline)
    with pytest.raises(ValueError, match="уникальная"):
        validate_commands([row_a, row_b])
    api = _make_api(svc)
    assert "error" in api.save_commands([row_a, row_b])
    assert api.get_commands() == baseline


def test_empty_commands_list_persists_across_restart(tmp_path):
    svc = AssistantServices(root=tmp_path)
    api = _make_api(svc)
    assert api.save_commands([]) == {"ok": True}
    assert api.get_commands() == []
    restarted = AssistantServices(root=tmp_path)
    assert restarted.commands == {}


def test_deleted_search_folder_on_restart_preserves_commands_and_save_profile_guards(tmp_path):
    removable = tmp_path / "removable_usb_dir"
    removable.mkdir()
    svc = AssistantServices(root=tmp_path)
    custom = [_cmd("моя команда", "say", "Сохранена")]
    svc.save(profile=dict(DEFAULT, folder=str(removable)), commands=custom)

    removable.rmdir()
    restarted = AssistantServices(root=tmp_path)
    assert restarted.profile["folder"] == str(removable)
    assert "моя команда" in restarted.commands

    # Saving profile with UNCHANGED deleted folder must succeed
    api = _make_api(restarted)
    assert api.save_profile(dict(restarted.profile, name="Мария")) == {"ok": True}
    assert restarted.profile["name"] == "Мария"

    # Changing folder to a NEW non-existent directory must fail
    new_missing = str(tmp_path / "never_existed")
    bad = api.save_profile(dict(restarted.profile, folder=new_missing))
    assert bad == {"error": "Папка поиска не найдена."}
    with pytest.raises(ValueError, match="Папка поиска не найдена"):
        restarted.save(profile=dict(restarted.profile, folder=new_missing))


def test_disabled_command_blocked_on_voice_and_manual_run(tmp_path, safe_portable_core):
    core, *_ = safe_portable_core
    svc = AssistantServices(root=tmp_path)
    svc.save(commands=[_cmd("тихий режим", "steam", "570", enabled=False)])
    api = _make_api(svc, core=core)

    assert svc.action("Астра, тихий режим", core) is None
    assert api.run_command("тихий режим") == {"error": "Команда не найдена или отключена."}


def test_api_run_command_say_submits_speak_only(tmp_path):
    svc = AssistantServices(root=tmp_path)
    svc.save(commands=[_cmd("поприветствуй", "say", "Добро пожаловать!", True)])
    api = _make_api(svc)

    res = api.run_command("  Поприветствуй! ")
    assert res == {"ok": True, "message": "Фраза передана на озвучку."}
    api._runtime.submit.assert_called_once_with("Добро пожаловать!", speak_only=True)


def test_api_run_command_app_success_missing_and_os_error(tmp_path):
    exe = tmp_path / "calc_stub.exe"
    exe.write_text("stub", encoding="utf-8")
    missing = tmp_path / "missing_stub.exe"

    svc = AssistantServices(root=tmp_path)
    svc.save(
        commands=[
            _cmd("запусти прогу", "app", str(exe), True),
            _cmd("нет проги", "app", str(missing), True),
        ]
    )
    api = _make_api(svc)

    launched = []
    with patch.object(svc_mod.os, "startfile", lambda t: launched.append(t), create=True):
        assert api.run_command("запусти прогу") == {"ok": True, "message": "Готово."}
        assert api.run_command("нет проги") == {"error": "Файл программы не найден. Измените путь в командах."}
    assert launched == [str(exe)]

    with patch.object(svc_mod.os, "startfile", Mock(side_effect=OSError("bad exe")), create=True):
        assert api.run_command("запусти прогу") == {"error": "Не удалось запустить. Проверьте установку приложения."}


def test_api_run_command_steam_and_url_offline_vs_online(tmp_path, monkeypatch):
    svc = AssistantServices(root=tmp_path)
    svc.save(
        commands=[
            _cmd("дота", "steam", "570", True),
            _cmd("справка", "url", "https://127.0.0.1:9000/help", True),
        ]
    )
    api = _make_api(svc)

    launched = []
    with patch.object(svc_mod.os, "startfile", lambda t: launched.append(t), create=True):
        assert api.run_command("дота") == {"ok": True, "message": "Готово."}
        assert api.run_command("справка") == {"error": "Открытие сайтов отключено при автономном запуске."}

        monkeypatch.setenv("ASTRA_OFFLINE", "0")
        assert api.run_command("справка") == {"ok": True, "message": "Готово."}

    assert launched == ["steam://rungameid/570", "https://127.0.0.1:9000/help"]


@pytest.mark.parametrize("phrase", ["несуществующая", "выключенная", None, 123])
def test_api_run_command_invalid_or_missing_returns_error(tmp_path, phrase):
    svc = AssistantServices(root=tmp_path)
    svc.save(commands=[_cmd("выключенная", "say", "нет", enabled=False)])
    api = _make_api(svc)
    assert api.run_command(phrase) == {"error": "Команда не найдена или отключена."}


# ---------------------------------------------------------------------------
# 6. Refusal of unsafe targets (relative, UNC, args, non-exe, steam, url)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "unsafe_row",
    [
        _cmd("относительный", "app", "app.exe"),
        _cmd("подпапка", "app", r"sub\app.exe"),
        _cmd("unc backslash", "app", r"\\share\app.exe"),
        _cmd("unc posix", "app", "//share/app.exe"),
        _cmd("без диска", "app", r"\Windows\app.exe"),
        _cmd("аргумент --flag", "app", r"C:\Apps\app.exe --silent"),
        _cmd("аргумент /c", "app", r"C:\Apps\app.exe /c"),
        _cmd("кавычки", "app", r'"C:\Apps\app.exe"'),
        _cmd("редирект", "app", r"C:\Apps\app.exe>out.txt"),
        _cmd("пайп", "app", r"C:\Apps\app.exe|calc"),
        _cmd("двоеточие ads", "app", r"C:\Apps\app.exe:hidden"),
        _cmd("bat файл", "app", r"C:\Apps\run.bat"),
        _cmd("cmd файл", "app", r"C:\Apps\run.cmd"),
        _cmd("стим ноль", "steam", "0"),
        _cmd("стим с флагом", "steam", "570 -applaunch"),
        _cmd("url javascript", "url", "javascript:alert(1)"),
        _cmd("url file", "url", "file:///C:/Windows/win.ini"),
    ],
)
def test_unsafe_command_targets_rejected(tmp_path, unsafe_row):
    svc = AssistantServices(root=tmp_path)
    api = _make_api(svc)
    with pytest.raises(ValueError):
        validate_commands([unsafe_row])
    assert "error" in api.save_commands([unsafe_row])


def test_directory_with_exe_suffix_refused_at_execution(tmp_path):
    fake_dir = tmp_path / "dir_not_exe.exe"
    fake_dir.mkdir()
    svc = AssistantServices(root=tmp_path)
    svc.save(commands=[_cmd("директория", "app", str(fake_dir), True)])
    api = _make_api(svc)
    assert svc.action("директория", None) == "Файл программы не найден. Измените путь в командах."
    assert api.run_command("директория") == {"error": "Файл программы не найден. Измените путь в командах."}


# ---------------------------------------------------------------------------
# 7. File picker dialog: DesktopAPI.choose_command_file (mocked GUI/webview)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("dialog_result", [None, ()])
def test_choose_command_file_cancelled_returns_empty_string(tmp_path, dialog_result):
    svc = AssistantServices(root=tmp_path)
    fake_win = Mock()
    fake_win.create_file_dialog.return_value = dialog_result
    api = _make_api(svc, dashboard_win=fake_win)

    from webview import FileDialog

    assert api.choose_command_file() == ""
    fake_win.create_file_dialog.assert_called_once_with(
        FileDialog.OPEN,
        allow_multiple=False,
        file_types=("Программа (*.exe)",),
    )


def test_choose_command_file_selected_returns_path_and_works_with_mock_webview(tmp_path, monkeypatch):
    svc = AssistantServices(root=tmp_path)
    chosen = str(tmp_path / "Game.exe")
    fake_win = Mock()
    fake_win.create_file_dialog.return_value = (chosen,)
    api = _make_api(svc, dashboard_win=fake_win)

    fake_webview = SimpleNamespace(FileDialog=SimpleNamespace(OPEN="OPEN_FILE_SENTINEL"))
    monkeypatch.setitem(sys.modules, "webview", fake_webview)

    assert api.choose_command_file() == chosen
    fake_win.create_file_dialog.assert_called_once_with(
        "OPEN_FILE_SENTINEL",
        allow_multiple=False,
        file_types=("Программа (*.exe)",),
    )


def test_choose_command_file_without_window_returns_empty_string(tmp_path):
    svc = AssistantServices(root=tmp_path)
    api = _make_api(svc, dashboard_win=None)
    assert api.choose_command_file() == ""

    bare_api = desktop_api.DesktopAPI()
    assert bare_api.choose_command_file() == ""


# ---------------------------------------------------------------------------
# 8. Exact microphone name preservation (internal & trailing spaces)
# ---------------------------------------------------------------------------

_EXACT_SPACE_MICS = [
    "Микрофон (2- Fuxi-H3 )",
    "Microphone (fifine Microphone)",
    "Микрофон (Steam Streaming Microphone)",
    "Микрофон (USB Headset ) ",
]


@pytest.mark.parametrize("mic_name", _EXACT_SPACE_MICS)
def test_save_profile_preserves_exact_microphone_names_with_spaces(
    tmp_path, monkeypatch, safe_portable_core, mic_name
):
    core, *_ = safe_portable_core
    devices = [
        {"name": name, "max_input_channels": 2} for name in _EXACT_SPACE_MICS
    ] + [
        {"name": "Speakers (Realtek)", "max_input_channels": 0},
    ]
    fake_sd, _ = _fake_sounddevice(devices, default_input=0)
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)

    svc = AssistantServices(root=tmp_path)
    api = _make_api(svc, core=core)

    res = api.save_profile(dict(svc.profile, microphone=mic_name))
    assert res == {"ok": True}
    assert core.microphone == mic_name
    assert svc.profile["microphone"] == mic_name

    audio_state = api.get_audio_input_state()
    assert audio_state["devices"] == _EXACT_SPACE_MICS
    assert audio_state["selected"] == mic_name
    assert audio_state["active"] == mic_name
    assert audio_state["available"] is True
    assert audio_state["error"] == ""

    # Persistence across restart preserves trailing and internal whitespace verbatim
    reloaded = AssistantServices(root=tmp_path)
    assert reloaded.profile["microphone"] == mic_name


def test_save_profile_rejects_trimmed_microphone_name_and_allows_default_reset(
    tmp_path, monkeypatch, safe_portable_core
):
    core, *_ = safe_portable_core
    exact_default = "Микрофон (2- Fuxi-H3 )"
    exact_trailing = "Микрофон (USB Headset ) "
    devices = [
        {"name": exact_default, "max_input_channels": 2},
        {"name": exact_trailing, "max_input_channels": 2},
    ]
    fake_sd, _ = _fake_sounddevice(devices, default_input=0)
    monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)

    svc = AssistantServices(root=tmp_path)
    api = _make_api(svc, core=core)

    assert api.save_profile(dict(svc.profile, microphone=exact_default)) == {"ok": True}

    # Losing an internal space before ')' or a trailing space must be rejected
    assert api.save_profile(dict(svc.profile, microphone="Микрофон (2- Fuxi-H3)")) == {
        "error": "Выбранный микрофон не найден."
    }
    assert api.save_profile(dict(svc.profile, microphone="Микрофон (USB Headset )")) == {
        "error": "Выбранный микрофон не найден."
    }
    assert svc.profile["microphone"] == exact_default
    assert core.microphone == exact_default

    # Resetting to system default ("") succeeds and falls back active to exact default name
    assert api.save_profile(dict(svc.profile, microphone="")) == {"ok": True}
    assert core.microphone == ""
    state = api.get_audio_input_state()
    assert state["selected"] == ""
    assert state["default"] == exact_default
    assert state["active"] == exact_default


# ---------------------------------------------------------------------------
# 9. DesktopAPI safe behavior when _runtime is None (no AttributeError)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("explicit_none", [True, False])
def test_desktop_api_methods_safe_when_runtime_is_none(explicit_none):
    api = desktop_api.DesktopAPI()
    if explicit_none:
        api._runtime = None
        api.dashboard_win = None
        api.window_manager = None

    assert api.get_avatar() == {"kind": "3d", "custom": False}
    with pytest.raises(RuntimeError, match="Локальный сервис не запущен"):
        api.set_avatar("2d")

    assert api.avatar_gesture("happy", "wave") is None
    with pytest.raises(ValueError, match="Неизвестная эмоция"):
        api.avatar_gesture("unknown", "none")

    assert api.get_overlay_state() == {
        "anchor": "free",
        "pose": "standing",
        "hotkey": "Alt+Z",
        "hotkey_active": False,
        "visible": True,
        "fullscreen": False,
        "running": False,
        "click_through": False,
    }
    anchor_state = api.set_avatar_anchor("window")
    assert anchor_state["anchor"] == "window"
    assert anchor_state["pose"] == "sitting"

    assert api.get_profile() == {"error": "Локальный сервис не запущен."}
    assert api.get_microphones() == []
    assert api.get_microphones(refresh=True) == []
    assert api.get_audio_input_state() == {
        "devices": [],
        "default": "",
        "selected": "",
        "active": "",
        "running": False,
        "available": False,
        "native": False,
        "error": "Ядро не запущено",
    }
    assert api.get_audio_input_state(refresh=True)["available"] is False
    assert api.save_profile(dict(DEFAULT)) == {"error": "Локальный сервис не запущен."}
    assert api.new_conversation() is False
    assert api.get_commands() == []
    assert api.run_command("хочу играть") == {"error": "Локальный сервис не запущен."}
    assert api.choose_command_file() == ""
    assert api.media_key("toggle") is False
    assert api.save_commands([]) == {"error": "Локальный сервис не запущен."}
    assert api.set_ai_key("openai", "sk-test") == {"error": "Локальный сервис не запущен."}
    assert api.list_models("openai") == {"error": "Локальный сервис не запущен."}
    assert api.get_weather() == {"error": "Локальный сервис не запущен."}
    assert api.open_source("https://127.0.0.1/docs") is False
    assert api.mcp_request() == {"error": "Локальный сервис не запущен."}


# ---------------------------------------------------------------------------
# 10. DesktopAPI overlay state and set_avatar_anchor validation
# ---------------------------------------------------------------------------

def test_get_overlay_state_default_and_window_manager_delegation():
    api = desktop_api.DesktopAPI()
    api._runtime = None
    assert api.get_overlay_state() == {
        "anchor": "free",
        "pose": "standing",
        "hotkey": "Alt+Z",
        "hotkey_active": False,
        "visible": True,
        "fullscreen": False,
        "running": False,
        "click_through": False,
    }

    api.click_through_enabled = True
    assert api.get_overlay_state()["click_through"] is True

    expected_wm_state = {
        "anchor": "taskbar",
        "pose": "standing",
        "hotkey": "Alt+Shift+Z",
        "hotkey_active": True,
        "visible": True,
        "fullscreen": False,
        "running": True,
        "click_through": True,
    }
    wm = Mock()
    wm.get_overlay_state.return_value = expected_wm_state
    api.window_manager = wm
    assert api.get_overlay_state() == expected_wm_state
    wm.get_overlay_state.assert_called_once_with()


@pytest.mark.parametrize(
    ("anchor", "feet", "expected_pose", "expected_feet"),
    [
        ("free", None, "standing", None),
        ("taskbar", 0.3, "standing", 0.3),
        ("taskbar", 1, "standing", 1.0),
        ("window", 0.94, "sitting", 0.94),
        ("window", 1.0, "sitting", 1.0),
    ],
)
def test_set_avatar_anchor_valid_anchors_and_feet_boundaries(
    tmp_path, anchor, feet, expected_pose, expected_feet
):
    svc = AssistantServices(root=tmp_path)
    api = _make_api(svc)

    # Fallback path without window_manager
    fallback = api.set_avatar_anchor(anchor, feet=feet)
    assert fallback["anchor"] == anchor
    assert fallback["pose"] == expected_pose
    api._runtime.pipeline.emit.assert_called_once_with(
        "avatar.overlay", anchor=anchor, pose=expected_pose, hotkey="Alt+Z"
    )

    # Delegated path with mocked window_manager
    api._runtime.pipeline.emit.reset_mock()
    wm = Mock()
    wm.set_avatar_anchor.return_value = {
        "anchor": anchor,
        "pose": expected_pose,
        "hotkey": "Alt+Shift+Z",
        "hotkey_active": True,
        "visible": True,
        "fullscreen": False,
        "running": True,
        "click_through": False,
    }
    api.window_manager = wm
    delegated = api.set_avatar_anchor(anchor, feet=feet)
    assert delegated["anchor"] == anchor
    assert delegated["pose"] == expected_pose
    wm.set_avatar_anchor.assert_called_once_with(anchor, feet=expected_feet)
    api._runtime.pipeline.emit.assert_called_once_with(
        "avatar.overlay", anchor=anchor, pose=expected_pose, hotkey="Alt+Shift+Z"
    )


@pytest.mark.parametrize("bad_anchor", ["", "top", "WINDOW", "desktop", None, 123])
def test_set_avatar_anchor_invalid_anchor_raises_value_error(tmp_path, bad_anchor):
    svc = AssistantServices(root=tmp_path)
    api = _make_api(svc)
    wm = Mock()
    api.window_manager = wm

    with pytest.raises(ValueError, match="Неизвестная позиция"):
        api.set_avatar_anchor(bad_anchor)
    wm.set_avatar_anchor.assert_not_called()
    api._runtime.pipeline.emit.assert_not_called()


@pytest.mark.parametrize(
    "bad_feet",
    [0.29, 0.0, -0.5, 1.01, 1.5, float("nan"), float("inf"), float("-inf"), True, False, "0.5", []],
)
def test_set_avatar_anchor_invalid_feet_raises_value_error(tmp_path, bad_feet):
    svc = AssistantServices(root=tmp_path)
    api = _make_api(svc)
    wm = Mock()
    api.window_manager = wm

    with pytest.raises(ValueError, match="Некорректное смещение по высоте"):
        api.set_avatar_anchor("taskbar", feet=bad_feet)
    wm.set_avatar_anchor.assert_not_called()
    api._runtime.pipeline.emit.assert_not_called()


# ---------------------------------------------------------------------------
# 11. Sprint 1.4 edge cases fixed in Sprint 1.5
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("alias", ["Астра", "Джарвис", "Astra", "Jarvis"])
def test_custom_wake_name_luna_must_ignore_default_names_in_local_action(tmp_path, safe_portable_core, alias):
    core, endpoint, *_ = safe_portable_core
    svc = AssistantServices(root=tmp_path)
    svc.save(profile=dict(DEFAULT, wake_name="Луна"))
    assert svc.action(f"{alias}, выключи звук", core) is None
    assert svc.action(f"{alias}, поставь громкость на 40", core) is None
    assert svc.action(f"Луна, {alias}, тише", core) is None
    assert svc.action(alias, core) is None
    assert endpoint.calls == []


def test_addressed_must_not_split_hyphenated_compound_word(tmp_path):
    svc = AssistantServices(root=tmp_path)
    svc.save(profile=dict(DEFAULT, wake_name="Луна"))
    assert svc.addressed("Луна-парк, откройся") == (False, "Луна-парк, откройся")
    assert svc.addressed("Луна - откройся") == (True, "откройся")
    assert svc.addressed("Луна- откройся") == (True, "откройся")


def test_disabled_command_shadows_builtin_action(tmp_path, safe_portable_core):
    core, endpoint, *_ = safe_portable_core
    svc = AssistantServices(root=tmp_path)
    svc.save(commands=[_cmd("выключи звук", "say", "нет", enabled=False)])
    assert svc.action("Астра, выключи звук!", core) is None
    assert endpoint.calls == []


@pytest.mark.parametrize("reply", [{"queued": False}, None, RuntimeError("closed")])
def test_say_command_rejected_by_runtime(tmp_path, reply):
    svc = AssistantServices(root=tmp_path)
    svc.save(commands=[_cmd("проверка", "say", "тест")])
    api = _make_api(svc)
    if isinstance(reply, Exception):
        api._runtime.submit.side_effect = reply
    else:
        api._runtime.submit.return_value = reply
    assert "error" in api.run_command("проверка")
