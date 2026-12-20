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


@pytest.mark.parametrize("phrase", ["Что я просил в прошлый раз?", "что я только что спросил",
                                    "Астра, напомни мой последний запрос", "О чём я тебя спрашивал?",
                                    "какой был мой прошлый вопрос", "что я тебе сказал до этого"])
def test_recalling_a_command_never_runs_it_again(app, phrase):
    app.send("Астра, открой браузер", spoken=True)
    assert "открой браузер" in app.send(phrase)["text"]
    assert app.send("повтори предыдущий ответ")["text"] == "Сейчас открою браузер."
    assert len(app.services.recent["chat"]) == 1 and app.opened.call_count == 1
    assert "пока нет" in app.send("что я просил", mode="game")["text"]
    assert app.api.new_conversation()
    assert "пока нет" in app.send("что я просил")["text"]
    cloud_ai.stream.assert_not_called()


def test_explicit_records_persist_but_old_qa_stays_out_of_other_threads(app, tmp_path, monkeypatch):
    assert app.send("Астра, запомни, что мой проект называется Океан")["text"] == "Запомнила."
    asyncio.run(app.memory.add("Пользователь: проект Секрет\nАстра: Очень секретно.", "user"))
    app.api.new_conversation()
    app.pipe.memory = SQLiteMemory(tmp_path / "memory.sqlite")
    assert "Океан" in app.send("что ты помнишь обо мне?")["text"]
    assert "Секрет" not in app.send("вспомни проект")["text"]
    assert "Океан" not in app.send("что ты помнишь обо мне?", mode="game")["text"]
    monkeypatch.setenv("ASTRA_OFFLINE", "0")
    app.services.save(profile=dict(desk.DEFAULT, provider="deepseek", model="deepseek-flash"))
    monkeypatch.setattr(app.services.keys, "require", lambda _: "dummy")
    messages = []

    async def inspect(provider, model, key, history):
        messages.extend(history)
        yield "Океан."

    monkeypatch.setattr(cloud_ai, "stream", inspect)
    assert "Океан" in app.send("Как называется мой проект?")["text"]
    wire = json.dumps(messages, ensure_ascii=False)
    assert "Океан" in wire and "Секрет" not in wire


def test_bound_paired_restore_memory_toggle_and_stale_turns(app):
    old = app.services.thread_id
    pairs = [dict(question=f"q{i}", answer=f"a{i}", scope="user") for i in range(12)]
    assert app.api.new_conversation(pairs)
    assert app.services.recent["chat"] == [(f"q{i}", f"a{i}") for i in range(4, 12)]
    assert not app.services.remember_turn("chat", "Устаревший запрос", "Ответ", old)
    assert "q11" in app.send("вспомни мой последний вопрос")["text"]
    for invalid in (pairs * 2, ["строка"], [{"role": "system", "content": "текст"}],
                    [dict(pairs[0], question=None)], [dict(pairs[0], answer="я"*5500)]):
        assert app.api.new_conversation(invalid) is False
        assert len(app.services.recent["chat"]) == 8
    app.services.save(profile=dict(desk.DEFAULT, memory=False))
    assert app.api.new_conversation(pairs)
    assert not app.services.recent
    assert "выключена" in app.send("что я просил")["text"]
    assert "memory_scope" not in app.send("открой браузер")
    assert not app.services.recent


def test_contextual_search_only_sends_the_topic_and_handles_cloud_failure(app, monkeypatch):
    monkeypatch.setenv("ASTRA_OFFLINE", "0")
    app.services.save(profile=dict(desk.DEFAULT, provider="deepseek", model="deepseek-flash", web=True))
    monkeypatch.setattr(app.services.keys, "require", lambda _: "dummy")
    app.services.remember_turn("task", "Расскажи про Байкал", "Ответ с приватной подробностью")
    # The stream mock refuses to answer. Keep useful, linked results anyway.
    assert app.send("найди об этом подробнее")["text"] == "Это озеро."
    app.wiki.assert_awaited_once_with("Байкал")
    assert any(m["type"] == "warning" for m in app.events)
    app.services.remember_turn("chat", "Расскажи про мои документы", "Ответ")
    assert "Что именно" in app.send("найди об этом подробнее")["text"]
    assert app.wiki.call_count == 1


def test_memory_manage_only_explicit_records(app):
    for i in range(12):
        asyncio.run(app.memory.add(f"Заметка {i}", "user"))
    asyncio.run(app.memory.add("Пользователь: вопрос\nАстра: ответ", "user"))
    page = app.api.memory_records()
    assert page["more"] and len(page["records"]) == 10
    last = page["records"][0]
    assert last["text"] == "Заметка 11"
    assert len(app.api.memory_records("user", 10)["records"]) == 2
    assert "error" in app.api.memory_records("other")
    assert "error" in app.api.forget_record("game", last["id"], last["text"])
    assert "error" in app.api.forget_record("user", last["id"], "Другая запись")
    assert app.api.forget_record("user", last["id"], last["text"]) == {"ok": True}
    assert "error" in app.api.forget_record("user", last["id"], last["text"])
    assert app.api.memory_records()["records"][0]["text"] == "Заметка 10"


def test_sql_restart_restores_selected_chat_and_recall_never_executes(app, tmp_path):
    assert app.api.new_conversation([], "first")
    app.send("Астра, открой браузер", spoken=True)
    app.send("сколько времени", mode="game")
    app.send("запомни, что я люблю джаз")
    assert app.api.new_conversation([], "second")
    app.send("выключи звук")
    # Recreate the services and DB connection, with no browser messages supplied.
    app.services = app.api._runtime.services = app.pipe.services = app.pipe.llm = desk.AssistantServices(tmp_path)
    app.pipe.memory = SQLiteMemory(tmp_path / "memory.sqlite")
    assert "браузер" in app.send("Покажи мои последние запросы")["text"]
    assert app.api.new_conversation([], "first")
    assert "браузер" in app.send("что я просил")["text"]
    assert "сколько времени" in app.send("что я спрашивал", mode="game")["text"]
    assert app.opened.call_count == 1
    assert app.api.new_conversation([], "second")
    assert "выключи звук" in app.send("что я просил")["text"]
    app.pipe.core.set_mute.assert_called_once_with(True)
    assert not app.api.new_conversation([], "unknown' OR 1=1")
    assert app.api.delete_conversation("first")
    assert "браузер" not in app.send("что я просил раньше")["text"]
    assert "джаз" in app.send("что ты помнишь обо мне")["text"]
    assert app.pipe.memory.load_chat("first") == []
    assert len(app.pipe.memory.load_chat("second")) == 1


def test_sql_history_is_local_searchable_beyond_context_and_scoped(app, monkeypatch):
    monkeypatch.setenv("ASTRA_OFFLINE", "0")
    app.services.save(profile=dict(desk.DEFAULT, web=True))
    app.send("Астра, поиск в интернете Байкал", spoken=True)
    app.wiki.assert_awaited_once_with("Байкал")
    for i in range(10):
        app.send(f"найди в интернете город {i}")
    app.send("ищи Байкал в игре", mode="game")
    assert len(app.services.recent["chat"]) == 8
    assert "Байкал" not in str(app.services.recent["chat"])
    assert app.api.new_conversation()
    app.wiki.reset_mock()
    for phrase in ("Астра, найди в истории байкал", "Что я спрашивал про Байкал?", "поиск по чатам Байкал"):
        result = app.send(phrase, spoken=True)
        assert "Байкал" in result["text"] and "в игре" not in result["text"]
        assert "memory_scope" not in result
    assert "в игре" in app.send("найди в истории Байкал", mode="game")["text"]
    assert "нет подходящих" in app.send("найди в истории озеро")["text"]  # Answer only.
    assert "нет подходящих" in app.send('найди в истории " OR *')["text"]
    latest = app.send("покажи мои запросы")["text"]
    assert "город 5" in latest and "город 4" not in latest
    assert latest.index("город 9") < latest.index("город 8")
    assert not app.services.recent
    app.wiki.assert_not_called()
    cloud_ai.stream.assert_not_called()


def test_sql_does_not_record_private_turns_previews_or_failed_commands(app, monkeypatch):
    app.services.save(profile=dict(desk.DEFAULT, memory=False))
    app.send("Астра, открой браузер", spoken=True)
    assert "выключена" in app.send("найди в истории браузер")["text"]
    assert not app.memory.path.exists()
    app.services.save(profile=dict(desk.DEFAULT, memory=True))
    app.opened.side_effect = OSError()
    app.send("открой браузер")
    asyncio.run(app.pipe.run("preview", 2, text="Тест голоса", speak_only=True))
    monkeypatch.setattr(desk, "find_files", lambda *_: ["private.txt"])
    app.send("найди файл private")
    assert not asyncio.run(app.memory.questions("user"))
    assert not app.services.recent


@pytest.mark.parametrize("phrase,target", [
    ("открой ножницы", "ms-screenclip:"),
    ("открой настройки звука", "ms-settings:sound"),
    ("открой настройки Wi-Fi", "ms-settings:network-wifi"),
    ("открой настройки блютуз", "ms-settings:bluetooth"),
    ("открой настройки экрана", "ms-settings:display"),
    ("открой микшер громкости", "ms-settings:apps-volume"),
    ("открой настройки принтеров", "ms-settings:printers"),
])
def test_new_pc_actions_require_wake_and_never_relaunch_on_recall(app, phrase, target):
    with pytest.raises(asyncio.CancelledError):
        app.send(phrase, spoken=True)
    app.opened.assert_not_called()
    app.send("Астра, " + phrase, spoken=True)
    assert app.trace[-2:] == ["drain", ("open", target)]
    assert phrase in app.send("что я просил")["text"]
    app.opened.assert_called_once_with(target)


def test_windows_tools_use_known_locations_only(app, tmp_path, monkeypatch):
    monkeypatch.setenv("SystemRoot", str(tmp_path))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    for phrase, relative in (("диспетчер задач", "System32/taskmgr.exe"),
                             ("панель управления", "System32/control.exe"),
                             ("изображения", "Pictures"), ("рабочий стол", "Desktop"),
                             ("папку музыка", "Music"), ("папку видео", "Videos")):
        path = tmp_path / relative
        if path.suffix:
            path.parent.mkdir(exist_ok=True)
            path.touch()
        else:
            path.mkdir()
        app.send("открой " + phrase)
        app.opened.assert_called_with(str(path))
    for phrase in ("не делай скриншот", "открой диспетчер задач и браузер",
                   "открой ms-settings:sound", "открой taskmgr.exe", "открой cmd", "включи музыку"):
        assert desktop_intents.desktop_command(phrase) is None


def test_pc_metrics_are_local(app, monkeypatch):
    import psutil
    monkeypatch.setattr(psutil, "cpu_percent", lambda interval: 27)
    monkeypatch.setattr(psutil, "virtual_memory", lambda: SimpleNamespace(available=4 << 30, total=16 << 30))
    disk = Mock(return_value=SimpleNamespace(free=125 << 30, total=500 << 30))
    monkeypatch.setattr(desktop_intents.shutil, "disk_usage", disk)
    app.pipe.core.get_volume.return_value = 32
    app.pipe.core.get_mute.return_value = True
    assert "32%. Звук отключён" in app.send("какая сейчас громкость?")["text"]
    assert "27%. Свободно 4.0 из 16.0" in app.send("Какая загрузка процессора?")["text"]
    assert "125.0 из 500.0" in app.send("Сколько свободного места на диске D?")["text"]
    disk.assert_called_once_with("D:\\")
    disk.side_effect = OSError()
    assert "недоступен" in app.send("сколько места на диске си")["text"]
    cloud_ai.stream.assert_not_called()
    app.opened.assert_not_called()
