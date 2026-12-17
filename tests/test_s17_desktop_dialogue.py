"""Exercise local voice/text turns. All Windows handlers, TTS and HTTP are fakes."""
import asyncio
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from urllib.parse import parse_qs, urlsplit

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from astra_assistant.app import assistant_services as desk, cloud_ai, desktop_intents
from astra_assistant.app.contracts import PcmChunk
from astra_assistant.app.desktop_api import DesktopAPI
from astra_assistant.app.pipeline import Pipeline
from astra_assistant.app.providers.memory import SQLiteMemory


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("ASTRA_OFFLINE", "1")
    state = SimpleNamespace(events=[], trace=[], api=DesktopAPI(), services=desk.AssistantServices(tmp_path))
    state.opened = Mock(side_effect=lambda path: state.trace.append(("open", path)))
    monkeypatch.setattr(desktop_intents.os, "startfile", state.opened, raising=False)
    state.wiki = AsyncMock(return_value=[dict(title="Байкал", url="https://example.invalid/1", snippet="Это озеро.")])
    state.brave = AsyncMock(side_effect=AssertionError("Unexpected Brave call"))
    monkeypatch.setattr(cloud_ai, "search", state.wiki)
    monkeypatch.setattr(cloud_ai, "search_brave", state.brave)
    monkeypatch.setattr(cloud_ai, "stream", Mock(side_effect=AssertionError("Unexpected model call")))
    state.memory = SQLiteMemory(tmp_path / "memory.sqlite")
    core = Mock()
    core.publish = lambda raw: state.events.append(json.loads(raw))
    core.drain_playback = lambda epoch: state.trace.append("drain") or True
    core.write_pcm = lambda *args: True

    async def say(text, emotion, voice):
        state.trace.append(("speak", text))
        yield PcmChunk(bytes(960), 24000)

    state.pipe = Pipeline(core, None, SimpleNamespace(synthesize_stream=say), state.services,
                          state.memory, services=state.services)
    state.api._runtime = SimpleNamespace(services=state.services, pipeline=state.pipe, cancel_dialogue=Mock())

    def send(text, *, spoken=False, mode="chat"):
        state.events.clear()
        asyncio.run(state.pipe.run("test", 1, text=text, mode=mode, recognized_ms=3 if spoken else None))
        assert state.events[-1]["type"] == "chat.done", state.events
        return state.events[-1]

    state.send = send
    return state


@pytest.mark.parametrize("text", ["Астра, открой браузер!", "Астра, можешь открыть мне браузер?",
                                  "запусти браузер Астра", "Астра, открой, пожалуйста, браузер по умолчанию"])
def test_desktop_voice_runs_after_speech_without_model(app, text):
    result = app.send(text, spoken=True)
    assert result["text"] == "Сейчас открою браузер."
    path = Path(app.opened.call_args.args[0])
    assert path.is_file() and path.name == "browser_start.html"
    assert app.trace == [("speak", result["text"]), "drain", ("open", str(path))]
    app.wiki.assert_not_called()
    cloud_ai.stream.assert_not_called()


@pytest.mark.parametrize("text", ["открой браузер", "Джарвис, открой браузер", "запусти калькулятор"])
def test_launch_requires_exact_chosen_name(app, text):
    with pytest.raises(asyncio.CancelledError):
        app.send(text, spoken=True)
    assert not app.trace


@pytest.mark.parametrize("text", ["не открывай браузер", "я сказал открой браузер", "открой браузер и ещё блокнот",
                                  "открой cmd", "запусти calc.exe", "открой браузер --test", r"открой C:\tmp\foo.exe"])
def test_no_partial_or_arbitrary_execution(app, text):
    assert app.services.action(text, None) is None
    app.opened.assert_not_called()


def test_disabled_saved_phrase_and_cancel_win_over_builtin(app):
    launch = app.services.plan_action("открой браузер", None)
    app.services.save(commands=[dict(desk.EXAMPLE, phrase="открой браузер", enabled=False)])
    with pytest.raises(asyncio.CancelledError):
        app.services.finish_launch(launch)
    assert app.services.action("открой браузер", None) is None
    app.opened.assert_not_called()


@pytest.mark.parametrize("text,query", [("Астра, найди информацию о Байкале", "Байкале"),
                                       ("можешь найти мне сведения про Байкал?", "Байкал"),
                                       ("Поищи в интернете Байкал", "Байкал"),
                                       ("Астра, найди, пожалуйста, Байкал!", "Байкал")])
def test_search_uses_web_without_chat_model(app, monkeypatch, text, query):
    monkeypatch.setenv("ASTRA_OFFLINE", "0")
    app.services.save(profile=dict(desk.DEFAULT, web=True))
    assert app.send(text)["text"] == "Это озеро."
    assert next(m for m in app.events if m["type"] == "chat.sources")["items"] == app.wiki.return_value
    app.wiki.assert_awaited_once_with(query)
    app.opened.assert_not_called()
    cloud_ai.stream.assert_not_called()


@pytest.mark.parametrize("text", ["найди файл план", "найди мне папку тест", "найди на компьютере номер",
                                  r"найди C:\files\docs", "не надо искать в интернете адрес"])
def test_private_requests_are_not_web_searches(text):
    assert desktop_intents.search_query(text) is None


@pytest.mark.parametrize("phrase", ["найди на ПК файл заметки", "найди мне документ заметки"])
def test_file_requests_go_only_to_local_search(app, tmp_path, monkeypatch, phrase):
    monkeypatch.setenv("ASTRA_OFFLINE", "0")
    (tmp_path / "заметки.txt").touch()
    app.services.save(profile=dict(desk.DEFAULT, web=True, folder=str(tmp_path)))
    result = app.send(phrase)
    assert "заметки.txt" in result["text"]
    assert not any("заметки.txt" in str(row) for row in app.trace)
    assert "компьютере" in app.send("найди у меня папку архив")["text"]
    app.wiki.assert_not_called()
    cloud_ai.stream.assert_not_called()


@pytest.mark.parametrize("target", ["калькулятор", "блокнот", "проводник", "настройки виндовс", "пейнт"])
def test_known_local_handlers(app, tmp_path, monkeypatch, target):
    programs = tmp_path / "System32"
    programs.mkdir()
    for exe in ("notepad.exe", "calc.exe", "mspaint.exe"):
        (programs / exe).touch()
    monkeypatch.setenv("SystemRoot", str(tmp_path))
    assert app.services.action("открой " + target, None) == "Готово."
    assert app.opened.call_count == 1
    assert app.opened.call_args.args[0] in {"ms-settings:", str(Path.home()), *(str(path) for path in programs.iterdir())}


def test_no_results_and_network_errors_offer_only_explicit_external_search(app, monkeypatch):
    monkeypatch.setenv("ASTRA_OFFLINE", "0")
    app.services.save(profile=dict(desk.DEFAULT, web=True))
    app.wiki.side_effect = [[], TimeoutError("private network details")]
    for _ in range(2):
        result = app.send("найди информацию про Байкал")
        assert "private" not in result["text"] and result["search_offer"]["query"] == "Байкал"
    app.opened.assert_not_called()


def test_one_search_requires_one_click_and_cannot_change_query(app, monkeypatch):
    monkeypatch.setenv("ASTRA_OFFLINE", "0")
    query = "чай & кофе + 2 #7"
    message = app.send("найди информацию про " + query)
    offer = message["search_offer"]
    assert offer["query"] == query
    assert not app.api.open_search_once("https://example.invalid")
    app.opened.assert_not_called()
    app.wiki.assert_not_called()
    assert app.api.open_search_once(offer["token"])
    url = urlsplit(app.opened.call_args.args[0])
    assert (url.scheme, url.hostname, url.path) == ("https", "www.google.com", "/search")
    assert parse_qs(url.query) == {"q": [query]}
    assert not app.api.open_search_once(offer["token"])
    assert app.opened.call_count == 1 and not app.services.profile["web"]


@pytest.mark.parametrize("action", ["new", "profile", "offline", "timeout", "another"])
def test_stale_search_offers_expire(app, monkeypatch, action):
    monkeypatch.setenv("ASTRA_OFFLINE", "0")
    token = app.send("найди Урал")["search_offer"]["token"]
    if action == "new":
        app.api.new_conversation()
    elif action == "profile":
        app.services.save(profile=dict(desk.DEFAULT, wake_name="Луна"))
    elif action == "offline":
        monkeypatch.setenv("ASTRA_OFFLINE", "1")
    elif action == "another":
        app.send("найди Сибирь")
    else:
        monkeypatch.setattr(desk.time, "monotonic", lambda: float("inf"))
    assert not app.api.open_search_once(token)
    app.opened.assert_not_called()
