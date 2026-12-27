"""Runtime and editor boundaries. Real Windows checks live in scripts/notepad_acceptance.py."""
import asyncio
from concurrent.futures import Future
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from astra_assistant.app import pc_control
from astra_assistant.app.pc_live import LiveDesktop
from astra_assistant.app.providers.speech_signal import SpeechSignal
from astra_assistant.app.voice_access import sync_wake_only
from astra_assistant.app.voice_activity import EchoGate
from astra_assistant.tests.test_google_pc06_stop import _drain_runtime_tasks, _make_runtime_new_harness
from astra_assistant.tests.test_skydive_e2e_voice_notepad import _FakeNotepadDriver, _make_env


def test_runtime_barge_in_and_pcm_preserve_the_original_goal(tmp_path):
    async def exercise():
        env = _make_runtime_new_harness(tmp_path)
        rt, svc = env.runtime, env.services
        drv = _FakeNotepadDriver(initial_text="Первая")
        svc.pc.live = LiveDesktop()
        svc.pc.live.hands_free = True
        svc.pc.driver_factory = lambda: drv
        env.core.capture_running.return_value = True
        rt.local = SimpleNamespace(process=None)
        phrases = ["Добавь в Блокноте вторую строку", "Текст второй строки Голос работает", "Да, разрешаю"]
        try:
            for i, phrase in enumerate(phrases):
                # Native path supplies an aligned PCM buffer with its own STT future.
                rt.handle({"type": "speech.start"}, b"")
                if i:
                    rt.handle({"type": "barge_in", "epoch": rt.epoch}, b"")
                transcript = Future()
                transcript.set_result(phrase)
                rt.handle({"type": "speech", "id": f"mic-{i}", "transcript": transcript}, bytes(1024))
                await _drain_runtime_tasks(rt)
                result = [e for e in env.events if e["type"] == "chat.done" and e["id"] == f"mic-{i}"]
                assert len(result) == 1 and not result[0]["cancelled"], result
                assert svc.pc.task_context()["goal"] == phrases[0]
                if i < 2:
                    assert svc.pc.has_pending_clarification(svc.thread_id)
                    assert drv.doc.text == "Первая"
            assert "текст проверен" in result[0]["text"]
            assert drv.doc.text == "Первая\nГолос работает"
            assert not svc.pc.has_pending_clarification(svc.thread_id)
            assert not any(e["type"] == "pc.review" for e in env.events)
        finally:
            await svc.aclose()
    asyncio.run(exercise())


def test_permission_is_not_payload_and_correction_is_reconfirmed(tmp_path):
    env = _make_env(tmp_path, initial_text="один")
    send = lambda line: asyncio.run(env.send(line))
    send("Добавь в Блокноте вторую строку")
    assert "Какой текст" in send("Да, разрешаю")
    assert "Ошибочный" in send("Текст Ошибочный")
    assert "Голос работает" in send("Новый текст Голос работает")
    assert "не начат" in send("Да?")
    assert env.drv.doc.text == "один"
    assert "проверен" in send("Разрешаю использовать клавиатуру")
    assert env.drv.doc.text == "один\nГолос работает"


@pytest.mark.parametrize("change", ["field", "process", "content", "selection", "focus", "mode", "caption"])
def test_reject_different_document_after_consent(tmp_path, change):
    env = _make_env(tmp_path, initial_text="один")
    drv = env.drv
    asyncio.run(env.send("Добавь в Блокноте вторую строку"))
    asyncio.run(env.send("Голос работает"))
    if change == "field":
        drv.doc = replace(drv.doc, field=drv.doc.field + 1)
    elif change == "process":
        drv.doc = replace(drv.doc, identity=(drv.hwnd, 1, drv.pid, 200.0, 2))
    elif change == "content":
        drv.doc = replace(drv.doc, text="друг")
    elif change == "selection":
        drv.doc = replace(drv.doc, selection=(0, 4))
    elif change == "focus":
        drv.active = 10
    elif change == "mode":
        env.svc.pc_mode = "background"
    else:
        drv.title = "Другой — Блокнот"
    before = drv.doc
    reply = asyncio.run(env.send("Да, разрешаю"))
    assert "отмен" in reply.lower() and "проверен" not in reply.lower(), reply
    assert drv.doc == before
    assert not any(e[0] == "perform" for e in drv.events)


def test_expired_or_unrelated_turn_cannot_approve_an_old_edit(tmp_path, monkeypatch):
    env = _make_env(tmp_path, initial_text="Первая")
    pc, tid = env.svc.pc, env.svc.thread_id
    asyncio.run(env.send("Замени текст в Блокноте на Проба"))
    pc.leave_edit_dialogue(tid)
    assert env.svc.pc_query("Да") is None
    asyncio.run(env.send("Замени текст в Блокноте на Проба"))
    now = pc_control.monotonic()
    monkeypatch.setattr(pc_control, "monotonic", lambda: now + 91)
    assert not pc.matches_clarification(tid, "Да")
    assert pc.task_context()["state"] == "idle"
    assert env.drv.doc.text == "Первая"


def test_a_new_microphone_session_cannot_inherit_a_voice_approval(tmp_path):
    env = _make_env(tmp_path, initial_text="Первая")
    pc, tid = env.svc.pc, env.svc.thread_id
    asyncio.run(env.send("Замени текст в Блокноте на Проба"))
    assert pc.matches_clarification(tid, "Да")
    pc.leave_edit_dialogue(tid, voice_only=True)
    assert not pc.matches_clarification(tid, "Да")
    asyncio.run(env.send("Добавь в Блокноте вторую строку", spoken=False))
    pc.leave_edit_dialogue(tid, voice_only=True)
    assert pc.matches_clarification(tid, "Голос работает")
    assert env.drv.doc.text == "Первая"


def test_second_line_is_positional_and_keeps_existing_lines(tmp_path):
    env = _make_env(tmp_path, initial_text="Раз 👋\nДва\nТри")
    env.drv.doc = replace(env.drv.doc, selection=(0, 2))
    result = asyncio.run(env.send("Добавь в Блокноте вторую строку: Голос работает", spoken=False))
    assert "проверен" in result
    assert env.drv.doc.text == "Раз 👋\nГолос работает\nДва\nТри"


@pytest.mark.parametrize("phrase", ["В Блокноте напечатай", "Напечатай в Блокноте", "В Блокноте введи текст"])
def test_incomplete_typing_is_a_clarification(tmp_path, phrase):
    env = _make_env(tmp_path)
    send = lambda line: asyncio.run(env.send(line))
    assert "Какой текст" in send(phrase)
    assert "Разрешить" in send("Текст Голос работает")
    assert not env.drv.doc.text
    assert "проверен" in send("Да, разрешаю")
    assert env.drv.doc.text == "Голос работает"


def test_asr_case_and_literal_payload_are_separate(tmp_path):
    env = _make_env(tmp_path, initial_text="Первая")
    send = lambda line: asyncio.run(env.send(line))
    assert "Разрешить" in send("заменить тексту блокноте на проверка сто двадцать три")
    assert "проверен" in send("Да, разрешаю")
    assert env.drv.doc.text == "проверка сто двадцать три"
    assert "проверен" in send("добавь блокноте вторую строку с текстом Голос работает")
    assert "проверен" in send("Добавь в Блокноте вторую строку: заменить текстов блокноте  здесь!")
    assert env.drv.doc.text == "проверка сто двадцать три\nзаменить текстов блокноте  здесь!\nГолос работает"


def test_live_fifine_clipped_first_preposition(tmp_path):
    env = _make_env(tmp_path, initial_text="Проверка 123")
    send = lambda line: asyncio.run(env.send(line))
    assert "Какой текст" in send("блокноте добавь вторую строку")
    assert "Разрешить" in send("голос работает")
    assert "проверен" in send("да разрешаю")
    assert env.drv.doc.text == "Проверка 123\nголос работает"
    assert env.svc.pc_query("блокноте не добавь вторую строку") is None


@pytest.mark.parametrize("request_text", [
    "Добавь в блокноты вторую строку", "В блок ноте добавь вторую строку",
    "Добавь в блогноте вторую строку", "В блокноти добавь вторую строку",
    "Добавь вторую строку в блогноте", "Блогноте добавь вторую строку",
    "Задача на ПК: Добавь в блогноте вторую строку, пожалуйста",
])
def test_similar_spoken_app_name_needs_its_own_answer(tmp_path, request_text):
    env = _make_env(tmp_path, initial_text="Проверка 123")
    send = lambda line: asyncio.run(env.send(line))
    assert "имели в виду Блокнот" in send(request_text)
    assert not env.svc.pc.matches_clarification(env.svc.thread_id, "Да?")
    assert "Какой текст" in send("Да")
    assert "Разрешить" in send("Голос работает")
    assert env.drv.doc.text == "Проверка 123"
    assert "проверен" in send("Да, разрешаю")
    assert env.drv.doc.text == "Проверка 123\nГолос работает"


def test_suggestion_keeps_literal_and_cannot_authorize_input(tmp_path):
    env = _make_env(tmp_path, initial_text="Первая")
    send = lambda line: asyncio.run(env.send(line))
    request = "Добавь в блокноты вторую строку: Голос работает"
    assert "имели в виду Блокнот" in send(request)
    assert "Голос работает" in send("Да, Блокнот")
    assert "Остановлено" in send("Нет")
    assert env.drv.doc.text == "Первая"
    assert "имели в виду Блокнот" in send(request)
    env.drv.doc = replace(env.drv.doc, field=env.drv.doc.field + 10)
    assert "отмен" in send("Да")
    assert env.drv.doc.text == "Первая"
    assert not any(e[0] == "perform" for e in env.drv.events)


def test_no_fuzzy_match_inside_dictation_questions_or_other_apps():
    from astra_assistant.app.pc_live import suggested_editor
    for phrase in ("Добавь в браузере вторую строку", "Добавь в калькуляторе вторую строку",
                   "Добавь в блокноты вторую строку?", "Не добавь в блокноты вторую строку",
                   "Напечатай: добавь в блокноты вторую строку", "В блокноты не добавь вторую строку",
                   "В блокноте добавь вторую строку", "Добавь в редакторе вторую строку",
                   "Добавь в блокпосте вторую строку", "Напечатай блогноте"):
        assert suggested_editor(phrase) is None


def test_repeat_does_not_extend_consent_or_become_input(tmp_path):
    env = _make_env(tmp_path, initial_text="Раз")
    assert "Какой текст" in asyncio.run(env.send("Добавь в Блокноте вторую строку"))
    before = env.svc.pc._clarification
    assert "Какой текст" in asyncio.run(env.send("Да?"))
    assert env.svc.pc._clarification is before
    assert env.drv.doc.text == "Раз"


@pytest.mark.parametrize("event", ["none", "switch", "change", "duplicate", "deny"])
def test_new_editor_opened_behind_origin_activates_only_after_consent(tmp_path, monkeypatch, event):
    env = _make_env(tmp_path, open_notepad=False, pc_mode="review")
    drv, pc = env.drv, env.svc.pc
    drv.notepad_binding = lambda hwnd, cancel: drv.doc
    monkeypatch.setattr(pc_control, "_LAUNCH_TIMEOUT", 1.8)
    def launch(_):
        drv.open_notepad = True
        if event == "duplicate":
            drv.other_rows.append(dict(id=2010, pid=2, app="notepad.exe", title=drv.title))
        return "Готово."
    env.svc.execute = launch
    resolve = pc.resolve
    def respond(token, index):
        assert drv.active == 10 and not drv.events
        if event == "switch":
            drv.active = 333
        if event == "change":
            drv.doc = replace(drv.doc, field=380)
        return resolve(token, None if event == "deny" else index)
    pc.resolve = respond
    result = asyncio.run(env.send("Открой Блокнот и напечатай: Тест Astra", spoken=False))
    if event == "none":
        assert "Готово" in result
        assert drv.doc.text == "Тест Astra"
    else:
        assert not any(e[0] == "perform" for e in drv.events)
        assert not drv.doc.text and "Готово" not in result
        if event in {"deny", "switch", "duplicate"}:
            assert not drv.events
        if event == "duplicate":
            assert not env.reviews
        else:
            assert "Блокнот открыт" in result and "ввод текста" in result


def test_mixed_eol_and_emoji_offsets_are_checked_in_actual_mapping():
    from astra_assistant.app.pc_independent import _native_selection, _native_position, _units
    from astra_assistant.app.pc_commands import ControlError
    from astra_assistant.app.pc_notepad import parse_edit
    raw = "Раз😀\r\nДва\rТри"
    for separator in ("\r", "\r\n"):
        text, selection, basis = _native_selection(raw, separator, (3, _units(raw)))
        assert text == "Раз😀\nДва\nТри"
        assert selection == (3, len(text))
        assert _native_position(text, 5, basis) == 7
        assert _native_position(text, len(text), basis) == _units(raw)
    for offset in (4, 6):
        with pytest.raises(ControlError):
            _native_selection(raw, "\r\n", (0, offset))
    with pytest.raises(ControlError):
        _native_selection(raw, "\r", (8, 8))
    with pytest.raises(ControlError):
        parse_edit("добавь вторую строку: \nX")


def test_partial_failure_counts_only_read_back_steps(tmp_path):
    env = _make_env(tmp_path, initial_text="Раз")
    perform = env.drv.perform
    def lose_final_input(action, *args):
        if action["action"] != "type":
            perform(action, *args)
    env.drv.perform = lose_final_input
    reply = asyncio.run(env.send("Добавь в Блокноте вторую строку: Голос работает", spoken=False))
    assert "проверен" not in reply
    assert "Выполнено" in reply and "перенос строки" in reply
    assert "Осталось" in reply and "ввод текста" in reply
    assert env.drv.doc.text == "Раз\n"


def test_failed_launch_cannot_redirect_review_to_an_old_window(tmp_path, monkeypatch):
    env = _make_env(tmp_path, initial_text="Личное", pc_mode="review")
    drv = env.drv
    def rename(_):
        drv.title = "Без имени — Блокнот"
        return "Готово."
    env.svc.execute = rename
    monkeypatch.setattr(pc_control, "_LAUNCH_TIMEOUT", .18)
    reply = asyncio.run(env.send("Открой Блокнот и напечатай: Тест Astra", spoken=False))
    assert "не удалось проверить" in reply
    assert not drv.events and not env.reviews
    assert drv.doc.text == "Личное"


def test_launch_pin_rechecked_after_review(tmp_path):
    env = _make_env(tmp_path, open_notepad=False, pc_mode="review")
    drv = env.drv
    def launch(_):
        drv.open_notepad = True
        drv.active = drv.hwnd
        return "Готово."
    env.svc.execute = launch
    resolve = env.svc.pc.resolve
    def switched(*args):
        drv.doc = replace(drv.doc, field=500)
        return resolve(*args)
    env.svc.pc.resolve = switched
    result = asyncio.run(env.send("Открой Блокнот и напечатай: Тест Astra", spoken=False))
    assert "Блокнот открыт" in result and "Осталось" in result and "ввод текста" in result
    assert not any(e[0] == "perform" for e in drv.events)


def test_review_prefers_last_external_window_but_still_needs_explicit_approval(tmp_path):
    env = _make_env(tmp_path, pc_mode="review")
    drv = env.drv
    drv.active = 1000  # the panel owns the foreground
    drv.other_rows.insert(0, dict(id=501, app="notepad.exe", pid=drv.pid, title="Другие заметки"))
    env.svc.pc.live.foreground = lambda: (501, 12, drv.pid)
    drv.prepare_live = lambda previous, cancel: previous[0]
    env.auto_approve[0] = False
    reply = asyncio.run(env.send("В Блокноте напечатай: Проба", spoken=False))
    assert reply == pc_control.STOPPED and not drv.events
    assert env.reviews[0]["suggestedIndex"] == 1
    assert len(env.reviews[0]["windows"]) == 2
    assert "Другие заметки" in env.reviews[0]["windows"][1]


def test_ambiguity_keeps_operation_and_payload_until_voice_choice(tmp_path):
    env = _make_env(tmp_path, initial_text="Раз")
    drv = env.drv
    drv.active = 10
    drv.other_rows.append(dict(id=501, app="notepad.exe", pid=drv.pid, title="Другие заметки"))
    drv.notepad_binding = lambda hwnd, cancel: drv.doc
    r = asyncio.run(env.send("Добавь в Блокноте вторую строку: Голос работает"))
    assert "несколько" in r and "номер" in r and not drv.events
    assert env.svc.pc.matches_clarification(env.svc.thread_id, "первое")
    r = asyncio.run(env.send("первое"))
    assert "проверен" in r and drv.doc.text == "Раз\nГолос работает"
    assert all(e[1] == drv.hwnd for e in drv.events)


def test_no_retargeting_after_ambiguous_voice_choice(tmp_path):
    env = _make_env(tmp_path, initial_text="Раз")
    drv = env.drv
    drv.active = 10
    drv.other_rows.append(dict(id=501, app="notepad.exe", pid=drv.pid, title="Другие заметки"))
    assert "несколько" in asyncio.run(env.send("В Блокноте напечатай: Проба"))
    drv.title = "Другой документ"
    assert "отмен" in asyncio.run(env.send("первое")).lower()
    assert not drv.events


@pytest.mark.parametrize("command", [
    "В Блокноте напечатай: Проба",
    "В Блокноте нажми End, затем Enter и напечатай: Проба",
])
@pytest.mark.parametrize("change", ["field", "text", "selection", "focus"])
def test_review_snapshots_each_candidate_before_selection(tmp_path, command, change):
    env = _make_env(tmp_path, initial_text="Раз", pc_mode="review")
    drv, pc = env.drv, env.svc.pc
    drv.active = 10
    drv.other_rows.append(dict(id=501, app="notepad.exe", pid=drv.pid, title="Второе окно"))
    drv.notepad_binding = lambda hwnd, cancel: drv.doc if hwnd == drv.hwnd else replace(drv.doc, field=502)
    drv.begin_task = lambda ids, cancel: drv.focus(ids[0], cancel)
    resolve = pc.resolve

    def tamper(*args):
        if change == "field":
            drv.doc = replace(drv.doc, field=999)
            drv.field_hwnd = 999
        elif change == "text":
            drv.doc = replace(drv.doc, text="Чужой документ")
        elif change == "selection":
            drv.doc = replace(drv.doc, selection=(0, 3))
        elif change == "focus":
            drv.active = 501
        return resolve(*args)

    pc.resolve = tamper
    reply = asyncio.run(env.send(command, spoken=False))
    assert len(env.reviews[0]["windows"]) == 2
    assert "отмен" in reply.lower(), reply
    assert not any(e[0] == "perform" for e in drv.events)


def test_voice_ambiguous_choice_rechecks_each_document_even_when_titles_match(tmp_path):
    env = _make_env(tmp_path, initial_text="Раз")
    drv = env.drv
    drv.active = 10
    drv.other_rows.append(dict(id=501, app="Notepad.exe", pid=drv.pid, title=drv.title))
    drv.notepad_binding = lambda hwnd, cancel: drv.doc if hwnd == drv.hwnd else replace(drv.doc, field=502)
    prompt = asyncio.run(env.send("Добавь в Блокноте вторую строку: Проба"))
    assert "окно 200" in prompt and "окно 501" in prompt
    drv.doc = replace(drv.doc, text="Другой текст")
    reply = asyncio.run(env.send("окно 200"))
    assert "отмен" in reply.lower(), reply
    assert not any(e[0] == "perform" for e in drv.events)


@pytest.mark.parametrize("bad", ["«»", "Привет?", "«незакрыто", "а\nб"])
def test_unusable_correction_invalidates_previous_consent(tmp_path, bad):
    env = _make_env(tmp_path, initial_text="Раз")
    send = lambda line: asyncio.run(env.send(line))
    send("Замени текст в Блокноте на Первый вариант")
    assert "Уточните" in send("Новый текст " + bad)
    assert "заменить" in send("Да")
    assert env.drv.doc.text == "Раз"
    assert "Разрешить" in send("«Голос работает»")
    assert "проверен" in send("Да")
    assert env.drv.doc.text == "Голос работает"


def test_quoted_correction_and_stop(tmp_path):
    env = _make_env(tmp_path, initial_text="Раз")
    send = lambda line: asyncio.run(env.send(line))
    send("Замени текст в Блокноте на Первый вариант")
    prompt = send("Новый текст «Голос работает»")
    assert "«Голос работает»" in prompt and "««" not in prompt
    assert "Остановлено" in send("Новый текст стоп")
    assert not env.svc.pc.has_pending_clarification(env.svc.thread_id)
    assert env.drv.doc.text == "Раз"


def test_dictation_verb_in_reply_cannot_discard_the_requested_second_line(tmp_path):
    env = _make_env(tmp_path, initial_text="Раз")
    asyncio.run(env.send("Добавь в Блокноте вторую строку"))
    reply = asyncio.run(env.send("Напечатай Голос работает"))
    assert "Разрешить" in reply and "вторую строку" in reply
    assert env.drv.doc.text == "Раз"
    asyncio.run(env.send("Да, разрешаю"))
    assert env.drv.doc.text == "Раз\nГолос работает"


def test_native_wake_setting_and_echo_reference_reset():
    native = SimpleNamespace(set_wake_only=Mock())
    sync_wake_only(native, True)
    native.set_wake_only.assert_called_once_with(True)
    gate = EchoGate(sample_rate=16000)
    gate.feed_reference(b"\x00\x20" * 1600, 16000, 3.)
    assert gate._valid > 0
    gate._in_speech = True
    noise = gate._noise_rms
    gate.clear_reference()
    assert gate._valid == 0 and gate._ref_end_ts is None
    assert gate._in_speech and gate._noise_rms == noise


@pytest.mark.parametrize("peak", [600, 1200, 1580, 1650])
def test_no_gain_spike_on_first_consonant(peak):
    signal = SpeechSignal()
    signal.process(np.full(5120, 80, dtype="<i2").tobytes())
    block = signal.block(np.full(512, peak, dtype="<i2").tobytes())
    assert np.abs(np.frombuffer(block, dtype="<i2")).max() <= 3200
