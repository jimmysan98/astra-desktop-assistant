"""Bounded dialogue history. Imported messages are text, never tool calls or system prompts."""
from __future__ import annotations

import re


MAX_TURNS = 8
QUESTION_LIMIT = 1400
ANSWER_LIMIT = 2300


def channel(mode):
    # Typed tasks, code and ordinary voice input are different ways of talking
    # in the same chat. Game history must not enter the personal context.
    return "game" if mode == "game" else "chat"


def clipped(text, limit):
    if len(text) <= limit:
        return text
    # Keep the most recent constraints and the end of a long answer too.
    tail = limit // 3
    return text[:limit - tail - 1] + "…" + text[-tail:]


def bounded_turn(question, answer):
    return clipped(question.strip(), QUESTION_LIMIT), clipped(answer.strip(), ANSWER_LIMIT)


def restore_pairs(history):
    if history is None:
        return {}
    if not isinstance(history, list) or len(history) > 2 * MAX_TURNS:
        raise ValueError("Слишком большой контекст чата.")
    recent = {}
    for row in history:
        if (not isinstance(row, dict) or set(row) != {"question", "answer", "scope"}
                or row["scope"] not in ("user", "game")
                or not all(isinstance(row[key], str) and 0 < len(row[key]) <= 5000 and
                           row[key].strip() and "\0" not in row[key] for key in ("question", "answer"))):
            raise ValueError("Повреждена история чата.")
        mode = channel(row["scope"])
        recent[mode] = (recent.get(mode, []) + [bounded_turn(row["question"], row["answer"])])[-MAX_TURNS:]
    return recent


_PRIOR = r"(?:прошл(?:ый|ом)|предыдущ(?:ий|ем)|последн(?:ий|ем))"
_RECALL_QUERY = re.compile(
    r"(?:(?:напомни|скажи|вспомни)(?: мне)?[, ]+)?(?:(?:ты помнишь|помнишь)[, ]+)?"
    r"(?:(?:что|о чем) я (?:тебя |у тебя |тебе |только что |раньше )?"
    r"(?:спрашивал|просил|говорил|сказал|написал|искал|спросил|попросил)а?"
    r"(?: у тебя| тебя| тебе)?(?: сделать)?(?: только что| раньше| до этого| в прошлый раз| перед этим| последним)?"
    r"|(?:какой (?:был )?|повтори )?(?:мой )?" + _PRIOR + r" (?:запрос|вопрос)"
    r"|что было в моем " + _PRIOR + r" (?:вопросе|запросе))"
)
_RECALL_ANSWER = re.compile(
    r"(?:(?:повтори|напомни)(?: мне)? (?:свой |твой )?(?:" + _PRIOR + r" )?ответ"
    r"|что ты (?:мне )?(?:сказала|ответила)(?: до этого| в прошлый раз)?)"
)


def recall(line, turns, enabled):
    key = " ".join(line.casefold().replace("ё", "е").strip(" ,.!?…").split())
    request = _RECALL_QUERY.fullmatch(key)
    reply = _RECALL_ANSWER.fullmatch(key)
    topics = key in {"о чем мы говорили", "что мы обсуждали", "напомни о чем мы говорили"}
    if not request and not reply and not topics:
        return None
    if not enabled:
        return "Память выключена в настройках общения."
    if not turns:
        return "В этом чате пока нет предыдущего запроса."
    if reply:
        return turns[-1][1]
    if topics:
        return "Последние вопросы в этом чате — " + " ".join(f"«{q}»" for q, _ in turns[-3:])
    return f"Ваш предыдущий запрос — «{turns[-1][0]}»."
