"""No desktop interaction. Geometry, profile persistence and picker contracts."""
import base64
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from astra_assistant.app.assistant_services import AssistantServices
from astra_assistant.app.avatar_library import AvatarLibrary, CHUNK_BYTES
from astra_assistant.app.desktop_api import DesktopAPI
from astra_assistant.app.overlay import DesktopMotion, dock_rect, seat_viewport, SEAT_RATIO


def api_at(root):
    api = DesktopAPI()
    api._runtime = SimpleNamespace(services=AssistantServices(root), pipeline=Mock())
    return api


@pytest.mark.parametrize("kind,model", [
    ("3d", "white-haired-girl"), ("3d", "astra-vrm"), ("2.5d", "kujira"),
    ("2.5d", "astra-portrait"), ("2d", "astra-vector"),
])
def test_persist_selected_character_and_motion(tmp_path, kind, model):
    api = api_at(tmp_path)
    if model == "white-haired-girl" and not (ROOT / "ui/avatar/assets/models/White_Haired_Girl.vrm").is_file():
        pytest.skip("Personal VRM is only installed on the owner's desktop")
    assert any(it["model"] == model for it in api.get_avatar_library())
    saved = api.set_avatar(kind, model)
    assert saved["custom"] == (model == "white-haired-girl")
    api._runtime.pipeline.emit.assert_called_once_with("avatar.cue", **saved)
    assert api.set_avatar_anchor("walk")["pose"] == "walking"
    api.set_avatar_scale(65)
    api._runtime.services.save(commands=[])
    again = api_at(tmp_path)
    assert again.get_avatar() == saved
    assert again._runtime.services.avatar_anchor == "walk"
    assert again._runtime.services.avatar_scale == 65
    with pytest.raises(ValueError):
        again.set_avatar("3d", "kujira")
    assert again.get_avatar() == saved


@pytest.mark.parametrize("scale", [0, True, -10, 121, "95", 90.2])
def test_scale_validation(tmp_path, scale):
    api = api_at(tmp_path)
    with pytest.raises(ValueError):
        api.set_avatar_scale(scale)
    assert api._runtime.services.avatar_scale == 100


def test_native_picker_and_recovery_without_original(tmp_path):
    api = api_at(tmp_path)
    api.dashboard_win = Mock()
    api.dashboard_win.create_file_dialog.return_value = None
    assert api.choose_avatar_file() is None
    model = ROOT / "ui/avatar/assets/models/White_Haired_Girl.vrm"
    if not model.is_file():
        model = model.with_name("astra_avatar.vrm")
    api.dashboard_win.create_file_dialog.return_value = [str(model)]
    entry = api.choose_avatar_file()
    assert "error" not in entry, (entry, tmp_path)
    assert entry["model"].startswith("local-") and entry["kind"] == "3d"
    assert entry == api.choose_avatar_file()
    assert len(list((tmp_path / "avatars").iterdir())) == 1
    api.set_avatar("3d", entry["model"])
    again = api_at(tmp_path)
    assert again.get_avatar()["model"] == entry["model"]
    assert str(tmp_path) not in json.dumps(again.get_avatar_library())
    with model.open("rb") as source:
        for offset in range(0, entry["size"], CHUNK_BYTES):
            data = again.get_avatar_chunk(entry["model"], offset)
            assert base64.b64decode(data) == source.read(CHUNK_BYTES)
    for key, offset in ((str(model), 0), ("../desktop.json", 0), (entry["model"], -1),
                        (entry["model"], True), (entry["model"], 10000 * CHUNK_BYTES)):
        with pytest.raises(ValueError):
            again.get_avatar_chunk(key, offset)
    next(again._runtime.services.avatars.directory.iterdir()).unlink()
    recovered = api_at(tmp_path)
    assert recovered.get_avatar() == {"kind": "3d", "custom": model.name == "White_Haired_Girl.vrm"}
    assert recovered._runtime.services.commands


@pytest.mark.parametrize("name", ["bad.vrm", "bad.png", "bad.webp", "bad.txt"])
def test_invalid_avatar_is_not_installed(tmp_path, name):
    model = tmp_path / name
    model.write_bytes(b"Not an avatar file" * 4)
    library = AvatarLibrary(tmp_path)
    with pytest.raises(ValueError):
        library.install(model)
    assert not list(library._local())


@pytest.mark.parametrize("left,top,width,height,bar", [
    (0, 0, 1920, 1080, 48), (-1366, -180, 1366, 768, 40),
    (0, 0, 820, 640, 60), (-1280, 240, 1280, 1024, 0),
])
def test_walk_turn_pause_and_taskbar_seat(left, top, width, height, bar):
    bounds = left, top, left + width, top + height
    work = left, top, left + width, top + height - bar
    motion = DesktopMotion()
    path, directions = [], set()
    for frame in range(1600):
        pos, pose, interval = motion.step(frame / 30, "walk", True, work, bounds, None, (270, 390), .97)
        x, y, w, h = pos
        assert left <= x <= left + width - w and y + round(h * .97) == work[3]
        assert pose == "walking" and 0 < interval <= 50
        path.append(x)
        directions.add(motion.direction)
    assert directions == {-1, 1}
    assert max(abs(a - b) for a, b in zip(path, path[1:])) <= 6
    paused = motion.step(56, "walk", False, work, bounds, None, (270, 390), .97)
    assert paused[2] == 0 and paused[0][0] == path[-1]
    assert motion.step(1056, "walk", True, work, bounds, None, (270, 390), .97)[0] == paused[0]
    (x, y, w, h), pose, interval = motion.step(1057, "taskbar_sit", True, work, bounds, None, (420, 600), .97)
    assert pose == "sitting" and interval == 0
    assert top <= y and y + h <= bounds[3] and left <= x <= bounds[2] - w
    if bar:
        assert abs(y + round(h * SEAT_RATIO) - work[3]) <= 1


def test_window_seat_follows_visible_edge_and_recovers_after_maximise():
    motion = DesktopMotion()
    work, bounds = (0, 0, 1280, 720), (0, 0, 1280, 768)
    for time, target, seat in [
        (0, (80, 154, 510, 536), "window"),
        (1, (140, 231, 570, 646), "window"),
        (2, (0, 0, 1280, 720), "taskbar_sit"),
        (3, (150, 120, 980, 450), "window"),
        (4, (980, 254, 1800, 570), "window"),
    ]:
        (x, y, w, h), pose, _ = motion.step(time, "window", True, work, bounds, target, (420, 600), .97)
        assert pose == "sitting" and motion.seat == seat and motion.anchor == "window"
        edge = work[3] if seat == "taskbar_sit" else target[1]
        assert abs(y + round(h * SEAT_RATIO) - edge) <= 1
        assert 0 <= y < edge < y + h <= bounds[3]
        (hx, hy, hw, hh), (dx, dy, dw, dh) = seat_viewport((x,y,w,h), (420,600), bounds)
        assert (hw, hh) == (420,600)
        assert (round(hx+hw*dx), round(hy+hh*dy), round(hw*dw), round(hh*dh)) == (x,y,w,h)
        assert 0 <= dx <= 1-dw+1e-8 and 0 <= dy <= 1-dh+1e-8
        if seat == "window":
            assert target[0] < x + w / 2 <= min(target[2], work[2]) - 66


def test_auto_explores_then_rests_on_visible_window():
    bounds, work = (0, 0, 1366, 768), (0, 0, 1366, 720)
    target = (210, 230, 1010, 586)
    base = 420, 600
    motion = DesktopMotion()
    def step(t, window=target):
        return motion.step(t, "auto", True, work, bounds, window, base, .97)
    for i in range(520):
        pos, pose, interval = step(i / 40)
        assert pose == "walking"
    pos, pose, interval = step(13.1)
    assert pose == "sitting" and interval == 250
    assert pos == dock_rect(work, target, base, "window", .97, bounds=bounds)
    pos, pose, _ = step(13.2, None)
    assert pose == "sitting" and abs(pos[1] + round(pos[3] * SEAT_RATIO) - 720) <= 1
    for i in range(80):
        pos, pose, interval = step(13.3 + i / 10)
    assert pose == "walking"
