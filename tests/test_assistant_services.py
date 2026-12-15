import asyncio
import json
import threading
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest

from astra_assistant.app import assistant_services as desk, cloud_ai
from astra_assistant.app.desktop_api import DesktopAPI
from astra_assistant.app.pipeline import Pipeline, _gain
from astra_assistant.app.providers.memory import SQLiteMemory


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setenv("ASTRA_OFFLINE", "1")
    bridge = DesktopAPI()
    bridge._runtime = SimpleNamespace(services=desk.AssistantServices(tmp_path), native=None,
                                      capture_lock=threading.RLock(), core=Mock())
    return bridge


def test_profile_restart_commands_and_exact_match(api, tmp_path):
    s = api._runtime.services
    assert api.save_profile(dict(desk.DEFAULT, name="Таня", volume=32))["ok"]
    assert api.get_profile()["name"] == "Таня"
    with patch.object(desk.os, "startfile", create=True) as start:
        assert s.action("не хочу играть", None) is None
        start.assert_not_called()
        assert s.action("Астра, хочу ИГРАТЬ!", None) == "Готово."
        start.assert_called_once_with("steam://rungameid/570")
        assert api.save_commands([dict(desk.EXAMPLE, enabled=False)])["ok"]
        loaded = desk.AssistantServices(tmp_path)
        assert loaded.profile["volume"] == 32
        assert loaded.action("хочу играть", None) is None
        assert api.save_commands([])["ok"]
        assert not desk.AssistantServices(tmp_path).commands


@pytest.mark.parametrize("invalid", [
    [desk.EXAMPLE, dict(desk.EXAMPLE, phrase=" хочу   Играть! ")],
    [dict(desk.EXAMPLE, target="570 -params")],
    [dict(desk.EXAMPLE, action="url", target="javascript:alert(1)")],
    [dict(desk.EXAMPLE, action="app", target=r"\\share\file.exe")],
    [dict(desk.EXAMPLE, action="app", target="file.exe")],
    [dict(desk.EXAMPLE, action="app", target=r"C:\test.cmd")],
    [dict(desk.EXAMPLE, enabled="false")],
])
def test_reject_invalid(api, invalid):
    assert "error" in api.save_commands(invalid)
    assert api.get_commands() == [desk.EXAMPLE]


def test_no_profile_secrets_or_internet(api):
    assert "error" in api.save_profile(dict(desk.DEFAULT, key="unsafe"))
    assert "error" in api.save_profile(dict(desk.DEFAULT, mcp_url="http://example.com"))
    assert "error" in api.save_profile(dict(desk.DEFAULT, mcp_url="https://example.com/?key=x"))
    assert "error" in api.save_profile(dict(desk.DEFAULT, volume=True))
    assert "error" in api.set_ai_key("openai", "dummy")
    assert "error" in api.get_weather()
    assert api.save_profile(dict(desk.DEFAULT, web=True, mcp_url="https://example.com", mcp_tools="read"))["ok"]
    assert "error" in api.mcp_request()
    assert not api.open_source("https://example.com")
    assert "error" in api.list_models("gemini")
    with pytest.raises(desk.AssistantError):
        asyncio.run(api._runtime.services.tools("найди в интернете тайга", Mock(), None, "user"))


def test_switching_live_input_rolls_back(api):
    rt = api._runtime
    api.get_microphones = lambda: ["Fifine"]
    rt.capture = Mock(side_effect=[True, False, True, True])
    rt.core.capture_running.return_value = True
    assert "error" in api.save_profile(dict(desk.DEFAULT, microphone="Fifine"))
    assert rt.core.microphone == rt.services.profile["microphone"] == ""
    assert [c.args for c in rt.capture.call_args_list] == [(False,), (True,), (False,), (True,)]


def test_private_file_results_and_memory(api, tmp_path):
    s = api._runtime.services
    s.save(profile=dict(desk.DEFAULT, folder=str(tmp_path)))
    (tmp_path/"проект.docx").touch()
    spoken = []
    class TTS:
        async def synthesize_stream(self, text, *args):
            spoken.append(text)
            if False:
                yield
    core = Mock()
    memory = SQLiteMemory(tmp_path / "memory.sqlite")
    p = Pipeline(core, None, TTS(), s, memory, fast_path=s.action, services=s)
    asyncio.run(p.run("a", 1, text="Найди файл проект"))
    done = json.loads(core.publish.call_args.args[0])
    assert "проект.docx" in done["text"]
    assert spoken == ["Нашла файлы"]
    asyncio.run(p.run("b", 2, text="запомни я живу в Казани"))
    assert asyncio.run(memory.search("Казани", "user")) == ["я живу в Казани"]
    assert not asyncio.run(memory.search("Казани", "game"))


def test_mute_disables_synthesis_and_private_mode_skips_memory(api, monkeypatch):
    s = api._runtime.services
    s.save(profile=dict(desk.DEFAULT, volume=0, memory=False, persona="На ты", provider="openai", model="example"))
    monkeypatch.setenv("ASTRA_OFFLINE", "0")
    monkeypatch.setattr(s.keys, "require", lambda provider: "dummy")
    async def reply(provider, model, key, messages):
        assert "На ты" in messages[0]["content"] and len(messages) == 2
        yield "Ответ"
    monkeypatch.setattr(cloud_ai, "stream", reply)
    core, tts = Mock(), Mock()
    mem = SimpleNamespace(add=AsyncMock(), search=AsyncMock())
    p = Pipeline(core, None, tts, s, mem, fast_path=s.action, services=s)
    t = asyncio.run(p.run("x", 1, text="кто первый человек в космосе"))
    assert t.status == "text_only"
    tts.synthesize_stream.assert_not_called()
    mem.add.assert_not_called()
    mem.search.assert_not_called()
    assert _gain(b"\x00\x80\x02\x00", 50) == b"\x00\xc0\x01\x00"


def test_provider_key_is_write_only_and_stream_receives_profile(api, monkeypatch, tmp_path):
    pytest.importorskip("win32crypt")
    monkeypatch.setenv("ASTRA_OFFLINE", "0")
    secret = "example-fake-token"
    assert api.set_ai_key("openai", secret)["keys"]["openai"]
    assert api.save_profile(dict(desk.DEFAULT, provider="openai", model="example", name="Лена"))["ok"]
    assert secret not in json.dumps(api.get_profile())
    assert all(secret.encode() not in p.read_bytes() for p in tmp_path.iterdir())
    async def stream(provider, model, key, messages):
        assert (provider, model, key) == ("openai", "example", secret)
        assert "Лена" in messages[0]["content"]
        yield "Да"
    monkeypatch.setattr(cloud_ai, "stream", stream)
    async def run():
        return [s async for s in api._runtime.services.stream("Привет", "chat", [])]
    assert asyncio.run(run()) == ["Да"]
    assert not api.set_ai_key("openai", "", True)["keys"]["openai"]


def test_search_sources(api, monkeypatch):
    monkeypatch.setenv("ASTRA_OFFLINE", "0")
    s = api._runtime.services
    s.save(profile=dict(desk.DEFAULT, web=True))
    links = [dict(title="Море", url="https://example.org", snippet="Море бывает синим.")]
    monkeypatch.setattr(cloud_ai, "search", AsyncMock(return_value=links))
    send = Mock()
    assert asyncio.run(s.tools("найди в интернете море", send, None, "user")) == ("Море бывает синим.", "")
    send.assert_called_once_with("chat.sources", items=links)
