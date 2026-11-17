"""Saved conversations: every question and answer, with its sources or SQL, so past chats can be reopened.

They live in collections/chats.sqlite, next to the collections, because they quote your files just as the
indexes do. Deleting a chat deletes its messages; nothing else refers to them.
"""
import datetime as dt
import json
import secrets
import sqlite3
from pathlib import Path

from . import collection as coll


def _now():
    return dt.datetime.now().isoformat(timespec="seconds")


def pack_names(names):
    """The collections of a chat as stored: one name as itself (as older chats have it), several as JSON."""
    names = [n for n in dict.fromkeys(names or []) if n]
    return names[0] if len(names) == 1 else json.dumps(names) if names else ""


def unpack_names(value):
    if not value:
        return []
    return json.loads(value) if value.startswith("[") else [value]


def _with_names(row):
    row = dict(row)
    row["collections"] = unpack_names(row.get("collection", ""))
    return row


class ChatStore:
    def __init__(self, path=None):
        self.path = Path(path) if path else coll.HOME / "chats.sqlite"

    def db(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(self.path, timeout=30)
        con.row_factory = sqlite3.Row
        con.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS chats(
                id TEXT PRIMARY KEY, title TEXT DEFAULT '', collection TEXT DEFAULT '', created TEXT, updated TEXT);
            CREATE TABLE IF NOT EXISTS messages(
                id INTEGER PRIMARY KEY, chat_id TEXT NOT NULL, role TEXT NOT NULL, content TEXT DEFAULT '',
                meta TEXT DEFAULT '{}', created TEXT);
            CREATE INDEX IF NOT EXISTS messages_chat ON messages(chat_id, id);
        """)
        return con

    def _run(self, fn):
        con = self.db()
        try:
            with con:
                return fn(con)
        finally:
            con.close()

    def create(self, collections=()):
        chat_id = secrets.token_hex(6)
        names = [collections] if isinstance(collections, str) else collections
        self._run(lambda con: con.execute("INSERT INTO chats(id, collection, created, updated) VALUES (?, ?, ?, ?)",
                                          (chat_id, pack_names(names), _now(), _now())))
        return chat_id

    def list(self):
        return self._run(lambda con: [_with_names(r) for r in con.execute(
            "SELECT id, title, collection, updated FROM chats ORDER BY updated DESC")])

    def get(self, chat_id):
        def read(con):
            chat = con.execute("SELECT * FROM chats WHERE id = ?", (chat_id,)).fetchone()
            if chat is None:
                raise coll.CollectionError("That chat no longer exists.")
            messages = [{"id": r["id"], "role": r["role"], "content": r["content"], "meta": json.loads(r["meta"]),
                         "created": r["created"]}
                        for r in con.execute("SELECT * FROM messages WHERE chat_id = ? ORDER BY id", (chat_id,))]
            return {**_with_names(chat), "messages": messages}
        return self._run(read)

    def update(self, chat_id, **fields):
        if "collections" in fields:
            fields["collection"] = pack_names(fields.pop("collections"))
        allowed = {k: v for k, v in fields.items() if k in ("title", "collection")}
        if allowed:
            sets = ", ".join(f"{k} = ?" for k in allowed)
            self._run(lambda con: con.execute(f"UPDATE chats SET {sets}, updated = ? WHERE id = ?",
                                              (*allowed.values(), _now(), chat_id)))

    def delete(self, chat_id):
        def drop(con):
            con.execute("DELETE FROM messages WHERE chat_id = ?", (chat_id,))
            con.execute("DELETE FROM chats WHERE id = ?", (chat_id,))
        self._run(drop)

    def add(self, chat_id, role, content, meta=None):
        def insert(con):
            cur = con.execute("INSERT INTO messages(chat_id, role, content, meta, created) VALUES (?, ?, ?, ?, ?)",
                              (chat_id, role, content, json.dumps(meta or {}), _now()))
            con.execute("UPDATE chats SET updated = ? WHERE id = ?", (_now(), chat_id))
            if role == "user":  # a new chat is named after its first question
                con.execute("UPDATE chats SET title = ? WHERE id = ? AND title = ''", (_title(content), chat_id))
            return cur.lastrowid
        return self._run(insert)

    def answer(self, chat_id, message_id):
        """(question, answer message) for one answer of a chat, to copy into a notebook."""
        msgs = self.get(chat_id)["messages"]
        for i, m in enumerate(msgs):
            if m["id"] == message_id and m["role"] == "assistant":
                question = next((q["content"] for q in reversed(msgs[:i]) if q["role"] == "user"), "")
                return question, m
        raise coll.CollectionError("That answer is no longer in the chat.")

    def history(self, chat_id, turns=3):
        """The last few (question, answer) pairs that got an answer, oldest first, for follow-up questions."""
        msgs = self.get(chat_id)["messages"]
        pairs = []
        for q, a in zip(msgs, msgs[1:]):
            if q["role"] == "user" and a["role"] == "assistant" and a["content"] and not a["meta"].get("error"):
                pairs.append((a["meta"].get("searched") or q["content"], a["content"]))
        return pairs[-turns:]


def _title(text):
    text = " ".join(text.split())
    return text if len(text) <= 60 else text[:57].rsplit(" ", 1)[0] + "..."
