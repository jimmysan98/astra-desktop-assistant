"""Pure synchronous Russian voice-command parsers (Vosk-oriented, whole-utterance).

No OS calls, no audio/network/model I/O, no background threads.
"""
from __future__ import annotations

import re


_MAX_INPUT_LEN = 256

# Reject any question, quote, arithmetic/range sign, slash, colon, semicolon,
# brackets, newlines, or control/code punctuation up front.
_FORBIDDEN_CHARS_RE = re.compile(
    r"""[?"'«»„“”‘’`+\-−–—/\\;:()\[\]{}<>=*@#$^~|\r\n]"""
)
# Only Russian Cyrillic, ASCII letters (for wake words like "astra"/"jarvis"),
# ASCII digits, spaces/tabs, commas, and '%' may remain after stripping one final '.'/'!'.
_ALLOWED_CHARS_RE = re.compile(r"^[а-яa-z0-9%, \t]+$")
# Digits stuck to letters (e.g., "5а", "v2") or '%' stuck on the wrong side ("5%5", "a%").
_BAD_STICKING_RE = re.compile(r"(?:[0-9][а-яa-z]|[а-яa-z][0-9]|%[0-9а-яa-z]|[а-яa-z]%)")
_DIGIT_0_100_RE = re.compile(r"^(?:0|[1-9][0-9]?|100)$")
_TOKEN_RE = re.compile(r"[а-яa-z0-9]+|%|,")

_WAKE_PREFIXES = frozenset({"эй", "слушай"})
_WAKE_WORDS = frozenset({"астра", "остра", "астро", "джарвис", "astra", "jarvis"})

_POLITE_SINGLE = frozenset({"пожалуйста"})
_POLITE_PAIRS = frozenset({
    ("будь", "добра"),
    ("будь", "добр"),
    ("будьте", "добры"),
})

_VERBS = frozenset({
    "поставь", "поставьте",
    "установи", "установите",
    "сделай", "сделайте",
    "выстави", "выставьте",
    "задай", "задайте",
})

_NOUNS_SINGLE = frozenset({"громкость", "звук"})
_NOUNS_PAIR = frozenset({
    ("уровень", "громкости"),
    ("уровень", "звука"),
})

_UNITS_PCT = frozenset({"%", "процент", "процента", "процентов"})
_ZERO_WORDS = frozenset({"ноль", "нуль"})

_UNIT_WORDS: dict[str, int] = {
    "один": 1,
    "одна": 1,
    "одно": 1,
    "одну": 1,
    "два": 2,
    "две": 2,
    "три": 3,
    "четыре": 4,
    "пять": 5,
    "шесть": 6,
    "семь": 7,
    "восемь": 8,
    "девять": 9,
}

_TEEN_WORDS: dict[str, int] = {
    "десять": 10,
    "одиннадцать": 11,
    "двенадцать": 12,
    "тринадцать": 13,
    "четырнадцать": 14,
    "пятнадцать": 15,
    "шестнадцать": 16,
    "семнадцать": 17,
    "восемнадцать": 18,
    "девятнадцать": 19,
}

_TEN_WORDS: dict[str, int] = {
    "двадцать": 20,
    "тридцать": 30,
    "сорок": 40,
    "пятьдесят": 50,
    "шестьдесят": 60,
    "семьдесят": 70,
    "восемьдесят": 80,
    "девяносто": 90,
}

_SPACE_TRANSLATE = str.maketrans({
    "\u00a0": " ",
    "\u202f": " ",
    "\u2009": " ",
    "ё": "е",
})


def _strip_leading_wake(tokens: list[str]) -> list[str]:
    """Strip an optional leading wake-word address and its single trailing comma."""
    idx = 0
    n = len(tokens)
    if n >= 2 and tokens[0] in _WAKE_PREFIXES:
        after_pref = 2 if (n >= 3 and tokens[1] == ",") else 1
        if after_pref < n and tokens[after_pref] in _WAKE_WORDS:
            idx = after_pref + 1
    elif n >= 1 and tokens[0] in _WAKE_WORDS:
        idx = 1

    if idx == 0:
        return tokens
    if idx < n and tokens[idx] == ",":
        idx += 1
    return tokens[idx:]


def _match_polite_at(tokens: list[str], start: int) -> int | None:
    """If a single polite phrase begins at ``start``, return the index after it."""
    n = len(tokens)
    if start + 2 <= n and (tokens[start], tokens[start + 1]) in _POLITE_PAIRS:
        return start + 2
    if start < n and tokens[start] in _POLITE_SINGLE:
        return start + 1
    return None


def _strip_single_polite(tokens: list[str]) -> list[str]:
    """Remove at most one polite phrase (with its adjacent parenthetical commas)."""
    n = len(tokens)
    if n == 0:
        return tokens

    # 1. Leading polite phrase: "пожалуйста, поставь громкость на 30"
    end = _match_polite_at(tokens, 0)
    if end is not None:
        if end < n and tokens[end] == ",":
            end += 1
        return tokens[end:]

    # 2. Trailing polite phrase: "громкость 30, пожалуйста" / "... будь добра"
    for width in (2, 1):
        start = n - width
        if start > 0 and _match_polite_at(tokens, start) == n:
            cut = start - 1 if (start >= 1 and tokens[start - 1] == ",") else start
            return tokens[:cut]

    # 3. Parenthetical polite phrase after verb ("поставь, пожалуйста, громкость на 30")
    #    or after noun ("громкость, пожалуйста, на 30") or noun+verb ("громкость поставь, пожалуйста, на 30").
    candidate_starts: list[int] = []
    if tokens[0] in _VERBS or tokens[0] in _NOUNS_SINGLE:
        candidate_starts.append(1)
    if n >= 2 and (
        (tokens[0] in _NOUNS_SINGLE and tokens[1] in _VERBS)
        or (tokens[0], tokens[1]) in _NOUNS_PAIR
    ):
        candidate_starts.append(2)

    for prefix_end in candidate_starts:
        p_start = prefix_end + 1 if (prefix_end < n and tokens[prefix_end] == ",") else prefix_end
        p_end = _match_polite_at(tokens, p_start)
        if p_end is not None:
            after = p_end + 1 if (p_end < n and tokens[p_end] == ",") else p_end
            return [*tokens[:prefix_end], *tokens[after:]]

    return tokens


def _consume_noun(tokens: list[str], pos: int) -> int | None:
    if pos + 2 <= len(tokens) and (tokens[pos], tokens[pos + 1]) in _NOUNS_PAIR:
        return pos + 2
    if pos < len(tokens) and tokens[pos] in _NOUNS_SINGLE:
        return pos + 1
    return None


def _parse_number_tokens(num_tokens: list[str]) -> int | None:
    """Parse an exact integer in 0..100 from 1 or 2 normalized tokens."""
    count = len(num_tokens)
    if count == 1:
        tok = num_tokens[0]
        if _DIGIT_0_100_RE.fullmatch(tok):
            return int(tok)
        if tok in _ZERO_WORDS:
            return 0
        if tok in _UNIT_WORDS:
            return _UNIT_WORDS[tok]
        if tok in _TEEN_WORDS:
            return _TEEN_WORDS[tok]
        if tok in _TEN_WORDS:
            return _TEN_WORDS[tok]
        if tok == "сто":
            return 100
        return None
    if count == 2:
        t1, t2 = num_tokens
        if t1 in _TEN_WORDS and t2 in _UNIT_WORDS:
            return _TEN_WORDS[t1] + _UNIT_WORDS[t2]
        return None
    return None


def _parse_number_and_optional_unit(tokens: list[str]) -> int | None:
    if not tokens:
        return None
    if tokens[-1] in _UNITS_PCT:
        num_tokens = tokens[:-1]
    else:
        num_tokens = tokens
    return _parse_number_tokens(num_tokens)


def parse_volume(text: str, *, allow_default_wake: bool = True) -> int | None:
    """Parse a complete Russian volume-set utterance into an integer in ``0..100``.

    Returns ``None`` for anything that is not an unambiguous, whole-utterance
    absolute volume command (including negations, questions, quotes, compound
    sentences, relative adjustments, fractions, ranges, and out-of-range numbers).
    """
    if not isinstance(text, str):
        return None
    raw = text.strip()
    if not raw or len(raw) > _MAX_INPUT_LEN:
        return None
    if _FORBIDDEN_CHARS_RE.search(raw):
        return None

    s = raw.casefold().translate(_SPACE_TRANSLATE)

    # Allow at most a single sentence-final '.' or '!'; reject internal '.'/'!' (fractions or multi-sentence).
    if s.endswith((".", "!")):
        s = s[:-1].rstrip()
        if not s:
            return None
    if "." in s or "!" in s:
        return None

    if not _ALLOWED_CHARS_RE.fullmatch(s):
        return None
    if _BAD_STICKING_RE.search(s):
        return None
    if s.count("%") > 1:
        return None

    tokens = _TOKEN_RE.findall(s)
    if not tokens or len(tokens) > 16:
        return None

    if allow_default_wake:
        tokens = _strip_leading_wake(tokens)
    tokens = _strip_single_polite(tokens)
    # Any remaining comma (e.g. "5,5", "двадцать, пять", "30, 50") is invalid syntax.
    if len(tokens) < 2 or "," in tokens:
        return None

    # Pattern 1: [verb?] <noun> [на?] <number> [%|процент(а|ов)?]
    pos = 1 if tokens[0] in _VERBS else 0
    after_noun = _consume_noun(tokens, pos)
    if after_noun is not None:
        rest = tokens[after_noun:]
        if rest and rest[0] == "на":
            rest = rest[1:]
        val = _parse_number_and_optional_unit(rest)
        if val is not None:
            return val

    # Pattern 2: <noun> <verb> [на?] <number> [%|процент(а|ов)?]
    after_noun = _consume_noun(tokens, 0)
    if after_noun is not None and after_noun < len(tokens) and tokens[after_noun] in _VERBS:
        rest = tokens[after_noun + 1:]
        if rest and rest[0] == "на":
            rest = rest[1:]
        val = _parse_number_and_optional_unit(rest)
        if val is not None:
            return val

    # Pattern 3: <verb> на <number> [%|процент(а|ов)?] <noun>
    if len(tokens) >= 4 and tokens[0] in _VERBS and tokens[1] == "на":
        if len(tokens) >= 5 and (tokens[-2], tokens[-1]) in _NOUNS_PAIR:
            val = _parse_number_and_optional_unit(tokens[2:-2])
            if val is not None:
                return val
        if tokens[-1] in _NOUNS_SINGLE:
            val = _parse_number_and_optional_unit(tokens[2:-1])
            if val is not None:
                return val

    return None
