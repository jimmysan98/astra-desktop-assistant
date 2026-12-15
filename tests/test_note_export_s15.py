"""Only a stub picker may write files, always under pytest's temporary directory."""
from pathlib import Path
import sys
from unittest.mock import Mock, patch

import pytest
from webview import FileDialog

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from astra_assistant.app.desktop_api import DesktopAPI


def api_with_picker(selection):
    api = DesktopAPI()
    api.dashboard_win = Mock()
    api.dashboard_win.create_file_dialog.return_value = selection
    return api


@pytest.mark.parametrize("tab,title", [("ideas", "Идеи"), ("groceries", "Покупки")])
def test_manual_export_preserves_illustrated_markdown(tmp_path, tab, title):
    dest = tmp_path / "Своя заметка.MD"
    api = api_with_picker((str(dest),))
    source = "---\r\ntags: [Astra]\r\n---\r\n# План 🐳\r\n- [ ] [[Дом]]  \r\n    код\rконец"
    assert api.save_note_markdown(tab, source) == {"ok": True, "name": dest.name}
    assert dest.read_bytes() == source.replace("\r\n", "\n").replace("\r", "\n").encode("utf8") + b"\n"
    api.dashboard_win.create_file_dialog.assert_called_once_with(
        FileDialog.SAVE, save_filename=title + ".md", file_types=("Markdown (*.md)",))
    assert list(tmp_path.iterdir()) == [dest]


@pytest.mark.parametrize("tab,body", [("ideas", ""), ("ideas", "   \n"), ("ideas", "a\0b"),
                                      ("ideas", 12), ("../../file", "abc"), ([], "abc")])
def test_invalid_input_does_not_open_dialog(tab, body):
    api = api_with_picker(None)
    assert "error" in api.save_note_markdown(tab, body)
    api.dashboard_win.create_file_dialog.assert_not_called()


def test_cancel_or_no_native_window_does_nothing(tmp_path):
    for result in (None, (), []):
        assert api_with_picker(result).save_note_markdown("ideas", "текст") == {"cancelled": True}
    assert "error" in DesktopAPI().save_note_markdown("ideas", "текст")
    assert not list(tmp_path.iterdir())


def test_extension_and_explicit_overwrite(tmp_path):
    base = tmp_path / "мой план"
    api = api_with_picker(str(base))
    assert api.save_note_markdown("ideas", "первый")["ok"]
    dest = base.with_suffix(".md")
    assert "error" in api.save_note_markdown("ideas", "второй")
    assert dest.read_text("utf8") == "первый\n"
    assert api_with_picker([str(dest)]).save_note_markdown("ideas", "второй\n")["ok"]
    assert dest.read_bytes() == "второй\n".encode()
    for refused in (str(tmp_path / "ошибка.txt"), str(tmp_path / "файл.md.exe"), "relative.md"):
        assert "error" in api_with_picker([refused]).save_note_markdown("ideas", "note")
    assert list(tmp_path.iterdir()) == [dest]


def test_write_failure_keeps_previous_note_and_removes_temporary_file(tmp_path):
    dest = tmp_path / "задачи.md"
    dest.write_text("оригинал", encoding="utf8")
    with patch.object(Path, "replace", side_effect=PermissionError()):
        result = api_with_picker([str(dest)]).save_note_markdown("groceries", "изменение")
    assert "error" in result and str(tmp_path) not in result["error"]
    assert dest.read_text("utf8") == "оригинал"
    assert list(tmp_path.iterdir()) == [dest]
