"""Universal, safe discovery of installed and open Windows GUI applications.

Security invariants:
- Pure-Python binary MS-SHLLINK (.lnk) parsing + Win32 App Paths registry reads.
  Never spawns powershell, cmd, wscript, or MSI repair triggers.
- Accepts only existing local absolute .exe executables (no UNC paths, no scripts
  or installers, no shells, admin utilities, or password managers).
- Strict Russian idiom/common-noun stop-list ensures ordinary chat never triggers
  app launching.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import struct
import threading
import time

_CACHE_TTL = 60.0
_cache_lock = threading.Lock()
_cache_items: tuple[dict, ...] | None = None
_cache_at = 0.0

_LNK_HEADER_SIZE = 0x4C
_LNK_CLSID = b"\x01\x14\x02\x00\x00\x00\x00\x00\xc0\x00\x00\x00\x00\x00\x00\x46"

_EXCLUDED_EXES = frozenset({
    "cmd", "powershell", "powershell_ise", "pwsh", "windowsterminal",
    "conhost", "regedit", "taskmgr", "consent", "credentialuibroker",
    "logonui", "mmc", "mstsc", "conemu64", "wsl", "wt",
    "keepass", "keepassxc", "1password", "bitwarden", "credentialui",
    "securityhealthsystray", "sechealthui", "useraccountcontrolsettings",
    "wscript", "cscript", "mshta", "rundll32", "regsvr32",
    "msiexec", "shutdown", "diskpart", "certutil", "schtasks",
    "git-bash", "git-cmd", "bash", "sh", "mintty",
    "control", "cleanmgr", "dfrgui", "msconfig", "perfmon", "resmon", "eventvwr",
})

_EXCLUDED_STEM_SUBSTRINGS = (
    "unins", "uninstall", "setup", "crashreporter", "update",
)

_EXCLUDED_SHORTCUT_SUBSTRINGS = (
    "uninstall", "удалить", "деинсталл", "readme", "help", "справка", "документация",
)

# Canonical stem -> extra Russian/English aliases (only materialized when that
# app is actually discovered on disk or present in open windows).
_STEM_ALIASES: dict[str, tuple[str, ...]] = {
    "winword": ("word", "ворд", "microsoft word", "майкрософт ворд"),
    "excel": ("excel", "эксель", "ексель", "microsoft excel"),
    "powerpnt": ("powerpoint", "пауэрпоинт", "паверпоинт", "microsoft powerpoint"),
    "code": ("vs code", "vscode", "вс код", "вижуал студио код", "visual studio code", "вскод"),
    "spotify": ("spotify", "спотифай"),
    "obs64": ("obs", "обс", "obs studio", "обс студио"),
    "obs32": ("obs", "обс", "obs studio", "обс студио"),
    "obs": ("obs", "обс", "obs studio", "обс студио"),
    "vlc": ("vlc", "влс", "vlc media player"),
    "blender": ("blender", "блендер"),
    "photoshop": ("photoshop", "фотошоп", "adobe photoshop"),
    "obsidian": ("obsidian", "обсидиан"),
    "notion": ("notion", "ноушн", "ноушен"),
    "figma": ("figma", "фигма"),
    "slack": ("slack", "слак", "слэк"),
    "zoom": ("zoom", "зум"),
    "gimp": ("gimp", "гимп"),
    "telegram": ("telegram", "телеграм", "телеграмм"),
    "discord": ("discord", "дискорд"),
    "discordptb": ("discord", "дискорд"),
    "discordcanary": ("discord", "дискорд"),
    "steam": ("steam", "стим"),
    "chrome": ("chrome", "хром", "google chrome", "гугл хром"),
    "firefox": ("firefox", "фаерфокс", "файрфокс", "mozilla firefox"),
    "msedge": ("edge", "эдж", "microsoft edge"),
    "antigravity": ("antigravity", "антигравити"),
    "notepad++": ("notepad++", "ноутпад плюс плюс", "нотепад плюс плюс"),
    "7zfm": ("7-zip", "7zip", "7 зип"),
    "winrar": ("winrar", "винрар"),
    "audacity": ("audacity", "аудасити"),
    "notepad": ("блокнот", "notepad"),
    "calculatorapp": ("калькулятор", "calculator", "calc"),
    "calculator": ("калькулятор", "calculator", "calc"),
    "calc": ("калькулятор", "calculator", "calc"),
    "mspaint": ("paint", "пейнт"),
    "explorer": ("проводник", "explorer"),
}

_STOP_WORDS = frozenset({
    "секрет", "тайна", "тайну", "душу", "глаза", "рот", "дверь", "тему",
    "вопрос", "книгу", "окно", "окна", "файл", "папку", "сайт", "вкладку",
    "страницу", "комнату", "комнате", "жизни", "теории", "истории", "памяти",
    "интернете", "компьютере", "диске", "экране", "музыку", "видео",
    "погоду", "время", "новости",
})

_ZERO_WIDTH_RE = re.compile(r"[\u200b\u200c\u200d\u2060\ufeff]")
_DASH_RE = re.compile(r"[\u2012\u2013\u2014\u2015\u2212]")
_QUOTE_STRIP = " \t\r\n.,!?;:()[]{}«»\"'“”„"
_FILLER_PREFIX_RE = re.compile(
    r"^(?:уже\s+открыт(?:ое|ый|ую|ые)\s+окн[оа]|уже\s+открыт(?:ое|ый|ую|ые)|"
    r"открыт(?:ое|ый|ую|ые)\s+окн[оа]|запущенн(?:ое|ый|ую|ые)\s+окн[оа]|"
    r"активн(?:ое|ый|ую|ые)\s+окн[оа]|текущ(?:ее|ий|ую|ие)\s+окн[оа]|"
    r"приложени[еяю]|программ[уаеы]|окн[оае]|в\s+приложении|в\s+программе|в\s+окне|в|на)\s+",
    re.I,
)
_CYRILLIC_WORD_RE = re.compile(r"^[а-я]{5,}$")


def _normalize(text: str) -> str:
    if not isinstance(text, str):
        return ""
    clean = _ZERO_WIDTH_RE.sub("", text)
    clean = _DASH_RE.sub("-", clean)
    clean = clean.strip(_QUOTE_STRIP).casefold().replace("ё", "е")
    return re.sub(r"\s+", " ", clean).strip()


def _compact(text: str) -> str:
    return re.sub(r"[\s\-_]+", "", text)


def _strip_fillers(norm: str) -> str:
    cur = norm
    for _ in range(3):
        nxt = _FILLER_PREFIX_RE.sub("", cur).strip(_QUOTE_STRIP)
        if nxt == cur:
            break
        cur = nxt
    return cur


def _query_variants(text: str) -> tuple[str, ...]:
    out = [text]
    if _CYRILLIC_WORD_RE.fullmatch(text):
        for suffix in ("ом", "ем", "ах", "ях", "ов", "ев", "ам", "ям", "е", "у", "ю", "а", "я", "и", "ы"):
            if text.endswith(suffix) and len(text) - len(suffix) >= 4:
                base = text[: -len(suffix)]
                if base not in _STOP_WORDS and base not in out:
                    out.append(base)
                    if suffix in ("е", "я", "ю") and not base.endswith("й"):
                        alt = base + "й"
                        if alt not in _STOP_WORDS and alt not in out:
                            out.append(alt)
                break
    return tuple(out)


def _aliases_for_stem(stem: str) -> tuple[str, ...]:
    low = stem.casefold()
    found = list(_STEM_ALIASES.get(low, ()))
    if not found:
        # Handle versioned stems such as gimp-2.10, blender-4.1, obs64
        base = re.split(r"[-_ ]+\d", low, maxsplit=1)[0]
        if base != low and base in _STEM_ALIASES:
            found.extend(_STEM_ALIASES[base])
    return tuple(dict.fromkeys(found))


def _is_safe_exe(raw_path: str) -> Path | None:
    if not isinstance(raw_path, str):
        return None
    s = raw_path.strip().strip('"').strip()
    if not s or any(ch in s for ch in ("\x00", "\r", "\n")):
        return None
    expanded = os.path.expandvars(s).strip().strip('"').strip()
    if not expanded:
        return None
    # Reject UNC / network shares
    if expanded.startswith(("\\\\", "//")):
        return None
    path = Path(expanded)
    if not path.is_absolute():
        return None
    if path.suffix.casefold() != ".exe":
        return None
    stem = path.stem.casefold()
    if not stem or stem in _EXCLUDED_EXES:
        return None
    if any(bad in stem for bad in _EXCLUDED_STEM_SUBSTRINGS):
        return None
    try:
        if not path.is_file():
            return None
    except OSError:
        return None
    return path


def _read_cstr_ansi(data: bytes, offset: int, limit: int) -> str:
    if offset < 0 or offset >= limit:
        return ""
    end = data.find(b"\x00", offset, limit)
    raw = data[offset : limit if end < 0 else end]
    if not raw:
        return ""
    for enc in ("mbcs", "cp1251", "utf-8") if os.name == "nt" else ("utf-8", "cp1251"):
        try:
            return raw.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("latin-1", errors="ignore")


def _read_cstr_utf16(data: bytes, offset: int, limit: int) -> str:
    if offset < 0 or offset + 2 > limit:
        return ""
    pos = offset
    while pos + 2 <= limit:
        if data[pos] == 0 and data[pos + 1] == 0:
            break
        pos += 2
    raw = data[offset:pos]
    if not raw:
        return ""
    return raw.decode("utf-16-le", errors="ignore")


def _join_link_path(base: str, suffix: str) -> str:
    base = base.strip("\x00 ")
    suffix = suffix.strip("\x00 ")
    if not base:
        return suffix
    if not suffix:
        return base
    if base.casefold().endswith(suffix.casefold()):
        return base
    if base.endswith(("\\", "/")):
        return base + suffix.lstrip("\\/")
    return base + "\\" + suffix.lstrip("\\/")


def _parse_lnk_target(lnk_path: Path) -> str | None:
    """Fast pure-Python MS-SHLLINK (.lnk) binary target extractor.

    Reads LinkInfo (Unicode & ANSI local base path), EnvironmentVariableDataBlock
    (0xA0000001), and RelativePath fallback without COM or subprocesses.
    """
    try:
        data = lnk_path.read_bytes()
    except OSError:
        return None
    size = len(data)
    if size < _LNK_HEADER_SIZE:
        return None
    header_size = struct.unpack_from("<I", data, 0)[0]
    if header_size != _LNK_HEADER_SIZE or data[4:20] != _LNK_CLSID:
        return None
    flags = struct.unpack_from("<I", data, 20)[0]
    is_unicode = bool(flags & 0x00000080)
    pos = _LNK_HEADER_SIZE

    # 1. Skip LinkTargetIDList
    if flags & 0x00000001:
        if pos + 2 > size:
            return None
        id_size = struct.unpack_from("<H", data, pos)[0]
        pos += 2 + id_size
        if pos > size:
            return None

    local_target = ""
    # 2. Parse LinkInfo
    if flags & 0x00000002:
        if pos + 4 > size:
            return None
        info_size = struct.unpack_from("<I", data, pos)[0]
        info_end = pos + info_size
        if info_size < 28 or info_end > size:
            return None
        info_hdr_size, info_flags = struct.unpack_from("<II", data, pos + 4)
        if info_flags & 0x00000001:  # VolumeIDAndLocalBasePath
            if info_hdr_size >= 36 and pos + 36 <= info_end:
                ubase_off, usuf_off = struct.unpack_from("<II", data, pos + 28)
                ubase = _read_cstr_utf16(data, pos + ubase_off, info_end) if ubase_off else ""
                usuf = _read_cstr_utf16(data, pos + usuf_off, info_end) if usuf_off else ""
                local_target = _join_link_path(ubase, usuf)
            if not local_target and pos + 28 <= info_end:
                base_off = struct.unpack_from("<I", data, pos + 16)[0]
                suf_off = struct.unpack_from("<I", data, pos + 24)[0]
                base = _read_cstr_ansi(data, pos + base_off, info_end) if base_off else ""
                suf = _read_cstr_ansi(data, pos + suf_off, info_end) if suf_off else ""
                local_target = _join_link_path(base, suf)
        pos = info_end

    # 3. Parse StringData (order per MS-SHLLINK spec)
    relative_path = ""
    for bit in (0x04, 0x08, 0x10, 0x20, 0x40):
        if not (flags & bit):
            continue
        if pos + 2 > size:
            break
        char_count = struct.unpack_from("<H", data, pos)[0]
        pos += 2
        byte_len = char_count * 2 if is_unicode else char_count
        if pos + byte_len > size:
            break
        if bit == 0x08 and char_count:  # HasRelativePath
            raw = data[pos : pos + byte_len]
            relative_path = (
                raw.decode("utf-16-le", errors="ignore")
                if is_unicode
                else _read_cstr_ansi(raw, 0, len(raw))
            )
        pos += byte_len

    # 4. Scan ExtraData for EnvironmentVariableDataBlock (0xA0000001)
    env_target = ""
    while pos + 4 <= size:
        blk_size = struct.unpack_from("<I", data, pos)[0]
        if blk_size < 8 or pos + blk_size > size:
            break
        blk_sig = struct.unpack_from("<I", data, pos + 4)[0]
        if blk_sig == 0xA0000001 and blk_size >= 788:
            env_target = _read_cstr_utf16(data, pos + 268, pos + 788)
            if not env_target:
                env_target = _read_cstr_ansi(data, pos + 8, pos + 268)
            break
        pos += blk_size

    for candidate in (local_target, env_target):
        if candidate:
            return candidate
    if relative_path:
        try:
            return str((lnk_path.parent / relative_path).resolve())
        except OSError:
            return None
    return None


def _default_start_menu_dirs() -> list[Path]:
    dirs: list[Path] = []
    for env_var in ("APPDATA", "ProgramData"):
        base = os.environ.get(env_var, "").strip()
        if base:
            p = Path(base) / "Microsoft" / "Windows" / "Start Menu" / "Programs"
            if p.is_dir():
                dirs.append(p)
    return dirs


def _scan_registry_app_paths() -> list[tuple[str, str]]:
    if os.name != "nt":
        return []
    try:
        import winreg
    except ImportError:
        return []
    subpath = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"
    out: list[tuple[str, str]] = []
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, subpath) as root:
                index = 0
                while True:
                    try:
                        name = winreg.EnumKey(root, index)
                    except OSError:
                        break
                    index += 1
                    try:
                        with winreg.OpenKey(root, name) as sub:
                            val, _ = winreg.QueryValueEx(sub, "")
                        if isinstance(val, str) and val.strip():
                            out.append((name, val))
                    except OSError:
                        continue
        except OSError:
            continue
    return out


def _register_entry(entries: dict[str, dict], display_name: str, exe_path: Path, *, prefer_name: bool) -> None:
    exe_str = str(exe_path)
    key = exe_str.casefold()
    stem = exe_path.stem.casefold()
    norm_name = _normalize(display_name)
    alias_set: list[str] = []
    for cand in (norm_name, stem, *_aliases_for_stem(stem)):
        n = _normalize(cand)
        if n and n not in _STOP_WORDS and n not in alias_set:
            alias_set.append(n)
    existing = entries.get(key)
    if existing is None:
        entries[key] = {
            "name": display_name.strip() or exe_path.stem,
            "aliases": tuple(alias_set),
            "exe": exe_str,
            "stem": stem,
            "launch": [exe_str],
        }
        return
    merged = list(existing["aliases"])
    for a in alias_set:
        if a not in merged:
            merged.append(a)
    name = display_name.strip() if (prefer_name and display_name.strip()) else existing["name"]
    existing["name"] = name
    existing["aliases"] = tuple(merged)


def clear_cache() -> None:
    """Invalidate the in-memory discovered application catalog."""
    global _cache_items, _cache_at
    with _cache_lock:
        _cache_items = None
        _cache_at = 0.0


def discover_installed_apps(
    *,
    force: bool = False,
    start_menu_dirs=None,
    app_paths=None,
) -> tuple[dict, ...]:
    """Scan Start Menu .lnk shortcuts and Win32 App Paths for safe GUI .exe apps."""
    global _cache_items, _cache_at
    use_cache = start_menu_dirs is None and app_paths is None
    if use_cache and not force:
        with _cache_lock:
            if _cache_items is not None and (time.monotonic() - _cache_at) < _CACHE_TTL:
                return _cache_items

    entries: dict[str, dict] = {}

    # 1. Start Menu shortcuts (.lnk) — richer human-readable display names
    dirs = _default_start_menu_dirs() if start_menu_dirs is None else [Path(d) for d in start_menu_dirs]
    for root_dir in dirs:
        try:
            if not root_dir.is_dir():
                continue
            stack = [root_dir]
            while stack:
                cur = stack.pop()
                try:
                    with os.scandir(cur) as it:
                        for entry in it:
                            try:
                                if entry.is_dir(follow_symlinks=False):
                                    stack.append(Path(entry.path))
                                    continue
                                if not entry.name.casefold().endswith(".lnk"):
                                    continue
                                label = entry.name[:-4].strip()
                                low_label = label.casefold()
                                if not label or any(bad in low_label for bad in _EXCLUDED_SHORTCUT_SUBSTRINGS):
                                    continue
                                target = _parse_lnk_target(Path(entry.path))
                                exe = _is_safe_exe(target) if target else None
                                if exe is not None:
                                    _register_entry(entries, label, exe, prefer_name=True)
                            except OSError:
                                continue
                except OSError:
                    continue
        except OSError:
            continue

    # 2. Registry App Paths
    if app_paths is None:
        raw_app_paths = _scan_registry_app_paths()
    elif isinstance(app_paths, dict):
        raw_app_paths = list(app_paths.items())
    else:
        raw_app_paths = list(app_paths)

    for reg_key, raw_exe in raw_app_paths:
        exe = _is_safe_exe(raw_exe)
        if exe is None:
            continue
        display = Path(str(reg_key)).stem if reg_key else exe.stem
        _register_entry(entries, display, exe, prefer_name=False)

    result = tuple(sorted(entries.values(), key=lambda e: (e["name"].casefold(), e["stem"])))
    if use_cache:
        with _cache_lock:
            _cache_items = result
            _cache_at = time.monotonic()
    return result


def _whole_word_match(needle: str, haystack: str) -> bool:
    if len(needle) < 2 or not haystack:
        return False
    return re.search(rf"(?<!\w){re.escape(needle)}(?!\w)", haystack) is not None


def resolve_installed_app(name: str, *, catalog=None) -> dict | None:
    """Resolve a user-spoken/typed app name to an installed catalog entry, or None."""
    raw_norm = _normalize(name)
    if not raw_norm or raw_norm in _STOP_WORDS:
        return None
    query = _strip_fillers(raw_norm)
    if not query or len(query) < 2 or query in _STOP_WORDS:
        return None

    items = tuple(catalog) if catalog is not None else discover_installed_apps()
    if not items:
        return None

    variants = _query_variants(query)
    compact_variants = {_compact(v) for v in variants if len(_compact(v)) >= 2}

    # Tier 1: exact match against aliases / name / stem (or compact form like vscode == vs code)
    exact: list[tuple[int, dict]] = []
    for item in items:
        item_name = _normalize(item.get("name", ""))
        item_stem = _normalize(item.get("stem", ""))
        item_aliases = tuple(_normalize(a) for a in item.get("aliases", ()))
        keys = {k for k in (item_name, item_stem, *item_aliases) if k}
        compact_keys = {_compact(k) for k in keys if k}
        if any(v in keys for v in variants):
            rank = 0 if (query == item_name or query == item_stem) else 1
            exact.append((rank, item))
        elif compact_variants & compact_keys:
            exact.append((2, item))
    if exact:
        exact.sort(key=lambda pair: (pair[0], len(pair[1].get("name", "")), pair[1].get("stem", "")))
        return exact[0][1]

    # Tier 2: unique whole-word match (length >= 2)
    word_matches: list[dict] = []
    for item in items:
        haystacks = [_normalize(item.get("name", "")), _normalize(item.get("stem", ""))]
        haystacks.extend(_normalize(a) for a in item.get("aliases", ()))
        if any(_whole_word_match(v, h) for v in variants for h in haystacks if h):
            word_matches.append(item)
    if len(word_matches) == 1:
        return word_matches[0]
    return None


def match_open_window_app(name: str, rows: list[dict]) -> list[dict]:
    """Match a user app/window query against any open desktop window rows."""
    raw_norm = _normalize(name)
    if not raw_norm or raw_norm in _STOP_WORDS or not rows:
        return []
    query = _strip_fillers(raw_norm)
    if not query or len(query) < 2 or query in _STOP_WORDS:
        return []

    variants = _query_variants(query)
    compact_variants = {_compact(v) for v in variants if len(_compact(v)) >= 2}

    # Pre-resolve stems whose canonical aliases match query (e.g. "обс" -> obs64/obs32/obs)
    alias_target_stems: set[str] = set()
    for stem, aliases in _STEM_ALIASES.items():
        norm_aliases = {_normalize(a) for a in aliases} | {stem}
        compact_aliases = {_compact(a) for a in norm_aliases}
        if any(v in norm_aliases for v in variants) or (compact_variants & compact_aliases):
            alias_target_stems.add(stem)

    tier1: list[dict] = []  # exact process stem / alias match
    tier2: list[dict] = []  # exact normalized window title match
    tier3: list[dict] = []  # whole-word match in aliases / stem / title
    tier4: list[dict] = []  # substring match in title / stem (len >= 3)

    for row in rows:
        app_raw = str(row.get("app", ""))
        stem = Path(app_raw).stem.casefold() if app_raw else ""
        norm_stem = _normalize(stem)
        row_aliases = {_normalize(a) for a in _aliases_for_stem(stem)}
        if norm_stem:
            row_aliases.add(norm_stem)
        row_compact = {_compact(a) for a in row_aliases if a}
        title_norm = _normalize(str(row.get("title", "")))

        stem_base = re.split(r"[-_ ]+\d", stem, maxsplit=1)[0] if stem else ""
        if (
            stem in alias_target_stems
            or stem_base in alias_target_stems
            or any(v in row_aliases for v in variants)
            or bool(compact_variants & row_compact)
        ):
            tier1.append(row)
        elif title_norm and any(v == title_norm for v in variants):
            tier2.append(row)
        elif any(_whole_word_match(v, h) for v in variants for h in (*row_aliases, title_norm) if h):
            tier3.append(row)
        elif len(query) >= 3 and any(
            (v in title_norm or (norm_stem and v in norm_stem))
            for v in variants if len(v) >= 3
        ):
            tier4.append(row)

    for bucket in (tier1, tier2, tier3, tier4):
        if bucket:
            return bucket
    return []
