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
_CTX_ADJ = (
    r"(?:уже\s+)?(?:открыт(?:ом|ое|ый|ую|ой)|активн(?:ом|ое|ый|ую|ой)|"
    r"текущ(?:ем|ее|ий|ую|ей)|запущенн(?:ом|ое|ый|ую|ой)|"
    r"нов(?:ом|ое|ый|ую|ой)|эт(?:ом|о|от|у|ой)|пуст(?:ом|ое|ой|ую))"
)
_CTX_NOUN = r"(?:окн[еоа]|вкладк[еуи])"
_NOTEPAD_IN = rf"в\s+(?:{_CTX_ADJ}\s+){{0,2}}(?:{_CTX_NOUN}\s+)?(?:блокнот[еа]?|notepad)"
_IN_BROWSER_PREFIX = re.compile(
    rf"^в (?:{_CTX_ADJ}\s+){{0,2}}(?:{_CTX_NOUN}\s+)?({_BROWSER_PATTERN})[,: ]+(.+)$",
    re.I,
)
_OPEN_IN_BROWSER_RE = re.compile(r"^(?:открой|зайди|перейди) в (" + _BROWSER_PATTERN + r")[,: ]+(?:на |сайт )?(.+)$", re.I)
_IN_DISCORD_PREFIX = re.compile(r"^в (?:discord|дискорде?)[,: ]+(.+)$", re.I)
_IN_CALC_PREFIX = re.compile(
    r"^в (?:(?:уже )?(?:открытом|активном|текущем|запущенном) )?(?:окне )?(?:калькуляторе|calculator|calc)[,: ]+(.+)$",
    re.I,
)
_IN_NOTEPAD_PREFIX = re.compile(rf"^{_NOTEPAD_IN}[,: ]+(.+)$", re.I)
_OPEN_IN_NOTEPAD_RE = re.compile(rf"^(?:открой|создай) {_NOTEPAD_IN}[,: ]+(.+)$", re.I)
_IN_STEAM_PREFIX = re.compile(
    r"^в (?:(?:уже )?(?:открытом|активном|текущем|запущенном) )?(?:окне )?(?:steam|стиме?)[,: ]+(.+)$",
    re.I,
)
_IN_EXPLORER_PREFIX = re.compile(
    r"^в (?:(?:уже )?(?:открытом|активном|текущем|запущенном) )?(?:окне )?(?:проводнике|explorer)[,: ]+(.+)$",
    re.I,
)
_EXPLORER_FOLDERS: dict[str, tuple[str, str, str]] = {
    "загрузки": ("Downloads", "Downloads", "Загрузки"),
    "загрузок": ("Downloads", "Downloads", "Загрузки"),
    "downloads": ("Downloads", "Downloads", "Загрузки"),
    "документы": ("Documents", "Personal", "Документы"),
    "документов": ("Documents", "Personal", "Документы"),
    "documents": ("Documents", "Personal", "Документы"),
    "рабочий стол": ("Desktop", "Desktop", "Рабочий стол"),
    "рабочего стола": ("Desktop", "Desktop", "Рабочий стол"),
    "desktop": ("Desktop", "Desktop", "Рабочий стол"),
    "изображения": ("Pictures", "My Pictures", "Изображения"),
    "изображений": ("Pictures", "My Pictures", "Изображения"),
    "картинки": ("Pictures", "My Pictures", "Изображения"),
    "pictures": ("Pictures", "My Pictures", "Изображения"),
    "музыка": ("Music", "My Music", "Музыка"),
    "музыку": ("Music", "My Music", "Музыка"),
    "музыки": ("Music", "My Music", "Музыка"),
    "music": ("Music", "My Music", "Музыка"),
    "видео": ("Videos", "My Video", "Видео"),
    "videos": ("Videos", "My Video", "Видео"),
    "домашнюю папку": ("", "Profile", "Домашняя папка"),
    "профиль": ("", "Profile", "Профиль"),
}
_TRAILING_DISCORD_SUFFIX = re.compile(r"^(.+?)[, ]+в (?:discord|дискорде)$", re.I)
_TRAILING_BROWSER_SUFFIX = re.compile(
    r"^(.+?)[, ]+в (браузере|яндекс браузере|yandex browser|(?:google )?chrome|хроме|"
    r"(?:microsoft )?edge|эдже|firefox|фаерфоксе)$",
    re.I,
)
_CALC_VERB_RE = re.compile(r"^(?:вычисли|посчитай|умножь|сложи|раздели|подели|вычти|прибавь)\b", re.I)
_OPEN_AND_CALC_RE = re.compile(
    r"^(?:открой|запусти)\s+(?:(?:уже\s+)?(?:открытый|активный|текущий|запущенный)\s+)?"
    r"(?:окно\s+)?(?:калькулятор|calculator|calc)"
    r"(?:\s*,\s*|\s+)(?:(?:и|затем|потом|после этого)\s+)*"
    r"((?:вычисли|посчитай|умножь|сложи|раздели|подели|вычти|прибавь)\b.+)$",
    re.I,
)
_SAME_TAB_RE = re.compile(r"\bв\s+(?:этой|текущей|активной)\s+вкладке\b", re.I)
_SEARCH_CONSTRAINT_PATTERNS = (
    re.compile(
        r"[.;,!—–-]\s*(?:и\s+)?(?:только\s+)?(?:покажи|выведи|открой)\s+(?:мне\s+)?"
        r"(?:список\s+|страницу\s+)?результат(?:ы|ов)?(?:\s+поиска)?.*$",
        re.I,
    ),
    re.compile(
        r"[.;,!—–-]\s*(?:(?:и|но|а)\s+)?не\s+"
        r"(?:запускай|открывай|включай|воспроизводи|кликай|переходи|нажимай)(?:\s+.*)?$",
        re.I,
    ),
    re.compile(
        r"[.;,!—–-]\s*(?:(?:и|но)\s+)?без\s+(?:запуска|открытия|воспроизведения)(?:\s+.*)?$",
        re.I,
    ),
    re.compile(
        r"[.;,!—–-]\s*только\s+результат(?:ы|ов)?(?:\s+поиска)?.*$",
        re.I,
    ),
    re.compile(
        r"\s+(?:и\s+)?(?:только\s+)?(?:покажи|выведи|открой)\s+(?:мне\s+)?"
        r"(?:список\s+|страницу\s+)?результат(?:ы|ов)\s+поиска.*$",
        re.I,
    ),
    re.compile(
        r"\s+(?:(?:и|но|а)\s+)?не\s+"
        r"(?:запускай|открывай|включай|воспроизводи|кликай|переходи|нажимай)(?:\s+.*)?$",
        re.I,
    ),
    re.compile(
        r"\s+(?:(?:и|но)\s+)?без\s+(?:запуска|открытия|воспроизведения)(?:\s+.*)?$",
        re.I,
    ),
    re.compile(
        r"\s+только\s+результат(?:ы|ов)\s+поиска.*$",
        re.I,
    ),
)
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

_PC_TASK_PREFIX_STRIP_RE = re.compile(r"^(?:задач[аи]\s+(?:на|для)\s+пк|задача\s+пк)[,: ]+", re.I)
_PC_ACTION_LOOKAHEAD = (
    r"(?:открой|запусти|добавь|добавить|допиши|дописать|впиши|припиши|напечатай|напиши|введи|набери|"
    r"замени|заменить|удали|удалить|убери|сотри|очисти|очистить|исправь|отредактируй|поменяй|поменять|нажми|кликни|"
    r"перейди|переключись|закрой|вычисли|посчитай|прокрути|пролистай|покажи|посмотри|"
    r"найди|поищи|в\s+(?:блокноте|калькуляторе|дискорде|браузере|хроме|эдже|фаерфоксе|стиме)|"
    r"блокнот[е]?|калькулятор[е]?|дискорд[е]?|браузер[е]?|хром[е]?|эдж[е]?|фаерфокс[е]?|"
    r"стим[е]?|steam|discord|firefox|chrome|edge)"
)
_VOSK_TASK_PREFIX_RE = re.compile(
    rf"^(?:задач[аиу]\s+(?:на|но)\s+пока|подач[аиу]\s+(?:на|но)\s+пока|задачи\s+на\s+пк)"
    rf"(?=[,: ]+{_PC_ACTION_LOOKAHEAD}\b)",
    re.I,
)
_DROPPED_IN_APP_RE = re.compile(
    r"(?<!\w)(добавь|допиши|впиши|припиши|напечатай|напиши|введи|замени|удали|сотри|очисти|вычисли|посчитай)\s+"
    r"(блокноте|калькуляторе|дискорде|браузере|хроме|эдже|фаерфоксе|стиме)(?!\w)",
    re.I,
)
_CLIPPED_NOTEPAD_PREPOSITION = re.compile(
    r"^(?=блокноте[ ,:]+(?:добавь|допиши|напечатай|введи|напиши|замени|поменяй)\b)", re.I,
)
_VOSK_TEXT_OF_APP_RE = re.compile(
    r"(?<!\w)(замени|заменить|поменяй|поменять|измени|удали|очисти|выдели|прочитай)\s+текст(?:ов|у)\s+"
    r"(блокноте|калькуляторе|дискорде|браузере|хроме|эдже|фаерфоксе|стиме)(?!\w)",
    re.I,
)
_INFINITIVE_MAP = {
    "напечатать": "напечатай",
    "написать": "напиши",
    "ввести": "введи",
    "набрать": "набери",
    "добавить": "добавь",
    "дописать": "допиши",
    "заменить": "замени",
    "поменять": "поменяй",
    "удалить": "удали",
    "очистить": "очисти",
    "вычислить": "вычисли",
    "посчитать": "посчитай",
    "перейти": "перейди",
    "открыть": "открой",
    "закрыть": "закрой",
}
_LEADING_INF_RE = re.compile(
    r"^((?:задач[аи]\s+(?:на|для)\s+пк|задача\s+пк)[,: ]+)?"
    r"(заменить|добавить|дописать|поменять|удалить|очистить)"
    r"(?=\s+(?:текст(?:ов|у)?\s+|в\s+|(?:вторую|новую|следующую)\s+строку|(?:блокноте|калькуляторе|дискорде|браузере|хроме|эдже|фаерфоксе|стиме)\b))",
    re.I,
)
_AFTER_OPEN_INF_RE = re.compile(
    rf"((?:открой|запусти)\s+(?:{_APP_PATTERN})(?:\s*,\s*|\s+)(?:(?:и|затем|потом)\s+)+)"
    r"(напечатать|написать|ввести|набрать|добавить|дописать|заменить|удалить|очистить|"
    r"вычислить|посчитать|перейти|открыть|закрыть)(?!\w)",
    re.I,
)
_OPEN_TYPING_PAYLOAD_RE = re.compile(
    rf"^((?:открой|запусти)\s+(?:{_APP_PATTERN})(?:\s*,\s*|\s+)(?:(?:и|затем|потом)\s+)+"
    r"(?:напечатай|набери|введи|напиши)(?: текст)?[ :]+)(.+)$",
    re.I,
)

_APPEND_VERB = r"(?:добавь|допиши|впиши|припиши)"
_REPLACE_VERB = r"(?:замени|поменяй)"
_LINE_SPEC = r"(?:(?:вторую|новую|следующую)\s+строку|с\s+новой\s+строки)"
_REPLACE_OBJ = r"(?:(?:весь\s+)?текст|вс[её](?:\s+текст|\s+содержимое)?|содержимое)"
# Stop correcting speech at the start of a literal, including unquoted text.
_LITERAL_HEAD = re.compile(
    rf"^(?:(?:задач[аиу]|подач[аиу])\s+(?:(?:на|но|для)\s+)?(?:пк|пока)[,: ]+)?"
    rf"(?:(?:{_NOTEPAD_IN})[,: ]+|(?:открой|запусти)\s+блокнот[ ,]+(?:и |затем |потом )+)?(?:"
    rf"(?:{_APPEND_VERB}|добавить|дописать)\s+(?:(?:{_NOTEPAD_IN}|блокноте)\s+)?{_LINE_SPEC}(?:\s+{_NOTEPAD_IN})?"
    rf"|(?:{_REPLACE_VERB}|заменить|поменять)\s+(?:(?:{_REPLACE_OBJ}|текстов|тексту|{_NOTEPAD_IN}|блокноте)\s+){{0,2}}на"
    r"|(?:напечатай|напечатать|введи|ввести|набери|набрать|напиши|написать)(?: текст)?)"
    r"[: —–-]+(?=\S)", re.I,
)
_APPEND_INLINE_1 = re.compile(rf"^{_APPEND_VERB}\s+{_NOTEPAD_IN}\s+{_LINE_SPEC}(?:\s*[:—–-]\s*|\s+)(.+)$", re.I)
_APPEND_INLINE_2 = re.compile(rf"^{_APPEND_VERB}\s+{_LINE_SPEC}\s+{_NOTEPAD_IN}(?:\s*[:—–-]\s*|\s+)(.+)$", re.I)
_APPEND_LOCAL = re.compile(rf"^{_APPEND_VERB}\s+{_LINE_SPEC}(?:\s*[:—–-]\s*|\s+)(.+)$", re.I)
_APPEND_MISSING_1 = re.compile(rf"^{_APPEND_VERB}\s+{_NOTEPAD_IN}\s+{_LINE_SPEC}\s*[:—–-]?$", re.I)
_APPEND_MISSING_2 = re.compile(rf"^{_APPEND_VERB}\s+{_LINE_SPEC}\s+{_NOTEPAD_IN}\s*[:—–-]?$", re.I)
_APPEND_MISSING_LOCAL = re.compile(rf"^{_APPEND_VERB}\s+{_LINE_SPEC}\s*[:—–-]?$", re.I)
_REPLACE_INLINE_1 = re.compile(rf"^{_REPLACE_VERB}\s+(?:{_REPLACE_OBJ}\s+)?{_NOTEPAD_IN}\s+на(?:\s*[:—–-]\s*|\s+)(.+)$", re.I)
_REPLACE_INLINE_2 = re.compile(rf"^{_REPLACE_VERB}\s+{_NOTEPAD_IN}\s+(?:{_REPLACE_OBJ}\s+)?на(?:\s*[:—–-]\s*|\s+)(.+)$", re.I)
_REPLACE_LOCAL = re.compile(rf"^{_REPLACE_VERB}\s+(?:{_REPLACE_OBJ}\s+)?на(?:\s*[:—–-]\s*|\s+)(.+)$", re.I)
_REPLACE_MISSING_1 = re.compile(rf"^{_REPLACE_VERB}\s+{_REPLACE_OBJ}\s+{_NOTEPAD_IN}\s*[:—–-]?$", re.I)
_REPLACE_MISSING_2 = re.compile(rf"^{_REPLACE_VERB}\s+{_NOTEPAD_IN}(?:\s+{_REPLACE_OBJ})?\s*[:—–-]?$", re.I)
_REPLACE_MISSING_LOCAL = re.compile(rf"^{_REPLACE_VERB}(?:\s+{_REPLACE_OBJ})?\s*[:—–-]?$", re.I)

_CLARIFY_CANCEL_RE = re.compile(
    r"^(?:стоп|отмена|отмени|не\s+надо|не\s+нужно|хватит|ничего)(?:\s|[.!]|$)", re.I,
)
_CLARIFY_QUESTION_RE = re.compile(
    r"^(?:сколько|который\s+час|какая\s+погода|что\s+такое|как\s)", re.I,
)
_CLARIFY_CONSENT_RE = re.compile(
    r"^(?:(?:да|хорошо|ладно|конечно|разрешаю|ок|окей)"
    r"(?:[,\s]+(?:разрешаю|можно|использовать\s+клавиатуру|используй\s+клавиатуру|клавиатуру))*)"
    r"(?:[,\s:.—–-]+|$)",
    re.I,
)
_CLARIFY_TYPING_RE = re.compile(
    r"^(?:напиши|напечатай|введи|добавь|допиши)(?:\s*[:—–-]\s*|\s+)", re.I,
)
_CLARIFY_SLOT_RE = {
    "line_text": re.compile(
        r"^(?:(?:текст\s+)?(?:второй|новой|следующей|этой)?\s*строк[иау]|"
        r"вторая\s+строка|новая\s+строка|строка|текст)(?:\s*[:—–-]\s*|\s+)",
        re.I,
    ),
    "replace_text": re.compile(
        r"^(?:(?:замени(?:ть)?|поменяй)\s+на|новый\s+текст|текст|замени(?:ть)?|поменяй|на)(?:\s*[:—–-]\s*|\s+)",
        re.I,
    ),
    "type_text": re.compile(r"^текст(?:\s*[:—–-]\s*|\s+)", re.I),
}


@dataclass(frozen=True)
class AppPlan:
    kind: str  # "activate" | "steps" | "url" | "search" | "discord_switch" | "close" | "calculate" | "steam_library" | "steam_launch" | "annotate_clear" | "pause" | "resume" | "status" | "text_edit" | "set_mode" | "window_state"
    app: str | None = None
    actions: tuple[dict, ...] = ()
    url: str = ""
    query: str = ""
    expression: str = ""
    expected_result: str = ""
    game_name: str = ""
    server: str = ""
    edit_op: str = ""  # "append_line" | "replace_all" | "type"
    text: str = ""
    missing_param: str = ""  # "line_text" | "replace_text" | "type_text"
    allow_title_change: bool = False
    open_in_new_tab: bool = True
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


_NON_APP_WORDS = frozenset({
    "вкладку", "текущую вкладку", "эту вкладку", "новую вкладку",
    "окно", "текущее окно", "это окно", "активное окно", "окна", "все окна",
    "дверь", "тему", "вопрос", "глаза", "рот", "душу", "секрет", "секрет успеха",
    "файл", "папку", "документ", "параметры", "настройки", "загрузки",
    "рабочий стол", "изображения", "музыку", "видео", "корзину",
    "диспетчер задач", "панель управления", "ножницы",
})
_UNDO_COMMANDS = frozenset({"отмени последнее действие", "отмени действие"})


def _resolve_installed_app(name: str) -> dict | None:
    if not isinstance(name, str):
        return None
    cleaned = _strip_outer_quotes(normalize_window_query(name)).strip(" .!?")
    if not cleaned or len(cleaned) > 80 or any(sep in cleaned for sep in ("/", "\\", ":", "\x00")):
        return None
    stem = cleaned.casefold().removesuffix(".exe").strip()
    if not stem or stem in _EXCLUDED_EXES:
        return None
    try:
        from .pc_app_discovery import resolve_installed_app
    except ImportError:
        return None
    try:
        entry = resolve_installed_app(cleaned)
    except Exception:
        return None
    if not isinstance(entry, dict) or not isinstance(entry.get("name"), str) or not entry["name"].strip():
        return None
    entry_stem = str(entry.get("stem", "")).casefold().removesuffix(".exe")
    if entry_stem in _EXCLUDED_EXES:
        return None
    return entry


def _match_open_window_app(name: str, rows: list[dict]) -> list[dict]:
    try:
        from .pc_app_discovery import match_open_window_app
    except ImportError:
        return []
    try:
        matched = match_open_window_app(name, rows)
    except Exception:
        return []
    return list(matched) if isinstance(matched, list) else []


def _f11_action() -> dict:
    try:
        return _key_action("f11")
    except ControlError:
        return {"action": "key", "keys": ["f11"]}


def find_installed_app(name: str) -> list[str] | None:
    """Safely locate an installed app via known paths, App Paths registry, or discovery."""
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
    if _SAFE_APP_KEY_RE.fullmatch(stem):
        reg_val = _app_paths_from_registry(stem + ".exe")
        if reg_val:
            candidate = Path(reg_val)
            if (candidate.is_absolute() and candidate.suffix.casefold() == ".exe"
                    and candidate.stem.casefold() not in _EXCLUDED_EXES and candidate.is_file()):
                return [str(candidate)]
    entry = _resolve_installed_app(cleaned)
    if entry:
        launch = entry.get("launch")
        if isinstance(launch, list) and launch and all(isinstance(part, str) and part for part in launch):
            return list(launch)
    return None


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
    while True:
        updated = re.sub(
            r"^(?:в\s+н[её]м|в\s+калькуляторе|там|здесь|мне|пожалуйста)[,\s]+",
            "",
            s,
            flags=re.I,
        ).strip()
        if updated == s:
            break
        s = updated
    s = re.sub(
        r"^(умножь|сложи|раздели|подели|вычти|прибавь)"
        r"(?:\s+(?:в\s+н[её]м|в\s+калькуляторе|там|здесь|мне|пожалуйста))+\s+",
        r"\1 ",
        s,
        flags=re.I,
    )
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


def _normalize_segment(segment: str, *, leading: bool = False) -> str:
    segment = re.sub(r"\s+", " ", segment)
    if leading:
        segment = _VOSK_TASK_PREFIX_RE.sub("задача на пк", segment, count=1)
        segment = _LEADING_INF_RE.sub(
            lambda m: (m.group(1) or "") + _INFINITIVE_MAP[m.group(2).casefold()],
            segment,
            count=1,
        )
    segment = _AFTER_OPEN_INF_RE.sub(
        lambda m: m.group(1) + _INFINITIVE_MAP[m.group(2).casefold()],
        segment,
    )
    segment = _VOSK_TEXT_OF_APP_RE.sub(r"\1 текст в \2", segment)
    segment = _DROPPED_IN_APP_RE.sub(r"\1 в \2", segment)
    if payload_match := _OPEN_TYPING_PAYLOAD_RE.fullmatch(segment):
        head, tail = payload_match.group(1), payload_match.group(2)
        for pattern, replacement in _STT_REPLACEMENTS:
            head = pattern.sub(replacement, head)
        return head + tail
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
    # Recorded RU transcripts may start with the locative after a lost short «в».
    # Never infer a target from a missing or unknown application name.
    stripped = _CLIPPED_NOTEPAD_PREPOSITION.sub("в ", stripped, count=1)
    if _IN_APP_TYPING_PREFIX.match(stripped):
        return stripped
    if (m := _LITERAL_HEAD.match(stripped)) and not _QUOTE_CHARS.search(m[0]):
        return _normalize_segment(m[0], leading=True) + stripped[m.end():]
    parts: list[str] = []
    pos = 0
    for match in QUOTED.finditer(stripped):
        parts.append(_normalize_segment(stripped[pos:match.start()], leading=(pos == 0)))
        parts.append(match.group(0))
        pos = match.end()
    parts.append(_normalize_segment(stripped[pos:], leading=(pos == 0)))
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


def _is_non_compound_guarded(raw: str) -> bool:
    if not raw or raw.endswith("?"):
        return True
    norm_undo = re.sub(r"\s+", " ", raw.rstrip(" .!").casefold().replace("ё", "е")).strip()
    if norm_undo in _UNDO_COMMANDS:
        return False
    if _NEGATION.match(raw) or _SERIES_PREFIX.match(raw) or _TYPING_PREFIX.match(raw):
        return True
    try:
        if parse_message(raw) is not None:
            return True
    except ControlError:
        return True
    return False


def _is_guarded(raw: str) -> bool:
    if _is_non_compound_guarded(raw):
        return True
    masked = QUOTED.sub(lambda m: "_" * len(m.group(0)), raw)
    if _COMPOUND_STEP.search(masked):
        return True
    return False


def _strip_search_constraints(raw: str) -> str:
    """Strip trailing display-only / no-autoplay clauses outside quoted spans."""
    s = raw.strip()
    while s:
        masked = QUOTED.sub(lambda m: "_" * len(m.group(0)), s)
        cut = None
        for pattern in _SEARCH_CONSTRAINT_PATTERNS:
            match = pattern.search(masked)
            if match and (cut is None or match.start() < cut):
                cut = match.start()
        if cut is None:
            break
        candidate = s[:cut].rstrip(" .;,!—–-")
        if not candidate.strip():
            break
        s = candidate
    return s.strip()


def _extract_same_tab_flag(text: str) -> tuple[str, bool]:
    masked = QUOTED.sub(lambda m: "_" * len(m.group(0)), text)
    match = _SAME_TAB_RE.search(masked)
    if not match:
        return text, False
    cleaned = (text[:match.start()] + " " + text[match.end():]).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned, True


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


def extract_clarification_text(reply: str, *, slot: str = "line_text") -> str | None:
    """Extract literal text from a short user reply to a clarification prompt."""
    if not isinstance(reply, str):
        return None
    cleaned = reply.strip()
    if (not cleaned or cleaned.endswith("?") or not cleaned.isprintable()
            or _QUOTE_CHARS.search(QUOTED.sub("", cleaned))):
        return None
    if _CLARIFY_CANCEL_RE.match(cleaned) or _CLARIFY_QUESTION_RE.match(cleaned):
        return None

    # Strip repeated consent lead-ins (e.g. "Да, разрешаю клавиатуру. ...").
    if slot != "literal":
        while match := _CLARIFY_CONSENT_RE.match(cleaned):
            cleaned = cleaned[match.end():].strip()
            if not cleaned:
                return None

        # A correction already had its slot name removed by the dialogue.
        if match := _CLARIFY_TYPING_RE.match(cleaned):
            cleaned = cleaned[match.end():].strip()
        slot_re = _CLARIFY_SLOT_RE.get(slot, _CLARIFY_SLOT_RE["line_text"])
        if match := slot_re.match(cleaned):
            cleaned = cleaned[match.end():].strip()
    if not cleaned:
        return None
    if cleaned.endswith("?") or _CLARIFY_CANCEL_RE.match(cleaned) or _CLARIFY_QUESTION_RE.match(cleaned):
        return None

    # Strip outer quotes (and trailing period only when outer-quoted).
    if cleaned.endswith(".") and QUOTED.fullmatch(cleaned[:-1]):
        cleaned = cleaned[:-1]
    if QUOTED.fullmatch(cleaned):
        cleaned = cleaned[1:-1].strip()
    if not cleaned or len(cleaned) > 1000:
        return None
    try:
        return _type_action(cleaned)["text"]
    except ControlError:
        return None


def _text_edit_plan(
    body_stripped: str,
    *,
    local_notepad: bool,
) -> AppPlan | None:
    """Parse natural append_line and replace_all Notepad editing commands."""
    # Append line WITH text.
    for pattern in (_APPEND_INLINE_1, _APPEND_INLINE_2) + ((_APPEND_LOCAL,) if local_notepad else ()):
        if match := pattern.fullmatch(body_stripped):
            value = re.sub(r"^(?:с текстом|и напечатай|и напиши)[,: ]+", "", match.group(1), flags=re.I)
            payload = _safe_literal_arg(value, limit=1000)
            if payload is not None:
                return AppPlan(
                    kind="text_edit",
                    app="блокнот",
                    edit_op="append_line",
                    text=payload,
                    allow_title_change=False,
                    summary=f"Добавляю строку в Блокноте: «{payload}».",
                )
            return None
    # Append line WITHOUT text (clarification slot).
    for pattern in (_APPEND_MISSING_1, _APPEND_MISSING_2) + ((_APPEND_MISSING_LOCAL,) if local_notepad else ()):
        if pattern.fullmatch(body_stripped):
            return AppPlan(
                kind="text_edit",
                app="блокнот",
                edit_op="append_line",
                text="",
                missing_param="line_text",
                allow_title_change=False,
                summary="Что написать в новой строке?",
            )
    # Replace all WITH text.
    for pattern in (_REPLACE_INLINE_1, _REPLACE_INLINE_2) + ((_REPLACE_LOCAL,) if local_notepad else ()):
        if match := pattern.fullmatch(body_stripped):
            payload = _safe_literal_arg(match.group(1), limit=1000)
            if payload is not None:
                return AppPlan(
                    kind="text_edit",
                    app="блокнот",
                    edit_op="replace_all",
                    text=payload,
                    allow_title_change=False,
                    summary=f"Заменяю текст в Блокноте на «{payload}».",
                )
            return None
    # Replace all WITHOUT text (clarification slot).
    for pattern in (_REPLACE_MISSING_1, _REPLACE_MISSING_2) + ((_REPLACE_MISSING_LOCAL,) if local_notepad else ()):
        if pattern.fullmatch(body_stripped):
            return AppPlan(
                kind="text_edit",
                app="блокнот",
                edit_op="replace_all",
                text="",
                missing_param="replace_text",
                allow_title_change=False,
                summary="На какой текст заменить?",
            )
    return None


def _universal_active_plan(norm: str, *, app: str | None = None) -> AppPlan | None:
    if norm in {"сохрани файл", "сохрани документ", "сохрани"}:
        return AppPlan(kind="steps", app=app, actions=(_key_action("ctrl", "s"),), confirm=True, summary="Сохраняю файл.")
    if norm in _UNDO_COMMANDS:
        return AppPlan(kind="steps", app=app, actions=(_key_action("ctrl", "z"),), summary="Отменяю последнее действие.")
    if norm in {"повтори действие", "верни действие"}:
        return AppPlan(kind="steps", app=app, actions=(_key_action("ctrl", "y"),), summary="Повторяю действие.")
    if norm in {"скопируй это", "скопируй текст", "скопируй выделенный текст"}:
        return AppPlan(kind="steps", app=app, actions=(_key_action("ctrl", "c"),), summary="Копирую выделенное.")
    if norm in {"вставь сюда", "вставь текст", "вставь из буфера"}:
        return AppPlan(kind="steps", app=app, actions=(_key_action("ctrl", "v"),), confirm=True, summary="Вставляю из буфера.")
    if norm in {"сделай на весь экран", "на весь экран", "полноэкранный режим", "выйди из полноэкранного режима"}:
        return AppPlan(kind="steps", app=app, actions=(_f11_action(),), allow_title_change=True, summary="Переключаю полноэкранный режим.")
    if norm in {"разверни окно", "разверни это окно", "разверни текущее окно"}:
        return AppPlan(kind="window_state", app=app, query="maximize", summary="Разворачиваю окно.")
    if norm in {"сверни окно", "сверни это окно", "сверни текущее окно"}:
        return AppPlan(kind="window_state", app=app, query="minimize", summary="Сворачиваю окно.")
    if norm in {"восстанови окно", "восстанови размер окна", "восстанови это окно", "восстанови текущее окно"}:
        return AppPlan(kind="window_state", app=app, query="restore", summary="Восстанавливаю размер окна.")
    if not app and norm in {"закрой текущее окно", "закрой это окно", "закрой активное окно"}:
        return AppPlan(kind="close", app=None, confirm=True, summary="Закрываю текущее окно.")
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
    if norm in {"включи режим сразу", "переключи на режим сразу", "перейди в режим сразу"}:
        return AppPlan(kind="set_mode", query="direct", summary="Включила режим «Сразу».")
    if norm in {"включи режим с проверкой", "переключи на режим с проверкой", "перейди в режим с проверкой"}:
        return AppPlan(kind="set_mode", query="review", summary="Включила режим «С проверкой».")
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

    if _is_non_compound_guarded(raw):
        return None
    normalized_raw = normalize_voice_command(raw)
    if _is_non_compound_guarded(normalized_raw):
        return None
    # Allow explicit "Задача на ПК: ..." prefix to reach plan parsing directly.
    normalized_raw = _PC_TASK_PREFIX_STRIP_RE.sub("", normalized_raw).strip()
    if not normalized_raw or _is_non_compound_guarded(normalized_raw):
        return None

    body_stripped = normalized_raw.rstrip(" .!")
    body_norm = re.sub(r"\s+", " ", body_stripped.casefold().replace("ё", "е")).strip()
    if not body_norm:
        return None

    # Allow combined "Открой/запусти Калькулятор и вычисли ..." before compound guard.
    if not target and (calc_open := _OPEN_AND_CALC_RE.fullmatch(body_stripped)):
        expr = parse_calculator_expression(calc_open.group(1))
        if expr is not None:
            return AppPlan(
                kind="calculate",
                app="калькулятор",
                expression=expr,
                summary=f"Вычисляю {expr} в Калькуляторе.",
            )
        return None

    if _is_guarded(body_stripped):
        return None

    # 0. Task control, mode switch, and universal active-window commands.
    if not target:
        if task_plan := _task_control_plan(body_norm):
            return task_plan
        if uni_plan := _universal_active_plan(body_norm):
            return uni_plan

    target_key = _canonical_app(target)
    explicit_non_special_target = bool(target and target_key not in _BROWSER_KEYS and target_key != "discord")
    target_is_browser = target_key in _BROWSER_KEYS
    target_is_discord = target_key == "discord"
    target_is_notepad = target_key == "блокнот"
    target_is_calc = target_key == "калькулятор"
    target_is_explorer = target_key == "проводник"
    active_stem = _exe_stem(active_app or "")
    active_is_browser = bool(active_app and is_browser_exe(active_app))
    active_is_discord = bool(active_app and is_discord_exe(active_app))
    active_is_notepad = active_stem in _NOTEPAD_EXES
    active_is_calc = active_stem in _CALC_EXES
    active_is_steam = active_stem in _STEAM_EXES
    active_is_explorer = active_stem == "explorer"

    # Strip explicit inline app prefixes or trailing qualifiers.
    explicit_browser: str | None = None
    explicit_discord = False
    explicit_calc = False
    explicit_notepad = False
    explicit_steam = False
    explicit_explorer = False
    preset_same_tab = False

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
    elif match := _IN_EXPLORER_PREFIX.fullmatch(body_stripped):
        explicit_explorer = True
        body_stripped = match.group(1).strip()
    elif not target and (match := _TRAILING_DISCORD_SUFFIX.fullmatch(body_stripped)):
        explicit_discord = True
        body_stripped = match.group(1).strip()
    elif not target and (match := _TRAILING_BROWSER_SUFFIX.fullmatch(body_stripped)):
        explicit_browser = _canonical_app(match.group(2))
        body_stripped = match.group(1).strip()
    elif not target:
        tmp_body, tmp_same = _extract_same_tab_flag(body_stripped)
        if tmp_same and (match := _TRAILING_BROWSER_SUFFIX.fullmatch(tmp_body)):
            explicit_browser = _canonical_app(match.group(2))
            body_stripped = match.group(1).strip()
            preset_same_tab = True

    body_norm = re.sub(r"\s+", " ", body_stripped.casefold().replace("ё", "е")).strip()
    if not body_norm or _is_guarded(body_stripped):
        return None

    # 1. Safe window closing & window_state (must NOT hijack "закрой вкладку" or "сверни все окна").
    if not any((explicit_browser, explicit_discord, explicit_calc, explicit_notepad, explicit_steam, target)):
        if match := re.match(r"^(разверни|сверни|восстанови)\s+(.+)$", body_stripped, re.I):
            verb_cf = match.group(1).casefold()
            raw_rest = match.group(2).strip()
            rest_norm = re.sub(r"\s+", " ", raw_rest.casefold().replace("ё", "е")).strip()
            if rest_norm not in {"окна", "все окна", "окно", "это окно", "текущее окно", "размер окна"}:
                rest = normalize_window_query(raw_rest)
                state_key = {"разверни": "maximize", "сверни": "minimize", "восстанови": "restore"}[verb_cf]
                state_label = {"maximize": "Разворачиваю", "minimize": "Сворачиваю", "restore": "Восстанавливаю"}[state_key]
                app_key = _canonical_app(rest)
                if app_key and app_key in _CLOSE_KEYS:
                    return AppPlan(kind="window_state", app=app_key, query=state_key, summary=f"{state_label} {_APP_DISPLAY[app_key]}.")
                if rest.casefold() not in _NON_APP_WORDS and (entry := _resolve_installed_app(rest)):
                    return AppPlan(kind="window_state", app=entry["name"], query=state_key, summary=f"{state_label} {entry['name']}.")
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
        if match := re.fullmatch(r"закрой\s+окн[оа]\s+(.+)", body_stripped, re.I):
            target_win = normalize_window_query(match.group(1)).strip(" .!?")
            if (target_win and len(target_win) <= 80 and target_win.isprintable()
                    and not any(sep in target_win for sep in ("/", "\\", ":", "\x00"))
                    and target_win.casefold() not in _NON_APP_WORDS):
                app_key = _canonical_app(target_win)
                if app_key and app_key in _CLOSE_KEYS:
                    return AppPlan(
                        kind="close",
                        app=app_key,
                        confirm=(app_key != "калькулятор"),
                        summary=f"Закрываю {_APP_DISPLAY[app_key]}.",
                    )
                return AppPlan(kind="close", app=target_win, confirm=True, summary=f"Закрываю {target_win}.")
        # Allow closing with filler or any installed app discovered via pc_app_discovery.
        if re.match(r"^закрой\s+", body_stripped, re.I):
            raw_rest = re.sub(r"^закрой\s+", "", body_stripped, count=1, flags=re.I).strip()
            rest = normalize_window_query(raw_rest)
            rest_cf = rest.casefold().replace("ё", "е")
            app_key = _canonical_app(rest)
            if app_key and app_key in _CLOSE_KEYS:
                display = _APP_DISPLAY[app_key]
                return AppPlan(
                    kind="close",
                    app=app_key,
                    confirm=(app_key != "калькулятор"),
                    summary=f"Закрываю {display}.",
                )
            if rest_cf not in _NON_APP_WORDS and raw_rest.casefold() not in _NON_APP_WORDS:
                if entry := _resolve_installed_app(rest):
                    return AppPlan(kind="close", app=entry["name"], confirm=True, summary=f"Закрываю {entry['name']}.")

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

    # 2b. File Explorer local folder navigation (Ctrl+L -> local folder path -> Enter).
    if explicit_explorer or target_is_explorer or (
        active_is_explorer and not any((explicit_browser, explicit_discord, explicit_calc, explicit_notepad, explicit_steam, target))
    ):
        if match := re.fullmatch(r"(?:открой|перейди в)\s+(?:папку\s+)?(.+)", body_norm, re.I):
            folder_key = _strip_outer_quotes(match.group(1)).strip(" .!")
            if folder_key in _EXPLORER_FOLDERS:
                rel, shell_name, display = _EXPLORER_FOLDERS[folder_key]
                home = Path.home()
                candidate = (home / rel) if rel else home
                if not candidate.is_dir() and rel and (home / "OneDrive" / rel).is_dir():
                    candidate = home / "OneDrive" / rel
                nav_target = str(candidate) if candidate.is_dir() else f"shell:{shell_name}"
                return AppPlan(
                    kind="steps",
                    app="проводник" if (explicit_explorer or target_is_explorer) else None,
                    actions=(_key_action("ctrl", "l"), _type_action(nav_target), _key_action("enter")),
                    allow_title_change=True,
                    summary=f"Открываю папку «{display}» в Проводнике.",
                )

    # 3. Notepad text editing & new empty tab (Ctrl+N).
    other_explicit = bool(explicit_browser or explicit_discord or explicit_calc or explicit_steam or (target and not target_is_notepad))
    if not other_explicit:
        local_notepad = bool(explicit_notepad or target_is_notepad or active_is_notepad)
        edit_body = body_stripped
        if re.search(r"[:—–]\s*[^«\"„“\s]", body_stripped):
            edit_body += normalized_raw[len(normalized_raw.rstrip(" .!")):]
        if edit_plan := _text_edit_plan(edit_body, local_notepad=local_notepad):
            return edit_plan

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
            rest_cf = rest.casefold().replace("ё", "е")
            app_key = _canonical_app(rest)
            if app_key in _OPEN_ACTIVATE_KEYS:
                return AppPlan(
                    kind="activate",
                    app=app_key,
                    allow_title_change=True,
                    summary=f"Перехожу в {_APP_DISPLAY[app_key]}.",
                )
            if (rest_cf not in _NON_APP_WORDS
                    and "вкладк" not in rest_cf
                    and not re.match(r"^(?:файл|папк|документ|параметр|настройк|сайт)\b", rest_cf)
                    and validate_http_url(rest) is None):
                if entry := _resolve_installed_app(rest):
                    return AppPlan(
                        kind="activate",
                        app=entry["name"],
                        allow_title_change=True,
                        summary=f"Открываю {entry['name']}.",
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
            cleaned_q = _strip_search_constraints(match.group(1))
            term = _safe_search_text(cleaned_q)
            if term is not None:
                video_url = "https://www.youtube.com/results?search_query=" + quote_plus(term)
                return AppPlan(
                    kind="search",
                    app=browser_app,
                    query=term,
                    url=video_url,
                    actions=(_key_action("ctrl", "t"), _type_action(video_url), _key_action("enter")),
                    allow_title_change=True,
                    open_in_new_tab=True,
                    summary=f"Ищу видео на YouTube: {term}",
                )
            return None

    for pattern in _WEB_SEARCH_PATTERNS:
        if match := pattern.fullmatch(body_stripped):
            cleaned_q = _strip_search_constraints(match.group(1))
            term = _safe_search_text(cleaned_q)
            if term is not None:
                search_url = "https://www.google.com/search?q=" + quote_plus(term)
                return AppPlan(
                    kind="search",
                    app=browser_app,
                    query=term,
                    url=search_url,
                    actions=(_key_action("ctrl", "t"), _type_action(search_url), _key_action("enter")),
                    allow_title_change=True,
                    open_in_new_tab=True,
                    summary=f"Ищу в браузере: {term}",
                )
            return None

    if (explicit_browser or target_is_browser) and (
        match := re.fullmatch(r"(?:найди|поищи|ищи)[,: ]+(.+)", body_stripped, re.I)
    ):
        cleaned_q = _strip_search_constraints(match.group(1))
        term = _safe_search_text(cleaned_q)
        if term is not None:
            search_url = "https://www.google.com/search?q=" + quote_plus(term)
            return AppPlan(
                kind="search",
                app=explicit_browser or target_key,
                query=term,
                url=search_url,
                actions=(_key_action("ctrl", "t"), _type_action(search_url), _key_action("enter")),
                allow_title_change=True,
                open_in_new_tab=True,
                summary=f"Ищу в браузере: {term}",
            )
        return None

    url_body, same_tab = _extract_same_tab_flag(body_stripped)
    open_new_tab = not (same_tab or preset_same_tab)
    nav_key = _key_action("ctrl", "t" if open_new_tab else "l")
    for pattern in _OPEN_URL_PATTERNS:
        if match := pattern.fullmatch(url_body):
            resolved = validate_http_url(match.group(1))
            if resolved is not None:
                url, display = resolved
                return AppPlan(
                    kind="url",
                    app=browser_app,
                    url=url,
                    actions=(nav_key, _type_action(url), _key_action("enter")),
                    allow_title_change=True,
                    open_in_new_tab=open_new_tab,
                    summary=f"Открываю {display}.",
                )
            break

    if explicit_browser:
        resolved = validate_http_url(url_body)
        if resolved is not None:
            url, display = resolved
            return AppPlan(
                kind="url",
                app=explicit_browser,
                url=url,
                actions=(nav_key, _type_action(url), _key_action("enter")),
                allow_title_change=True,
                open_in_new_tab=open_new_tab,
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

    if target_key or explicit_browser or explicit_discord or explicit_notepad or explicit_calc or explicit_steam:
        uni_app = explicit_browser or ("discord" if explicit_discord else target_key)
        if uni_plan := _universal_active_plan(body_norm, app=uni_app):
            return uni_plan

    return None
