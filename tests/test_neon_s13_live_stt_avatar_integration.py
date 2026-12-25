"""Sprint 1.3 QA suite: LiveVosk incremental STT, VRM/2D avatar contracts, and CloudSession+Pipeline readiness.

Strict QA invariants:
- Loopback-only sys.addaudithook (127.0.0.1 / ::1 / localhost / "" / None only).
- Isolated tmp_path for config, desktop.json, DPAPI keys, SQLite memory, and fake Whisper folders.
- Mocked portable_core._wasapi and zero external network, hardware mic, speakers, or OS side effects.
"""
from __future__ import annotations

import asyncio
from concurrent.futures import Future
import json
from pathlib import Path
import re
import struct
import sys
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch
import wave

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT.parent) not in sys.path:
    sys.path.insert(0, str(ROOT.parent))

from astra_assistant.app import cloud_ai, desktop_api, live_stt, portable_core, voice_access
from astra_assistant.app.assistant_services import AssistantServices
from astra_assistant.app.cloud_ai import CloudAIError
from astra_assistant.app.cloud_session import CloudSession
from astra_assistant.app.contracts import PcmChunk
from astra_assistant.app.pipeline import Pipeline
from astra_assistant.app.providers.memory import SQLiteMemory
from astra_assistant.app.providers.stt import SpeechRecognizer, _resample
from astra_assistant.app.runtime import Runtime

_APP_CONFIG_MOD = sys.modules["astra_assistant.app.config"]
_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost", "", None}
_AUDIT_INSTALLED = False


def _loopback_only_audit(event: str, args: tuple) -> None:
    if event == "socket.getaddrinfo":
        host = args[0]
        if isinstance(host, bytes):
            host = host.decode("ascii", errors="ignore")
        if host not in _LOOPBACK_HOSTS:
            raise AssertionError(f"Outbound DNS lookup forbidden in S1.3 QA: {host!r}")
    elif event in ("socket.connect", "socket.sendto"):
        addr = args[1]
        if isinstance(addr, tuple) and addr:
            host = addr[0]
            if isinstance(host, bytes):
                host = host.decode("ascii", errors="ignore")
            if host not in _LOOPBACK_HOSTS:
                raise AssertionError(f"Outbound socket traffic forbidden in S1.3 QA: {event} -> {host!r}")


@pytest.fixture(scope="module", autouse=True)
def _install_loopback_audit_hook():
    global _AUDIT_INSTALLED
    if not _AUDIT_INSTALLED:
        sys.addaudithook(_loopback_only_audit)
        _AUDIT_INSTALLED = True


@pytest.fixture(autouse=True)
def _isolate_env_and_profile(tmp_path, monkeypatch):
    cfg_file = tmp_path / "config.json"
    monkeypatch.setattr(_APP_CONFIG_MOD, "USER_CONFIG_FILE", cfg_file)
    monkeypatch.setattr(voice_access, "USER_CONFIG_FILE", cfg_file)
    monkeypatch.setenv("ASTRA_MEMORY_DB", str(tmp_path / "memory.sqlite"))
    monkeypatch.setenv("ASTRA_PRELOAD_CHAT", "0")
    monkeypatch.setenv("ASTRA_PRELOAD_VOICE", "0")
    monkeypatch.setenv("ASTRA_IDLE_SECONDS", "2")
    monkeypatch.setenv("ASTRA_TTS", "silero")
    monkeypatch.setenv("ASTRA_STT", "vosk")
    monkeypatch.setenv("ASTRA_DEVICE", "cpu")
    monkeypatch.delenv("ASTRA_OFFLINE", raising=False)
    monkeypatch.delenv("ASTRA_ALLOW_CLOUD", raising=False)
    monkeypatch.delenv("ASTRA_SILERO_MODEL", raising=False)
    monkeypatch.delenv("ASTRA_WHISPER_MODEL", raising=False)


class _RecordingWasapi:
    def __init__(self, direction: str, rate: int, device_name: str = ""):
        assert direction == "output" and rate == 24000
        self.samplerate = rate
        self.pcm = bytearray()
        self.writes = 0

    def start(self) -> None:
        pass

    def write(self, pcm: bytes) -> None:
        self.pcm.extend(pcm)
        self.writes += 1

    def close(self) -> None:
        pass


def _decode_wav_16k(path: Path) -> bytes:
    with wave.open(str(path), "rb") as wf:
        ch, sw, fr, nf = wf.getnchannels(), wf.getsampwidth(), wf.getframerate(), wf.getnframes()
        assert sw == 2
        raw = wf.readframes(nf)
    arr = np.frombuffer(raw, dtype=np.int16)
    if ch > 1:
        arr = arr.reshape(-1, ch).mean(axis=1).astype(np.int16)
    pcm = arr.tobytes()
    return _resample(pcm, fr) if fr != 16000 else pcm


# ---------------------------------------------------------------------------
# 1. LiveVosk incremental STT & Pipeline fallback
# ---------------------------------------------------------------------------

def test_use_live_vosk_engine_selection(tmp_path, monkeypatch):
    monkeypatch.setattr(live_stt, "resource_path", lambda env_name, default_rel: tmp_path / default_rel)

    monkeypatch.setenv("ASTRA_STT", "vosk")
    assert live_stt.use_live_vosk() is True

    monkeypatch.setenv("ASTRA_STT", "whisper")
    assert live_stt.use_live_vosk() is False

    monkeypatch.setenv("ASTRA_STT", "auto")
    assert live_stt.use_live_vosk() is True

    whisper_dir = tmp_path / "models" / "faster-whisper-small"
    whisper_dir.mkdir(parents=True)
    assert live_stt.use_live_vosk() is False


def test_live_vosk_chunking_reset_idle_unload_and_error_poisoning(tmp_path, monkeypatch):
    accepted_chunks: list[bytes] = []
    created_models: list[str] = []

    class FakeModel:
        def __init__(self, path: str):
            created_models.append(path)

    class FakeKaldi:
        def __init__(self, model, rate: int):
            assert rate == 16000
            self.fail_now = False

        def AcceptWaveform(self, data: bytes) -> bool:
            accepted_chunks.append(data)
            if b"FAIL" in data:
                raise RuntimeError("simulated decode error")
            return len(accepted_chunks) == 1

        def Result(self) -> str:
            return json.dumps({"text": "привет"}, ensure_ascii=False)

        def FinalResult(self) -> str:
            return json.dumps({"text": "мир"}, ensure_ascii=False)

    fake_vosk = SimpleNamespace(Model=FakeModel, KaldiRecognizer=FakeKaldi)
    monkeypatch.setitem(sys.modules, "vosk", fake_vosk)
    monkeypatch.setenv("ASTRA_VOSK_MODEL", str(tmp_path / "vosk-ru"))

    lv = live_stt.LiveVosk()
    try:
        # < 4096 bytes queued without spawning recognizer yet
        assert lv.feed(b"\x01\x00" * 1000, final=False) is None
        assert accepted_chunks == []

        # >= 4096 bytes triggers incremental chunk processing
        assert lv.feed(b"\x01\x00" * 2500, final=False) is None
        fut = lv.feed(b"\x02\x00" * 3000, final=True)
        assert isinstance(fut, Future)
        assert fut.result(timeout=3.0) == "привет мир"
        assert len(created_models) == 1
        assert lv.offset == 0 and lv.state == {"parts": []}

        # Empty feed after idle timeout drops cached model handle
        lv.last = time.monotonic() - 120.0
        assert lv.feed(b"", final=False) is None
        assert lv.model is None and lv.pending is None

        # Error poisoning marks state['failed'] and raises on final
        fut_err = lv.feed(b"FAIL" + b"\x00" * 5000, final=True)
        assert isinstance(fut_err, Future)
        with pytest.raises(RuntimeError, match="simulated decode error"):
            fut_err.result(timeout=3.0)
        assert lv.offset == 0 and lv.state == {"parts": []}
    finally:
        lv.pool.shutdown(wait=True, cancel_futures=True)


def test_real_live_vosk_ready_wav_and_pipeline_fallback(tmp_path):
    wav_path = ROOT / "resources/voices/jarvis-howdy/ru/ready.wav"
    assert wav_path.is_file()
    pcm_16k = _decode_wav_16k(wav_path)

    lv = live_stt.LiveVosk()
    try:
        step = 3200
        for pos in range(step, len(pcm_16k), step):
            lv.feed(pcm_16k[:pos], final=False)
        fut = lv.feed(pcm_16k, final=True)
        assert isinstance(fut, Future)
        transcript = fut.result(timeout=15.0)
        assert "подключен" in transcript.lower(), f"Unexpected LiveVosk transcript: {transcript!r}"
    finally:
        lv.pool.shutdown(wait=True, cancel_futures=True)
        lv.model = None

    # Verify Pipeline falls back transparently to buffered stt.transcribe() if streaming transcript Future failed
    async def _run_fallback():
        failed_future: Future[str] = Future()
        failed_future.set_exception(RuntimeError("live decoder failed"))

        stt = SpeechRecognizer()
        core = Mock()
        core.write_pcm.return_value = True
        core.capture_running.return_value = False
        spoken: list[str] = []

        class StubTTS:
            async def synthesize_stream(self, text, emotion, voice):
                spoken.append(text)
                yield PcmChunk(b"\x01\x00" * 160, 24000)

        class StubLLM:
            async def stream(self, text, mode, context):
                assert "готовой" in text.lower() or "подключен" in text.lower()
                yield "Да."

        mem = SQLiteMemory(tmp_path / "fallback_mem.sqlite")
        pipe = Pipeline(core, stt, StubTTS(), StubLLM(), mem)
        t = await pipe.run("fb1", 1, pcm=pcm_16k, transcript=failed_future)
        assert t.status == "ok"
        assert t.stt_ms is not None and t.stt_ms > 0
        published = [json.loads(c.args[0]) for c in core.publish.call_args_list]
        assert any(ev["type"] == "chat.user" and "подключен" in ev["text"].lower() for ev in published)
        assert any(ev["type"] == "chat.done" and ev["text"] == "Да." for ev in published)

    asyncio.run(_run_fallback())


def test_s13_defect_live_vosk_close_must_release_model_reference(tmp_path, monkeypatch):
    """DEF-S13-07 [P2] (app/live_stt.py:68-70): LiveVosk.close() skips clearing self.model reference."""
    class FakeModel:
        def __init__(self, path: str):
            self.path = path

    class FakeKaldi:
        def __init__(self, model, rate: int):
            pass

        def AcceptWaveform(self, data: bytes) -> bool:
            return False

        def FinalResult(self) -> str:
            return json.dumps({"text": "тест"}, ensure_ascii=False)

    monkeypatch.setitem(sys.modules, "vosk", SimpleNamespace(Model=FakeModel, KaldiRecognizer=FakeKaldi))
    monkeypatch.setenv("ASTRA_VOSK_MODEL", str(tmp_path / "vosk-ru"))

    lv = live_stt.LiveVosk()
    try:
        fut = lv.feed(b"\x01\x00" * 3000, final=True)
        assert isinstance(fut, Future)
        assert fut.result(timeout=3.0) == "тест"
        assert lv.model is not None

        lv.close()
        assert lv.model is None and lv.pending is None, (
            "DEF-S13-07: LiveVosk.close() kept strong reference to self.model/self.pending instead of releasing them!"
        )
    finally:
        lv.pool.shutdown(wait=True, cancel_futures=True)
        lv.model = None
        lv.pending = None


# ---------------------------------------------------------------------------
# 2. 3D VRM Assets & 2D/3D Avatar + DesktopAPI Contracts
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("model_name", ["White_Haired_Girl.vrm"])
def test_vrm_models_have_valid_glb_bones_presets_and_zero_external_uris(model_name):
    model_path = ROOT / "ui" / "avatar" / "assets" / "models" / model_name
    if not model_path.is_file():
        pytest.skip("Personal White_Haired_Girl is not distributed")
    raw = model_path.read_bytes()
    magic, version, total_len = struct.unpack_from("<4sII", raw, 0)
    assert magic == b"glTF" and version == 2 and total_len == len(raw)

    chunk_len, chunk_type = struct.unpack_from("<I4s", raw, 12)
    assert chunk_type == b"JSON"
    doc = json.loads(raw[20:20 + chunk_len].decode("utf-8"))

    # Embedded textures only — zero remote URIs
    for image in doc.get("images", []):
        assert not image.get("uri"), f"External image URI in offline VRM {model_name}: {image.get('uri')!r}"
    for buf in doc.get("buffers", []):
        uri = buf.get("uri", "")
        assert not uri or uri.startswith("data:"), f"External buffer URI in {model_name}: {uri!r}"

    vrm = doc["extensions"]["VRM"]
    bones = {b["bone"] for b in vrm["humanoid"]["humanBones"]}
    required_bones = {"head", "neck", "chest", "spine", "rightUpperArm", "rightLowerArm", "rightHand"}
    assert required_bones <= bones, f"Missing bones in {model_name}: {required_bones - bones}"

    presets = {g["presetName"] for g in vrm["blendShapeMaster"]["blendShapeGroups"]}
    required_presets = {"a", "i", "u", "e", "o", "blink", "neutral", "joy", "angry", "sorrow"}
    assert required_presets <= presets, f"Missing VRM presets in {model_name}: {required_presets - presets}"


def test_desktop_api_avatar_discovery_gestures_and_offline_viewer_safety(tmp_path, monkeypatch):
    with patch.object(portable_core, "_wasapi", _RecordingWasapi):
        rt = Runtime(None, lambda *_: None)
        api = desktop_api.DesktopAPI()
        api._runtime = rt
        rt.start()
        try:
            # Fresh profiles default to Kujira 2.5D; the optional personal VRM remains selectable.
            state = api.get_avatar()
            has_white = (_APP_CONFIG_MOD.MODELS_DIR / "White_Haired_Girl.vrm").is_file()
            assert state["model"] == "kujira"
            assert state["custom"] is False
            if has_white:
                chosen = api.set_avatar("3d", "white-haired-girl")
                assert chosen["model"] == "white-haired-girl" and chosen["custom"] is True
                api.set_avatar("2.5d", "kujira")

            # When MODELS_DIR lacks White_Haired_Girl.vrm -> custom=False
            monkeypatch.setattr(_APP_CONFIG_MOD, "MODELS_DIR", tmp_path)
            assert api.get_avatar()["model"] == "kujira" and api.get_avatar()["custom"] is False

            # Verify valid gesture emission pairs don't collide cleanly like set_avatar
            for emo in ("happy", "sad", "angry", "surprised", "neutral"):
                for gest in ("none", "wave"):
                    api.avatar_gesture(emo, gest)
            with pytest.raises(ValueError):
                api.avatar_gesture("happy", "jump")
        finally:
            rt.close()

    char_js = (ROOT / "ui" / "avatar" / "character.mjs").read_text("utf-8")
    assert "White_Haired_Girl.vrm" in char_js and "astra_avatar.vrm" not in char_js
    assert not re.search(r"https?://", char_js)

    vec_js = (ROOT / "ui" / "avatar" / "livliv_viewer.mjs").read_text("utf-8")
    external_urls = [u for u in re.findall(r"https?://[^\s'\"`]+", vec_js) if not u.startswith("http://www.w3.org/")]
    assert external_urls == []


# ---------------------------------------------------------------------------
# 3. CloudSession (Middle Neon 2) <-> Pipeline Integration Readiness Loopback
# ---------------------------------------------------------------------------

def test_cloud_session_pipeline_loopback_preemption_errors_and_isolation(tmp_path, monkeypatch):
    secret = "sk_test_s13_cloud_session_pipe_98765"
    server_started = asyncio.Event()
    server_a_closed = asyncio.Event()
    turn2_saw_a_closed = False

    async def raw_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        nonlocal turn2_saw_a_closed
        is_hang = False
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            header_lines = head.decode("ascii", errors="ignore").splitlines()[1:]
            headers_lower = {
                k.lower(): v
                for k, v in (line.split(": ", 1) for line in header_lines if ": " in line)
            }
            content_len = int(headers_lower.get("content-length", "0"))
            raw_body = await reader.readexactly(content_len) if content_len > 0 else b"{}"
            body = json.loads(raw_body.decode("utf-8"))
            user_msg = body["messages"][-1]["content"]
            is_anthropic = "x-api-key" in headers_lower

            if "err503" in user_msg:
                payload = json.dumps({"error": f"secret {secret}"}).encode("utf-8")
                writer.write(
                    b"HTTP/1.1 503 Service Unavailable\r\n"
                    b"Content-Type: application/json\r\n"
                    + f"Content-Length: {len(payload)}\r\n".encode("ascii")
                    + b"Connection: close\r\n\r\n"
                    + payload
                )
                await writer.drain()
                return

            writer.write(
                b"HTTP/1.1 200 OK\r\n"
                b"Content-Type: text/event-stream; charset=utf-8\r\n"
                b"Connection: close\r\n\r\n"
            )
            if "hang_barge_in" in user_msg:
                is_hang = True
                if is_anthropic:
                    writer.write(
                        b'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"Anthropic "}}\n\n'
                    )
                else:
                    writer.write(
                        b'data: {"choices":[{"delta":{"content":"\xd0\x94\xd0\xb2\xd0\xb0 \xd1\x81\xd0\xbb\xd0\xbe\xd0\xb2\xd0\xb0. "}}]}\n\n'
                    )
                await writer.drain()
                server_started.set()
                while True:
                    data = await asyncio.wait_for(reader.read(1024), timeout=5.0)
                    if not data:
                        break
                return

            if is_anthropic:
                turn2_saw_a_closed = server_a_closed.is_set()
                writer.write(
                    b'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"\xd0\x9f\xd1\x80\xd0\xb8\xd0\xb2\xd0\xb5\xd1\x82 \xd0\xbe\xd1\x82 Claude."}}\n\n'
                    b'data: {"type":"message_stop"}\n\n'
                )
            else:
                writer.write(
                    b'data: {"choices":[{"delta":{"content":"\xd0\x9e\xd1\x82\xd0\xb2\xd0\xb5\xd1\x82 OpenAI."}}]}\n\n'
                    b"data: [DONE]\n\n"
                )
            await writer.drain()
        except (ConnectionError, EOFError, asyncio.IncompleteReadError, TimeoutError):
            pass
        finally:
            if is_hang:
                server_a_closed.set()
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass

    class _SessionRouter:
        def __init__(self, session: CloudSession):
            self.session = session
            self.provider = "openai"
            self.model = "gpt-4o-mini"
            self.thread_id = "thread-A"
            self.seq = 0

        async def stream(self, text: str, mode: str, context: list[str]):
            self.seq += 1
            tid = f"pipe-turn-{self.seq}"
            msgs = [{"role": "system", "content": "Отвечай кратко."}]
            if context:
                msgs.append({"role": "user", "content": "\n".join(context)})
            msgs.append({"role": "user", "content": text})
            async for delta in self.session.stream(
                turn_id=tid,
                thread_id=self.thread_id,
                provider=self.provider,
                model=self.model,
                key=secret,
                messages=msgs,
            ):
                yield delta

    async def _run():
        baseline_tasks = {t for t in asyncio.all_tasks() if t is not asyncio.current_task()}
        written: list[tuple[int, bytes]] = []

        class TrackingCore(portable_core.PortableCore):
            def write_pcm(self, epoch, pcm, sample_rate):
                ok = super().write_pcm(epoch, pcm, sample_rate)
                if ok:
                    written.append((epoch, bytes(pcm)))
                return ok

        async def _fake_tts(clause, emotion, voice):
            tag = b"\x11\x11" if "Два" in clause else b"\x22\x22"
            yield PcmChunk(tag * 120, 24000)

        server = await asyncio.start_server(raw_handler, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        base_url = f"http://127.0.0.1:{port}"
        async with server:
            monkeypatch.setitem(cloud_ai._BASE, "openai", base_url)
            monkeypatch.setitem(cloud_ai._BASE, "anthropic", base_url)

            with patch.object(portable_core, "_wasapi", _RecordingWasapi):
                core = TrackingCore()
                published_events: list[str] = []
                orig_publish = core.publish

                def _track_publish(msg: str):
                    published_events.append(msg)
                    return orig_publish(msg)

                core.publish = _track_publish  # type: ignore[method-assign]
                await core.open("cs_tok", lambda *_: None)
                mem = SQLiteMemory(tmp_path / "cs_pipe.sqlite")
                svc = AssistantServices(root=tmp_path)
                session = CloudSession(stream_fn=cloud_ai.stream, first_delta_timeout_s=2.0, delta_timeout_s=2.0)
                router = _SessionRouter(session)
                tts = Mock(synthesize_stream=_fake_tts)
                pipe = Pipeline(core, None, tts, router, mem, services=svc)
                try:
                    # 1) Turn 1 hangs after emitting first clause -> Turn 2 interrupts and closes HTTP A first
                    ep1 = core.begin_playback()
                    task1 = asyncio.create_task(pipe.run("t1", ep1, text="hang_barge_in"))
                    await asyncio.wait_for(server_started.wait(), 5.0)
                    await asyncio.sleep(0.05)

                    core.cancel_playback(ep1)
                    task1.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await asyncio.wait_for(task1, 3.0)
                    await asyncio.wait_for(server_a_closed.wait(), 3.0)

                    # Switch provider & thread cleanly
                    router.provider = "anthropic"
                    router.model = "claude-sonnet-4-20250514"
                    router.thread_id = "thread-B"
                    ep2 = core.begin_playback()
                    t2 = await asyncio.wait_for(pipe.run("t2", ep2, text="проверка Claude"), 5.0)
                    assert t2.status == "ok"
                    assert turn2_saw_a_closed is True
                    assert any(ep == ep2 and b"\x11\x11" not in pcm for ep, pcm in written)
                    assert session.stats("pipe-turn-2")["status"] == "ok"

                    # 2) HTTP 503 failure does not corrupt next turn or leak secret
                    router.provider = "openai"
                    router.model = "gpt-4o-mini"
                    ep3 = core.begin_playback()
                    t3 = await asyncio.wait_for(pipe.run("t3", ep3, text="err503"), 5.0)
                    assert t3.status == "error"
                    assert await mem.search("err503", "user") == []

                    ep4 = core.begin_playback()
                    t4 = await asyncio.wait_for(pipe.run("t4", ep4, text="восстановление"), 5.0)
                    assert t4.status == "ok"
                    assert await mem.search("восстановление", "user")

                    # Check zero leaked secrets in Core published messages or CloudSession stats
                    assert published_events
                    assert secret not in json.dumps(published_events, ensure_ascii=False)
                    assert session.stats("pipe-turn-3")["status"] == "error"
                finally:
                    await session.aclose()
                    await core.close()

        await asyncio.sleep(0)
        remaining = {t for t in asyncio.all_tasks() if t is not asyncio.current_task() and not t.done()}
        assert remaining == baseline_tasks

    asyncio.run(_run())
