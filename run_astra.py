"""Astra Desktop Assistant — Standalone Executable Entry Point."""
import sys
import os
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

if __name__ == "__main__":
    import multiprocessing
    multiprocessing.freeze_support()
    from astra_assistant.app.main import main
    sys.exit(main())
