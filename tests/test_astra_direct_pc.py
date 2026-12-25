"""Offline contracts for Astra's chat, voice routing, PCM captions and fake desktop."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from .test_pc_control import case, enable_cloud
from .test_s17_desktop_dialogue import app
from astra_assistant.app.contracts import PcmChunk
from astra_assistant.app.pc_commands import ControlError, parse_model, pc_request


@pytest.mark.parametrize("query, spoken", [
    ("астра открой браузер", True),
    ("Астр, открой браузер", True),
    ("астра открой браузеров", True),
    ("открой браузер Астра", True),
    ("открой браузеров", False),
    ("Астра, открой браузер", False),
])
def test_short_profile_name_and_saved_browser_use_windows_once(app, monkeypatch, query, spoken):
    monkeypatch.setenv("ASTRA_OFFLINE", "0")
    app.services.save(profile=dict(app.services.profile, wake_name="Астр", provider="deepseek",
                                   model="deepseek-flash"),
                      commands=[dict(phrase="открой браузер", action="url",
                                     target="https://example.invalid/", enabled=True)])
    app.pipe.fast_path = app.services.action
    app.pipe.avatar_controls = True
    app.services.stream = Mock(side_effect=AssertionError("No conversational fallback"))
    result = app.send(query, spoken=spoken)
    app.opened.assert_called_once_with("https://example.invalid/")
    app.services.stream.assert_not_called()
    assert result["launch_sent"] is True
    assert app.services.profile["wake_name"] == "Астр"
    assert [x if isinstance(x, str) else x[0] for x in app.trace] == ["speak", "drain", "open"]


def test_failed_launch_is_not_confirmed(app):
    app.opened.side_effect = OSError("private path")
    result = app.send("астра открой браузер", spoken=True)
    assert "не удалось запустить" in result["text"].lower()
    assert "private path" not in str(app.events)
    assert not result.get("launch_sent")


def test_short_name_is_not_fuzzy_or_a_substring(app):
    app.services.profile["wake_name"] = "Астр"
    for text in ("Астроном нажми Enter", "Астор нажми Enter", "Астрахань нажми Enter",
                 "Астра-парк открой браузер", "открой браузеров"):
        assert not app.services.addressed(text, strict=True)[0]
    assert not app.services.accepts_speech("открой браузеров")
    assert not app.services.accepts_speech("Астор нажми Enter")
    app.services.profile["wake_name"] = "Луна"
    assert not app.services.addressed("Астра, открой браузер", strict=True)[0]
    app.opened.assert_not_called()


def test_disabled_saved_browser_not_bypassed_by_transcript_variant(app):
    app.services.save(commands=[dict(phrase="открой браузер", action="url",
                                     target="https://example.invalid/", enabled=False)])
    assert "отключена" in app.send("открой браузеров")["text"]
    app.opened.assert_not_called()


@pytest.mark.parametrize("query,expected", [
    ("кликни мышкой 140 90", dict(action="click", x=-860, y=115)),
    ("наведи мышку на 50 40", dict(action="move", x=-950, y=65)),
    ("перетащи 10 20 в 180 90", dict(action="drag", x=-990, y=45, to_x=-820, to_y=115)),
    ("кликни по центру окна", dict(action="click", x=-600, y=325)),
    ("перемести курсор в центр", dict(action="move", x=-600, y=325)),
    ("прокрути страницу вниз на 4", dict(action="scroll", amount=-4, x=-600, y=325)),
    ("нажми контрол эф", dict(action="key", keys=["ctrl", "f"])),
    ("нажми Ctrl плюс F", dict(action="key", keys=["ctrl", "f"])),
    ("нажми Enter", dict(action="key", keys=["enter"])),
    ("нажми стрелку влево", dict(action="key", keys=["left"])),
    ("нажми пейдж даун", dict(action="key", keys=["pagedown"])),
    ("открой новую вкладку", dict(action="key", keys=["ctrl", "t"])),
    ("перейди в адресную строку", dict(action="key", keys=["ctrl", "l"])),
    ("выдели всё", dict(action="key", keys=["ctrl", "a"])),
    ("напечатай «Москва!»", dict(action="type", text="Москва!")),
])
def test_no_prefix_local_actions_still_review_one_window(case, query, expected):
    assert asyncio.run(case.send(query)) == "Готово."
    assert case.driver.events == [("focus", 90), (90, expected)]
    assert sum(msg["type"] == "pc.review" for msg in case.turns) == 1
    assert not case.driver.captures and not case.calls


def test_pointer_is_bound_before_confirmation_and_cannot_jump(case):
    case.driver.pointer = lambda: (20, (-700, 111))
    def approve(msg):
        assert len(msg["windows"]) == 1
        case.driver.pointer = lambda: (90, (100, 200))
        return 0
    case.decide = approve
    assert asyncio.run(case.send("Астра кликни здесь", spoken=True)) == "Готово."
    assert case.driver.events == [("focus", 20), (20, dict(action="click", x=-700, y=111))]
    case.driver.events.clear()
    case.driver.pointer = lambda: (20, (-1200, -5))
    assert "пределами" in asyncio.run(case.send("кликни"))
    assert not case.driver.events


def test_voice_no_punctuation_uses_named_target_and_preserves_text(case):
    case.svc.profile["wake_name"] = "Астр"
    assert asyncio.run(case.send("Астра в окне Блокнот напечатай Привет, Ёж!", spoken=True)) == "Готово."
    assert case.driver.events == [("focus", 20), (20, dict(action="type", text="Привет, Ёж!"))]
    assert not case.calls
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(case.send("нажми Enter", spoken=True))


def test_direct_visual_request_selects_deepseek_and_checks_new_frame(case, monkeypatch):
    enable_cloud(case, monkeypatch, "deepseek")
    case.svc.profile["model"] = "deepseek-flash"
    case.replies = [['{"action":"click","x":38,"y":27}'], ['{"action":"done","text":"Меню видно"}']]
    assert "Меню видно" in asyncio.run(case.send("нажми кнопку Печать"))
    reviews = [m for m in case.turns if m["type"] == "pc.review"]
    assert len(reviews) == 2 and "DeepSeek" in reviews[0]["cloud"] and reviews[1]["preview"]
    assert len(case.calls) == 2 and case.driver.captures == 3
    assert case.driver.events[-1] == (90, dict(action="click", x=-962, y=52))


@pytest.mark.parametrize("text", ["не нажимай Enter", "как нажать Enter?", "я сказал кликни 25 17",
                                  "напиши рассказ", "«нажми Enter»", "в окне Блокнот я пишу письмо"])
def test_conversation_is_not_input(text):
    assert pc_request(text) is None


def test_local_shortcuts_do_not_extend_model_permissions():
    with pytest.raises(ControlError):
        parse_model('{"action":"key","keys":["ctrl","l"]}')


def test_avatar_caption_follows_accepted_pcm_only(app):
    app.pipe.avatar_controls = True
    trace = []
    app.pipe.avatar_caption = trace.append
    app.pipe.core.write_pcm = lambda *_: trace.append("pcm") or True
    app.pipe.fast_path = lambda *_: "[emotion:happy]Один. Два!"
    async def speak(text, *_):
        yield PcmChunk(bytes(1920), 24000)
    app.pipe.tts = SimpleNamespace(synthesize_stream=speak)
    asyncio.run(app.pipe.run("test", 7, text="секретный запрос"))
    assert all("caption" not in e for e in app.events)
    assert trace == ["pcm", dict(epoch="7", text="Один.", interrupted=False), "pcm",
                     "pcm", dict(epoch="7", text="Два!", interrupted=False), "pcm",
                     dict(epoch="7", text="", interrupted=False)]
    trace.clear()
    app.services.profile["volume"] = 0
    asyncio.run(app.pipe.run("muted", 8, text="вопрос"))
    assert not trace


@pytest.mark.parametrize("finish", ["stop", "error", "rejected"])
def test_caption_cancel_and_tts_errors(app, finish):
    app.pipe.avatar_controls = True
    captions = []
    app.pipe.avatar_caption = captions.append
    app.pipe.fast_path = lambda *_: "Добрый день!"
    async def speak(*_):
        yield PcmChunk(bytes(960), 24000)
        if finish == "error":
            raise RuntimeError("no audio")
        yield PcmChunk(bytes(960), 24000)
    app.pipe.tts = SimpleNamespace(synthesize_stream=speak)
    app.pipe.core.write_pcm = Mock(side_effect=[finish != "rejected", False])
    try:
        asyncio.run(app.pipe.run("test", 4, text="личный вопрос"))
    except asyncio.CancelledError:
        assert finish != "error"
    assert not any("caption" in m for m in app.events)
    if finish == "rejected":
        assert not captions
    else:
        assert captions == [dict(epoch="4", text="Добрый день!", interrupted=False),
                            dict(epoch="4", text="", interrupted=True)]


def test_native_webview_receives_caption_without_broadcasting_it(app):
    from astra_assistant.app.bridge import AstraBridge

    calls = []
    bridge = AstraBridge.__new__(AstraBridge)
    bridge._caption_task = bridge._pending_caption = None
    bridge.avatar_win = SimpleNamespace(run_js=calls.append)
    bridge.dashboard_win = None
    bridge._bind_avatar_controls(SimpleNamespace(pipeline=app.pipe, services=app.services))
    words = 'Текст «ёж» ");alert(1);//'
    app.pipe.fast_path = lambda *_: words

    async def run():
        arrived = asyncio.Event()
        loop = asyncio.get_running_loop()
        def received(script):
            calls.append(script)
            loop.call_soon_threadsafe(arrived.set)
        bridge.avatar_win.run_js = received
        async def speak(*_):
            yield PcmChunk(bytes(960), 24000)
            await asyncio.wait_for(arrived.wait(), 2)
        app.pipe.tts = SimpleNamespace(synthesize_stream=speak)
        await app.pipe.run("local", 13, text="вопрос")
        await bridge._caption_task

    asyncio.run(run())
    assert not any("caption" in m for m in app.events)
    objects = [json.loads(call.removeprefix("window.avatarController?.receive(").removesuffix(")"))
               for call in calls]
    assert all(item["type"] == "avatar.overlay" for item in objects)
    assert objects[0]["caption"]["text"].startswith('Текст «ёж» "')
    assert objects[-1]["caption"] == dict(epoch="13", text="", interrupted=False)
