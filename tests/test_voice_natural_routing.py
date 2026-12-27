"""Unit tests for natural Russian voice/text routing, Vosk normalization,
'Задача на ПК' prefix handling, Notepad text_edit plans, and clarification parsing.

Purely local and isolated — no real desktop input, microphone, or network.
"""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from astra_assistant.app import pc_apps, pc_commands, pc_live
from astra_assistant.app.pc_apps import (
    AppPlan,
    extract_clarification_text,
    normalize_voice_command,
    parse_app_plan,
)
from astra_assistant.app.pc_commands import ControlError, pc_request


# ---------------------------------------------------------------------------
# 1. 'Задача на ПК' prefix variants in pc_commands.pc_request
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("phrase,expected", [
    ("Задача на ПК: добавь в Блокноте вторую строку: Голос работает",
     "добавь в Блокноте вторую строку: Голос работает"),
    ("Задачи на ПК: замени текст в Блокноте на Проверка 123",
     "замени текст в Блокноте на Проверка 123"),
    ("Задача для ПК, открой Блокнот", "открой Блокнот"),
    ("Задача ПК открой Блокнот", "открой Блокнот"),
    ("задача на пк добавь в блокноте вторую строку голос работает",
     "добавь в блокноте вторую строку голос работает"),
    ("задачи на пк очисти пометки", "очисти пометки"),
    ("ПК, нажми Enter", "нажми Enter"),
    ("ПК, введи «Ёж»", "введи «Ёж»"),
    ("Введи меня в курс дела", None),
    ("Как добавить вторую строку в Блокноте?", None),
])
def test_pc_request_task_pc_prefixes(phrase, expected):
    assert pc_request(phrase) == expected


# ---------------------------------------------------------------------------
# 2. Safe Vosk Russian STT normalization
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("raw,expected", [
    ("задача но пока добавь в блокноте вторую строку голос работает",
     "задача на пк добавь в блокноте вторую строку голос работает"),
    ("задачи на пока открой блокнот",
     "задача на пк открой блокнот"),
    ("подача на пока напечатай тест",
     "задача на пк напечатай тест"),
    ("задача но пока добавь блокноте вторую строку голос работает",
     "задача на пк добавь в блокноте вторую строку голос работает"),
    ("добавь блокноте вторую строку",
     "добавь в блокноте вторую строку"),
    ("замени блокноте на Проверка 123",
     "замени в блокноте на Проверка 123"),
    ("вычисли калькуляторе 17 умножить на 23",
     "вычисли в калькуляторе 17 умножить на 23"),
    ("открой блокнот и напечатать тест астра",
     "открой блокнот и напечатай тест астра"),
    ("открой блокнот и напечатать дискорт",
     "открой блокнот и напечатай дискорт"),
    ("открой блокнот, затем добавить вторую строку",
     "открой блокнот, затем добавь вторую строку"),
    ("заменить текстов блокноте на Проверка 123",
     "замени текст в блокноте на Проверка 123"),
    ("заменить текст в блокноте",
     "замени текст в блокноте"),
    ("добавить в блокноте вторую строку",
     "добавь в блокноте вторую строку"),
    ("задача но пока заменить текстов блокноте на Проверка 123",
     "задача на пк замени текст в блокноте на Проверка 123"),
    # Ordinary speech & quoted text MUST stay untouched!
    ("мне нужно добавить в блокноте заметку",
     "мне нужно добавить в блокноте заметку"),
    ("напечатай «заменить текстов блокноте»",
     "напечатай «заменить текстов блокноте»"),
    ("у меня задачи но пока нет времени",
     "у меня задачи но пока нет времени"),
    ("задачи но пока нет времени",
     "задачи но пока нет времени"),
    ("добавь «блокноте»",
     "добавь «блокноте»"),
    ("открой блокнот и «напечатать»",
     "открой блокнот и «напечатать»"),
    ("напечатай «задача но пока добавь блокноте»",
     "напечатай «задача но пока добавь блокноте»"),
    ("напечатай блокноте",
     "напечатай блокноте"),
    ("открой «ютуп",
     "открой «ютуп"),
])
def test_normalize_voice_command_vosk_distortions(raw, expected):
    assert normalize_voice_command(raw) == expected


# ---------------------------------------------------------------------------
# 3. Natural Notepad text_edit plans (append_line & replace_all)
# ---------------------------------------------------------------------------

def test_app_plan_text_edit_default_fields():
    p = AppPlan(kind="activate", app="firefox")
    assert p.edit_op == ""
    assert p.text == ""
    assert p.missing_param == ""


@pytest.mark.parametrize("query,active_app,target,expected_text", [
    ("Добавь в Блокноте вторую строку: Голос работает", None, None, "Голос работает"),
    ("Добавь в Блокноте вторую строку Голос работает", None, None, "Голос работает"),
    ("Добавь вторую строку в Блокноте: Голос работает", None, None, "Голос работает"),
    ("Добавь в Блокноте новую строку: Голос работает", None, None, "Голос работает"),
    ("Допиши в Блокноте с новой строки Голос работает", None, None, "Голос работает"),
    ("В Блокноте добавь вторую строку: Голос работает", None, None, "Голос работает"),
    ("Добавь в открытом Блокноте вторую строку: «Тест 1»", None, None, "Тест 1"),
    ("Добавь в окне Блокнот вторую строку: Проверка", None, None, "Проверка"),
    ("Добавь в блокнот вторую строку: Привет", None, None, "Привет"),
    ("Добавь вторую строку: Голос работает", "notepad.exe", None, "Голос работает"),
    ("Добавь вторую строку: Голос работает", None, "блокнот", "Голос работает"),
    ("Задача на ПК: добавь в Блокноте вторую строку: Голос работает", None, None, "Голос работает"),
    ("задача но пока добавь в блокноте вторую строку голос работает", None, None, "голос работает"),
    ("задача но пока добавь блокноте вторую строку голос работает", None, None, "голос работает"),
    ("Добавь в Блокноте вторую строку: Голос работает", "msedge.exe", None, "Голос работает"),
])
def test_text_edit_append_line_with_text(query, active_app, target, expected_text):
    plan = parse_app_plan(query, target=target, active_app=active_app)
    assert plan is not None, query
    assert plan.kind == "text_edit"
    assert plan.app == "блокнот"
    assert plan.edit_op == "append_line"
    assert plan.text == expected_text
    assert plan.missing_param == ""
    assert plan.allow_title_change is False


@pytest.mark.parametrize("query,active_app,target", [
    ("Добавь в Блокноте вторую строку", None, None),
    ("Добавь вторую строку в Блокноте", None, None),
    ("Добавь в Блокноте новую строку", None, None),
    ("Допиши в Блокноте новую строку", None, None),
    ("добавь блокноте вторую строку", None, None),
    ("добавить в блокноте вторую строку", None, None),
    ("Добавь вторую строку", "notepad.exe", None),
    ("Добавь вторую строку", None, "блокнот"),
    ("Добавь в Блокноте вторую строку:", None, None),
])
def test_text_edit_append_line_missing_param(query, active_app, target):
    plan = parse_app_plan(query, target=target, active_app=active_app)
    assert plan is not None, query
    assert plan.kind == "text_edit"
    assert plan.app == "блокнот"
    assert plan.edit_op == "append_line"
    assert plan.text == ""
    assert plan.missing_param == "line_text"
    assert plan.allow_title_change is False


@pytest.mark.parametrize("query,active_app,target,expected_text", [
    ("Замени в Блокноте на Проверка 123", None, None, "Проверка 123"),
    ("Замени текст в Блокноте на Проверка 123", None, None, "Проверка 123"),
    ("Замени всё в Блокноте на Проверка 123", None, None, "Проверка 123"),
    ("В Блокноте замени текст на Проверка 123", None, None, "Проверка 123"),
    ("В Блокноте замени на Проверка 123", None, None, "Проверка 123"),
    ("Замени в Блокноте на «Проверка 123»", None, None, "Проверка 123"),
    ("Замени на Проверка 123", "notepad.exe", None, "Проверка 123"),
    ("Замени текст на Проверка 123", "notepad.exe", None, "Проверка 123"),
    ("Замени на Проверка 123", None, "блокнот", "Проверка 123"),
    ("Задача на ПК: замени текст в Блокноте на Проверка 123", None, None, "Проверка 123"),
    ("заменить текстов блокноте на Проверка 123", None, None, "Проверка 123"),
])
def test_text_edit_replace_all_with_text(query, active_app, target, expected_text):
    plan = parse_app_plan(query, target=target, active_app=active_app)
    assert plan is not None, query
    assert plan.kind == "text_edit"
    assert plan.app == "блокнот"
    assert plan.edit_op == "replace_all"
    assert plan.text == expected_text
    assert plan.missing_param == ""
    assert plan.allow_title_change is False


@pytest.mark.parametrize("query,active_app,target", [
    ("Замени текст в Блокноте", None, None),
    ("Замени в Блокноте текст", None, None),
    ("Замени в Блокноте", None, None),
    ("заменить текст в блокноте", None, None),
    ("Замени текст", "notepad.exe", None),
])
def test_text_edit_replace_all_missing_param(query, active_app, target):
    plan = parse_app_plan(query, target=target, active_app=active_app)
    assert plan is not None, query
    assert plan.kind == "text_edit"
    assert plan.app == "блокнот"
    assert plan.edit_op == "replace_all"
    assert plan.text == ""
    assert plan.missing_param == "replace_text"
    assert plan.allow_title_change is False


@pytest.mark.parametrize("non_edit", [
    "Как добавить вторую строку в Блокноте?",
    "Что такое Блокнот?",
    "Объясни, как заменить текст",
    "Напиши стих про блокнот",
    "Замени сахар на мёд",
    "Добавь вторую строку: Привет",
    "Не добавляй в Блокноте вторую строку",
    "Добавь в Блокноте вторую строку и нажми Enter",
    "Напиши сообщение: добавь в Блокноте вторую строку",
    "Добавь в Блокноте вторую строку: \u202eattack",
])
def test_text_edit_chat_and_safety_guards(non_edit):
    assert parse_app_plan(non_edit, active_app="msedge.exe") is None
    if non_edit == "Замени сахар на мёд":
        assert parse_app_plan(non_edit, active_app="notepad.exe") is None


# ---------------------------------------------------------------------------
# 4. Clarification reply extractor
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("reply,slot,expected", [
    ("Голос работает", "line_text", "Голос работает"),
    ("Текст второй строки: Голос работает", "line_text", "Голос работает"),
    ("второй строки голос работает", "line_text", "голос работает"),
    ("Новая строка: Проверка 123", "line_text", "Проверка 123"),
    ("Да, разрешаю клавиатуру. Текст второй строки: Голос работает", "line_text", "Голос работает"),
    ("разрешаю использовать клавиатуру: Голос работает", "line_text", "Голос работает"),
    ("Да, хорошо: «Голос работает».", "line_text", "Голос работает"),
    ("Напиши: Привет мир", "line_text", "Привет мир"),
    ("Замени на Проверка 123", "replace_text", "Проверка 123"),
    ("Новый текст: Проверка 123", "replace_text", "Проверка 123"),
    ("на «Проверка 123».", "replace_text", "Проверка 123"),
    # Do NOT mangle words that merely start with slot prefix letters!
    ("Надежда", "replace_text", "Надежда"),
    ("Строкатый кот", "line_text", "Строкатый кот"),
    ("Текстовый файл", "line_text", "Текстовый файл"),
    # Cancellations, empty, consent-only, questions -> None.
    ("", "line_text", None),
    ("   ", "line_text", None),
    ("Да", "line_text", None),
    ("Да, разрешаю", "line_text", None),
    ("Стоп", "line_text", None),
    ("Отмена", "line_text", None),
    ("Не надо", "line_text", None),
    ("Хватит", "line_text", None),
    ("Сколько времени?", "line_text", None),
    ("Который час", "line_text", None),
    ("Какая погода сегодня", "line_text", None),
    ("Что такое Python", "line_text", None),
    ("Как открыть файл", "line_text", None),
    ("Голос работает?", "line_text", None),
    ("bad\u202etext", "line_text", None),
])
def test_extract_clarification_text(reply, slot, expected):
    assert extract_clarification_text(reply, slot=slot) == expected


# ---------------------------------------------------------------------------
# 5. pc_live natural_request, parse_request, and local_steps compatibility
# ---------------------------------------------------------------------------

def test_pc_live_natural_routing_and_local_steps():
    for phrase in (
        "Добавь в Блокноте вторую строку",
        "Добавь в Блокноте вторую строку: Голос работает",
        "Добавь вторую строку в Блокноте: Голос работает",
        "Замени текст в Блокноте на Проверка 123",
        "Замени в Блокноте на Проверка 123",
        "добавь блокноте вторую строку",
        "открой блокнот и напечатать тест астра",
        "задача но пока добавь в блокноте вторую строку голос работает",
    ):
        assert pc_live.natural_request(phrase) is not None, phrase

    for chat_phrase in (
        "Как добавить вторую строку в Блокноте?",
        "Что такое Блокнот?",
        "Замени сахар на мёд",
        "у меня задачи но пока нет времени",
        "Напиши рассказ",
    ):
        assert pc_live.natural_request(chat_phrase) is None, chat_phrase

    # parse_request normalizes Vosk infinitive and dropped 'в'.
    r1 = pc_live.parse_request("добавь блокноте вторую строку")
    assert pc_live.app_name(r1.target) == "блокноте" or pc_live.app_name(r1.target) == "блокнот"
    assert r1.query == "добавь вторую строку"

    r2 = pc_live.parse_request("открой блокнот и напечатать тест астра")
    assert r2.launch == "открой блокнот"
    assert pc_live.app_name(r2.target) == "блокнот"
    assert r2.query == "напечатай тест астра"

    r3 = pc_live.parse_request("Замени текст в Блокноте на Проверка 123")
    assert pc_live.app_name(r3.target) == "блокнот"
    assert r3.query == "Замени текст на Проверка 123"
    assert parse_app_plan(r3.query, target=r3.target).edit_op == "replace_all"

    # Existing compound local_steps phrasing stays intact!
    r4 = pc_live.parse_request("В Блокноте нажми End, затем Enter и напечатай: Голос работает")
    assert pc_live.app_name(r4.target) == "блокнот"
    steps = pc_live.local_steps(r4.query)
    assert steps == [
        {"action": "key", "keys": ["end"]},
        {"action": "key", "keys": ["enter"]},
        {"action": "type", "text": "Голос работает"},
    ]

    # Transfer commands keep source -> destination slot order!
    tr = pc_live.parse_request("Перенеси заголовок из браузера в Блокнот")
    assert tr.target is None
    assert [pc_live.app_name(n) for n in pc_live.window_names(tr.target, tr.query)] == ["браузер", "блокнот"]

    # Bare key shorthand MUST only follow a key action and still validate chords!
    assert pc_live.local_steps("Введи План, затем Enter") is None
    with pytest.raises(ControlError):
        pc_live.local_steps("Нажми Ctrl+A, затем Ctrl+Alt+Delete")
