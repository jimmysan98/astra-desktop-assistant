"""No microphone, mixer, playback, external API or desktop action."""
from contextlib import nullcontext
from pathlib import Path
import sys
import threading
from types import SimpleNamespace

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from astra_assistant.app import portable_core
from astra_assistant.app.assistant_services import AssistantServices, DEFAULT
from astra_assistant.app.desktop_api import DesktopAPI
from astra_assistant.app.voice_activity import Decision


@pytest.mark.parametrize("millis,windows", [(400,13), (1200,38), (2100,66), (3000,94)])
def test_pause_keeps_second_half_of_question(tmp_path, monkeypatch, millis, windows):
    core = portable_core.PortableCore()
    service = AssistantServices(tmp_path)
    api = DesktopAPI()
    api._runtime = SimpleNamespace(services=service, core=core, native=None, capture_lock=threading.RLock())
    assert api.save_profile(dict(DEFAULT, pause_ms=millis)) == {"ok": True}
    assert AssistantServices(tmp_path).profile["pause_ms"] == millis
    assert core._end_frames == windows
    # Hold for one frame short of the configured pause, then speak again.
    data = [1]*4 + [0]*(windows-1) + [2]*6 + [0]*windows
    events = []
    core._loop = SimpleNamespace(call_soon_threadsafe=lambda f,*args: f(*args))
    core._handler = lambda meta,pcm: events.append((meta,pcm))
    def read(n):
        level = data.pop(0)
        if not data:
            core._stop.set()
        return level.to_bytes(2,"little")*n, False
    monkeypatch.setattr(portable_core, "_wasapi", lambda *_: nullcontext(SimpleNamespace(read=read)))
    monkeypatch.setattr(core._echo_gate,"observe", lambda pcm,*_: Decision(
        speech=pcm[0]>0, echo=False, interrupt=False, confidence=1.0))
    vad = SimpleNamespace(run=lambda _,inp: (np.array([[0.8]]), inp["state"]))
    monkeypatch.setitem(sys.modules,"onnxruntime",SimpleNamespace(
        SessionOptions=SimpleNamespace, InferenceSession=lambda *a,**kw: vad))
    core._capture("inert.onnx",threading.Event())
    assert not core.audio_error()
    assert [evt["type"] for evt,_ in events] == ["speech"]
    assert len(events[0][1]) == (4+windows-1+6+windows)*1024


def test_pause_upgrade_and_range(tmp_path):
    old = dict(DEFAULT)
    del old["pause_ms"]
    assert AssistantServices.validate(old)["pause_ms"] == 1200
    for bad in [True,399,3001,"1000",500.5]:
        with pytest.raises(ValueError):
            AssistantServices.validate(dict(DEFAULT,pause_ms=bad))
        with pytest.raises(ValueError):
            portable_core.PortableCore().set_speech_pause(bad)
