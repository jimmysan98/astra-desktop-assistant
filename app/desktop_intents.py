"""Russian whole-utterance shortcuts. Only fixed targets and explicit user input."""
from __future__ import annotations

import os
from pathlib import Path
import re


_PROGRAMS = {
    "блокнот": "notepad.exe", "калькулятор": "calc.exe",
    "paint": "mspaint.exe",
}
_FOLDERS = {"проводник": "", "загрузки": "Downloads", "документы": "Documents"}
_TITLES = {
    "браузер": "браузер", "браузер по умолчанию": "браузер",
    "проводник": "Проводник", "папку загрузок": "загрузки",
    "загрузки": "загрузки", "документы": "документы", "блокнот": "Блокнот",
    "калькулятор": "калькулятор", "пейнт": "Paint", "paint": "Paint",
    "параметры windows": "параметры Windows", "настройки виндовс": "параметры Windows",
}
_OPEN = re.compile(
    r"(?:(?:пожалуйста|пж)[, ]+)?"
    r"(?:(?:можешь|можно) (?:мне )?(?:открыть|запустить)|открой|включи|запусти)"
    r"[, ]+(?:(?:мне|пожалуйста)[, ]+){0,2}([а-яa-z ]+?)(?:[, ]+пожалуйста)?"
)


def desktop_command(phrase: str) -> dict | None:
    # Do not interpret arbitrary paths, extra words or command-line arguments.
    line = " ".join(phrase.casefold().strip(" .!?").split())
    match = _OPEN.fullmatch(line)
    if not match or match[1] not in _TITLES:
        return None
    title = _TITLES[match[1]]
    return dict(phrase=phrase, action="desktop", target=title.lower(), enabled=True,
                reply=f"Сейчас открою {title}.")


def open_desktop(target: str) -> str:
    if target == "браузер":
        # Launch the user's HTML handler without a shell or any network request.
        path = Path(__file__).resolve().parents[1] / "ui" / "browser_start.html"
    elif target in _FOLDERS:
        path = Path.home() / _FOLDERS[target]
    elif target in _PROGRAMS:
        path = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / _PROGRAMS[target]
    elif target == "параметры windows":
        os.startfile("ms-settings:")
        return "Готово."
    else:
        raise ValueError("Неизвестная команда рабочего стола.")
    if not path.exists():
        return "Не удалось найти программу или папку в Windows."
    os.startfile(str(path))
    return "Готово."


_LOCAL_QUERY = re.compile(
    r"(?:^|\s)(?:файл\w*|папк\w*|документ\w*|у меня|на (?:диске|компьютере|пк))\b"
    r"|[a-z]:[\\/]|\\\\", re.I,
)
_SEARCH = re.compile(
    r"(?:пожалуйста[, ]+)?"
    r"(?:(?:можешь|можно) (?:мне )?(?:найти|поискать)|найди|поищи|погугли|загугли|"
    r"поиск в интернете|узнай в интернете|найти информацию)"
    r"(?:[, ]+(?P<query>.+))?", re.I,
)
_PREFIX = re.compile(
    r"^(?:(?:пожалуйста|мне|для меня|в интернете|в сети|в гугле|в браузере|"
    r"(?:всю |подробную )?(?:информацию|инфу|сведения))(?=$|[, :])[, : ]*)+", re.I,
)


def search_query(line: str) -> str | None:
    """None is not a search. Empty requests need a topic or a previous turn."""
    line = " ".join(line.strip(" .!?").split())
    match = _SEARCH.fullmatch(line)
    if not match:
        return None
    query = (match["query"] or "").strip()
    query = _PREFIX.sub("", query)
    query = re.sub(r"^(?:о|об|про|по теме)\s+", "", query, flags=re.I).strip(" ,:")
    if _LOCAL_QUERY.search(query):
        return None
    return query


def local_search(line: str) -> bool:
    return bool(_SEARCH.fullmatch(line) and _LOCAL_QUERY.search(line))
