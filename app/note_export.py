"""Explicit local Markdown export for the two dashboard notes."""
from __future__ import annotations

from pathlib import Path
from tempfile import NamedTemporaryFile


_TITLES = {"groceries": "Покупки", "ideas": "Идеи"}


def export_markdown(window, tab, content):
    """Pick a destination natively. The WebView supplies only the note and its tab."""
    if not isinstance(tab, str) or tab not in _TITLES:
        return {"error": "Выберите «Покупки» или «Идеи»."}
    if not isinstance(content, str) or not content.strip() or "\0" in content:
        return {"error": "Добавьте текст заметки."}
    if window is None:
        return {"error": "Откройте главное окно Astra для сохранения заметки."}

    from webview import FileDialog

    # The file name supplies the title in Obsidian. Preserve front matter,
    # wiki links, task lists, code indentation and trailing spaces verbatim.
    markdown = content.replace("\r\n", "\n").replace("\r", "\n")
    if not markdown.endswith("\n"):
        markdown += "\n"
    temporary = None
    try:
        selected = window.create_file_dialog(
            FileDialog.SAVE, save_filename=_TITLES[tab] + ".md",
            file_types=("Markdown (*.md)",),
        )
        if not selected:
            return {"cancelled": True}
        destination = Path(selected[0] if isinstance(selected, (tuple, list)) else selected)
        if not destination.suffix:
            destination = destination.with_suffix(".md")
            # The overwrite prompt applied only to the name in the dialog.
            if destination.exists():
                return {"error": "Такой файл уже есть. Выберите его с расширением .md или укажите другое имя."}
        if (not destination.is_absolute() or destination.suffix.lower() != ".md"
                or destination.is_symlink() or destination.is_dir()):
            return {"error": "Выберите файл Markdown с расширением .md."}
        with NamedTemporaryFile(dir=destination.parent, prefix=".astra-", suffix=".tmp",
                                mode="w", encoding="utf-8", newline="\n", delete=False) as out:
            temporary = Path(out.name)
            out.write(markdown)
        temporary.replace(destination)
        return {"ok": True, "name": destination.name}
    except (OSError, ValueError, TypeError):
        return {"error": "Не удалось сохранить Markdown. Проверьте имя файла и доступ к папке."}
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass
