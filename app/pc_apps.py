"""Skydive-style Russian/English Browser, Discord, Steam, Calculator, and app planning.

Pure local planning and safe path/manifest discovery only:
- Never executes shell commands or accepts arbitrary user executable paths.
- Never produces javascript:, file:, data:, chrome:, or other non-HTTP(S) URLs.
- Preserves quoted payloads untouched and never hijacks typing, message, or
  ordinary chat question utterances.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
from urllib.parse import quote_plus, urlsplit

from .pc_commands import ControlError, QUOTED, validate
from .pc_messages import parse_message

_BROWSER_EXES = frozenset({
    "msedge", "chrome", "firefox", "brave", "opera", "vivaldi", "browser", "yandex",
})
_DISCORD_EXES = frozenset({"discord", "discordptb", "discordcanary"})
_CALC_EXES = frozenset({"calculatorapp", "calculator", "calc"})
_NOTEPAD_EXES = frozenset({"notepad"})
_STEAM_EXES = frozenset({"steam", "steamwebhelper"})

_EXCLUDED_EXES = frozenset({
    "cmd", "powershell", "powershell_ise", "pwsh", "windowsterminal",
    "conhost", "regedit", "taskmgr", "consent", "credentialuibroker",
    "logonui", "mmc", "mstsc", "conemu64", "wsl", "wt",
    "keepass", "keepassxc", "1password", "bitwarden", "credentialui",
    "securityhealthsystray", "sechealthui", "useraccountcontrolsettings",
    "wscript", "cscript", "mshta", "rundll32", "regsvr32",
})

_APP_ALIASES: tuple[tuple[str, str, str], ...] = (
    ("discord", r"discord|дискорд(?:а|е|у)?", "Discord"),
    ("chrome", r"(?:google )?chrome|хром(?:а|е|у)?", "Chrome"),
    ("edge", r"(?:microsoft )?edge|эдж(?:а|е|у)?", "Edge"),
    ("firefox", r"firefox|фаерфокс(?:а|е|у)?", "Firefox"),
    ("браузер", r"браузер(?:а|е|у)?|яндекс браузер(?:а|е|у)?|yandex browser", "браузер"),
    ("telegram", r"telegram|телеграмм?(?:а|е|у)?", "Telegram"),
    ("steam", r"steam|стим(?:а|е|у)?", "Steam"),
    ("блокнот", r"блокнот(?:а|е|у)?|notepad", "Блокнот"),
    ("калькулятор", r"калькулятор(?:а|е|у)?|calculator|calc", "Калькулятор"),
    ("paint", r"paint|пейнт(?:а|е|у)?", "Paint"),
    ("проводник", r"проводник(?:а|е|у)?|explorer", "Проводник"),
)
_BROWSER_KEYS = frozenset({"браузер", "chrome", "edge", "firefox"})
_OPEN_ACTIVATE_KEYS = frozenset({"discord", "chrome", "edge", "firefox", "браузер", "telegram", "steam"})
_CLOSE_KEYS = frozenset({key for key, _, _ in _APP_ALIASES})
_APP_DISPLAY = {key: display for key, _, display in _APP_ALIASES}
_APP_PATTERN = "|".join(pattern for _, pattern, _ in _APP_ALIASES)
_BROWSER_PATTERN = "|".join(
    pattern for key, pattern, _ in _APP_ALIASES if key in _BROWSER_KEYS
)

_SITE_ALIASES: dict[str, tuple[str, str]] = {
    "youtube": ("https://www.youtube.com", "YouTube"),
    "ютуб": ("https://www.youtube.com", "YouTube"),
    "ютюб": ("https://www.youtube.com", "YouTube"),
    "youtube.com": ("https://www.youtube.com", "YouTube"),
    "www.youtube.com": ("https://www.youtube.com", "YouTube"),
    "google": ("https://www.google.com", "Google"),
    "гугл": ("https://www.google.com", "Google"),
    "google.com": ("https://www.google.com", "Google"),
    "github": ("https://github.com", "GitHub"),
    "гитхаб": ("https://github.com", "GitHub"),
    "github.com": ("https://github.com", "GitHub"),
    "wikipedia": ("https://ru.wikipedia.org", "Википедию"),
    "википедия": ("https://ru.wikipedia.org", "Википедию"),
    "вики": ("https://ru.wikipedia.org", "Википедию"),
    "википедию": ("https://ru.wikipedia.org", "Википедию"),
    "wikipedia.org": ("https://ru.wikipedia.org", "Википедию"),
    "yandex": ("https://ya.ru", "Яндекс"),
    "яндекс": ("https://ya.ru", "Яндекс"),
    "ya.ru": ("https://ya.ru", "Яндекс"),
    "yandex.ru": ("https://ya.ru", "Яндекс"),
    "twitch": ("https://www.twitch.tv", "Twitch"),
    "твич": ("https://www.twitch.tv", "Twitch"),
    "twitch.tv": ("https://www.twitch.tv", "Twitch"),
    "reddit": ("https://www.reddit.com", "Reddit"),
    "реддит": ("https://www.reddit.com", "Reddit"),
    "reddit.com": ("https://www.reddit.com", "Reddit"),
    "vk": ("https://vk.com", "ВКонтакте"),
    "вк": ("https://vk.com", "ВКонтакте"),
    "вконтакте": ("https://vk.com", "ВКонтакте"),
    "vk.com": ("https://vk.com", "ВКонтакте"),
    "telegram web": ("https://web.telegram.org", "Telegram Web"),
    "web telegram": ("https://web.telegram.org", "Telegram Web"),
    "веб телеграм": ("https://web.telegram.org", "Telegram Web"),
    "веб телеграмм": ("https://web.telegram.org", "Telegram Web"),
    "телеграм веб": ("https://web.telegram.org", "Telegram Web"),
    "телеграмм веб": ("https://web.telegram.org", "Telegram Web"),
    "web.telegram.org": ("https://web.telegram.org", "Telegram Web"),
    "chatgpt": ("https://chatgpt.com", "ChatGPT"),
    "чатгпт": ("https://chatgpt.com", "ChatGPT"),
    "chatgpt.com": ("https://chatgpt.com", "ChatGPT"),
}

_BLOCKED_EXTENSIONS = frozenset({
    "exe", "bat", "cmd", "msi", "ps1", "vbs", "dll", "sys", "scr", "lnk", "reg",
    "pif", "cpl", "msc", "hta", "jar", "txt", "pdf", "doc", "docx", "xls", "xlsx",
    "ppt", "pptx", "png", "jpg", "jpeg", "gif", "webp", "mp3", "mp4", "wav", "zip",
    "rar", "7z", "ini", "cfg", "log", "vrm", "py", "js", "mjs", "json",
})
_LOCAL_HOST_RE = re.compile(r"^(?:localhost|127\.0\.0\.1)(?::\d{1,5})?(?:/\S*)?$", re.I)
_DOMAIN_RE = re.compile(
    r"^(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]{2,24}(?::\d{1,5})?(?:/\S*)?$"
)
_SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*:")
_BIDI_RE = re.compile(r"[\u202a-\u202e\u2066-\u2069]")
_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\u2060\ufeff]")
_DASH_RE = re.compile(r"[\u2012\u2013\u2014\u2015\u2212]")
_WINDOW_FILLER_RE = re.compile(
    r"^(?:уже\s+открыт(?:ое|ый|ую|ые)\s+окн[оа]|уже\s+открыт(?:ое|ый|ую|ые)|"
    r"открыт(?:ое|ый|ую|ые)\s+окн[оа]|запущенн(?:ое|ый|ую|ые)\s+окн[оа]|"
    r"активн(?:ое|ый|ую|ые)\s+окн[оа]|текущ(?:ее|ий|ую|ие)\s+окн[оа]|"
    r"открыт(?:ое|ый|ую)|запущенн(?:ое|ый|ую)|активн(?:ое|ый|ую)|текущ(?:ее|ий|ую)|"
    r"окн[оа]|приложени[ея]|программ[уа])\s+",
    re.I,
)

_QUOTE_CHARS = re.compile('[«»"“”„]')
_TYPING_PREFIX = re.compile(
    r"^(?:напечатай|набери|введи)(?: текст)?(?:[ :]+|$)"
    r"|^напиши(?: текст)?[ :]+[«\"“„]"
    r"|^напиши (?:сюда|здесь|тут|в это поле|в этом поле|сообщение)\b",
    re.I,
)
_NEGATION = re.compile(r"^(?:не|ничего не|отмени|отмена|стоп)\b", re.I)
_SERIES_PREFIX = re.compile(r"^(?:серия|по порядку)[,:]\s*", re.I)
_LOCAL_VERB = (
    r"нажми(?:те)?|напечатай|введи|набери(?: текст)?|напиши|прокрути|пролистай|"
    r"выдели вс[её]|скопируй выделенное|перейди в адресную строку|открой новую вкладку"
)
_COMPOUND_STEP = re.compile(
    rf"(?:,\s*(?:(?:и |а )?(?:затем |потом )|и )?|\s+(?:(?:и |а )?(?:затем |потом )|и ))"
    rf"(?=(?:{_LOCAL_VERB})\b)",
    re.I,
)
_LOCAL_FILE_SEARCH = re.compile(
    r"(?:^|\s)(?:файл(?:а|у|ы|ов|е|ах|ами)?|папк(?:а|и|у|е|ах|ами)|папок|"
    r"документ(?:а|у|ы|ов|е|ах|ами)?|у меня|на (?:диске|компьютере|пк|рабочем столе)|"
    r"(?:в|по) (?:истории|памяти|(?:моих )?чатах|(?:моим )?чатам)|"
    r"в (?:моих )?(?:загрузках|скачанных|изображениях|документах))\b"
    r"|[a-z]:[\\/]|\\\\",
    re.I,
)
_POLITE = re.compile(r"^(?:пожалуйста|пж)[,\s]+", re.I)

_STT_REPLACEMENTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?<!\w)(?:дескорд|дискорт|дискор)(?!\w)", re.I), "дискорд"),
    (re.compile(r"(?<!\w)(?:ютуп|ютьюб|ютюб|ю\s+туб)(?!\w)", re.I), "ютуб"),
    (re.compile(r"(?<!\w)(?:гит\s+хаб|гитхап)(?!\w)", re.I), "гитхаб"),
    (re.compile(r"(?<!\w)гугал(?!\w)", re.I), "гугл"),
    (re.compile(r"(?<!\w)(?:фаер\s+фокс|файрфокс|файерфокс|фоерфокс)(?!\w)", re.I), "фаерфокс"),
    (re.compile(r"(?<!\w)едж(?!\w)", re.I), "эдж"),
    (re.compile(r"(?<!\w)в\s+кладку(?!\w)", re.I), "вкладку"),
    (re.compile(r"(?<!\w)(?:чат\s+гпт|чат\s+джипити|чат\s+джпт)(?!\w)", re.I), "чатгпт"),
    (re.compile(r"(?<!\w)вики\s+педия(?!\w)", re.I), "википедия"),
    (re.compile(r"(?<!\w)ред\s+дит(?!\w)", re.I), "реддит"),
    (re.compile(r"(?<!\w)в\s+контакте(?!\w)", re.I), "вконтакте"),
    (re.compile(r"(?<!\w)переключис(?!\w)", re.I), "переключись"),
    (re.compile(r"(?<!\w)(?:замют|замуть)(?!\w)", re.I), "замьють"),
    (re.compile(r"(?<!\w)микрафон(?!\w)", re.I), "микрофон"),
)

_TAB_NUMBERS = {
    "1": 1, "один": 1, "одну": 1, "первую": 1, "первая": 1,
    "2": 2, "два": 2, "две": 2, "вторую": 2, "вторая": 2,
    "3": 3, "три": 3, "третью": 3, "третья": 3,
    "4": 4, "четыре": 4, "четвертую": 4, "четвертая": 4,
    "5": 5, "пять": 5, "пятую": 5, "пятая": 5,
    "6": 6, "шесть": 6, "шестую": 6, "шестая": 6,
    "7": 7, "семь": 7, "седьмую": 7, "седьмая": 7,
    "8": 8, "восемь": 8, "восьмую": 8, "восьмая": 8,
    "9": 9, "девять": 9, "девятую": 9, "девятая": 9,
}

_ACTIVATE_RE = re.compile(
    rf"(?:открой|запусти|перейди в|переключись на|активируй) ({_APP_PATTERN})",
    re.I,
)
_SWITCH_RE = re.compile(
    rf"(?:перейди в|переключись на|активируй) ({_APP_PATTERN})",
    re.I,
)
_CLOSE_RE = re.compile(
    rf"закрой ({_APP_PATTERN})",
    re.I,
)
_NEW_EMPTY_TAB_RE = re.compile(
    r"^(?:открой |создай )?нов(?:ую|ая) (?:пуст(?:ую|ая) )?вкладк[уа]"
    r"(?:[, ]+(?:не меняя существующи[ех]|без изменения существующих|не трогая существующи[ех]))?$",
    re.I,
)
_IN_BROWSER_PREFIX = re.compile(rf"^в ({_BROWSER_PATTERN})[,: ]+(.+)$", re.I)
_OPEN_IN_BROWSER_RE = re.compile(rf"^(?:открой|зайди|перейди) в ({_BROWSER_PATTERN})[,: ]+(?:на |сайт )?(.+)$", re.I)
_IN_DISCORD_PREFIX = re.compile(r"^в (?:discord|дискорде?)[,: ]+(.+)$", re.I)
_IN_CALC_PREFIX = re.compile(
    r"^в (?:(?:уже )?(?:открытом|активном|текущем|запущенном) )?(?:окне )?(?:калькуляторе|calculator|calc)[,: ]+(.+)$",
    re.I,
)
_IN_NOTEPAD_PREFIX = re.compile(
    r"^в (?:(?:уже )?(?:открытом|активном|текущем|запущенном) )?(?:окне )?(?:блокноте|notepad)[,: ]+(.+)$",
    re.I,
)
_OPEN_IN_NOTEPAD_RE = re.compile(
    r"^(?:открой|создай) в (?:(?:уже )?(?:открытом|активном|текущем|запущенном) )?(?:окне )?(?:блокноте|notepad)[,: ]+(.+)$",
    re.I,
)
_IN_STEAM_PREFIX = re.compile(
    r"^в (?:(?:уже )?(?:открытом|активном|текущем|запущенном) )?(?:окне )?(?:steam|стиме?)[,: ]+(.+)$",
    re.I,
)
_TRAILING_DISCORD_SUFFIX = re.compile(r"^(.+?)[, ]+в (?:discord|дискорде)$", re.I)
_TRAILING_BROWSER_SUFFIX = re.compile(
    r"^(.+?)[, ]+в (браузере|яндекс браузере|yandex browser|(?:google )?chrome|хроме|"
    r"(?:microsoft )?edge|эдже|firefox|фаерфоксе)$",
    re.I,
)
_CALC_VERB_RE = re.compile(r"^(?:вычисли|посчитай|умножь|сложи|раздели|подели|вычти|прибавь)\b", re.I)
_OPEN_URL_PATTERNS = (
    re.compile(r"(?:открой|создай) (?:в )?новой вкладке(?: сайт)? (.+)", re.I),
    re.compile(r"в новой вкладке открой(?: сайт)? (.+)", re.I),
    re.compile(r"(?:открой|зайди на|перейди на) (.+) в новой вкладке", re.I),
    re.compile(r"(?:открой сайт|зайди на(?: сайт)?|перейди на(?: сайт)?|открой) (.+)", re.I),
)
_VIDEO_SEARCH_PATTERNS = (
    re.compile(r"(?:открой|зайди на) (?:ютуб|ютюб|youtube)(?:[, ]+(?:и |затем |потом )+)(?:найди|поищи)(?: там)?(?: видео)?[,: ]+(.+)", re.I),
    re.compile(r"(?:найди|поищи|ищи) на (?:ютубе|ютюбе|youtube)(?: видео)?[,: ]+(.+)", re.I),
    re.compile(r"(?:найди|поищи|ищи) в браузере видео[,: ]+(.+)", re.I),
    re.compile(r"(?:найди|поищи|ищи) видео[,: ]+(.+)", re.I),
)
_WEB_SEARCH_PATTERNS = (
    re.compile(r"(?:найди|поищи|ищи) в (?:браузере|гугле|google|хроме|chrome|эдже|edge|фаерфоксе|firefox)[,: ]+(.+)", re.I),
    re.compile(r"(?:загугли|погугли)[,: ]+(.+)", re.I),
)
_PAGE_FIND_RE = re.compile(r"(?:найди|поищи|поиск) (?:на|по) странице[,: ]+(.+)", re.I)
_DISCORD_OPEN_SERVER_CHANNEL_RE = re.compile(
    r"(?:(?:открой|запусти) (?:discord|дискорд)(?:[, ]+(?:и |затем |потом )+))?"
    r"(?:перейди на|открой) сервер\s+(.+?)[, ]+(?:в |и перейди в |и открой )?канал\s+(.+)",
    re.I,
)
_DISCORD_OPEN_CHANNEL_FIRST_RE = re.compile(
    r"(?:(?:открой|запусти) (?:discord|дискорд)(?:[, ]+(?:и |затем |потом )+))?"
    r"(?:перейди в|открой) канал\s+(.+?)\s+на сервере\s+(.+)",
    re.I,
)
_DISCORD_OPEN_CHANNEL_RE = re.compile(
    r"(?:открой|запусти) (?:discord|дискорд)(?:[, ]+(?:и |затем |потом )+)"
    r"(?:перейди (?:в|к|на)|открой|найди) канал[уа]?[,: ]+(.+)",
    re.I,
)
_DISCORD_SWITCH_RE = re.compile(
    r"(?:открой|перейди (?:в|к|на)|найди) (?:канал[уа]?|сервер[уа]?)[,: ]+(.+)",
    re.I,
)
_DISCORD_CHAT_RE = re.compile(
    r"(?:открой чат с|перейди в чат(?: с)?)[,: ]+(.+)",
    re.I,
)
_DISCORD_SEARCH_RE = re.compile(
    r"(?:поиск|найди|поищи) в (?:дискорде|discord)[,: ]+(.+)",
    re.I,
)
_STEAM_LIBRARY_SET = frozenset({
    "открой библиотеку steam", "открой библиотеку стим", "открой библиотеку стима",
    "открой библиотеку в steam", "открой библиотеку в стиме", "открой библиотеку в стим",
    "библиотека steam", "библиотека стим", "библиотека в steam", "библиотека в стиме",
})
_STEAM_LAUNCH_PATTERNS = (
    re.compile(r"(?:открой|запусти) (?:steam|стим)(?:[, ]+(?:и |затем |потом )+)(?:запусти|открой)(?: игру)?[,: ]+(.+)", re.I),
    re.compile(r"(?:запусти|открой) игру (.+?) в (?:steam|стиме?)", re.I),
    re.compile(r"(?:запусти|открой) (.+?) в (?:steam|стиме)", re.I),
)
_TAB_SWITCH_RE = re.compile(
    r"(?:(?:переключись на|перейди на|открой) )?вкладк[ау] (\S+)",
    re.I,
)
_IN_APP_TYPING_PREFIX = re.compile(
    rf"^(?:в ({_APP_PATTERN}|word|ворд[ае]?)[,: ]+)(?:напечатай|набери|введи|напиши)\b",
    re.I,
)
_VERSION_RE = re.compile(r"^app-(\d+(?:\.\d+)*)$", re.I)
_VDF_PATH_RE = re.compile(r'"path"\s*"((?:[^"\\]|\\.)*)"', re.I)
_ACF_FIELD_RE = re.compile(r'"(appid|name|installdir)"\s*"((?:[^"\\]|\\.)*)"', re.I)
_SAFE_APP_KEY_RE = re.compile(r"^[a-z0-9._ -]{1,80}$", re.I)


@dataclass(frozen=True)
class AppPlan:
    kind: str  # "activate" | "steps" | "url" | "search" | "discord_switch" | "close" | "calculate" | "steam_library" | "steam_launch" | "annotate_clear" | "pause" | "resume" | "status"
    app: str | None = None
    actions: tuple[dict, ...] = ()
    url: str = ""
    query: str = ""
    expression: str = ""
    expected_result: str = ""
    game_name: str = ""
    server: str = ""
    allow_title_change: bool = False
    confirm: bool = False
    summary: str = ""


def _exe_stem(exe: str) -> str:
    if not isinstance(exe, str):
        return ""
    name = exe.replace("\\", "/").rsplit("/", 1)[-1].strip()
    return name.casefold().removesuffix(".exe")


def is_browser_exe(exe: str) -> bool:
    return _exe_stem(exe) in _BROWSER_EXES


def is_discord_exe(exe: str) -> bool:
    return _exe_stem(exe) in _DISCORD_EXES


def normalize_window_query(text: str) -> str:
    """Strip zero-width chars, unify dashes, collapse spaces, and strip filler prefixes."""
    if not isinstance(text, str):
        return ""
    cleaned = _ZERO_WIDTH_RE.sub("", text)
    cleaned = _DASH_RE.sub("-", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    while True:
        updated = _WINDOW_FILLER_RE.sub("", cleaned, count=1).strip()
        if updated == cleaned:
            break
        cleaned = updated
    return cleaned


def _canonical_app(value: str | None) -> str | None:
    if not value:
        return None
    cleaned = normalize_window_query(value).strip(' .!?«»"“”„')
    for key, pattern, _ in _APP_ALIASES:
        if re.fullmatch(pattern, cleaned, re.I):
            return key
    return None


def _strip_outer_quotes(text: str) -> str:
    text = text.strip()
    if QUOTED.fullmatch(text):
        return text[1:-1].strip()
    return text


def _key_action(*keys: str) -> dict:
    return validate({"action": "key", "keys": list(keys)})


def _type_action(text: str) -> dict:
    return validate({"action": "type", "text": text})


def _first_existing(candidates: list[Path]) -> list[str] | None:
    for path in candidates:
        if path.is_file():
            return [str(path)]
    return None


def _newest_discord_app_exe(discord_dir: Path) -> Path | None:
    if not discord_dir.is_dir():
        return None
    found: list[tuple[tuple[int, ...], str, Path]] = []
    try:
        entries = list(discord_dir.iterdir())
    except OSError:
        return None
    for entry in entries:
        match = _VERSION_RE.fullmatch(entry.name)
        if not match or not entry.is_dir():
            continue
        exe = entry / "Discord.exe"
        if exe.is_file():
            version = tuple(int(part) for part in match.group(1).split("."))
            found.append((version, entry.name, exe))
    if not found:
        return None
    found.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return found[0][2]


def _steam_path_from_registry() -> Path | None:
    if os.name != "nt":
        return None
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            value, _ = winreg.QueryValueEx(key, "SteamPath")
        if isinstance(value, str) and value.strip():
            return Path(value.strip())
    except (ImportError, OSError):
        pass
    return None


def _app_paths_from_registry(exe_name: str) -> str | None:
    if os.name != "nt":
        return None
    try:
        import winreg
    except ImportError:
        return None
    subkey_path = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe_name}"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, subkey_path) as key:
                value, _ = winreg.QueryValueEx(key, "")
            if isinstance(value, str) and value.strip():
                return value.strip().strip('"')
        except OSError:
            continue
    return None


def find_app_executable(app_key: str) -> list[str] | None:
    """Safely locate known desktop app executables from standard env folders."""
    if not isinstance(app_key, str):
        return None
    key = app_key.strip().casefold()
    local_app = os.environ.get("LOCALAPPDATA", "").strip()
    app_data = os.environ.get("APPDATA", "").strip()
    prog_files = os.environ.get("ProgramFiles", "").strip()
    prog_x86 = os.environ.get("ProgramFiles(x86)", "").strip()

    if key == "discord":
        if not local_app:
            return None
        discord_dir = Path(local_app) / "Discord"
        update_exe = discord_dir / "Update.exe"
        if update_exe.is_file():
            return [str(update_exe), "--processStart", "Discord.exe"]
        newest = _newest_discord_app_exe(discord_dir)
        return [str(newest)] if newest else None

    if key == "chrome":
        paths = [
            Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe"
            for base in (prog_files, prog_x86, local_app) if base
        ]
        return _first_existing(paths)

    if key == "edge":
        paths = [
            Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
            for base in (prog_x86, prog_files) if base
        ]
        return _first_existing(paths)

    if key == "firefox":
        paths = [
            Path(base) / "Mozilla Firefox" / "firefox.exe"
            for base in (prog_files, prog_x86) if base
        ]
        return _first_existing(paths)

    if key == "telegram":
        paths = [
            Path(base) / "Telegram Desktop" / "Telegram.exe"
            for base in (app_data, local_app) if base
        ]
        return _first_existing(paths)

    if key == "steam":
        paths = [Path(base) / "Steam" / "steam.exe" for base in (prog_x86, prog_files) if base]
        found = _first_existing(paths)
        if found:
            return found
        reg_root = _steam_path_from_registry()
        if reg_root:
            exe = reg_root / "steam.exe"
            if exe.is_file():
                return [str(exe)]
        return None

    return None


def find_installed_app(name: str) -> list[str] | None:
    """Safely locate an installed app via known paths or Windows App Paths registry."""
    if not isinstance(name, str):
        return None
    cleaned = _strip_outer_quotes(normalize_window_query(name)).strip(" .!?")
    if not cleaned or any(sep in cleaned for sep in ("/", "\\", ":", "\x00")):
        return None
    stem = cleaned.casefold().removesuffix(".exe").strip()
    if not stem or stem in _EXCLUDED_EXES:
        return None
    canonical = _canonical_app(cleaned)
    if canonical:
        known = find_app_executable(canonical)
        if known:
            return known
    if not _SAFE_APP_KEY_RE.fullmatch(stem):
        return None
    reg_val = _app_paths_from_registry(stem + ".exe")
    if not reg_val:
        return None
    candidate = Path(reg_val)
    if (not candidate.is_absolute() or candidate.suffix.casefold() != ".exe"
            or candidate.stem.casefold() in _EXCLUDED_EXES or not candidate.is_file()):
        return None
    return [str(candidate)]


def _unescape_vdf(value: str) -> str:
    return value.replace("\\\\", "\\").replace('\\"', '"')


def _steam_library_dirs(steam_root: Path) -> list[Path]:
    dirs: list[Path] = [steam_root]
    seen = {str(steam_root).casefold()}
    vdf_path = steam_root / "steamapps" / "libraryfolders.vdf"
    if vdf_path.is_file():
        try:
            content = vdf_path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            content = ""
        for match in _VDF_PATH_RE.finditer(content):
            raw_path = _unescape_vdf(match.group(1)).strip()
            if not raw_path:
                continue
            lib = Path(raw_path)
            key = str(lib).casefold()
            if key not in seen:
                seen.add(key)
                dirs.append(lib)
    return dirs


def find_steam_games(steam_root: Path | None = None) -> list[dict]:
    """Read local Steam library VDF/ACF manifests (pure read-only, no network)."""
    root = Path(steam_root) if steam_root is not None else None
    if root is None:
        steam_cmd = find_app_executable("steam")
        if steam_cmd:
            root = Path(steam_cmd[0]).parent
        else:
            root = _steam_path_from_registry()
    if root is None or not root.is_dir():
        return []

    games: list[dict] = []
    seen_appids: set[str] = set()
    for lib in _steam_library_dirs(root):
        steamapps = lib / "steamapps"
        if not steamapps.is_dir():
            continue
        try:
            manifests = sorted(steamapps.glob("appmanifest_*.acf"))
        except OSError:
            continue
        for acf in manifests:
            if not acf.is_file():
                continue
            try:
                text = acf.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            fields: dict[str, str] = {}
            for match in _ACF_FIELD_RE.finditer(text):
                field_key = match.group(1).casefold()
                if field_key not in fields:
                    fields[field_key] = _unescape_vdf(match.group(2)).strip()
            appid = fields.get("appid", "")
            name = fields.get("name", "")
            installdir = fields.get("installdir", "")
            if not appid.isdigit() or not name or appid in seen_appids:
                continue
            seen_appids.add(appid)
            games.append({"appid": appid, "name": name, "installdir": installdir})
    games.sort(key=lambda item: item["name"].casefold())
    return games


def match_steam_game(
    query: str,
    games: list[dict] | None = None,
) -> tuple[dict | None, list[dict]]:
    """Match a requested Steam game name against installed manifests."""
    if not isinstance(query, str):
        return None, []
    q = " ".join(_strip_outer_quotes(query).casefold().split())
    if not q:
        return None, []
    catalog = find_steam_games() if games is None else games
    if not catalog:
        return None, []

    exact = [g for g in catalog if g["name"].casefold() == q]
    if len(exact) == 1:
        return exact[0], exact
    if len(exact) > 1:
        return None, exact

    q_words = set(re.findall(r"[a-zа-яё0-9]+", q))
    word_matches = [
        g for g in catalog
        if q_words and q_words.issubset(set(re.findall(r"[a-zа-яё0-9]+", g["name"].casefold())))
    ]
    if len(word_matches) == 1:
        return word_matches[0], word_matches
    if len(word_matches) > 1:
        return None, word_matches

    sub_matches = [g for g in catalog if q in g["name"].casefold()]
    if len(sub_matches) == 1:
        return sub_matches[0], sub_matches
    return None, sub_matches


def parse_calculator_expression(text: str) -> str | None:
    """Parse Russian/ASCII arithmetic into a strictly validated ASCII expression."""
    if not isinstance(text, str):
        return None
    s = _strip_outer_quotes(text).strip(" .!?;:")
    if not s:
        return None
    s = re.sub(r"^(?:вычисли|посчитай)\s+", "", s, flags=re.I).strip()
    s = s.casefold().replace("ё", "е")

    # Verb-first forms (respect operand order for subtraction and addition).
    if match := re.fullmatch(r"умножь\s+(.+?)\s+на\s+(.+)", s):
        s = f"({match.group(1)})*({match.group(2)})" if any(op in match.group(1) + match.group(2) for op in "+- ") else f"{match.group(1)}*{match.group(2)}"
    elif match := re.fullmatch(r"сложи\s+(.+?)\s+(?:и|с)\s+(.+)", s):
        s = f"{match.group(1)}+{match.group(2)}"
    elif match := re.fullmatch(r"(?:раздели|подели)\s+(.+?)\s+на\s+(.+)", s):
        s = f"{match.group(1)}/{match.group(2)}"
    elif match := re.fullmatch(r"вычти\s+(.+?)\s+из\s+(.+)", s):
        s = f"{match.group(2)}-{match.group(1)}"
    elif match := re.fullmatch(r"прибавь\s+(.+?)\s+к\s+(.+)", s):
        s = f"{match.group(2)}+{match.group(1)}"

    s = re.sub(r"\b(?:умножить|умножь|умноженное)\s+на\b", "*", s)
    s = re.sub(r"\b(?:разделить|поделить|делить)\s+на\b", "/", s)
    s = re.sub(r"\bплюс\b", "+", s)
    s = re.sub(r"\bминус\b", "-", s)
    s = s.replace("×", "*").replace("·", "*").replace("÷", "/").replace("−", "-")
    s = re.sub(r"(?<=\d)\s*[xх]\s*(?=\d)", "*", s)
    s = re.sub(r"(?<=\d),(?=\d)", ".", s)
    expr = re.sub(r"\s+", "", s)

    if not expr or len(expr) > 80:
        return None
    if not re.fullmatch(r"[0-9.+\-*/()]+", expr):
        return None
    if not re.search(r"[0-9]", expr) or not re.search(r"[+\-*/]", expr):
        return None

    # Validate balanced non-empty parentheses.
    depth = 0
    prev = ""
    for ch in expr:
        if ch == "(":
            depth += 1
        elif ch == ")":
            if depth == 0 or prev == "(":
                return None
            depth -= 1
        prev = ch
    if depth != 0:
        return None

    # Reject malformed operator/decimal placement while allowing unary minus.
    if expr[0] in "*/." or expr[-1] in "+-*/.":
        return None
    if "()" in expr or re.search(r"\d*\.\d*\.", expr) or re.search(r"(?<!\d)\.|\.(?!\d)", expr):
        return None
    if re.search(r"[+\-*/]{2,}", expr):
        # Allow operator followed by unary minus only inside parentheses like "(-5)".
        return None
    if re.search(r"\([*/+]", expr) or re.search(r"[+\-*/]\)", expr):
        return None
    return expr


def _normalize_segment(segment: str) -> str:
    segment = re.sub(r"\s+", " ", segment)
    for pattern, replacement in _STT_REPLACEMENTS:
        segment = pattern.sub(replacement, segment)
    return segment


def normalize_voice_command(text: str) -> str:
    """Lightly normalize Vosk Russian STT output outside quoted/typed payloads."""
    if not isinstance(text, str) or not text:
        return text
    stripped = text.strip()
    if not stripped:
        return stripped
    # Leave ambiguous/unclosed quotes untouched so downstream validators reject them.
    masked = QUOTED.sub(lambda m: "_" * len(m.group(0)), stripped)
    if _QUOTE_CHARS.search(masked):
        return text
    # Never alter unquoted literal typing payloads.
    if _TYPING_PREFIX.match(stripped) or _IN_APP_TYPING_PREFIX.match(stripped):
        return text
    parts: list[str] = []
    pos = 0
    for match in QUOTED.finditer(stripped):
        parts.append(_normalize_segment(stripped[pos:match.start()]))
        parts.append(match.group(0))
        pos = match.end()
    parts.append(_normalize_segment(stripped[pos:]))
    return "".join(parts).strip()


def validate_http_url(raw: str) -> tuple[str, str] | None:
    """Resolve a safe site alias, explicit domain, or http(s) URL."""
    cleaned = _strip_outer_quotes(raw).strip(" .,!;:»«\"“”„")
    if not cleaned or len(cleaned) > 1000 or _BIDI_RE.search(cleaned):
        return None
    alias_key = re.sub(r"\s+", " ", cleaned.casefold().replace("ё", "е"))
    if alias_key in _SITE_ALIASES:
        return _SITE_ALIASES[alias_key]
    if any(ch.isspace() for ch in cleaned) or "\\" in cleaned or not cleaned.isprintable():
        return None
    if cleaned.casefold().startswith(("http://", "https://")):
        candidate = cleaned
    elif _LOCAL_HOST_RE.fullmatch(cleaned):
        candidate = "http://" + cleaned
    elif _SCHEME_RE.match(cleaned):
        return None
    elif _DOMAIN_RE.fullmatch(cleaned):
        host_only = cleaned.split("/", 1)[0].split(":", 1)[0]
        ext = host_only.rsplit(".", 1)[-1].casefold()
        if ext in _BLOCKED_EXTENSIONS:
            return None
        candidate = "https://" + cleaned
    else:
        return None
    try:
        parsed = urlsplit(candidate)
        port = parsed.port
    except ValueError:
        return None
    if parsed.scheme.lower() not in ("http", "https"):
        return None
    if not parsed.hostname or parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        return None
    if port is not None and not 1 <= port <= 65535:
        return None
    try:
        _type_action(candidate)
    except ControlError:
        return None
    return candidate, parsed.hostname


def _is_guarded(raw: str) -> bool:
    if not raw or raw.endswith("?"):
        return True
    if _NEGATION.match(raw) or _SERIES_PREFIX.match(raw) or _TYPING_PREFIX.match(raw):
        return True
    try:
        if parse_message(raw) is not None:
            return True
    except ControlError:
        return True
    masked = QUOTED.sub(lambda m: "_" * len(m.group(0)), raw)
    if _COMPOUND_STEP.search(masked):
        return True
    return False


def _browser_tab_plan(norm: str, *, browser_app: str | None) -> AppPlan | None:
    if norm in {"новая вкладка", "открой новую вкладку", "создай новую вкладку"} or _NEW_EMPTY_TAB_RE.fullmatch(norm):
        return AppPlan(
            kind="steps", app=browser_app, actions=(_key_action("ctrl", "t"),),
            allow_title_change=True, summary="Открываю новую вкладку.",
        )
    if norm in {"закрой вкладку", "закрой текущую вкладку", "закрой эту вкладку"}:
        return AppPlan(
            kind="steps", app=browser_app, actions=(_key_action("ctrl", "w"),),
            allow_title_change=True, summary="Закрываю вкладку.",
        )
    if norm in {"восстанови вкладку", "верни закрытую вкладку", "открой закрытую вкладку", "верни вкладку"}:
        return AppPlan(
            kind="steps", app=browser_app, actions=(_key_action("ctrl", "shift", "t"),),
            allow_title_change=True, summary="Восстанавливаю закрытую вкладку.",
        )
    if norm in {"следующая вкладка", "переключись на следующую вкладку"}:
        return AppPlan(
            kind="steps", app=browser_app, actions=(_key_action("ctrl", "tab"),),
            allow_title_change=True, summary="Переключаю на следующую вкладку.",
        )
    if norm in {"предыдущая вкладка", "переключись на предыдущую вкладку"}:
        return AppPlan(
            kind="steps", app=browser_app, actions=(_key_action("ctrl", "shift", "tab"),),
            allow_title_change=True, summary="Переключаю на предыдущую вкладку.",
        )
    if norm in {"обнови страницу", "перезагрузи страницу", "обнови вкладку", "перезагрузи вкладку"}:
        return AppPlan(
            kind="steps", app=browser_app, actions=(_key_action("ctrl", "r"),),
            allow_title_change=True, summary="Обновляю страницу.",
        )
    if norm in {"вернись назад", "предыдущая страница", "назад в браузере", "страница назад"}:
        return AppPlan(
            kind="steps", app=browser_app, actions=(_key_action("alt", "left"),),
            allow_title_change=True, summary="Возвращаюсь назад.",
        )
    if norm in {"вперед", "следующая страница", "вперед в браузере", "страница вперед"}:
        return AppPlan(
            kind="steps", app=browser_app, actions=(_key_action("alt", "right"),),
            allow_title_change=True, summary="Перехожу вперёд.",
        )
    if match := _TAB_SWITCH_RE.fullmatch(norm):
        index = _TAB_NUMBERS.get(match.group(1))
        if index is not None:
            return AppPlan(
                kind="steps", app=browser_app, actions=(_key_action("ctrl", str(index)),),
                allow_title_change=True, summary=f"Переключаю на вкладку {index}.",
            )
    if norm in {"в начало страницы", "прокрути в начало страницы", "наверх страницы"}:
        return AppPlan(
            kind="steps", app=browser_app, actions=(_key_action("ctrl", "home"),),
            allow_title_change=False, summary="Перехожу в начало страницы.",
        )
    if norm in {"в конец страницы", "прокрути в конец страницы", "вниз страницы"}:
        return AppPlan(
            kind="steps", app=browser_app, actions=(_key_action("ctrl", "end"),),
            allow_title_change=False, summary="Перехожу в конец страницы.",
        )
    return None


def _safe_search_text(raw: str) -> str | None:
    value = _strip_outer_quotes(raw).strip()
    if not value or len(value) > 400 or _LOCAL_FILE_SEARCH.search(value):
        return None
    try:
        return _type_action(value)["text"]
    except ControlError:
        return None


def _safe_literal_arg(raw: str, *, limit: int = 120) -> str | None:
    value = _strip_outer_quotes(raw).strip()
    if not value or len(value) > limit:
        return None
    try:
        return _type_action(value)["text"]
    except ControlError:
        return None


def _task_control_plan(norm: str) -> AppPlan | None:
    if norm in {"убери пометки", "очисти пометки", "скрой аннотации", "убери аннотации", "очисти аннотации"}:
        return AppPlan(kind="annotate_clear", summary="Убрала пометки с экрана.")
    if norm in {"приостанови задачу", "пауза задачи", "поставь задачу на паузу"}:
        return AppPlan(kind="pause", summary="Задача приостановлена.")
    if norm in {"продолжи задачу", "возобнови задачу"}:
        return AppPlan(kind="resume", summary="Продолжаю задачу.")
    if norm in {"статус задачи", "что ты сейчас делаешь"}:
        return AppPlan(kind="status", summary="Показываю статус задачи.")
    return None


def parse_app_plan(
    query: str,
    *,
    target: str | None = None,
    active_app: str | None = None,
) -> AppPlan | None:
    """Parse a Skydive-style command into a validated AppPlan."""
    if not isinstance(query, str):
        return None
    raw = _POLITE.sub("", query.strip())
    if not raw:
        return None

    # Allow the exact task-status question while blocking all other '?' queries.
    raw_no_punct = re.sub(r"\s+", " ", raw.rstrip(" .!?").casefold().replace("ё", "е")).strip()
    if raw_no_punct == "что ты сейчас делаешь":
        return _task_control_plan(raw_no_punct)

    if _is_guarded(raw):
        return None
    normalized_raw = normalize_voice_command(raw)
    if _is_guarded(normalized_raw):
        return None

    body_stripped = normalized_raw.rstrip(" .!")
    body_norm = re.sub(r"\s+", " ", body_stripped.casefold().replace("ё", "е")).strip()
    if not body_norm:
        return None

    # 0. Task control & annotation clear commands (only when no explicit target app).
    if not target:
        if task_plan := _task_control_plan(body_norm):
            return task_plan

    target_key = _canonical_app(target)
    explicit_non_special_target = bool(target and target_key not in _BROWSER_KEYS and target_key != "discord")
    target_is_browser = target_key in _BROWSER_KEYS
    target_is_discord = target_key == "discord"
    target_is_notepad = target_key == "блокнот"
    target_is_calc = target_key == "калькулятор"
    active_stem = _exe_stem(active_app or "")
    active_is_browser = bool(active_app and is_browser_exe(active_app))
    active_is_discord = bool(active_app and is_discord_exe(active_app))
    active_is_notepad = active_stem in _NOTEPAD_EXES
    active_is_calc = active_stem in _CALC_EXES
    active_is_steam = active_stem in _STEAM_EXES

    # Strip explicit inline app prefixes or trailing qualifiers.
    explicit_browser: str | None = None
    explicit_discord = False
    explicit_calc = False
    explicit_notepad = False
    explicit_steam = False

    if match := _IN_BROWSER_PREFIX.fullmatch(body_stripped):
        explicit_browser = _canonical_app(match.group(1))
        body_stripped = match.group(2).strip()
    elif match := _OPEN_IN_BROWSER_RE.fullmatch(body_stripped):
        explicit_browser = _canonical_app(match.group(1))
        body_stripped = "открой " + match.group(2).strip()
    elif match := _IN_DISCORD_PREFIX.fullmatch(body_stripped):
        explicit_discord = True
        body_stripped = match.group(1).strip()
    elif match := _IN_CALC_PREFIX.fullmatch(body_stripped):
        explicit_calc = True
        body_stripped = match.group(1).strip()
    elif match := _IN_NOTEPAD_PREFIX.fullmatch(body_stripped):
        explicit_notepad = True
        body_stripped = match.group(1).strip()
    elif match := _OPEN_IN_NOTEPAD_RE.fullmatch(body_stripped):
        explicit_notepad = True
        body_stripped = "открой " + match.group(1).strip()
    elif match := _IN_STEAM_PREFIX.fullmatch(body_stripped):
        explicit_steam = True
        body_stripped = match.group(1).strip()
    elif not target and (match := _TRAILING_DISCORD_SUFFIX.fullmatch(body_stripped)):
        explicit_discord = True
        body_stripped = match.group(1).strip()
    elif not target and (match := _TRAILING_BROWSER_SUFFIX.fullmatch(body_stripped)):
        explicit_browser = _canonical_app(match.group(2))
        body_stripped = match.group(1).strip()

    body_norm = re.sub(r"\s+", " ", body_stripped.casefold().replace("ё", "е")).strip()
    if not body_norm or _is_guarded(body_stripped):
        return None

    # 1. Safe window closing (must NOT hijack "закрой вкладку").
    if not any((explicit_browser, explicit_discord, explicit_calc, explicit_notepad, explicit_steam, target)):
        close_candidate = normalize_window_query(body_stripped)
        if match := _CLOSE_RE.fullmatch(close_candidate):
            app_key = _canonical_app(match.group(1))
            if app_key and app_key in _CLOSE_KEYS:
                display = _APP_DISPLAY[app_key]
                return AppPlan(
                    kind="close",
                    app=app_key,
                    confirm=(app_key != "калькулятор"),
                    summary=f"Закрываю {display}.",
                )
        # Allow closing with filler between verb and app: "закрой уже открытый калькулятор".
        if re.match(r"^закрой\s+", body_stripped, re.I):
            rest = normalize_window_query(re.sub(r"^закрой\s+", "", body_stripped, count=1, flags=re.I))
            app_key = _canonical_app(rest)
            if app_key and app_key in _CLOSE_KEYS:
                display = _APP_DISPLAY[app_key]
                return AppPlan(
                    kind="close",
                    app=app_key,
                    confirm=(app_key != "калькулятор"),
                    summary=f"Закрываю {display}.",
                )

    # 2. Calculator expression (ONLY when Calculator is targeted, named, or active with calc verb).
    if explicit_calc or target_is_calc or (active_is_calc and not any((explicit_browser, explicit_discord, explicit_notepad, explicit_steam, target)) and _CALC_VERB_RE.match(body_norm)):
        expr = parse_calculator_expression(body_stripped)
        if expr is not None:
            return AppPlan(
                kind="calculate",
                app="калькулятор",
                expression=expr,
                summary=f"Вычисляю {expr} в Калькуляторе.",
            )
        if explicit_calc or target_is_calc:
            return None

    # 3. Notepad new empty tab (Ctrl+N).
    if _NEW_EMPTY_TAB_RE.fullmatch(body_norm) and (
        explicit_notepad or target_is_notepad or (active_is_notepad and not explicit_browser and not target_is_browser)
    ):
        return AppPlan(
            kind="steps",
            app="блокнот",
            actions=(_key_action("ctrl", "n"),),
            allow_title_change=True,
            summary="Открываю новую пустую вкладку в Блокноте.",
        )

    # 4. Steam library & game launch.
    if not any((explicit_browser, explicit_discord, explicit_notepad, explicit_calc)):
        if body_norm in _STEAM_LIBRARY_SET or (
            (explicit_steam or target_key == "steam") and body_norm in {"открой библиотеку", "библиотека", "библиотеку"}
        ):
            return AppPlan(
                kind="steam_library",
                app="steam",
                allow_title_change=True,
                summary="Открываю библиотеку Steam.",
            )
        for pattern in _STEAM_LAUNCH_PATTERNS:
            if match := pattern.fullmatch(body_stripped):
                game = _safe_literal_arg(match.group(1), limit=100)
                if game is not None:
                    return AppPlan(
                        kind="steam_launch",
                        app="steam",
                        game_name=game,
                        allow_title_change=True,
                        summary=f"Запускаю «{game}» в Steam.",
                    )
        if (explicit_steam or target_key == "steam" or active_is_steam) and (
            match := re.fullmatch(r"(?:запусти|открой)(?: игру)?[,: ]+(.+)", body_stripped, re.I)
        ):
            if explicit_steam or target_key == "steam" or re.match(r"^(?:запусти|открой) игру\b", body_norm):
                game = _safe_literal_arg(match.group(1), limit=100)
                if game is not None and not _canonical_app(game) and game.casefold() != "библиотеку":
                    return AppPlan(
                        kind="steam_launch",
                        app="steam",
                        game_name=game,
                        allow_title_change=True,
                        summary=f"Запускаю «{game}» в Steam.",
                    )

    # 5. Combined Discord launch + server + channel (must precede _ACTIVATE_RE).
    allow_discord = not explicit_browser and not target_is_browser and not explicit_steam and not target_is_notepad and not target_is_calc
    if allow_discord and (not explicit_non_special_target or explicit_discord or target_is_discord):
        if match := _DISCORD_OPEN_SERVER_CHANNEL_RE.fullmatch(body_stripped):
            server = _safe_literal_arg(match.group(1), limit=100)
            channel = _safe_literal_arg(match.group(2), limit=100)
            if server is not None and channel is not None:
                return AppPlan(
                    kind="discord_switch",
                    app="discord",
                    server=server,
                    query=channel,
                    actions=(_key_action("ctrl", "k"), _type_action(channel), _key_action("enter")),
                    allow_title_change=True,
                    summary=f"Перехожу на сервер «{server}», канал «{channel}» в Discord.",
                )
        if match := _DISCORD_OPEN_CHANNEL_FIRST_RE.fullmatch(body_stripped):
            channel = _safe_literal_arg(match.group(1), limit=100)
            server = _safe_literal_arg(match.group(2), limit=100)
            if server is not None and channel is not None:
                return AppPlan(
                    kind="discord_switch",
                    app="discord",
                    server=server,
                    query=channel,
                    actions=(_key_action("ctrl", "k"), _type_action(channel), _key_action("enter")),
                    allow_title_change=True,
                    summary=f"Перехожу на сервер «{server}», канал «{channel}» в Discord.",
                )
        if match := _DISCORD_OPEN_CHANNEL_RE.fullmatch(body_stripped):
            channel = _safe_literal_arg(match.group(1), limit=100)
            if channel is not None:
                return AppPlan(
                    kind="discord_switch",
                    app="discord",
                    query=channel,
                    actions=(_key_action("ctrl", "k"), _type_action(channel), _key_action("enter")),
                    allow_title_change=True,
                    summary=f"Перехожу к «{channel}» в Discord.",
                )

    target_browser = explicit_browser or (target_key if target_is_browser else None)
    browser_app = target_browser or (None if active_is_browser else "браузер")
    mentions_discord = explicit_discord or target_is_discord or bool(
        re.search(r"(?<!\w)(?:дискорд\w*|discord)(?!\w)", body_norm)
    )
    discord_app = "discord" if (mentions_discord or not active_is_discord) else None

    # 6. Explicit app activation / switching (supports filler phrases like "уже открытое окно Firefox").
    if not any((explicit_browser, explicit_discord, explicit_calc, explicit_notepad, explicit_steam, target)):
        if match := _ACTIVATE_RE.fullmatch(body_stripped):
            app_key = _canonical_app(match.group(1))
            if app_key in _OPEN_ACTIVATE_KEYS:
                return AppPlan(
                    kind="activate",
                    app=app_key,
                    allow_title_change=True,
                    summary=f"Перехожу в {_APP_DISPLAY[app_key]}.",
                )
        if match := re.match(r"^(переключись на|перейди в|активируй|открой|запусти)\s+(.+)$", body_stripped, re.I):
            rest = normalize_window_query(match.group(2))
            app_key = _canonical_app(rest)
            if app_key in _OPEN_ACTIVATE_KEYS:
                return AppPlan(
                    kind="activate",
                    app=app_key,
                    allow_title_change=True,
                    summary=f"Перехожу в {_APP_DISPLAY[app_key]}.",
                )

    # 7. In-page search (Ctrl+F) works in browsers, Discord, and desktop apps.
    if match := _PAGE_FIND_RE.fullmatch(body_stripped):
        term = _safe_literal_arg(match.group(1), limit=200)
        if term is not None:
            return AppPlan(
                kind="steps",
                app=explicit_browser or ("discord" if explicit_discord else target_key),
                actions=(_key_action("ctrl", "f"), _type_action(term), _key_action("enter")),
                allow_title_change=False,
                summary=f"Ищу на странице «{term}».",
            )

    # 8. Discord shortcuts & Quick Switcher.
    if allow_discord and not explicit_non_special_target:
        if re.fullmatch(
            r"(?:выключи|включи|переключи|замьють|размьють|отключи|заглуши) микрофон(?: в (?:дискорде|discord))?",
            body_norm,
        ) and (mentions_discord or (active_is_discord and body_norm.startswith(("замьють", "размьють")))):
            return AppPlan(
                kind="steps",
                app="discord" if mentions_discord else discord_app,
                actions=(_key_action("ctrl", "shift", "m"),),
                allow_title_change=False,
                summary="Переключаю микрофон в Discord.",
            )
        if re.fullmatch(
            r"(?:выключи|включи|переключи|заглуши|отключи) звук в (?:дискорде|discord)",
            body_norm,
        ) or (
            (explicit_discord or target_is_discord)
            and re.fullmatch(r"(?:выключи|включи|переключи|заглуши|отключи) звук", body_norm)
        ):
            return AppPlan(
                kind="steps",
                app="discord",
                actions=(_key_action("ctrl", "shift", "d"),),
                allow_title_change=False,
                summary="Переключаю звук в Discord.",
            )
        if match := _DISCORD_SWITCH_RE.fullmatch(body_stripped):
            name = _safe_literal_arg(match.group(1), limit=100)
            if name is not None:
                return AppPlan(
                    kind="discord_switch",
                    app=discord_app,
                    query=name,
                    actions=(_key_action("ctrl", "k"), _type_action(name), _key_action("enter")),
                    allow_title_change=True,
                    summary=f"Перехожу к «{name}» в Discord.",
                )
        if (mentions_discord or active_is_discord) and (match := _DISCORD_CHAT_RE.fullmatch(body_stripped)):
            name = _safe_literal_arg(match.group(1), limit=100)
            if name is not None:
                return AppPlan(
                    kind="discord_switch",
                    app=discord_app,
                    query=name,
                    actions=(_key_action("ctrl", "k"), _type_action(name), _key_action("enter")),
                    allow_title_change=True,
                    summary=f"Перехожу к «{name}» в Discord.",
                )
        if match := _DISCORD_SEARCH_RE.fullmatch(body_stripped):
            term = _safe_literal_arg(match.group(1), limit=200)
            if term is not None:
                return AppPlan(
                    kind="search",
                    app="discord",
                    query=term,
                    actions=(_key_action("ctrl", "f"), _type_action(term), _key_action("enter")),
                    allow_title_change=False,
                    summary=f"Ищу в Discord: {term}",
                )
        if (explicit_discord or target_is_discord) and (
            match := re.fullmatch(r"(?:найди|поищи|поиск)[,: ]+(.+)", body_stripped, re.I)
        ):
            term = _safe_literal_arg(match.group(1), limit=200)
            if term is not None and not _LOCAL_FILE_SEARCH.search(term):
                return AppPlan(
                    kind="search",
                    app="discord",
                    query=term,
                    actions=(_key_action("ctrl", "f"), _type_action(term), _key_action("enter")),
                    allow_title_change=False,
                    summary=f"Ищу в Discord: {term}",
                )
        if body_norm in {"открой быстрый переход", "быстрый переход", "быстрый поиск в дискорде"} or (
            body_norm == "быстрый поиск" and (mentions_discord or active_is_discord)
        ):
            return AppPlan(
                kind="steps",
                app="discord" if (mentions_discord or not active_is_discord) else None,
                actions=(_key_action("ctrl", "k"),),
                allow_title_change=True,
                summary="Открываю быстрый переход в Discord.",
            )
        if body_norm == "следующий канал" and (mentions_discord or active_is_discord or not active_app):
            return AppPlan(
                kind="steps",
                app=discord_app,
                actions=(_key_action("alt", "down"),),
                allow_title_change=True,
                summary="Переключаю на следующий канал.",
            )
        if body_norm == "предыдущий канал" and (mentions_discord or active_is_discord or not active_app):
            return AppPlan(
                kind="steps",
                app=discord_app,
                actions=(_key_action("alt", "up"),),
                allow_title_change=True,
                summary="Переключаю на предыдущий канал.",
            )

    # 9. Browser video search, web search, URL navigation, and tab/page shortcuts.
    if explicit_discord or target_is_discord or explicit_notepad or explicit_calc or explicit_steam or explicit_non_special_target:
        return None

    for pattern in _VIDEO_SEARCH_PATTERNS:
        if match := pattern.fullmatch(body_stripped):
            term = _safe_search_text(match.group(1))
            if term is not None:
                video_url = "https://www.youtube.com/results?search_query=" + quote_plus(term)
                return AppPlan(
                    kind="search",
                    app=browser_app,
                    query=term,
                    url=video_url,
                    actions=(_key_action("ctrl", "t"), _type_action(video_url), _key_action("enter")),
                    allow_title_change=True,
                    summary=f"Ищу видео на YouTube: {term}",
                )
            return None

    for pattern in _WEB_SEARCH_PATTERNS:
        if match := pattern.fullmatch(body_stripped):
            term = _safe_search_text(match.group(1))
            if term is not None:
                search_url = "https://www.google.com/search?q=" + quote_plus(term)
                return AppPlan(
                    kind="search",
                    app=browser_app,
                    query=term,
                    url=search_url,
                    actions=(_key_action("ctrl", "t"), _type_action(search_url), _key_action("enter")),
                    allow_title_change=True,
                    summary=f"Ищу в браузере: {term}",
                )
            return None

    if (explicit_browser or target_is_browser) and (
        match := re.fullmatch(r"(?:найди|поищи|ищи)[,: ]+(.+)", body_stripped, re.I)
    ):
        term = _safe_search_text(match.group(1))
        if term is not None:
            search_url = "https://www.google.com/search?q=" + quote_plus(term)
            return AppPlan(
                kind="search",
                app=explicit_browser or target_key,
                query=term,
                url=search_url,
                actions=(_key_action("ctrl", "t"), _type_action(search_url), _key_action("enter")),
                allow_title_change=True,
                summary=f"Ищу в браузере: {term}",
            )
        return None

    for idx, pattern in enumerate(_OPEN_URL_PATTERNS):
        if match := pattern.fullmatch(body_stripped):
            resolved = validate_http_url(match.group(1))
            if resolved is not None:
                url, display = resolved
                new_tab = idx < 3
                nav_key = _key_action("ctrl", "t" if new_tab else "l")
                return AppPlan(
                    kind="url",
                    app=browser_app,
                    url=url,
                    actions=(nav_key, _type_action(url), _key_action("enter")),
                    allow_title_change=True,
                    summary=f"Открываю {display}.",
                )
            break

    if explicit_browser:
        resolved = validate_http_url(body_stripped)
        if resolved is not None:
            url, display = resolved
            return AppPlan(
                kind="url",
                app=explicit_browser,
                url=url,
                actions=(_key_action("ctrl", "l"), _type_action(url), _key_action("enter")),
                allow_title_change=True,
                summary=f"Открываю {display}.",
            )

    explicit_browser_words = bool(
        explicit_browser
        or target_is_browser
        or active_is_browser
        or re.search(r"(?<!\w)(?:вкладк\w*|страниц\w*|браузер\w*)(?!\w)", body_norm)
        or (not active_app and body_norm == "вернись назад")
    )
    if explicit_browser_words:
        if target_is_browser or explicit_browser:
            if body_norm in {"обнови", "перезагрузи"}:
                return AppPlan(
                    kind="steps", app=browser_app, actions=(_key_action("ctrl", "r"),),
                    allow_title_change=True, summary="Обновляю страницу.",
                )
            if body_norm == "назад":
                return AppPlan(
                    kind="steps", app=browser_app, actions=(_key_action("alt", "left"),),
                    allow_title_change=True, summary="Возвращаюсь назад.",
                )
        return _browser_tab_plan(body_norm, browser_app=browser_app)

    return None
