"""A collection: a set of your files plus a search index over them, kept in one folder on this computer.

    collections/<name>/
        settings.json   which models to use, which folders/databases are linked
        files/          copies of files you added through the app (linked folders are read where they are)
        index.sqlite    the text chunks, one vector per chunk, and a keyword index

Search is hybrid: meaning (vectors from the embedding model) and exact words (SQLite full-text search) are each
ranked, then merged with reciprocal rank fusion. Words alone miss paraphrases; vectors alone miss codes, names
and numbers; together they miss less.
"""
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import sqlite3
import threading
from pathlib import Path

import numpy as np

from . import readers
from . import connect, online
from . import sql as sqlmode
from .models import ModelError, Models, document_text, is_embed_model, query_text, recommended_chat_model

HOME = Path(os.environ.get("LOCALRAG_HOME", Path(__file__).resolve().parent.parent / "collections"))
DEFAULTS = {"embed_model": "embeddinggemma", "chat_model": "", "server": "ollama", "base_url": "", "local_only": False,
            "max_rows": 10000, "top_k": 5, "sources": []}
SKIP_DIRS = {"node_modules", "__pycache__", "venv", "site-packages"}
EMBED_BATCH = 16
STOPWORDS = set("""a an and are as at be by did do does for from had has have how i in is it its of on or that the
their there these this to was were what when where which who why will with you your about into than then them they
can could would should may might much many more most per vs""".split())
SYSTEM_PROMPT = """You are Soundings, a research assistant for Bigelow Laboratory for Ocean Sciences. \
You answer questions using only the numbered sources given to you, which are \
excerpts from the user's own files. Write in a clear, professional tone.
- After each statement, cite the source or sources it comes from in square brackets, like [1] or [2][4].
- Copy numbers exactly as they appear, with their units and years.
- If the sources do not answer the question, reply "I could not find this in your files." and say which sources \
came closest. Never answer from your own knowledge and never guess.
- Be brief: a few sentences or a short list."""

CONDENSE_PROMPT = """Rewrite the user's last message as one standalone question that someone could understand \
without seeing the conversation. Keep every name, place, number, year and unit it depends on. Reply with the \
question only."""
FOLLOW_UP = re.compile(r"^(and|but|also|so|then|what about|how about|same|compare)\b|\b(it|its|they|them|their|"
                       r"those|these|he|she|his|her|there|that one|the same|instead|previous|above|earlier)\b", re.I)


def is_follow_up(question):
    """Whether a question probably leans on the conversation ("and in 2019?", "what about Hancock?")."""
    return len(re.findall(r"\w+", question)) <= 3 or bool(FOLLOW_UP.search(question))


_locks = {}
_matrices = {}  # index path -> (version, chunk ids, normalised vectors)


class CollectionError(ValueError):
    """Something the user can fix: a bad name, a missing path, an unsupported file."""


class _FileLock:
    """Stops two processes (the app and the command line, say) from updating one index at the same time."""

    def __init__(self, path):
        self.path, self.f = path, None

    def acquire(self):
        self.f = open(self.path, "a+")
        try:
            if os.name == "nt":
                import msvcrt
                self.f.seek(0)
                msvcrt.locking(self.f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            self.f.close()
            self.f = None
            return False

    def release(self):
        if self.f:
            self.f.close()  # closing the file releases the lock
            self.f = None


def _now():
    return dt.datetime.now().isoformat(timespec="seconds")


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(1 << 20):
            h.update(block)
    return h.hexdigest()


def safe_name(name):
    name = re.sub(r"\s+", " ", str(name)).strip()
    if not re.fullmatch(r"[\w][\w .()-]{0,59}", name) or name.endswith("."):
        raise CollectionError("Use up to 60 letters, numbers, spaces, dots, dashes or underscores for the name.")
    return name


class Collection:
    def __init__(self, root):
        self.root = Path(root)
        self.name = self.root.name
        self.files_dir = self.root / "files"
        self.index_path = self.root / "index.sqlite"
        self.settings_path = self.root / "settings.json"
        self.cache_path = self.root / "tables.duckdb"  # SQLite and Excel tables, copied for SQL questions

    # -- creating and finding ---------------------------------------------------------------------------------
    @classmethod
    def create(cls, name, **settings):
        root = HOME / safe_name(name)
        if root.exists():
            raise CollectionError(f"A collection called {root.name} already exists.")
        (root / "files").mkdir(parents=True)
        c = cls(root)
        c.save_settings({**DEFAULTS, **settings})
        return c

    @classmethod
    def open(cls, name):
        root = HOME / safe_name(name)
        if not (root / "settings.json").exists():
            raise CollectionError(f"There is no collection called {name}.")
        return cls(root)

    @classmethod
    def all(cls):
        if not HOME.exists():
            return []
        return [cls(p) for p in sorted(HOME.iterdir(), key=lambda p: p.name.lower()) if (p / "settings.json").exists()]

    def delete(self):
        """Delete the index and the copies in files/. Linked folders and databases are not touched."""
        with self.lock:
            _matrices.pop(str(self.index_path), None)
            shutil.rmtree(self.root)

    # -- settings ---------------------------------------------------------------------------------------------
    @property
    def settings(self):
        return {**DEFAULTS, **json.loads(self.settings_path.read_text())}

    def save_settings(self, settings):
        self.settings_path.write_text(json.dumps(settings, indent=2))

    def set(self, **changes):
        s = self.settings
        unknown = set(changes) - set(DEFAULTS)
        if unknown:
            raise CollectionError(f"Unknown setting(s): {', '.join(sorted(unknown))}")
        s.update(changes)
        self.save_settings(s)

    def models(self):
        s = self.settings
        return Models(s["server"], s["base_url"] or None)

    @property
    def local_only(self):
        """True for a collection whose passages must never go to an online service: one marked so in its settings,
        or a ready-made pack marked local_only (the lab packs of 0.3-0.5 held NOEP tables before they were public)."""
        if str(self.settings.get("local_only")).lower() in ("true", "1", "yes"):
            return True
        try:
            pack = json.loads((self.root / "pack.json").read_text())
        except (OSError, ValueError):
            return False
        return bool(pack.get("local_only")) or "NOEP" in pack.get("note", "")

    @property
    def lock(self):
        return _locks.setdefault(str(self.root), threading.Lock())

    # -- sources ----------------------------------------------------------------------------------------------
    def link(self, path):
        """Index a file, folder or database where it is (nothing is copied)."""
        p = Path(path).expanduser().resolve()
        if not p.exists():
            raise CollectionError(f"Nothing found at {p}")
        if p.is_file() and not readers.supported(p):
            raise CollectionError(f"{p.name}: this file type is not supported.")
        if HOME.resolve() in (p, *p.parents):
            raise CollectionError("That folder holds the collections themselves. Link a folder of your data.")
        s = self.settings
        if str(p) not in s["sources"]:
            s["sources"].append(str(p))
            self.save_settings(s)
        return str(p)

    def unlink(self, path):
        s = self.settings
        s["sources"] = [x for x in s["sources"] if x != str(path)]
        self.save_settings(s)
        self._forget(lambda key: key == str(path) or key.startswith(str(path) + os.sep))

    def add_file(self, filename, stream, length):
        """Copy a file (from the app's drop zone) into files/."""
        name = Path(str(filename).replace("\\", "/")).name.lstrip(".")
        if not name or Path(name).suffix.lower() not in readers.READERS:
            raise CollectionError(f"{filename}: this file type is not supported.")
        self.files_dir.mkdir(parents=True, exist_ok=True)
        dest = self.files_dir / name
        tmp = dest.with_name(f".{name}.part")
        with open(tmp, "wb") as out:
            left = length
            while left > 0:
                block = stream.read(min(left, 1 << 20))
                if not block:
                    break
                out.write(block)
                left -= len(block)
        if left > 0:
            tmp.unlink()
            raise CollectionError(f"{name}: the upload was cut off.")
        tmp.replace(dest)
        return name

    def remove_file(self, key):
        """Remove one added file (its copy and its chunks)."""
        p = (self.root / key).resolve()
        if self.files_dir.resolve() not in p.parents:
            raise CollectionError("Only files added to the collection can be removed this way; unlink folders instead.")
        p.unlink(missing_ok=True)
        self._forget(lambda k: k == key)

    def _key(self, path):
        """Files in files/ are stored relative to the collection, so the folder can be moved or shared."""
        p = Path(path).resolve()
        try:
            return p.relative_to(self.root.resolve()).as_posix()
        except ValueError:
            return str(p)

    def scan(self):
        """{key: path} for every supported file in files/ and the linked paths. Also returns missing links."""
        found, missing = {}, []
        home = HOME.resolve()
        for root in [self.files_dir] + [Path(p) for p in self.settings["sources"]]:
            if root.is_file():
                found[self._key(root)] = root
                continue
            if not root.is_dir():
                if root != self.files_dir:
                    missing.append(str(root))
                continue
            for dirpath, dirnames, filenames in os.walk(root):
                here = Path(dirpath)
                dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d not in SKIP_DIRS
                                     and (here / d).resolve() != home)
                for f in sorted(filenames):
                    p = here / f
                    if readers.supported(p):
                        found[self._key(p)] = p
        return found, missing

    # -- the index --------------------------------------------------------------------------------------------
    def db(self):
        con = sqlite3.connect(self.index_path, timeout=60)
        con.row_factory = sqlite3.Row
        con.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS files(
                id INTEGER PRIMARY KEY, key TEXT UNIQUE NOT NULL, size INTEGER, mtime REAL, sha256 TEXT,
                chunks INTEGER DEFAULT 0, notes TEXT DEFAULT '', error TEXT DEFAULT '', indexed_at TEXT);
            CREATE TABLE IF NOT EXISTS chunks(
                id INTEGER PRIMARY KEY, file_id INTEGER NOT NULL, title TEXT, location TEXT, text TEXT NOT NULL,
                vec BLOB NOT NULL);
            CREATE INDEX IF NOT EXISTS chunks_file ON chunks(file_id);
            CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(
                title, text, content='chunks', content_rowid='id', tokenize='porter unicode61');
            CREATE TRIGGER IF NOT EXISTS chunks_ai AFTER INSERT ON chunks BEGIN
                INSERT INTO chunks_fts(rowid, title, text) VALUES (new.id, new.title, new.text); END;
            CREATE TRIGGER IF NOT EXISTS chunks_ad AFTER DELETE ON chunks BEGIN
                INSERT INTO chunks_fts(chunks_fts, rowid, title, text) VALUES ('delete', old.id, old.title, old.text);
            END;
            CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE IF NOT EXISTS sql_tables(
                id INTEGER PRIMARY KEY, file_id INTEGER NOT NULL, title TEXT, name TEXT UNIQUE, kind TEXT, ref TEXT,
                rows INTEGER, info TEXT);
        """)
        if "sql_state" not in {r[1] for r in con.execute("PRAGMA table_info(files)")}:
            con.execute("ALTER TABLE files ADD COLUMN sql_state TEXT")  # indexes made before SQL mode existed
        return con

    @staticmethod
    def _meta(con, key, value=None):
        if value is None:
            row = con.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
            return row[0] if row else None
        con.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, str(value)))

    def _bump(self, con):
        self._meta(con, "version", int(self._meta(con, "version") or 0) + 1)

    def _drop_file(self, con, file_id):
        con.execute("DELETE FROM sql_tables WHERE file_id = ?", (file_id,))
        con.execute("DELETE FROM chunks WHERE file_id = ?", (file_id,))
        con.execute("DELETE FROM files WHERE id = ?", (file_id,))

    def _forget(self, match):
        if not self.index_path.exists():
            return
        with self.lock, self.db() as con:
            for row in con.execute("SELECT id, key FROM files").fetchall():
                if match(row["key"]):
                    self._drop_file(con, row["id"])
            self._bump(con)

    def status(self):
        """Every source and file with its state, for the app and `list`."""
        found, missing = self.scan()
        rows, n_tables = {}, 0
        if self.index_path.exists():
            con = self.db()
            try:
                with con:
                    rows = {r["key"]: dict(r) for r in con.execute("SELECT * FROM files")}
                    n_tables = con.execute("SELECT count(*) FROM sql_tables").fetchone()[0]
                    self._settle(con, found, rows)
            finally:
                con.close()
        files = []
        for key, p in sorted(found.items()):
            r, st = rows.get(key), p.stat()
            if r is None:
                state = "new"
            elif r["error"]:
                state = "error"
            elif r["size"] != st.st_size or r["mtime"] != st.st_mtime:
                state = "changed"
            else:
                state = "indexed"
            files.append({"key": key, "name": p.name, "kind": readers.kind(p), "size": st.st_size, "state": state,
                          "chunks": r["chunks"] if r else 0, "notes": r["notes"] if r else "",
                          "error": r["error"] if r else "", "added": key.startswith("files/")})
        for key in rows.keys() - found.keys():
            files.append({"key": key, "name": Path(key).name, "kind": readers.kind(key), "size": 0,
                          "state": "removed", "chunks": rows[key]["chunks"], "notes": "", "error": "",
                          "added": key.startswith("files/")})
        s = self.settings
        return {"name": self.name, "settings": s, "files": files, "missing": missing,
                "chunks": sum(f["chunks"] for f in files if f["state"] != "removed"), "tables": n_tables,
                "pending": sum(f["state"] in ("new", "changed", "removed") for f in files)}

    @staticmethod
    def _settle(con, found, rows):
        """A copied or unzipped folder gets new file times. A file whose size is unchanged is checked by its
        SHA-256; if the content is the same, its new time is recorded, so it does not wait to be indexed again."""
        for key, p in found.items():
            r = rows.get(key)
            if r is None or r["error"] or not r["sha256"]:
                continue
            st = p.stat()
            if r["size"] == st.st_size and r["mtime"] != st.st_mtime and _sha256(p) == r["sha256"]:
                con.execute("UPDATE files SET mtime = ? WHERE id = ?", (st.st_mtime, r["id"]))
                r["mtime"] = st.st_mtime

    def update(self, progress=None, stop=None):
        """Bring the index up to date: read new and changed files, embed their chunks, drop removed files.
        progress(message, done, total) is called as it goes; stop() returning True ends it early, safely."""
        progress = progress or (lambda message, done, total: None)
        stop = stop or (lambda: False)
        s = self.settings
        models, model = self.models(), s["embed_model"]
        if not models.has(model):
            raise ModelError(f"The search model {model} is not on this computer yet. Download it in the app, "
                             f"or run: ollama pull {model}")
        report = {"added": 0, "updated": 0, "removed": 0, "unchanged": 0, "errors": [], "notes": [], "chunks": 0}
        if not self.lock.acquire(blocking=False):
            raise CollectionError("This collection is already being updated.")
        flock = _FileLock(self.root / ".lock")
        if not flock.acquire():
            self.lock.release()
            raise CollectionError("This collection is being updated in another window or terminal. Wait for it to "
                                  "finish, then try again.")
        con = None
        try:
            con = self.db()
            if (old := self._meta(con, "embed_model")) and old != model:
                progress(f"The search model changed from {old} to {model}: rebuilding everything", 0, 1)
                with con:
                    con.execute("DELETE FROM chunks")
                    con.execute("DELETE FROM files")
            found, _ = self.scan()
            known = {r["key"]: r for r in con.execute("SELECT * FROM files")}
            with con:
                for key in known.keys() - found.keys():
                    self._drop_file(con, known[key]["id"])
                    report["removed"] += 1
                self._bump(con)
            todo = []
            for key, p in found.items():
                r, st = known.get(key), p.stat()
                if r and not r["error"] and r["size"] == st.st_size and r["mtime"] == st.st_mtime:
                    report["unchanged"] += 1
                else:
                    todo.append((key, p, st, r))
            for i, (key, p, st, r) in enumerate(todo, 1):
                if stop():
                    progress("Stopped. Run the update again to finish.", i - 1, len(todo))
                    break
                label = f"File {i} of {len(todo)}: {p.name}"
                progress(f"{label}: reading", i - 1, len(todo))
                sha = _sha256(p)
                if r and not r["error"] and r["sha256"] == sha:  # touched, not changed
                    with con:
                        con.execute("UPDATE files SET size = ?, mtime = ? WHERE id = ?", (st.st_size, st.st_mtime, r["id"]))
                    report["unchanged"] += 1
                    continue
                try:
                    pieces, notes = readers.read(p, s["max_rows"])
                    chunks = [(pc.where, t) for pc in pieces
                              for t in ([pc.text] if pc.raw else [readers.clean(pc.text)] if pc.ready
                                        else readers.split(pc.text)) if t.strip()]
                    vecs = []
                    for b in range(0, len(chunks), EMBED_BATCH):
                        if stop():
                            raise InterruptedError
                        batch = chunks[b:b + EMBED_BATCH]
                        progress(f"{label}: embedding chunk {b + 1}-{b + len(batch)} of {len(chunks)}", i - 1, len(todo))
                        vecs += models.embed(model, [document_text(model, t, p.stem) for _, t in batch])
                    error = "" if chunks else "no text found in this file"
                    tables = self._catalog(p, key, notes, progress, label, i - 1, len(todo))
                except InterruptedError:
                    progress("Stopped. Run the update again to finish.", i - 1, len(todo))
                    break
                except ModelError:
                    raise
                except Exception as e:
                    chunks, vecs, notes, tables = [], [], [], None
                    error = f"could not read it ({e.__class__.__name__}: {e})"[:500]
                with con:
                    if r:
                        self._drop_file(con, r["id"])
                    cur = con.execute("INSERT INTO files(key, size, mtime, sha256, chunks, notes, error, indexed_at) "
                                      "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                                      (key, st.st_size, st.st_mtime, sha, len(chunks), "; ".join(notes), error, _now()))
                    con.executemany("INSERT INTO chunks(file_id, title, location, text, vec) VALUES (?, ?, ?, ?, ?)",
                                    [(cur.lastrowid, p.name, where, text, np.asarray(v, np.float32).tobytes())
                                     for (where, text), v in zip(chunks, vecs)])
                    if tables is not None:
                        self._save_tables(con, cur.lastrowid, key, p, tables)
                    elif sqlmode.is_table_file(p):
                        con.execute("UPDATE files SET sql_state = 'failed' WHERE id = ?", (cur.lastrowid,))
                    self._meta(con, "embed_model", model)
                    self._bump(con)
                report["updated" if r else "added"] += 1
                report["chunks"] += len(chunks)
                if error:
                    report["errors"].append(f"{p.name}: {error}")
                report["notes"] += [f"{p.name}: {n}" for n in notes]
            else:
                self._catalog_missing(con, found, report, progress)
                progress("Up to date", len(todo), len(todo))
        finally:
            if con is not None:
                con.close()
            flock.release()
            self.lock.release()
        return report

    # -- tables for SQL questions ----------------------------------------------------------------------------
    def _file(self, key):
        return self.root / key if key.startswith("files/") else Path(key)

    def _catalog(self, path, key, notes, progress, label, done, total):
        """Describe a table file for SQL questions. None if it is not a table file or could not be described."""
        if not sqlmode.is_table_file(path):
            return None
        progress(f"{label}: preparing its tables for SQL questions", done, total)
        try:
            return sqlmode.catalog_file(path, key, self.cache_path)
        except Exception as e:
            notes.append(f"its tables could not be prepared for SQL questions ({' '.join(str(e).split())[:200]})")
            return None

    def _save_tables(self, con, file_id, key, path, tables):
        taken = {r[0].split(".")[0] for r in con.execute(
            "SELECT t.name FROM sql_tables t JOIN files f ON f.id = t.file_id WHERE f.key != ?", (key,))}
        prefix = sqlmode.unique(sqlmode.ident(Path(path).stem), taken)
        con.execute("DELETE FROM sql_tables WHERE file_id = ?", (file_id,))
        for t in tables:
            con.execute("INSERT INTO sql_tables(file_id, title, name, kind, ref, rows, info) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        (file_id, t["title"], f"{prefix}.{t['table']}" if t["table"] else prefix, t["kind"],
                         json.dumps(t["ref"]), t["rows"], json.dumps(t["info"])))
        con.execute("UPDATE files SET sql_state = 'ok' WHERE id = ?", (file_id,))

    def _catalog_missing(self, con, found, report, progress):
        """Table files indexed before SQL mode existed get their tables described now, without re-embedding.
        Then cached copies of SQLite/Excel files that left the collection are deleted."""
        rows = con.execute("SELECT id, key FROM files WHERE error = '' AND sql_state IS NULL").fetchall()
        todo = [(r["id"], r["key"]) for r in rows if r["key"] in found and sqlmode.is_table_file(r["key"])]
        for n, (file_id, key) in enumerate(todo, 1):
            p, notes = found[key], []
            tables = self._catalog(p, key, notes, progress, f"Table file {n} of {len(todo)}: {p.name}", n - 1, len(todo))
            with con:
                if tables is None:
                    con.execute("UPDATE files SET sql_state = ? WHERE id = ?", ("; ".join(notes) or "none", file_id))
                    report["notes"] += [f"{p.name}: {x}" for x in notes]
                else:
                    self._save_tables(con, file_id, key, p, tables)
        keep = {json.loads(r[0])[0] for r in con.execute("SELECT ref FROM sql_tables WHERE kind = 'cache'")}
        try:
            sqlmode.drop_unused_cache(self.cache_path, keep)
        except Exception:
            pass  # in use by a question right now; it is tidied next time

    def tables(self):
        """Every table that SQL questions can use, with its columns and the file it comes from."""
        if not self.index_path.exists():
            return []
        con = self.db()
        try:
            rows = con.execute("SELECT t.*, f.key, f.sha256 FROM sql_tables t JOIN files f ON f.id = t.file_id "
                               "ORDER BY t.name").fetchall()
        finally:
            con.close()
        return [{"name": r["name"], "title": r["title"], "kind": r["kind"], "ref": json.loads(r["ref"]),
                 "rows": r["rows"], "info": json.loads(r["info"]), "key": r["key"], "path": str(self._file(r["key"])),
                 "collection": self.name, "cache": str(self.cache_path), "sha256": r["sha256"]}
                for r in rows]

    def sql(self, query, limit=sqlmode.MAX_ROWS):
        """Run your own read-only SELECT over the collection's tables: (columns, rows, more)."""
        con = sqlmode.open_tables(self.tables())
        try:
            return sqlmode.run(con, query, limit)
        finally:
            con.close()

    # -- searching and answering ------------------------------------------------------------------------------
    def _matrix(self, con):
        version = self._meta(con, "version")
        cached = _matrices.get(str(self.index_path))
        if cached and cached[0] == version:
            return cached[1], cached[2]
        rows = con.execute("SELECT id, vec FROM chunks").fetchall()
        ids = np.array([r["id"] for r in rows], dtype=np.int64)
        m = np.vstack([np.frombuffer(r["vec"], np.float32) for r in rows]) if rows else np.zeros((0, 1), np.float32)
        m = m / np.maximum(np.linalg.norm(m, axis=1, keepdims=True), 1e-12)
        _matrices[str(self.index_path)] = (version, ids, m)
        return ids, m

    def _candidates(self, qvec, question, pool=50):
        """The chunks closest in meaning ([(id, cosine)]) and by words ([(id, bm25)]), up to pool of each."""
        if not self.index_path.exists():
            return [], []
        con = self.db()
        try:
            ids, m = self._matrix(con)
            if not len(ids) or m.shape[1] != len(qvec):
                return [], []
            n = min(len(ids), pool)
            sims = m @ qvec
            top = np.argpartition(-sims, n - 1)[:n]
            meaning = [(int(ids[j]), float(sims[j])) for j in top]
            words = [w for w in re.findall(r"\w+", question.lower()) if w not in STOPWORDS and len(w) > 1]
            by_words = []
            if words:
                match = " OR ".join('"' + w.replace('"', "") + '"' for w in dict.fromkeys(words))
                by_words = [(r[0], r[1]) for r in con.execute(
                    "SELECT rowid, bm25(chunks_fts) FROM chunks_fts WHERE chunks_fts MATCH ? "
                    "ORDER BY bm25(chunks_fts) LIMIT ?", (match, n))]
            return meaning, by_words
        finally:
            con.close()

    def _chunks(self, ids):
        if not ids:
            return {}
        con = self.db()
        try:
            return {r["id"]: dict(r) for r in con.execute(
                f"SELECT c.id, c.title, c.location, c.text, f.key FROM chunks c JOIN files f ON f.id = c.file_id "
                f"WHERE c.id IN ({','.join('?' * len(ids))})", list(ids))}
        finally:
            con.close()

    def search(self, question, k=None):
        """The k chunks that best match the question, best first."""
        return search([self], question, k or self.settings["top_k"])

    def chat_model(self, override=None):
        return Workspace([self]).chat_model(override)

    def ask(self, question, model=None, k=None, mode="auto", history=None):
        """See Workspace.ask: the same, for this collection alone."""
        return Workspace([self]).ask(question, model, k, mode, history)

    def answer(self, question, model=None, k=None, mode="auto"):
        return Workspace([self]).answer(question, model, k, mode)


def search(collections, question, k):
    """Hybrid search over one or more collections: each collection offers its closest chunks by meaning and by
    words; the two rankings are each made across all collections (cosine similarity is comparable when they share
    a search model) and merged with reciprocal rank fusion. Returns the k best, numbered from 1."""
    vecs, meaning, by_words = {}, [], []
    for c in collections:
        model = c.settings["embed_model"]
        if not c.index_path.exists():
            continue
        if model not in vecs:
            v = np.asarray(c.models().embed(model, [query_text(model, question)])[0], np.float32)
            vecs[model] = v / max(np.linalg.norm(v), 1e-12)
        mean, words = c._candidates(vecs[model], question)
        meaning += [(sim, i, cid) for cid, sim in mean for i in [collections.index(c)]]
        by_words += [(bm, i, cid) for cid, bm in words for i in [collections.index(c)]]
    meaning.sort(key=lambda x: -x[0])
    by_words.sort(key=lambda x: x[0])
    score, similarity = {}, {(i, cid): sim for sim, i, cid in meaning}
    for ranking in (meaning, by_words):
        for rank, (_, i, cid) in enumerate(ranking):
            score[(i, cid)] = score.get((i, cid), 0) + 1 / (60 + rank)
    best = sorted(score, key=score.get, reverse=True)[:k]
    rows = {}
    for i, c in enumerate(collections):
        found = c._chunks([cid for j, cid in best if j == i])
        rows.update({(i, cid): r for cid, r in found.items()})
    out = []
    for i, cid in best:
        r = rows.get((i, cid))
        if r is None:
            continue
        c = collections[i]
        out.append({"n": len(out) + 1, "file": r["title"], "key": r["key"], "path": str(c._file(r["key"])),
                    "collection": c.name, "where": r["location"], "text": r["text"],
                    "similarity": round(similarity.get((i, cid), 0.0), 3)})
    return out


class Workspace:
    """One or more collections asked as one: search ranks the passages of all of them together, and SQL questions
    see all of their tables. A chat about two collections uses a Workspace of two."""

    def __init__(self, collections):
        self.collections = list(collections)
        if not self.collections:
            raise CollectionError("Pick a collection to ask about: type # in the message box.")

    @classmethod
    def open(cls, names):
        return cls([Collection.open(n) for n in dict.fromkeys(names)])

    @property
    def name(self):
        return " + ".join(c.name for c in self.collections)

    def models(self):
        return self.collections[0].models()

    def tables(self):
        """Every table of every collection. A file in two collections (linked twice, or copied: the same content)
        appears once; two different files that would get the same name are told apart (ocean_accounts,
        ocean_accounts_2)."""
        out, seen, owner, prefix_of = [], set(), {}, {}
        for c in self.collections:
            for t in c.tables():
                same = (t["sha256"] or t["path"], t["title"])
                if same in seen:
                    continue
                seen.add(same)
                schema, dot, table = t["name"].partition(".")
                if t["path"] not in prefix_of:
                    prefix = schema
                    if owner.get(prefix, t["path"]) != t["path"]:
                        prefix = sqlmode.unique(prefix, set(owner))
                    owner[prefix], prefix_of[t["path"]] = t["path"], prefix
                out.append({**t, "name": prefix_of[t["path"]] + dot + table})
        return out

    def search(self, question, k=None):
        return search(self.collections, question, k or max(c.settings["top_k"] for c in self.collections))

    def chat_model(self, override=None):
        """The model that writes the answer. An online model is refused for a collection that must stay here."""
        model = override or self.collections[0].settings["chat_model"]
        if not model:
            chat = [m for m in self.models().installed() if not is_embed_model(m)]
            best = recommended_chat_model()[0]
            model = best if best in chat else chat[0] if chat else (online.models() or [""])[0]
            if not model:
                raise ModelError(f"No chat model is on this computer yet. Download one in the app, or run: ollama pull {best}")
        if online.is_online(model):
            kept = [c.name for c in self.collections if c.local_only]
            if kept:
                raise CollectionError(f"{' and '.join(kept)} must stay on this computer, so an online model cannot "
                                      "read its passages. Use a model on this computer instead.")
        return model

    def condense(self, question, history, chat):
        """A follow-up rewritten as a standalone question, using the last few (question, answer) pairs."""
        convo = "\n".join(f"User: {q}\nAssistant: {' '.join(a.split())[:400]}" for q, a in history)
        messages = [{"role": "system", "content": CONDENSE_PROMPT},
                    {"role": "user", "content": f"Conversation:\n{convo}\n\nLast message: {question}"}]
        out = "".join(self.models().chat(chat, messages, temperature=0, max_tokens=80)).strip()
        out = out.splitlines()[0].strip().strip('"').strip() if out else ""
        return out if 3 <= len(out) <= 400 else question

    def ask(self, question, model=None, k=None, mode="auto", history=None, series=None):
        """Answer a question, yielding events as it goes (the app streams them; answer() joins them):
            {"stage": ...}                       what is happening now
            {"route": "documents" | "tables" | "connect"}    where the answer will come from
            {"connect": {...}}                   the two series, their figures and cautions (connect.py)
            {"sources": [...]}                   the passages given to the model (documents)
            {"tables": [...]}                    the tables shown to the model (tables)
            {"sql": ..., "columns", "rows", "more"} or {"sql": ..., "error": ...}   the query and its result
            {"note": ...}                        for example why it switched from tables to documents
            {"text": ...}                        a piece of the answer
        mode "auto" uses SQL for how-much / how-many / trend questions when search finds table passages (or, for a
        total, an average or a trend over years, whenever there are tables), and documents otherwise; "documents"
        and "tables" force one route. If the tables cannot answer, auto falls back to the passages. "connect" (and
        auto, for a question that asks how two things relate, when there is a database of series) lines up two
        series by year and compares them; series=[id, id] picks them instead of the question's words.
        history: earlier (question, answer) pairs of the same chat. A follow-up is first rewritten into a standalone
        question, which is announced as {"searched": ...} and used for search, SQL and the answer."""
        if mode not in ("auto", "documents", "tables", "connect"):
            raise CollectionError("mode must be auto, documents, tables or connect.")
        from . import teams  # a team of agents is chosen like a model: "team:<id>" (teams.py)
        try:
            team = teams.resolve(model)
        except teams.TeamError as e:
            raise CollectionError(str(e)) from None
        if team:
            try:
                yield from teams.run(self, question, team, history)
            except teams.TeamError as e:
                raise CollectionError(str(e)) from None
            return
        from . import agents  # a named agent is chosen like a model: "agent:<id>" (agents.py)
        try:
            agent = agents.resolve(model)
        except agents.AgentError as e:
            raise CollectionError(str(e)) from None
        if agent:
            yield {"agent": {"id": agent["id"], "name": agent["name"], "model": agent["model"]}}
            model, k = agent["model"], k or agent["top_k"]
            if mode == "auto":
                mode = agent["mode"]
        chat = self.chat_model(model)
        tables = self.tables()
        if mode == "tables" and not tables:
            raise CollectionError("These collections have no tables to query. Add CSV, Excel, Parquet, SQLite or DuckDB "
                                  "files and update the index.")
        if history and is_follow_up(question):
            yield {"stage": "Reading the conversation"}
            standalone = self.condense(question, history, chat)
            if standalone.strip().lower() != question.strip().lower():
                question = standalone
                yield {"searched": question}
        if mode == "connect" or series or (mode == "auto" and tables and connect.wants(question)):
            sure = mode == "connect" or bool(series)
            answered, why = yield from connect.ask(self, question, chat, pinned=series, sure=sure)
            if answered:
                return
            if sure:
                yield {"text": f"I could not connect these: {why}. Name the two measures, for example \"How do Gulf "
                               f"of Maine bottom temperatures relate to Maine lobster landings?\""}
                return
            if why:
                yield {"note": f"Could not line up two series ({why}), so this answer comes from the files."}
        yield {"stage": "Searching your files"}
        hits = [] if mode == "tables" else self.search(question, k)
        table_files = {t["path"] for t in tables}
        if mode == "tables" or (mode == "auto" and tables and sqlmode.looks_numeric(question)
                                and (sqlmode.strongly_numeric(question) or any(h["path"] in table_files for h in hits))):
            answered, why = yield from self._ask_tables(question, chat, tables)
            if answered:
                return
            if mode == "tables":
                yield {"text": f"I could not answer this from the tables: {why}."}
                return
            yield {"note": f"The tables did not answer this ({why}), so this answer comes from the passages."}
        yield from self._ask_documents(question, chat, hits, agent, history)

    def _ask_documents(self, question, chat, hits, agent=None, history=None):
        if not hits:
            raise CollectionError("Nothing is indexed here yet. Add files to the collection and update its index first.")
        yield {"route": "documents"}
        yield {"sources": hits}
        yield {"stage": f"Reading {len(hits)} passages"}
        sources = "\n\n".join(f"[{h['n']}] {h['file']}{', ' + h['where'] if h['where'] else ''}\n{h['text']}"
                               for h in hits)
        if agent:  # its own instructions, and the last turns of the chat (to say "now make it shorter")
            from . import agents
            messages = [{"role": "system", "content": agents.system_prompt(agent)}]
            for q, a in (history or [])[-3:]:
                messages += [{"role": "user", "content": q}, {"role": "assistant", "content": a[:3000]}]
        else:
            messages = [{"role": "system", "content": SYSTEM_PROMPT}]
        messages.append({"role": "user", "content": f"Sources:\n\n{sources}\n\nQuestion: {question}"})
        for piece in self.models().chat(chat, messages):
            yield {"text": piece}

    def _ask_tables(self, question, chat, tables):
        """Pick tables, have the model write a query (one retry on an error or an empty result), run it, show it,
        then have the model explain the result. Yields events; returns (answered, reason if not)."""
        yield {"route": "tables"}
        yield {"stage": "Choosing tables"}
        ranked, scores = sqlmode.rank_tables(tables, self.search(question, 40), question)
        pool = ranked[:10]
        for t in ranked[:3]:
            pool += [o for o in sqlmode.partners(t, ranked) if o not in pool][:3]
        try:
            con = sqlmode.open_tables(pool)
        except sqlmode.SQLError as e:
            return False, str(e)
        result, query, why = None, None, ""
        try:
            matches = sqlmode.value_matches(con, pool, question)
            detailed, brief = sqlmode.choose(pool, scores, matches, question)
            yield {"tables": [t["name"] for t in detailed]}
            prompt = sqlmode.schema_prompt(detailed, brief, matches)
            messages = [{"role": "system", "content": sqlmode.SQL_SYSTEM},
                        {"role": "user", "content": f"Tables:\n\n{prompt}\n\nQuestion: {question}"}]
            for attempt in (1, 2):
                yield {"stage": "Writing a SQL query" if attempt == 1 else "Correcting the query"}
                reply = "".join(self.models().chat(chat, messages, temperature=0))
                query = sqlmode.extract_sql(reply)
                if query is None:
                    why = "the model found no way to answer it from these tables"
                    break
                try:
                    result = sqlmode.run(con, query)
                except sqlmode.SQLError as e:
                    result, why = None, f"the query failed: {e}"
                    fix = f"That query failed with this error:\n{e}\nWrite a corrected query."
                else:
                    if result[1] or attempt == 2:
                        break
                    why = "the query found no matching rows"
                    fix = ("That query returned no rows. Check the values listed for each column, loosen text "
                           "filters (ILIKE '%word%'), and write a corrected query, or reply NO_SQL.")
                messages += [{"role": "assistant", "content": reply}, {"role": "user", "content": fix}]
        finally:
            con.close()
        if result is None:
            if query:
                yield {"sql": query, "error": why}
            return False, why
        columns, rows, more = result
        yield {"sql": query, "columns": columns, "rows": [[sqlmode.cell(v) for v in r] for r in rows], "more": more}
        if not rows:
            return False, "the query found no matching rows"
        yield {"stage": "Explaining the result"}
        messages = [{"role": "system", "content": sqlmode.ANSWER_SYSTEM},
                    {"role": "user", "content": f"Question: {question}\n\nSQL:\n{query}\n\nResult "
                                                f"{sqlmode.result_text(columns, rows, more)}"}]
        for piece in self.models().chat(chat, messages):
            yield {"text": piece}
        return True, ""

    def answer(self, question, model=None, k=None, mode="auto"):
        """The whole answer as text, then the query or the numbered sources. Handy in a notebook or script."""
        text, extra = [], []
        for ev in self.ask(question, model, k, mode):
            if "text" in ev:
                text.append(ev["text"])
            elif "note" in ev:
                extra.append(f"Note: {ev['note']}")
            elif "sql" in ev:
                body = sqlmode.result_text(ev["columns"], ev["rows"], ev["more"]) if "rows" in ev else ev["error"]
                extra.append(f"SQL:\n{ev['sql']}\n\nResult {body}" if "rows" in ev else f"SQL:\n{ev['sql']}\n({body})")
            elif "sources" in ev:
                extra.append("Sources:\n" + "\n".join(f"[{h['n']}] {h['file']}{', ' + h['where'] if h['where'] else ''}"
                                                       for h in ev["sources"]))
        return "\n\n".join(["".join(text).strip()] + extra)
