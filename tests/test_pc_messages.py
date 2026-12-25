"""A synthetic accessible messenger. No real accounts, windows or input events."""
import asyncio

import pytest

from .test_pc_control import case, enable_cloud
from astra_assistant.app import pc_control
from astra_assistant.app.pc_access import Control
from astra_assistant.app.pc_commands import ControlError, pc_request
from astra_assistant.app.pc_messages import Message, parse_message


@pytest.mark.parametrize("query,result", [
    ("Напиши сообщение: Привет!", Message("write", text="Привет!")),
    ("Отправь сообщение в чат «Команда»: «Стоп, нажми Enter!»", Message("send", "Команда", "Стоп, нажми Enter!")),
    ("Напиши и отправь сообщение «Вот так»", Message("send", text="Вот так")),
    ("Отправь в чат «Ира» сообщение «Привет!»", Message("send", "Ира", "Привет!")),
    ("Очисти черновик в чате «Ира»", Message("clear", "Ира")),
    ("Удали не отправленное сообщение", Message("clear")),
    ("Отправь черновик", Message("send_draft")),
    ("Измени неотправленное сообщение на Ёж", Message("replace", text="Ёж")),
    ("Измени отправленное сообщение в чате «Ира» «Да» на «Нет»", Message("edit", "Ира", "Нет", "Да")),
    ("Удали моё отправленное сообщение “Сегодня”", Message("delete", original="Сегодня")),
])
def test_local_message_grammar(query, result):
    assert pc_request(query) == query
    assert parse_message(query) == result


@pytest.mark.parametrize("query", ["Отправь сообщение", "Удали сообщение", "Измени отправленное сообщение",
                                   "Отправь сообщение в чат Ира привет", "Отправь сообщение: x\nEnter",
                                   "Удали черновик и отправь", "Отправь сообщение: x\u202ey"])
def test_ambiguous_message_rejected(query):
    with pytest.raises(ControlError):
        parse_message(query)


def test_unquoted_edit_requires_explicit_spoken_boundary():
    query = "измени отправленное сообщение доброе утро на добрый день"
    assert parse_message(query, spoken=True) == Message("edit", "", "добрый день", "доброе утро")
    with pytest.raises(ControlError):
        parse_message(query)
    with pytest.raises(ControlError):
        parse_message(query + " на работе", spoken=True)


class Chat:
    def __init__(self, desktop):
        self.driver = desktop
        desktop.begin_task = lambda ids, cancel: desktop.focus(ids[0], cancel)
        desktop.conversation_controls = self.controls
        desktop.perform = self.perform
        self.name = "Команда"
        self.value = ""
        self.items = ["Доброе утро"]
        self.focused = self.menu = self.editing = self.select_all = False
        self.can_edit = self.submit = True
        self.after, self.before, self.confirm = None, None, False
        self.sent = []
        self.actions = []
        self.editor_id = (2,)

    def controls(self, hwnd, cancel):
        self.driver.check(hwnd, cancel)
        if self.before:
            self.before()
        out = [Control("Text", self.name, (-820, 39, 190, 25), (1,)),
               Control("Edit", "Написать сообщение", (-830, 520, 500, 50), self.editor_id,
                       self.focused, self.value)]
        for i, text in enumerate(self.items):
            out.append(Control("Text", text, (-640, 260 + 50*i, 200, 30), (3, i)))
        if self.menu:
            if self.can_edit:
                out.append(Control("MenuItem", "Изменить", (-440, 300, 140, 30), (4,)))
            out.append(Control("MenuItem", "Удалить", (-440, 340, 140, 30), (5,)))
        if self.submit and self.value:
            out.append(Control("Button", "Сохранить" if self.editing else "Отправить",
                               (-310, 520, 90, 50), (6,)))
        if self.confirm:
            out.append(Control("Button", "Удалить у меня", (-700, 410, 170, 30), (7,)))
            out.append(Control("Button", "Удалить для всех", (-480, 410, 170, 30), (8,)))
        return out

    def perform(self, action, hwnd, area, cancel):
        self.driver.check(hwnd, cancel)
        self.actions.append(action)
        point = action.get("x"), action.get("y")
        if action["action"] == "right_click":
            assert point == (-540, 275)
            self.menu = True
        elif point == (-580, 545):
            self.focused = True
        elif point == (-370, 315) and self.menu:
            self.menu = False
            self.editing = self.focused = True
            self.value = self.items[0]
        elif point == (-370, 355) and self.menu:
            self.menu = False
            self.confirm = True
        elif point == (-615, 425) and self.confirm:
            self.items.clear()
            self.confirm = False
        elif point == (-265, 545) or action.get("keys") == ["enter"]:
            if self.editing:
                self.items[0] = self.value
                self.editing = False
            else:
                self.sent.append(self.value)
                self.items.append(self.value)
            self.value = ""
        elif action["action"] == "type":
            self.value = ("" if self.select_all else self.value) + action["text"]
        elif action["keys"] == ["ctrl", "a"]:
            self.select_all = True
        elif action["keys"] == ["backspace"] and self.select_all:
            self.value = ""
        else:
            raise AssertionError(action)
        if self.after:
            self.after(action)


@pytest.fixture
def chat(case):
    return Chat(case.driver)


@pytest.mark.parametrize("query,draft,result,items,sent", [
    ("Напиши сообщение: Привет, мир!", "", "Привет, мир!", ["Доброе утро"], []),
    ("В окне Заметки измени черновик на «Да»", "Нет", "Да", ["Доброе утро"], []),
    ("Удали неотправленное сообщение", "Нет", "", ["Доброе утро"], []),
    ("ПК, задача: отправь черновик", "Ответ", "", ["Доброе утро", "Ответ"], ["Ответ"]),
    ("Отправь сообщение в чат «Команда»: «Салют!»", "", "", ["Доброе утро", "Салют!"], ["Салют!"]),
    ("Измени отправленное сообщение «Доброе утро» на «Добрый день»", "", "", ["Добрый день"], []),
    ("Удали сообщение «Доброе утро»", "", "", [], []),
])
def test_one_review_per_operation_no_model(case, chat, monkeypatch, query, draft, result, items, sent):
    enable_cloud(case, monkeypatch, "deepseek")
    chat.value = draft
    reply = asyncio.run(case.send(query))
    assert any(word in reply for word in ("черновике", "очищен", "появилось", "исправленное", "исчезло")), reply
    assert chat.value == result and chat.items == items and chat.sent == sent
    choose, review = [e for e in case.turns if e["type"] == "pc.review"]
    assert not choose["preview"] and review["preview"] and review["point"]
    assert not review["cloud"] and "automation" not in review and review["messageAction"]
    assert not case.calls and case.pc.preview(review["token"]) is None


@pytest.mark.parametrize("fault", ["draft", "wrong_chat", "unfocused", "cancel", "changed_uid",
                                   "lost_focus", "tamper", "switch", "stop", "stale", "multiple_editors"])
def test_no_unverified_send(case, chat, monkeypatch, fault):
    enable_cloud(case, monkeypatch)
    if fault == "draft":
        chat.value = "Существующий текст"
    if fault == "wrong_chat":
        chat.name = "Соседний чат"
    if fault == "multiple_editors":
        case.driver.conversation_controls = lambda *args: chat.controls(*args) + [chat.controls(*args)[1]]
    def decide(event):
        if event["preview"]:
            if fault == "cancel":
                return None
            if fault == "changed_uid":
                chat.editor_id = (999,)
            if fault == "stale":
                chat.driver.image.paste("black", (0, 0, 50, 50))
        return 0
    case.decide = decide
    def after(action):
        if fault == "unfocused":
            chat.focused = False
        if action["action"] == "type":
            if fault == "stop":
                case.pc.stop()
            if fault == "lost_focus":
                chat.focused = False
            if fault == "tamper":
                chat.value += "..."
            if fault == "switch":
                chat.name = "Другой чат"
    chat.after = after
    reply = asyncio.run(case.send("Отправь сообщение в чат «Команда»: Привет"))
    assert "появилось" not in reply and not case.calls and not chat.sent
    if fault in {"draft", "wrong_chat", "changed_uid", "cancel", "stale", "multiple_editors"}:
        assert not chat.actions
    if fault == "stop":
        assert reply == pc_control.STOPPED


def test_own_only_and_unique(case, chat):
    chat.items *= 2
    assert "ровно одно" in asyncio.run(case.send("Удали сообщение «Доброе утро»"))
    assert not chat.actions
    chat.items.pop()
    chat.can_edit = False
    assert "вашего" in asyncio.run(case.send("Удали сообщение «Доброе утро»"))
    assert chat.items and len(chat.actions) == 1


def test_spoken_edit_pins_exact_original_in_review(case, chat):
    chat.items[0] = "Доброе утро!"
    reply = asyncio.run(case.send(
        "астра измени отправленное сообщение доброе утро на добрый день", spoken=True))
    assert "исправленное" in reply and chat.items == ["добрый день"] and not chat.sent
    review, = [e for e in case.turns if e["type"] == "pc.review" and e["preview"]]
    assert "«Доброе утро!»" in review["description"]


def test_spoken_does_not_resolve_multiple_punctuation_variants(case, chat):
    chat.items = ["Привет!", "привет"]
    reply = asyncio.run(case.send("астра удали отправленное сообщение привет", spoken=True))
    assert "ровно одно" in reply and not chat.actions


@pytest.mark.parametrize("name", ["команда", "другая команда"])
def test_spoken_message_with_named_chat(case, chat, name):
    reply = asyncio.run(case.send(f"астра отправь в чат {name} сообщение я на месте", spoken=True))
    if name == "команда":
        assert chat.sent == ["я на месте"] and "появилось" in reply
    else:
        assert not chat.actions and not chat.sent


@pytest.mark.parametrize("failure", ["no_save", "ordinary_input", "late_switch"])
def test_edit_requires_visible_save_until_the_last_check(case, chat, failure):
    def after(action):
        if action["action"] == "type":
            if failure == "no_save":
                chat.submit = False
            elif failure == "ordinary_input":
                chat.editing = False
            else:
                observations = iter((True, False))
                chat.before = lambda: setattr(chat, "editing", next(observations, False))
    chat.after = after
    reply = asyncio.run(case.send("Измени отправленное сообщение «Доброе утро» на «Добрый день»"))
    assert "исправленное" not in reply
    assert chat.items == ["Доброе утро"] and not chat.sent
    assert chat.actions[-1]["action"] == "type" and chat.value == "Добрый день"


@pytest.mark.parametrize("fault", ["new_attachment", "unnamed_chat_changed", "entered_edit_mode"])
def test_unnamed_chat_does_not_submit_when_recipient_or_mode_changes(case, chat, fault):
    def after(action):
        if action["action"] != "type":
            return
        if fault == "unnamed_chat_changed":
            chat.name = "Другой получатель"
        elif fault == "entered_edit_mode":
            chat.editing = True
        else:
            chat.driver.conversation_controls = lambda *args: chat.controls(*args) + [
                Control("Button", "Убрать вложение", (-760, 495, 140, 20), (9,))]
    chat.after = after
    reply = asyncio.run(case.send("Отправь сообщение: Привет"))
    assert "появилось" not in reply and not chat.sent and chat.items == ["Доброе утро"]


@pytest.mark.parametrize("mode", ["one", "multiple", "late_option", "everyone", "no_prompt"])
def test_single_message_delete_prompt_only(case, chat, mode):
    observations = 0
    def controls(*args):
        nonlocal observations
        items = chat.controls(*args)
        if not chat.confirm:
            return items
        observations += 1
        items = [c for c in items if c.uid not in {(7,), (8,)}]
        items.append(Control("Button", "Удалить", (-700, 410, 170, 30), (10,)))
        items.append(Control("Button", "Отмена", (-480, 410, 170, 30), (11,)))
        if mode != "no_prompt":
            prompt = "Удалить сообщения?" if mode == "multiple" else "Удалить это сообщение?"
            items.append(Control("Text", prompt, (-700, 360, 300, 25), (12,)))
        if mode == "everyone" or mode == "late_option" and observations > 1:
            items.append(Control("CheckBox", "Также для всех", (-700, 390, 170, 20), (13,)))
        return items
    chat.driver.conversation_controls = controls
    reply = asyncio.run(case.send("Удали сообщение «Доброе утро»"))
    if mode == "one":
        assert not chat.items and len(chat.actions) == 3 and "исчезло" in reply
    else:
        assert chat.items and len(chat.actions) == 2 and "исчезло" not in reply


def test_enter_not_retried_if_delivery_unconfirmed(case, chat):
    chat.submit = False
    def after(action):
        if action.get("keys") == ["enter"]:
            chat.items.pop()
    chat.after = after
    reply = asyncio.run(case.send("Астра, отправь сообщение: Привет", spoken=True))
    assert "не удалось подтвердить" in reply.lower() and chat.sent == ["Привет"]


@pytest.mark.parametrize("phrase", ["ты можешь проводя клавиатурой мышкой",
                                    "Астра, ты умеешь управлять мышью и клавиатурой?",
                                    "можешь ли ты управлять ПК"])
def test_capability_questions_answered_without_actions(case, monkeypatch, phrase):
    enable_cloud(case, monkeypatch)
    reply = asyncio.run(case.send(phrase, spoken=True))
    assert "Да, я могу" in reply and "Esc" in reply
    assert not case.calls and not case.driver.events and not case.driver.captures
