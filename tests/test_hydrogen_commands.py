"""Hydrogen S1.3 QA suite: Russian commands, restart persistence, file validation,
negation phrases, file search, and offline network blocking.

Strict safety & isolation invariants:
- Loopback-only sys.addaudithook (127.0.0.1 / ::1 / localhost / "" / None).
- USER_CONFIG_FILE isolated on BOTH sys.modules["astra_assistant.app.config"]
  and astra_assistant.app.voice_access inside pytest tmp_path.
- ASTRA_MEMORY_DB isolated inside pytest tmp_path.
- os.startfile and PortableCore WASAPI/OS hooks mocked (no Steam/exe/browser/volume/mic).
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import inspect
import json
import os
from pathlib import Path
import socket
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))

from astra_assistant.app import (  # noqa: E402
    assistant_services as svc_mod,
    cloud_ai,
    desktop_api,
    pipeline,
    portable_core,
    voice_access,
)
from astra_assistant.app.assistant_services import (  # noqa: E402
    DEFAULT,
    EXAMPLE,
    AssistantError,
    AssistantServices,
    find_files,
    normalize,
    validate_commands,
    weather,
)
from astra_assistant.app.contracts import PcmChunk  # noqa: E402
from astra_assistant.app.pipeline import Pipeline, local_action  # noqa: E402
from astra_assistant.app.providers.memory import SQLiteMemory  # noqa: E402
from astra_assistant.app.providers.ru_commands import parse_volume  # noqa: E402


_APP_CONFIG_MOD = sys.modules["astra_assistant.app.config"]
_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost", "", None}
_AUDIT_INSTALLED = False


def _loopback_only_audit(event: str, args: tuple) -> None:
    if event == "socket.getaddrinfo":
        host = args[0]
        if isinstance(host, bytes):
            host = host.decode("ascii", errors="ignore")
        if host not in _LOOPBACK_HOSTS:
            raise AssertionError(f"Outbound DNS lookup forbidden offline: {host!r}")
    elif event in ("socket.connect", "socket.sendto"):
        addr = args[1]
        if isinstance(addr, tuple) and addr:
            host = addr[0]
            if isinstance(host, bytes):
                host = host.decode("ascii", errors="ignore")
            if host not in _LOOPBACK_HOSTS:
                raise AssertionError(f"Outbound socket traffic forbidden offline: {event} -> {host!r}")


@pytest.fixture(scope="module", autouse=True)
def _install_loopback_audit_hook():
    global _AUDIT_INSTALLED
    if not _AUDIT_INSTALLED:
        sys.addaudithook(_loopback_only_audit)
        _AUDIT_INSTALLED = True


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

    def _forbidden_startfile(target):
        raise AssertionError(f"os.startfile must stay mocked and not launch: {target!r}")

    monkeypatch.setattr(os, "startfile", _forbidden_startfile, raising=False)
    monkeypatch.setattr(svc_mod.os, "startfile", _forbidden_startfile, raising=False)
    monkeypatch.setattr(desktop_api.os, "startfile", _forbidden_startfile, raising=False)

    monkeypatch.setattr(portable_core, "_wasapi", _FakeWasapiStream)


@pytest.fixture
def safe_portable_core(monkeypatch):
    endpoint = _FakeEndpoint(level=0.4, muted=False)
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


def _cmd(phrase: str, action: str = "say", target: str = "Готово.", enabled: bool = True) -> dict:
    return {"phrase": phrase, "action": action, "target": target, "enabled": enabled}


def _make_api(svc: AssistantServices) -> desktop_api.DesktopAPI:
    api = desktop_api.DesktopAPI()
    api._runtime = SimpleNamespace(
        services=svc,
        native=None,
        capture_lock=svc.lock,
        core=Mock(),
        pipeline=Mock(),
    )
    return api


# ---------------------------------------------------------------------------
# 1. Sprint 1.3 Constructor, Isolation, and Saving Russian Commands
# ---------------------------------------------------------------------------

def test_s13_constructor_default_provider_none_and_user_config_isolation(tmp_path):
    sig = inspect.signature(AssistantServices.__init__)
    assert "local" not in sig.parameters
    with pytest.raises(TypeError):
        AssistantServices(tmp_path, local=Mock())  # type: ignore[call-arg]

    assert DEFAULT["provider"] == "none"

    svc_default_root = AssistantServices()
    assert svc_default_root.root == tmp_path
    assert _APP_CONFIG_MOD.USER_CONFIG_FILE.parent == tmp_path
    assert voice_access.USER_CONFIG_FILE.parent == tmp_path
    assert svc_default_root.profile == DEFAULT
    assert svc_default_root.avatar == "2.5d"
    assert svc_default_root.avatar_model == "kujira"
    assert svc_default_root.commands == {normalize(EXAMPLE["phrase"]): EXAMPLE}


def test_save_russian_commands_all_actions_limits_and_desktop_api(tmp_path):
    dummy_exe = tmp_path / "Инструмент.exe"
    dummy_exe.write_text("placeholder-not-launched", encoding="utf-8")

    svc = AssistantServices(root=tmp_path)
    api = _make_api(svc)

    rows = [
        _cmd("Поздоровайся", "say", "Привет, я Астра!", True),
        _cmd("Включи Доту", "steam", "570", True),
        _cmd("Открой документацию", "url", "https://127.0.0.1:8080/docs", True),
        _cmd("Запусти инструмент", "app", str(dummy_exe), False),
    ]
    assert api.save_commands(rows) == {"ok": True}
    assert svc.path.is_file()
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith("tmp")] == []

    saved = api.get_commands()
    assert len(saved) == 4
    assert saved[0]["target"] == "Привет, я Астра!"
    assert saved[3]["enabled"] is False

    # Boundary: 200 commands, 100-char normalized phrase, 1024-char target succeed
    max_rows = [_cmd(f"команда {i}", "say", f"ответ {i}") for i in range(199)]
    max_rows.append(_cmd("  " + "а" * 100 + "! ", "say", "б" * 1024))
    assert api.save_commands(max_rows) == {"ok": True}
    assert len(svc.commands) == 200

    # Empty list is valid and clears commands explicitly
    assert api.save_commands([]) == {"ok": True}
    assert svc.commands == {}


# ---------------------------------------------------------------------------
# 2. Invalid Fields & Duplicate Russian Commands (Atomic Rejection)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "bad_rows",
    [
        "not-a-list",
        {"phrase": "привет", "action": "say", "target": "да", "enabled": True},
        [_cmd(f"команда {i}") for i in range(201)],
        ["not-a-dict"],
        [{"phrase": "нет поля", "action": "say", "target": "да"}],
        [{**_cmd("лишнее поле"), "extra": 1}],
        [{**_cmd("плохой флаг"), "enabled": "true"}],
        [{**_cmd("числовой флаг"), "enabled": 1}],
        [{**_cmd("число во фразе"), "phrase": 123}],
        [{**_cmd("пустая фраза"), "phrase": "   .! \r\n "}],
        [{**_cmd("длинная фраза"), "phrase": "я" * 101}],
        [{**_cmd("пустой target"), "target": "   "}],
        [{**_cmd("длинный target"), "target": "x" * 1025}],
        [{**_cmd("нул-байт"), "target": "привет\x00мир"}],
        [_cmd("плохое действие", "shell", "whoami")],
        [_cmd("стим ноль", "steam", "0")],
        [_cmd("стим минус", "steam", "-570")],
        [_cmd("стим с флагами", "steam", "570 -applaunch")],
        [_cmd("стим буквы", "steam", "dota2")],
        [_cmd("стим слишком длинный", "steam", "12345678901")],
        [_cmd("сайт js", "url", "javascript:alert(1)")],
        [_cmd("сайт file", "url", "file:///C:/Windows/win.ini")],
        [_cmd("сайт ftp", "url", "ftp://example.com/file")],
        [_cmd("сайт креды", "url", "https://user:pass@example.com")],
        [_cmd("сайт пробел", "url", "https://example.com/a b")],
        [_cmd("сайт бэкслеш", "url", r"https://example.com\path")],
        [_cmd("сайт без хоста", "url", "https://")],
        [_cmd("приложение относительный", "app", "notepad.exe")],
        [_cmd("приложение без диска", "app", r"\Windows\notepad.exe")],
        [_cmd("приложение unc", "app", r"\\server\share\app.exe")],
        [_cmd("приложение bat", "app", r"C:\temp\script.bat")],
        [_cmd("приложение cmd", "app", r"C:\temp\script.cmd")],
        [_cmd("приложение txt", "app", r"C:\temp\notes.txt")],
        [_cmd("приложение кавычки", "app", r'"C:\temp\app.exe"')],
        [_cmd("приложение pipe", "app", r"C:\temp\app.exe|calc")],
        [_cmd("приложение двоеточие", "app", r"C:\temp\app.exe:ads")],
        [_cmd("приложение аргументы", "app", r"C:\temp\app.exe --silent")],
    ],
)
def test_reject_invalid_command_fields_preserves_state(tmp_path, bad_rows):
    svc = AssistantServices(root=tmp_path)
    api = _make_api(svc)
    baseline = [_cmd("сохраненная команда", "say", "База")]
    assert api.save_commands(baseline) == {"ok": True}
    raw_before = svc.path.read_text("utf-8")

    with pytest.raises(ValueError):
        validate_commands(bad_rows)

    res = api.save_commands(bad_rows)
    assert "error" in res
    assert api.get_commands() == baseline
    assert svc.path.read_text("utf-8") == raw_before


@pytest.mark.parametrize(
    ("first_row", "second_row"),
    [
        (_cmd("открой почту", "say", "1"), _cmd("открой почту", "say", "2")),
        (_cmd("Хочу Играть", "steam", "570"), _cmd("  хочу   играть! ", "steam", "730")),
        (_cmd("проверка.", "say", "а"), _cmd("проверка!\r\n", "say", "б")),
        (_cmd("включи ёлку", "say", "1"), _cmd("включи елку", "say", "2")),
        (_cmd("Открой Отчёт", "say", "1"), _cmd("открой отчет!", "url", "https://127.0.0.1/report")),
    ],
)
def test_reject_duplicate_russian_commands_after_normalization(tmp_path, first_row, second_row):
    svc = AssistantServices(root=tmp_path)
    api = _make_api(svc)
    baseline = [_cmd("исходная", "say", "Ок")]
    assert api.save_commands(baseline) == {"ok": True}

    with pytest.raises(ValueError):
        validate_commands([first_row, second_row])

    res = api.save_commands([first_row, second_row])
    assert "error" in res
    assert api.get_commands() == baseline


# ---------------------------------------------------------------------------
# 3. Restart Persistence & Legacy Migration / Corrupt Disk Handling
# ---------------------------------------------------------------------------

def test_restart_persists_profile_avatar_and_russian_commands(tmp_path, monkeypatch):
    search_dir = tmp_path / "документы"
    search_dir.mkdir()
    app_exe = tmp_path / "мой_клиент.exe"
    app_exe.write_text("exe-stub", encoding="utf-8")

    svc = AssistantServices(root=tmp_path)
    profile = dict(
        DEFAULT,
        name="Алина",
        city="Казань",
        persona="Кратко и по делу",
        volume=65,
        memory=False,
        folder=str(search_dir),
    )
    commands = [
        _cmd("покажи статус", "say", "Системы в норме.", True),
        _cmd("выключенная команда", "say", "Не сработает.", False),
        _cmd("запусти клиента", "app", str(app_exe), True),
        _cmd("включи игру", "steam", "570", True),
        _cmd("открой локальный сайт", "url", "https://127.0.0.1:8080/docs", True),
    ]
    svc.save(profile=profile, commands=commands, avatar="2d")

    restarted = AssistantServices(root=tmp_path)
    assert (restarted.avatar, restarted.avatar_model) == ("2.5d", "kujira")
    assert restarted.profile == profile
    assert restarted.commands == {
        "покажи статус": commands[0],
        "выключенная команда": commands[1],
        "запусти клиента": commands[2],
        "включи игру": commands[3],
        "открой локальный сайт": commands[4],
    }
    assert restarted.action("Астра, покажи статус!", None) == "Системы в норме."
    assert restarted.action("выключенная команда", None) is None

    launched = []
    with patch.object(svc_mod.os, "startfile", lambda t: launched.append(t), create=True):
        assert restarted.action("запусти клиента", None) == "Готово."
        assert restarted.action("Астра, включи игру!", None) == "Готово."
        assert restarted.action("открой локальный сайт", None) == "Открытие сайтов отключено при автономном запуске."
        monkeypatch.setenv("ASTRA_OFFLINE", "0")
        assert restarted.action("открой локальный сайт", None) == "Готово."
    assert launched == [str(app_exe), "steam://rungameid/570", "https://127.0.0.1:8080/docs"]

    # Saving empty commands persists across restart (does not re-add EXAMPLE)
    restarted.save(commands=[])
    assert AssistantServices(root=tmp_path).commands == {}


def test_restart_migrates_legacy_local_provider_and_survives_corrupt_json(tmp_path):
    legacy_payload = {
        "profile": dict(DEFAULT, provider="local", model="qwen3-0.6b", name="Олег"),
        "commands": [_cmd("моя фраза", "say", "Сохранена")],
        "avatar": "2d",
    }
    (tmp_path / "desktop.json").write_text(json.dumps(legacy_payload, ensure_ascii=False), encoding="utf-8")

    migrated = AssistantServices(root=tmp_path)
    assert migrated.profile["provider"] == "none"
    assert migrated.profile["model"] == ""
    assert migrated.profile["name"] == "Олег"
    assert (migrated.avatar, migrated.avatar_model) == ("2.5d", "kujira")
    assert "моя фраза" in migrated.commands

    # Corrupt JSON does not crash startup and clears commands safely
    (tmp_path / "desktop.json").write_text("{corrupt", encoding="utf-8")
    corrupt = AssistantServices(root=tmp_path)
    assert corrupt.profile == DEFAULT
    assert corrupt.commands == {}


# ---------------------------------------------------------------------------
# 4. Refusal to Launch Unsuitable Files (mocked os.startfile)
# ---------------------------------------------------------------------------

def test_refuse_unsuitable_file_launch_validation_and_runtime(tmp_path):
    bad_files = {}
    for filename in ("notes.txt", "script.bat", "runner.cmd", "payload.ps1", "link.lnk", "noext"):
        p = tmp_path / filename
        p.write_text("not-an-exe", encoding="utf-8")
        bad_files[filename] = p

    dir_as_exe = tmp_path / "folder.exe"
    dir_as_exe.mkdir()
    missing_exe = tmp_path / "missing.exe"
    real_exe = tmp_path / "valid_app.exe"
    real_exe.write_text("exe-placeholder", encoding="utf-8")

    svc = AssistantServices(root=tmp_path)
    start_calls: list[str] = []

    with patch.object(svc_mod.os, "startfile", lambda target: start_calls.append(target), create=True):
        # 1) Non-.exe files on disk and paths with quotes/args/relative/UNC are rejected on save
        for bad_target in (
            *(str(p) for p in bad_files.values()),
            f"{real_exe} --silent",
            f'"{real_exe}"',
            f"{real_exe}:stream",
            "valid_app.exe",
            r"\\127.0.0.1\share\valid_app.exe",
        ):
            with pytest.raises(ValueError):
                svc.save(commands=[_cmd("запуск", "app", bad_target, True)])

        # 2) Syntactically valid .exe paths that are a directory or missing file fail safely at launch
        svc.save(
            commands=[
                _cmd("папка вместо файла", "app", str(dir_as_exe), True),
                _cmd("отсутствующий файл", "app", str(missing_exe), True),
                _cmd("временный файл", "app", str(real_exe), True),
                _cmd("отключенный файл", "app", str(real_exe), False),
            ]
        )
        assert svc.action("папка вместо файла", None) == "Файл программы не найден. Измените путь в командах."
        assert svc.action("отсутствующий файл", None) == "Файл программы не найден. Измените путь в командах."
        assert svc.action("отключенный файл", None) is None
        assert start_calls == []

        # 3) Existing enabled .exe calls mocked os.startfile; deleting it afterward blocks launch
        assert svc.action("временный файл", None) == "Готово."
        assert start_calls == [str(real_exe)]

        real_exe.unlink()
        assert svc.action("временный файл", None) == "Файл программы не найден. Измените путь в командах."
        assert start_calls == [str(real_exe)]

    # 4) OS error during os.startfile returns user-safe error string
    real_exe.write_text("corrupt-pe", encoding="utf-8")
    with patch.object(svc_mod.os, "startfile", Mock(side_effect=OSError("bad image")), create=True):
        assert svc.action("временный файл", None) == "Не удалось запустить. Проверьте установку приложения."

    # 5) Tampered desktop.json with .bat target is rejected on restart
    tampered = {
        "profile": DEFAULT,
        "commands": [_cmd("подмена", "app", str(bad_files["script.bat"]), True)],
        "avatar": "3d",
    }
    (tmp_path / "desktop.json").write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
    restarted = AssistantServices(root=tmp_path)
    assert restarted.commands == {}
    assert restarted.action("подмена", None) is None


# ---------------------------------------------------------------------------
# 5. Negation Phrases & Positive Local Actions (mocked PortableCore OS/WASAPI)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "negated",
    [
        "не ставь громкость на 50",
        "астра, не ставь громкость на тридцать пять",
        "громкость не 50",
        "поставь громкость не на 50",
        "нет, поставь громкость на 20",
        "отмени громкость 50",
        "не нужно звук на 40",
        "без звука 50",
        "ни в коем случае не ставь громкость на 70",
        "громкость 50, не надо",
        "не выключай звук",
        "астра, не отключай звук",
        "не включай звук",
        "не возвращай звук",
        "не делай громче",
        "не делай тише",
        "не сворачивай окна",
        "не сворачивай все окна",
        "не показывай рабочий стол",
        "не ставь на паузу",
        "не продолжай музыку",
        "не переключай трек",
        "не говори который час",
        "нет, выключи звук",
    ],
)
def test_negation_phrases_rejected_by_parse_volume_and_local_action(safe_portable_core, negated):
    core, endpoint, minimize_spy, keybd_spy = safe_portable_core
    assert parse_volume(negated) is None
    assert local_action(negated, core) is None
    assert endpoint.calls == []
    minimize_spy.assert_not_called()
    keybd_spy.assert_not_called()


def test_negation_phrases_do_not_trigger_custom_actions_or_tools(tmp_path, safe_portable_core):
    core, endpoint, minimize_spy, keybd_spy = safe_portable_core
    dummy_exe = tmp_path / "app.exe"
    dummy_exe.write_text("stub", encoding="utf-8")

    svc = AssistantServices(root=tmp_path)
    svc.save(
        profile=dict(DEFAULT, folder=str(tmp_path)),
        commands=[
            _cmd("хочу играть", "steam", "570", True),
            _cmd("открой почту", "url", "https://127.0.0.1/mail", True),
            _cmd("открой блокнот", "app", str(dummy_exe), True),
            _cmd("скажи привет", "say", "Привет!", True),
        ],
    )

    for phrase in (
        "не хочу играть",
        "астра, не хочу играть",
        "отмени хочу играть",
        "хочу играть не надо",
        "хочу играть?",
        "не открывай почту",
        "не открой почту",
        "не открывай блокнот",
        "не надо скажи привет",
    ):
        assert svc.action(phrase, core) is None
    assert endpoint.calls == []
    minimize_spy.assert_not_called()
    keybd_spy.assert_not_called()

    async def _check_tools():
        mem = SimpleNamespace(add=AsyncMock(), search=AsyncMock())
        emit = Mock()
        for tool_neg in (
            "не ищи файл app",
            "не показывай файл app",
            "астра, не запоминай мой секрет",
            "не надо запоминать это",
            "не спрашивай какая погода",
            "не ищи в интернете котиков",
            "не гугли ничего",
        ):
            assert await svc.tools(tool_neg, emit, mem, "user") is None
        mem.add.assert_not_called()
        emit.assert_not_called()

    asyncio.run(_check_tools())


def test_positive_local_action_with_mocked_portable_core(safe_portable_core):
    core, endpoint, minimize_spy, keybd_spy = safe_portable_core

    assert local_action("Астра", core) == "Слушаю."
    assert local_action("Который час?", core).startswith("Сейчас ")

    assert local_action("Астра, поставь громкость на тридцать пять процентов", core) == "Готово."
    assert endpoint.level == pytest.approx(0.35)

    assert local_action("сделай громче", core) == "Готово."
    assert endpoint.level == pytest.approx(0.40)

    endpoint.level = 0.02
    assert local_action("тише", core) == "Готово."
    assert endpoint.level == 0.0

    assert local_action("выключи звук", core) == "Готово."
    assert endpoint.muted is True
    assert local_action("верни звук", core) == "Готово."
    assert endpoint.muted is False

    assert local_action("сверни все окна", core) == "Готово."
    minimize_spy.assert_called_once()

    assert local_action("следующий трек", core) == "Готово."
    assert local_action("предыдущий трек", core) == "Готово."
    assert [c.args[0] for c in keybd_spy.call_args_list] == [0xB0, 0xB0, 0xB1, 0xB1]


# ---------------------------------------------------------------------------
# 6. File Search (find_files, AssistantServices.tools, Pipeline privacy)
# ---------------------------------------------------------------------------

def test_find_files_russian_matching_exclusions_limits_and_home_isolation(tmp_path, monkeypatch):
    docs = tmp_path / "Документы"
    nested = docs / "Проекты"
    nested.mkdir(parents=True)
    match1 = docs / "Договор_2026.pdf"
    match2 = nested / "Список_задач.txt"
    match1.write_text("1", encoding="utf-8")
    match2.write_text("2", encoding="utf-8")

    # Trap files in hidden/excluded folders that must NEVER be returned
    for excluded in (".git", ".hidden", "appdata", "node_modules", "windows", "target", "__pycache__"):
        d = tmp_path / excluded
        d.mkdir()
        (d / "договор_ловушка.txt").write_text("trap", encoding="utf-8")

    assert find_files("ДОГОВОР", folder=str(tmp_path)) == [str(match1)]
    assert find_files("список", folder=str(tmp_path)) == [str(match2)]
    assert find_files("", folder=str(tmp_path)) == []
    assert find_files("   ", folder=str(tmp_path)) == []
    assert find_files("а" * 181, folder=str(tmp_path)) == []
    assert find_files("договор", folder=str(tmp_path / "missing_dir")) == []
    with pytest.raises(ValueError):
        find_files("договор", folder="relative/path")

    # Limit enforcement
    many = tmp_path / "many"
    many.mkdir()
    for i in range(12):
        (many / f"отчет_{i:02d}.txt").write_text("x", encoding="utf-8")
    assert len(find_files("отчет", folder=str(many))) == 8
    assert len(find_files("отчет", folder=str(many), limit=3)) == 3

    # Default folder="" falls back to Path.home() -> isolated to tmp_path
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: docs))
    assert find_files("договор", folder="") == [str(match1)]

    # Symlinks and junctions must be skipped
    fake_entries = [
        SimpleNamespace(
            name="symlink_договор.txt",
            path=str(docs / "symlink_договор.txt"),
            is_symlink=lambda: True,
            is_junction=lambda: False,
            is_dir=lambda follow_symlinks=False: False,
            is_file=lambda follow_symlinks=False: True,
        ),
        SimpleNamespace(
            name="junction_dir",
            path=str(docs / "junction_dir"),
            is_symlink=lambda: False,
            is_junction=lambda: True,
            is_dir=lambda follow_symlinks=False: True,
            is_file=lambda follow_symlinks=False: False,
        ),
        SimpleNamespace(
            name="реальный_договор.txt",
            path=str(docs / "реальный_договор.txt"),
            is_symlink=lambda: False,
            is_junction=lambda: False,
            is_dir=lambda follow_symlinks=False: False,
            is_file=lambda follow_symlinks=False: True,
        ),
    ]

    @contextmanager
    def _fake_scandir(_base):
        yield fake_entries

    monkeypatch.setattr(svc_mod.os, "scandir", _fake_scandir)
    assert find_files("договор", folder=str(docs)) == [str(docs / "реальный_договор.txt")]


def test_tools_and_pipeline_file_search_keeps_paths_off_tts(tmp_path):
    search_dir = tmp_path / "файлы"
    search_dir.mkdir()
    target = search_dir / "договор_аренды.docx"
    target.write_text("doc", encoding="utf-8")

    svc = AssistantServices(root=tmp_path)
    svc.save(profile=dict(DEFAULT, folder=str(search_dir)))

    async def _run():
        mem = SQLiteMemory(tmp_path / "mem.sqlite")
        spoken: list[str] = []

        class FakeTTS:
            async def synthesize_stream(self, text, emotion, voice):
                spoken.append(text)
                if False:
                    yield PcmChunk(b"", 24000)

        core = Mock()
        pipe = Pipeline(core, None, FakeTTS(), svc, mem, fast_path=svc.action, services=svc)
        await pipe.run("t1", 1, text="Астра, найди файл договор.")
        done = json.loads(core.publish.call_args.args[0])
        assert done["type"] == "chat.done"
        assert str(target) in done["text"]
        assert spoken == ["Нашла файлы"]

        spoken.clear()
        core.publish.reset_mock()
        await pipe.run("t2", 2, text="покажи файл несуществующий_документ")
        done2 = json.loads(core.publish.call_args.args[0])
        assert "ничего не найдено" in done2["text"]
        assert spoken == ["В выбранной папке за время поиска ничего не найдено."]

    asyncio.run(_run())


# ---------------------------------------------------------------------------
# 7. Offline Blocking of All External Requests (+ Loopback-Only Audit Hook)
# ---------------------------------------------------------------------------

def test_offline_blocks_all_external_requests_without_network(tmp_path, monkeypatch):
    # Confirm the audit hook itself catches any non-loopback attempt
    # (another test module may register its own loopback-only hook earlier in the same process).
    with pytest.raises(AssertionError, match=r"Outbound DNS lookup forbidden|Blocked non-loopback DNS lookup"):
        socket.getaddrinfo("example.com", 443)

    svc = AssistantServices(root=tmp_path)
    svc.save(
        profile=dict(
            DEFAULT,
            city="Москва",
            auto_city=True,
            web=True,
            provider="openai",
            model="gpt-4o-mini",
            mcp_url="https://example.com/mcp",
            mcp_tools="search",
        ),
        commands=[_cmd("открой новости", "url", "https://example.org", True)],
    )
    api = _make_api(svc)
    core = Mock()

    # 1) Custom URL command blocked offline without os.startfile
    assert svc.action("открой новости", core) == "Открытие сайтов отключено при автономном запуске."

    # 2) DesktopAPI external actions blocked offline
    assert api.open_source("https://example.org") is False
    assert "error" in api.get_weather()
    assert "error" in api.set_ai_key("openai", "sk-offline-dummy")
    assert "error" in api.list_models("openai")
    assert api.mcp_request("search", {}) == {"error": "Для удалённого MCP разрешите интернет."}

    # 3) Direct weather, web search, cloud stream, and cloud_ai blocked offline
    async def _check_async():
        with pytest.raises(AssistantError):
            await weather(svc.profile)
        with pytest.raises(AssistantError):
            await svc.tools("Астра, какая сейчас погода?", Mock(), None, "user")
        for query in ("найди в интернете байкал", "поищи в интернете новости", "загугли python"):
            with pytest.raises(AssistantError):
                await svc.tools(query, Mock(), None, "user")
        with pytest.raises(AssistantError, match="Автономный режим"):
            async for _ in svc.stream("Привет", "chat", []):
                pass
        with pytest.raises(cloud_ai.CloudAIError, match="offline"):
            await cloud_ai.search("байкал")
        with pytest.raises(cloud_ai.CloudAIError, match="offline"):
            await cloud_ai.models("openai", "sk-offline-dummy")

        # Pipeline emits error events offline and makes zero network calls
        mem = SQLiteMemory(tmp_path / "offline_pipe.sqlite")
        tts = Mock()
        pipe = Pipeline(core, None, tts, svc, mem, fast_path=svc.action, services=svc)
        for idx, msg in enumerate(("какая погода", "загугли астра", "кто первый вышел в космос")):
            core.publish.reset_mock()
            await pipe.run(f"off{idx}", idx + 1, text=msg)
            events = [json.loads(c.args[0]) for c in core.publish.call_args_list]
            assert any(ev["type"] == "error" for ev in events)

    asyncio.run(_check_async())

    # 4) Even with ASTRA_OFFLINE=0, web=False blocks weather/search/open_source/remote MCP and provider='none' blocks chat
    monkeypatch.setenv("ASTRA_OFFLINE", "0")
    svc.save(profile=dict(svc.profile, web=False, provider="none", model=""))
    assert api.open_source("https://example.org") is False
    assert api.mcp_request("search", {}) == {"error": "Для удалённого MCP разрешите интернет."}

    async def _check_web_false():
        with pytest.raises(AssistantError):
            await weather(svc.profile)
        with pytest.raises(AssistantError):
            await svc.tools("загугли байкал", Mock(), None, "user")
        with pytest.raises(AssistantError, match="облачную модель"):
            async for _ in svc.stream("Привет", "chat", []):
                pass

    asyncio.run(_check_web_false())


# ---------------------------------------------------------------------------
# 8. Confirmed Sprint 1.3 Defects in Target Scope (Explicit Regression Tests)
# ---------------------------------------------------------------------------

def test_defect_portable_core_media_control_pause_and_play(safe_portable_core):
    """HYD-DEF-01 [P2] (app/portable_core.py:343-351 vs app/pipeline.py:126-130):
    local_action passes 'pause'/'play', but PortableCore.media_control only maps next/previous/toggle.
    """
    core, _endpoint, _minimize_spy, keybd_spy = safe_portable_core
    pause_res = local_action("Астра, пауза", core)
    play_res = local_action("продолжи музыку", core)
    assert pause_res == "Готово." and play_res == "Готово.", (
        f"HYD-DEF-01: PortableCore.media_control rejected pause/play: "
        f"pause={pause_res!r}, play={play_res!r}, calls={keybd_spy.call_args_list!r}"
    )


def test_defect_find_files_must_match_yo_and_ye(tmp_path):
    """HYD-DEF-02 [P2] (app/assistant_services.py:94-119 vs normalize():44-45):
    find_files does not fold 'ё' -> 'е', missing 'отчёт_2026.docx' when queried as 'отчет'.
    """
    report_file = tmp_path / "отчёт_2026.docx"
    report_file.write_text("ok", encoding="utf-8")
    matches = find_files("отчет", folder=str(tmp_path))
    assert matches == [str(report_file)], (
        f"HYD-DEF-02: find_files('отчет') missed {report_file.name!r} due to missing ё->е folding"
    )


def test_defect_tools_must_accept_latin_wake_words_astra_and_jarvis(tmp_path):
    """HYD-DEF-03 [P2] (app/assistant_services.py:243 vs 225, app/pipeline.py:111):
    AssistantServices.tools strips only 'астра|джарвис' and ignores 'Astra'/'Jarvis'.
    """
    f = tmp_path / "отчет.txt"
    f.write_text("ok", encoding="utf-8")
    svc = AssistantServices(root=tmp_path)
    svc.save(profile=dict(DEFAULT, folder=str(tmp_path)))

    res = asyncio.run(svc.tools("Astra, найди файл отчет", Mock(), None, "user"))
    assert res is not None and str(f) in res[1], (
        f"HYD-DEF-03: AssistantServices.tools ignored Latin wake word 'Astra': res={res!r}"
    )
