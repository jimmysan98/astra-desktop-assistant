"""Compare short Russian answers offline. Print actual output for human scoring."""

import argparse
from pathlib import Path
import os
import re
import statistics
import sys
from time import perf_counter


ROOT = Path(__file__).resolve().parents[1]
QUESTIONS = (
    "Кто был первым человеком в космосе?",
    "Какая столица Франции?",
    "Сколько дней в неделе?",
    "Какого цвета снег?",
    "Сколько будет 2+2?",
)
CURRENT = ("Ты Астра, голосовая помощница. Отвечай по-русски, в двух-трёх предложениях. "
           "Поддерживай беседу, отвечай коротко и естественно.")
SHORT = "Дай точный ответ на русском языке одной короткой фразой. Без пояснений."
ENGLISH = "Answer in Russian. Give only the shortest correct answer to the question. No explanation."
MODES = (
    ("ru-short", SHORT, None),
    ("en-short", ENGLISH, None),
    ("none", "", None),
    ("ru-min", "Ответь на русском языке одним словом или числом.", None),
    ("ru-careful", "Ответь на вопрос по-русски. Только точный ответ. Если не знаешь, скажи, что не знаешь.", None),
    ("ru-t02", SHORT, 0.2),
    ("current-greedy", CURRENT, None),
    ("current-sample", CURRENT, 0.7),
    ("brief", "Ответь кратко.", None),
    ("safe", "Ответь кратко. Если не знаешь, скажи «не знаю».", None),
    ("direct", "Ты отвечаешь на вопросы по-русски. Отвечай прямо и кратко.", None),
    ("en-safe", "Give a concise answer in Russian. If unsure, say you don't know.", None),
)


def offline(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto"}:
        raise RuntimeError("Benchmark forbids network access")


def normalize_asr(text):
    text = " ".join(text.split())
    if re.match(r"^(кто|что|где|како[йея]|какая|как|сколько|когда|почему|зачем|какого)\b", text, re.I):
        text = text.rstrip(" .!?") + "?"
    return text[:1].upper() + text[1:]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=float, default=205)
    parser.add_argument("--modes", nargs="+", choices=[m[0] for m in MODES])
    parser.add_argument("--asr", action="store_true", help="Use lower-case questions without punctuation")
    parser.add_argument("--normalize", action="store_true", help="Restore initial capital and question mark")
    parser.add_argument("--thinking", action="store_true")
    parser.add_argument("--tokens", type=int, default=32)
    args = parser.parse_args()
    start = perf_counter()
    deadline = start + args.seconds
    path = ROOT / "resources/models/Qwen3-0.6B"
    if not (path / "model.safetensors").is_file():
        raise SystemExit("Missing local Qwen3-0.6B weights")
    os.environ.update(ASTRA_OFFLINE="1", HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
                      HF_HUB_DISABLE_TELEMETRY="1", TOKENIZERS_PARALLELISM="false",
                      OMP_NUM_THREADS="2", MKL_NUM_THREADS="2", OPENBLAS_NUM_THREADS="2")
    sys.addaudithook(offline)
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer, TextStreamer, StoppingCriteria

    torch.set_num_threads(2)
    torch.set_num_interop_threads(1)
    tokenizer = AutoTokenizer.from_pretrained(path, local_files_only=True, trust_remote_code=False)
    model = AutoModelForCausalLM.from_pretrained(path, local_files_only=True, trust_remote_code=False,
                                                use_safetensors=True, dtype=torch.float32).eval()
    end_think = tokenizer.convert_tokens_to_ids("</think>")
    print(f"Loaded CPU fp32 in {perf_counter()-start:.2f}s, threads={torch.get_num_threads()}", flush=True)

    class TimeLimit(StoppingCriteria):
        def __call__(self, *_args, **_kwargs):
            return perf_counter() >= deadline

    class Timing(TextStreamer):
        first_token = first_text = None
        thinking = args.thinking

        def put(self, value):
            if not self.next_tokens_are_prompt and self.first_token is None:
                self.first_token = perf_counter()
            if not self.next_tokens_are_prompt and self.thinking:
                if value.item() == end_think:
                    self.thinking = False
                return
            super().put(value)

        def on_finalized_text(self, text, stream_end=False):
            if text.strip() and self.first_text is None:
                self.first_text = perf_counter()

    @torch.inference_mode()
    def run(prompt, question, temperature, budget):
        messages = [{"role": "system", "content": prompt}] if prompt else []
        messages.append({"role": "user", "content": question})
        torch.manual_seed(42)
        opts = dict(do_sample=temperature is not None, temperature=temperature,
                    top_p=0.8 if temperature else None, top_k=20 if temperature else None,
                    repetition_penalty=1.1 if temperature else 1.0)
        timer = Timing(tokenizer, skip_prompt=True, skip_special_tokens=True)
        t0 = perf_counter()
        text = tokenizer.apply_chat_template(messages, tokenize=False, add_generation_prompt=True,
                                             enable_thinking=args.thinking)
        tokens = tokenizer(text, return_tensors="pt", add_special_tokens=False)
        output = model.generate(**tokens, **opts, max_new_tokens=budget, streamer=timer,
                                stopping_criteria=[TimeLimit()])
        generated = output[0, tokens.input_ids.shape[1]:]
        visible = generated.tolist()
        if args.thinking:
            visible = visible[visible.index(end_think)+1:] if end_think in visible else []
        answer = tokenizer.decode(visible, skip_special_tokens=True).strip()
        end = perf_counter()
        finished = generated[-1].item() in model.generation_config.eos_token_id
        times = [(t - t0) * 1000 for t in (timer.first_token or end, timer.first_text or end, end)]
        return times, finished, answer

    run("", "Привет!", None, 2)  # Exclude first-operation setup from every mode.
    print("Times in ms: first token, first nonempty TextStreamer chunk, complete answer", flush=True)
    for name, prompt, temp in MODES:
        if args.modes and name not in args.modes:
            continue
        results = []
        print(f"\n{name}: {prompt}", flush=True)
        for i, question in enumerate(QUESTIONS, 1):
            if perf_counter() >= deadline:
                print("Time budget exhausted.", flush=True)
                return
            if args.asr:
                question = question.lower().rstrip("?").replace("2+2", "два плюс два")
            if args.normalize:
                question = normalize_asr(question)
            times, finished, answer = run(prompt, question, temp, args.tokens)
            results.append(times)
            print(i, *(round(t) for t in times), "EOS" if finished else "LIMIT", repr(answer), flush=True)
        print("median", *(round(statistics.median(c)) for c in zip(*results)),
              f"elapsed={perf_counter()-start:.1f}s", flush=True)


if __name__ == "__main__":
    main()
