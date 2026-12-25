import io

import numpy as np
import pytest
from PIL import Image

from astra_assistant.app import local_vision as vision


def jpeg(colour="red", size=(96, 96)):
    stream = io.BytesIO()
    Image.new("RGB", size, colour).save(stream, "JPEG")
    return stream.getvalue()


def test_bundled_model_runs_on_cpu():
    assert vision._detector().get_providers() == ["CPUExecutionProvider"]
    assert vision.describe_image(jpeg()) == (
        "Основной цвет — красный. Уверенно распознать объекты не удалось."
    )


def test_positions_account_for_portrait_padding(monkeypatch):
    class Detector:
        def run(self, outputs, inputs):
            assert inputs["input.1"].shape == (1, 3, 416, 416)
            scores = np.zeros((1, 52 * 52, 80), dtype=np.float32)
            scores[0, 16, 0] = .91
            scores[0, 17, 0] = .76
            scores[0, 35, 15] = .82
            scores[0, 25, 16] = .21
            return [scores]

    monkeypatch.setattr(vision, "_detector", Detector)
    result = vision.describe_image(jpeg("white", (100, 200)))
    assert result.endswith("Возможные объекты — человек (слева), кошка (справа).")


def test_detector_failure_preserves_colour_without_exposing_paths(monkeypatch):
    def unavailable():
        raise OSError("private/model/path")

    monkeypatch.setattr(vision, "_detector", unavailable)
    assert vision.describe_image(jpeg("blue")) == (
        "Основной цвет — синий. Локальное распознавание объектов недоступно."
    )


@pytest.mark.parametrize("data", [b"", b"not a jpeg", jpeg()[:200]])
def test_invalid_input(data):
    assert vision.describe_image(data) == ""
