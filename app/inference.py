"""Demand-start local models in a disposable process. No network, UI or audio devices."""
from __future__ import annotations

import asyncio
import logging
import multiprocessing as mp
import os
import sys
import uuid
from contextlib import aclosing

from .contracts import PcmChunk

log = logging.getLogger(__name__)


def _offline(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto"}:
        raise RuntimeError("Local inference has no network access")


def _worker(conn):
    os.environ.update(ASTRA_ALLOW_CLOUD="0", HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
                      HF_HUB_DISABLE_TELEMETRY="1")
    if os.getenv("ASTRA_TTS", "auto") not in ("silero", "chatterbox", "auto"):
        os.environ["ASTRA_TTS"] = "silero"
    # Event-loop creation on Windows uses a private socketpair.
    with asyncio.Runner() as runner:
        runner.get_loop()
        sys.addaudithook(_offline)
        try:
            runner.run(_serve(conn))
        finally:
            conn.close()


async def _serve(conn):
    from .providers.tts import SpeechSynthesizer
    from .providers.stt import SpeechRecognizer
    voice, stt = SpeechSynthesizer(), SpeechRecognizer()
    tasks = {}

    async def dispatch(key, op, args):
        try:
            if op == "voice":
                async for chunk in voice.synthesize_stream(*args):
                    conn.send((key, "pcm", (chunk.pcm, chunk.sample_rate)))
            elif op == "stt":
                conn.send((key, "text", await stt.transcribe(*args)))
            elif op == "warm_voice":
                await voice.warmup(*args)
            else:
                raise ValueError("Unknown request")
        except Exception as exc:
            conn.send((key, "error", type(exc).__name__))
        finally:
            tasks.pop(key, None)
            conn.send((key, "done", None))

    try:
        while True:
            key, op, args = await asyncio.to_thread(conn.recv)
            if op == "exit":
                break
            if op == "cancel":
                task = tasks.get(key)
                if task:
                    task.cancel()
            else:
                tasks[key] = asyncio.create_task(dispatch(key, op, args))
    except (EOFError, OSError):
        pass
    finally:
        for task in list(tasks.values()):
            task.cancel()
        await asyncio.gather(*tasks.values(), return_exceptions=True)


class LocalInference:
    """One reader, isolated request queues, graceful stop with a bounded join."""
    def __init__(self, *, idle_seconds=60):
        self.process = self.reader = self.conn = None
        self.queues = {}
        self.guard = asyncio.Lock()
        self._idle_seconds = idle_seconds
        self._idle = None
        self._closing = None
        self.keep_warm = None

    def _cancel_idle(self):
        if self._idle is not None:
            self._idle.cancel()
            self._idle = None

    def _expire(self):
        self._idle = None
        if not self.queues and self.process is not None:
            if self.keep_warm and self.keep_warm():
                self._idle = asyncio.get_running_loop().call_later(self._idle_seconds, self._expire)
                return
            self._closing = asyncio.create_task(self.close())

    async def _read(self, conn):
        try:
            while True:
                key, kind, value = await asyncio.to_thread(conn.recv)
                if (q := self.queues.get(key)) is not None:
                    await q.put((kind, value))
        except (EOFError, OSError, ValueError):
            if self.conn is conn:
                for q in tuple(self.queues.values()):
                    await q.put(("error", "WorkerExit"))

    async def _open(self):
        if self.process and self.process.is_alive():
            return
        if self.conn:
            self.conn.close()
        ctx = mp.get_context("spawn")
        parent, child = ctx.Pipe()
        process = ctx.Process(target=_worker, args=(child,), name="AstraInference", daemon=True)
        try:
            process.start()
        except Exception:
            parent.close()
            raise
        finally:
            child.close()
        self.conn, self.process = parent, process
        self.reader = asyncio.create_task(self._read(parent))

    async def _request(self, op, *args):
        key = uuid.uuid4().hex
        queue = asyncio.Queue(maxsize=128)
        async with self.guard:
            await self._open()
            self._cancel_idle()
            self.queues[key] = queue
            pipe = self.conn
        done = False
        try:
            # All writes are serialized by the loop. Only the STT request contains
            # a large buffer, so send it under the same lock from a worker thread.
            async with self.guard:
                if op == "stt":
                    await asyncio.to_thread(pipe.send, (key, op, args))
                else:
                    pipe.send((key, op, args))
            while True:
                kind, value = await asyncio.wait_for(queue.get(), timeout=90)
                if kind == "done":
                    done = True
                    return
                if kind == "error":
                    if value == "MemoryError":
                        raise MemoryError
                    raise RuntimeError(f"Local {op} failed ({value})")
                yield PcmChunk(*value) if kind == "pcm" else value
        finally:
            self.queues.pop(key, None)
            while not queue.empty():
                queue.get_nowait()
            if not done and self.conn is pipe:
                try:
                    async with self.guard:
                        pipe.send((key, "cancel", ()))
                except (OSError, EOFError):
                    pass
            # Only work that used a model extends its lifetime. In particular,
            # cached replies and cloud playback don't keep the worker alive.
            if not self.queues and self.process is not None:
                self._cancel_idle()
                self._idle = asyncio.get_running_loop().call_later(self._idle_seconds, self._expire)

    def synthesize_stream(self, text, emotion, voice):
        return self._request("voice", text, emotion, voice)

    async def transcribe(self, pcm, sample_rate=16000):
        return "".join([s async for s in self._request("stt", pcm, sample_rate)])

    async def warmup(self, voice="auto"):
        async with aclosing(self._request("warm_voice", voice)) as stream:
            async for _ in stream:
                pass

    async def close(self, *, shutdown=False):
        async with self.guard:
            proc, conn, reader = self.process, self.conn, self.reader
            if self.queues and not shutdown:
                return
            self._cancel_idle()
            if proc is None:
                return
            self.process = self.conn = self.reader = None
            if shutdown:
                # The worker owns no persistent state. A Windows pipe write can
                # block if a busy Torch importer cannot read the exit message.
                if proc.is_alive():
                    proc.terminate()
            else:
                try:
                    conn.send(("", "exit", ()))
                except (OSError, EOFError):
                    pass
            await asyncio.to_thread(proc.join, 1.5)
            if proc.is_alive():
                proc.terminate()
                await asyncio.to_thread(proc.join, 2)
            conn.close()
            await asyncio.gather(reader, return_exceptions=True)
            if not proc.is_alive():
                proc.close()
            log.info("Local inference process released")
