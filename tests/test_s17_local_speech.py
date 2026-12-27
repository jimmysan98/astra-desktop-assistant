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
from astra_assistant.app.providers.speech_signal import SpeechSignal
from astra_assistant.app.providers.stt import SpeechRecognizer
from unittest.mock import Mock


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
    assert [evt["type"] for evt,_ in events] == ["speech.start", "speech"]
    assert events[0][1] == b""
    assert len(events[1][1]) == (4+windows-1+6+windows)*1024


def test_pause_upgrade_and_range(tmp_path):
    old = dict(DEFAULT)
    del old["pause_ms"]
    assert AssistantServices.validate(old)["pause_ms"] == 1200
    for bad in [True,399,3001,"1000",500.5]:
        with pytest.raises(ValueError):
            AssistantServices.validate(dict(DEFAULT,pause_ms=bad))
        with pytest.raises(ValueError):
            portable_core.PortableCore().set_speech_pause(bad)


def test_level_correction_silence_quiet_and_loud_edges():
    level = SpeechSignal()
    assert level.process(bytes(8192)) == bytes(8192)
    t = np.arange(2048) / 16000
    quiet = (np.sin(t * 2 * np.pi * 470)*40).astype('<i2')
    louder = np.frombuffer(level.process(quiet.tobytes()),'<i2')
    assert len(louder) == len(quiet)
    assert 500 < np.abs(louder).max() <= 40*22
    loud = (np.sin(t * 2 * np.pi * 470)*31000).astype('<i2').tobytes()
    assert level.process(loud) == loud


def test_hum_filter_and_live_chunk_continuity():
    t = np.arange(16000) / 16000
    hum = np.sin(2*np.pi*53*t)*1800 + np.sin(2*np.pi*106*t)*500
    voice = np.sin(2*np.pi*701*t)*2300
    voice[:4096] = 0
    raw = (hum + voice).round().astype('<i2').tobytes()
    signal = SpeechSignal()
    whole = signal.process(raw)
    stream = SpeechSignal()
    assert whole == b''.join(stream.process(raw[i:i+4096]) for i in range(0,len(raw),4096))
    assert signal.hum == 3
    amplitudes = np.abs(np.fft.rfft(np.frombuffer(whole, '<i2')[8000:].astype(float)))
    assert max(amplitudes[:64]) < amplitudes[350]*.1
    assert signal.process(bytes(1024)) == bytes(1024)
    assert signal.hum == 0


def test_whisper_local_pass_preserves_duration_and_no_prompt_leak():
    recognizer = SpeechRecognizer()
    recognizer._whisper = Mock()
    recognizer._whisper.transcribe.return_value = ([SimpleNamespace(text=' Астра '),
                                                   SimpleNamespace(text=' открой браузер ')], {})
    raw = np.tile([30,-30],2048).astype('<i2').tobytes()
    assert recognizer._recognize_whisper(raw,16000) == 'Астра открой браузер'
    (samples,), options = recognizer._whisper.transcribe.call_args
    assert samples.dtype == np.float32 and len(samples) == 4096
    assert samples.max() > .01
    assert options == dict(language="ru", beam_size=3, condition_on_previous_text=False)
