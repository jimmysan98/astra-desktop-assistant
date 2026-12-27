"""Sprint 1.2 QA suite: 5 Silero voices, 40 cached prompts, Vosk, local chat, single mic, cancel, idle unload.

Strict QA invariants:
- No outbound network traffic (loopback-only audit hook enforced for the entire session).
- Never opens real speakers or microphone (_wasapi patched everywhere).
- Never modifies Windows system volume or real user profile (~/.astra_assistant).
"""
from __future__ import annotations

import asyncio
from contextlib import aclosing
import hashlib
import json
import math
import os
from pathlib import Path
import struct
import subprocess
import sys
import threading
import time
from unittest.mock import Mock, patch

import psutil
import pytest
from websockets.asyncio.client import connect

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))

from astra_assistant.app import bridge, config as app_config, portable_core, voice_access
from astra_assistant.app.contracts import PcmChunk
from astra_assistant.app.providers.ru_commands import parse_volume
from astra_assistant.app.providers.stt import SpeechRecognizer, _resample
from astra_assistant.app.providers.tts import SpeechSynthesizer
from astra_assistant.app.runtime import Runtime
from astra_assistant.app.voice_access import LOCAL, PROMPTS, VoiceAccess, VoiceRouter


FIVE_VOICES = ("aidar", "baya", "kseniya", "xenia", "eugene")
_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost", "", None}
_AUDIT_INSTALLED = False


def _loopback_only_audit(event: str, args: tuple) -> None:
    if event == "socket.getaddrinfo":
        host = args[0]
        if isinstance(host, bytes):
            host = host.decode("ascii", errors="ignore")
        if host not in _LOOPBACK_HOSTS:
            raise AssertionError(f"Outbound DNS lookup forbidden in S1.2 QA: {host!r}")
    elif event in ("socket.connect", "socket.sendto"):
        addr = args[1]
        if isinstance(addr, tuple) and addr:
            host = addr[0]
            if isinstance(host, bytes):
                host = host.decode("ascii", errors="ignore")
            if host not in _LOOPBACK_HOSTS:
                raise AssertionError(f"Outbound socket traffic forbidden in S1.2 QA: {event} -> {host!r}")


@pytest.fixture(scope="module", autouse=True)
def _install_loopback_audit_hook():
    global _AUDIT_INSTALLED
    if not _AUDIT_INSTALLED:
        sys.addaudithook(_loopback_only_audit)
        _AUDIT_INSTALLED = True


@pytest.fixture(autouse=True)
def _offline_local_env(monkeypatch):
    monkeypatch.setenv("ASTRA_OFFLINE", "1")
    monkeypatch.setenv("ASTRA_ALLOW_CLOUD", "0")
    monkeypatch.setenv("ASTRA_LLM", "local")
    monkeypatch.setenv("ASTRA_TTS", "silero")
    monkeypatch.setenv("ASTRA_STT", "vosk")
    monkeypatch.setenv("ASTRA_DEVICE", "cpu")
    monkeypatch.setenv("ASTRA_TORCH_THREADS", "2")
    monkeypatch.setenv("ASTRA_PRELOAD_CHAT", "0")
    monkeypatch.setenv("ASTRA_PRELOAD_VOICE", "0")
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    monkeypatch.setenv("TRANSFORMERS_OFFLINE", "1")
    monkeypatch.setenv("HF_HUB_DISABLE_TELEMETRY", "1")
    monkeypatch.delenv("ASTRA_SILERO_MODEL", raising=False)


def _pcm_rms(pcm: bytes) -> float:
    assert pcm and len(pcm) % 2 == 0
    count = len(pcm) // 2
    samples = struct.unpack(f"<{count}h", pcm)
    return math.sqrt(sum(s * s for s in samples) / count) / 32768.0


class _RecordingOutput:
    def __init__(self, direction: str, rate: int):
        assert direction == "output", f"Unexpected direction: {direction}"
        self.samplerate = rate
        self.chunks: list[bytes] = []
        self.samples = 0
        self.closed = False

    def start(self) -> None:
        pass

    def write(self, pcm: bytes) -> None:
        assert len(pcm) % 2 == 0
        self.chunks.append(bytes(pcm))
        self.samples += len(pcm) // 2

    def close(self) -> None:
        self.closed = True


# ---------------------------------------------------------------------------
# 1. All 40 short phrases (5 voices x 8 PROMPTS) without launching model/torch
# ---------------------------------------------------------------------------

def test_cached_short_phrases_stream_without_spawning_model_or_importing_torch(tmp_path):
    # Verify in a clean child Python process so torch import state is indisputable.
    script = f"""
import asyncio, hashlib, math, os, struct, sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(r"{ROOT}")
sys.path.insert(0, str(ROOT.parent))
os.environ.update(
    ASTRA_OFFLINE="1", ASTRA_ALLOW_CLOUD="0", ASTRA_LLM="local",
    ASTRA_TTS="silero", ASTRA_STT="vosk", ASTRA_DEVICE="cpu",
    ASTRA_PRELOAD_CHAT="0", ASTRA_PRELOAD_VOICE="0",
    ASTRA_MEMORY_DB=r"{tmp_path / 'mem25.sqlite'}",
)
os.environ.pop("ASTRA_SILERO_MODEL", None)

from astra_assistant.app.runtime import Runtime
from astra_assistant.app.voice_access import LOCAL, PROMPTS

async def main():
    rt = Runtime(None, lambda *_: None)
    assert LOCAL[1:] == ("aidar", "baya", "kseniya", "xenia", "eugene")
    assert len(PROMPTS) == 8
    by_phrase = {{p: set() for p in PROMPTS}}
    total_checked = 0
    for voice in LOCAL[1:]:
        for phrase in PROMPTS:
            chunks = [c async for c in rt.pipeline.tts.synthesize_stream(phrase, "neutral", voice)]
            assert chunks, f"Empty PCM for {{voice}}/{{phrase}}"
            assert all(c.sample_rate == 24000 and 0 < len(c.pcm) <= 960 and len(c.pcm) % 2 == 0 for c in chunks)
            pcm = b"".join(c.pcm for c in chunks)
            samples = struct.unpack(f"<{{len(pcm)//2}}h", pcm)
            rms = math.sqrt(sum(s*s for s in samples) / len(samples)) / 32768.0
            assert rms > 0.005, f"Near-silent prompt for {{voice}}/{{phrase}}: rms={{rms}}"
            by_phrase[phrase].add(hashlib.sha256(pcm).hexdigest())
            total_checked += 1
    assert total_checked == 40
    for phrase, digests in by_phrase.items():
        assert len(digests) == 5, f"Duplicate voice PCM for {{phrase}}"
    assert rt.local.process is None, "LocalInference process was spawned!"
    assert "torch" not in sys.modules, "torch was imported for cached prompts!"
    print("OK_40_NO_MODEL")

asyncio.run(main())
"""
    res = subprocess.run(
        [sys.executable, "-X", "utf8", "-c", script],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert res.returncode == 0, f"stdout={res.stdout}\nstderr={res.stderr}"
    assert "OK_40_NO_MODEL" in res.stdout


# ---------------------------------------------------------------------------
# 2. All 5 Silero voices synthesize fresh non-prompt speech & Vosk recognizes it
# ---------------------------------------------------------------------------

def test_five_silero_voices_fresh_synthesis_and_vosk_ru_volume_command():
    async def run():
        synth = SpeechSynthesizer()
        digests: dict[str, str] = {}
        phrase = "Проверка локального голоса Астры."
        for voice in FIVE_VOICES:
            chunks = [c async for c in synth.synthesize_stream(phrase, "neutral", voice)]
            assert chunks
            assert all(c.sample_rate == 24000 and 0 < len(c.pcm) <= 1920 and len(c.pcm) % 2 == 0 for c in chunks)
            pcm = b"".join(c.pcm for c in chunks)
            assert _pcm_rms(pcm) > 0.01, f"Silent output for Silero voice {voice}"
            digests[voice] = hashlib.sha256(pcm).hexdigest()
        assert len(set(digests.values())) == 5, "All 5 Silero voices must produce distinct audio"

        # Synthesize a Russian volume command with Silero and recognize it with real local Vosk
        cmd_chunks = [c async for c in synth.synthesize_stream("Астра, поставь громкость на сорок два", "neutral", "xenia")]
        cmd_pcm_24k = b"".join(c.pcm for c in cmd_chunks)
        cmd_pcm_16k = _resample(cmd_pcm_24k, 24000)

        stt = SpeechRecognizer()
        transcript = await stt.transcribe(cmd_pcm_16k, 16000)
        assert transcript.strip(), "Vosk returned empty transcript"
        parsed = parse_volume(transcript)
        assert parsed == 42, f"Expected parse_volume(vosk) == 42, got {parsed!r} from transcript {transcript!r}"

    asyncio.run(run())


# ---------------------------------------------------------------------------
# 3. Single microphone invariant (no second microphone opened anywhere)
# ---------------------------------------------------------------------------

def test_single_microphone_owner_no_second_input_stream(tmp_path, monkeypatch):
    opened_inputs: list[int] = []
    stop_gates: list[threading.Event] = []

    class FakeInputStream:
        def __init__(self, direction: str, rate: int):
            assert direction == "input" and rate == 16000
            opened_inputs.append(rate)
            self._gate = threading.Event()
            stop_gates.append(self._gate)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            self._gate.set()

        def read(self, frames: int):
            time.sleep(0.01)
            return b"\x00" * (frames * 2), False

    monkeypatch.setenv("ASTRA_MEMORY_DB", str(tmp_path / "mic.sqlite"))
    monkeypatch.setattr(app_config, "USER_CONFIG_FILE", tmp_path / "config.json")
    fresh = app_config.AppConfig()
    monkeypatch.setattr(app_config, "config", fresh)
    monkeypatch.setattr(bridge, "config", fresh)

    with patch.object(portable_core, "_wasapi", FakeInputStream):
        # Creating AstraBridge (with JarvisEngine + JarvisVoskListener) must NOT open any mic
        b = bridge.AstraBridge()
        assert opened_inputs == []
        assert not hasattr(b.jarvis.stt, "start") if b.jarvis else True

        rt = Runtime(None, lambda *_: None)
        b._runtime = rt
        rt.start()
        try:
            # Repeated capture(True) calls must open exactly ONE input stream
            assert b.toggle_offline_stt(True) is True
            assert b.toggle_offline_stt(True) is True
            assert rt.capture(True) is True
            state = b.get_offline_stt_state()
            assert state["running"] is True and state["available"] is True and not state["error"]
            assert len(opened_inputs) == 1

            # Turning off stops capture cleanly
            assert b.toggle_offline_stt(False) is True
            assert b.get_offline_stt_state()["running"] is False
        finally:
            rt.close()
            assert not rt.core.capture_running()
            # Clean up any leaked AstraInference spawned by untracked _warmup(microphone=True)
            # (tested explicitly in test_s12_defect_runtime_close_after_mic_toggle_must_not_leak_inference_process)
            if rt.local.process is not None and rt.local.process.is_alive():
                rt.local.process.terminate()
                rt.local.process.join(2)


def test_s12_defect_runtime_close_after_mic_toggle_must_not_leak_inference_process(tmp_path, monkeypatch):
    """Defect P1 (app/runtime.py:198,93-96 + app/inference.py:195): untracked _warmup(microphone=True) leaves AstraInference alive after rt.close()."""

    # Runtime reads the preferred device at construction. Do not let a real
    # user's selected microphone change the arity of this default-device fake.
    monkeypatch.setattr(sys.modules["astra_assistant.app.config"], "USER_CONFIG_FILE", tmp_path / "test.json")

    class FakeInputStream:
        def __init__(self, direction: str, rate: int):
            assert direction == "input" and rate == 16000

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self, frames: int):
            time.sleep(0.01)
            return b"\x00" * (frames * 2), False

    monkeypatch.setenv("ASTRA_MEMORY_DB", str(tmp_path / "mic_leak.sqlite"))
    proc = psutil.Process()
    before_pids = {c.pid for c in proc.children(recursive=True)}

    with patch.object(portable_core, "_wasapi", FakeInputStream):
        rt = Runtime(None, lambda *_: None)
        rt.start()
        try:
            assert rt.capture(True) is True
            time.sleep(0.3)
            assert rt.capture(False) is True
            rt.close()
            after_children = [c for c in proc.children(recursive=True) if c.pid not in before_pids]
            leaked_proc = rt.local.process
            assert leaked_proc is None and not after_children, (
                f"Orphaned AstraInference process survived Runtime.close(): "
                f"rt.local.process={leaked_proc!r}, children={[(c.pid, c.name()) for c in after_children]}"
            )
        finally:
            rt.close()
            if rt.local.process is not None and rt.local.process.is_alive():
                rt.local.process.terminate()
                rt.local.process.join(2)
            for c in proc.children(recursive=True):
                if c.pid not in before_pids:
                    try:
                        c.terminate()
                    except psutil.Error:
                        pass


# ---------------------------------------------------------------------------
# 4. Cancellation: no stale PCM chunks and no stale text chunks after cancel
# ---------------------------------------------------------------------------

def test_cancellation_drops_stale_pcm_and_text_chunks_between_turns(tmp_path, monkeypatch):
    monkeypatch.setenv("ASTRA_MEMORY_DB", str(tmp_path / "cancel.sqlite"))
    monkeypatch.setenv("ASTRA_IDLE_SECONDS", "30")

    async def run():
        written_by_epoch: list[tuple[int, bytes]] = []
        turn1_started = asyncio.Event()

        class TrackingCore(portable_core.PortableCore):
            def write_pcm(self, epoch, pcm, sample_rate):
                ok = super().write_pcm(epoch, pcm, sample_rate)
                if ok:
                    written_by_epoch.append((epoch, bytes(pcm)))
                return ok

        async def controlled_llm(text, mode, context):
            if "первый" in text:
                yield "Первый длинный ответ. "
                turn1_started.set()
                for idx in range(20):
                    await asyncio.sleep(0.05)
                    yield f"Старый хвост {idx}. "
            else:
                yield "Второй чистый ответ."

        async def controlled_tts(clause, emotion, voice):
            marker = b"\x11\x11" if ("Первый" in clause or "Старый" in clause) else b"\x22\x22"
            for _ in range(4):
                yield PcmChunk(marker * 480, 24000)
                await asyncio.sleep(0.02)

        with patch.object(portable_core, "_wasapi", _RecordingOutput):
            rt = Runtime(None, lambda *_: None)
            rt.core = TrackingCore()
            rt.pipeline.core = rt.core
            rt.pipeline.llm = Mock(stream=controlled_llm)
            rt.pipeline.tts = Mock(synthesize_stream=controlled_tts)
            rt.start()
            try:
                async with connect(rt.url, origin="http://127.0.0.1:5555", proxy=None) as ws:
                    await ws.send(json.dumps({"v": 1, "type": "auth", "role": "dashboard", "token": rt.token}))
                    assert json.loads(await ws.recv())["type"] == "ready"

                    # Start turn 1
                    await ws.send(json.dumps({"v": 1, "type": "chat.send", "id": "turn1", "mode": "chat", "text": "первый запрос"}))
                    await asyncio.wait_for(turn1_started.wait(), 3.0)
                    await asyncio.sleep(0.06)

                    # Cancel turn 1 explicitly, then immediately send turn 2
                    await ws.send(json.dumps({"v": 1, "type": "turn.cancel", "id": "turn1"}))
                    epoch_after_cancel = rt.core._epoch
                    await ws.send(json.dumps({"v": 1, "type": "chat.send", "id": "turn2", "mode": "chat", "text": "второй запрос"}))

                    events_t1: list[dict] = []
                    events_t2: list[dict] = []
                    t1_done = t2_done = False
                    deadline = time.monotonic() + 5.0
                    while time.monotonic() < deadline and not (t1_done and t2_done):
                        msg = json.loads(await asyncio.wait_for(ws.recv(), 2.0))
                        if msg["type"] == "telemetry":
                            continue
                        if msg.get("id") == "turn1":
                            assert not t1_done, f"Stale event arrived after turn1 chat.done: {msg}"
                            events_t1.append(msg)
                            if msg["type"] == "chat.done":
                                assert msg["cancelled"] is True
                                t1_done = True
                        elif msg.get("id") == "turn2":
                            events_t2.append(msg)
                            if msg["type"] == "chat.done":
                                assert msg["cancelled"] is False
                                assert msg["text"] == "Второй чистый ответ."
                                t2_done = True

                    assert t1_done and t2_done
                    # Verify no stale turn1 markers ever written under turn2's epoch
                    t2_writes = [pcm for ep, pcm in written_by_epoch if ep > epoch_after_cancel]
                    assert t2_writes, "Expected PCM writes for turn2"
                    assert all(b"\x11\x11" not in buf for buf in t2_writes), "Stale turn1 PCM leaked into turn2!"
            finally:
                rt.close()

    asyncio.run(run())


# ---------------------------------------------------------------------------
# 5. Sprint 1.3 replaces bundled chat with explicit offline refusal and a real memory command.
# ---------------------------------------------------------------------------

def test_offline_no_local_chat_memory_and_idle_process_unload(tmp_path, monkeypatch):
    monkeypatch.setenv("ASTRA_MEMORY_DB", str(tmp_path / "chat_mem.sqlite"))
    monkeypatch.setenv("ASTRA_IDLE_SECONDS", "3")
    monkeypatch.setattr(app_config.config, "voice_id", "xenia")

    proc = psutil.Process()

    async def run():
        with patch.object(portable_core, "_wasapi", _RecordingOutput):
            rt = Runtime(None, lambda *_: None)
            rt.start()
            try:
                async with connect(rt.url, origin="http://127.0.0.1:5555", proxy=None) as ws:
                    await ws.send(json.dumps({"v": 1, "type": "auth", "role": "dashboard", "token": rt.token}))
                    assert json.loads(await ws.recv())["type"] == "ready"

                    # 1) Fast-path phrase does NOT spawn LocalInference
                    await ws.send(json.dumps({"v": 1, "type": "chat.send", "id": "fast1", "mode": "chat", "text": "Астра"}))
                    while True:
                        msg = json.loads(await asyncio.wait_for(ws.recv(), 15.0))
                        if msg["type"] == "chat.done" and msg["id"] == "fast1":
                            assert msg["text"] == "Слушаю."
                            break
                    assert rt.local.process is None

                    # 2) No LLM is loaded in offline mode, even when legacy environment flags exist.
                    await ws.send(json.dumps({"v":1, "type":"chat.send", "id":"offline", "mode":"chat",
                                              "text":"Сколько планет в Солнечной системе?"}))
                    while True:
                        event = json.loads(await asyncio.wait_for(ws.recv(), 5))
                        if event["type"] != "telemetry":
                            assert event["type"] == "error" and "Автономный" in event["message"]
                            break
                    assert rt.local.process is None
                    # Exercise real Silero and the same SQLite + PCM + idle assertions below.
                    await ws.send(json.dumps({
                        "v": 1, "type": "chat.send", "id": "llm1", "mode": "chat",
                        "text": "Запомни мне интересны орбиты планет"
                    }))
                    deltas = []
                    done_text = ""
                    while True:
                        msg = json.loads(await asyncio.wait_for(ws.recv(), 90.0))
                        if msg["type"] == "telemetry":
                            continue
                        assert msg["type"] not in {"error", "warning"}, msg
                        if msg["type"] == "chat.delta" and msg["id"] == "llm1":
                            deltas.append(msg["text"])
                        elif msg["type"] == "chat.done" and msg["id"] == "llm1":
                            assert msg["cancelled"] is False
                            done_text = msg["text"]
                            break
                    assert deltas and "".join(deltas).strip() == done_text
                    assert rt.core._out is not None and rt.core._out.samples > 0
                    assert rt.local.process is not None and rt.local.process.is_alive()

                    # Verify dialogue was persisted in SQLite FTS5 memory
                    recalled = await rt.pipeline.memory.search("планет", "user", limit=5)
                    assert recalled and any("планет" in row.lower() for row in recalled)

                    # 3) Wait past ASTRA_IDLE_SECONDS=3 -> model process & audio output must be completely unloaded
                    deadline = time.monotonic() + 12.0
                    while time.monotonic() < deadline:
                        if rt.local.process is None and rt.core._out is None and not proc.children(recursive=True):
                            break
                        await asyncio.sleep(0.25)
                    assert rt.local.process is None, "LocalInference process still alive after idle timeout!"
                    assert rt.core._out is None, "Audio output stream still open after idle timeout!"
                    assert proc.children(recursive=True) == [], f"Lingering child processes: {proc.children(recursive=True)}"
            finally:
                rt.close()

    asyncio.run(run())


# ---------------------------------------------------------------------------
# 6. Sprint 1.2 Optimization QA: VoiceRouter LRU cache safety, limits & isolation
# ---------------------------------------------------------------------------

def test_voice_router_cache_safety_limits_and_cloud_isolation(monkeypatch):
    el_secret = "el_secret_cache_probe_777"
    fish_secret = "fish_secret_cache_probe_888"

    class CountingLocal:
        def __init__(self):
            self.calls: list[tuple[str, str, str]] = []
            self.chunk_count = 2
            self.chunk_bytes = 4
            self.fail_after_first = False

        async def synthesize_stream(self, text: str, emotion: str, voice: str):
            self.calls.append((text, emotion, voice))
            tag = hashlib.sha256(f"{voice}|{emotion}|{text}".encode()).digest()[:self.chunk_bytes]
            if len(tag) % 2:
                tag = tag[:-1]
            for idx in range(self.chunk_count):
                yield PcmChunk(tag if idx == 0 else bytes([idx % 256]) * len(tag), 24000)
                if self.fail_after_first and idx == 0:
                    raise RuntimeError("mid-stream failure")

    async def run():
        local = CountingLocal()
        access = Mock()
        access.require.side_effect = lambda svc: fish_secret if svc == "fish" else el_secret

        class FakeCloud:
            def __init__(self, key, ref, **_kw):
                self.key = key
                self.ref = ref

            async def synthesize_stream(self, text, emotion, voice):
                yield PcmChunk(b"\xaa\xbb" * 16, 24000)

        from astra_assistant.app.providers import elevenlabs_ws
        monkeypatch.setattr(voice_access, "FishAudio", FakeCloud)
        monkeypatch.setattr(elevenlabs_ws, "ElevenLabsWSProvider", FakeCloud)

        router = VoiceRouter(local, access)

        async def collect(text, emotion="neutral", voice="xenia"):
            return [c async for c in router.synthesize_stream(text, emotion, voice)]

        # 1) Valid time pattern cached byte-for-byte; invalid times & personal text NOT cached
        t_xenia_n = await collect("Сейчас 00:59.", "neutral", "xenia")
        assert await collect("Сейчас 00:59.", "neutral", "xenia") == t_xenia_n
        assert len(local.calls) == 1

        # Emotion & voice isolation
        t_xenia_h = await collect("Сейчас 00:59.", "happy", "xenia")
        t_baya_n = await collect("Сейчас 00:59.", "neutral", "baya")
        assert t_xenia_h != t_xenia_n and t_baya_n != t_xenia_n
        assert len(local.calls) == 3

        # Personal speech, invalid clock times, and >80 char strings must NOT cache
        for non_cacheable in (
            "Мой пароль от банка 1234",
            "Сейчас 24:00.",
            "Сейчас 12:60.",
            "Сейчас 12:05. Дополнительный личный текст",
            "Да." + " " * 80,
            el_secret,
        ):
            before = len(local.calls)
            await collect(non_cacheable)
            await collect(non_cacheable)
            assert len(local.calls) == before + 2, f"Unexpectedly cached: {non_cacheable!r}"

        # 2) Cloud voices (both Fish and ElevenLabs) must NEVER be cached even for system phrases
        entries_before_cloud = set(router.cache.entries.keys())
        for cloud_voice in (f"fish:{'a' * 32}", "elevenlabs:21m00Tcm4TlvDq8ikWAM"):
            for phrase in ("Да.", "Слушаю.", "Сейчас 12:05."):
                await collect(phrase, "neutral", cloud_voice)
        assert set(router.cache.entries.keys()) == entries_before_cloud
        assert el_secret not in repr(router.cache.entries)
        assert fish_secret not in repr(router.cache.entries)

        # 3) Cancelled (partial) and failed phrases must NEVER enter cache
        router.cache.clear()
        async with aclosing(router.synthesize_stream("Поняла.", "neutral", "xenia")) as st:
            await anext(st)
        assert not router.cache.entries

        local.fail_after_first = True
        with pytest.raises(RuntimeError):
            await collect("Принято.")
        assert not router.cache.entries
        local.fail_after_first = False

        # 4) Contract limits: max 256 chunks/phrase, max 256 KiB/phrase, max 32 entries, max 2 MiB total
        assert router.cache.max_entries == 32
        assert router.cache.max_bytes == 2 * 1024 * 1024
        assert router.cache.max_phrase == 256 * 1024

        # 257 chunks must NOT be cached
        local.chunk_count = 257
        local.chunk_bytes = 2
        await collect("Хорошо.")
        assert not router.cache.entries

        # 256 chunks within 256 KiB IS cached
        local.chunk_count = 256
        local.chunk_bytes = 2
        await collect("Хорошо.")
        assert ("xenia", "neutral", "Хорошо.") in router.cache.entries

        # > 32 distinct time entries evicts LRU to stay <= 32
        router.cache.clear()
        local.chunk_count = 1
        local.chunk_bytes = 4
        for minute in range(40):
            await collect(f"Сейчас 10:{minute:02d}.")
        assert len(router.cache.entries) == 32
        assert ("xenia", "neutral", "Сейчас 10:00.") not in router.cache.entries
        assert ("xenia", "neutral", "Сейчас 10:39.") in router.cache.entries

    asyncio.run(run())


# ---------------------------------------------------------------------------
# 7. Sprint 1.2 Optimization QA: PortableCore telemetry lifecycle & mic echo level
# ---------------------------------------------------------------------------

def test_portable_core_telemetry_stops_on_disconnect_and_restarts_plus_mic_level():
    async def run():
        core = portable_core.PortableCore()
        url = await core.open("tok123", lambda *_: None)

        async def auth_ws(role: str):
            ws = await connect(url, proxy=None)
            await ws.send(json.dumps({"v": 1, "type": "auth", "role": role, "token": "tok123"}))
            assert json.loads(await ws.recv())["type"] == "ready"
            return ws

        try:
            # No dashboard -> telemetry timer must NOT run (even with avatar connected)
            assert core._metrics is None
            avatar = await auth_ws("avatar")
            assert core._metrics is None

            # 1st dashboard starts timer; 2nd shares it; closing both stops timer
            d1 = await auth_ws("dashboard")
            assert json.loads(await asyncio.wait_for(d1.recv(), 2.0))["type"] == "telemetry"
            h = core._metrics
            assert h is not None
            d2 = await auth_ws("dashboard")
            assert core._metrics is h
            await d1.close()
            await asyncio.sleep(0.05)
            assert core._metrics is not None
            await d2.close()
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and core._metrics is not None:
                await asyncio.sleep(0.02)
            assert core._metrics is None

            # Reconnecting a dashboard restarts telemetry cleanly
            d3 = await auth_ws("dashboard")
            assert json.loads(await asyncio.wait_for(d3.recv(), 2.0))["type"] == "telemetry"
            assert core._metrics is not None
            await d3.close()
            await avatar.close()
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline and (core._metrics is not None or core._clients["avatar"]):
                await asyncio.sleep(0.02)
            assert core._metrics is None and not core._clients["avatar"]

            # Without avatar & without mic -> skips lip-sync and resets _level to 0
            core._out = _RecordingOutput("output", 24000)
            epoch = core.begin_playback()
            loud_pcm = struct.pack("<400h", *([16384] * 400))  # 1/60 s at 24 kHz, RMS=0.5
            assert core.write_pcm(epoch, loud_pcm, 24000) is True
            assert core._level == 0.0 and not core._mouth

            # Without avatar WITH mic active -> calculates _level for echo protection without avatar frames
            core._input = Mock(is_alive=Mock(return_value=True))
            sent_avatar = []
            orig_deliver = core._deliver
            core._deliver = lambda role, data: sent_avatar.append((role, data)) if role == "avatar" else orig_deliver(role, data)
            assert core.write_pcm(epoch, loud_pcm, 24000) is True
            await asyncio.sleep(0.05)
            assert core._level == pytest.approx(0.5, abs=0.01)
            assert sent_avatar == []
        finally:
            core._input = None
            await core.close()

    asyncio.run(run())
