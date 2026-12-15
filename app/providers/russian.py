"""Russian speech forms for the short clauses delivered by the pipeline."""

import re


_SMALL = "ноль один два три четыре пять шесть семь восемь девять десять одиннадцать двенадцать тринадцать четырнадцать пятнадцать шестнадцать семнадцать восемнадцать девятнадцать".split()
_TENS = ("", "", "двадцать", "тридцать", "сорок", "пятьдесят", "шестьдесят", "семьдесят", "восемьдесят", "девяносто")
_HUNDREDS = ("", "сто", "двести", "триста", "четыреста", "пятьсот", "шестьсот", "семьсот", "восемьсот", "девятьсот")
_SCALES = (
    ("", "", ""),
    ("тысяча", "тысячи", "тысяч"),
    ("миллион", "миллиона", "миллионов"),
    ("миллиард", "миллиарда", "миллиардов"),
    ("триллион", "триллиона", "триллионов"),
)
_STRESS = {
    "астра": "+астра", "готово": "гот+ово", "готова": "гот+ова",
    "звонит": "звон+ит", "включи": "включ+и", "выключи": "в+ыключи",
    "запусти": "запуст+и", "открой": "откр+ой", "закрой": "закр+ой",
}
_UNITS = {
    "%": ("процент", "процента", "процентов"),
    "°с": ("градус", "градуса", "градусов"),
    "гб": ("гигабайт", "гигабайта", "гигабайт"),
    "мб": ("мегабайт", "мегабайта", "мегабайт"),
    "кб": ("килобайт", "килобайта", "килобайт"),
    "ггц": ("гигагерц", "гигагерца", "гигагерц"),
    "мгц": ("мегагерц", "мегагерца", "мегагерц"),
    "мс": ("миллисекунда", "миллисекунды", "миллисекунд"),
    "мин": ("минута", "минуты", "минут"),
    "сек": ("секунда", "секунды", "секунд"),
}
_UNIT_ALIASES = {"°c": "°с", "gb": "гб", "mb": "мб", "kb": "кб", "ghz": "ггц", "mhz": "мгц", "ms": "мс"}
_NUMBER = re.compile(
    r"(?<!\w)([+\-−]?)([0-9]+)(?:[.,]([0-9]+))?(?:\s*("
    + "|".join(_UNITS | _UNIT_ALIASES) + r"))?(?!\w)", re.I,
)
_CLOCK = re.compile(r"(?<![\w:])([01]?[0-9]|2[0-3]):([0-5][0-9])(?::([0-5][0-9]))?(?![\w:])")
_VOWEL = r"([аеёиоуыэюя])"
_NAMES = {
    "astra": "астра", "jarvis": "джарвис", "hello": "хэллоу", "windows": "виндоус",
    "edge": "эдж", "chrome": "хром", "firefox": "файрфокс", "youtube": "ютуб",
    "discord": "дискорд", "telegram": "телеграм", "spotify": "спотифай", "steam": "стим",
    "dota": "дота", "wi-fi": "вай фай", "wifi": "вай фай", "bluetooth": "блютус",
    "cpu": "процессора", "gpu": "видеокарты", "ram": "оперативной памяти",
    "vram": "видеопамяти", "fps": "эф пи эс", "ai": "эй ай", "gpt": "джи пи ти",
    "openai": "оупен эй ай", "chatgpt": "чат джи пи ти", "gemini": "джемини",
    "github": "гитхаб", "python": "пайтон", "rust": "раст", "code": "код",
    "c++": "си плюс плюс", "c#": "си шарп", "linux": "линукс", "nvidia": "энвидиа",
}
_LETTERS = dict(zip("abcdefghijklmnopqrstuvwxyz",
                    "эй би си ди и эф джи эйч ай джей кей эл эм эн оу пи кью ар эс ти ю ви дабл-ю икс уай зет".split()))
_LATIN = str.maketrans(dict(zip("abcdefghijklmnopqrstuvwxyz",
                               "а б к д е ф г х и дж к л м н о п к р с т у в в кс и з".split())))


def _form(n: int, forms: tuple[str, str, str]) -> str:
    if 11 <= n % 100 <= 14:
        return forms[2]
    return forms[0 if n % 10 == 1 else 1 if 2 <= n % 10 <= 4 else 2]


def _cardinal(digits: str, feminine: bool = False) -> str:
    if digits.startswith("0") or len(digits) > 15:
        return " ".join(_SMALL[int(d)] for d in digits)
    parts = []
    n = int(digits)
    for i, scale in enumerate(_SCALES):
        n, group = divmod(n, 1000)
        if not group:
            continue
        hundreds, units = divmod(group, 100)
        words = [_HUNDREDS[hundreds]]
        if units >= 20:
            tens, units = divmod(units, 10)
            words.append(_TENS[tens])
        if units:
            if (i == 1 or (i == 0 and feminine)) and units in (1, 2):
                words.append("одна" if units == 1 else "две")
            else:
                words.append(_SMALL[units])
        words.append(_form(group, scale))
        parts.append(" ".join(filter(None, words)))
    return " ".join(reversed(parts))


def _number(match: re.Match) -> str:
    sign, digits, fraction, unit = match.groups()
    unit = (unit or "").lower()
    unit = _UNIT_ALIASES.get(unit, unit)
    whole = int(digits[-2:])
    words = {"+": "плюс ", "-": "минус ", "−": "минус ", "": ""}[sign]
    if fraction and len(fraction) <= 3:
        singular, plural = (("десятая", "десятых"), ("сотая", "сотых"), ("тысячная", "тысячных"))[len(fraction) - 1]
        words += _cardinal(digits, True) + " " + _form(whole, ("целая", "целых", "целых"))
        words += " " + _cardinal(str(int(fraction)), True) + " " + _form(int(fraction), (singular, plural, plural))
    elif fraction:
        words += _cardinal(digits)
        words += " запятая " + _cardinal(fraction)
    else:
        words += _cardinal(digits, unit in {"мин", "сек", "мс"})
    if unit:
        words += " " + (_UNITS[unit][1] if fraction else _form(whole, _UNITS[unit]))
    return words


def _clock(match: re.Match) -> str:
    hour, minute, second = match.groups()
    hours = _cardinal(str(int(hour))) + " " + _form(int(hour), ("час", "часа", "часов"))
    if minute == "00" and not second:
        return hours + " ровно"
    minutes = _cardinal(str(int(minute)), True) + " " + _form(int(minute), _UNITS["мин"])
    if second:
        minutes += " " + _cardinal(str(int(second)), True) + " " + _form(int(second), _UNITS["сек"])
    return hours + " " + minutes


def _latin(match: re.Match) -> str:
    word = match.group()
    lower = word.lower()
    if lower in _NAMES:
        return _NAMES[lower]
    if len(word) == 1 or (word.isupper() and len(word) <= 6):
        return " ".join(_LETTERS[ch] for ch in lower)
    # Silero's Russian tokenizer drops ASCII, including complete English clauses.
    for source, target in (("sh", "ш"), ("ch", "ч"), ("th", "т"), ("ph", "ф"), ("oo", "у"), ("ee", "и")):
        lower = lower.replace(source, target)
    return lower.translate(_LATIN)


def normalize_russian(text: str, *, silero: bool = True) -> str:
    text = re.sub(r"(?<=[A-Za-zА-Яа-яЁё])(?=[0-9])|(?<=[0-9])(?=[A-Za-zА-Яа-яЁё])", " ", text)
    text = _CLOCK.sub(_clock, text)
    text = _NUMBER.sub(_number, text)
    text = re.sub(_VOWEL + "\N{COMBINING ACUTE ACCENT}", r"+\1", text, flags=re.I)
    if silero:
        def stress(match: re.Match) -> str:
            word = match.group()
            return _STRESS.get(word.lower(), word)

        text = re.sub(r"wi-fi|c\+\+|c#|[a-z]+", _latin, text, flags=re.I | re.ASCII)
        text = re.sub(r"(?<![+\w])[а-яё]+(?![+\w])", stress, text, flags=re.I)
    else:
        text = re.sub(r"\+" + _VOWEL, "\\1\N{COMBINING ACUTE ACCENT}", text, flags=re.I)
    return " ".join(text.split())
