"""End-to-end review boundaries for the spoken Notepad flow."""
import asyncio
from dataclasses import replace

import pytest

from astra_assistant.app.pc_control import _Review, _parse_voice_review_decision
from astra_assistant.tests.test_skydive_e2e_voice_notepad import _FakeNotepadDriver, _make_env
from astra_assistant.tests.test_skydive_universal_voice import _make_runtime, _wait_for


def _voice_env(tmp_path, *, wake=False, mode="review", phrases=()):
    drv = _FakeNotepadDriver(initial_text="Первая")
    rt, core, tts, _ = _make_runtime(tmp_path, rows=drv.windows(), wake_only=wake,
                                    pc_mode=mode, stt_responses=phrases)
    rt.services.pc.driver_factory = lambda: drv
    rt.loop, rt.exit = asyncio.get_running_loop(), asyncio.Event()
    return rt, drv


def _speak(rt, *, start=True):
    if start:
        rt.handle({"type": "speech.start"}, b"")
    rt.handle({"type": "speech", "vad_ms": 1200}, b"\x01\x02" * 160)


@pytest.mark.parametrize("case", ["later_review", "no_onset", "later_clarification"])
def test_consent_never_moves_to_a_new_prompt(tmp_path, case):
    async def exercise():
        direct = case == "later_clarification"
        wake = case == "later_review"
        rt, drv = _voice_env(tmp_path, wake=wake, mode="direct" if direct else "review")
        svc, pc, tid = rt.services, rt.services.pc, rt.services.thread_id
        gate, transcribing = asyncio.Event(), asyncio.Event()

        async def slow(*args):
            transcribing.set()
            await gate.wait()
            return "Астра, да" if wake else "Да, разрешаю"

        rt.local.transcribe = slow

        async def ask(value):
            return await pc.run("Замени текст в Блокноте на " + value, svc, tid,
                                lambda *a, **k: None, microphone=True)

        pending = None
        try:
            if direct:
                assert "Разрешить" in await ask("Один")
            if case != "no_onset":
                _speak(rt)
                await asyncio.wait_for(transcribing.wait(), 2)
            if direct:
                assert "Разрешить" in await ask("Два")
            else:
                pending = asyncio.create_task(ask("Два"))
                assert await _wait_for(lambda: pc.has_pending_review(tid))
            if case == "no_onset":
                _speak(rt, start=False)
            gate.set()
            await asyncio.gather(*list(rt.tasks), return_exceptions=True)
            assert pc.has_pending_clarification(tid) if direct else pc.has_pending_review(tid)
            assert drv.doc.text == "Первая"
        finally:
            pc.stop()
            if pending:
                await asyncio.wait_for(pending, 2)
            await svc.aclose()
    asyncio.run(exercise())


@pytest.mark.parametrize("manual, spoken", [(True, "Да"), (False, "Да?"), (False, "не расслышал"),
                                             (False, "Эй, Сири, да"), (False, "Да, Алиса")])
def test_ambiguous_audio_preserves_review_and_never_goes_to_chat(tmp_path, manual, spoken):
    async def exercise():
        rt, drv = _voice_env(tmp_path, phrases=[spoken])
        svc, pc, tid = rt.services, rt.services.pc, rt.services.thread_id
        pending = asyncio.create_task(pc.run("Замени текст в Блокноте на Два", svc, tid,
                                             lambda *a, **k: None, microphone=not manual))
        try:
            assert await _wait_for(lambda: pc.has_pending_review(tid))
            token = pc.review_token(tid)
            _speak(rt)
            await rt._recognition
            assert token == pc.review_token(tid)
            assert drv.doc.text == "Первая"
            assert not any(e["type"] == "chat.user" for e in rt.core.events)
        finally:
            pc.stop()
            await asyncio.wait_for(pending, 2)
            await svc.aclose()
    asyncio.run(exercise())


@pytest.mark.parametrize("sensitive", [False, True])
def test_one_step_never_starts_an_autonomous_plan(tmp_path, sensitive):
    async def exercise():
        rt, drv = _voice_env(tmp_path, mode="direct")
        svc, pc, tid = rt.services, rt.services.pc, rt.services.thread_id
        svc.save(profile=dict(svc.profile, provider="deepseek", model="deepseek-chat"))
        tid = svc.thread_id
        svc.pc_cloud = sensitive
        async def step(*args, **kwargs):
            return "STEP"
        async def auto(*args, **kwargs):
            return "AUTO"
        pc._plan, pc._auto_plan = step, auto
        query = "В Блокноте сохрани документ как отчёт" if sensitive else "В Блокноте исправь орфографию"
        pending = asyncio.create_task(pc.run(query, svc, tid, lambda *a, **k: None, microphone=True))
        try:
            assert await _wait_for(lambda: pc.has_pending_review(tid)), pending.result() if pending.done() else ""
            assert pc.try_voice_resolve_review(tid, "Один шаг") == "approved"
            assert await pending == "STEP"
        finally:
            pc.stop()
            await svc.aclose()
    asyncio.run(exercise())


def test_barge_in_after_last_prompt_block_renews_playback_for_result(tmp_path):
    async def exercise():
        rt, drv = _voice_env(tmp_path, phrases=["Замени текст в Блокноте на Второй", "Да, разрешаю"])
        try:
            _speak(rt)
            assert await _wait_for(lambda: rt.core.written_epochs)
            previous = rt.epoch
            rt.core.cancel_playback(previous)
            rt.handle({"type": "barge_in", "epoch": previous}, b"")
            _speak(rt)
            await asyncio.wait_for(asyncio.gather(*list(rt.tasks)), 3)
            assert drv.doc.text == "Второй"
            assert rt.core.written_epochs[-1] != previous
            assert any(e["type"] == "chat.done" and not e["cancelled"] for e in rt.core.events)
        finally:
            await rt.services.aclose()
    asyncio.run(exercise())


def test_neither_an_incidental_title_nor_a_question_can_approve():
    review = _Review("first", None, 1, None, 1, False, True,
                     labels=("notepad.exe — Пример",), voice_allowed=True, has_automation=True)
    for line in ("Да?", "«Да»", "Пример", "первый", "запомни", "Не разрешаю?"):
        assert _parse_voice_review_decision(review, line) is None
    assert _parse_voice_review_decision(review, "Да") == ("approve", 0)
    assert _parse_voice_review_decision(review, "Автоматически") == ("auto", (0,))
    manual = replace(review, voice_allowed=False)
    assert _parse_voice_review_decision(manual, "Да") is None
    assert _parse_voice_review_decision(manual, "Отмена") == ("deny", None)
    multi = replace(review, count=2, labels=("notepad.exe — Первый", "notepad.exe — Пример"))
    assert _parse_voice_review_decision(multi, "Пример") is None
    assert _parse_voice_review_decision(multi, "окно Пример") == ("approve", 1)


def test_delayed_recognition_does_not_authorize_next_review(tmp_path):
    async def exercise():
        env = _make_env(tmp_path, initial_text="Первая", pc_mode="review")
        svc, pc = env.svc, env.svc.pc
        thread = svc.thread_id

        async def open_review(value):
            task = asyncio.create_task(pc.run("Замени текст в Блокноте на " + value, svc, thread,
                                              lambda *a, **k: None, microphone=True))
            assert await _wait_for(lambda: pc.has_pending_review(thread))
            return task, pc.review_token(thread)

        first, old = await open_review("Один")
        assert pc.resolve(old, None)
        await first
        second, new = await open_review("Два")
        assert old != new
        assert pc.try_voice_resolve_review(thread, "Да", expected_token=old) is None
        assert pc.review_token(thread) == new
        assert pc.try_voice_resolve_review(thread, "Нет", expected_token=new) == "denied"
        assert "Остановлено" in await second
        assert env.drv.doc.text == "Первая"
        await svc.aclose()

    asyncio.run(exercise())


def test_runtime_spoken_notepad_review_barge_in_and_consent(tmp_path):
    async def exercise():
        driver = _FakeNotepadDriver(initial_text="Проверка 123")
        rt, core, tts, _ = _make_runtime(tmp_path, rows=driver.windows(), pc_mode="review",
                                        stt_responses=["Добавь в Блокноте вторую строку",
                                                       "Голос работает", "Да, разрешаю"])
        rt.services.pc.driver_factory = lambda: driver
        rt.loop = asyncio.get_running_loop()
        rt.exit = asyncio.Event()
        pc = rt.services.pc

        def say():
            rt.handle({"type": "speech.start"}, b"")
            rt.handle({"type": "speech", "vad_ms": 1200}, b"\x01\x02" * 160)

        try:
            say()
            assert await _wait_for(lambda: any(e["type"] == "chat.done" for e in core.events))
            assert pc.has_pending_clarification(rt.services.thread_id)
            say()
            assert await _wait_for(lambda: pc.has_pending_review(rt.services.thread_id))
            assert await _wait_for(lambda: any("голос работает" in line.lower() for line in tts.clauses))
            assert driver.doc.text == "Проверка 123"
            rt.handle({"type": "barge_in", "epoch": rt.epoch}, b"")
            say()
            assert await _wait_for(lambda: driver.doc.text == "Проверка 123\nГолос работает")
            await asyncio.gather(*list(rt.tasks), return_exceptions=True)
            assert any(e["type"] == "pc.review.done" for e in core.events)
            assert any(e["type"] == "chat.done" and "проверен" in e["text"] for e in core.events)
        finally:
            pc.stop()
            await rt.services.aclose()

    asyncio.run(exercise())


def test_barge_in_after_readback_keeps_result_and_empty_speech_does_not_overwrite_it(tmp_path):
    async def exercise():
        driver = _FakeNotepadDriver(initial_text="Проверка 123")
        rt, core, tts, _ = _make_runtime(tmp_path, rows=driver.windows(), pc_mode="review",
                                        stt_responses=["Добавь в Блокноте вторую строку Голос работает",
                                                       "Да, разрешаю", ""])
        rt.services.pc.driver_factory = lambda: driver
        rt.loop, rt.exit = asyncio.get_running_loop(), asyncio.Event()
        reading_result = asyncio.Event()
        synthesize = tts.synthesize_stream

        async def hold_result(text, *args):
            async for chunk in synthesize(text, *args):
                yield chunk
            if "проверен" in text:
                reading_result.set()
                await asyncio.Event().wait()

        def say(id_):
            rt.handle({"type": "speech.start"}, b"")
            rt.handle({"type": "speech", "id": id_, "vad_ms": 1200}, b"\x01\x02" * 160)

        tts.synthesize_stream = hold_result
        try:
            say("edit")
            assert await _wait_for(lambda: rt.services.pc.has_pending_review(rt.services.thread_id))
            assert driver.doc.text == "Проверка 123"
            say("approval")
            await asyncio.wait_for(reading_result.wait(), 4)
            assert driver.doc.text == "Проверка 123\nГолос работает"
            rt.handle({"type": "barge_in", "epoch": rt.epoch}, b"")
            say("empty")
            assert await _wait_for(lambda: not rt.tasks)
            done = [e for e in core.events if e["type"] == "chat.done" and e["id"] == "edit"]
            assert len(done) == 1 and done[0]["cancelled"] is False, done
            assert done[0]["audio_interrupted"] is True and "проверен" in done[0]["text"]
            assert not any(e["type"] == "error" for e in core.events)
            assert driver.doc.text == "Проверка 123\nГолос работает"
        finally:
            rt.services.pc.stop()
            await rt.services.aclose()

    asyncio.run(exercise())
