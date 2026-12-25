"""On-device hints for chat photos. Only the detector is cached, never the images."""
from __future__ import annotations

from collections import Counter
import colorsys
from functools import cache
import io

from .config import RESOURCES_DIR

_MODEL = RESOURCES_DIR / "vision" / "object_detection_nanodet_2022nov.onnx"
_SIDE = 416
# COCO category order in the bundled NanoDet export.
_LABELS = (
    "человек", "велосипед", "автомобиль", "мотоцикл", "самолёт", "автобус", "поезд", "грузовик",
    "лодка", "светофор", "пожарный гидрант", "знак «Стоп»", "паркомат", "скамейка", "птица",
    "кошка", "собака", "лошадь", "овца", "корова", "слон", "медведь", "зебра", "жираф",
    "рюкзак", "зонт", "сумка", "галстук", "чемодан", "фрисби", "лыжи", "сноуборд", "мяч",
    "воздушный змей", "бейсбольная бита", "бейсбольная перчатка", "скейтборд", "доска для сёрфинга",
    "теннисная ракетка", "бутылка", "бокал", "чашка", "вилка", "нож", "ложка", "миска",
    "банан", "яблоко", "бутерброд", "апельсин", "брокколи", "морковь", "хот-дог", "пицца",
    "пончик", "торт", "стул", "диван", "растение в горшке", "кровать", "обеденный стол",
    "унитаз", "телевизор", "ноутбук", "компьютерная мышь", "пульт", "клавиатура", "телефон",
    "микроволновая печь", "духовка", "тостер", "раковина", "холодильник", "книга", "часы",
    "ваза", "ножницы", "плюшевый медведь", "фен", "зубная щётка",
)


@cache
def _detector():
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.log_severity_level = 3  # This export marks initializers as inputs.
    options.intra_op_num_threads = 2
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    return ort.InferenceSession(str(_MODEL), options, providers=["CPUExecutionProvider"])


def _colour(rgb):
    hue, saturation, value = colorsys.rgb_to_hsv(*rgb)
    if value < 40:
        return "чёрный"
    if saturation < .17:
        return "белый" if value > 224 else "серый"
    if .04 < hue < .13 and value < 176:
        return "коричневый"
    wheel = ("красный", "оранжевый", "жёлтый", "зелёный", "зелёный", "зелёный",
             "бирюзовый", "голубой", "синий", "фиолетовый", "пурпурный", "розовый")
    return wheel[round(hue * 12) % 12]


def _objects(image):
    import numpy as np
    from PIL import ImageOps

    # Match the RGB letterbox and normalization of OpenCV Zoo's NanoDet demo.
    square = ImageOps.pad(image, (_SIDE, _SIDE))
    pixels = np.array(square, dtype=np.float32)
    pixels -= (103.53, 116.28, 123.675)
    pixels /= (57.375, 57.12, 58.395)
    detector = _detector()
    # Only report categories, so the regression outputs and box NMS are unnecessary.
    scores = detector.run(["792", "814", "836"], {"input.1": pixels.transpose(2, 0, 1)[None]})
    peaks = {}
    for stride, grid in zip((8, 16, 32), scores):
        for index in np.flatnonzero(grid[0].max(axis=1) >= .45):
            label = grid[0, index].argmax()
            score = grid[0, index, label]
            if label not in peaks or score > peaks[label][0]:
                peaks[label] = score, (index % (_SIDE // stride) + .5) * stride

    # The highest-scoring anchor gives a rough position, never an input target.
    width = _SIDE * image.width / max(image.size)
    objects = []
    for label in sorted(peaks, key=lambda k: peaks[k][0], reverse=True)[:6]:
        x = (peaks[label][1] - _SIDE / 2) / width
        side = "слева" if x < -.2 else "справа" if x > .2 else "по центру"
        objects.append(f"{_LABELS[label]} ({side})")
    return objects


def describe_image(jpeg: bytes) -> str:
    """Describe a prepared JPEG on a worker thread. Never fall back to a network service."""
    from PIL import Image

    if not jpeg or len(jpeg) > 8 * 1024 * 1024:
        return ""
    try:
        with Image.open(io.BytesIO(jpeg), formats=("JPEG",)) as source:
            if source.width * source.height > 25_000_000:
                return ""
            source.draft("RGB", (_SIDE, _SIDE))
            image = source.convert("RGB")
    except (OSError, ValueError, Image.DecompressionBombError):
        return ""

    # Estimate colours separately from detection, even if the detector is unavailable.
    palette = Counter()
    for count, colour in image.resize((40, 40), Image.Resampling.NEAREST).getcolors(1600):
        palette[_colour(colour)] += count
    colours = [name for name, count in palette.most_common(2) if count >= 240]
    tone = ""
    if len(colours) == 1:
        tone = f"Основной цвет — {colours[0]}. "
    elif colours:
        tone = f"Основные цвета — {colours[0]} и {colours[1]}. "
    try:
        objects = _objects(image) if min(image.size) >= 16 else []
    except Exception:
        # Optional native runtime or weights missing. Don't leak a local path into chat.
        return tone + "Локальное распознавание объектов недоступно."
    if objects:
        return tone + "Возможные объекты — " + ", ".join(objects) + "."
    return tone + "Уверенно распознать объекты не удалось."
