"""Astra Desktop Assistant — Standalone Executable Entry Point."""
import os
import subprocess
import sys
import types
from pathlib import Path

# Ensure root directory and parent are in sys.path
root_dir = Path(__file__).resolve().parent
parent_dir = root_dir.parent

if str(root_dir) not in sys.path:
    sys.path.insert(0, str(root_dir))
if str(parent_dir) not in sys.path:
    sys.path.insert(0, str(parent_dir))

# Ensure astra_assistant package resolves properly in standalone/frozen mode
if not getattr(sys, "frozen", False) and "astra_assistant" not in sys.modules:
    pkg = types.ModuleType("astra_assistant")
    pkg.__path__ = [str(root_dir)]
    pkg.__file__ = str(root_dir / "__init__.py")
    sys.modules["astra_assistant"] = pkg


def _maybe_reexec_in_venv(project_root: Path) -> None:
    """Re-exec into the project's .venv Python if invoked from a global interpreter."""
    if getattr(sys, "frozen", False) or os.environ.get("ASTRA_NO_VENV_REEXEC") == "1":
        return
    venv_dir = project_root / ".venv"
    venv_py = (
        venv_dir / "Scripts" / "python.exe"
        if os.name == "nt"
        else venv_dir / "bin" / "python"
    )
    if not venv_py.is_file():
        return
    try:
        if Path(sys.prefix).resolve() == venv_dir.resolve():
            return
    except OSError:
        pass

    env = dict(os.environ)
    env["ASTRA_NO_VENV_REEXEC"] = "1"
    args = sys.argv[1:]
    script = str(Path(__file__).resolve())
    is_console_mode = any(
        a in ("--check", "--test", "--test-mode", "--debug", "-h", "--help")
        for a in args
    )
    is_windowless = (
        os.name == "nt"
        and not is_console_mode
        and Path(sys.executable).name.lower() == "pythonw.exe"
    )
    venv_pyw = venv_dir / "Scripts" / "pythonw.exe"
    if is_windowless and venv_pyw.is_file():
        subprocess.Popen(
            [str(venv_pyw), "-X", "utf8", script, *args],
            cwd=str(project_root),
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        sys.exit(0)
    sys.exit(
        subprocess.call(
            [str(venv_py), "-X", "utf8", script, *args],
            cwd=str(project_root),
            env=env,
        )
    )


if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    _maybe_reexec_in_venv(root_dir)
    from astra_assistant.app.main import main
    sys.exit(main())
