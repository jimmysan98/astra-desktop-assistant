"""Exclusive compatibility backend for machines where Windows cannot load the v1 PYD.

CPAL and PortAudio are never opened together. This backend has no RT guarantees.
"""
from __future__ import annotations

import asyncio
import ctypes
import json
import math
import re
import secrets
import struct
import threading
import time
from contextlib import contextmanager

from .pipeline import MODES
from .voice_activity import EchoGate


def _command(v):
    if not isinstance(v, dict) or v.get("v") != 1 or not isinstance(v.get("id"), str):
        return False
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", v["id"]):
        return False
    if v.get("type") == "turn.cancel":
        return len(v) == 3
    return (v.get("type") == "chat.send" and len(v) == 5 and v.get("mode") in MODES
            and isinstance(v.get("text"), str) and bool(v["text"].strip())
            and len(v["text"].encode("utf-8")) <= 8192)


def _wasapi(direction, rate, device_name=""):
    import sounddevice as sd

    host = next(h for h in sd.query_hostapis() if h["name"] == "Windows WASAPI")
    device = host[f"default_{direction}_device"]
    if device_name:
        devices = sd.query_devices()
        device = next((i for i in host["devices"] if devices[i]["name"] == device_name
                       and devices[i]["max_input_channels"]), -1)
        if device < 0:
            raise RuntimeError("Микрофон не найден. Выберите другой в настройках.")
    if device < 0:
        raise RuntimeError(f"No WASAPI {direction} device")
    cls = sd.RawOutputStream if direction == "output" else sd.RawInputStream
    return cls(device=device, samplerate=rate, channels=1, dtype="int16", latency="low",
               blocksize=rate // 100, extra_settings=sd.WasapiSettings(auto_convert=True))


@contextmanager
def _endpoint():
    import comtypes
    from pycaw.pycaw import AudioUtilities
    comtypes.CoInitialize()
    try:
        yield AudioUtilities.GetSpeakers().EndpointVolume
    finally:
        comtypes.CoUninitialize()


class PortableCore:
    CAPTURE_GENERATIONS = True

    def __init__(self):
        self.microphone = ""
        self._stream_id = None
        self.live_vosk = False
        self.set_speech_pause(1200)
        self.wake_only = False
        self._clients = {"dashboard": set(), "avatar": set()}
        self._epoch = self._seq = 0
        self._out = self._input = None
        self._metrics = None
        self._io = threading.Lock()
        self._playback_lock = threading.Lock()
        self._stop = threading.Event()
        self._last_epoch = 0
        self._echo_gate = EchoGate(sample_rate=16000)
        self._error = ""
        self._level = 0.0
        self._mouth = bytearray()

    async def open(self, token, handler):
        from websockets.asyncio.server import serve
        from websockets.exceptions import ConnectionClosed

        self._loop = asyncio.get_running_loop()
        self._handler = handler

        async def connect(ws):
            if ws.request.path != "/v1" or len(self._server.connections) > 8:
                return
            try:
                raw = await asyncio.wait_for(ws.recv(), 5)
                if not isinstance(raw, str):
                    return
                auth = json.loads(raw)
                if not isinstance(auth, dict) or auth.get("type") != "auth" or auth.get("v") != 1:
                    return
                role = auth.get("role")
                if (role not in self._clients or not isinstance(auth.get("token"), str)
                        or not secrets.compare_digest(auth["token"], token)):
                    return
                clients = self._clients[role]
                clients.add(ws)
                try:
                    await ws.send('{"v":1,"type":"ready"}')
                    if role == "dashboard" and self._metrics is None:
                        self._metrics = self._loop.call_soon(self._sample)
                    async for raw in ws:
                        if role != "dashboard" or not isinstance(raw, str):
                            break
                        v = json.loads(raw)
                        if not _command(v):
                            break
                        handler(v, b"")
                finally:
                    clients.discard(ws)
                    if role == "dashboard" and not clients and self._metrics is not None:
                        self._metrics.cancel()
                        self._metrics = None
            except (ValueError, TypeError, TimeoutError, ConnectionClosed):
                return

        self._server = await serve(connect, "127.0.0.1", 0, compression=None, max_size=65536,
                                   max_queue=16, close_timeout=1, open_timeout=5,
                                   origins=[None, re.compile(r"http://(?:127\.0\.0\.1|localhost):\d+")])
        return f"ws://127.0.0.1:{self._server.sockets[0].getsockname()[1]}/v1"

    def _sample(self):
        import psutil
        self.publish(json.dumps({"v": 1, "type": "telemetry", "cpu": psutil.cpu_percent(),
                                 "ram": psutil.virtual_memory().percent, "gpu": None}))
        self._metrics = self._loop.call_later(1, self._sample)

    def _deliver(self, role, data):
        from websockets.asyncio.server import broadcast
        broadcast(self._clients[role], data)

    def publish(self, message):
        kind = json.loads(message)["type"]
        role = "avatar" if kind.startswith("avatar.") else "dashboard"
        self._loop.call_soon_threadsafe(self._deliver, role, message)

    def _lip(self, rms):
        if not self._clients["avatar"]:
            return
        self._seq = (self._seq + 1) & 0xffffffff
        mouth = min(1, rms * 5)
        data = struct.pack("<BBHI6f", 1, 1, int(rms > 0.0001), self._seq, rms,
                           mouth * 0.7, 0, mouth * 0.1, 0, mouth * 0.2)
        self._loop.call_soon_threadsafe(self._deliver, "avatar", data)

    def begin_playback(self):
        with self._playback_lock:
            self._epoch += 1
            return self._epoch

    def cancel_playback(self, epoch):
        with self._playback_lock:
            if epoch != self._epoch:
                return False
            self._epoch += 1
            self._echo_gate.clear_reference()
        self._lip(0)
        return True

    def write_pcm(self, epoch, pcm, sample_rate):
        with self._io:
            if epoch != self._epoch:
                return False
            if self._out is None or self._out.samplerate != sample_rate:
                if self._out is not None:
                    self._out.close()
                self._out = _wasapi("output", sample_rate)
                self._out.start()
                self._mouth.clear()
            size = 2 * (sample_rate // 60)
            # Pipeline normally supplies 20 ms. Keep larger external writes
            # cancellable and feed the reference just before each blocking write.
            block_size = 2 * (sample_rate // 10)
            for offset in range(0, len(pcm), block_size):
                if epoch != self._epoch:
                    return False
                block = pcm[offset:offset + block_size]
                if self._last_epoch != epoch:
                    self._mouth.clear()
                    self._last_epoch = epoch
                self._echo_gate.feed_reference(block, sample_rate, time.monotonic())
                self._out.write(block)
            if not self._clients["avatar"] and not self.capture_running():
                self._mouth.clear()
                self._level = 0.0
                return epoch == self._epoch
            self._mouth.extend(pcm)
            while len(self._mouth) >= size:
                samples = memoryview(self._mouth[:size]).cast("h")
                rms = math.sqrt(sum(x*x for x in samples) / len(samples)) / 32768
                self._level = rms
                self._lip(rms)
                del self._mouth[:size]
            return epoch == self._epoch

    def drain_playback(self, epoch):
        """Wait for PortAudio to finish the requested launch confirmation."""
        with self._io:
            if epoch != self._epoch:
                return False
            if self._out is not None:
                stream, self._out = self._out, None
                try:
                    stream.stop()
                finally:
                    stream.close()
            return epoch == self._epoch

    def set_speech_pause(self, milliseconds):
        if type(milliseconds) is not int or not 400 <= milliseconds <= 3000:
            raise ValueError("Пауза в конце фразы от 400 до 3000 мс.")
        # Silero classifies 512 samples at 16 kHz. Round upwards so that
        # even the last partial window of an allowed pause is preserved.
        self._end_frames = (milliseconds + 31) // 32

    def _capture(self, model, startup, stream_id=None):
        # Freeze the generation on this thread. Late messages from an old
        # device must not be attributed to a replacement device.
        origin = {} if stream_id is None else {"stream_id": stream_id}
        live = None
        try:
            if self.live_vosk:
                from .live_stt import LiveVosk
                live = LiveVosk()
            import numpy as np
            import onnxruntime as ort
            from .providers.speech_signal import SpeechSignal

            levels = SpeechSignal()
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = 1
            vad = ort.InferenceSession(model, sess_options=opts, providers=["CPUExecutionProvider"])
            state = np.zeros((2, 1, 128), np.float32)
            samples = np.zeros((1, 576), np.float32)
            rate = np.array(16000, dtype=np.int64)
            pre = bytearray()
            speech = bytearray()
            silence = 0
            meter_at = 0
            source = _wasapi("input", 16000, self.microphone) if self.microphone else _wasapi("input", 16000)
            with source as stream:
                startup.set()
                while not self._stop.is_set():
                    data, overflow = stream.read(512)
                    captured_at = time.monotonic()
                    epoch = self._last_epoch
                    data = bytes(data)
                    if overflow:
                        self._echo_gate.reset_capture()
                        levels = SpeechSignal()
                        if live:
                            live.reset()
                        pre.clear()
                        speech.clear()
                        silence = 0
                        state.fill(0)
                        samples.fill(0)
                    # Use the same input scale for VAD and the energy gate. Retain
                    # raw PCM for the recognizer so retries never double the gain.
                    detection = levels.block(data)
                    samples[0, :64] = samples[0, -64:]
                    samples[0, 64:] = np.frombuffer(detection, "<i2") / 32768.0
                    p, state = vad.run(None, {"input": samples, "state": state, "sr": rate})
                    decision = self._echo_gate.observe(detection, captured_at, float(p.item()))
                    # Interrupts can be confirmed after speech has already started.
                    # Only cancel the epoch that actually supplied the reference.
                    if decision.interrupt and not self.wake_only and epoch and self.cancel_playback(epoch):
                        self._loop.call_soon_threadsafe(self._handler, {"type": "barge_in", "epoch": epoch, **origin}, b"")
                    if decision.speech:
                        if not speech:
                            # Interrupt PC work on speech onset even with the dashboard closed.
                            self._loop.call_soon_threadsafe(self._handler, {"type": "speech.start", **origin}, b"")
                            speech.extend(pre[-8 * 1024:] if decision.interrupt else pre)
                            pre.clear()
                        speech.extend(data)
                        last = captured_at
                        silence = 0
                    elif speech:
                        silence += 1
                        speech.extend(data)
                    else:
                        pre.extend(data)
                        del pre[:-10 * 1024]  # ten whole 32 ms frames at 16 kHz
                    if (self._clients["dashboard"] or self._clients["avatar"]) and captured_at >= meter_at:
                        meter_at = captured_at + 0.125
                        rms = float(np.sqrt(np.mean(samples[0, 64:]**2)))
                        event = {"type": "mic.level", "level": min(1., rms*10), "speech": bool(speech), **origin}
                        self._loop.call_soon_threadsafe(self._handler, event, b"")
                    finished = bool(speech) and (silence >= self._end_frames or len(speech) >= 640000)
                    transcript = live.feed(speech, finished) if live else None
                    if finished:
                        meta = {"type": "speech", "vad_ms": (time.monotonic()-last)*1000, **origin}
                        if transcript is not None:
                            meta["transcript"] = transcript
                        self._loop.call_soon_threadsafe(self._handler, meta, bytes(speech))
                        speech.clear()
                        levels = SpeechSignal()
        except Exception as exc:
            self._error = str(exc)
            if startup.is_set():
                self._loop.call_soon_threadsafe(self._handler, {"type":"audio.error","message":self._error, **origin}, b"")
        finally:
            self._echo_gate.reset()
            if live:
                live.close()
            startup.set()

    def configure_capture(self, model, wake=None, *, stream_id=None):
        if wake:
            raise RuntimeError("Для активации по имени требуется astra_core v1.")
        self._vad = model
        self._stream_id = stream_id

    def start_audio_capture(self):
        if self.capture_running():
            return True
        self._error = ""
        self._stop.clear()
        ready = threading.Event()
        self._input = threading.Thread(target=self._capture, args=(self._vad, ready, self._stream_id), daemon=True)
        self._input.start()
        if not ready.wait(10):
            self._stop.set()
            self._error = "Таймаут запуска микрофона"
        return not self._error

    def stop_audio_capture(self):
        self._stop.set()
        if self._input:
            self._input.join(timeout=2)

    def capture_running(self):
        return bool(self._input and self._input.is_alive())

    def audio_error(self):
        return self._error

    async def close(self):
        if self._metrics is not None:
            self._metrics.cancel()
            self._metrics = None
        self._server.close()
        await self._server.wait_closed()
        await asyncio.to_thread(self.stop_audio_capture)
        await asyncio.to_thread(self.release_output, None)

    def release_output(self, epoch):
        with self._io:
            if epoch is not None and self._last_epoch > epoch:
                return
            if self._out:
                self._out.close()
                self._out = None

    @staticmethod
    def get_volume():
        with _endpoint() as volume:
            return volume.GetMasterVolumeLevelScalar() * 100

    @staticmethod
    def set_volume(percent):
        with _endpoint() as volume:
            volume.SetMasterVolumeLevelScalar(percent / 100, None)

    @staticmethod
    def set_mute(muted):
        with _endpoint() as volume:
            volume.SetMute(int(muted), None)

    @staticmethod
    def get_mute():
        with _endpoint() as volume:
            return bool(volume.GetMute())

    @staticmethod
    def minimize_all():
        import pythoncom
        from win32com.client import Dispatch
        pythoncom.CoInitialize()
        try:
            Dispatch("Shell.Application").MinimizeAll()
        finally:
            pythoncom.CoUninitialize()

    @staticmethod
    def media_control(action):
        # Only single, named hardware media keys on the compatibility backend.
        key = {"next": 0xB0, "previous": 0xB1, "toggle": 0xB3, "pause": 0xB3, "play": 0xB3}.get(action)
        if key is None:
            return False
        user = ctypes.windll.user32
        user.keybd_event(key, 0, 1, 0)
        user.keybd_event(key, 0, 3, 0)
        return True
