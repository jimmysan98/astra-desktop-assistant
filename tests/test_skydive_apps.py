"""Unit & integration tests for Skydive Browser/Discord commands and safe app discovery.

Strict isolation: uses only tmp_path, FakeDesktop, and mocked env vars.
Never sends real input, launches real applications, or touches the network.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
import os
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

from PIL import Image
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astra_assistant.app import attachments, desktop_intents, pc_apps, pc_commands, pc_live
from astra_assistant.app.assistant_services import AssistantServices
from astra_assistant.app.pc_apps import (
    AppPlan,
    find_app_executable,
    is_browser_exe,
    is_discord_exe,
    normalize_voice_command,
    parse_app_plan,
    validate_http_url,
)
from astra_assistant.app.pc_commands import ControlError, label_target, parse_action, parse_model, validate


class _FakeDesktop:
    def __init__(self, rows, active):
        self.rows = list(rows)
        self.active = active
        self.events = []
        self.image = Image.new("RGB", (800, 600), "white")
        self.captures = 0
        self.point = Mock()

    def foreground(self):
        return self.active

    def windows(self, *, only=None):
        return [r for r in self.rows if only is None or r["id"] == only]

    @contextmanager
    def watch(self, cancel):
        yield

    def begin_task(self, ids, cancel):
        self.focus(ids[0], cancel)

    def check(self, hwnd, cancel):
        if cancel.is_set():
            raise InterruptedError
        if hwnd != self.active:
            raise ControlError("Окно изменилось")

    def focus(self, hwnd, cancel, *, source=None):
        if cancel.is_set():
            raise InterruptedError
        self.active = hwnd
        self.events.append(("focus", hwnd))

    def field(self, hwnd):
        return 1

    def area(self, hwnd):
        return 0, 0, 800, 600

    def capture(self, hwnd, cancel):
        self.check(hwnd, cancel)
        self.captures += 1
        return self.image.copy(), self.area(hwnd)

    def perform(self, action, hwnd, area, cancel):
        self.check(hwnd, cancel)
        self.events.append(("perform", hwnd, action))


@pytest.fixture
def live_env(tmp_path, monkeypatch):
    monkeypatch.setenv("ASTRA_OFFLINE", "1")
    svc = AssistantServices(tmp_path)
    svc.profile.update(volume=0)
    svc.pc.live = pc_live.LiveDesktop()
    driver = _FakeDesktop(
        rows=[
            dict(id=10, pid=1, title="New Tab", app="msedge.exe"),
            dict(id=20, pid=2, title="Discord", app="Discord.exe"),
            dict(id=30, pid=3, title="Notes", app="notepad.exe"),
        ],
        active=10,
    )
    svc.pc.driver_factory = lambda: driver
    reviews = []

    def emit(kind, **data):
        if kind == "pc.review":
            reviews.append(data)
            svc.pc.resolve(data["token"], 0)

    return SimpleNamespace(svc=svc, driver=driver, emit=emit, reviews=reviews)


# ---------------------------------------------------------------------------
# 1. Executable classifiers & path discovery
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("exe,expected", [
    ("msedge.exe", True),
    ("C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe", True),
    ("firefox", True),
    ("brave.exe", True),
    ("opera.exe", True),
    ("vivaldi.exe", True),
    ("browser.exe", True),
    ("yandex.exe", True),
    ("Discord.exe", False),
    ("notepad.exe", False),
    ("", False),
])
def test_is_browser_exe(exe, expected):
    assert is_browser_exe(exe) is expected


@pytest.mark.parametrize("exe,expected", [
    ("Discord.exe", True),
    ("discord", True),
    ("DiscordPTB.exe", True),
    ("DiscordCanary.exe", True),
    ("C:\\Users\\u\\AppData\\Local\\Discord\\app-1.0.9163\\Discord.exe", True),
    ("chrome.exe", False),
    ("notepad.exe", False),
    ("", False),
])
def test_is_discord_exe(exe, expected):
    assert is_discord_exe(exe) is expected


def test_find_app_executable_isolated(tmp_path, monkeypatch):
    local_app = tmp_path / "LocalAppData"
    app_data = tmp_path / "AppData"
    prog = tmp_path / "ProgramFiles"
    prog86 = tmp_path / "ProgramFilesX86"
    for p in (local_app, app_data, prog, prog86):
        p.mkdir()

    monkeypatch.setenv("LOCALAPPDATA", str(local_app))
    monkeypatch.setenv("APPDATA", str(app_data))
    monkeypatch.setenv("ProgramFiles", str(prog))
    monkeypatch.setenv("ProgramFiles(x86)", str(prog86))

    assert find_app_executable("discord") is None
    assert find_app_executable("chrome") is None
    assert find_app_executable("edge") is None
    assert find_app_executable("firefox") is None
    assert find_app_executable("telegram") is None
    assert find_app_executable("cmd") is None
    assert find_app_executable("powershell") is None
    assert find_app_executable("C:\\Windows\\System32\\cmd.exe") is None

    # Discord: newest app-* version when Update.exe is absent.
    old_dc = local_app / "Discord" / "app-1.0.9" / "Discord.exe"
    new_dc = local_app / "Discord" / "app-1.0.12" / "Discord.exe"
    old_dc.parent.mkdir(parents=True)
    new_dc.parent.mkdir(parents=True)
    old_dc.write_text("old", encoding="utf-8")
    new_dc.write_text("new", encoding="utf-8")
    assert find_app_executable("discord") == [str(new_dc)]

    # Discord: Update.exe takes priority.
    upd = local_app / "Discord" / "Update.exe"
    upd.write_text("upd", encoding="utf-8")
    assert find_app_executable("discord") == [str(upd), "--processStart", "Discord.exe"]

    # Chrome, Edge, Firefox, Telegram.
    chrome = local_app / "Google" / "Chrome" / "Application" / "chrome.exe"
    chrome.parent.mkdir(parents=True)
    chrome.write_text("chrome", encoding="utf-8")
    assert find_app_executable("chrome") == [str(chrome)]

    edge = prog86 / "Microsoft" / "Edge" / "Application" / "msedge.exe"
    edge.parent.mkdir(parents=True)
    edge.write_text("edge", encoding="utf-8")
    assert find_app_executable("edge") == [str(edge)]

    ff = prog / "Mozilla Firefox" / "firefox.exe"
    ff.parent.mkdir(parents=True)
    ff.write_text("ff", encoding="utf-8")
    assert find_app_executable("firefox") == [str(ff)]

    tg = app_data / "Telegram Desktop" / "Telegram.exe"
    tg.parent.mkdir(parents=True)
    tg.write_text("tg", encoding="utf-8")
    assert find_app_executable("telegram") == [str(tg)]

    # Directory named chrome.exe must not be returned as executable.
    chrome_dir = prog / "Google" / "Chrome" / "Application" / "chrome.exe"
    chrome_dir.mkdir(parents=True)
    assert find_app_executable("chrome") == [str(chrome)]


# ---------------------------------------------------------------------------
# 2. Voice normalization & quote protection
# ---------------------------------------------------------------------------

def test_normalize_voice_command_preserves_quotes_and_typing():
    assert normalize_voice_command("открой дискорт") == "открой дискорд"
    assert normalize_voice_command("открой ютуп") == "открой ютуб"
    assert normalize_voice_command("зайди на гит хаб") == "зайди на гитхаб"
    assert normalize_voice_command("открой фаер фокс") == "открой фаерфокс"
    assert normalize_voice_command("открой в кладку 2") == "открой вкладку 2"
    # Quoted text MUST stay untouched byte-for-byte.
    assert normalize_voice_command("найди на странице «дискорт ютуп гит хаб»") == (
        "найди на странице «дискорт ютуп гит хаб»"
    )
    assert normalize_voice_command("напечатай «ютуп дискорт»") == "напечатай «ютуп дискорт»"
    # Unquoted typing payloads MUST stay untouched.
    assert normalize_voice_command("напечатай дискорт ютуп") == "напечатай дискорт ютуп"
    assert normalize_voice_command("в блокноте напиши дискорт") == "в блокноте напиши дискорт"
    # Ambiguous/unclosed quotes left untouched for downstream validation.
    assert normalize_voice_command("открой «ютуп") == "открой «ютуп"


# ---------------------------------------------------------------------------
# 3. Activation & Browser URL/search/tab/page plans
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("query,expected_app", [
    ("открой дискорд", "discord"),
    ("перейди в дискорд", "discord"),
    ("переключись на дискорд", "discord"),
    ("открой хром", "chrome"),
    ("перейди в хром", "chrome"),
    ("открой эдж", "edge"),
    ("перейди в эдж", "edge"),
    ("открой фаерфокс", "firefox"),
    ("перейди в фаерфокс", "firefox"),
    ("открой браузер", "браузер"),
    ("перейди в браузер", "браузер"),
    ("открой телеграм", "telegram"),
    ("открой дискорт", "discord"),
])
def test_activate_plans(query, expected_app):
    plan = parse_app_plan(query)
    assert isinstance(plan, AppPlan)
    assert plan.kind == "activate"
    assert plan.app == expected_app
    assert plan.allow_title_change is True
    assert plan.actions == ()
    assert plan.summary


@pytest.mark.parametrize("query,expected_url,lead_key,active_app,expected_app", [
    ("открой ютуб", "https://www.youtube.com", "t", "msedge.exe", None),
    ("открой ютуб", "https://www.youtube.com", "t", "notepad.exe", "браузер"),
    ("открой гугл", "https://www.google.com", "t", "chrome.exe", None),
    ("зайди на github.com", "https://github.com", "t", "chrome.exe", None),
    ("открой гитхаб", "https://github.com", "t", None, "браузер"),
    ("открой википедия", "https://ru.wikipedia.org", "t", "chrome.exe", None),
    ("открой яндекс", "https://ya.ru", "t", "chrome.exe", None),
    ("открой твич", "https://www.twitch.tv", "t", "chrome.exe", None),
    ("открой реддит", "https://www.reddit.com", "t", "chrome.exe", None),
    ("открой вконтакте", "https://vk.com", "t", "chrome.exe", None),
    ("открой вк", "https://vk.com", "t", "chrome.exe", None),
    ("открой чатгпт", "https://chatgpt.com", "t", "chrome.exe", None),
    ("открой веб телеграм", "https://web.telegram.org", "t", "chrome.exe", None),
    ("перейди на example.com", "https://example.com", "t", "msedge.exe", None),
    ("открой сайт example.org/docs", "https://example.org/docs", "t", "msedge.exe", None),
    ("открой http://127.0.0.1:8123/page", "http://127.0.0.1:8123/page", "t", "msedge.exe", None),
    ("открой localhost:3000/app", "http://localhost:3000/app", "t", "msedge.exe", None),
    ("открой в новой вкладке youtube", "https://www.youtube.com", "t", "msedge.exe", None),
    ("открой youtube в новой вкладке", "https://www.youtube.com", "t", "msedge.exe", None),
    ("в браузере открой github.com", "https://github.com", "t", "notepad.exe", "браузер"),
    ("в хроме открой ютуб", "https://www.youtube.com", "t", "msedge.exe", "chrome"),
    ("открой в браузере ютуб", "https://www.youtube.com", "t", "notepad.exe", "браузер"),
    ("открой example.com в текущей вкладке", "https://example.com", "l", "msedge.exe", None),
])
def test_browser_url_plans(query, expected_url, lead_key, active_app, expected_app):
    plan = parse_app_plan(query, active_app=active_app)
    assert plan is not None
    assert plan.kind == "url"
    assert plan.url == expected_url
    assert plan.app == expected_app
    assert plan.allow_title_change is True
    assert plan.open_in_new_tab is (lead_key == "t")
    assert plan.confirm is False
    assert plan.actions == (
        {"action": "key", "keys": ["ctrl", lead_key]},
        {"action": "type", "text": expected_url},
        {"action": "key", "keys": ["enter"]},
    )


@pytest.mark.parametrize("query,expected_q", [
    ("найди в браузере python asyncio", "python asyncio"),
    ("поищи в гугле погода москва", "погода москва"),
    ("загугли fastapi tutorial", "fastapi tutorial"),
    ("в браузере найди «pytest fixtures»", "pytest fixtures"),
    ("найди котиков в браузере", "котиков"),
    ("поищи новости в хроме", "новости"),
])
def test_browser_search_plans(query, expected_q):
    plan = parse_app_plan(query, active_app="msedge.exe")
    assert plan is not None
    assert plan.kind == "search"
    assert plan.query == expected_q
    assert plan.url.startswith("https://www.google.com/search?q=")
    assert plan.allow_title_change is True
    assert plan.confirm is False
    assert plan.actions[0] == {"action": "key", "keys": ["ctrl", "t"]}
    assert plan.actions[1] == {"action": "type", "text": plan.url}
    assert plan.actions[2] == {"action": "key", "keys": ["enter"]}


def test_browser_search_does_not_hijack_local_file_search():
    assert parse_app_plan("найди в браузере файл отчет.pdf", active_app="msedge.exe") is None
    assert parse_app_plan("найди документ на компьютере", active_app="msedge.exe") is None
    assert parse_app_plan("найди папку загрузки", active_app="msedge.exe") is None
    assert parse_app_plan("найди котиков в браузере", active_app="notepad.exe").app == "браузер"
    assert parse_app_plan("поищи новости в хроме", active_app="notepad.exe").app == "chrome"
    assert parse_app_plan("открой github.com в эдже", active_app="notepad.exe").app == "edge"
    assert parse_app_plan("найди «test в дискорде»", active_app="Discord.exe") is None


@pytest.mark.parametrize("good_url,expected", [
    ("example.com", "https://example.com"),
    ("example.org", "https://example.org"),
    ("example.net", "https://example.net"),
    ("docs.rs.io", "https://docs.rs.io"),
    ("openai.ai", "https://openai.ai"),
    ("astra.dev", "https://astra.dev"),
    ("ya.ru", "https://ya.ru"),
    ("twitch.tv", "https://www.twitch.tv"),
    ("discord.gg", "https://discord.gg"),
    ("http://127.0.0.1:8080/app.js", "http://127.0.0.1:8080/app.js"),
])
def test_real_tlds_and_explicit_http_paths_allowed(good_url, expected):
    resolved = validate_http_url(good_url)
    assert resolved is not None and resolved[0] == expected


def test_in_page_search_plan():
    plan = parse_app_plan("найди на странице «Поиск»", active_app="msedge.exe")
    assert plan is not None
    assert plan.kind == "steps"
    assert plan.allow_title_change is False
    assert plan.actions == (
        {"action": "key", "keys": ["ctrl", "f"]},
        {"action": "type", "text": "Поиск"},
        {"action": "key", "keys": ["enter"]},
    )
    assert parse_app_plan("поиск по странице Настройки", target="edge").app == "edge"


@pytest.mark.parametrize("query,keys,allow_title", [
    ("новая вкладка", ["ctrl", "t"], True),
    ("открой новую вкладку", ["ctrl", "t"], True),
    ("закрой вкладку", ["ctrl", "w"], True),
    ("закрой текущую вкладку", ["ctrl", "w"], True),
    ("восстанови вкладку", ["ctrl", "shift", "t"], True),
    ("верни закрытую вкладку", ["ctrl", "shift", "t"], True),
    ("следующая вкладка", ["ctrl", "tab"], True),
    ("предыдущая вкладка", ["ctrl", "shift", "tab"], True),
    ("обнови страницу", ["ctrl", "r"], True),
    ("перезагрузи страницу", ["ctrl", "r"], True),
    ("вернись назад", ["alt", "left"], True),
    ("предыдущая страница", ["alt", "left"], True),
    ("назад в браузере", ["alt", "left"], True),
    ("вперёд", ["alt", "right"], True),
    ("следующая страница", ["alt", "right"], True),
    ("переключись на вкладку 3", ["ctrl", "3"], True),
    ("вкладка 1", ["ctrl", "1"], True),
    ("перейди на вкладку 9", ["ctrl", "9"], True),
    ("переключись на вторую вкладку", None, None),  # different word order
    ("вкладку 2", ["ctrl", "2"], True),
    ("в начало страницы", ["ctrl", "home"], False),
    ("в конец страницы", ["ctrl", "end"], False),
])
def test_browser_tab_and_page_shortcuts(query, keys, allow_title):
    plan = parse_app_plan(query, active_app="msedge.exe")
    if keys is None:
        assert plan is None
        return
    assert plan is not None
    assert plan.kind == "steps"
    assert plan.actions == ({"action": "key", "keys": keys},)
    assert plan.allow_title_change is allow_title


def test_browser_shortcuts_require_browser_context_or_explicit_words():
    # Bare "вперёд" outside browser must NOT trigger alt+right.
    assert parse_app_plan("вперёд", active_app="notepad.exe") is None
    assert parse_app_plan("вперёд", active_app="msedge.exe") is not None
    # "вернись назад" does not hijack non-browser foreground apps.
    assert parse_app_plan("вернись назад", active_app="notepad.exe") is None
    assert parse_app_plan("вернись назад", active_app="msedge.exe") is not None
    # Explicit "вкладка"/"страница" works even if active_app is unknown.
    assert parse_app_plan("закрой вкладку", active_app="notepad.exe") is not None
    assert parse_app_plan("обнови страницу", active_app=None) is not None
    # Explicit non-browser target suppresses browser shortcuts.
    assert parse_app_plan("закрой вкладку", target="блокнот", active_app="msedge.exe") is None


# ---------------------------------------------------------------------------
# 4. Discord Quick Switcher, navigation, search, mute/deafen
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("query,active_app,target,expected_app,expected_name", [
    ("открой канал общий", "Discord.exe", None, None, "общий"),
    ("перейди в канал разработка", "Discord.exe", None, None, "разработка"),
    ("перейди к каналу музыка", "notepad.exe", None, "discord", "музыка"),
    ("найди канал новости", None, "discord", "discord", "новости"),
    ("открой чат с Алисой", "Discord.exe", None, None, "Алисой"),
    ("перейди в чат Команда", "Discord.exe", None, None, "Команда"),
    ("в дискорде открой канал «игры»", "notepad.exe", None, "discord", "игры"),
    ("открой канал general в дискорде", "notepad.exe", None, "discord", "general"),
    ("перейди в канал музыка в discord", "Discord.exe", None, "discord", "музыка"),
])
def test_discord_quick_switcher_plans(query, active_app, target, expected_app, expected_name):
    plan = parse_app_plan(query, target=target, active_app=active_app)
    assert plan is not None
    assert plan.kind == "discord_switch"
    assert plan.app == expected_app
    assert plan.query == expected_name
    assert plan.allow_title_change is True
    assert plan.actions == (
        {"action": "key", "keys": ["ctrl", "k"]},
        {"action": "type", "text": expected_name},
        {"action": "key", "keys": ["enter"]},
    )


def test_discord_other_shortcuts():
    p = parse_app_plan("открой быстрый переход", active_app="Discord.exe")
    assert p is not None and p.actions == ({"action": "key", "keys": ["ctrl", "k"]},)

    p = parse_app_plan("быстрый поиск в дискорде", active_app="notepad.exe")
    assert p is not None and p.app == "discord" and p.actions == ({"action": "key", "keys": ["ctrl", "k"]},)

    p = parse_app_plan("поиск в дискорде релиз", active_app="notepad.exe")
    assert p is not None and p.kind == "search" and p.app == "discord"
    assert p.actions == (
        {"action": "key", "keys": ["ctrl", "f"]},
        {"action": "type", "text": "релиз"},
        {"action": "key", "keys": ["enter"]},
    )

    p = parse_app_plan("найди в дискорде дедлайн", active_app="Discord.exe")
    assert p is not None and p.kind == "search" and p.query == "дедлайн"

    assert parse_app_plan("следующий канал", active_app="Discord.exe").actions == (
        {"action": "key", "keys": ["alt", "down"]},
    )
    assert parse_app_plan("предыдущий канал", active_app="Discord.exe").actions == (
        {"action": "key", "keys": ["alt", "up"]},
    )

    for cmd in ("выключи микрофон в дискорде", "включи микрофон в дискорде", "замьють микрофон в дискорде"):
        m = parse_app_plan(cmd, active_app="notepad.exe")
        assert m is not None and m.app == "discord"
        assert m.actions == ({"action": "key", "keys": ["ctrl", "shift", "m"]},)

    for cmd in ("выключи звук в дискорде", "включи звук в дискорде"):
        d = parse_app_plan(cmd, active_app="notepad.exe")
        assert d is not None and d.app == "discord"
        assert d.actions == ({"action": "key", "keys": ["ctrl", "shift", "d"]},)

    # Global OS volume / Astra mic commands must NOT be hijacked when Discord is focused.
    assert parse_app_plan("выключи звук", active_app="Discord.exe") is None
    assert parse_app_plan("выключи микрофон", active_app="Discord.exe") is None


# ---------------------------------------------------------------------------
# 5. Security invariants & non-hijacking guarantees
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("bad_url", [
    "javascript:alert(1)",
    "file:///C:/Windows/win.ini",
    "data:text/html,<script>alert(1)</script>",
    "chrome://settings",
    "edge://flags",
    "about:blank",
    "ftp://example.com/file",
    "https://user:pass@example.com",
    "https://example.com/a b",
    "https://example.com\\path",
    "http://localhost:99999/",
    "http://",
    "vbscript:msgbox(1)",
    "cmd.exe",
    "CMD.EXE",
    "calc.exe",
    "notes.txt",
    "payload.bat",
    "runner.ps1",
    "report.pdf",
    "script.py",
    "avatar.vrm",
    "config.json",
])
def test_dangerous_urls_rejected(bad_url):
    assert validate_http_url(bad_url) is None
    assert parse_app_plan(f"открой {bad_url}", active_app="msedge.exe") is None
    assert parse_app_plan(f"зайди на {bad_url}", active_app="msedge.exe") is None


@pytest.mark.parametrize("bad_keys", [
    ["ctrl", "alt", "delete"],
    ["alt", "f4"],
    ["win", "r"],
    ["win", "l"],
    ["ctrl", "alt", "t"],
])
def test_dangerous_chords_stay_blocked_even_locally(bad_keys):
    with pytest.raises(ControlError):
        validate({"action": "key", "keys": bad_keys}, model=False)


@pytest.mark.parametrize("local_only_keys", [
    ["ctrl", "w"],
    ["ctrl", "r"],
    ["ctrl", "k"],
    ["ctrl", "tab"],
    ["ctrl", "shift", "tab"],
    ["ctrl", "shift", "t"],
    ["ctrl", "shift", "m"],
    ["ctrl", "shift", "d"],
    ["alt", "left"],
    ["alt", "right"],
    ["alt", "up"],
    ["alt", "down"],
    ["ctrl", "1"],
    ["ctrl", "9"],
])
def test_new_local_chords_allowed_locally_but_blocked_for_model(local_only_keys):
    assert validate({"action": "key", "keys": local_only_keys}, model=False) == {
        "action": "key", "keys": local_only_keys,
    }
    with pytest.raises(ControlError):
        validate({"action": "key", "keys": local_only_keys}, model=True)
    with pytest.raises(ControlError):
        parse_model(f'{{"action":"key","keys":{local_only_keys!r}}}'.replace("'", '"'))


def test_f5_allowed_and_alt_alias_parsed():
    assert validate({"action": "key", "keys": ["f5"]}, model=False) == {"action": "key", "keys": ["f5"]}
    assert parse_action("нажми F5") == {"action": "key", "keys": ["f5"]}
    assert parse_action("нажми альт влево") == {"action": "key", "keys": ["alt", "left"]}


@pytest.mark.parametrize("non_plan", [
    "Напиши рассказ",
    "Который час?",
    "Задача",
    "Введи меня в курс дела",
    "Открой ютуб?",
    "Напечатай «открой ютуб»",
    "Введи «зайди на github.com и нажми Enter»",
    "Напиши «перейди в дискорд»",
    "Напиши сообщение: открой ютуб",
    "Отправь черновик",
    "Открой новую вкладку и напечатай «привет»",
    "Открой Блокнот и напиши «План»",
    "Серия: напечатай «ютуб»; нажми Enter",
    "Не открывай ютуб",
    "Стоп",
    "",
])
def test_chat_typing_messages_questions_and_compounds_not_hijacked(non_plan):
    assert parse_app_plan(non_plan, active_app="msedge.exe") is None


# ---------------------------------------------------------------------------
# 6. pc_commands.label_target, pc_live integration, desktop_intents
# ---------------------------------------------------------------------------

def test_label_target_offline_enhancements_and_guards():
    assert label_target("нажми на Поиск", offline=True) == ("click", "Поиск")
    assert label_target("кликни на Настройки", offline=True) == ("click", "Настройки")
    assert label_target("кликни по Настройки", offline=True) == ("click", "Настройки")
    assert label_target("открой вкладку Общий", offline=True) == ("click", "Общий")
    assert label_target("открой ссылку «Далее»", offline=True) == ("click", "Далее")
    # Disabled when offline=False.
    assert label_target("нажми на Поиск", offline=False) is None
    assert label_target("открой вкладку Общий", offline=False) is None
    # Keystrokes, coordinates, pronouns, centre must NEVER be turned into OCR clicks.
    for rejected in (
        "нажми на неё",
        "нажми на него",
        "нажми на это",
        "нажми на эту кнопку",
        "кликни по ней",
        "нажми на Enter",
        "нажми на Ctrl+F",
        "нажми на контрол эф",
        "нажми на 120 80",
        "кликни по центру окна",
        "открой вкладку 2",
        "открой вкладку вторую",
    ):
        assert label_target(rejected, offline=True) is None, rejected


def test_pc_live_helpers_and_confirm_input():
    # _APPS includes Yandex browser and Discord variants.
    assert pc_live.app_name("яндекс браузер") == "браузер"
    assert pc_live.app_name("yandex") == "браузер"
    assert pc_live.candidates([dict(id=1, app="DiscordPTB.exe", title="Chat")], "discord")
    assert pc_live.candidates([dict(id=2, app="DiscordCanary.exe", title="Chat")], "discord")
    assert pc_live.candidates([dict(id=3, app="yandex.exe", title="Tab")], "браузер")

    # _LAUNCHABLE includes Skydive apps.
    assert {"discord", "chrome", "edge", "firefox"}.issubset(pc_live._LAUNCHABLE)

    # natural_request recognizes Skydive commands without hijacking chat.
    assert pc_live.natural_request("открой ютуб") is not None
    assert pc_live.natural_request("закрой вкладку") is not None
    assert pc_live.natural_request("обнови страницу") is not None
    assert pc_live.natural_request("вернись назад") is not None
    assert pc_live.natural_request("перейди в дискорд") is not None
    assert pc_live.natural_request("в дискорде открой канал общий") is not None
    assert pc_live.natural_request("открой вкладку Настройки") is not None
    assert pc_live.natural_request("Напиши рассказ") is None
    assert pc_live.natural_request("Задача") is None
    assert pc_live.natural_request("Который час?") is None
    assert pc_live.natural_request("Введи меня в курс дела") is None

    # guide_label supports bare labels after "покажи, где".
    assert pc_live.guide_label("Покажи, где Поиск") == "Поиск"
    assert pc_live.guide_label("Покажи, где Настройки") == "Настройки"
    assert pc_live.guide_label("Покажи, где канал Общий") == "Общий"
    assert pc_live.guide_label("Покажи, где кнопка Поиск") == "Поиск"
    assert pc_live.guide_label("Покажи окна") is None
    assert pc_live.guide_label("Покажи, где скачать Python?") is None
    assert pc_live.guide_label("Где ты?") is None

    # confirm_input allows Enter ONLY inside safe navigation/find/quick-switcher plans.
    edge_row = dict(id=10, app="msedge.exe", title="Tab")
    dc_row = dict(id=20, app="Discord.exe", title="Discord")
    assert pc_live.confirm_input([{"action": "key", "keys": ["enter"]}], edge_row) is True
    assert pc_live.confirm_input([{"action": "key", "keys": ["enter"]}], dc_row) is True
    url_plan = parse_app_plan("открой ютуб", active_app="msedge.exe")
    assert pc_live.confirm_input(url_plan.actions, edge_row) is False
    bad_url_seq = [
        {"action": "key", "keys": ["ctrl", "l"]},
        {"action": "type", "text": "javascript:alert(1)"},
        {"action": "key", "keys": ["enter"]},
    ]
    assert pc_live.confirm_input(bad_url_seq, edge_row) is True
    alias_only_seq = [
        {"action": "key", "keys": ["ctrl", "t"]},
        {"action": "type", "text": "youtube"},
        {"action": "key", "keys": ["enter"]},
    ]
    assert pc_live.confirm_input(alias_only_seq, edge_row) is True
    find_plan = parse_app_plan("найди на странице «Поиск»", active_app="msedge.exe")
    assert pc_live.confirm_input(find_plan.actions, edge_row) is False
    dc_plan = parse_app_plan("открой канал общий", active_app="Discord.exe")
    assert pc_live.confirm_input(dc_plan.actions, dc_row) is False


def test_desktop_intents_skydive_apps(monkeypatch):
    for phrase, expected_target in (
        ("открой дискорд", "discord"),
        ("открой discord", "discord"),
        ("открой хром", "chrome"),
        ("открой google chrome", "chrome"),
        ("открой эдж", "edge"),
        ("открой microsoft edge", "edge"),
        ("открой фаерфокс", "firefox"),
        ("открой firefox", "firefox"),
    ):
        cmd = desktop_intents.desktop_command(phrase)
        assert cmd is not None and cmd["target"] == expected_target

    # Safety: never accept paths, args, or compound sentences.
    for rejected in ("открой discord.exe", "открой дискорд и браузер", "открой cmd"):
        assert desktop_intents.desktop_command(rejected) is None

    # open_desktop delegates to find_app_executable with no shell=True.
    monkeypatch.setattr(pc_apps, "find_app_executable", lambda key: ["C:\\Fake\\Update.exe", "--processStart", "Discord.exe"])
    popen_mock = Mock()
    monkeypatch.setattr(desktop_intents.subprocess, "Popen", popen_mock)
    assert desktop_intents.open_desktop("discord") == "Готово."
    popen_mock.assert_called_once()
    assert popen_mock.call_args.kwargs.get("shell") is False

    monkeypatch.setattr(pc_apps, "find_app_executable", lambda key: ["C:\\Fake\\chrome.exe"])
    started = []
    monkeypatch.setattr(os, "startfile", lambda p: started.append(p), raising=False)
    assert desktop_intents.open_desktop("chrome") == "Готово."
    assert started == ["C:\\Fake\\chrome.exe"]

    monkeypatch.setattr(pc_apps, "find_app_executable", lambda key: None)
    assert "Не удалось" in desktop_intents.open_desktop("firefox")


def test_guide_without_word_button_then_click_integration(live_env, monkeypatch):
    points = [(50, 60), (70, 80)]

    async def fake_ocr(image, *, label):
        assert label == "Поиск"
        return [points.pop(0)]

    monkeypatch.setattr(attachments, "_ocr", fake_ocr)
    r1 = asyncio.run(live_env.svc.pc.run("Покажи, где Поиск", live_env.svc, live_env.svc.thread_id, live_env.emit))
    assert "Показала «Поиск»" in r1
    assert live_env.driver.point.call_args.args[:2] == (10, (50, 60))
    r2 = asyncio.run(live_env.svc.pc.run("Нажми на неё", live_env.svc, live_env.svc.thread_id, live_env.emit))
    assert r2 == "Готово."
    assert live_env.driver.events[-1] == ("perform", 10, {"action": "click", "x": 70, "y": 80})


# ---------------------------------------------------------------------------
# 7. Phase 2: Notepad tab, Calculator, Safe close, Title norm, Steam,
#    Discord server+channel, Video search, Installed apps, Task control
# ---------------------------------------------------------------------------

def test_phase2_app_plan_contract_and_ctrl_n_local_only():
    plan = AppPlan(kind="activate", app="steam")
    assert plan.expression == ""
    assert plan.expected_result == ""
    assert plan.game_name == ""
    assert plan.server == ""
    assert validate({"action": "key", "keys": ["ctrl", "n"]}, model=False) == {
        "action": "key", "keys": ["ctrl", "n"],
    }
    with pytest.raises(ControlError):
        validate({"action": "key", "keys": ["ctrl", "n"]}, model=True)
    with pytest.raises(ControlError):
        parse_model('{"action":"key","keys":["ctrl","n"]}')


def test_phase2_notepad_new_empty_tab_and_verb_in_app():
    phrase = "Открой в Блокноте новую пустую вкладку, не меняя существующие"
    assert pc_live.natural_request(phrase) is not None
    req = pc_live.parse_request(phrase)
    assert req.target is not None and pc_live.app_name(req.target) == "блокнот"
    assert "новую пустую вкладку" in req.query.casefold()

    # Works both through parse_request target and directly via parse_app_plan.
    plan = parse_app_plan(req.query, target=req.target)
    assert plan is not None
    assert plan.kind == "steps"
    assert plan.app == "блокнот"
    assert plan.actions == ({"action": "key", "keys": ["ctrl", "n"]},)
    assert plan.allow_title_change is True

    direct = parse_app_plan(phrase)
    assert direct is not None and direct.app == "блокнот"
    assert direct.actions == ({"action": "key", "keys": ["ctrl", "n"]},)

    # When Notepad is active, bare "новая пустая вкладка" uses Ctrl+N.
    active_np = parse_app_plan("новая пустая вкладка", active_app="notepad.exe")
    assert active_np is not None and active_np.actions == ({"action": "key", "keys": ["ctrl", "n"]},)

    # In browser, "новая пустая вкладка" uses Ctrl+T.
    br = parse_app_plan("открой новую пустую вкладку", active_app="msedge.exe")
    assert br is not None and br.actions == ({"action": "key", "keys": ["ctrl", "t"]},)

    # Adjectives in _IN_APP work cleanly.
    req2 = pc_live.parse_request("В открытом калькуляторе вычисли 17 умножить на 23")
    assert pc_live.app_name(req2.target) == "калькулятор"
    assert req2.query == "вычисли 17 умножить на 23"

    # Must not hijack ordinary idiomatic Russian.
    assert pc_live.natural_request("Введи в курс дела") is None


@pytest.mark.parametrize("raw,expected", [
    ("17 умножить на 23", "17*23"),
    ("вычисли 17 умножить на 23", "17*23"),
    ("умножь 17 на 23", "17*23"),
    ("сложи 17 и 23", "17+23"),
    ("раздели 100 на 4", "100/4"),
    ("подели 100 на 4", "100/4"),
    ("вычти 5 из 20", "20-5"),
    ("прибавь 5 к 20", "20+5"),
    ("3,5 плюс 1,5", "3.5+1.5"),
    ("10 × 2 − 3", "10*2-3"),
    ("8 ÷ 2", "8/2"),
    ("17 х 23", "17*23"),
    ("(2 + 3) * 4", "(2+3)*4"),
    ("(-5) + 3", "(-5)+3"),
    ("42", None),
    ("2 +", None),
    ("(2 + 3", None),
    ("()", None),
    ("2 ** 3", None),
    ("1.2.3 + 1", None),
    ("import os; 1+1", None),
    ("1" * 85 + "+1", None),
])
def test_phase2_parse_calculator_expression(raw, expected):
    assert pc_apps.parse_calculator_expression(raw) == expected


def test_phase2_calculator_plan_and_chat_preservation():
    p = parse_app_plan("В открытом калькуляторе вычисли 17 умножить на 23")
    assert p is not None
    assert p.kind == "calculate"
    assert p.app == "калькулятор"
    assert p.expression == "17*23"

    p2 = parse_app_plan("вычти 5 из 20", target="калькулятор")
    assert p2 is not None and p2.kind == "calculate" and p2.expression == "20-5"

    p3 = parse_app_plan("сложи 10 и 15", active_app="CalculatorApp.exe")
    assert p3 is not None and p3.kind == "calculate" and p3.expression == "10+15"

    # CRITICAL: ordinary math/info questions MUST stay in chat!
    for chat_phrase in (
        "Сколько будет 17 умножить на 23?",
        "Посчитай 17 умножить на 23",
        "Что такое YouTube?",
        "Как работает Steam?",
    ):
        assert parse_app_plan(chat_phrase, active_app="msedge.exe") is None, chat_phrase
        assert pc_live.natural_request(chat_phrase) is None, chat_phrase


@pytest.mark.parametrize("phrase,expected_app,expected_confirm", [
    ("Закрой калькулятор", "калькулятор", False),
    ("Закрой уже открытый калькулятор", "калькулятор", False),
    ("Закрой Блокнот", "блокнот", True),
    ("Закрой окно Firefox", "firefox", True),
    ("Закрой Steam", "steam", True),
    ("Закрой Discord", "discord", True),
    ("Закрой браузер", "браузер", True),
])
def test_phase2_safe_window_closing(phrase, expected_app, expected_confirm):
    plan = parse_app_plan(phrase)
    assert plan is not None
    assert plan.kind == "close"
    assert plan.app == expected_app
    assert plan.confirm is expected_confirm
    assert pc_live.natural_request(phrase) is not None

    # "Закрой вкладку" MUST remain Ctrl+W, never window close!
    tab_plan = parse_app_plan("Закрой вкладку", active_app="msedge.exe")
    assert tab_plan is not None and tab_plan.kind == "steps"
    assert tab_plan.actions == ({"action": "key", "keys": ["ctrl", "w"]},)


def test_phase2_window_query_normalization_and_candidates():
    nq = pc_apps.normalize_window_query
    assert nq("уже открытое окно Firefox") == "Firefox"
    assert nq("\u200bAstra \u2013 Новая вкладка \u2014 Mozilla Firefox\ufeff") == (
        "Astra - Новая вкладка - Mozilla Firefox"
    )
    assert nq("активное приложение  Discord ") == "Discord"

    plan = parse_app_plan("Переключись на уже открытое окно Firefox")
    assert plan is not None and plan.kind == "activate" and plan.app == "firefox"

    rows = [
        dict(id=1, app="firefox.exe", title="\u200bAstra - Новая вкладка \u2014 Mozilla Firefox"),
        dict(id=2, app="notepad.exe", title="Заметки"),
    ]
    assert pc_live.candidates(rows, "уже открытое окно Firefox") == [rows[0]]
    assert pc_live.candidates(rows, "Astra — Новая вкладка - Mozilla Firefox") == [rows[0]]


def test_phase2_steam_discovery_manifests_matching_and_plans(tmp_path, monkeypatch):
    # Check aliases/launchable/desktop_intents.
    assert pc_live.app_name("стим") == "steam"
    assert "steam" in pc_live._LAUNCHABLE
    assert desktop_intents.desktop_command("открой стим")["target"] == "steam"

    # Executable discovery via env and mocked registry.
    prog86 = tmp_path / "ProgramFilesX86"
    steam_dir = prog86 / "Steam"
    steam_dir.mkdir(parents=True)
    steam_exe = steam_dir / "steam.exe"
    steam_exe.write_text("steam", encoding="utf-8")
    monkeypatch.setenv("ProgramFiles(x86)", str(prog86))
    monkeypatch.setenv("ProgramFiles", str(tmp_path / "EmptyPF"))
    monkeypatch.setattr(pc_apps, "_steam_path_from_registry", lambda: None)
    assert find_app_executable("steam") == [str(steam_exe)]

    steam_exe.unlink()
    reg_dir = tmp_path / "RegSteam"
    reg_dir.mkdir()
    reg_exe = reg_dir / "steam.exe"
    reg_exe.write_text("steam", encoding="utf-8")
    monkeypatch.setattr(pc_apps, "_steam_path_from_registry", lambda: reg_dir)
    assert find_app_executable("steam") == [str(reg_exe)]

    # Multi-library VDF/ACF parsing.
    lib2 = tmp_path / "SteamLib2"
    (steam_dir / "steamapps").mkdir(parents=True)
    (lib2 / "steamapps").mkdir(parents=True)
    escaped_lib2 = str(lib2).replace("\\", "\\\\")
    (steam_dir / "steamapps" / "libraryfolders.vdf").write_text(
        f'"libraryfolders"\n{{\n\t"0"\n\t{{\n\t\t"path"\t"{escaped_lib2}"\n\t}}\n}}\n',
        encoding="utf-8",
    )
    (steam_dir / "steamapps" / "appmanifest_570.acf").write_text(
        '"AppState"\n{\n\t"appid"\t"570"\n\t"name"\t"Dota 2"\n\t"installdir"\t"dota 2 beta"\n}\n',
        encoding="utf-8",
    )
    (lib2 / "steamapps" / "appmanifest_730.acf").write_text(
        '"AppState"\n{\n\t"appid"\t"730"\n\t"name"\t"Counter-Strike 2"\n\t"installdir"\t"CS2"\n}\n',
        encoding="utf-8",
    )
    (lib2 / "steamapps" / "appmanifest_1091500.acf").write_text(
        '"AppState"\n{\n\t"appid"\t"1091500"\n\t"name"\t"Counter-Strike Classic"\n\t"installdir"\t"CSC"\n}\n',
        encoding="utf-8",
    )
    games = pc_apps.find_steam_games(steam_dir)
    assert [g["appid"] for g in games] == ["730", "1091500", "570"]

    hit, cands = pc_apps.match_steam_game("dota 2", games)
    assert hit is not None and hit["appid"] == "570" and len(cands) == 1
    hit_amb, cands_amb = pc_apps.match_steam_game("counter-strike", games)
    assert hit_amb is None and len(cands_amb) == 2
    hit_none, cands_none = pc_apps.match_steam_game("unknown game", games)
    assert hit_none is None and cands_none == []

    # Steam plans.
    assert parse_app_plan("открой steam").kind == "activate"
    assert parse_app_plan("перейди в стим").app == "steam"
    for lib_cmd in ("открой библиотеку steam", "в стиме открой библиотеку", "открой библиотеку в steam"):
        lp = parse_app_plan(lib_cmd)
        assert lp is not None and lp.kind == "steam_library" and lp.app == "steam"
    for launch_cmd in (
        "открой steam и запусти Dota 2",
        "в стиме запусти Dota 2",
        "запусти игру Dota 2 в steam",
    ):
        gp = parse_app_plan(launch_cmd)
        assert gp is not None and gp.kind == "steam_launch" and gp.app == "steam"
        assert gp.game_name == "Dota 2" and gp.allow_title_change is True


def test_phase2_discord_combined_server_and_channel():
    p1 = parse_app_plan("открой discord и перейди в канал general")
    assert p1 is not None and p1.kind == "discord_switch" and p1.app == "discord"
    assert p1.server == "" and p1.query == "general" and p1.allow_title_change is True

    p2 = parse_app_plan("в дискорде перейди на сервер Team в канал dev")
    assert p2 is not None and p2.kind == "discord_switch" and p2.app == "discord"
    assert p2.server == "Team" and p2.query == "dev"

    p3 = parse_app_plan("открой дискорд и перейди на сервер «My Server», канал «общий»")
    assert p3 is not None and p3.kind == "discord_switch" and p3.app == "discord"
    assert p3.server == "My Server" and p3.query == "общий"


@pytest.mark.parametrize("phrase,expected_q", [
    ("найди видео котики", "котики"),
    ("найди в браузере видео python", "python"),
    ("найди на ютубе музыка", "музыка"),
    ("найди на youtube asyncio", "asyncio"),
    ("открой ютуб и найди обзор", "обзор"),
    ("открой youtube и найди tutorial", "tutorial"),
])
def test_phase2_youtube_video_search(phrase, expected_q):
    plan = parse_app_plan(phrase, active_app="msedge.exe")
    assert plan is not None
    assert plan.kind == "search"
    assert plan.query == expected_q
    assert plan.url.startswith("https://www.youtube.com/results?search_query=")
    assert plan.allow_title_change is True
    assert parse_app_plan("найди видео файл котики", active_app="msedge.exe") is None


def test_phase2_find_installed_app_safety(tmp_path, monkeypatch):
    for blocked in ("cmd", "powershell.exe", "regedit", "taskmgr", "wscript", "C:\\Windows\\cmd.exe"):
        assert pc_apps.find_installed_app(blocked) is None

    fake_exe = tmp_path / "CustomApp.exe"
    fake_exe.write_text("stub", encoding="utf-8")
    monkeypatch.setattr(pc_apps, "_app_paths_from_registry", lambda name: str(fake_exe) if name == "customapp.exe" else None)
    assert pc_apps.find_installed_app("customapp") == [str(fake_exe)]

    # Registry pointing at excluded executable must be rejected.
    monkeypatch.setattr(pc_apps, "_app_paths_from_registry", lambda name: "C:\\Windows\\System32\\cmd.exe")
    assert pc_apps.find_installed_app("innocent") is None

    # Non-.exe registry value must be rejected.
    bad_bat = tmp_path / "run.bat"
    bad_bat.write_text("echo", encoding="utf-8")
    monkeypatch.setattr(pc_apps, "_app_paths_from_registry", lambda name: str(bad_bat))
    assert pc_apps.find_installed_app("run") is None


@pytest.mark.parametrize("phrase,expected_kind", [
    ("убери пометки", "annotate_clear"),
    ("очисти пометки", "annotate_clear"),
    ("скрой аннотации", "annotate_clear"),
    ("приостанови задачу", "pause"),
    ("пауза задачи", "pause"),
    ("продолжи задачу", "resume"),
    ("возобнови задачу", "resume"),
    ("статус задачи", "status"),
    ("что ты сейчас делаешь", "status"),
    ("что ты сейчас делаешь?", "status"),
])
def test_phase2_task_control_and_annotate_clear(phrase, expected_kind):
    plan = parse_app_plan(phrase)
    assert plan is not None and plan.kind == expected_kind
    assert pc_live.natural_request(phrase) is not None

