"""Autonomous DeepSeek PC latency & load benchmark for Astra (Neon 2 · Order #2).

Reuses safe fake Win32 / pipeline primitives from scripts/bench_google_pc.py
without modifying app/, ui/, or any previously delivered files.

Safety invariants:
- Strictly offline / local-only: sys.addaudithook blocks any non-loopback
  socket, DNS lookup, or os.startfile. All HTTP traffic hits an ephemeral
  127.0.0.1 loopback server emulating DeepSeek SSE (/chat/completions).
- Zero real API keys, zero remote providers, zero real OS input/hooks,
  zero real screen capture, zero microphone I/O, temporary USERPROFILE.
- Compares deepseek-flash (JPEG vision, no OCR) vs other DeepSeek IDs
  (deepseek-chat / deepseek-reasoner: WinRT OCR with coordinates, lazy JPEG
  only for local action preview) on synthetic 1920x1080 & 3840x2160 windows
  containing generated Russian and English UI labels.
"""
from __future__ import annotations

import asyncio
from contextlib import aclosing, suppress
import gc
import io
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from typing import Any
from unittest.mock import patch

import aiohttp
import psutil
from PIL import Image, ImageDraw, ImageFont, ImageGrab

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import attachments, cloud_ai, pc_commands, pc_control, pc_vision, pc_win_input, pc_windows  # noqa: E402
from app.assistant_services import AssistantServices  # noqa: E402
from app.cloud_session import CloudSession  # noqa: E402
from app.pipeline import Pipeline  # noqa: E402

# Reuse safe helpers & fake Win32 / Pipeline harness from Phase 1 without duplicating it.
from scripts.bench_google_pc import (  # noqa: E402
    FakeVisionDriver,
    FakeWin32Env,
    MOUSEEVENTF_LEFTUP,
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

RU_LABELS = [
    "Файл", "Правка", "Вид", "Сохранить", "Отмена",
    "Настройки", "Поиск", "Закрыть", "Подтвердить", "Обновить",
    "Экспорт", "Печать", "Справка", "Удалить", "Открыть",
]
EN_LABELS = [
    "File", "Edit", "View", "Save", "Cancel",
    "Settings", "Search", "Close", "Confirm", "Refresh",
    "Export", "Print", "Help", "Delete", "Open",
]


def _load_font(size: int) -> Any:
    for candidate in (
        r"C:\Windows\Fonts\arial.ttf",
        r"C:\Windows\Fonts\segoeui.ttf",
        r"C:\Windows\Fonts\tahoma.ttf",
    ):
        if Path(candidate).is_file():
            try:
                return ImageFont.truetype(candidate, size)
            except OSError:
                pass
    return ImageFont.load_default()


def make_labeled_window(width: int, height: int, *, mode: str = "mixed") -> Image.Image:
    """Generate a deterministic desktop window with crisp RU/EN UI labels."""
    img = Image.new("RGB", (width, height), (244, 246, 250))
    draw = ImageDraw.Draw(img)
    title_h = max(44, height // 22)
    draw.rectangle((0, 0, width - 1, title_h), fill=(224, 230, 240))
    draw.line((0, title_h, width - 1, title_h), fill=(180, 190, 205), width=2)

    title_font = _load_font(max(20, height // 44))
    label_font = _load_font(max(22, height // 40))

    if mode == "ru":
        title = "Документ — Редактор настроек"
        rows_data = [RU_LABELS[:5], RU_LABELS[5:10], RU_LABELS[10:15]]
    elif mode == "en":
        title = "Document — Settings Editor"
        rows_data = [EN_LABELS[:5], EN_LABELS[5:10], EN_LABELS[10:15]]
    else:
        title = "Документ — Settings Editor"
        rows_data = [RU_LABELS[:5], RU_LABELS[5:10], EN_LABELS[:5], EN_LABELS[5:10]]

    draw.text((24, max(8, (title_h - max(20, height // 44)) // 2)), title, fill=(20, 25, 35), font=title_font)

    col_w = (width - 80) // 5
    row_h = (height - title_h - 120) // max(len(rows_data), 1)
    for r_idx, row_labels in enumerate(rows_data):
        y0 = title_h + 36 + r_idx * row_h
        for c_idx, txt in enumerate(row_labels):
            x0 = 40 + c_idx * col_w
            bx1 = x0 + col_w - 28
            by1 = y0 + max(52, height // 16)
            draw.rounded_rectangle(
                (x0, y0, bx1, by1),
                radius=8,
                fill=(255, 255, 255),
                outline=(150, 165, 190),
                width=2,
            )
            draw.text((x0 + 18, y0 + max(10, (by1 - y0 - max(22, height // 40)) // 2)),
                      txt, fill=(18, 22, 30), font=label_font)
    return img


# ---------------------------------------------------------------------------
# Local Loopback Fake DeepSeek HTTP/SSE Server (127.0.0.1 only)
# ---------------------------------------------------------------------------

class FakeDeepSeekServer:
    """Local 127.0.0.1 HTTP/1.1 server mimicking DeepSeek /chat/completions SSE."""

    def __init__(self) -> None:
        self.server: asyncio.AbstractServer | None = None
        self.base_url: str = ""
        self.requests: list[dict[str, Any]] = []
        self.active_connections: int = 0
        self.total_connections: int = 0
        self.responses: list[str] = []
        self.mode: str = "normal"  # "normal" | "hang_pre_ttft" | "hang_mid_stream"
        self.in_hang: asyncio.Event = asyncio.Event()
        self.keep_alive_http: bool = False

    def reset(self, *, responses: list[str] | None = None, mode: str = "normal", keep_alive: bool = False) -> None:
        self.requests.clear()
        self.responses = list(responses) if responses is not None else ['{"action":"done","text":"Готово"}']
        self.mode = mode
        self.keep_alive_http = keep_alive
        self.in_hang.clear()

    async def start(self) -> None:
        self.server = await asyncio.start_server(self._handle_client, "127.0.0.1", 0)
        port = self.server.sockets[0].getsockname()[1]
        self.base_url = f"http://127.0.0.1:{port}"

    async def stop(self) -> None:
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()
            self.server = None

    async def wait_zero_connections(self, timeout_s: float = 2.0) -> int:
        deadline = time.perf_counter() + timeout_s
        while self.active_connections > 0 and time.perf_counter() < deadline:
            await asyncio.sleep(0.005)
        return self.active_connections

    async def _handle_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.active_connections += 1
        self.total_connections += 1
        try:
            while True:
                try:
                    head = await reader.readuntil(b"\r\n\r\n")
                except (asyncio.IncompleteReadError, ConnectionResetError, OSError):
                    break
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

                # Inspect payload shape and byte breakdowns
                msgs = payload.get("messages", [])
                sys_bytes = sum(
                    len(m.get("content", "").encode("utf-8"))
                    for m in msgs if m.get("role") == "system" and isinstance(m.get("content"), str)
                )
                last_content = msgs[-1].get("content") if msgs else None
                has_image = False
                image_b64_bytes = 0
                user_text = ""
                if isinstance(last_content, list):
                    for part in last_content:
                        if part.get("type") == "text":
                            user_text += part.get("text", "")
                        elif part.get("type") == "image_url":
                            has_image = True
                            url = part.get("image_url", {}).get("url", "")
                            image_b64_bytes += len(url.encode("utf-8"))
                elif isinstance(last_content, str):
                    user_text = last_content

                ocr_words_count = 0
                has_ocr_field = False
                try:
                    u_obj = json.loads(user_text)
                    if isinstance(u_obj, dict) and "OCR [word,x,y]" in u_obj:
                        has_ocr_field = True
                        ocr_words_count = len(u_obj["OCR [word,x,y]"])
                except ValueError:
                    pass

                req_idx = len(self.requests)
                self.requests.append({
                    "method": method,
                    "path": path,
                    "auth_ok": headers.get("authorization") == f"Bearer {TEST_KEY}",
                    "body_bytes": len(body),
                    "system_bytes": sys_bytes,
                    "user_text_bytes": len(user_text.encode("utf-8")),
                    "image_b64_bytes": image_b64_bytes,
                    "model": payload.get("model"),
                    "stream": payload.get("stream"),
                    "response_format": payload.get("response_format"),
                    "thinking": payload.get("thinking"),
                    "max_tokens": payload.get("max_tokens"),
                    "has_image": has_image,
                    "has_ocr_field": has_ocr_field,
                    "ocr_words_count": ocr_words_count,
                })

                reply_json = self.responses[min(req_idx, len(self.responses) - 1)]

                if self.mode == "hang_pre_ttft":
                    writer.write(
                        b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
                        b"Connection: close\r\n\r\n: keep-alive\n\n"
                    )
                    await writer.drain()
                    self.in_hang.set()
                    await reader.read(1024)  # blocks until client aborts socket
                    break

                if self.mode == "hang_mid_stream":
                    first_part = reply_json[:10]
                    chunk1 = (
                        b"data: "
                        + json.dumps({"choices": [{"index": 0, "delta": {"content": first_part}}]},
                                     ensure_ascii=False).encode("utf-8")
                        + b"\n\n: keep-alive\n\n"
                    )
                    writer.write(
                        b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
                        b"Connection: close\r\n\r\n" + chunk1
                    )
                    await writer.drain()
                    self.in_hang.set()
                    await reader.read(1024)
                    break

                # Normal DeepSeek SSE stream (includes : keep-alive + split chunks + [DONE])
                mid = max(1, len(reply_json) // 2)
                sse_body = (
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
                if self.keep_alive_http:
                    resp = (
                        f"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
                        f"Content-Length: {len(sse_body)}\r\nConnection: keep-alive\r\n\r\n"
                    ).encode("ascii") + sse_body
                    writer.write(resp)
                    await writer.drain()
                else:
                    resp = (
                        b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
                        b"Connection: close\r\n\r\n" + sse_body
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
# Section 1: Real WinRT OCR on generated RU, EN, and Mixed labels (1080p & 4K)
# ---------------------------------------------------------------------------

def bench_winrt_ocr(frames: dict[str, Image.Image]) -> dict[str, Any]:
    """Measure real Windows WinRT OcrEngine via attachments._ocr(positions=True)."""
    # Probe availability first (also records true cold-start first call)
    probe = frames["1080p_mixed"].copy()
    probe.thumbnail((1440, 1440), Image.Resampling.BILINEAR)
    t_cold0 = time.perf_counter_ns()
    try:
        cold_words = asyncio.run(attachments._ocr(probe, positions=True))
    except Exception as exc:
        probe.close()
        return {"available": False, "reason": type(exc).__name__}
    t_cold_ms = round((time.perf_counter_ns() - t_cold0) / 1_000_000.0, 4)
    probe.close()

    if not isinstance(cold_words, list) or not cold_words:
        return {"available": False, "reason": "empty_ocr_result"}

    out: dict[str, Any] = {
        "available": True,
        "cold_first_call_1440x810_ms": t_cold_ms,
        "cold_words_count": len(cold_words),
        "by_dataset": {},
    }

    for key, expected_list, runs in (
        ("1080p_ru", RU_LABELS, 12),
        ("1080p_en", EN_LABELS, 12),
        ("1080p_mixed", RU_LABELS[:10] + EN_LABELS[:10], 12),
        ("4k_ru", RU_LABELS, 8),
        ("4k_en", EN_LABELS, 8),
        ("4k_mixed", RU_LABELS[:10] + EN_LABELS[:10], 8),
    ):
        base = frames[key]
        resized = base.copy()
        resized.thumbnail((1440, 1440), Image.Resampling.BILINEAR)
        ns_ocr: list[int] = []
        errors = 0
        last_words: list[Any] = []
        for _ in range(runs):
            try:
                t0 = time.perf_counter_ns()
                words = asyncio.run(attachments._ocr(resized, positions=True))
                ns_ocr.append(time.perf_counter_ns() - t0)
                last_words = words
                if not words:
                    errors += 1
            except Exception:
                errors += 1
        resized.close()

        recognized_texts = [w[0] for w in last_words]
        rec_lower = {t.casefold() for t in recognized_texts}
        exact_hits = sum(1 for lbl in expected_list if lbl.casefold() in rec_lower)
        out["by_dataset"][key] = {
            "source_size": list(base.size),
            "ocr_input_size": [1440, 810],
            "timing": _stats_ns(ns_ocr, errors=errors),
            "words_detected": len(last_words),
            "expected_labels": len(expected_list),
            "exact_casefold_hits": exact_hits,
            "sample_words": last_words[:8],
        }
    return out


# ---------------------------------------------------------------------------
# Section 2: Frame preparation & Lazy JPEG contract (Flash vs Text/OCR)
# ---------------------------------------------------------------------------

def bench_flash_vs_ocr_frame_prep(img_1080: Image.Image, img_4k: Image.Image) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for label, base_img, runs in (("1920x1080", img_1080, 20), ("3840x2160", img_4k, 12)):
        w, h = base_img.size
        drv = FakeVisionDriver(w, h)
        cancel = threading.Event()

        # 2a. deepseek-flash mode: observe(text_only=False) -> JPEG encoded, ZERO OCR calls
        ocr_calls_flash = 0
        orig_ocr = attachments._ocr

        async def spy_ocr(*a, **kw):
            nonlocal ocr_calls_flash
            ocr_calls_flash += 1
            return await orig_ocr(*a, **kw)

        ns_flash: list[int] = []
        err_flash = 0
        flash_jpeg_bytes = 0
        with patch.object(attachments, "_ocr", side_effect=spy_ocr):
            for _ in range(runs):
                drv.push_frame(base_img.copy())
                try:
                    t0 = time.perf_counter_ns()
                    fr = pc_vision.observe(drv, TARGET_HWND, cancel, text_only=False)
                    ns_flash.append(time.perf_counter_ns() - t0)
                    flash_jpeg_bytes = len(fr.jpeg)
                    assert fr.jpeg.startswith(b"\xff\xd8") and fr.words == []
                    fr.image.close()
                except Exception:
                    err_flash += 1

        # 2b. other DeepSeek IDs (deepseek-chat / deepseek-reasoner): observe(text_only=True)
        #     -> real WinRT OCR with coordinates, ZERO encode_frame calls, frame.jpeg == b""
        encode_calls_text = 0
        orig_encode = pc_vision.encode_frame

        def spy_encode(im):
            nonlocal encode_calls_text
            encode_calls_text += 1
            return orig_encode(im)

        ns_text_ocr: list[int] = []
        ns_lazy_preview_jpeg: list[int] = []
        err_text = 0
        ocr_words_cnt = 0
        preview_jpeg_bytes = 0
        with patch.object(pc_vision, "encode_frame", side_effect=spy_encode):
            for _ in range(runs):
                drv.push_frame(base_img.copy())
                try:
                    t0 = time.perf_counter_ns()
                    fr = pc_vision.observe(drv, TARGET_HWND, cancel, text_only=True)
                    ns_text_ocr.append(time.perf_counter_ns() - t0)
                    assert fr.jpeg == b"" and len(fr.words) > 0
                    ocr_words_cnt = len(fr.words)
                    # Separately time lazy JPEG encode that _review() runs only for preview
                    t_p0 = time.perf_counter_ns()
                    pj = orig_encode(fr.image)
                    ns_lazy_preview_jpeg.append(time.perf_counter_ns() - t_p0)
                    preview_jpeg_bytes = len(pj)
                    fr.image.close()
                except Exception:
                    err_text += 1

        # 2c. Updated pc_vision.recheck() (now with patch-first + getbbox() in Astra)
        drv.push_frame(base_img.copy())
        ref = pc_vision.observe(drv, TARGET_HWND, cancel, text_only=False)
        act = {"action": "click", "x": ref.size[0] // 2, "y": ref.size[1] // 2}
        caret_img = base_img.copy()
        ImageDraw.Draw(caret_img).rectangle((16, 16, 17, 31), fill=(10, 10, 10))
        changed_img = base_img.copy()
        ImageDraw.Draw(changed_img).rectangle(
            (w // 2 - 14, h // 2 - 14, w // 2 + 14, h // 2 + 14), fill=(220, 30, 30)
        )

        ns_rc_same: list[int] = []
        ns_rc_caret: list[int] = []
        ns_rc_chg: list[int] = []
        err_rc = 0
        for _ in range(runs):
            drv.push_frame(base_img.copy())
            try:
                t0 = time.perf_counter_ns()
                pc_vision.recheck(drv, TARGET_HWND, cancel, ref, act)
                ns_rc_same.append(time.perf_counter_ns() - t0)
            except Exception:
                err_rc += 1

            drv.push_frame(caret_img.copy())
            try:
                t0 = time.perf_counter_ns()
                pc_vision.recheck(drv, TARGET_HWND, cancel, ref, act)
                ns_rc_caret.append(time.perf_counter_ns() - t0)
            except Exception:
                err_rc += 1

            drv.push_frame(changed_img.copy())
            t0 = time.perf_counter_ns()
            try:
                pc_vision.recheck(drv, TARGET_HWND, cancel, ref, act)
                err_rc += 1
            except pc_commands.ControlError:
                ns_rc_chg.append(time.perf_counter_ns() - t0)

        ref.image.close()
        caret_img.close()
        changed_img.close()

        out[label] = {
            "deepseek_flash_observe_jpeg_no_ocr": _stats_ns(ns_flash, errors=err_flash),
            "deepseek_flash_ocr_calls": ocr_calls_flash,
            "deepseek_flash_jpeg_bytes": flash_jpeg_bytes,
            "deepseek_text_observe_ocr_no_jpeg": _stats_ns(ns_text_ocr, errors=err_text),
            "deepseek_text_observe_encode_frame_calls": encode_calls_text,
            "deepseek_text_ocr_words_count": ocr_words_cnt,
            "deepseek_text_lazy_preview_jpeg_encode": _stats_ns(ns_lazy_preview_jpeg, errors=err_text),
            "deepseek_text_preview_jpeg_bytes": preview_jpeg_bytes,
            "recheck_identical": _stats_ns(ns_rc_same, errors=err_rc),
            "recheck_caret_blink_pass": _stats_ns(ns_rc_caret, errors=err_rc),
            "recheck_changed_near_click_reject": _stats_ns(ns_rc_chg, errors=err_rc),
        }
    return out


# ---------------------------------------------------------------------------
# Section 3: End-to-End DeepSeek PCControl via Loopback HTTP (Flash vs Text/OCR)
#            + Payload Sizes + Win32 Call Counts + Lazy JPEG + Cancel + Safety
# ---------------------------------------------------------------------------

async def bench_end_to_end_deepseek(img_1080: Image.Image, img_4k: Image.Image) -> dict[str, Any]:
    server = FakeDeepSeekServer()
    await server.start()
    try:
        out: dict[str, Any] = {
            "loopback_server_overhead": {},
            "flash_vs_text_end_to_end": {},
            "lazy_jpeg_contract": {},
            "cancel_on_hung_stream": {},
            "safety_invariants": {},
        }

        with (
            patch.dict(os.environ, {"ASTRA_OFFLINE": "0"}),
            patch.dict(cloud_ai._BASE, {"deepseek": server.base_url}),
            patch.object(psutil, "Process", side_effect=_FakePsutilProcess),
        ):
            # 3.0 Measure pure loopback HTTP / CloudSession / cloud_ai.stream overhead
            # (isolates harness/loopback latency from real WAN/TLS/DeepSeek inference)
            server.reset(responses=['{"action":"click","x":400,"y":300}'])
            lb_sess = CloudSession(
                stream_fn=lambda *a, **kw: cloud_ai.stream(*a, **kw),
                first_delta_timeout_s=5.0,
                delta_timeout_s=5.0,
            )
            try:
                # Warm up aiohttp import once
                async with aclosing(
                    lb_sess.stream(
                        turn_id="warm-0", thread_id="t0", provider="deepseek",
                        model="deepseek-chat", key=TEST_KEY,
                        messages=[{"role": "system", "content": pc_vision._INSTRUCTION},
                                  {"role": "user", "content": '{"request":"test","width":1440,"height":810,"executed":[],"OCR [word,x,y]":[]}'}],
                        pc_mode=True,
                    )
                ) as s:
                    async for _ in s:
                        pass

                ns_lb_text: list[int] = []
                ns_lb_flash: list[int] = []
                # Pre-encode 1080p JPEG for pure loopback payload transfer test
                r1080 = img_1080.copy()
                r1080.thumbnail((1440, 1440), Image.Resampling.BILINEAR)
                jpg_1080 = pc_vision.encode_frame(r1080)
                r1080.close()

                for i in range(25):
                    t0 = time.perf_counter_ns()
                    async with aclosing(
                        lb_sess.stream(
                            turn_id=f"lb-txt-{i}", thread_id="t0", provider="deepseek",
                            model="deepseek-chat", key=TEST_KEY,
                            messages=[{"role": "system", "content": pc_vision._INSTRUCTION},
                                      {"role": "user", "content": '{"request":"test","width":1440,"height":810,"executed":[],"OCR [word,x,y]":[["Сохранить",100,80]]}'}],
                            pc_mode=True,
                        )
                    ) as s:
                        async for _ in s:
                            pass
                    ns_lb_text.append(time.perf_counter_ns() - t0)

                    t0 = time.perf_counter_ns()
                    async with aclosing(
                        lb_sess.stream(
                            turn_id=f"lb-fl-{i}", thread_id="t0", provider="deepseek",
                            model="deepseek-flash", key=TEST_KEY,
                            messages=[{"role": "system", "content": pc_vision._INSTRUCTION},
                                      {"role": "user", "content": '{"request":"test","width":1440,"height":810,"executed":[]}',
                                       "images": (jpg_1080,)}],
                            pc_mode=True,
                        )
                    ) as s:
                        async for _ in s:
                            pass
                    ns_lb_flash.append(time.perf_counter_ns() - t0)

                out["loopback_server_overhead"] = {
                    "note": "Local 127.0.0.1 HTTP/1.1 SSE without TLS/WAN/LLM inference; separates harness HTTP from compute.",
                    "deepseek_chat_text_http_roundtrip": _stats_ns(ns_lb_text),
                    "deepseek_flash_jpeg_http_roundtrip": _stats_ns(ns_lb_flash),
                }
            finally:
                await lb_sess.aclose()

            # 3.1 Compare deepseek-flash vs deepseek-chat (and deepseek-reasoner check) on 1080p & 4K
            for res_label, base_img, runs in (("1920x1080", img_1080, 8), ("3840x2160", img_4k, 6)):
                w, h = base_img.size
                res_bucket: dict[str, Any] = {}
                for model_id in ("deepseek-flash", "deepseek-chat"):
                    uses_ocr = cloud_ai.pc_uses_ocr("deepseek", model_id)
                    ns_to_first_action: list[int] = []
                    ns_full_1action: list[int] = []
                    ns_recheck_phase: list[int] = []
                    errors = 0
                    sample_req_meta: dict[str, Any] = {}
                    sample_win32_counts: dict[str, Any] = {}
                    sample_getmsg_extra = 0
                    preview_fetches = 0
                    encode_calls_total = 0

                    with tempfile.TemporaryDirectory(prefix="astra_ds_e2e_") as tmp_dir:
                        services = AssistantServices(root=Path(tmp_dir))
                        services.profile["provider"] = "deepseek"
                        services.profile["model"] = model_id
                        env = FakeWin32Env(w, h, extra_windows=20)
                        desk = build_fake_desktop(env)
                        services.pc.driver_factory = lambda: desk

                        orig_encode = pc_vision.encode_frame

                        def count_encode(im):
                            nonlocal encode_calls_total
                            encode_calls_total += 1
                            return orig_encode(im)

                        def emit_auto(kind: str, **payload: Any) -> None:
                            nonlocal preview_fetches
                            if kind == "pc.review":
                                if payload.get("preview"):
                                    b64 = services.pc.preview(payload["token"])
                                    assert b64 and len(b64) > 100
                                    preview_fetches += 1
                                services.pc.resolve(payload["token"], 0)

                        pre_imgs: list[Image.Image] = []

                        with (
                            patch.object(services.keys, "require", return_value=TEST_KEY),
                            patch.object(ImageGrab, "grab", side_effect=lambda *_a, **_kw: pre_imgs.pop()),
                            patch.object(pc_vision, "encode_frame", side_effect=count_encode),
                        ):
                            for _ in range(runs):
                                # 1 action -> step 0 observe + step 1 recheck + step 1 observe (done) = 3 captures
                                pre_imgs[:] = [base_img.copy() for _ in range(4)]
                                env.reset_counters()
                                server.reset(
                                    responses=[
                                        '{"action":"click","x":400,"y":240}',
                                        '{"action":"done","text":"Кнопка нажата."}',
                                    ]
                                )
                                # Time recheck specifically via lightweight spy
                                rc_ns_box = [0]
                                orig_rc = pc_vision.recheck

                                def spy_rc(*a, **kw):
                                    t_r0 = time.perf_counter_ns()
                                    res = orig_rc(*a, **kw)
                                    rc_ns_box[0] = time.perf_counter_ns() - t_r0
                                    return res

                                try:
                                    with patch.object(pc_vision, "recheck", side_effect=spy_rc):
                                        t0 = time.perf_counter_ns()
                                        reply = await services.pc.run(
                                            "нажми кнопку Сохранить",
                                            services,
                                            services.thread_id,
                                            emit_auto,
                                        )
                                        t_end = time.perf_counter_ns()

                                    assert "Выполнено действий — 1." in reply, f"Unexpected reply: {reply}"
                                    assert env.first_send_ns is not None
                                    assert env.foreign_window_inputs == 0
                                    assert len(server.requests) == 2

                                    # Strict protocol verification on every request
                                    for rq in server.requests:
                                        assert rq["path"] == "/chat/completions"
                                        assert rq["auth_ok"] is True
                                        assert rq["model"] == model_id
                                        assert rq["stream"] is True
                                        assert rq["response_format"] == {"type": "json_object"}
                                        if uses_ocr:
                                            assert rq["has_image"] is False
                                            assert rq["image_b64_bytes"] == 0
                                            assert rq["has_ocr_field"] is True
                                            assert rq["ocr_words_count"] > 0
                                        else:
                                            assert rq["has_image"] is True
                                            assert rq["image_b64_bytes"] > 10_000
                                            assert rq["has_ocr_field"] is False
                                            assert rq["thinking"] == {"type": "disabled"}
                                            assert rq["max_tokens"] == 1024

                                    ns_to_first_action.append(env.first_send_ns - t0)
                                    ns_full_1action.append(t_end - t0)
                                    ns_recheck_phase.append(rc_ns_box[0])
                                    sample_req_meta = dict(server.requests[0])
                                    sample_win32_counts = {
                                        "total": sum(env.syscalls.values()),
                                        "breakdown": dict(sorted(env.syscalls.items())),
                                    }
                                    sample_getmsg_extra = env.getmessage_extra_args_seen
                                except Exception:
                                    errors += 1
                                finally:
                                    for leftover in pre_imgs:
                                        leftover.close()
                                    pre_imgs.clear()
                        await services.aclose()

                    res_bucket[model_id] = {
                        "uses_ocr": uses_ocr,
                        "time_to_first_action_0ms_human_loopback": _stats_ns(ns_to_first_action, errors=errors),
                        "full_1action_plus_done_turn": _stats_ns(ns_full_1action, errors=errors),
                        "recheck_inside_plan": _stats_ns(ns_recheck_phase, errors=errors),
                        "outbound_first_request": sample_req_meta,
                        "encode_frame_calls_per_run": round(encode_calls_total / max(1, runs), 2),
                        "preview_fetches_per_run": round(preview_fetches / max(1, runs), 2),
                        "win32_calls_1action_turn": sample_win32_counts,
                        "getmessagew_extra_args_seen": sample_getmsg_extra,
                    }
                out["flash_vs_text_end_to_end"][res_label] = res_bucket

            # 3.2 Lazy JPEG contract verification for text-only DeepSeek (deepseek-chat & deepseek-reasoner)
            # Case A: model immediately returns "done" -> encode_frame MUST be called 0 times!
            # Case B: model proposes click -> encode_frame MUST be called 0 times before _review
            #         and 1 time inside _review ONLY for local preview, 0 images sent over HTTP!
            lazy_results: dict[str, Any] = {}
            for model_id in ("deepseek-chat", "deepseek-reasoner"):
                with tempfile.TemporaryDirectory(prefix="astra_ds_lazy_") as tmp_dir:
                    services = AssistantServices(root=Path(tmp_dir))
                    services.profile["provider"] = "deepseek"
                    services.profile["model"] = model_id
                    env = FakeWin32Env(1920, 1080)
                    desk = build_fake_desktop(env)
                    services.pc.driver_factory = lambda: desk
                    enc_done = 0
                    enc_before_review = 0
                    enc_after_review = 0
                    in_action_review = False
                    orig_enc = pc_vision.encode_frame

                    def spy_enc_done(im):
                        nonlocal enc_done
                        enc_done += 1
                        return orig_enc(im)

                    def spy_enc_act(im):
                        nonlocal enc_before_review, enc_after_review
                        if in_action_review:
                            enc_after_review += 1
                        else:
                            enc_before_review += 1
                        return orig_enc(im)

                    # Case A: done immediately
                    server.reset(responses=['{"action":"done","text":"Ничего делать не нужно."}'])
                    pre_a = [img_1080.copy()]
                    with (
                        patch.object(services.keys, "require", return_value=TEST_KEY),
                        patch.object(ImageGrab, "grab", side_effect=lambda *_a, **_kw: pre_a.pop()),
                        patch.object(pc_vision, "encode_frame", side_effect=spy_enc_done),
                    ):
                        reply_a = await services.pc.run(
                            "проверь окно", services, services.thread_id,
                            lambda k, **p: services.pc.resolve(p["token"], 0) if k == "pc.review" else None,
                        )
                    req_a = dict(server.requests[0]) if server.requests else {}

                    # Case B: click -> preview -> deny (so only 1 action review happens)
                    server.reset(responses=['{"action":"click","x":400,"y":240}'])
                    pre_b = [img_1080.copy()]
                    review_count = 0
                    preview_ok = False

                    def emit_b(kind: str, **payload: Any) -> None:
                        nonlocal review_count, preview_ok, in_action_review
                        if kind == "pc.review":
                            review_count += 1
                            if review_count == 1:
                                # Consent to start task; next review will be action preview
                                in_action_review = True
                                services.pc.resolve(payload["token"], 0)
                            else:
                                b64 = services.pc.preview(payload["token"])
                                preview_ok = bool(b64 and len(b64) > 100)
                                services.pc.resolve(payload["token"], None)  # cancel at preview

                    with (
                        patch.object(services.keys, "require", return_value=TEST_KEY),
                        patch.object(ImageGrab, "grab", side_effect=lambda *_a, **_kw: pre_b.pop()),
                        patch.object(pc_vision, "encode_frame", side_effect=spy_enc_act),
                    ):
                        reply_b = await services.pc.run("нажми Сохранить", services, services.thread_id, emit_b)
                    req_b = dict(server.requests[0]) if server.requests else {}

                    lazy_results[model_id] = {
                        "done_only_encode_frame_calls": enc_done,
                        "done_only_http_has_image": req_a.get("has_image"),
                        "done_only_reply": reply_a,
                        "action_review_encode_calls_before_task_start": enc_before_review,
                        "action_review_encode_calls_for_local_preview": enc_after_review,
                        "action_review_preview_available": preview_ok,
                        "action_review_http_has_image": req_b.get("has_image"),
                        "action_review_denied_inputs_sent": len(env.events),
                        "action_review_reply": reply_b,
                        "contract_ok": (
                            enc_done == 0
                            and req_a.get("has_image") is False
                            and enc_before_review == 0
                            and enc_after_review == 1
                            and preview_ok is True
                            and req_b.get("has_image") is False
                            and len(env.events) == 0
                        ),
                    }
                    await services.aclose()
            out["lazy_jpeg_contract"] = lazy_results

            # 3.3 Cancel latency on hung HTTP stream (pre-TTFT and mid-stream)
            #     for deepseek-flash and deepseek-chat + hook-triggered cancel + direct propose check
            cancel_bucket: dict[str, Any] = {}
            for model_id in ("deepseek-flash", "deepseek-chat"):
                for hang_mode in ("hang_pre_ttft", "hang_mid_stream"):
                    ns_stop: list[int] = []
                    err_stop = 0
                    after_cancel = 0
                    leaked_conns = 0
                    with tempfile.TemporaryDirectory(prefix="astra_ds_hang_") as tmp_dir:
                        services = AssistantServices(root=Path(tmp_dir))
                        services.profile["provider"] = "deepseek"
                        services.profile["model"] = model_id
                        env = FakeWin32Env(1920, 1080)
                        desk = build_fake_desktop(env)
                        services.pc.driver_factory = lambda: desk
                        pre_imgs: list[Image.Image] = []

                        with (
                            patch.object(services.keys, "require", return_value=TEST_KEY),
                            patch.object(ImageGrab, "grab", side_effect=lambda *_a, **_kw: pre_imgs.pop()),
                        ):
                            for _ in range(12):
                                pre_imgs[:] = [img_1080.copy()]
                                env.reset_counters()
                                server.reset(responses=['{"action":"click","x":400,"y":240}'], mode=hang_mode)
                                task = asyncio.create_task(
                                    services.pc.run(
                                        "нажми кнопку", services, services.thread_id,
                                        lambda k, **p: services.pc.resolve(p["token"], 0) if k == "pc.review" else None,
                                    )
                                )
                                await asyncio.wait_for(server.in_hang.wait(), timeout=3.0)
                                env.cancel_event = services.pc._stop
                                t_sig = time.perf_counter_ns()
                                services.pc.stop()
                                reply = await task
                                t_done = time.perf_counter_ns()
                                rem = await server.wait_zero_connections(1.0)
                                leaked_conns += rem
                                after_cancel += env.actions_after_cancel_non_cleanup + len(env.events)
                                if reply != pc_control.STOPPED or rem != 0 or len(env.events) != 0:
                                    err_stop += 1
                                else:
                                    ns_stop.append(t_done - t_sig)
                        await services.aclose()

                    cancel_bucket[f"{model_id}_{hang_mode}"] = {
                        **_stats_ns(ns_stop, errors=err_stop),
                        "actions_after_cancel": after_cancel,
                        "leaked_server_connections": leaked_conns,
                    }

            # External hook mouse move during hung deepseek-flash stream
            ns_hook_hang: list[int] = []
            err_hook_hang = 0
            with tempfile.TemporaryDirectory(prefix="astra_ds_hook_") as tmp_dir:
                services = AssistantServices(root=Path(tmp_dir))
                services.profile["provider"] = "deepseek"
                services.profile["model"] = "deepseek-flash"
                env = FakeWin32Env(1920, 1080)
                desk = build_fake_desktop(env)
                services.pc.driver_factory = lambda: desk
                pre_imgs = []
                with (
                    patch.object(services.keys, "require", return_value=TEST_KEY),
                    patch.object(ImageGrab, "grab", side_effect=lambda *_a, **_kw: pre_imgs.pop()),
                ):
                    for _ in range(10):
                        pre_imgs[:] = [img_1080.copy()]
                        env.reset_counters()
                        server.reset(responses=['{"action":"click","x":400,"y":240}'], mode="hang_pre_ttft")
                        task = asyncio.create_task(
                            services.pc.run(
                                "нажми кнопку", services, services.thread_id,
                                lambda k, **p: services.pc.resolve(p["token"], 0) if k == "pc.review" else None,
                            )
                        )
                        await asyncio.wait_for(server.in_hang.wait(), timeout=3.0)
                        t_sig = env.inject_external_hook_event(kind=14, flags=0, tag=0)
                        reply = await task
                        t_done = time.perf_counter_ns()
                        rem = await server.wait_zero_connections(1.0)
                        if reply != pc_control.STOPPED or rem != 0 or len(env.events) != 0:
                            err_hook_hang += 1
                        else:
                            ns_hook_hang.append(t_done - t_sig)
                await services.aclose()
            cancel_bucket["deepseek-flash_hook_external_mouse_on_hung_stream"] = _stats_ns(
                ns_hook_hang, errors=err_hook_hang
            )

            # Defect probe (do NOT treat defect as pass!): direct pc_vision.propose()
            # with plain threading.Event cancel on a hung HTTP stream -> does NOT wake!
            with tempfile.TemporaryDirectory(prefix="astra_ds_prop_def_") as tmp_dir:
                services = AssistantServices(root=Path(tmp_dir), first_delta_timeout_s=0.15, delta_timeout_s=0.15)
                services.profile["provider"] = "deepseek"
                services.profile["model"] = "deepseek-flash"
                drv = FakeVisionDriver(1920, 1080)
                drv.push_frame(img_1080.copy())
                fr = pc_vision.observe(drv, TARGET_HWND, threading.Event(), text_only=False)
                server.reset(mode="hang_pre_ttft")
                cancel_plain = threading.Event()
                with patch.object(services.keys, "require", return_value=TEST_KEY):
                    task = asyncio.create_task(
                        pc_vision.propose(
                            services, services.thread_id, "deepseek", "deepseek-flash",
                            "кликни", fr, [], cancel_plain,
                        )
                    )
                    await asyncio.wait_for(server.in_hang.wait(), timeout=2.0)
                    t_sig = time.perf_counter_ns()
                    cancel_plain.set()
                    caught = ""
                    try:
                        await task
                    except BaseException as exc:
                        caught = f"{type(exc).__name__}: {exc}"
                    dt_ms = round((time.perf_counter_ns() - t_sig) / 1_000_000.0, 3)
                fr.image.close()
                await server.wait_zero_connections(1.0)
                await services.aclose()
            cancel_bucket["defect_probe_direct_propose_plain_event_on_150ms_timeout_hang"] = {
                "elapsed_ms_after_cancel_set": dt_ms,
                "raised": caught,
                "defect_still_present": dt_ms > 50.0,
            }
            out["cancel_on_hung_stream"] = cancel_bucket

            # 3.4 Safety invariants:
            # (a) Denied consent -> 0 HTTP calls, 0 captures, 0 inputs
            # (b) Ordinary chat (pc_mode=False) refuses images for deepseek-flash
            # (c) DeepSeek text model (deepseek-chat) refuses images even with pc_mode=True
            # (d) No automatic model switching
            safety_res: dict[str, Any] = {}
            with tempfile.TemporaryDirectory(prefix="astra_ds_safe_") as tmp_dir:
                services = AssistantServices(root=Path(tmp_dir))
                services.profile["provider"] = "deepseek"
                services.profile["model"] = "deepseek-flash"
                env = FakeWin32Env(1920, 1080)
                desk = build_fake_desktop(env)
                services.pc.driver_factory = lambda: desk
                server.reset()
                grab_calls = 0

                def trap_grab(*_a, **_kw):
                    nonlocal grab_calls
                    grab_calls += 1
                    return img_1080.copy()

                with (
                    patch.object(services.keys, "require", return_value=TEST_KEY),
                    patch.object(ImageGrab, "grab", side_effect=trap_grab),
                ):
                    reply_deny = await services.pc.run(
                        "нажми кнопку Сохранить", services, services.thread_id,
                        lambda k, **p: services.pc.resolve(p["token"], None) if k == "pc.review" else None,
                    )
                safety_res["consent_denied_flash"] = {
                    "reply": reply_deny,
                    "http_requests": len(server.requests),
                    "grab_calls": grab_calls,
                    "input_events": len(env.events),
                    "ok": len(server.requests) == 0 and grab_calls == 0 and len(env.events) == 0,
                }
                await services.aclose()

            # Check cloud_ai._request rejects images in ordinary chat for deepseek-flash
            # and in pc_mode for deepseek-chat / deepseek-reasoner
            tiny_jpg = b"\xff\xd8\xff\xe0" + b"\x00" * 32 + b"\xff\xd9"
            msg_with_img = [{"role": "user", "content": "опиши", "images": (tiny_jpg,)}]
            rejected_chat_flash = False
            try:
                cloud_ai._request("deepseek", "deepseek-flash", msg_with_img, pc_mode=False)
            except cloud_ai.CloudAIError as exc:
                rejected_chat_flash = exc.code == "messages"
            rejected_pc_chat = False
            try:
                cloud_ai._request("deepseek", "deepseek-chat", msg_with_img, pc_mode=True)
            except cloud_ai.CloudAIError as exc:
                rejected_pc_chat = exc.code == "messages"
            rejected_pc_reasoner = False
            try:
                cloud_ai._request("deepseek", "deepseek-reasoner", msg_with_img, pc_mode=True)
            except cloud_ai.CloudAIError as exc:
                rejected_pc_reasoner = exc.code == "messages"

            safety_res["image_gating"] = {
                "ordinary_chat_deepseek_flash_rejects_images": rejected_chat_flash,
                "pc_mode_deepseek_chat_rejects_images": rejected_pc_chat,
                "pc_mode_deepseek_reasoner_rejects_images": rejected_pc_reasoner,
                "ok": rejected_chat_flash and rejected_pc_chat and rejected_pc_reasoner,
            }
            out["safety_invariants"] = safety_res

        return out
    finally:
        await server.stop()


# ---------------------------------------------------------------------------
# Section 4: Exact Voice Scroll Isolation (no EnumWindows, OCR, net, or TTS wait)
# ---------------------------------------------------------------------------

def bench_voice_direct_scroll() -> dict[str, Any]:
    async def _run() -> dict[str, Any]:
        tts_delay_s = 0.25
        out: dict[str, Any] = {"tts_simulated_delay_ms": 250.0, "by_model": {}}
        for model_id in ("deepseek-flash", "deepseek-chat"):
            with tempfile.TemporaryDirectory(prefix="astra_ds_scroll_") as tmp_dir:
                services = AssistantServices(root=Path(tmp_dir))
                services.profile["provider"] = "deepseek"
                services.profile["model"] = model_id
                services.profile["volume"] = 100
                services.profile["wake_only"] = False

                core = _FakeCore()
                slow_tts = _SlowTTS(delay_s=tts_delay_s)
                pipe = Pipeline(core, _DummySTT(), slow_tts, services, _DummyMemory(),
                                fast_path=services.action, services=services)

                env = FakeWin32Env(1920, 1080, extra_windows=30)
                desk = build_fake_desktop(env, pre_register_target=False)
                services.pc.driver_factory = lambda: desk

                ocr_calls = 0
                cloud_calls = 0
                screenshot_calls = 0
                observe_calls = 0

                async def trap_ocr(*_a, **_kw):
                    nonlocal ocr_calls
                    ocr_calls += 1
                    raise AssertionError("OCR must not run on exact voice scroll")

                async def trap_cloud(*_a, **_kw):
                    nonlocal cloud_calls
                    cloud_calls += 1
                    raise AssertionError("Cloud/network must not run on exact voice scroll")
                    yield ""

                def trap_shot(*_a, **_kw):
                    nonlocal screenshot_calls
                    screenshot_calls += 1
                    raise AssertionError("Screenshot must not run on exact voice scroll")

                def trap_obs(*_a, **_kw):
                    nonlocal observe_calls
                    observe_calls += 1
                    raise AssertionError("pc_vision.observe must not run on exact voice scroll")

                services.cloud = CloudSession(stream_fn=trap_cloud)
                ns_first: list[int] = []
                ns_full_turn: list[int] = []
                errors = 0
                enum_windows_total = 0
                sample_syscalls: dict[str, Any] = {}

                with (
                    patch.object(attachments, "_ocr", side_effect=trap_ocr),
                    patch.object(attachments, "screenshot", side_effect=trap_shot),
                    patch.object(pc_vision, "observe", side_effect=trap_obs),
                    patch.object(psutil, "Process", side_effect=_FakePsutilProcess),
                ):
                    for i in range(15):
                        core.reset()
                        env.reset_counters()
                        t0 = time.perf_counter_ns()
                        await pipe.run(
                            f"vs-{model_id}-{i}",
                            i + 1,
                            text="Астра, ПК, прокрути вниз",
                            recognized_ms=0.0,
                            voice="xenia",
                        )
                        t_end = time.perf_counter_ns()
                        enum_windows_total += env.syscalls.get("EnumWindows", 0)
                        if (
                            env.first_send_ns is None
                            or (env.first_send_ns - t0) >= 150_000_000
                            or env.syscalls.get("EnumWindows", 0) != 0
                            or env.foreign_window_inputs != 0
                        ):
                            errors += 1
                        else:
                            ns_first.append(env.first_send_ns - t0)
                            ns_full_turn.append(t_end - t0)
                            sample_syscalls = {
                                "total": sum(env.syscalls.values()),
                                "EnumWindows": env.syscalls.get("EnumWindows", 0),
                                "GetForegroundWindow": env.syscalls.get("GetForegroundWindow", 0),
                                "SetThreadDpiAwarenessContext": env.syscalls.get("SetThreadDpiAwarenessContext", 0),
                                "GetAsyncKeyState": env.syscalls.get("GetAsyncKeyState", 0),
                                "SendInput": env.syscalls.get("SendInput", 0),
                            }
                out["by_model"][model_id] = {
                    "to_first_send_input": _stats_ns(ns_first, errors=errors),
                    "full_turn_including_250ms_tts": _stats_ns(ns_full_turn, errors=errors),
                    "tripwires": {
                        "enum_windows_calls": enum_windows_total,
                        "ocr_calls": ocr_calls,
                        "cloud_calls": cloud_calls,
                        "screenshot_calls": screenshot_calls,
                        "observe_calls": observe_calls,
                    },
                    "win32_calls_per_scroll": sample_syscalls,
                }
                await services.aclose()
        return out

    return asyncio.run(_run())


# ---------------------------------------------------------------------------
# Section 5: Up to 3 Confirmed Before/After Optimizations (no edits to app/,
#            100% equivalent target & cancel checks preserved)
# ---------------------------------------------------------------------------

def bench_top3_optimizations(img_1080: Image.Image, img_4k: Image.Image) -> dict[str, Any]:
    out: dict[str, Any] = {}

    # -----------------------------------------------------------------------
    # Optimization 1: Keep-alive aiohttp.ClientSession + single aiohttp import
    # across a 5-action DeepSeek PCControl._plan (6 HTTP POST requests).
    # Before: cloud_ai.stream() opens a new ClientSession + TCP socket +
    #         asyncio.to_thread(_aiohttp) on every single step.
    # After:  reuse one ClientSession (keep-alive) per PC task / CloudSession
    #         (1 TCP connection instead of 6, zero per-step to_thread import).
    # -----------------------------------------------------------------------
    async def _opt1_keepalive() -> dict[str, Any]:
        srv = FakeDeepSeekServer()
        await srv.start()
        try:
            r1080 = img_1080.copy()
            r1080.thumbnail((1440, 1440), Image.Resampling.BILINEAR)
            jpg = pc_vision.encode_frame(r1080)
            r1080.close()
            msgs_flash = [
                {"role": "system", "content": pc_vision._INSTRUCTION},
                {"role": "user", "content": '{"request":"тест","width":1440,"height":810,"executed":[]}',
                 "images": (jpg,)},
            ]
            msgs_chat = [
                {"role": "system", "content": pc_vision._INSTRUCTION},
                {"role": "user", "content": '{"request":"тест","width":1440,"height":810,"executed":[],"OCR [word,x,y]":[["Сохранить",120,60]]}'},
            ]
            res_opt1: dict[str, Any] = {}
            with (
                patch.dict(os.environ, {"ASTRA_OFFLINE": "0"}),
                patch.dict(cloud_ai._BASE, {"deepseek": srv.base_url}),
            ):
                for model_id, msgs in (("deepseek-flash", msgs_flash), ("deepseek-chat", msgs_chat)):
                    ns_before: list[int] = []
                    ns_after: list[int] = []
                    conns_before = 0
                    conns_after = 0

                    for _ in range(10):
                        # Before: 6 requests via current cloud_ai.stream()
                        srv.total_connections = 0
                        srv.reset(responses=['{"action":"click","x":400,"y":240}'], keep_alive=False)
                        t0 = time.perf_counter_ns()
                        for _step in range(6):
                            acc = []
                            async with aclosing(
                                cloud_ai.stream("deepseek", model_id, TEST_KEY, msgs, pc_mode=True)
                            ) as st:
                                async for tok in st:
                                    acc.append(tok)
                            assert "".join(acc) == '{"action":"click","x":400,"y":240}'
                        ns_before.append(time.perf_counter_ns() - t0)
                        conns_before = srv.total_connections

                        # After: 6 requests reusing one keep-alive aiohttp.ClientSession
                        srv.total_connections = 0
                        srv.reset(responses=['{"action":"click","x":400,"y":240}'], keep_alive=True)
                        t0 = time.perf_counter_ns()
                        timeout = aiohttp.ClientTimeout(total=180, connect=8, sock_connect=6, sock_read=60)
                        async with aiohttp.ClientSession(
                            timeout=timeout, trust_env=False, cookie_jar=aiohttp.DummyCookieJar(),
                            headers={"Accept-Encoding": "identity"}, auto_decompress=False,
                        ) as shared_session:
                            headers = cloud_ai._headers("deepseek", TEST_KEY)
                            headers["Accept"] = "text/event-stream"
                            for _step in range(6):
                                url, payload = cloud_ai._request("deepseek", model_id, msgs, pc_mode=True)
                                acc = []
                                async with shared_session.post(
                                    url, headers=headers, json=payload, allow_redirects=False
                                ) as resp:
                                    async for ev in cloud_ai._events(resp):
                                        tok, finished = cloud_ai._delta("deepseek", ev)
                                        if tok:
                                            acc.append(tok)
                                        if finished:
                                            break
                                assert "".join(acc) == '{"action":"click","x":400,"y":240}'
                        ns_after.append(time.perf_counter_ns() - t0)
                        conns_after = srv.total_connections

                    res_opt1[model_id] = {
                        "six_steps_before_new_session_each": _stats_ns(ns_before),
                        "six_steps_after_reused_keepalive_session": _stats_ns(ns_after),
                        "tcp_connections_per_6_steps_before": conns_before,
                        "tcp_connections_per_6_steps_after": conns_after,
                    }
            return res_opt1
        finally:
            await srv.stop()

    out["Opt1_keepalive_aiohttp_session_6_steps"] = asyncio.run(_opt1_keepalive())

    # -----------------------------------------------------------------------
    # Optimization 2: Cache WinRT OcrEngine + reuse asyncio.Runner in text-only
    # DeepSeek mode (attachments._ocr / pc_vision.observe(text_only=True)).
    # -----------------------------------------------------------------------
    try:
        from winrt.windows.globalization import Language
        from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
        from winrt.windows.media.ocr import OcrEngine
        from winrt.windows.storage.streams import DataWriter

        cached_engine = (
            OcrEngine.try_create_from_language(Language("ru"))
            or OcrEngine.try_create_from_user_profile_languages()
        )
        if cached_engine is not None:
            async def _fast_ocr(image: Image.Image) -> list[list[Any]]:
                writer = DataWriter()
                writer.write_bytes(image.convert("L").tobytes())
                with SoftwareBitmap(BitmapPixelFormat.GRAY8, *image.size) as bitmap:
                    bitmap.copy_from_buffer(writer.detach_buffer())
                    res = await cached_engine.recognize_async(bitmap)
                    return [
                        [word.text, round(box.x + box.width / 2), round(box.y + box.height / 2)]
                        for line in res.lines for word in line.words for box in [word.bounding_rect]
                    ][:500]

            resized = img_1080.copy()
            resized.thumbnail((1440, 1440), Image.Resampling.BILINEAR)
            ns_before_ocr: list[int] = []
            ns_after_ocr: list[int] = []
            w_b = w_a = None
            with asyncio.Runner() as runner:
                # Warm up once
                runner.run(_fast_ocr(resized))
                for _ in range(15):
                    t0 = time.perf_counter_ns()
                    w_b = asyncio.run(attachments._ocr(resized, positions=True))
                    ns_before_ocr.append(time.perf_counter_ns() - t0)

                    t0 = time.perf_counter_ns()
                    w_a = runner.run(_fast_ocr(resized))
                    ns_after_ocr.append(time.perf_counter_ns() - t0)
            resized.close()
            out["Opt2_cached_winrt_ocr_engine_and_runner"] = {
                "available": True,
                "results_identical": w_b == w_a,
                "words_count": len(w_b or []),
                "before_asyncio_run_new_engine": _stats_ns(ns_before_ocr),
                "after_cached_engine_and_runner": _stats_ns(ns_after_ocr),
            }
        else:
            out["Opt2_cached_winrt_ocr_engine_and_runner"] = {"available": False}
    except Exception as exc:
        out["Opt2_cached_winrt_ocr_engine_and_runner"] = {"available": False, "error": type(exc).__name__}

    # -----------------------------------------------------------------------
    # Optimization 3: Time-paced interruptible drag in pc_win_input.py:203-207
    # Current code still sleeps 12 x cancel.wait(0.004) -> ~186 ms on Windows
    # 15.6 ms timer tick; perf_counter()-paced drag finishes in ~48 ms with
    # identical per-point checks, instant cancel wakeup, and guaranteed LEFTUP.
    # -----------------------------------------------------------------------
    env_d = FakeWin32Env(1920, 1080)
    desk_d = build_fake_desktop(env_d)
    area = (0, 0, 1920, 1080)
    drag_act = {"action": "drag", "x": 120, "y": 120, "to_x": 760, "to_y": 540}

    def _drag_paced(d: pc_windows.WindowsDesktop, action: dict, hwnd: int, ar: tuple, cancel: threading.Event):
        d.check(hwnd, cancel)
        with pc_windows._physical_pixels(d.user):
            def guard(point=None):
                d.check(hwnd, cancel)
                if d._area(hwnd) != ar:
                    raise pc_commands.ControlError(pc_windows._CHANGED)
                if point is not None:
                    target = d.gui.WindowFromPoint(point)
                    if not target or d.gui.GetAncestor(target, 2) != hwnd:
                        raise pc_commands.ControlError("Точка перекрыта другим окном. Управление у вас.")
                pc_win_input._check(cancel)

            wi = d.input
            left, top, width, height = (wi.api.GetSystemMetrics(k) for k in (76, 77, 78, 79))

            def move(px: int, py: int) -> None:
                ev = wi._mouse(0xC001, pc_win_input._absolute(px, left, width),
                               pc_win_input._absolute(py, top, height))
                guard((px, py))
                wi._single(ev)
                if wi.api.GetCursorPos() != (px, py):
                    raise pc_commands.ControlError("Положение курсора изменилось. Управление у вас.")

            x, y, tx, ty = action["x"], action["y"], action["to_x"], action["to_y"]
            guard((tx, ty))
            move(x, y)
            guard((x, y))
            wi._single(wi._mouse(2))
            try:
                t_start = time.perf_counter()
                step = 1
                while step <= 12:
                    if cancel.wait(0.004):
                        raise InterruptedError
                    elapsed_s = time.perf_counter() - t_start
                    next_step = min(12, max(step, int(math.ceil((elapsed_s / 0.048) * 12))))
                    move(x + round((tx - x) * next_step / 12),
                         y + round((ty - y) * next_step / 12))
                    if next_step >= 12:
                        break
                    step = next_step + 1
            finally:
                wi._single(wi._mouse(MOUSEEVENTF_LEFTUP))

    ns_d_before: list[int] = []
    ns_d_after: list[int] = []
    for _ in range(10):
        env_d.reset_counters()
        t0 = time.perf_counter_ns()
        desk_d.perform(drag_act, TARGET_HWND, area, threading.Event())
        ns_d_before.append(time.perf_counter_ns() - t0)

        env_d.reset_counters()
        t0 = time.perf_counter_ns()
        _drag_paced(desk_d, drag_act, TARGET_HWND, area, threading.Event())
        ns_d_after.append(time.perf_counter_ns() - t0)

    out["Opt3_time_paced_interruptible_drag"] = {
        "before_12x_wait_4ms": _stats_ns(ns_d_before),
        "after_48ms_time_paced": _stats_ns(ns_d_after),
    }

    return out


# ---------------------------------------------------------------------------
# Main entrypoint
# ---------------------------------------------------------------------------

def main() -> None:
    sys.addaudithook(_safety_audit_hook)
    proc = psutil.Process()
    rss_start_mib = round(proc.memory_info().rss / (1024 * 1024), 2)
    t_all = time.perf_counter_ns()

    machine = collect_machine_info()

    frames = {
        "1080p_ru": make_labeled_window(1920, 1080, mode="ru"),
        "1080p_en": make_labeled_window(1920, 1080, mode="en"),
        "1080p_mixed": make_labeled_window(1920, 1080, mode="mixed"),
        "4k_ru": make_labeled_window(3840, 2160, mode="ru"),
        "4k_en": make_labeled_window(3840, 2160, mode="en"),
        "4k_mixed": make_labeled_window(3840, 2160, mode="mixed"),
    }

    try:
        ocr_bench = bench_winrt_ocr(frames)
        frame_prep = bench_flash_vs_ocr_frame_prep(frames["1080p_mixed"], frames["4k_mixed"])
        e2e_deepseek = asyncio.run(bench_end_to_end_deepseek(frames["1080p_mixed"], frames["4k_mixed"]))
        voice_scroll = bench_voice_direct_scroll()
        top3_opt = bench_top3_optimizations(frames["1080p_mixed"], frames["4k_mixed"])
    finally:
        for im in frames.values():
            im.close()

    gc.collect()
    rss_end_mib = round(proc.memory_info().rss / (1024 * 1024), 2)
    total_wall_s = round((time.perf_counter_ns() - t_all) / 1_000_000_000.0, 3)

    unverified_scenarios = [
        "Реальный WAN/TLS и инференс облачного API DeepSeek (https://api.deepseek.com/chat/completions) для deepseek-flash, deepseek-chat и deepseek-reasoner (заменены локальным 127.0.0.1 SSE-сервером без ключей).",
        "Реальные Win32 SendInput / SetWindowsHookExW(WH_KEYBOARD_LL, WH_MOUSE_LL) и переключение фокуса на живых окнах Windows (заменены поддельным драйвером).",
        "Реальный GDI/PrintWindow/DWM захват окна PIL.ImageGrab.grab(window=hwnd) при DPI 100%/125%/150% (заменён сгенерированными окнами 1920x1080 и 3840x2160 с русскими и английскими подписями).",
        "Реальный WinRT OCR на живых шрифтах сторонних приложений Windows (ClearType, сглаживание, тёмная тема, низкий контраст; здесь проверен реальный WinRT OcrEngine только на синтетических окнах Arial 1080p/4K).",
        "Реальное время реакции оператора на диалог согласия и предпросмотра pc.review в WebView2 Dashboard (исключено из вычислений).",
    ]

    report = {
        "benchmark": "astra_deepseek_pc_neon2",
        "scope": "local_only_loopback_http_synthetic_labeled_windows_real_winrt_ocr_fake_win32",
        "total_wall_s": total_wall_s,
        "process_rss_mib": {"start": rss_start_mib, "end": rss_end_mib},
        "machine": machine,
        "1_winrt_ocr_ru_en_benchmark": ocr_bench,
        "2_frame_preparation_and_recheck_flash_vs_text": frame_prep,
        "3_end_to_end_deepseek_loopback": e2e_deepseek,
        "4_exact_voice_scroll_isolation": voice_scroll,
        "5_top3_optimizations_before_after": top3_opt,
        "unverified_scenarios": unverified_scenarios,
    }
    print(json.dumps(report, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
