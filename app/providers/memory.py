"""Local full-text recall. Both public methods run all SQLite work off-loop."""

import asyncio
from contextlib import closing
import os
from pathlib import Path
import re
import sqlite3
from threading import Lock


class SQLiteMemory:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or Path(os.getenv("ASTRA_MEMORY_DB", "~/.astra_assistant/memory.sqlite3"))
        self._lock = Lock()
        self._initialized = False

    async def add(self, text: str, scope: str) -> None:
        if scope not in ("user", "game"):
            raise ValueError("Memory scope must be user or game")
        if text.strip():
            await asyncio.to_thread(self._execute, "INSERT INTO memories(text, scope) VALUES (?, ?)",
                                    (text.strip(), scope))

    async def search(self, query: str, scope: str, limit: int = 5) -> list[str]:
        if scope not in ("user", "game"):
            raise ValueError("Memory scope must be user or game")
        # Never feed operators, column selectors or quotes from ASR into MATCH.
        tokens = list(dict.fromkeys(re.findall(r"[^\W_]+", query[:2048].casefold())))[:32]
        if not tokens or limit <= 0:
            return []
        match = " OR ".join(f'"{token}"' for token in tokens)
        return await asyncio.to_thread(
            self._execute,
            "SELECT text FROM memories WHERE memories MATCH ? AND scope = ? "
            "ORDER BY rank, rowid DESC LIMIT ?",
            (match, scope, limit),
        )

    def _execute(self, sql: str, args: tuple) -> list[str]:
        # A worker may outlive a cancelled await, so serialize in the worker itself.
        with self._lock:
            path = self.path.expanduser()
            if not self._initialized:
                path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(path, timeout=3)) as db, db:
                if not self._initialized:
                    db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS memories USING fts5("
                               "text, scope UNINDEXED, tokenize='unicode61')")
                    self._initialized = True
                return [row[0] for row in db.execute(sql, args)]
