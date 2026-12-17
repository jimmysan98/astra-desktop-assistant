"""Local avatar catalogue. Only the native picker supplies a source path."""
from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path
import re
import struct
from tempfile import NamedTemporaryFile


KINDS = ("3d", "2.5d", "2d")
CHUNK_BYTES = 768 * 1024
EXTENSIONS = {".vrm": "3d", ".png": "2.5d", ".jpg": "2.5d", ".jpeg": "2.5d", ".webp": "2.5d"}
BUILTINS = (
    ("white-haired-girl", "3d", "White_Haired_Girl", "White_Haired_Girl.vrm"),
    ("kujira", "2.5d", "Kujira", None),
)


def _check_format(file, suffix, size):
    header = file.read(20)
    if suffix == ".vrm":
        if len(header) != 20:
            raise ValueError("Повреждённый VRM.")
        magic, version, total, length, tag = struct.unpack("<4sIII4s", header)
        if (magic != b"glTF" or version != 2 or total != size or tag != b"JSON"
                or not 0 < length <= size - 20):
            raise ValueError("Некорректный заголовок VRM.")
        try:
            doc = json.loads(file.read(length).decode("utf-8"))
            ext = doc["extensions"]
            rig = ext.get("VRMC_vrm") or ext.get("VRM")
            if not rig["humanoid"]["humanBones"]:
                raise ValueError
            for resource in (*doc.get("images", []), *doc.get("buffers", [])):
                uri = resource.get("uri")
                if uri and not uri.startswith("data:"):
                    raise ValueError
        except (KeyError, ValueError, AttributeError, TypeError, RecursionError):
            raise ValueError("Требуется VRM со скелетом и встроенными ресурсами.") from None
    elif not (
        (suffix == ".png" and header.startswith(b"\x89PNG\r\n\x1a\n"))
        or (suffix in (".jpg", ".jpeg") and header.startswith(b"\xff\xd8\xff"))
        or (suffix == ".webp" and header.startswith(b"RIFF") and header[8:12] == b"WEBP")
    ):
        raise ValueError("Нужен портрет PNG, JPEG или WebP.")


class AvatarLibrary:
    def __init__(self, root):
        self.directory = Path(root) / "avatars"
        # Win32 MAX_PATH can be shorter than a nested profile plus digest and display name.
        if os.name == "nt" and self.directory.is_absolute() and not str(self.directory).startswith("\\\\"):
            self.directory = Path("\\\\?\\" + os.path.normpath(self.directory))

    def _local(self):
        if not self.directory.is_dir() or self.directory.is_symlink():
            return
        for path in sorted(self.directory.iterdir()):
            digest, sep, label = path.stem.partition("_")
            if (sep and label and re.fullmatch("[0-9a-f]{64}", digest)
                    and path.suffix in EXTENSIONS and not path.is_symlink() and path.is_file()):
                yield {"model": "local-" + digest, "kind": EXTENSIONS[path.suffix],
                       "label": label, "size": path.stat().st_size}, path

    @staticmethod
    def builtins():
        from .config import AVATAR_DIR, MODELS_DIR
        items = []
        for model, kind, label, filename in BUILTINS:
            if filename and not (MODELS_DIR / filename).is_file():
                continue
            if model == "kujira" and not (AVATAR_DIR / "assets/characters/p01/model.json").is_file():
                continue
            items.append(dict(model=model, kind=kind, label=label))
        return items

    def preferred(self, kind="3d"):
        """Never pick an arbitrary import when a built-in file is missing."""
        items = self.builtins()
        if not items:
            raise ValueError("Не найдены файлы White_Haired_Girl и Kujira.")
        kind = "2.5d" if kind == "2d" else kind
        return next((item for item in items if item["kind"] == kind), items[0])

    def entries(self):
        return self.builtins() + [entry for entry, _ in self._local()]

    def resolve(self, kind, model):
        if kind not in KINDS:
            raise ValueError("Выберите 2D, 2.5D или 3D.")
        for item in self.entries():
            # Two renderers share one character and the same licensed assets.
            if kind == "2d" and model == item["model"] == "kujira":
                return dict(item, kind=kind)
            if item["kind"] == kind and (model is None or item["model"] == model):
                return item
        raise ValueError("Модель недоступна. Выберите другого персонажа.")

    def install(self, source):
        source = Path(source)
        suffix = source.suffix.lower()
        if suffix not in EXTENSIONS or not source.is_file():
            raise ValueError("Выберите файл VRM, PNG, WebP или JPEG.")
        limit = (128 if suffix == ".vrm" else 20) * 1024 * 1024
        size = source.stat().st_size
        if not 12 <= size <= limit:
            raise ValueError("Проверьте размер файла. Максимум 128 МБ для VRM и 20 МБ для портретов.")
        self.directory.mkdir(exist_ok=True, parents=True)
        if self.directory.is_symlink():
            raise ValueError("Папка аватаров недоступна.")
        digest = hashlib.sha256()
        label = re.sub(r"[^\w .()-]", "", source.stem).strip(" .")[:48] or "Персонаж"
        with NamedTemporaryFile(dir=self.directory, delete=False) as temp:
            tmp = Path(temp.name)
        try:
            with source.open("rb") as data, tmp.open("wb") as dst:
                while block := data.read(CHUNK_BYTES):
                    if dst.tell() + len(block) > size:
                        raise ValueError("Файл изменился при чтении.")
                    digest.update(block)
                    dst.write(block)
            if tmp.stat().st_size != size:
                raise ValueError("Файл изменился при чтении.")
            with tmp.open("rb") as file:
                _check_format(file, suffix, size)
            model = "local-" + digest.hexdigest()
            for item, _ in self._local():
                if item["model"] == model:
                    return item
            tmp.replace(self.directory / f"{digest.hexdigest()}_{label}{suffix}")
            return dict(model=model, kind=EXTENSIONS[suffix], label=label, size=size)
        finally:
            tmp.unlink(missing_ok=True)

    def read_chunk(self, model, offset):
        if type(offset) is not int or offset < 0 or offset % CHUNK_BYTES:
            raise ValueError("Некорректное смещение.")
        for item, path in self._local():
            if item["model"] == model and offset < item["size"]:
                with path.open("rb") as data:
                    data.seek(offset)
                    return base64.b64encode(data.read(CHUNK_BYTES)).decode("ascii")
        raise ValueError("Файл аватара недоступен.")
