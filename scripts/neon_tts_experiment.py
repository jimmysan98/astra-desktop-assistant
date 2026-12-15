"""Sprint 1.3 cold-TTS latency experiment (isolated child processes, loopback-only, bit-exact voice check).

Measures latency reduction strategies for cold Silero TTS (v5_6_ru.pt) WITHOUT:
- preloading chat LLM (ASTRA_PRELOAD_CHAT=0, asserting 'transformers' not loaded),
- generating external network traffic (loopback-only sys.addaudithook), or
- degrading voice quality (verifying byte-for-byte SHA-256 PCM identity against baseline).

Each experiment runs inside a clean subprocess on ASTRA_TORCH_THREADS=2 so Torch import,
TorchScript package deserialization, and first-call JIT trace state are genuinely cold.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from unittest.mock import patch

import psutil

ROOT = Path(__file__).resolve().parents[1]
_LOOPBACK_HOSTS = {"127.0.0.1", "::1", "localhost", "", None}

TEST_PHRASE = "Привет, Астра, проверь состояние системы."
WARM_PHRASE = "Система работает стабильно и без ошибок."
LONG_PHRASE = "Привет, Астра, я проверила локальные модули, память в норме и задержки минимальны."


def _loopback_only_audit(event: str, args: tuple) -> None:
    if event == "socket.getaddrinfo":
        host = args[0]
        if isinstance(host, bytes):
            host = host.decode("ascii", errors="ignore")
        if host not in _LOOPBACK_HOSTS:
            raise AssertionError(f"Outbound DNS lookup forbidden: {host!r}")
    elif event in ("socket.connect", "socket.sendto"):
        addr = args[1]
        if isinstance(addr, tuple) and addr:
            host = addr[0]
            if isinstance(host, bytes):
                host = host.decode("ascii", errors="ignore")
            if host not in _LOOPBACK_HOSTS:
                raise AssertionError(f"Outbound socket traffic forbidden: {event} -> {host!r}")


def _rss_mib() -> float:
    p = psutil.Process()
    return round(sum(proc.memory_info().rss for proc in [p, *p.children(recursive=True)]) / (1024 * 1024), 2)


def _run_mode(mode: str, llm_ttft_ms: int) -> dict:
    if str(ROOT.parent) not in sys.path:
        sys.path.insert(0, str(ROOT.parent))

    from astra_assistant.app.providers import tts as tts_mod
    from astra_assistant.app.providers.russian import normalize_russian
    from astra_assistant.app.providers.tts import SpeechSynthesizer

    # Ensure transformers/chat model never loads in any TTS experiment
    def _assert_no_chat() -> None:
        assert "transformers" not in sys.modules, "transformers/chat unexpectedly imported in voice experiment!"

    async def _collect_with_ttfa(synth: SpeechSynthesizer, phrase: str) -> tuple[float, float, float, str, int]:
        t0 = time.perf_counter()
        ttfa_ms: float | None = None
        first_chunk_ts: float | None = None
        pcm = bytearray()
        async for chunk in synth.synthesize_stream(phrase, "neutral", "xenia"):
            if ttfa_ms is None:
                first_chunk_ts = time.perf_counter()
                ttfa_ms = round((first_chunk_ts - t0) * 1000.0, 2)
            pcm.extend(chunk.pcm)
        end_ts = time.perf_counter()
        total_ms = round((end_ts - t0) * 1000.0, 2)
        digest = hashlib.sha256(pcm).hexdigest()
        return ttfa_ms or total_ms, first_chunk_ts or end_ts, total_ms, digest, len(pcm)

    async def _run_async() -> dict:
        rss_idle = _rss_mib()
        synth = SpeechSynthesizer()

        if mode == "baseline":
            # Cold call on demand when sentence arrives
            t0 = time.perf_counter()
            ttfa, _fts, total, digest, nbytes = await _collect_with_ttfa(synth, TEST_PHRASE)
            warm_ttfa, _wfts, warm_total, _, _ = await _collect_with_ttfa(synth, WARM_PHRASE)
            _assert_no_chat()
            return {
                "mode": mode,
                "perceived_post_llm_ttfa_ms": ttfa,
                "post_llm_total_ms": total,
                "standalone_tts_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                "warm_ttfa_ms": warm_ttfa,
                "warm_total_ms": warm_total,
                "idle_pre_turn_rss_mib": rss_idle,
                "loaded_rss_mib": _rss_mib(),
                "sha256": digest,
                "pcm_bytes": nbytes,
                "transformers_loaded": False,
            }

        if mode == "jit_1word_prewarm":
            # Voice-only prewarm at startup with single minimal JIT token ("да"), 0 chat loaded
            t_warm0 = time.perf_counter()
            await asyncio.to_thread(synth._synthesize, "silero", "да", "neutral", "xenia")
            warmup_ms = round((time.perf_counter() - t_warm0) * 1000.0, 2)
            rss_prewarmed = _rss_mib()
            ttfa, _fts, total, digest, nbytes = await _collect_with_ttfa(synth, TEST_PHRASE)
            warm_ttfa, _wfts, warm_total, _, _ = await _collect_with_ttfa(synth, WARM_PHRASE)
            _assert_no_chat()
            return {
                "mode": mode,
                "warmup_cost_ms": warmup_ms,
                "perceived_post_llm_ttfa_ms": ttfa,
                "post_llm_total_ms": total,
                "warm_ttfa_ms": warm_ttfa,
                "warm_total_ms": warm_total,
                "idle_pre_turn_rss_mib": rss_prewarmed,
                "loaded_rss_mib": _rss_mib(),
                "sha256": digest,
                "pcm_bytes": nbytes,
                "transformers_loaded": False,
            }

        if mode == "current_2phrase_prewarm":
            # Compare against existing SpeechSynthesizer.warmup("xenia") which synthesizes "Готово." and "Слушаю."
            t_warm0 = time.perf_counter()
            await synth.warmup("xenia")
            warmup_ms = round((time.perf_counter() - t_warm0) * 1000.0, 2)
            rss_prewarmed = _rss_mib()
            ttfa, _fts, total, digest, nbytes = await _collect_with_ttfa(synth, TEST_PHRASE)
            _assert_no_chat()
            return {
                "mode": mode,
                "warmup_cost_ms": warmup_ms,
                "perceived_post_llm_ttfa_ms": ttfa,
                "post_llm_total_ms": total,
                "idle_pre_turn_rss_mib": rss_prewarmed,
                "loaded_rss_mib": _rss_mib(),
                "sha256": digest,
                "pcm_bytes": nbytes,
                "transformers_loaded": False,
            }

        if mode == "torch_standby":
            # Pre-import only torch at standby (~low RSS), load Silero & run on first phrase
            t_imp = time.perf_counter()
            import torch  # noqa: F401
            torch_import_ms = round((time.perf_counter() - t_imp) * 1000.0, 2)
            rss_standby = _rss_mib()
            ttfa, _fts, total, digest, nbytes = await _collect_with_ttfa(synth, TEST_PHRASE)
            _assert_no_chat()
            return {
                "mode": mode,
                "torch_standby_cost_ms": torch_import_ms,
                "perceived_post_llm_ttfa_ms": ttfa,
                "post_llm_total_ms": total,
                "idle_pre_turn_rss_mib": rss_standby,
                "loaded_rss_mib": _rss_mib(),
                "sha256": digest,
                "pcm_bytes": nbytes,
                "transformers_loaded": False,
            }

        if mode == "speculative_overlap":
            # Wait 0 idle RAM beforehand! Launch 1-word Silero JIT warm at t=0 concurrently
            # with simulated LLM TTFT (cloud ~1200ms / reasoning ~2500ms / local cold ~4500ms),
            # then synthesize TEST_PHRASE as soon as first clause is ready.
            t_turn0 = time.perf_counter()

            async def _warm_bg() -> float:
                t0 = time.perf_counter()
                await asyncio.to_thread(synth._synthesize, "silero", "да", "neutral", "xenia")
                return round((time.perf_counter() - t0) * 1000.0, 2)

            warm_task = asyncio.create_task(_warm_bg())
            await asyncio.sleep(llm_ttft_ms / 1000.0)
            t_clause_ready = time.perf_counter()
            warm_ms = await warm_task  # Finish remaining part of warm if LLM beat it, else already ready!
            _ttfa_since, first_chunk_ts, _tot_since, digest, nbytes = await _collect_with_ttfa(synth, TEST_PHRASE)
            post_llm_ttfa = round((first_chunk_ts - t_clause_ready) * 1000.0, 2)
            post_llm_total = round((time.perf_counter() - t_clause_ready) * 1000.0, 2)
            _assert_no_chat()
            return {
                "mode": f"{mode}_{llm_ttft_ms}ms",
                "llm_ttft_ms": llm_ttft_ms,
                "bg_warm_ms": warm_ms,
                "perceived_post_llm_ttfa_ms": post_llm_ttfa,
                "post_llm_total_ms": post_llm_total,
                "total_turn_wall_ms": round((time.perf_counter() - t_turn0) * 1000.0, 2),
                "idle_pre_turn_rss_mib": rss_idle,
                "loaded_rss_mib": _rss_mib(),
                "sha256": digest,
                "pcm_bytes": nbytes,
                "transformers_loaded": False,
            }

        if mode in {"runtime_baseline_2500ms", "runtime_speculative_overlap_2500ms"}:
            # Multi-process LocalInference worker reality check (IPC + spawn overhead overlapped with 2500ms LLM TTFT)
            from astra_assistant.app.inference import LocalInference

            loc = LocalInference(idle_seconds=60)
            try:
                t_turn0 = time.perf_counter()
                if mode == "runtime_speculative_overlap_2500ms":
                    warm_task = asyncio.create_task(loc.warmup("xenia"))
                else:
                    warm_task = None
                await asyncio.sleep(llm_ttft_ms / 1000.0)
                t_clause_ready = time.perf_counter()
                if warm_task is not None:
                    await warm_task
                pcm = bytearray()
                first_chunk_ts: float | None = None
                async for chunk in loc.synthesize_stream(TEST_PHRASE, "neutral", "xenia"):
                    if first_chunk_ts is None:
                        first_chunk_ts = time.perf_counter()
                    pcm.extend(chunk.pcm)
                end_ts = time.perf_counter()
                loaded_rss = _rss_mib()
                _assert_no_chat()
                return {
                    "mode": mode,
                    "llm_ttft_ms": llm_ttft_ms,
                    "perceived_post_llm_ttfa_ms": round(((first_chunk_ts or end_ts) - t_clause_ready) * 1000.0, 2),
                    "post_llm_total_ms": round((end_ts - t_clause_ready) * 1000.0, 2),
                    "total_turn_wall_ms": round((end_ts - t_turn0) * 1000.0, 2),
                    "idle_pre_turn_rss_mib": rss_idle,
                    "loaded_rss_mib": loaded_rss,
                    "sha256": hashlib.sha256(pcm).hexdigest(),
                    "pcm_bytes": len(pcm),
                    "transformers_loaded": False,
                }
            finally:
                await loc.close(shutdown=True)

        if mode == "short_clause_split":
            # Measure warm vs baseline on LONG_PHRASE when first comma pause triggers early TTS synthesis (<=32 chars)
            await asyncio.to_thread(synth._synthesize, "silero", "да", "neutral", "xenia")
            ttfa_single, _sfts, total_single, dig_single, bytes_single = await _collect_with_ttfa(synth, LONG_PHRASE)

            # Split on first comma after >= 12 chars
            cut = LONG_PHRASE.find(",", 12) + 1
            c1, c2 = LONG_PHRASE[:cut].strip(), LONG_PHRASE[cut:].strip()
            t0 = time.perf_counter()
            pcm_split = bytearray()
            ttfa_split = None
            for part in (c1, c2):
                async for ch in synth.synthesize_stream(part, "neutral", "xenia"):
                    if ttfa_split is None:
                        ttfa_split = round((time.perf_counter() - t0) * 1000.0, 2)
                    pcm_split.extend(ch.pcm)
            total_split = round((time.perf_counter() - t0) * 1000.0, 2)
            _assert_no_chat()
            return {
                "mode": mode,
                "single_clause_warm_ttfa_ms": ttfa_single,
                "single_clause_warm_total_ms": total_single,
                "split_clause_warm_ttfa_ms": ttfa_split,
                "split_clause_warm_total_ms": total_split,
                "single_sha256": dig_single,
                "split_sha256": hashlib.sha256(pcm_split).hexdigest(),
                "bit_identical": dig_single == hashlib.sha256(pcm_split).hexdigest(),
                "single_bytes": bytes_single,
                "split_bytes": len(pcm_split),
                "transformers_loaded": False,
            }

        if mode == "neg_nojit":
            t0 = time.perf_counter()
            import torch
            torch._C._jit_set_profiling_executor(False)
            _ttfa, first_ts, _total, digest, nbytes = await _collect_with_ttfa(synth, TEST_PHRASE)
            end_ts = time.perf_counter()
            _assert_no_chat()
            return {
                "mode": mode,
                "perceived_post_llm_ttfa_ms": round((first_ts - t0) * 1000.0, 2),
                "post_llm_total_ms": round((end_ts - t0) * 1000.0, 2),
                "loaded_rss_mib": _rss_mib(),
                "sha256": digest,
                "pcm_bytes": nbytes,
                "transformers_loaded": False,
            }

        if mode == "neg_no_stress_homo":
            # Check negative control: disabling put_stress_homo/put_yo_homo on cold first phrase
            norm_text = normalize_russian(TEST_PHRASE, silero=True)
            t0 = time.perf_counter()
            model = await asyncio.to_thread(synth._load, "silero")
            import torch
            with torch.inference_mode():
                audio = await asyncio.to_thread(
                    model.apply_tts, text=norm_text, speaker="xenia", sample_rate=24000,
                    put_accent=False, put_yo=False, put_stress_homo=False, put_yo_homo=False
                )
            total = round((time.perf_counter() - t0) * 1000.0, 2)
            pcm = audio.detach().reshape(-1).float().clamp(-1, 1).mul(32767).round().short().cpu().numpy().astype("<i2", copy=False).tobytes()
            _assert_no_chat()
            return {
                "mode": mode,
                "perceived_post_llm_ttfa_ms": total,
                "post_llm_total_ms": total,
                "loaded_rss_mib": _rss_mib(),
                "sha256": hashlib.sha256(pcm).hexdigest(),
                "pcm_bytes": len(pcm),
                "transformers_loaded": False,
            }

        raise ValueError(f"Unknown mode: {mode}")

    with patch.dict(os.environ, {
        "ASTRA_OFFLINE": "1",
        "ASTRA_ALLOW_CLOUD": "0",
        "ASTRA_LLM": "local",
        "ASTRA_TTS": "silero",
        "ASTRA_DEVICE": "cpu",
        "ASTRA_TORCH_THREADS": "2",
        "ASTRA_PRELOAD_CHAT": "0",
    }):
        return asyncio.run(_run_async())


def _run_parent() -> int:
    jobs = [
        ("baseline", 0),
        ("current_2phrase_prewarm", 0),
        ("jit_1word_prewarm", 0),
        ("torch_standby", 0),
        ("speculative_overlap", 1200),
        ("speculative_overlap", 2500),
        ("speculative_overlap", 5500),
        ("runtime_baseline_2500ms", 2500),
        ("runtime_speculative_overlap_2500ms", 2500),
        ("short_clause_split", 0),
        ("neg_nojit", 0),
        ("neg_no_stress_homo", 0),
    ]
    rows = []
    for mode, ttft in jobs:
        env = os.environ.copy()
        env.update(
            ASTRA_OFFLINE="1",
            ASTRA_ALLOW_CLOUD="0",
            ASTRA_LLM="local",
            ASTRA_TTS="silero",
            ASTRA_DEVICE="cpu",
            ASTRA_PRELOAD_CHAT="0",
            ASTRA_PRELOAD_VOICE="0",
            ASTRA_TORCH_THREADS="2",
            OMP_NUM_THREADS="2",
            MKL_NUM_THREADS="2",
            OPENBLAS_NUM_THREADS="2",
            NUMEXPR_NUM_THREADS="2",
            HF_HUB_OFFLINE="1",
            TRANSFORMERS_OFFLINE="1",
        )
        env.pop("ASTRA_SILERO_MODEL", None)
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", str(Path(__file__).resolve()), "--worker", "--mode", mode, "--llm-ttft-ms", str(ttft)],
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if proc.returncode != 0:
            print(f"[FAIL {mode}/{ttft}] stderr:\n{proc.stderr}\nstdout:\n{proc.stdout}", file=sys.stderr)
            return proc.returncode or 1
        data = None
        for line in proc.stdout.splitlines():
            if line.startswith("EXP_JSON:"):
                data = json.loads(line[len("EXP_JSON:"):])
        assert data is not None, f"Missing EXP_JSON for {mode}"
        rows.append(data)

    baseline = next(r for r in rows if r["mode"] == "baseline")
    base_sha = baseline["sha256"]

    print("\n=== NEON SPRINT 1.3 COLD TTS PROTOTYPE EXPERIMENT (THREADS=2, PRELOAD_CHAT=0) ===")
    print(f"Baseline sha256: {base_sha[:16]}... ({baseline['pcm_bytes']} B), transformers_loaded=False across all runs")
    hdr = f"{'Strategy':<35} | {'Post-LLM TTFA':>13} | {'Post-LLM Tot':>12} | {'Idle RSS':>9} | {'Loaded RSS':>10} | {'Voice Exact':>11} | {'Speedup TTFA':>12}"
    print(hdr)
    print("-" * len(hdr))
    for r in rows:
        if r["mode"] == "short_clause_split":
            continue
        r["voice_identical"] = (r["sha256"] == base_sha)
        ttfa = r["perceived_post_llm_ttfa_ms"]
        speedup = round(baseline["perceived_post_llm_ttfa_ms"] / max(0.1, ttfa), 2)
        idle_rss = r.get("idle_pre_turn_rss_mib", 0.0)
        print(
            f"{r['mode']:<35} | "
            f"{ttfa:>11.1f}ms | "
            f"{r['post_llm_total_ms']:>10.1f}ms | "
            f"{idle_rss:>7.1f}M | "
            f"{r['loaded_rss_mib']:>8.1f}M | "
            f"{str(r['voice_identical']):>11} | "
            f"{speedup:>11.2f}x"
        )
    split_row = next(r for r in rows if r["mode"] == "short_clause_split")
    print(
        f"\nClause split (warm 68ch): single TTFA={split_row['single_clause_warm_ttfa_ms']}ms -> "
        f"comma-split TTFA={split_row['split_clause_warm_ttfa_ms']}ms (bit_identical={split_row['bit_identical']}, note prosody boundary)"
    )
    print("\nFULL_EXP_JSON:" + json.dumps(rows, ensure_ascii=False))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Sprint 1.3 cold Silero TTS speedup experiment")
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--mode", default="")
    parser.add_argument("--llm-ttft-ms", type=int, default=0)
    args = parser.parse_args()

    sys.addaudithook(_loopback_only_audit)
    if args.worker:
        res = _run_mode(args.mode, args.llm_ttft_ms)
        print("EXP_JSON:" + json.dumps(res, ensure_ascii=False), flush=True)
        return 0
    return _run_parent()


if __name__ == "__main__":
    raise SystemExit(main())
