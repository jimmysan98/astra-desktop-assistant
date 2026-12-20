"""Local full-text recall. All SQLite work runs off-loop."""

import asyncio
from contextlib import closing
import os
from pathlib import Path
import re
import sqlite3
from threading import Lock

from ..dialogue_memory import MAX_TURNS, bounded_turn


_EXPLICIT = " AND text NOT GLOB 'Пользователь: *\nАстра: *'"


def _tokens(query: str) -> list[str]:
    # Never feed operators, column selectors or quotes from ASR into MATCH.
    return list(dict.fromkeys(re.findall(r"[^\W_]+", query[:2048].casefold())))[:32]


def validate_chat_id(chat_id: str) -> None:
    if not isinstance(chat_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", chat_id):
        raise ValueError("Invalid chat ID")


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

    async def add_turn(self, chat_id: str, scope: str, question: str, answer: str) -> None:
        validate_chat_id(chat_id)
        if scope not in ("user", "game") or not question.strip() or not answer.strip():
            raise ValueError("Invalid dialogue turn")
        await asyncio.to_thread(
            self._execute,
            "INSERT INTO dialogue_turns(chat_id, scope, question, answer, created_at) "
            "VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)",
            (chat_id, scope, question.strip(), answer.strip()),
        )

    def load_chat(self, chat_id: str) -> list[dict]:
        """Called from the desktop bridge worker when opening an existing chat."""
        validate_chat_id(chat_id)
        history = []
        for scope in ("user", "game"):
            rows = self._execute(
                "SELECT question, answer FROM dialogue_turns WHERE chat_id = ? AND scope = ? "
                "ORDER BY rowid DESC LIMIT ?", (chat_id, scope, MAX_TURNS), rows=True,
            )
            for question, answer in reversed(rows):
                question, answer = bounded_turn(question, answer)
                history.append(dict(scope=scope, question=question, answer=answer))
        return history

    def delete_chat(self, chat_id: str) -> None:
        validate_chat_id(chat_id)
        self._execute("DELETE FROM dialogue_turns WHERE chat_id = ?", (chat_id,))

    async def questions(self, scope: str, topic: str = "") -> list[str]:
        """Explicit local recall across chats. Search user input only."""
        if scope not in ("user", "game"):
            raise ValueError("Memory scope must be user or game")
        sql = "SELECT question FROM dialogue_turns WHERE scope = ?"
        args = (scope,)
        if topic:
            tokens = _tokens(topic)
            if not tokens:
                return []
            sql += " AND question MATCH ?"
            args += (" AND ".join(f'"{token}"*' for token in tokens),)
        return await asyncio.to_thread(self._execute, sql + " ORDER BY rowid DESC LIMIT 5", args)

    async def search(self, query: str, scope: str, limit: int = 5) -> list[str]:
        return await self._find(query, scope, limit, facts_only=False)

    async def facts(self, query: str, scope: str, limit: int = 5) -> list[str]:
        """Only explicit 'запомни' records. Do not send archived chats to a different chat."""
        return await self._find(query, scope, limit, facts_only=True)

    async def _find(self, query: str, scope: str, limit: int, facts_only: bool) -> list[str]:
        if scope not in ("user", "game"):
            raise ValueError("Memory scope must be user or game")
        if limit <= 0:
            return []
        # Previous versions put question/answer transcripts in the same FTS table.
        explicit = _EXPLICIT if facts_only else ""
        if facts_only and not query.strip():
            return await asyncio.to_thread(
                self._execute,
                "SELECT text FROM memories WHERE scope = ?" + explicit + " ORDER BY rowid DESC LIMIT ?",
                (scope, limit),
            )
        tokens = _tokens(query)
        if not tokens:
            return []
        match = " OR ".join(f'"{token}"' for token in tokens)
        sql = "SELECT text, rank, rowid FROM memories WHERE memories MATCH ? AND scope = ?" + explicit
        args = (match, scope)
        if not facts_only:
            sql += (" UNION ALL SELECT 'Пользователь: ' || question || char(10) || 'Астра: ' || answer, "
                    "rank, rowid FROM dialogue_turns WHERE dialogue_turns MATCH ? AND scope = ?")
            args += (match, scope)
        return await asyncio.to_thread(self._execute, sql + " ORDER BY rank, rowid DESC LIMIT ?", args + (limit,))

    async def records(self, scope: str, offset: int = 0) -> list[dict]:
        if scope not in ("user", "game") or type(offset) is not int or not 0 <= offset <= 1000000:
            raise ValueError("Invalid memory page")
        rows = await asyncio.to_thread(
            self._execute, "SELECT rowid, text FROM memories WHERE scope = ?" + _EXPLICIT +
            " ORDER BY rowid DESC LIMIT 11 OFFSET ?", (scope, offset), rows=True,
        )
        return [{"id": rowid, "text": text} for rowid, text in rows]

    async def forget(self, scope: str, rowid: int, text: str) -> bool:
        if (scope not in ("user", "game") or type(rowid) is not int or not 0 < rowid < 2 ** 63
                or not isinstance(text, str) or not text):
            return False
        # Recheck the exact text as FTS may reuse a rowid after a deletion.
        changed = await asyncio.to_thread(
            self._execute, "DELETE FROM memories WHERE scope = ? AND rowid = ? AND text = ?" + _EXPLICIT,
            (scope, rowid, text), changes=True,
        )
        return changed == 1

    def _execute(self, sql: str, args: tuple, *, rows=False, changes=False):
        # A worker may outlive a cancelled await, so serialize in the worker itself.
        with self._lock:
            path = self.path.expanduser()
            if not self._initialized:
                path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(path, timeout=3)) as db, db:
                if not self._initialized:
                    db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS memories USING fts5("
                               "text, scope UNINDEXED, tokenize='unicode61')")
                    db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS dialogue_turns USING fts5("
                               "question, answer, chat_id UNINDEXED, scope UNINDEXED, "
                               "created_at UNINDEXED, tokenize='unicode61')")
                    self._initialized = True
                cursor = db.execute(sql, args)
                if changes:
                    return cursor.rowcount
                return cursor.fetchall() if rows else [row[0] for row in cursor]
