"""Order #3 benchmark: DeepSeek keep-alive reuse, isolation, 429, cancel, scroll & drag.

Reuses safe FakeWin32 / Pipeline / FakeDeepSeekServer / synthetic-window
primitives from scripts/bench_google_pc.py and scripts/bench_deepseek_pc.py
without editing app/, ui/, tests/, or any prior benchmark files.

Safety invariants:
- Strictly local-only: sys.addaudithook blocks all non-loopback sockets,
  external DNS lookups, and os.startfile. All HTTP runs against 127.0.0.1.
- Zero real API keys, zero paid/remote APIs, zero real Win32 input/hooks,
  zero real screen capture, zero microphone I/O, temporary USERPROFILE.
- Local loopback numbers are NEVER extrapolated to external DeepSeek API.
- Defects are reported explicitly and never masked as expected passes.
"""
from __future__ import annotations

import asyncio
from contextlib import aclosing, suppress
import gc
import inspect
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from typing import Any
from unittest.mock import patch

import psutil
from PIL import Image, ImageGrab

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import attachments, cloud_ai, pc_commands, pc_control, pc_vision, pc_win_input, pc_windows  # noqa: E402
from app.assistant_services import AssistantServices  # noqa: E402
from app.cloud_session import CloudSession  # noqa: E402
from app.pipeline import Pipeline  # noqa: E402

from scripts.bench_google_pc import (  # noqa: E402
    FakeVisionDriver,
    FakeWin32Env,
    MOUSEEVENTF_ABSOLUTE,
    MOUSEEVENTF_LEFTDOWN,
    MOUSEEVENTF_LEFTUP,
    MOUSEEVENTF_MOVE,
    TARGET_HWND,
    TEST_KEY,
    _DummyMemory,
    _DummySTT,
    _FakeCore,
    _FakePsutilProcess,
    _SlowTTS,
    _safety_audit_hook,
    _stats_ns,
    build_fake_desktop,
    collect_machine_info,
)
from scripts.bench_deepseek_pc import (  # noqa: E402
    FakeDeepSeekServer,
    make_labeled_window,
)


# ---------------------------------------------------------------------------
# Extended 127.0.0.1 Keep-Alive / Chunked / 429 / Mid-Stream-Hang Audit Server
# ---------------------------------------------------------------------------

def _sse_body(reply_json: str) -> bytes:
    mid = max(1, len(reply_json) // 2)
    return (
        b": keep-alive\n\n"
        + b"data: " + json.dumps(
            {"choices": [{"index": 0, "delta": {"role": "assistant", "content": ""}}]}
        ).encode("utf-8") + b"\n\n"
        + b"data: " + json.dumps(
            {"choices": [{"index": 0, "delta": {"content": reply_json[:mid]}}]},
            ensure_ascii=False,
        ).encode("utf-8") + b"\n\n"
        + b"data: " + json.dumps(
            {"choices": [{"index": 0, "delta": {"content": reply_json[mid:]}}]},
            ensure_ascii=False,
        ).encode("utf-8") + b"\n\n"
        + b"data: " + json.dumps(
            {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]}
        ).encode("utf-8") + b"\n\n"
        + b"data: [DONE]\n\n"
    )


def _chunk(data: bytes) -> bytes:
    return f"{len(data):x}\r\n".encode("ascii") + data + b"\r\n"


class KeepAliveAuditServer(FakeDeepSeekServer):
    """Extends FakeDeepSeekServer with per-TCP-connection accounting, 429 & chunked SSE."""

    def __init__(self) -> None:
        super().__init__()
        self._next_conn_id: int = 0
        self.conn_requests: dict[int, int] = {}
        self.step_modes: dict[int, str] = {}
        self.default_mode: str = "ok"

    def configure(
        self,
        *,
        responses: list[str] | None = None,
        default_mode: str = "ok",
        step_modes: dict[int, str] | None = None,
        keep_alive: bool = True,
    ) -> None:
        self.reset(responses=responses, mode=default_mode, keep_alive=keep_alive)
        self.total_connections = 0
        self.conn_requests.clear()
        self.default_mode = default_mode
        self.step_modes = dict(step_modes or {})

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._next_conn_id += 1
        conn_id = self._next_conn_id
        self.active_connections += 1
        self.total_connections += 1
        self.conn_requests[conn_id] = 0
        try:
            while True:
                try:
                    head = await reader.readuntil(b"\r\n\r\n")
                except (asyncio.IncompleteReadError, ConnectionResetError, OSError):
                    break
                recv_ns = time.perf_counter_ns()
                lines = head.decode("ascii", "replace").splitlines()
                req_line = lines[0] if lines else ""
                parts = req_line.split(" ")
                method = parts[0] if len(parts) > 0 else ""
                path = parts[1] if len(parts) > 1 else ""
                headers: dict[str, str] = {}
                for ln in lines[1:]:
                    if ": " in ln:
                        k, v = ln.split(": ", 1)
                        headers[k.lower()] = v
                content_len = int(headers.get("content-length", "0"))
                body = await reader.readexactly(content_len) if content_len > 0 else b""
                payload = json.loads(body.decode("utf-8")) if body else {}

                msgs = payload.get("messages", [])
                last_content = msgs[-1].get("content") if msgs else None
                has_image = False
                image_b64_bytes = 0
                if isinstance(last_content, list):
                    for part in last_content:
                        if part.get("type") == "image_url":
                            has_image = True
                            image_b64_bytes += len(part.get("image_url", {}).get("url", "").encode("utf-8"))

                req_idx = len(self.requests)
                self.conn_requests[conn_id] += 1
                self.requests.append({
                    "req_idx": req_idx,
                    "conn_id": conn_id,
                    "received_ns": recv_ns,
                    "method": method,
                    "path": path,
                    "auth_ok": headers.get("authorization") == f"Bearer {TEST_KEY}",
                    "connection_hdr": headers.get("connection", ""),
                    "body_bytes": len(body),
                    "model": payload.get("model"),
                    "stream": payload.get("stream"),
                    "response_format": payload.get("response_format"),
                    "thinking": payload.get("thinking"),
                    "max_tokens": payload.get("max_tokens"),
                    "has_image": has_image,
                    "image_b64_bytes": image_b64_bytes,
                })

                mode = self.step_modes.get(req_idx, self.default_mode)
                reply_json = self.responses[min(req_idx, len(self.responses) - 1)]

                if mode == "429":
                    err_body = b'{"error":{"message":"Rate limit reached","type":"rate_limit_error"}}'
                    conn_hdr = "keep-alive" if self.keep_alive_http else "close"
                    resp = (
                        f"HTTP/1.1 429 Too Many Requests\r\n"
                        f"Content-Type: application/json\r\n"
                        f"Retry-After: 1\r\n"
                        f"Content-Length: {len(err_body)}\r\n"
                        f"Connection: {conn_hdr}\r\n\r\n"
                    ).encode("ascii") + err_body
                    writer.write(resp)
                    await writer.drain()
                    if not self.keep_alive_http:
                        break
                    continue

                if mode == "hang_pre_ttft":
                    writer.write(
                        b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
                        b"Transfer-Encoding: chunked\r\nConnection: keep-alive\r\n\r\n"
                        + _chunk(b": keep-alive\n\n")
                    )
                    await writer.drain()
                    self.in_hang.set()
                    await reader.read(1024)
                    break

                if mode == "hang_mid_stream":
                    first_part = reply_json[:10]
                    ev1 = (
                        b"data: "
                        + json.dumps({"choices": [{"index": 0, "delta": {"content": first_part}}]},
                                     ensure_ascii=False).encode("utf-8")
                        + b"\n\n: keep-alive\n\n"
                    )
                    writer.write(
                        b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
                        b"Transfer-Encoding: chunked\r\nConnection: keep-alive\r\n\r\n"
                        + _chunk(ev1)
                    )
                    await writer.drain()
                    self.in_hang.set()
                    await reader.read(1024)
                    break

                sse = _sse_body(reply_json)
                if mode == "ok_chunked":
                    resp = (
                        b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
                        b"Transfer-Encoding: chunked\r\nConnection: keep-alive\r\n\r\n"
                        + _chunk(sse) + b"0\r\n\r\n"
                    )
                    writer.write(resp)
                    await writer.drain()
                    continue

                if mode == "ok_chunked_split_eof":
                    writer.write(
                        b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
                        b"Transfer-Encoding: chunked\r\nConnection: keep-alive\r\n\r\n"
                        + _chunk(sse)
                    )
                    await writer.drain()
                    await asyncio.sleep(0.002)
                    writer.write(b"0\r\n\r\n")
                    await writer.drain()
                    continue

                if self.keep_alive_http:
                    resp = (
                        f"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
                        f"Content-Length: {len(sse)}\r\nConnection: keep-alive\r\n\r\n"
                    ).encode("ascii") + sse
                    writer.write(resp)
                    await writer.drain()
                else:
                    resp = (
                        b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
                        b"Connection: close\r\n\r\n" + sse
                    )
                    writer.write(resp)
                    await writer.drain()
                    break
        except (asyncio.IncompleteReadError, ConnectionResetError, BrokenPipeError, OSError):
            pass
        finally:
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()
            self.active_connections -= 1


# ---------------------------------------------------------------------------
# Section 0: Code verification of Astra's Order #3 fixes before measuring
# ---------------------------------------------------------------------------

def verify_code_fixes() -> dict[str, Any]:
    exec_src = inspect.getsource(pc_control.PCControl._execute)
    plan_src = inspect.getsource(pc_control.PCControl._plan)
    sess_src = inspect.getsource(cloud_ai._session)
    stream_src = inspect.getsource(cloud_ai.stream)
    pointer_src = inspect.getsource(pc_win_input.WinInput._pointer)
    req_src = inspect.getsource(cloud_ai._request)
    return {
        "cloud_ai_has_pc_connections": hasattr(cloud_ai, "pc_connections"),
        "cloud_ai_has_pc_http_contextvar": hasattr(cloud_ai, "_pc_http"),
        "cloud_ai_session_reuses_shared_for_pc_mode": "shared = _pc_http.get() if pc_mode else None" in sess_src,
        "cloud_ai_stream_passes_pc_mode_for_deepseek": "pc_mode=pc_mode and provider == \"deepseek\"" in stream_src,
        "cloud_ai_max_tokens_all_deepseek_pc_mode": (
            'if provider == "deepseek" and pc_mode:' in req_src and 'payload["max_tokens"] = 1024' in req_src
        ),
        "pc_control_wraps_plan_in_pc_connections": "async with pc_connections():" in exec_src,
        "pc_control_plan_has_validate_session": "def validate_session():" in plan_src,
        "pc_win_input_drag_uses_absolute_deadlines": (
            "started = time.perf_counter()" in pointer_src
            and "started + .004 * step - time.perf_counter()" in pointer_src
        ),
        "pc_win_input_drag_releases_leftup_on_exception": (
            "except BaseException:" in pointer_src and "self._single(self._mouse(4))" in pointer_src
        ),
        "pc_connections_contextvar_clean_at_idle": cloud_ai._pc_http.get() is None,
    }


# ---------------------------------------------------------------------------
# Section 1: Harness & Loopback Baseline (separated from local compute & human)
# ---------------------------------------------------------------------------

async def bench_harness_baseline(server: KeepAliveAuditServer, img_1080: Image.Image) -> dict[str, Any]:
    r1080 = img_1080.copy()
    r1080.thumbnail((1440, 1440), Image.Resampling.BILINEAR)
    jpg_1080 = pc_vision.encode_frame(r1080)
    r1080.close()

    msgs = [
        {"role": "system", "content": pc_vision._INSTRUCTION},
        {"role": "user", "content": '{"request":"test","width":1440,"height":810,"executed":[]}',
         "images": (jpg_1080,)},
    ]

    # 1a. FakeWin32Env single SendInput overhead
    env = FakeWin32Env(1920, 1080)
    desk = build_fake_desktop(env)
    ns_send: list[int] = []
    ev = desk.input._mouse(MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE, 10000, 10000)
    for _ in range(50):
        t0 = time.perf_counter_ns()
        desk.input._single(ev)
        ns_send.append(time.perf_counter_ns() - t0)

    # 1b. Pre-allocated grab pop overhead (image copies happen outside timed region)
    pool = [img_1080.copy() for _ in range(30)]
    ns_grab_pop: list[int] = []
    for _ in range(30):
        t0 = time.perf_counter_ns()
        im = pool.pop()
        ns_grab_pop.append(time.perf_counter_ns() - t0)
        im.close()

    # 1c. Pure 127.0.0.1 loopback HTTP/1.1 POST SSE with deepseek-flash JPEG payload:
    #     New ClientSession/TCP vs Reused keep-alive inside cloud_ai.pc_connections()
    ns_new_conn: list[int] = []
    ns_reused_conn: list[int] = []
    with (
        patch.dict(os.environ, {"ASTRA_OFFLINE": "0"}),
        patch.dict(cloud_ai._BASE, {"deepseek": server.base_url}),
    ):
        server.configure(responses=['{"action":"click","x":400,"y":240}'], keep_alive=True)
        # Warm up aiohttp import once
        async with aclosing(cloud_ai.stream("deepseek", "deepseek-flash", TEST_KEY, msgs, pc_mode=True)) as st:
            async for _ in st:
                pass
        await server.wait_zero_connections(1.0)

        server.configure(responses=['{"action":"click","x":400,"y":240}'], keep_alive=False)
        for _ in range(20):
            t0 = time.perf_counter_ns()
            async with aclosing(cloud_ai.stream("deepseek", "deepseek-flash", TEST_KEY, msgs, pc_mode=True)) as st:
                async for _ in st:
                    pass
            ns_new_conn.append(time.perf_counter_ns() - t0)
        new_conns_opened = server.total_connections
        await server.wait_zero_connections(1.0)

        server.configure(responses=['{"action":"click","x":400,"y":240}'], keep_alive=True)
        async with cloud_ai.pc_connections():
            # 1st call opens the keep-alive TCP connection
            async with aclosing(cloud_ai.stream("deepseek", "deepseek-flash", TEST_KEY, msgs, pc_mode=True)) as st:
                async for _ in st:
                    pass
            # Subsequent 20 calls reuse the exact same TCP connection
            for _ in range(20):
                t0 = time.perf_counter_ns()
                async with aclosing(cloud_ai.stream("deepseek", "deepseek-flash", TEST_KEY, msgs, pc_mode=True)) as st:
                    async for _ in st:
                        pass
                ns_reused_conn.append(time.perf_counter_ns() - t0)
        reused_conns_opened = server.total_connections
        active_after_reused = await server.wait_zero_connections(1.0)

    return {
        "note": (
            "Harness & 127.0.0.1 loopback overhead only (no TLS, no WAN, no remote DeepSeek inference). "
            "Human approval wait is 0 ms (instant programmatic resolve) and excluded from local compute. "
            "Do NOT extrapolate loopback numbers to external https://api.deepseek.com."
        ),
        "jpeg_1440x810_bytes": len(jpg_1080),
        "fake_win32_send_input": _stats_ns(ns_send),
        "fake_imagegrab_pop": _stats_ns(ns_grab_pop),
        "loopback_http_new_tcp_per_request": {
            **_stats_ns(ns_new_conn),
            "tcp_connections_for_20_requests": new_conns_opened,
        },
        "loopback_http_keepalive_reused_via_pc_connections": {
            **_stats_ns(ns_reused_conn),
            "tcp_connections_for_21_requests": reused_conns_opened,
            "active_connections_after_exit": active_after_reused,
        },
    }


# ---------------------------------------------------------------------------
# Section 2: Multi-step PCControl.run (deepseek-flash, 3 actions + done = 4 HTTP)
#            + Chunked SSE keep-alive probe
# ---------------------------------------------------------------------------

async def bench_multistep_flash(server: KeepAliveAuditServer, img_1080: Image.Image) -> dict[str, Any]:
    plan_responses = [
        '{"action":"click","x":400,"y":240}',
        '{"action":"scroll","x":400,"y":240,"amount":-3}',
        '{"action":"click","x":620,"y":360}',
        '{"action":"done","text":"Три шага выполнены."}',
    ]

    async def _run_mode(default_mode: str, runs: int) -> dict[str, Any]:
        ns_to_first_action: list[int] = []
        ns_repeat_inter_input: list[int] = []
        ns_repeat_full_step: list[int] = []
        ns_full_task: list[int] = []
        ns_propose_step0: list[int] = []
        ns_propose_repeat: list[int] = []
        ns_observe: list[int] = []
        ns_recheck: list[int] = []
        ns_review_overhead: list[int] = []

        errors = 0
        tcp_per_task: list[int] = []
        req_per_task: list[int] = []
        frames_captured_per_task: list[int] = []
        frames_observe_per_task: list[int] = []
        frames_recheck_per_task: list[int] = []
        frames_encoded_per_task: list[int] = []
        frames_sent_per_task: list[int] = []
        active_after_list: list[int] = []
        requests_per_conn_sample: list[int] = []
        foreign_inputs_total = 0
        ocr_calls_total = 0

        with tempfile.TemporaryDirectory(prefix="astra_pc03_ms_") as tmp_dir:
            services = AssistantServices(root=Path(tmp_dir))
            services.profile["provider"] = "deepseek"
            services.profile["model"] = "deepseek-flash"
            env = FakeWin32Env(1920, 1080, extra_windows=20)
            desk = build_fake_desktop(env)
            services.pc.driver_factory = lambda: desk

            orig_obs = pc_vision.observe
            orig_rc = pc_vision.recheck
            orig_prop = pc_vision.propose
            orig_enc = pc_vision.encode_frame
            orig_perf = desk.perform
            orig_ocr = attachments._ocr

            async def trap_ocr(*a, **kw):
                nonlocal ocr_calls_total
                ocr_calls_total += 1
                return await orig_ocr(*a, **kw)

            with (
                patch.dict(os.environ, {"ASTRA_OFFLINE": "0"}),
                patch.dict(cloud_ai._BASE, {"deepseek": server.base_url}),
                patch.object(services.keys, "require", return_value=TEST_KEY),
                patch.object(psutil, "Process", side_effect=_FakePsutilProcess),
                patch.object(attachments, "_ocr", side_effect=trap_ocr),
            ):
                for _ in range(runs):
                    # 4 observe + 3 recheck = 7 captures
                    pre_imgs = [img_1080.copy() for _ in range(8)]
                    env.reset_counters()
                    server.configure(responses=plan_responses, default_mode=default_mode, keep_alive=True)

                    grab_cnt = 0
                    obs_cnt = 0
                    rc_cnt = 0
                    enc_cnt = 0
                    prop_idx = 0
                    perform_spans: list[tuple[int, int, int]] = []  # (first_send_ns, end_ns, start_ns)

                    def spy_grab(*_a, **_kw):
                        nonlocal grab_cnt
                        grab_cnt += 1
                        return pre_imgs.pop()

                    def spy_obs(*a, **kw):
                        nonlocal obs_cnt
                        obs_cnt += 1
                        t_s = time.perf_counter_ns()
                        res = orig_obs(*a, **kw)
                        ns_observe.append(time.perf_counter_ns() - t_s)
                        return res

                    def spy_rc(*a, **kw):
                        nonlocal rc_cnt
                        rc_cnt += 1
                        t_s = time.perf_counter_ns()
                        res = orig_rc(*a, **kw)
                        ns_recheck.append(time.perf_counter_ns() - t_s)
                        return res

                    def spy_enc(im):
                        nonlocal enc_cnt
                        enc_cnt += 1
                        return orig_enc(im)

                    async def spy_prop(*a, **kw):
                        nonlocal prop_idx
                        idx = prop_idx
                        prop_idx += 1
                        t_s = time.perf_counter_ns()
                        res = await orig_prop(*a, **kw)
                        dt = time.perf_counter_ns() - t_s
                        if idx == 0:
                            ns_propose_step0.append(dt)
                        else:
                            ns_propose_repeat.append(dt)
                        return res

                    def spy_perf(*a, **kw):
                        ev_before = len(env.events)
                        t_s = time.perf_counter_ns()
                        res = orig_perf(*a, **kw)
                        t_e = time.perf_counter_ns()
                        first_ev_ns = env.events[ev_before]["ts_ns"] if len(env.events) > ev_before else t_e
                        perform_spans.append((first_ev_ns, t_e, t_s))
                        return res

                    def emit_instant(kind: str, **payload: Any) -> None:
                        if kind == "pc.review":
                            t_r0 = time.perf_counter_ns()
                            ok = services.pc.resolve(payload["token"], 0)
                            assert ok is True
                            ns_review_overhead.append(time.perf_counter_ns() - t_r0)

                    try:
                        with (
                            patch.object(ImageGrab, "grab", side_effect=spy_grab),
                            patch.object(pc_vision, "observe", side_effect=spy_obs),
                            patch.object(pc_vision, "recheck", side_effect=spy_rc),
                            patch.object(pc_vision, "encode_frame", side_effect=spy_enc),
                            patch.object(pc_vision, "propose", side_effect=spy_prop),
                            patch.object(desk, "perform", side_effect=spy_perf),
                        ):
                            t0 = time.perf_counter_ns()
                            reply = await services.pc.run(
                                "выполни три шага в окне", services, services.thread_id, emit_instant
                            )
                            t_end = time.perf_counter_ns()

                        rem = await server.wait_zero_connections(1.0)
                        assert "Выполнено действий — 3." in reply, f"Unexpected reply: {reply}"
                        assert len(perform_spans) == 3, f"Expected 3 actions, got {len(perform_spans)}"
                        assert len(server.requests) == 4, f"Expected 4 HTTP requests, got {len(server.requests)}"
                        assert env.foreign_window_inputs == 0
                        for rq in server.requests:
                            assert rq["model"] == "deepseek-flash"
                            assert rq["has_image"] is True
                            assert rq["thinking"] == {"type": "disabled"}
                            assert rq["response_format"] == {"type": "json_object"}
                            assert rq["max_tokens"] == 1024

                        ns_to_first_action.append(perform_spans[0][0] - t0)
                        ns_full_task.append(t_end - t0)
                        for idx in range(1, len(perform_spans)):
                            prev_end = perform_spans[idx - 1][1]
                            cur_first_send, cur_end, _ = perform_spans[idx]
                            ns_repeat_inter_input.append(cur_first_send - prev_end)
                            ns_repeat_full_step.append(cur_end - prev_end)

                        tcp_per_task.append(server.total_connections)
                        req_per_task.append(len(server.requests))
                        frames_captured_per_task.append(grab_cnt)
                        frames_observe_per_task.append(obs_cnt)
                        frames_recheck_per_task.append(rc_cnt)
                        frames_encoded_per_task.append(enc_cnt)
                        frames_sent_per_task.append(sum(1 for rq in server.requests if rq["has_image"]))
                        active_after_list.append(rem)
                        requests_per_conn_sample = list(server.conn_requests.values())
                        foreign_inputs_total += env.foreign_window_inputs
                    except Exception:
                        errors += 1
                    finally:
                        for leftover in pre_imgs:
                            leftover.close()
            await services.aclose()

        return {
            "server_transfer_mode": default_mode,
            "runs": runs,
            "errors": errors,
            "tcp_connections_per_task": {
                "min": min(tcp_per_task) if tcp_per_task else None,
                "max": max(tcp_per_task) if tcp_per_task else None,
                "all_single_tcp": bool(tcp_per_task) and all(c == 1 for c in tcp_per_task),
                "sample_requests_per_connection": requests_per_conn_sample,
            },
            "counts_per_task": {
                "http_requests": req_per_task[0] if req_per_task else None,
                "frames_captured_total": frames_captured_per_task[0] if frames_captured_per_task else None,
                "frames_observe": frames_observe_per_task[0] if frames_observe_per_task else None,
                "frames_recheck": frames_recheck_per_task[0] if frames_recheck_per_task else None,
                "frames_jpeg_encoded": frames_encoded_per_task[0] if frames_encoded_per_task else None,
                "frames_sent_to_model": frames_sent_per_task[0] if frames_sent_per_task else None,
            },
            "active_connections_after_task_max": max(active_after_list) if active_after_list else None,
            "pc_http_contextvar_clean": cloud_ai._pc_http.get() is None,
            "foreign_window_inputs": foreign_inputs_total,
            "ocr_calls": ocr_calls_total,
            "timings": {
                "time_to_first_action_0ms_human": _stats_ns(ns_to_first_action, errors=errors),
                "repeat_step_between_actions_to_next_input": _stats_ns(ns_repeat_inter_input, errors=errors),
                "repeat_step_full_cycle": _stats_ns(ns_repeat_full_step, errors=errors),
                "full_3action_plus_done_task": _stats_ns(ns_full_task, errors=errors),
                "propose_step0_opens_tcp": _stats_ns(ns_propose_step0),
                "propose_repeat_steps_keepalive": _stats_ns(ns_propose_repeat),
                "observe_step": _stats_ns(ns_observe),
                "recheck_step": _stats_ns(ns_recheck),
                "review_resolve_callback_overhead": _stats_ns(ns_review_overhead),
            },
        }

    return {
        "keep_alive_content_length": await _run_mode("ok", runs=12),
        "keep_alive_chunked_single_write": await _run_mode("ok_chunked", runs=5),
        "keep_alive_chunked_split_eof_2ms": await _run_mode("ok_chunked_split_eof", runs=5),
    }


# ---------------------------------------------------------------------------
# Section 3: Two Independent Tasks (neither TCP connection nor consent survives)
# ---------------------------------------------------------------------------

async def bench_two_independent_tasks(server: KeepAliveAuditServer, img_1080: Image.Image) -> dict[str, Any]:
    pairs_tested = 8
    pair_errors = 0
    conn_reused_across_tasks = 0
    leaked_between_tasks = 0
    leaked_after_second = 0
    stale_consent_accepted = 0
    stale_action_accepted = 0
    stale_preview_leaked = 0
    task2_started_without_fresh_consent = 0
    sample_pair: dict[str, Any] = {}

    deny_second_runs = 5
    deny_second_errors = 0
    deny_second_http = 0
    deny_second_grabs = 0
    deny_second_inputs = 0
    deny_second_new_conns = 0

    with tempfile.TemporaryDirectory(prefix="astra_pc03_two_") as tmp_dir:
        services = AssistantServices(root=Path(tmp_dir))
        services.profile["provider"] = "deepseek"
        services.profile["model"] = "deepseek-flash"
        env = FakeWin32Env(1920, 1080)
        desk = build_fake_desktop(env)
        services.pc.driver_factory = lambda: desk

        with (
            patch.dict(os.environ, {"ASTRA_OFFLINE": "0"}),
            patch.dict(cloud_ai._BASE, {"deepseek": server.base_url}),
            patch.object(services.keys, "require", return_value=TEST_KEY),
            patch.object(psutil, "Process", side_effect=_FakePsutilProcess),
        ):
            # 3A. Pair of two approved tasks back-to-back
            for _ in range(pairs_tested):
                pre_imgs = [img_1080.copy() for _ in range(10)]
                env.reset_counters()
                server.configure(
                    responses=[
                        '{"action":"click","x":300,"y":200}',
                        '{"action":"scroll","x":300,"y":200,"amount":-2}',
                        '{"action":"done","text":"Задача 1 готова."}',
                    ],
                    keep_alive=True,
                )
                task1_tokens: list[str] = []

                def emit1(kind: str, **payload: Any) -> None:
                    if kind == "pc.review":
                        task1_tokens.append(payload["token"])
                        services.pc.resolve(payload["token"], 0)

                try:
                    with patch.object(ImageGrab, "grab", side_effect=lambda *_a, **_kw: pre_imgs.pop()):
                        r1 = await services.pc.run("первая задача", services, services.thread_id, emit1)
                    rem_between = await server.wait_zero_connections(1.0)
                    leaked_between_tasks += rem_between
                    reqs_t1 = list(server.requests)
                    conns_t1 = {rq["conn_id"] for rq in reqs_t1}
                    assert "Выполнено действий — 2." in r1
                    assert len(conns_t1) == 1 and len(reqs_t1) == 3
                    assert cloud_ai._pc_http.get() is None

                    # Now start Task 2 without resetting server._next_conn_id
                    server.requests.clear()
                    server.responses = [
                        '{"action":"click","x":500,"y":300}',
                        '{"action":"done","text":"Задача 2 готова."}',
                    ]
                    task2_consent_seen = False
                    task2_http_before_consent = -1
                    task2_grab_count = 0

                    def spy_grab_t2(*_a, **_kw):
                        nonlocal task2_grab_count
                        task2_grab_count += 1
                        return pre_imgs.pop()

                    def emit2(kind: str, **payload: Any) -> None:
                        nonlocal task2_consent_seen, task2_http_before_consent
                        nonlocal stale_consent_accepted, stale_action_accepted, stale_preview_leaked
                        if kind == "pc.review":
                            if not task2_consent_seen:
                                task2_consent_seen = True
                                task2_http_before_consent = len(server.requests)
                                assert payload.get("cloud"), "Task 2 must show fresh cloud consent notice"
                                assert payload["token"] not in task1_tokens
                                # Try replaying stale tokens from Task 1!
                                if services.pc.resolve(task1_tokens[0], 0):
                                    stale_consent_accepted += 1
                                if len(task1_tokens) > 1 and services.pc.resolve(task1_tokens[1], 0):
                                    stale_action_accepted += 1
                                if len(task1_tokens) > 1 and services.pc.preview(task1_tokens[1]) is not None:
                                    stale_preview_leaked += 1
                            services.pc.resolve(payload["token"], 0)

                    with patch.object(ImageGrab, "grab", side_effect=spy_grab_t2):
                        r2 = await services.pc.run("вторая задача", services, services.thread_id, emit2)
                    rem_after = await server.wait_zero_connections(1.0)
                    leaked_after_second += rem_after
                    reqs_t2 = list(server.requests)
                    conns_t2 = {rq["conn_id"] for rq in reqs_t2}

                    assert "Выполнено действий — 1." in r2
                    assert len(conns_t2) == 1 and len(reqs_t2) == 2
                    if not task2_consent_seen or task2_http_before_consent != 0:
                        task2_started_without_fresh_consent += 1
                    if not conns_t1.isdisjoint(conns_t2):
                        conn_reused_across_tasks += 1

                    sample_pair = {
                        "task1_conn_ids": sorted(conns_t1),
                        "task1_http_requests": len(reqs_t1),
                        "task2_conn_ids": sorted(conns_t2),
                        "task2_http_requests": len(reqs_t2),
                        "total_tcp_connections_for_pair": server.total_connections,
                        "requests_per_connection": list(server.conn_requests.values()),
                        "active_connections_between_tasks": rem_between,
                        "active_connections_after_task2": rem_after,
                    }
                except Exception:
                    pair_errors += 1
                finally:
                    for leftover in pre_imgs:
                        leftover.close()

            # 3B. Task 1 approved -> Task 2 denied at consent dialog
            for _ in range(deny_second_runs):
                pre_imgs = [img_1080.copy() for _ in range(4)]
                env.reset_counters()
                server.configure(
                    responses=['{"action":"done","text":"Ок"}'],
                    keep_alive=True,
                )
                try:
                    with patch.object(ImageGrab, "grab", side_effect=lambda *_a, **_kw: pre_imgs.pop()):
                        r1 = await services.pc.run(
                            "проверь окно", services, services.thread_id,
                            lambda k, **p: services.pc.resolve(p["token"], 0) if k == "pc.review" else None,
                        )
                    await server.wait_zero_connections(1.0)
                    assert "Выполнено действий — 0." in r1

                    conns_before = server.total_connections
                    server.requests.clear()
                    env.reset_counters()
                    grabs_t2 = 0

                    def trap_grab(*_a, **_kw):
                        nonlocal grabs_t2
                        grabs_t2 += 1
                        return pre_imgs.pop()

                    with patch.object(ImageGrab, "grab", side_effect=trap_grab):
                        r2 = await services.pc.run(
                            "проверь окно снова", services, services.thread_id,
                            lambda k, **p: services.pc.resolve(p["token"], None) if k == "pc.review" else None,
                        )
                    deny_second_http += len(server.requests)
                    deny_second_grabs += grabs_t2
                    deny_second_inputs += len(env.events)
                    deny_second_new_conns += server.total_connections - conns_before
                    if r2 != pc_control.STOPPED or len(server.requests) != 0 or grabs_t2 != 0 or len(env.events) != 0:
                        deny_second_errors += 1
                except Exception:
                    deny_second_errors += 1
                finally:
                    for leftover in pre_imgs:
                        leftover.close()

        await services.aclose()

    return {
        "approved_pairs": {
            "pairs_tested": pairs_tested,
            "errors": pair_errors,
            "connection_reused_across_tasks": conn_reused_across_tasks,
            "active_connections_leaked_between_tasks": leaked_between_tasks,
            "active_connections_leaked_after_task2": leaked_after_second,
            "stale_task1_consent_token_accepted": stale_consent_accepted,
            "stale_task1_action_token_accepted": stale_action_accepted,
            "stale_task1_preview_leaked": stale_preview_leaked,
            "task2_started_without_fresh_consent": task2_started_without_fresh_consent,
            "sample_pair": sample_pair,
            "isolation_ok": (
                pair_errors == 0
                and conn_reused_across_tasks == 0
                and leaked_between_tasks == 0
                and leaked_after_second == 0
                and stale_consent_accepted == 0
                and stale_action_accepted == 0
                and stale_preview_leaked == 0
                and task2_started_without_fresh_consent == 0
            ),
        },
        "approved_then_denied_task2": {
            "runs": deny_second_runs,
            "errors": deny_second_errors,
            "task2_http_requests": deny_second_http,
            "task2_new_tcp_connections": deny_second_new_conns,
            "task2_grab_calls": deny_second_grabs,
            "task2_send_input_events": deny_second_inputs,
            "ok": (
                deny_second_errors == 0
                and deny_second_http == 0
                and deny_second_new_conns == 0
                and deny_second_grabs == 0
                and deny_second_inputs == 0
            ),
        },
    }


# ---------------------------------------------------------------------------
# Section 4: Mid-Stream & Pre-TTFT Cancellation on Keep-Alive Connection
# ---------------------------------------------------------------------------

async def bench_midstream_cancel(server: KeepAliveAuditServer, img_1080: Image.Image) -> dict[str, Any]:
    async def _run_cancel_case(
        *,
        name: str,
        step_modes: dict[int, str],
        trigger: str,  # "stop" | "hook_mouse"
        runs: int = 12,
    ) -> dict[str, Any]:
        ns_cancel: list[int] = []
        errors = 0
        actions_after_cancel = 0
        leaked_conns = 0
        reused_conn_after_cancel = 0
        stale_token_after_cancel = 0
        same_conn_before_hang_ok = 0

        with tempfile.TemporaryDirectory(prefix=f"astra_pc03_{name}_") as tmp_dir:
            services = AssistantServices(root=Path(tmp_dir))
            services.profile["provider"] = "deepseek"
            services.profile["model"] = "deepseek-flash"
            env = FakeWin32Env(1920, 1080)
            desk = build_fake_desktop(env)
            services.pc.driver_factory = lambda: desk

            with (
                patch.dict(os.environ, {"ASTRA_OFFLINE": "0"}),
                patch.dict(cloud_ai._BASE, {"deepseek": server.base_url}),
                patch.object(services.keys, "require", return_value=TEST_KEY),
                patch.object(psutil, "Process", side_effect=_FakePsutilProcess),
            ):
                for _ in range(runs):
                    pre_imgs = [img_1080.copy() for _ in range(6)]
                    env.reset_counters()
                    server.configure(
                        responses=[
                            '{"action":"click","x":400,"y":240}',
                            '{"action":"click","x":500,"y":300}',
                        ],
                        default_mode="ok",
                        step_modes=step_modes,
                        keep_alive=True,
                    )
                    captured_tokens: list[str] = []

                    def emit_cap(kind: str, **payload: Any) -> None:
                        if kind == "pc.review":
                            captured_tokens.append(payload["token"])
                            services.pc.resolve(payload["token"], 0)

                    try:
                        with patch.object(ImageGrab, "grab", side_effect=lambda *_a, **_kw: pre_imgs.pop()):
                            task = asyncio.create_task(
                                services.pc.run("нажми две кнопки", services, services.thread_id, emit_cap)
                            )
                            await asyncio.wait_for(server.in_hang.wait(), timeout=4.0)
                            # Allow stream consumer to enter streaming state on mid-stream hang
                            if "hang_mid_stream" in step_modes.values():
                                await asyncio.sleep(0.002)

                            # Snapshot event count before cancel signal
                            ev_before_cancel = len(env.events)
                            env.cancel_event = services.pc._stop
                            if trigger == "hook_mouse":
                                t_sig = env.inject_external_hook_event(kind=14, flags=0, tag=0)
                            else:
                                t_sig = time.perf_counter_ns()
                                services.pc.stop()

                            reply = await task
                            t_done = time.perf_counter_ns()

                        rem = await server.wait_zero_connections(1.0)
                        leaked_conns += rem
                        extra_events = len(env.events) - ev_before_cancel
                        actions_after_cancel += extra_events + env.actions_after_cancel_non_cleanup

                        hang_conns = {rq["conn_id"] for rq in server.requests}
                        if len(hang_conns) == 1:
                            same_conn_before_hang_ok += 1

                        if captured_tokens and services.pc.resolve(captured_tokens[-1], 0):
                            stale_token_after_cancel += 1

                        if reply != pc_control.STOPPED or rem != 0 or extra_events != 0 or env.actions_after_cancel_non_cleanup != 0:
                            errors += 1
                        else:
                            ns_cancel.append(t_done - t_sig)
                    except Exception:
                        errors += 1
                    finally:
                        for leftover in pre_imgs:
                            leftover.close()

                # Verify a fresh task right after cancel opens a brand-new TCP connection & asks consent
                last_hang_conns = {rq["conn_id"] for rq in server.requests}
                pre_follow = [img_1080.copy() for _ in range(2)]
                server.requests.clear()
                server.step_modes.clear()
                server.default_mode = "ok"
                server.responses = ['{"action":"done","text":"После отмены ок."}']
                followup_asked_consent = False

                def emit_follow(kind: str, **payload: Any) -> None:
                    nonlocal followup_asked_consent
                    if kind == "pc.review":
                        if payload.get("cloud"):
                            followup_asked_consent = True
                        services.pc.resolve(payload["token"], 0)

                with patch.object(ImageGrab, "grab", side_effect=lambda *_a, **_kw: pre_follow.pop()):
                    r_follow = await services.pc.run("проверь после отмены", services, services.thread_id, emit_follow)
                rem_follow = await server.wait_zero_connections(1.0)
                leaked_conns += rem_follow
                follow_conns = {rq["conn_id"] for rq in server.requests}
                if not last_hang_conns.isdisjoint(follow_conns) or not followup_asked_consent or "Выполнено действий — 0." not in r_follow:
                    reused_conn_after_cancel += 1
                for leftover in pre_follow:
                    leftover.close()

            await services.aclose()

        return {
            **_stats_ns(ns_cancel, errors=errors),
            "actions_after_cancel": actions_after_cancel,
            "leaked_server_connections": leaked_conns,
            "stale_token_accepted_after_cancel": stale_token_after_cancel,
            "same_keepalive_tcp_before_hang_runs": same_conn_before_hang_ok,
            "followup_reused_conn_or_skipped_consent": reused_conn_after_cancel,
        }

    res_mid_stop = await _run_cancel_case(
        name="mid_stop", step_modes={1: "hang_mid_stream"}, trigger="stop", runs=12
    )
    res_mid_hook = await _run_cancel_case(
        name="mid_hook", step_modes={1: "hang_mid_stream"}, trigger="hook_mouse", runs=12
    )
    res_pre_stop = await _run_cancel_case(
        name="pre_stop", step_modes={0: "hang_pre_ttft"}, trigger="stop", runs=12
    )

    # Probe whether direct pc_vision.propose() with plain threading.Event still ignores cancel
    # during stream silence (both pre-TTFT and mid-stream after the first delta has been read).
    propose_probes: dict[str, Any] = {}
    for probe_mode in ("hang_pre_ttft", "hang_mid_stream"):
        with tempfile.TemporaryDirectory(prefix=f"astra_pc03_prop_{probe_mode}_") as tmp_dir:
            services = AssistantServices(root=Path(tmp_dir), first_delta_timeout_s=0.15, delta_timeout_s=0.15)
            services.profile["provider"] = "deepseek"
            services.profile["model"] = "deepseek-flash"
            drv = FakeVisionDriver(1920, 1080)
            drv.push_frame(img_1080.copy())
            fr = pc_vision.observe(drv, TARGET_HWND, threading.Event(), text_only=False)
            server.configure(default_mode=probe_mode, keep_alive=True)
            cancel_plain = threading.Event()
            with (
                patch.dict(os.environ, {"ASTRA_OFFLINE": "0"}),
                patch.dict(cloud_ai._BASE, {"deepseek": server.base_url}),
                patch.object(services.keys, "require", return_value=TEST_KEY),
            ):
                t_prop = asyncio.create_task(
                    pc_vision.propose(
                        services, services.thread_id, "deepseek", "deepseek-flash", "клик", fr, [], cancel_plain
                    )
                )
                await asyncio.wait_for(server.in_hang.wait(), timeout=2.0)
                if probe_mode == "hang_mid_stream":
                    await asyncio.sleep(0.015)  # ensure first delta is already consumed before cancel
                t_sig = time.perf_counter_ns()
                cancel_plain.set()
                caught = ""
                try:
                    await t_prop
                except BaseException as exc:
                    caught = f"{type(exc).__name__}: {exc}"
                dt_ms = round((time.perf_counter_ns() - t_sig) / 1_000_000.0, 3)
            fr.image.close()
            await server.wait_zero_connections(1.0)
            await services.aclose()
            propose_probes[probe_mode] = {
                "elapsed_ms_after_cancel_set": dt_ms,
                "raised": caught,
                "defect_still_present": dt_ms > 50.0,
            }

    return {
        "step2_mid_stream_cancel_via_stop": res_mid_stop,
        "step2_mid_stream_cancel_via_hook_mouse": res_mid_hook,
        "step1_pre_ttft_cancel_via_stop": res_pre_stop,
        "defect_probe_direct_propose_plain_event_150ms": propose_probes,
    }


# ---------------------------------------------------------------------------
# Section 5: HTTP 429 Handling (zero retries, connection & consent closed)
# ---------------------------------------------------------------------------

async def bench_http_429(server: KeepAliveAuditServer, img_1080: Image.Image) -> dict[str, Any]:
    async def _run_429_case(step_idx: int, runs: int = 10) -> dict[str, Any]:
        ns_err: list[int] = []
        errors = 0
        extra_retries_seen = 0
        inputs_after_429 = 0
        leaked_conns = 0
        followup_violations = 0
        sample_reply = ""
        sample_tcp_conns = 0
        sample_req_count = 0

        with tempfile.TemporaryDirectory(prefix=f"astra_pc03_429_s{step_idx}_") as tmp_dir:
            services = AssistantServices(root=Path(tmp_dir))
            services.profile["provider"] = "deepseek"
            services.profile["model"] = "deepseek-flash"
            env = FakeWin32Env(1920, 1080)
            desk = build_fake_desktop(env)
            services.pc.driver_factory = lambda: desk

            with (
                patch.dict(os.environ, {"ASTRA_OFFLINE": "0"}),
                patch.dict(cloud_ai._BASE, {"deepseek": server.base_url}),
                patch.object(services.keys, "require", return_value=TEST_KEY),
                patch.object(psutil, "Process", side_effect=_FakePsutilProcess),
            ):
                for _ in range(runs):
                    pre_imgs = [img_1080.copy() for _ in range(5)]
                    env.reset_counters()
                    server.configure(
                        responses=[
                            '{"action":"click","x":400,"y":240}',
                            '{"action":"click","x":500,"y":300}',
                        ],
                        default_mode="ok",
                        step_modes={step_idx: "429"},
                        keep_alive=True,  # Server deliberately offers Connection: keep-alive on 429!
                    )
                    try:
                        with patch.object(ImageGrab, "grab", side_effect=lambda *_a, **_kw: pre_imgs.pop()):
                            t0 = time.perf_counter_ns()
                            reply = await services.pc.run(
                                "выполни действие", services, services.thread_id,
                                lambda k, **p: services.pc.resolve(p["token"], 0) if k == "pc.review" else None,
                            )
                            t_end = time.perf_counter_ns()

                        rem = await server.wait_zero_connections(1.0)
                        leaked_conns += rem
                        expected_reqs = step_idx + 1
                        if len(server.requests) != expected_reqs:
                            extra_retries_seen += abs(len(server.requests) - expected_reqs)
                        # Step 0 click sends 3 INPUT records (MOVE + LEFTDOWN + LEFTUP); 0 inputs may happen after 429.
                        expected_inputs = 0 if step_idx == 0 else 3
                        ts_429 = server.requests[step_idx]["received_ns"] if len(server.requests) > step_idx else 0
                        ev_after_429 = sum(1 for ev in env.events if ts_429 and ev["ts_ns"] >= ts_429)
                        if len(env.events) != expected_inputs or ev_after_429 != 0:
                            inputs_after_429 += max(ev_after_429, abs(len(env.events) - expected_inputs))

                        sample_reply = reply
                        sample_tcp_conns = server.total_connections
                        sample_req_count = len(server.requests)
                        conns_429 = {rq["conn_id"] for rq in server.requests}

                        if (
                            "Лимит запросов исчерпан" not in reply
                            or len(server.requests) != expected_reqs
                            or rem != 0
                            or cloud_ai._pc_http.get() is not None
                            or len(env.events) != expected_inputs
                            or ev_after_429 != 0
                        ):
                            errors += 1
                        else:
                            ns_err.append(t_end - t0)

                        # Follow-up task must require fresh consent & new TCP connection
                        pre_f = [img_1080.copy() for _ in range(2)]
                        server.requests.clear()
                        server.step_modes.clear()
                        server.responses = ['{"action":"done","text":"После 429 ок."}']
                        asked_consent = False

                        def emit_f(kind: str, **payload: Any) -> None:
                            nonlocal asked_consent
                            if kind == "pc.review":
                                if payload.get("cloud"):
                                    asked_consent = True
                                services.pc.resolve(payload["token"], 0)

                        with patch.object(ImageGrab, "grab", side_effect=lambda *_a, **_kw: pre_f.pop()):
                            r_f = await services.pc.run("после 429", services, services.thread_id, emit_f)
                        rem_f = await server.wait_zero_connections(1.0)
                        leaked_conns += rem_f
                        conns_f = {rq["conn_id"] for rq in server.requests}
                        if not asked_consent or not conns_429.isdisjoint(conns_f) or "Выполнено действий — 0." not in r_f:
                            followup_violations += 1
                        for leftover in pre_f:
                            leftover.close()
                    except Exception:
                        errors += 1
                    finally:
                        for leftover in pre_imgs:
                            leftover.close()
            await services.aclose()

        return {
            **_stats_ns(ns_err, errors=errors),
            "expected_http_requests": step_idx + 1,
            "observed_http_requests": sample_req_count,
            "retries_after_429": extra_retries_seen,
            "tcp_connections_in_429_task": sample_tcp_conns,
            "leaked_active_connections": leaked_conns,
            "inputs_after_429": inputs_after_429,
            "followup_reused_conn_or_skipped_consent": followup_violations,
            "reply_sample": sample_reply,
        }

    return {
        "http_429_on_step0": await _run_429_case(step_idx=0, runs=10),
        "http_429_on_step1_after_keepalive_step0": await _run_429_case(step_idx=1, runs=10),
    }


# ---------------------------------------------------------------------------
# Section 6: Exact Voice Scroll via Pipeline.run (no EnumWindows, OCR, net, TTS)
# ---------------------------------------------------------------------------

def bench_voice_scroll() -> dict[str, Any]:
    async def _run() -> dict[str, Any]:
        tts_delay_s = 0.25
        with tempfile.TemporaryDirectory(prefix="astra_pc03_scroll_") as tmp_dir:
            services = AssistantServices(root=Path(tmp_dir))
            services.profile["provider"] = "deepseek"
            services.profile["model"] = "deepseek-flash"
            services.profile["volume"] = 100
            services.profile["wake_only"] = False

            core = _FakeCore()
            slow_tts = _SlowTTS(delay_s=tts_delay_s)
            pipe = Pipeline(core, _DummySTT(), slow_tts, services, _DummyMemory(),
                            fast_path=services.action, services=services)

            env = FakeWin32Env(1920, 1080, extra_windows=30)
            desk = build_fake_desktop(env, pre_register_target=False)
            services.pc.driver_factory = lambda: desk

            ocr_calls = cloud_calls = screenshot_calls = observe_calls = 0

            async def trap_ocr(*_a, **_kw):
                nonlocal ocr_calls
                ocr_calls += 1
                raise AssertionError("OCR forbidden on exact voice scroll")

            async def trap_cloud(*_a, **_kw):
                nonlocal cloud_calls
                cloud_calls += 1
                raise AssertionError("Cloud forbidden on exact voice scroll")
                yield ""

            def trap_shot(*_a, **_kw):
                nonlocal screenshot_calls
                screenshot_calls += 1
                raise AssertionError("Screenshot forbidden on exact voice scroll")

            def trap_obs(*_a, **_kw):
                nonlocal observe_calls
                observe_calls += 1
                raise AssertionError("pc_vision.observe forbidden on exact voice scroll")

            services.cloud = CloudSession(stream_fn=trap_cloud)
            ns_first: list[int] = []
            ns_full: list[int] = []
            errors = 0
            enum_total = 0
            foreign_total = 0
            sample_win32: dict[str, int] = {}

            with (
                patch.object(attachments, "_ocr", side_effect=trap_ocr),
                patch.object(attachments, "screenshot", side_effect=trap_shot),
                patch.object(pc_vision, "observe", side_effect=trap_obs),
                patch.object(psutil, "Process", side_effect=_FakePsutilProcess),
            ):
                for i in range(20):
                    core.reset()
                    env.reset_counters()
                    t0 = time.perf_counter_ns()
                    await pipe.run(
                        f"pc03-scroll-{i}",
                        i + 1,
                        text="Астра, ПК, прокрути вниз",
                        recognized_ms=0.0,
                        voice="xenia",
                    )
                    t_end = time.perf_counter_ns()
                    enum_total += env.syscalls.get("EnumWindows", 0)
                    foreign_total += env.foreign_window_inputs
                    if (
                        env.first_send_ns is None
                        or (env.first_send_ns - t0) >= 150_000_000
                        or env.syscalls.get("EnumWindows", 0) != 0
                        or env.foreign_window_inputs != 0
                    ):
                        errors += 1
                    else:
                        ns_first.append(env.first_send_ns - t0)
                        ns_full.append(t_end - t0)
                        sample_win32 = {
                            "total": sum(env.syscalls.values()),
                            "EnumWindows": env.syscalls.get("EnumWindows", 0),
                            "GetForegroundWindow": env.syscalls.get("GetForegroundWindow", 0),
                            "SetThreadDpiAwarenessContext": env.syscalls.get("SetThreadDpiAwarenessContext", 0),
                            "GetAsyncKeyState": env.syscalls.get("GetAsyncKeyState", 0),
                            "SendInput": env.syscalls.get("SendInput", 0),
                        }
            await services.aclose()
            return {
                "tts_simulated_delay_ms": 250.0,
                "to_first_send_input": _stats_ns(ns_first, errors=errors),
                "full_turn_including_250ms_tts": _stats_ns(ns_full, errors=errors),
                "tripwires": {
                    "enum_windows_calls": enum_total,
                    "ocr_calls": ocr_calls,
                    "cloud_calls": cloud_calls,
                    "screenshot_calls": screenshot_calls,
                    "observe_calls": observe_calls,
                    "foreign_window_inputs": foreign_total,
                },
                "win32_calls_per_scroll": sample_win32,
            }

    return asyncio.run(_run())


# ---------------------------------------------------------------------------
# Section 7: Drag (Normal Deadline-Paced + Mid-Drag Cancel + Button Release)
# ---------------------------------------------------------------------------

def bench_drag() -> dict[str, Any]:
    area = (0, 0, 1920, 1080)
    drag_act = {"action": "drag", "x": 120, "y": 120, "to_x": 760, "to_y": 540}

    # 7A. Direct desk.perform(drag) normal completion (N=15)
    env_n = FakeWin32Env(1920, 1080)
    desk_n = build_fake_desktop(env_n)
    ns_direct_normal: list[int] = []
    err_direct_normal = 0
    normal_checks_sample: dict[str, Any] = {}

    for _ in range(15):
        env_n.reset_counters()
        t0 = time.perf_counter_ns()
        try:
            desk_n.perform(drag_act, TARGET_HWND, area, threading.Event())
            ns_direct_normal.append(time.perf_counter_ns() - t0)
            move_evs = [e for e in env_n.events if e["kind"] == "mouse" and (e["flags"] & MOUSEEVENTF_MOVE)]
            down_evs = [e for e in env_n.events if e["kind"] == "mouse" and e["flags"] == MOUSEEVENTF_LEFTDOWN]
            up_evs = [e for e in env_n.events if e["kind"] == "mouse" and e["flags"] == MOUSEEVENTF_LEFTUP]
            assert len(move_evs) == 13  # 1 initial move + 12 intermediate steps
            assert len(down_evs) == 1 and len(up_evs) == 1
            assert env_n.events[-1]["flags"] == MOUSEEVENTF_LEFTUP
            assert env_n.foreign_window_inputs == 0
            normal_checks_sample = {
                "total_send_input_events": len(env_n.events),
                "intermediate_drag_move_steps": len(move_evs) - 1,
                "WindowFromPoint_checks": env_n.syscalls.get("WindowFromPoint", 0),
                "GetAncestor_checks": env_n.syscalls.get("GetAncestor", 0),
                "GetCursorPos_checks": env_n.syscalls.get("GetCursorPos", 0),
                "GetForegroundWindow_checks": env_n.syscalls.get("GetForegroundWindow", 0),
                "SetThreadDpiAwarenessContext_calls": env_n.syscalls.get("SetThreadDpiAwarenessContext", 0),
                "final_event_is_leftup": env_n.events[-1]["flags"] == MOUSEEVENTF_LEFTUP,
                "foreign_window_inputs": env_n.foreign_window_inputs,
            }
        except Exception:
            err_direct_normal += 1

    # 7B. Direct desk.perform(drag) mid-drag cancellation (N=15)
    # Trigger cancel right after intermediate step #2 (5th SendInput: init move, down, step1, step2 ->
    # wait 2 ms so step 4 is sleeping in cancel.wait(...), then cancel.set())
    ns_direct_cancel: list[int] = []
    err_direct_cancel = 0
    direct_cancel_checks: list[int] = []
    direct_cancel_steps_done: list[int] = []
    direct_cancel_leftup_ok = 0
    direct_cancel_non_cleanup_after = 0

    for _ in range(15):
        env_n.reset_counters()
        cancel = threading.Event()
        env_n.cancel_event = cancel
        sig_box: list[int] = []
        fired = threading.Event()

        def on_send(e: FakeWin32Env, idx: int, rec: dict[str, Any]) -> None:
            # idx 1=init move, 2=LEFTDOWN, 3=step1, 4=step2, 5=step3
            if idx == 5 and not fired.is_set():
                fired.set()

                def _fire() -> None:
                    time.sleep(0.002)
                    sig_box.append(time.perf_counter_ns())
                    cancel.set()

                threading.Thread(target=_fire, daemon=True).start()

        env_n.on_send_input = on_send
        interrupted = False
        try:
            desk_n.perform(drag_act, TARGET_HWND, area, cancel)
        except InterruptedError:
            interrupted = True
            t_exit = time.perf_counter_ns()
        except Exception:
            err_direct_cancel += 1
            continue

        if not interrupted or not sig_box:
            err_direct_cancel += 1
            continue

        move_evs = [e for e in env_n.events if e["kind"] == "mouse" and (e["flags"] & MOUSEEVENTF_MOVE)]
        leftup_sent = bool(env_n.events) and env_n.events[-1]["flags"] == MOUSEEVENTF_LEFTUP
        if leftup_sent:
            direct_cancel_leftup_ok += 1
        direct_cancel_non_cleanup_after += env_n.actions_after_cancel_non_cleanup
        direct_cancel_checks.append(env_n.syscalls.get("WindowFromPoint", 0))
        direct_cancel_steps_done.append(max(0, len(move_evs) - 1))

        if not leftup_sent or env_n.actions_after_cancel_non_cleanup != 0 or env_n.foreign_window_inputs != 0:
            err_direct_cancel += 1
        else:
            ns_direct_cancel.append(t_exit - sig_box[0])

    # 7C. End-to-end PCControl.run("перетащи 120 120 в 760 540") normal & mid-drag cancel (stop + hook)
    async def _run_e2e_drag() -> dict[str, Any]:
        ns_e2e_to_first: list[int] = []
        ns_e2e_total: list[int] = []
        err_e2e_norm = 0
        e2e_checks_sample: dict[str, Any] = {}

        with tempfile.TemporaryDirectory(prefix="astra_pc03_drag_") as tmp_dir:
            services = AssistantServices(root=Path(tmp_dir))
            env = FakeWin32Env(1920, 1080)
            desk = build_fake_desktop(env)
            services.pc.driver_factory = lambda: desk

            with patch.object(psutil, "Process", side_effect=_FakePsutilProcess):
                # Normal E2E drag
                for _ in range(15):
                    env.reset_counters()
                    t0 = time.perf_counter_ns()
                    reply = await services.pc.run(
                        "перетащи 120 120 в 760 540",
                        services,
                        services.thread_id,
                        lambda k, **p: services.pc.resolve(p["token"], 0) if k == "pc.review" else None,
                    )
                    t_end = time.perf_counter_ns()
                    move_evs = [e for e in env.events if e["kind"] == "mouse" and (e["flags"] & MOUSEEVENTF_MOVE)]
                    if (
                        reply != "Готово."
                        or env.first_send_ns is None
                        or len(move_evs) != 13
                        or env.events[-1]["flags"] != MOUSEEVENTF_LEFTUP
                        or env.foreign_window_inputs != 0
                    ):
                        err_e2e_norm += 1
                    else:
                        ns_e2e_to_first.append(env.first_send_ns - t0)
                        ns_e2e_total.append(t_end - t0)
                        e2e_checks_sample = {
                            "intermediate_drag_move_steps": len(move_evs) - 1,
                            "WindowFromPoint_checks": env.syscalls.get("WindowFromPoint", 0),
                            "GetCursorPos_checks": env.syscalls.get("GetCursorPos", 0),
                            "SendInput_total": env.syscalls.get("SendInput", 0),
                            "final_event_is_leftup": env.events[-1]["flags"] == MOUSEEVENTF_LEFTUP,
                        }

                # E2E mid-drag cancellation via PCControl.stop() and via external hook mouse event
                async def _e2e_cancel(trigger: str) -> dict[str, Any]:
                    ns_to_run_return: list[int] = []
                    ns_to_leftup: list[int] = []
                    ns_to_native_done: list[int] = []
                    errs = 0
                    leftup_ok = 0
                    non_cleanup = 0
                    native_alive_on_return = 0
                    checks_before_stop: list[int] = []
                    steps_before_stop: list[int] = []

                    for _ in range(15):
                        env.reset_counters()
                        sig_box: list[int] = []
                        fired = threading.Event()

                        def on_send(e: FakeWin32Env, idx: int, rec: dict[str, Any]) -> None:
                            if idx == 5 and not fired.is_set():
                                fired.set()

                                def _fire() -> None:
                                    time.sleep(0.002)
                                    env.cancel_event = services.pc._stop
                                    if trigger == "hook_mouse":
                                        sig_box.append(env.inject_external_hook_event(kind=14, flags=0, tag=0))
                                    else:
                                        sig_box.append(time.perf_counter_ns())
                                        services.pc.stop()

                                threading.Thread(target=_fire, daemon=True).start()

                        env.on_send_input = on_send
                        reply = await services.pc.run(
                            "перетащи 120 120 в 760 540",
                            services,
                            services.thread_id,
                            lambda k, **p: services.pc.resolve(p["token"], 0) if k == "pc.review" else None,
                        )
                        t_ret = time.perf_counter_ns()
                        native = services.pc._native
                        if native is not None and not native.done():
                            native_alive_on_return += 1
                            with suppress(BaseException):
                                await native
                        t_native = time.perf_counter_ns()

                        if reply != pc_control.STOPPED or not sig_box:
                            errs += 1
                            continue

                        t_sig = sig_box[0]
                        up_evs = [e for e in env.events if e["kind"] == "mouse" and e["flags"] == MOUSEEVENTF_LEFTUP]
                        move_evs = [e for e in env.events if e["kind"] == "mouse" and (e["flags"] & MOUSEEVENTF_MOVE)]
                        released = bool(up_evs) and env.events[-1]["flags"] == MOUSEEVENTF_LEFTUP
                        if released:
                            leftup_ok += 1
                            ns_to_leftup.append(max(0, up_evs[-1]["ts_ns"] - t_sig))
                        non_cleanup += env.actions_after_cancel_non_cleanup
                        checks_before_stop.append(env.syscalls.get("WindowFromPoint", 0))
                        steps_before_stop.append(max(0, len(move_evs) - 1))

                        if not released or env.actions_after_cancel_non_cleanup != 0 or env.foreign_window_inputs != 0:
                            errs += 1
                        else:
                            ns_to_run_return.append(max(0, t_ret - t_sig))
                            ns_to_native_done.append(max(0, t_native - t_sig))

                    return {
                        "cancel_to_pccontrol_return": _stats_ns(ns_to_run_return, errors=errs),
                        "cancel_to_mouse_leftup": _stats_ns(ns_to_leftup, errors=errs),
                        "cancel_to_native_worker_done": _stats_ns(ns_to_native_done, errors=errs),
                        "left_button_released_runs": f"{leftup_ok}/15",
                        "non_cleanup_actions_after_cancel": non_cleanup,
                        "native_worker_still_finishing_on_return": native_alive_on_return,
                        "intermediate_steps_completed_before_stop_range": (
                            [min(steps_before_stop), max(steps_before_stop)] if steps_before_stop else None
                        ),
                        "WindowFromPoint_checks_before_stop_range": (
                            [min(checks_before_stop), max(checks_before_stop)] if checks_before_stop else None
                        ),
                    }

                c_stop = await _e2e_cancel("stop")
                c_hook = await _e2e_cancel("hook_mouse")

            await services.aclose()

        return {
            "e2e_normal_to_first_send_input_0ms_human": _stats_ns(ns_e2e_to_first, errors=err_e2e_norm),
            "e2e_normal_full_drag_0ms_human": _stats_ns(ns_e2e_total, errors=err_e2e_norm),
            "e2e_normal_checks": e2e_checks_sample,
            "e2e_mid_drag_cancel_via_stop": c_stop,
            "e2e_mid_drag_cancel_via_hook_mouse": c_hook,
        }

    e2e_drag = asyncio.run(_run_e2e_drag())
    return {
        "direct_perform_normal": {
            "timing": _stats_ns(ns_direct_normal, errors=err_direct_normal),
            "checks": normal_checks_sample,
        },
        "direct_perform_mid_drag_cancel": {
            "cancel_to_exit": _stats_ns(ns_direct_cancel, errors=err_direct_cancel),
            "left_button_released_runs": f"{direct_cancel_leftup_ok}/15",
            "non_cleanup_actions_after_cancel": direct_cancel_non_cleanup_after,
            "intermediate_steps_completed_before_stop_range": (
                [min(direct_cancel_steps_done), max(direct_cancel_steps_done)] if direct_cancel_steps_done else None
            ),
            "WindowFromPoint_checks_before_stop_range": (
                [min(direct_cancel_checks), max(direct_cancel_checks)] if direct_cancel_checks else None
            ),
        },
        "end_to_end_pccontrol_drag": e2e_drag,
    }


# ---------------------------------------------------------------------------
# Main entrypoint
# ---------------------------------------------------------------------------

async def _run_async_suite(img_1080: Image.Image) -> dict[str, Any]:
    server = KeepAliveAuditServer()
    await server.start()
    try:
        s1 = await bench_harness_baseline(server, img_1080)
        s2 = await bench_multistep_flash(server, img_1080)
        s3 = await bench_two_independent_tasks(server, img_1080)
        s4 = await bench_midstream_cancel(server, img_1080)
        s5 = await bench_http_429(server, img_1080)
        return {
            "1_harness_and_loopback_baseline": s1,
            "2_multistep_deepseek_flash_keepalive": s2,
            "3_two_independent_tasks_isolation": s3,
            "4_midstream_and_pre_ttft_cancel": s4,
            "5_http_429_no_retry_and_cleanup": s5,
        }
    finally:
        await server.stop()


def main() -> None:
    sys.addaudithook(_safety_audit_hook)
    proc = psutil.Process()
    rss_start_mib = round(proc.memory_info().rss / (1024 * 1024), 2)
    t_all = time.perf_counter_ns()

    machine = collect_machine_info()
    code_fixes = verify_code_fixes()
    img_1080 = make_labeled_window(1920, 1080, mode="mixed")

    try:
        async_results = asyncio.run(_run_async_suite(img_1080))
        voice_scroll = bench_voice_scroll()
        drag_results = bench_drag()
    finally:
        img_1080.close()

    gc.collect()
    rss_end_mib = round(proc.memory_info().rss / (1024 * 1024), 2)
    total_wall_s = round((time.perf_counter_ns() - t_all) / 1_000_000_000.0, 3)

    report = {
        "benchmark": "astra_google_pc03_neon2",
        "scope": "local_127_0_0_1_keepalive_http_synthetic_1080p_fake_win32",
        "no_wan_extrapolation_notice": (
            "All network timings are local 127.0.0.1 HTTP/1.1 loopback without TLS, WAN latency, "
            "or remote DeepSeek inference. Do not extrapolate them to https://api.deepseek.com."
        ),
        "total_wall_s": total_wall_s,
        "process_rss_mib": {"start": rss_start_mib, "end": rss_end_mib},
        "machine": machine,
        "0_code_fixes_verified": code_fixes,
        **async_results,
        "6_exact_voice_scroll": voice_scroll,
        "7_drag_normal_and_cancel": drag_results,
    }
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
