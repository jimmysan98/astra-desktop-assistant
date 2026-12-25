"""No desktop interaction. Geometry, profile persistence and picker contracts."""
import base64
import json
import struct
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
from astra_assistant.app.overlay import (
    DesktopMotion, LYING_ASPECT, LYING_RATIO, SEAT_RATIO, dock_rect, seat_viewport, taskbar_lift,
)


def api_at(root):
    api = DesktopAPI()
    api._runtime = SimpleNamespace(services=AssistantServices(root), pipeline=Mock())
    return api


@pytest.mark.parametrize("anchor,seat", [("window_lie", "window"), ("taskbar_lie", "taskbar_sit")])
@pytest.mark.parametrize("kind,model", [("3d", "white-haired-girl"), ("2.5d", "local")])
def test_kujira_lying_restore_and_change_model(tmp_path, anchor, seat, kind, model):
    api = api_at(tmp_path)
    if kind == "3d" and not any(it["model"] == model for it in api.get_avatar_library()):
        pytest.skip("Personal VRM absent")
    if model == "local":
        # Reuse an existing PNG as a local picker input, outside the catalogue.
        model = api._runtime.services.avatars.install(ROOT / "ui/avatar/assets/characters/kujira-rest.png")["model"]
    api.set_avatar("2.5d", "kujira")
    assert api.set_avatar_anchor(anchor)["pose"] == "lying"
    api.set_avatar_scale(85)
    again = api_at(tmp_path)
    assert again.get_avatar()["model"] == "kujira"
    assert again._runtime.services.avatar_anchor == anchor
    again.window_manager = Mock()
    again.set_avatar(kind, model)
    again.window_manager.set_avatar_anchor.assert_called_once_with(seat, feet=.97)
    with pytest.raises(ValueError, match="Kujira"):
        again.set_avatar_anchor(anchor)
    restored = api_at(tmp_path)._runtime.services
    assert (restored.avatar_anchor, restored.avatar_scale, restored.avatar_model) == (seat, 85, model)
    # A missing/renamed asset in an old profile must not break the fallback viewer.
    data = json.loads(restored.path.read_text(encoding="utf8"))
    data.update(avatar_anchor=anchor, avatar_model="missing")
    restored.path.write_text(json.dumps(data), encoding="utf8")
    recovered = api_at(tmp_path)._runtime.services
    assert recovered.avatar_model == ("white-haired-girl" if kind == "3d" else "kujira")
    assert recovered.avatar_anchor == (seat if kind == "3d" else anchor)
    assert recovered.avatar_scale == 85


@pytest.mark.parametrize("kind,model", [
    ("3d", "white-haired-girl"), ("2.5d", "kujira"), ("2d", "kujira"),
])
def test_persist_selected_character_and_motion(tmp_path, kind, model):
    api = api_at(tmp_path)
    if model == "white-haired-girl" and not (ROOT / "ui/avatar/assets/models/White_Haired_Girl.vrm").is_file():
        pytest.skip("Personal VRM is only installed on the owner's desktop")
    assert any(it["model"] == model for it in api.get_avatar_library())
    saved = api.set_avatar(kind, model)
    assert (saved["kind"], saved["model"]) == (kind, model)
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


@pytest.mark.parametrize("anchor", ["window_lie", "taskbar_lie", "window", "taskbar_sit"])
def test_kujira_format_changes_preserve_support_and_library(tmp_path, anchor):
    api = api_at(tmp_path)
    api.set_avatar("2.5d", "kujira")
    api.set_avatar_anchor(anchor)
    api.set_avatar_scale(75)
    for kind in ("2d", "2.5d", "2d"):
        api.set_avatar(kind, "kujira")
        api = api_at(tmp_path)
        assert api.get_avatar()["kind"] == kind
        assert api._runtime.services.avatar_anchor == anchor
        assert api._runtime.services.avatar_scale == 75
        assert [a["model"] for a in api.get_avatar_library()].count("kujira") == 1
        with pytest.raises(ValueError):
            api.set_avatar("2d", "white-haired-girl")
    assert api_at(tmp_path).get_avatar()["kind"] == "2d"


@pytest.mark.parametrize("kind,old", [
    ("3d", "astra-vrm"), ("2d", "astra-vector"), ("2.5d", "astra-portrait"),
    ("3d", "white-haired-girl"), ("2d", None),
])
def test_only_two_defaults_and_legacy_profiles_without_personal_vrm(tmp_path, monkeypatch, kind, old):
    from astra_assistant.app import config
    api = api_at(tmp_path)
    current = [item["model"] for item in api.get_avatar_library()]
    has_white = (config.MODELS_DIR / "White_Haired_Girl.vrm").is_file()
    assert current == (["white-haired-girl", "kujira"] if has_white else ["kujira"])
    assert not (config.MODELS_DIR / "astra_avatar.vrm").exists()
    svc = api._runtime.services
    svc.save(avatar_anchor="window", avatar_scale=75)
    stored = json.loads(svc.path.read_text("utf8"))
    stored.update(avatar=kind, avatar_model=old)
    svc.path.write_text(json.dumps(stored), encoding="utf8")
    expected = "white-haired-girl" if kind == "3d" and has_white else "kujira"
    assert api_at(tmp_path).get_avatar()["model"] == expected
    monkeypatch.setattr(config, "MODELS_DIR", tmp_path / "absent")
    fresh = api_at(tmp_path / "fresh")
    assert fresh.get_avatar()["model"] == "kujira"
    restored = api_at(tmp_path)
    assert restored.get_avatar()["model"] == "kujira"
    assert len(restored.get_avatar_library()) == 1
    restored._runtime.services.save()
    data = json.loads(svc.path.read_text("utf8"))
    assert data["avatar_model"] == "kujira" and data["avatar"] == "2.5d"
    for key in ("profile", "commands", "avatar_scale", "avatar_anchor"):
        assert data[key] == stored[key]


@pytest.mark.parametrize("scale", [0, True, -10, 121, "95", 90.2])
def test_scale_validation(tmp_path, scale):
    api = api_at(tmp_path)
    before = api._runtime.services.avatar_scale
    assert before == 115
    with pytest.raises(ValueError):
        api.set_avatar_scale(scale)
    assert api._runtime.services.avatar_scale == before


def test_native_picker_and_recovery_without_original(tmp_path):
    api = api_at(tmp_path)
    api.dashboard_win = Mock()
    api.dashboard_win.create_file_dialog.return_value = None
    assert api.choose_avatar_file() is None
    model = ROOT / "ui/avatar/assets/models/White_Haired_Girl.vrm"
    if not model.is_file():
        model = tmp_path / "picker.vrm"
        doc = json.dumps({"extensions": {"VRMC_vrm": {"humanoid": {"humanBones": {"hips": {"node": 0}}}}}}).encode()
        doc += b' ' * (-len(doc) % 4)
        model.write_bytes(struct.pack("<4sIII4s", b"glTF", 2, 20 + len(doc), len(doc), b"JSON") + doc)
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
    assert recovered.get_avatar()["model"] == ("white-haired-girl" if model.name == "White_Haired_Girl.vrm" else "kujira")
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
        assert h == min(height - bar, round(2.5 * bar / (1 - SEAT_RATIO)))
        assert y + h == bounds[3]
        assert abs(y + round(h * SEAT_RATIO) + h * taskbar_lift((x,y,w,h), work, bounds, motion.seat) - work[3]) <= 1


@pytest.mark.parametrize("percent,expected", [(35, 117), (75, 250), (100, 333), (120, 400)])
def test_taskbar_zoom_preserves_slider_and_does_not_clip(percent, expected):
    work, bounds = (-1920, -220, 0, 812), (-1920, -220, 0, 860)
    base = round(420 * percent / 100), round(600 * percent / 100)
    box = dock_rect(work, None, base, "taskbar_sit", .97, bounds=bounds, size_percent=percent)
    x, y, w, h = box
    assert h == expected and abs(w - .7*h) <= 1
    assert bounds[1] <= y < work[3] and y+h <= bounds[3]
    (hx, hy, hw, hh), (dx, dy, dw, dh) = seat_viewport(box, base, bounds)
    assert (round(hx+hw*dx),round(hy+hh*dy),round(hw*dw),round(hh*dh)) == box
    assert taskbar_lift(box, work, bounds, "window") == 0
    assert taskbar_lift(box, bounds, bounds, "taskbar_sit") == 0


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
        lift = taskbar_lift((x,y,w,h), work, bounds, seat)
        assert (lift > 0) == (seat == "taskbar_sit")
        assert abs(y + round(h * SEAT_RATIO) + h * lift - edge) <= 1
        assert 0 <= y < edge < y + h <= bounds[3]
        (hx, hy, hw, hh), (dx, dy, dw, dh) = seat_viewport((x,y,w,h), (420,600), bounds)
        assert (hw, hh) == (420,600)
        assert (round(hx+hw*dx), round(hy+hh*dy), round(hw*dw), round(hh*dh)) == (x,y,w,h)
        assert 0 <= dx <= 1-dw+1e-8 and 0 <= dy <= 1-dh+1e-8
        if seat == "window":
            assert target[0] < x + w / 2 <= min(target[2], work[2]) - 66


@pytest.mark.parametrize("base", [(147, 210), (344, 471), (504, 720)])
def test_lying_elbows_follow_visible_ledge_through_move_minimise_and_restore(base):
    bounds = (-1366, -45, 0, 723)
    work = (-1366, -45, 0, 675)
    motion = DesktopMotion()
    for t, target in enumerate([
        (-1166, 169, -212, 655), (-1290, 70, -660, 435), None,
        work, (-1660, 280, -1140, 602), (-336, 306, 211, 624),
    ]):
        box, pose, timer = motion.step(t, "window_lie", True, work, bounds, target, base, .97)
        x, y, w, h = box
        fallback = target is None or target == work
        assert pose == "lying" and timer == 0 and motion.anchor == "window_lie"
        assert motion.seat == ("taskbar_lie" if fallback else "window_lie")
        edge = work[3] if fallback else target[1]
        assert abs(y + round(h * LYING_RATIO) - edge) <= 1
        assert abs(w - h * LYING_ASPECT) <= 2
        assert bounds[0] <= x < x + w <= bounds[2] and bounds[1] <= y < edge < y + h <= bounds[3]
        if not fallback:
            assert max(work[0], target[0]) <= x and x + w <= min(work[2], target[2]) - 32
        (hx, hy, hw, hh), (dx, dy, dw, dh) = seat_viewport(box, base, bounds)
        assert (hw, hh) == base
        assert (round(hx + hw*dx), round(hy + hh*dy), round(hw*dw), round(hh*dh)) == box


@pytest.mark.parametrize("bar", [0, 2, 32, 40, 48, 72])
def test_lying_taskbar_does_not_clip_shoes_or_skirt(bar):
    bounds = (0, 0, 1024, 640)
    work = (0, 0, 1024, 640 - bar)
    (x, y, w, h), pose, timer = DesktopMotion().step(
        0, "taskbar_lie", True, work, bounds, None, (420, 600), .97)
    assert pose == "lying" and timer == 0
    assert 0 <= x < x + w <= 1024 and 0 <= y < y + h <= 640
    if bar >= 32:
        assert abs(y + round(h * LYING_RATIO) - work[3]) <= 1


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
    assert pose == "sitting" and motion.seat == "taskbar_sit"
    assert pos[3] == 333 and pos[1] + pos[3] == bounds[3]
    for i in range(80):
        pos, pose, interval = step(13.3 + i / 10)
    assert pose == "walking"
