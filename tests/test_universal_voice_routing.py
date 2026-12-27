"""Universal voice routing tests for arbitrary installed/open apps & active-window actions.

Uses a mocked pc_app_discovery module so tests never depend on which apps are
installed on the host machine and never execute real desktop input or launches.
"""
from __future__ import annotations

from pathlib import Path
import sys
import types

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astra_assistant.app import pc_apps, pc_live
from astra_assistant.app.pc_apps import AppPlan, find_installed_app, parse_app_plan

_CATALOG = [
    {
        "name": "Spotify",
        "aliases": ("spotify", "спотифай", "спотифае", "спотифая"),
        "exe": r"C:\Fake\Spotify\Spotify.exe",
        "stem": "spotify",
        "launch": [r"C:\Fake\Spotify\Spotify.exe"],
    },
    {
        "name": "OBS Studio",
        "aliases": ("obs", "obs studio", "обс"),
        "exe": r"C:\Fake\OBS\obs64.exe",
        "stem": "obs64",
        "launch": [r"C:\Fake\OBS\obs64.exe"],
    },
    {
        "name": "Microsoft Word",
        "aliases": ("word", "ворд", "microsoft word"),
        "exe": r"C:\Fake\Office\WINWORD.EXE",
        "stem": "winword",
        "launch": [r"C:\Fake\Office\WINWORD.EXE"],
    },
    {
        "name": "Microsoft Excel",
        "aliases": ("excel", "эксель", "microsoft excel"),
        "exe": r"C:\Fake\Office\EXCEL.EXE",
        "stem": "excel",
        "launch": [r"C:\Fake\Office\EXCEL.EXE"],
    },
    {
        "name": "Microsoft PowerPoint",
        "aliases": ("powerpoint", "пауэрпоинт", "microsoft powerpoint"),
        "exe": r"C:\Fake\Office\POWERPNT.EXE",
        "stem": "powerpnt",
        "launch": [r"C:\Fake\Office\POWERPNT.EXE"],
    },
    {
        "name": "VS Code",
        "aliases": ("vs code", "vscode", "code", "вс код"),
        "exe": r"C:\Fake\VSCode\Code.exe",
        "stem": "code",
        "launch": [r"C:\Fake\VSCode\Code.exe"],
    },
    {
        "name": "Blender",
        "aliases": ("blender", "блендер"),
        "exe": r"C:\Fake\Blender\blender.exe",
        "stem": "blender",
        "launch": [r"C:\Fake\Blender\blender.exe"],
    },
    {
        "name": "Obsidian",
        "aliases": ("obsidian", "обсидиан"),
        "exe": r"C:\Fake\Obsidian\Obsidian.exe",
        "stem": "obsidian",
        "launch": [r"C:\Fake\Obsidian\Obsidian.exe"],
    },
    {
        "name": "VLC",
        "aliases": ("vlc", "влс"),
        "exe": r"C:\Fake\VLC\vlc.exe",
        "stem": "vlc",
        "launch": [r"C:\Fake\VLC\vlc.exe"],
    },
]


def _fake_resolve(name: str):
    key = name.strip().casefold().replace("ё", "е")
    for entry in _CATALOG:
        if key == entry["name"].casefold() or key in entry["aliases"]:
            return dict(entry)
    return None


def _fake_match_open(name: str, rows: list[dict]):
    entry = _fake_resolve(name)
    if not entry:
        return []
    return [r for r in rows if r["app"].casefold().removesuffix(".exe") == entry["stem"]]


@pytest.fixture(autouse=True)
def mock_discovery(monkeypatch):
    mod = types.ModuleType("astra_assistant.app.pc_app_discovery")
    mod.resolve_installed_app = _fake_resolve
    mod.match_open_window_app = _fake_match_open
    monkeypatch.setitem(sys.modules, "astra_assistant.app.pc_app_discovery", mod)
    monkeypatch.setattr(pc_apps, "_app_paths_from_registry", lambda name: None)
    return mod


# ---------------------------------------------------------------------------
# 1. Arbitrary installed app launch / switch / close / discovery fallback
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("phrase,expected_app", [
    ("Открой Spotify", "Spotify"),
    ("Запусти OBS Studio", "OBS Studio"),
    ("Перейди в VS Code", "VS Code"),
    ("Переключись на Blender", "Blender"),
    ("Активируй Obsidian", "Obsidian"),
    ("Открой VLC", "VLC"),
])
def test_universal_app_activate(phrase, expected_app):
    plan = parse_app_plan(phrase)
    assert isinstance(plan, AppPlan)
    assert plan.kind == "activate"
    assert plan.app == expected_app
    assert plan.allow_title_change is True
    assert pc_live.natural_request(phrase) is not None


@pytest.mark.parametrize("phrase,expected_app", [
    ("Закрой Spotify", "Spotify"),
    ("Закрой OBS", "OBS Studio"),
    ("Закрой VLC", "VLC"),
    ("Закрой Blender", "Blender"),
    ("Закрой окно My Custom App", "My Custom App"),
])
def test_universal_app_close(phrase, expected_app):
    plan = parse_app_plan(phrase)
    assert plan is not None
    assert plan.kind == "close"
    assert plan.app == expected_app
    assert plan.confirm is True
    assert pc_live.natural_request(phrase) is not None


def test_find_installed_app_and_open_window_match_use_discovery():
    assert find_installed_app("Spotify") == [r"C:\Fake\Spotify\Spotify.exe"]
    assert find_installed_app("OBS Studio") == [r"C:\Fake\OBS\obs64.exe"]
    assert find_installed_app("cmd") is None
    rows = [
        {"id": 1, "app": "obs64.exe", "title": "OBS 30"},
        {"id": 2, "app": "Spotify.exe", "title": "Music"},
    ]
    assert pc_live.candidates(rows, "OBS") == [rows[0]]
    assert pc_live.candidates(rows, "спотифай") == [rows[1]]


def test_discovery_import_error_fails_gracefully(monkeypatch):
    monkeypatch.setitem(sys.modules, "astra_assistant.app.pc_app_discovery", None)
    assert pc_apps._resolve_installed_app("Spotify") is None
    assert pc_apps._match_open_window_app("Spotify", []) == []
    assert parse_app_plan("Открой Spotify") is None


# ---------------------------------------------------------------------------
# 2. Universal compound & targeted commands
# ---------------------------------------------------------------------------

def test_universal_compound_open_then_action():
    for phrase, expected_target, expected_query in (
        ("Открой Word и создай новый документ", "Word", "создай новый документ"),
        ("Открой OBS и начни запись", "OBS Studio", "начни запись"),
        ("Открой VS Code и найди файл", "VS Code", "найди файл"),
        ("Запусти VLC, затем останови воспроизведение", "VLC", "останови воспроизведение"),
    ):
        assert pc_live.natural_request(phrase) is not None, phrase
        req = pc_live.parse_request(phrase)
        assert req.launch is not None, phrase
        assert req.target == expected_target, phrase
        assert req.query == expected_query, phrase


def test_universal_targeted_in_app_commands():
    for phrase, expected_target, expected_query in (
        ("В OBS нажми кнопку Начать запись", "OBS Studio", "нажми кнопку Начать запись"),
        ("В Spotify включи паузу", "Spotify", "включи паузу"),
        ("В Excel выдели первый столбец", "Excel", "выдели первый столбец"),
        ("В VS Code найди файл", "VS Code", "найди файл"),
        ("В PowerPoint покажи слайд", "PowerPoint", "покажи слайд"),
    ):
        assert pc_live.natural_request(phrase) is not None, phrase
        req = pc_live.parse_request(phrase)
        assert req.target == expected_target, phrase
        assert req.query == expected_query, phrase


# ---------------------------------------------------------------------------
# 3. Universal active-window commands
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("phrase,expected_kind,expected_keys,expected_query,expected_confirm,expected_title", [
    ("сохрани файл", "steps", ["ctrl", "s"], "", True, False),
    ("сохрани документ", "steps", ["ctrl", "s"], "", True, False),
    ("сохрани", "steps", ["ctrl", "s"], "", True, False),
    ("отмени последнее действие", "steps", ["ctrl", "z"], "", False, False),
    ("отмени действие", "steps", ["ctrl", "z"], "", False, False),
    ("повтори действие", "steps", ["ctrl", "y"], "", False, False),
    ("верни действие", "steps", ["ctrl", "y"], "", False, False),
    ("скопируй это", "steps", ["ctrl", "c"], "", False, False),
    ("скопируй текст", "steps", ["ctrl", "c"], "", False, False),
    ("скопируй выделенный текст", "steps", ["ctrl", "c"], "", False, False),
    ("вставь сюда", "steps", ["ctrl", "v"], "", True, False),
    ("вставь текст", "steps", ["ctrl", "v"], "", True, False),
    ("вставь из буфера", "steps", ["ctrl", "v"], "", True, False),
    ("сделай на весь экран", "steps", ["f11"], "", False, True),
    ("на весь экран", "steps", ["f11"], "", False, True),
    ("полноэкранный режим", "steps", ["f11"], "", False, True),
    ("выйди из полноэкранного режима", "steps", ["f11"], "", False, True),
    ("разверни окно", "window_state", None, "maximize", False, False),
    ("разверни текущее окно", "window_state", None, "maximize", False, False),
    ("сверни окно", "window_state", None, "minimize", False, False),
    ("сверни это окно", "window_state", None, "minimize", False, False),
    ("восстанови окно", "window_state", None, "restore", False, False),
    ("восстанови размер окна", "window_state", None, "restore", False, False),
    ("закрой текущее окно", "close", None, "", True, False),
    ("закрой это окно", "close", None, "", True, False),
    ("закрой активное окно", "close", None, "", True, False),
])
def test_universal_active_window_commands(
    phrase, expected_kind, expected_keys, expected_query, expected_confirm, expected_title,
):
    plan = parse_app_plan(phrase)
    assert plan is not None, phrase
    assert plan.kind == expected_kind
    assert plan.confirm is expected_confirm
    assert plan.allow_title_change is expected_title
    if expected_keys is not None:
        assert plan.actions == ({"action": "key", "keys": expected_keys},)
    else:
        assert plan.query == expected_query
    assert pc_live.natural_request(phrase) is not None


def test_window_state_for_named_app():
    p_max = parse_app_plan("разверни Chrome")
    assert p_max is not None and p_max.kind == "window_state" and p_max.app == "chrome" and p_max.query == "maximize"
    p_min = parse_app_plan("сверни OBS")
    assert p_min is not None and p_min.kind == "window_state" and p_min.app == "OBS Studio" and p_min.query == "minimize"


# ---------------------------------------------------------------------------
# 4. Negative chat safety tests
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("phrase", [
    "Открой секрет",
    "Открой секрет успеха",
    "Открой душу",
    "Открой глаза",
    "Закрой дверь",
    "Закрой тему",
    "Закрой вопрос",
    "В комнате найди ключ",
    "В комнате найди книгу",
    "В теории покажи пример",
    "В жизни сделай выбор",
    "Сколько планет в Солнечной системе?",
    "Объясни, как работает Git",
    "Сверни все окна",
    "Сверни окна",
    "Отмени",
    "Стоп",
])
def test_ordinary_chat_and_global_local_actions_not_hijacked(phrase):
    assert parse_app_plan(phrase) is None, phrase
    assert pc_live.natural_request(phrase) is None, phrase
