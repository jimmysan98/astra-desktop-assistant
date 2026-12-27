"""Regression tests for Calculator launch+compute, Browser new-tab protection,
YouTube/Web search constraint stripping, and voice mode switching.

Purely local unit tests — no real desktop input, browser launch, or network.
"""
from __future__ import annotations

from pathlib import Path
import sys
from urllib.parse import quote_plus

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astra_assistant.app import pc_apps, pc_live
from astra_assistant.app.pc_apps import (
    AppPlan,
    parse_app_plan,
    parse_calculator_expression,
)


# ---------------------------------------------------------------------------
# 1. Calculator combined launch + compute and filler stripping
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("raw,expected", [
    ("вычисли в нём 17 умножить на 23", "17*23"),
    ("вычисли в нем 17 умножить на 23", "17*23"),
    ("посчитай там 100 разделить на 4", "100/4"),
    ("вычисли здесь 12 плюс 34", "12+34"),
    ("посчитай в калькуляторе 8 * 9", "8*9"),
    ("вычисли мне пожалуйста в нём 5 + 7", "5+7"),
    ("умножь в нём 17 на 23", "17*23"),
    ("вычти там 5 из 20", "20-5"),
])
def test_calculator_expression_strips_fillers(raw, expected):
    assert parse_calculator_expression(raw) == expected


@pytest.mark.parametrize("phrase,expected_expr", [
    ("Открой Калькулятор и вычисли в нём 17 умножить на 23", "17*23"),
    ("Открой калькулятор и посчитай 17 * 23", "17*23"),
    ("Запусти калькулятор, затем вычисли в нём 12 плюс 34", "12+34"),
    ("Открой калькулятор, и сложи там 15 и 27", "15+27"),
    ("В открытом калькуляторе вычисли в нём 17 умножить на 23", "17*23"),
])
def test_calculator_combined_launch_and_compute_plans(phrase, expected_expr):
    plan = parse_app_plan(phrase)
    assert isinstance(plan, AppPlan)
    assert plan.kind == "calculate"
    assert plan.app == "калькулятор"
    assert plan.expression == expected_expr
    assert plan.summary == f"Вычисляю {expected_expr} в Калькуляторе."
    assert pc_live.natural_request(phrase) is not None


def test_calculator_targeted_with_filler_and_chat_safety():
    req = pc_live.parse_request("Открой Калькулятор и вычисли в нём 17 умножить на 23")
    assert pc_live.app_name(req.target) == "калькулятор"
    plan = parse_app_plan(req.query, target=req.target)
    assert plan is not None
    assert plan.kind == "calculate"
    assert plan.app == "калькулятор"
    assert plan.expression == "17*23"

    for chat in (
        "Сколько будет 17 умножить на 23?",
        "17 умножить на 23?",
        "Открой Калькулятор и вычисли в нём 17 умножить на 23?",
        "Открой калькулятор и напечатай «17»",
    ):
        assert parse_app_plan(chat) is None, chat


# ---------------------------------------------------------------------------
# 2. Browser new-tab protection (default ctrl+t; ctrl+l ONLY when explicit)
# ---------------------------------------------------------------------------

def test_app_plan_open_in_new_tab_default():
    assert AppPlan(kind="activate", app="chrome").open_in_new_tab is True


@pytest.mark.parametrize("phrase,active_app,expected_app,expected_url", [
    ("Открой сайт example.com в браузере", "chrome.exe", "браузер", "https://example.com"),
    ("Открой example.com", "chrome.exe", None, "https://example.com"),
    ("Зайди на github.com", "msedge.exe", None, "https://github.com"),
    ("в хроме example.com", "notepad.exe", "chrome", "https://example.com"),
    ("Открой сайт example.com в браузере", "notepad.exe", "браузер", "https://example.com"),
])
def test_browser_url_defaults_to_new_tab(phrase, active_app, expected_app, expected_url):
    plan = parse_app_plan(phrase, active_app=active_app)
    assert plan is not None
    assert plan.kind == "url"
    assert plan.app == expected_app
    assert plan.url == expected_url
    assert plan.open_in_new_tab is True
    assert plan.actions == (
        {"action": "key", "keys": ["ctrl", "t"]},
        {"action": "type", "text": expected_url},
        {"action": "key", "keys": ["enter"]},
    )
    assert pc_live.natural_request(phrase) is not None


@pytest.mark.parametrize("phrase,expected_url", [
    ("Открой example.com в текущей вкладке", "https://example.com"),
    ("Открой сайт example.com в этой вкладке", "https://example.com"),
    ("Открой github.com в активной вкладке", "https://github.com"),
    ("В текущей вкладке открой example.com", "https://example.com"),
    ("Открой сайт example.com в браузере в текущей вкладке", "https://example.com"),
    ("Открой сайт example.com в этой вкладке в браузере", "https://example.com"),
])
def test_browser_url_same_tab_only_when_explicit(phrase, expected_url):
    plan = parse_app_plan(phrase, active_app="chrome.exe")
    assert plan is not None
    assert plan.kind == "url"
    if "в браузере" in phrase.casefold():
        assert plan.app == "браузер"
    assert plan.url == expected_url
    assert plan.open_in_new_tab is False
    assert plan.actions == (
        {"action": "key", "keys": ["ctrl", "l"]},
        {"action": "type", "text": expected_url},
        {"action": "key", "keys": ["enter"]},
    )


# ---------------------------------------------------------------------------
# 3. YouTube & Web search trailing constraint stripping
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("raw,expected", [
    ("о космосе. Покажи результаты поиска, не запускай видео", "о космосе"),
    ("про космос, не запускай ролик", "про космос"),
    ("python уроки, только покажи результаты, не открывай сайты", "python уроки"),
    ("python уроки, не открывай сайты. Покажи результаты поиска", "python уроки"),
    ("котики, без запуска видео", "котики"),
    ("музыка, только результаты поиска", "музыка"),
    ("о космосе покажи результаты поиска не запускай видео", "о космосе"),
    ("о космосе без запуска видео", "о космосе"),
    ("про python не открывай сайты", "про python"),
    ("музыка только результаты поиска", "музыка"),
    ("«о космосе не запускай»", "«о космосе не запускай»"),
    ("покажи результаты поиска", "покажи результаты поиска"),
    ("без запуска", "без запуска"),
    ("про python для начинающих", "про python для начинающих"),
])
def test_strip_search_constraints(raw, expected):
    assert pc_apps._strip_search_constraints(raw) == expected


def test_youtube_unpunctuated_vosk_search():
    phrase = "найди на ютубе видео о космосе покажи результаты поиска не запускай видео"
    plan = parse_app_plan(phrase, active_app="chrome.exe")
    assert plan is not None
    assert plan.kind == "search"
    assert plan.query == "о космосе"
    assert plan.url == "https://www.youtube.com/results?search_query=%D0%BE+%D0%BA%D0%BE%D1%81%D0%BC%D0%BE%D1%81%D0%B5"
    assert plan.open_in_new_tab is True

    phrase2 = "найди видео о космосе без запуска видео"
    plan2 = parse_app_plan(phrase2, active_app="chrome.exe")
    assert plan2 is not None and plan2.query == "о космосе" and plan2.open_in_new_tab is True


def test_youtube_and_web_search_strip_constraints_and_open_new_tab():
    yt = "Найди на YouTube видео о космосе. Покажи результаты поиска, не запускай видео"
    plan = parse_app_plan(yt, active_app="chrome.exe")
    assert plan is not None
    assert plan.kind == "search"
    assert plan.query == "о космосе"
    assert plan.url == "https://www.youtube.com/results?search_query=" + quote_plus("о космосе")
    assert plan.url == "https://www.youtube.com/results?search_query=%D0%BE+%D0%BA%D0%BE%D1%81%D0%BC%D0%BE%D1%81%D0%B5"
    assert plan.open_in_new_tab is True
    assert plan.actions[0] == {"action": "key", "keys": ["ctrl", "t"]}
    assert pc_live.natural_request(yt) is not None

    yt2 = parse_app_plan("Найди на YouTube видео про космос, не запускай ролик", active_app="chrome.exe")
    assert yt2 is not None and yt2.query == "про космос" and yt2.open_in_new_tab is True

    yt3 = parse_app_plan("Найди на YouTube видео про python для начинающих", active_app="chrome.exe")
    assert yt3 is not None and yt3.query == "про python для начинающих"

    web = parse_app_plan(
        "Найди в браузере python уроки, только покажи результаты, не открывай сайты",
        active_app="chrome.exe",
    )
    assert web is not None
    assert web.kind == "search"
    assert web.query == "python уроки"
    assert web.url == "https://www.google.com/search?q=python+%D1%83%D1%80%D0%BE%D0%BA%D0%B8"
    assert web.open_in_new_tab is True

    # Explicit browser search with constraints also strips cleanly.
    web2 = parse_app_plan("в хроме найди rust guide, без открытия сайтов")
    assert web2 is not None and web2.app == "chrome" and web2.query == "rust guide"


# ---------------------------------------------------------------------------
# 4. Voice mode switching (direct / review)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("phrase,expected_mode,expected_summary", [
    ("включи режим сразу", "direct", "Включила режим «Сразу»."),
    ("переключи на режим сразу", "direct", "Включила режим «Сразу»."),
    ("перейди в режим сразу", "direct", "Включила режим «Сразу»."),
    ("включи режим с проверкой", "review", "Включила режим «С проверкой»."),
    ("переключи на режим с проверкой", "review", "Включила режим «С проверкой»."),
    ("перейди в режим с проверкой", "review", "Включила режим «С проверкой»."),
])
def test_voice_mode_switching_plans(phrase, expected_mode, expected_summary):
    plan = parse_app_plan(phrase)
    assert plan is not None
    assert plan.kind == "set_mode"
    assert plan.query == expected_mode
    assert plan.summary == expected_summary
    assert pc_live.natural_request(phrase) is not None


def test_voice_mode_switching_question_ignored():
    assert parse_app_plan("включи режим сразу?") is None
    assert parse_app_plan("включи режим с проверкой", target="блокнот") is None


# ---------------------------------------------------------------------------
# 5. Feminine tab context ("в текущей пустой вкладке Блокнота ...")
# ---------------------------------------------------------------------------

def test_current_empty_tab_notepad_and_browser_context():
    from astra_assistant.app.pc_commands import parse_action

    phrase = "В текущей пустой вкладке Блокнота напиши: Привет, Astra!"
    assert pc_live.natural_request(phrase) is not None
    req = pc_live.parse_request(phrase)
    assert req == pc_live.Request(
        target="Блокнота",
        query="напечатай: Привет, Astra!",
        task=False,
        launch=None,
    )
    assert parse_action(req.query) == {"action": "type", "text": "Привет, Astra!"}

    for other, expected_target, expected_prefix in (
        ("В этой пустой вкладке Блокнота напечатай: Тест", "Блокнота", "напечатай: Тест"),
        ("В новой вкладке Блокнота добавь вторую строку: Тест", "Блокнота", "добавь вторую строку: Тест"),
        ("В открытой вкладке Блокнота замени текст на Новый", "Блокнота", "замени текст на Новый"),
        ("В текущей вкладке браузера обнови страницу", "браузера", "обнови страницу"),
    ):
        assert pc_live.natural_request(other) is not None, other
        r = pc_live.parse_request(other)
        assert r.target == expected_target, other
        assert r.query == expected_prefix, other

    # pc_apps.parse_app_plan handles tab adjectives directly for Notepad and Browser.
    p1 = parse_app_plan("В текущей пустой вкладке Блокнота добавь вторую строку: Привет")
    assert p1 is not None and p1.kind == "text_edit" and p1.app == "блокнот"
    assert p1.edit_op == "append_line" and p1.text == "Привет"

    p2 = parse_app_plan("добавь в текущей пустой вкладке Блокнота новую строку: Тест")
    assert p2 is not None and p2.kind == "text_edit" and p2.app == "блокнот"
    assert p2.edit_op == "append_line" and p2.text == "Тест"

    p3 = parse_app_plan("В открытой вкладке Блокнота замени текст на Новый")
    assert p3 is not None and p3.kind == "text_edit" and p3.app == "блокнот"
    assert p3.edit_op == "replace_all" and p3.text == "Новый"

    p4 = parse_app_plan("В текущей вкладке браузера обнови страницу")
    assert p4 is not None and p4.kind == "steps" and p4.app == "браузер"
    assert p4.actions == ({"action": "key", "keys": ["ctrl", "r"]},)

    # Questions and negations stay out of natural_request / parse_app_plan.
    for rejected in (
        "Что написано в текущей пустой вкладке Блокнота?",
        "Не пиши в пустой вкладке Блокнота",
    ):
        assert pc_live.natural_request(rejected) is None, rejected
        assert parse_app_plan(rejected) is None, rejected
