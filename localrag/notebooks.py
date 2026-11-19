"""Notebooks: answers worth keeping (with their sources, SQL and charts) and your own notes, in order, exportable
as Markdown or Word. They live in collections/notebooks.sqlite, next to the chats, because they quote your files.

A note is either an answer saved from a chat (kind "answer": the question, the answer and everything it rests on,
copied, so the note stays as it was even if the chat is deleted) or text you write (kind "text").
"""
import base64
import datetime as dt
import json
import re
import secrets
import sqlite3
from pathlib import Path

from . import collection as coll
from . import sql as sqlmode
from .docx import Docx

EXPORT_ROWS = 50
WORDMARK = Path(__file__).with_name("web") / "brand" / "wordmark.png"  # Bigelow Laboratory, at the top of Word exports


def _now():
    return dt.datetime.now().isoformat(timespec="seconds")


class NotebookStore:
    def __init__(self, path=None):
        self.path = Path(path) if path else coll.HOME / "notebooks.sqlite"

    def db(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(self.path, timeout=30)
        con.row_factory = sqlite3.Row
        con.executescript("""
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS notebooks(id TEXT PRIMARY KEY, title TEXT NOT NULL, created TEXT, updated TEXT);
            CREATE TABLE IF NOT EXISTS notes(
                id INTEGER PRIMARY KEY, notebook_id TEXT NOT NULL, position REAL NOT NULL, kind TEXT NOT NULL,
                title TEXT DEFAULT '', content TEXT DEFAULT '', meta TEXT DEFAULT '{}', created TEXT, updated TEXT);
            CREATE INDEX IF NOT EXISTS notes_book ON notes(notebook_id, position);
        """)
        return con

    def _run(self, fn):
        con = self.db()
        try:
            with con:
                return fn(con)
        finally:
            con.close()

    def _touch(self, con, notebook_id):
        con.execute("UPDATE notebooks SET updated = ? WHERE id = ?", (_now(), notebook_id))

    # -- notebooks --------------------------------------------------------------------------------------------
    def create(self, title):
        title = " ".join(str(title or "").split())[:120] or "Untitled notebook"
        nb = secrets.token_hex(6)
        self._run(lambda con: con.execute("INSERT INTO notebooks VALUES (?, ?, ?, ?)", (nb, title, _now(), _now())))
        return nb

    def list(self):
        return self._run(lambda con: [dict(r) for r in con.execute(
            "SELECT b.id, b.title, b.updated, count(n.id) AS notes FROM notebooks b LEFT JOIN notes n "
            "ON n.notebook_id = b.id GROUP BY b.id ORDER BY b.updated DESC")])

    def get(self, notebook_id):
        def read(con):
            nb = con.execute("SELECT * FROM notebooks WHERE id = ?", (notebook_id,)).fetchone()
            if nb is None:
                raise coll.CollectionError("That notebook no longer exists.")
            notes = [{**dict(r), "meta": json.loads(r["meta"])} for r in con.execute(
                "SELECT * FROM notes WHERE notebook_id = ? ORDER BY position, id", (notebook_id,))]
            return {**dict(nb), "notes": notes}
        return self._run(read)

    def rename(self, notebook_id, title):
        title = " ".join(str(title or "").split())[:120]
        if title:
            self._run(lambda con: con.execute("UPDATE notebooks SET title = ?, updated = ? WHERE id = ?",
                                              (title, _now(), notebook_id)))

    def delete(self, notebook_id):
        def drop(con):
            con.execute("DELETE FROM notes WHERE notebook_id = ?", (notebook_id,))
            con.execute("DELETE FROM notebooks WHERE id = ?", (notebook_id,))
        self._run(drop)

    # -- notes ------------------------------------------------------------------------------------------------
    def add(self, notebook_id, kind, title="", content="", meta=None):
        if kind not in ("answer", "text"):
            raise coll.CollectionError("A note is an answer or text.")

        def insert(con):
            if con.execute("SELECT 1 FROM notebooks WHERE id = ?", (notebook_id,)).fetchone() is None:
                raise coll.CollectionError("That notebook no longer exists.")
            pos = con.execute("SELECT coalesce(max(position), 0) + 1 FROM notes WHERE notebook_id = ?",
                              (notebook_id,)).fetchone()[0]
            cur = con.execute("INSERT INTO notes(notebook_id, position, kind, title, content, meta, created, updated) "
                              "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (notebook_id, pos, kind, str(title)[:300],
                                                                  str(content), json.dumps(meta or {}), _now(), _now()))
            self._touch(con, notebook_id)
            return cur.lastrowid
        return self._run(insert)

    def _note(self, con, note_id):
        row = con.execute("SELECT * FROM notes WHERE id = ?", (note_id,)).fetchone()
        if row is None:
            raise coll.CollectionError("That note no longer exists.")
        return row

    def edit(self, note_id, title=None, content=None):
        def change(con):
            row = self._note(con, note_id)
            con.execute("UPDATE notes SET title = ?, content = ?, updated = ? WHERE id = ?",
                        (row["title"] if title is None else str(title)[:300],
                         row["content"] if content is None else str(content), _now(), note_id))
            self._touch(con, row["notebook_id"])
        self._run(change)

    def move(self, note_id, step):
        """Swap a note with its neighbour above (step -1) or below (+1)."""
        def swap(con):
            row = self._note(con, note_id)
            ids = [r[0] for r in con.execute("SELECT id FROM notes WHERE notebook_id = ? ORDER BY position, id",
                                             (row["notebook_id"],))]
            i = ids.index(note_id)
            j = i + (1 if step > 0 else -1)
            if 0 <= j < len(ids):
                ids[i], ids[j] = ids[j], ids[i]
                con.executemany("UPDATE notes SET position = ? WHERE id = ?", [(k + 1, n) for k, n in enumerate(ids)])
                self._touch(con, row["notebook_id"])
        self._run(swap)

    def remove(self, note_id):
        def drop(con):
            row = self._note(con, note_id)
            con.execute("DELETE FROM notes WHERE id = ?", (note_id,))
            self._touch(con, row["notebook_id"])
        self._run(drop)

    # -- export -----------------------------------------------------------------------------------------------
    def export(self, notebook_id, fmt, images=None):
        """(filename, content type, bytes). images: {note id: PNG bytes} of the charts drawn by the app."""
        nb = self.get(notebook_id)
        images = images or {}
        base = re.sub(r"[^\w .()-]+", "", nb["title"]).strip() or "notebook"
        if fmt == "md":
            return f"{base}.md", "text/markdown; charset=utf-8", to_markdown(nb, images).encode()
        if fmt == "docx":
            return (f"{base}.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                    to_docx(nb, images))
        raise coll.CollectionError("Export as md or docx.")


def decode_images(images):
    """{note id: PNG bytes} from the app's {note id: "data:image/png;base64,..."}."""
    out = {}
    for k, v in (images or {}).items():
        m = re.match(r"^data:image/png;base64,(.+)$", str(v))
        if m:
            out[int(k)] = base64.b64decode(m.group(1))
    return out


def _heading(note):
    return note["title"] or note["meta"].get("question") or ("Answer" if note["kind"] == "answer" else "Note")


ASSISTANT = "Blue Economy Assistant"


def _date(iso):
    d = dt.date.fromisoformat(iso[:10])
    return f"{d.day} {d:%B %Y}"


def _about(note):
    """One line on where an answer came from: its collections, how it was answered and when."""
    m = note["meta"]
    bits = []
    if m.get("collections"):
        bits.append(", ".join(m["collections"]))
    if m.get("route") == "tables":
        bits.append("SQL query")
    elif m.get("route") == "tool":
        bits.append("paper tool")
    elif m.get("route") == "connect":
        bits.append("two series lined up by year")
    if m.get("created"):
        bits.append(_date(m["created"]))
    return " · ".join(bits)


def _result_rows(sql):
    """(rows written out, indexes of number columns, whether rows were left out) for a saved query result."""
    raw = sql["rows"][:EXPORT_ROWS]
    rows = [[None if v is None else v if isinstance(v, str) else sqlmode.show_value(v) for v in r] for r in raw]
    numeric = [k for k in range(len(sql["columns"]))
               if any(r[k] is not None for r in raw) and all(r[k] is None or isinstance(r[k], (int, float)) for r in raw)]
    return rows, numeric, len(sql["rows"]) > EXPORT_ROWS or bool(sql.get("more"))


def _signed(r):
    return "–" if r is None else f"{r:+.2f}".replace("-", "−")


def _connect(c):
    """(series lines, figure rows, data rows) for a Connect answer."""
    f = c["figures"]
    def about(x):
        span = f"{x['first']}–{x['last']}" if x.get("first") is not None else ""
        bits = [x["place"], x["unit"], span, (x["dataset"] + " " + x["dataset_title"]).strip(), x["domain"], x["how"]]
        return ", ".join(v for v in bits if v)
    series = [f"{tag}: {x['label']} ({about(x)})" for tag, x in (("A", c["a"]), ("B", c["b"]))]
    lag = f.get("lag")
    figures = [["Years in common", f"{f['first']}–{f['last']} ({f['n']} years)"],
               ["Yearly values, r", _signed(f.get("r"))],
               ["Year-to-year changes, r", _signed(f.get("r_changes"))],
               ["Delay", "none" if not lag else f"{abs(lag['years'])} years, r {_signed(lag['r'])} "
                                                f"({(c['b'] if lag['years'] > 0 else c['a'])['label']} after "
                                                f"{(c['a'] if lag['years'] > 0 else c['b'])['label']})"]]
    a, b = dict(map(tuple, c["a"]["points"])), dict(map(tuple, c["b"]["points"]))
    data = [[str(y), sqlmode.show_value(a[y]), sqlmode.show_value(b[y])] for y in sorted(set(a) & set(b))]
    return series, figures, data


def _source_line(s):
    where = f", {s['where']}" if s.get("where") else ""
    coll_name = f" ({s['collection']})" if s.get("collection") else ""
    return f"[{s['n']}] {s['file']}{where}{coll_name}"


def _prepared():
    return f"Prepared with the {ASSISTANT}, Bigelow Laboratory for Ocean Sciences, {_date(dt.date.today().isoformat())}. " \
           "Each answer lists the sources it draws on."


def to_markdown(nb, images):
    out = [f"# {nb['title']}", "", f"_{_prepared()}_", ""]
    for note in nb["notes"]:
        m = note["meta"]
        out += [f"## {_heading(note)}", ""]
        if note["kind"] == "answer" and _about(note):
            out += [f"_{_about(note)}_", ""]
        if m.get("searched"):
            out += [f"_Searched for: {m['searched']}_", ""]
        out += [note["content"].strip(), ""]
        if m.get("sql", {}).get("columns"):
            sql = m["sql"]
            rows, _, more = _result_rows(sql)
            out += ["```sql", sql["sql"], "```", "",
                    "| " + " | ".join(sql["columns"]) + " |", "|" + " --- |" * len(sql["columns"])]
            out += ["| " + " | ".join("" if v is None else str(v).replace("|", "/") for v in r) + " |" for r in rows]
            out += [f"_First {EXPORT_ROWS} rows of the result._" if more else "", ""]
        if note["id"] in images:
            b64 = base64.b64encode(images[note["id"]]).decode()
            out += [f"![Chart](data:image/png;base64,{b64})", ""]
        if m.get("connect"):
            c = m["connect"]
            series, figures, data = _connect(c)
            out += ["**Series compared**", ""] + [f"- {x}" for x in series] + [""]
            out += ["| Figure | Value |", "| --- | --- |"] + [f"| {k} | {v} |" for k, v in figures] + [""]
            if c.get("summary"):
                out += [f"- {t}" for t in c["summary"]] + [""]
            if c.get("cautions"):
                out += ["**Cautions**", ""] + [f"- {t}" for t in c["cautions"]] + [""]
            out += [f"| Year | {c['a']['label']} | {c['b']['label']} |", "| --- | ---: | ---: |"]
            out += [f"| {' | '.join(r)} |" for r in data] + [""]
        if m.get("sources"):
            out += ["**Sources**", ""] + [f"- {_source_line(s)}" for s in m["sources"]] + [""]
    return "\n".join(out).rstrip() + "\n"


def to_docx(nb, images):
    doc = Docx()
    if WORDMARK.exists():
        doc.image(WORDMARK.read_bytes(), max_width_px=250, align="left", space_after=280)
    doc.title(nb["title"])
    doc.note(_prepared())
    for note in nb["notes"]:
        m = note["meta"]
        doc.heading(_heading(note), 1)
        if note["kind"] == "answer" and _about(note):
            doc.note(_about(note))
        if m.get("searched"):
            doc.note(f"Searched for: {m['searched']}")
        doc.markdown(note["content"], base_level=2)
        if note["id"] in images:
            doc.image(images[note["id"]], "The two series by year; shaded: the years both have values"
                      if m.get("connect") else "Chart of the query result")
        if m.get("connect"):
            c = m["connect"]
            series, figures, data = _connect(c)
            doc.heading("Series compared", 3)
            for x in series:
                doc.list_item(x)
            doc.table([["Figure", "Value"]] + figures)
            for t in c.get("summary") or []:
                doc.note(t)
            if c.get("cautions"):
                doc.heading("Cautions", 3)
                for t in c["cautions"]:
                    doc.list_item(t)
            doc.heading("Values by year", 3)
            doc.table([["Year", c["a"]["label"], c["b"]["label"]]] + data, numeric=[1, 2])
        if m.get("sql", {}).get("columns"):
            sql = m["sql"]
            rows, numeric, more = _result_rows(sql)
            doc.heading("SQL query and result", 3)
            doc.code(sql["sql"])
            doc.table([sql["columns"]] + [["" if v is None else str(v) for v in r] for r in rows], numeric=numeric)
            if more:
                doc.note(f"First {EXPORT_ROWS} rows of the result.")
        if m.get("sources"):
            doc.heading("Sources", 3)
            for s in m["sources"]:
                doc.list_item(_source_line(s))
    return doc.save()
