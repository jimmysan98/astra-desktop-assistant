"""In-memory PC lifecycle checks. Never construct a Win32 driver."""
import asyncio
import gc
import threading
from types import SimpleNamespace
import weakref

from pathlib import Path
import sys

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from astra_assistant.app.pc_control import PCControl, STOPPED
from astra_assistant.app.pc_vision import Frame


def test_completed_native_call_does_not_retain_last_screenshot():
    async def exercise():
        pc = PCControl()
        frame = await pc._invoke(
            lambda: Frame(Image.new("RGB", (20, 20)), (0, 0, 20, 20), 10, b"jpeg", []))
        reference = weakref.ref(frame)
        del frame
        await asyncio.sleep(0)
        gc.collect()
        assert reference() is None, "the controller kept the completed window capture alive"
        assert pc._native is None or pc._native.done()
    asyncio.run(exercise())


def test_stopped_native_call_retains_barrier_only_until_worker_returns():
    async def exercise():
        pc = PCControl()
        entered = asyncio.Event()
        release = threading.Event()
        captured = []
        loop = asyncio.get_running_loop()

        def worker():
            loop.call_soon_threadsafe(entered.set)
            assert release.wait(3)
            image = Image.new("RGB", (10, 10))
            captured.append(weakref.ref(image))
            return image

        job = asyncio.create_task(pc._invoke(worker))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            job.cancel()
            result = await asyncio.gather(job, return_exceptions=True)
            assert isinstance(result[0], asyncio.CancelledError)
            marker = pc._native
            assert marker is not None and not marker.done()
        finally:
            release.set()
        await asyncio.wait_for(asyncio.shield(marker), 2)
        await asyncio.sleep(0)
        gc.collect()
        assert captured and captured[0]() is None, "cancelled worker retained the original pixels"
    asyncio.run(exercise())


def test_stop_and_worker_error_in_same_tick_drain_both_tasks():
    async def exercise():
        pc = PCControl()
        errors = []
        loop = asyncio.get_running_loop()
        original = loop.get_exception_handler()
        loop.set_exception_handler(lambda _, ctx: errors.append(ctx["message"]))

        async def end_during_stop(*args):
            assert pc.stop()
            raise InterruptedError

        pc._execute = end_during_stop
        services = SimpleNamespace(thread_id="test")
        try:
            for _ in range(5):
                assert await pc.run("окна", services, "test", None) == STOPPED
            await asyncio.sleep(0)
            gc.collect()
            assert errors == []
        finally:
            loop.set_exception_handler(original)

    asyncio.run(exercise())
