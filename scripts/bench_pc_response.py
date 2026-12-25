"""Reproducible PC task latency with generated windows and loopback HTTP only.

No desktop access, input, audio, external provider, user profile or saved key.
The measured interval includes planning, fresh captures and input checks.
The fixture changes the selected surface after each input, including a delayed
repaint. Human approval time is excluded. Results are aggregate timings only.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import defaultdict
from contextlib import contextmanager
import json
from pathlib import Path
import sys
import threading
from time import perf_counter_ns as clock
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.bench_google_pc import TEST_KEY, _safety_audit_hook, _stats_ns
from scripts.bench_deepseek_pc import FakeDeepSeekServer, make_labeled_window
from app import cloud_ai, pc_control, pc_vision
from app.cloud_session import CloudSession


class Desktop:
    # Like SendInput, this driver dispatches before the UI has repainted.
    repaint_timeout = .15

    def __init__(self, source):
        self.source = source
        self.rows = [dict(id=11, app="editor.exe", title="Source"),
                     dict(id=22, app="notes.exe", title="Destination")]
        self.active = 11
        self.guarded = False

    def windows(self, *, only=None):
        return [r for r in self.rows if only in (None, r["id"])]

    @contextmanager
    def watch(self, cancel):
        assert not self.guarded
        self.guarded = True
        try:
            yield
        finally:
            self.guarded = False

    def begin_task(self, ids, cancel):
        assert ids == (11, 22)
        self.focus(ids[0], cancel)

    def focus(self, hwnd, cancel):
        assert hwnd in (11, 22)
        self.active = hwnd
        self.check(hwnd, cancel)

    def foreground(self):
        return self.active

    def check(self, hwnd, cancel):
        assert self.active == hwnd and self.guarded
        if cancel.is_set():
            raise InterruptedError

    def field(self, hwnd):
        return hwnd + 10

    def area(self, hwnd):
        return (0, 0, *self.source.size)

    def switch(self, source, dest, cancel):
        self.check(source, cancel)
        self.focus(dest, cancel)
        self.events.append((clock(), dest, "switch"))

    def capture(self, hwnd, cancel):
        self.check(hwnd, cancel)
        self.captures += 1
        frame = self.source.copy()
        if hwnd == 22:
            frame.paste("blue", (10, 10, 60, 60))
        now = clock()
        for index, (when, target, op) in enumerate(self.events):
            if target == hwnd and op != "switch" and now - when >= self.paint_ns:
                x = 110 + 60 * index
                frame.paste("green", (x, 200, x + 40, 230))
        return frame, self.area(hwnd)

    def perform(self, action, hwnd, area, cancel):
        self.check(hwnd, cancel)
        assert self.area(hwnd) == area
        self.events.append((clock(), hwnd, action["action"]))

    def reset(self, paint_ms):
        self.events, self.captures, self.paint_ns = [], 0, paint_ms * 1_000_000
        self.missed_paints = 0

    def check_paint(self, frame):
        # Count stale proposals even if the scripted server would return OK.
        for index, (_, target, op) in enumerate(self.events):
            if target == self.active and op != "switch":
                x = (130 + 60 * index) * frame.image.width // self.source.width
                y = 215 * frame.image.height // self.source.height
                if frame.image.getpixel((x, y)) != (0, 128, 0):
                    self.missed_paints += 1
                    break


async def measure(args):
    sys.addaudithook(_safety_audit_hook)
    samples = defaultdict(list)
    def record(label, elapsed):
        samples[label].append(elapsed)

    images = [make_labeled_window(w, h) for w, h in [(1920, 1080), (3840, 2160)]]
    for image in images:
        desk = Desktop(image)
        desk.reset(0)
        stop = threading.Event()
        with desk.watch(stop):
            for n in range(args.runs + 1):
                before = clock()
                frame = pc_vision.observe(desk, 11, stop)
                mid = clock()
                pc_vision.recheck(desk, 11, stop, frame, dict(action="click", x=45, y=60))
                end = clock()
                if n:
                    record(f"{image.height}p_observe", mid - before)
                    record(f"{image.height}p_recheck", end - mid)
            if args.ocr:
                for n in range(args.runs + 1):
                    before = clock()
                    frame = await asyncio.to_thread(pc_vision.observe, desk, 11, stop, text_only=True)
                    assert len(frame.words) >= 5
                    record(f"{image.height}p_ocr" + ("" if n else "_first"), clock() - before)

    desk = Desktop(images[0])
    server = FakeDeepSeekServer()
    await server.start()
    pc = pc_control.PCControl()
    pc.driver_factory = lambda: desk
    svc = SimpleNamespace(thread_id="test", profile={"provider": "deepseek", "model": "deepseek-flash"},
                          keys=SimpleNamespace(require=lambda *_: TEST_KEY),
                          cloud=CloudSession(), _command_for=lambda *_: None)
    auto = [dict(action="click", x=120, y=80), dict(action="type", text="План"),
            dict(action="switch", window=2, note="План"), dict(action="click", x=100, y=100),
            dict(action="type", text="План"), dict(action="switch", window=1)]
    propose = pc_vision.propose
    async def check_observation(*params, **kwargs):
        desk.check_paint(params[5])
        return await propose(*params, **kwargs)

    async def run(mode, paint_ms, n):
        desk.reset(paint_ms)
        actions = auto if mode == "auto" else auto[:2]
        server.reset(responses=[json.dumps(a) for a in [*actions, dict(action="done", text="OK")]],
                     keep_alive=True)
        reviews, before_connections = [], server.total_connections
        def emit(kind, **msg):
            if kind != "pc.review":
                return
            reviews.append(clock())
            if mode == "auto":
                assert pc.start_task(msg["token"], [0, 1])
            else:
                assert pc.resolve(msg["token"], 0)
        started = clock()
        text = await pc.run("задача: перенеси заголовок", svc, "test", emit)
        elapsed = clock() - started
        assert text.endswith("OK") and not desk.guarded, text
        assert [op for _, _, op in desk.events] == [a["action"] for a in actions]
        assert len(server.requests) == len(actions) + 1
        assert all(q["auth_ok"] and q["has_image"] for q in server.requests)
        assert server.total_connections - before_connections == 1
        assert len(reviews) == (1 if mode == "auto" else len(actions) + 1)
        if n:
            record(mode + "_total", elapsed)
            record(mode + "_first_input", desk.events[0][0] - started)
            record(mode + "_to_review", reviews[0] - started)
            for event, later in zip(desk.events, desk.events[1:]):
                record(mode + "_after_" + event[2], later[0] - event[0])
        return dict(requests=len(server.requests), captures=desk.captures, missed_paints=desk.missed_paints,
                    bytes=sum(req["body_bytes"] for req in server.requests))

    totals = {}
    try:
        with (patch.dict(cloud_ai._BASE, deepseek=server.base_url),
              patch.object(pc_vision, "propose", check_observation)):
            for mode in ("auto", "guided"):
                missed = 0
                for n in range(args.runs + 1):
                    totals[mode] = await run(mode, args.paint_ms, n)
                    if n:
                        missed += totals[mode]["missed_paints"]
                totals[mode]["missed_paints"] = missed
            for n in range(args.runs + 1):
                desk.reset(0)
                server.reset(mode="hang_pre_ttft")
                def approve(kind, **msg):
                    if kind == "pc.review":
                        assert pc.start_task(msg["token"], [0, 1])
                job = asyncio.create_task(pc.run("задача: перенеси текст", svc, "test", approve))
                await asyncio.wait_for(server.in_hang.wait(), 3)
                before = clock()
                assert pc.stop()
                assert await asyncio.wait_for(job, 2) == pc_control.STOPPED
                if n:
                    record("stop_stalled_http", clock() - before)
                assert not desk.events and not desk.guarded
                assert not await server.wait_zero_connections()
    finally:
        await svc.cloud.aclose()
        await server.stop()
    return dict(paint_ms=args.paint_ms, totals=totals,
                measurements={name: _stats_ns(values) for name, values in samples.items()})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=10)
    parser.add_argument("--paint-ms", type=int, default=20)
    parser.add_argument("--ocr", action="store_true")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.runs < 1 or args.paint_ms < 0:
        parser.error("runs must be positive, paint-ms must be non-negative")
    report = asyncio.run(measure(args))
    print(report["totals"])
    for name, stats in report["measurements"].items():
        print(f"{name:26} p50 {stats['p50_ms']:9.2f} ms  p95 {stats['p95_ms']:9.2f} ms")
    if args.out:
        args.out.write_text(json.dumps(report, indent=2), encoding="utf-8")
