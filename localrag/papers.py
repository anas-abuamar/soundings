"""Paper tools: summarize one document, or pull the same facts out of several into a table and compare them.

A laptop model cannot read a whole paper quickly, so each tool reads a chosen part of it: the opening passages (title,
abstract, introduction) plus, for each thing it looks for (aim, data, methods, findings, limitations), the passages of
that paper closest to it in meaning. The passages read are listed with the answer, numbered, so every statement can be
checked, and the answer says how much of the paper was read.

Each tool yields the same events as Workspace.ask, so the app streams and saves them like any answer.
"""
import json
import re

import numpy as np

from . import sql as sqlmode
from .collection import CollectionError
from .models import query_text

FIELDS = [("question", "Question or aim"), ("data", "Data and study area"), ("methods", "Methods"),
          ("findings", "Main findings"), ("limits", "Limitations")]
PROBES = {"question": "the aim, objective or research question of this study",
          "data": "the data sources, study area, sample and time period used",
          "methods": "the methods, models and statistical analysis used",
          "findings": "the main results and findings, with numbers",
          "limits": "limitations, uncertainty, caveats and future work"}
SUMMARY_CHARS = 8000   # about 2,000 tokens: a minute of reading for a laptop model
EXTRACT_CHARS = 5000

SUMMARY_SYSTEM = """You summarize one research document for a scientist, using only the numbered passages from it.
Write these parts, each starting on its own line with the bold label:
**In one sentence:** what the document is about.
**Question:** what it set out to answer.
**Data and methods:** what data and approach it used.
**Main findings:** 3 to 5 bullet points, copying numbers exactly with their units and years.
**Limitations:** what it says it could not do, or "Not stated in the passages read."
Cite the passage after each statement, like [2]. Never add facts that are not in the passages."""

EXTRACT_SYSTEM = """You read numbered passages from one research document and fill in a JSON object with these keys:
question (its aim or research question), data (data sources, study area and period), methods (approach and
analysis), findings (main results, with numbers copied exactly), limits (limitations it states).
Each value is at most 35 words and ends with the passage numbers it comes from, like [1][3].
Use "not stated" when the passages do not say. Use only the passages."""

COMPARE_SYSTEM = """You compare research documents for a scientist, using only the table of facts given, which was
extracted from each document. Write three short parts with bold labels: **Where they agree**, **Where they differ**
(in data, methods and results), and **Gaps** (what none of them covers). Name the documents when you refer to them.
Be brief and do not add facts that are not in the table."""

SCHEMA = {"type": "object", "properties": {k: {"type": "string"} for k, _ in FIELDS},
          "required": [k for k, _ in FIELDS]}


def documents(workspace):
    """The indexed documents (not data tables) that the tools can read: [{collection, key, name, kind, chunks}]."""
    out = []
    for c in workspace.collections:
        for f in c.status()["files"]:
            if f["state"] == "indexed" and f["chunks"] and not sqlmode.is_table_file(f["key"]):
                out.append({"collection": c.name, "key": f["key"], "name": f["name"], "kind": f["kind"],
                            "chunks": f["chunks"]})
    return out


def _find(workspace, collection, key):
    for c in workspace.collections:
        if c.name == collection:
            return c
    raise CollectionError(f"{collection} is not one of this chat's collections.")


def passages(c, key, probes, budget):
    """(chosen passages in reading order, number of passages in the file). The opening two, then for each probe in
    turn the closest passage not yet chosen, round after round, until the budget of characters is spent."""
    con = c.db()
    try:
        row = con.execute("SELECT id FROM files WHERE key = ?", (key,)).fetchone()
        if row is None:
            raise CollectionError(f"{key} is not indexed in {c.name}.")
        rows = con.execute("SELECT id, title, location, text, vec FROM chunks WHERE file_id = ? ORDER BY id",
                           (row["id"],)).fetchall()
    finally:
        con.close()
    if not rows:
        raise CollectionError(f"No text was found in {key}.")
    total = sum(len(r["text"]) for r in rows)
    if total <= budget:
        return [dict(r) for r in rows], len(rows)
    m = np.vstack([np.frombuffer(r["vec"], np.float32) for r in rows])
    m = m / np.maximum(np.linalg.norm(m, axis=1, keepdims=True), 1e-12)
    model = c.settings["embed_model"]
    q = np.asarray(c.models().embed(model, [query_text(model, p) for p in probes]), np.float32)
    q = q / np.maximum(np.linalg.norm(q, axis=1, keepdims=True), 1e-12)
    order = [list(np.argsort(-(m @ v))) for v in q]
    chosen, used = [0, 1][:len(rows)], sum(len(rows[j]["text"]) for j in [0, 1][:len(rows)])
    for _ in range(len(rows)):
        grew = False
        for ranking in order:
            j = next((j for j in ranking if j not in chosen), None)
            if j is not None and used + len(rows[j]["text"]) <= budget:
                chosen.append(j)
                used += len(rows[j]["text"])
                grew = True
        if not grew:
            break
    return [dict(rows[j]) for j in sorted(chosen)], len(rows)


def _numbered(found, start=1):
    return "\n\n".join(f"[{n}] {p['location'] or 'passage'}\n{p['text']}" for n, p in enumerate(found, start))


def _sources(c, key, found, start=1):
    return [{"n": n, "file": p["title"], "key": key, "path": str(c._file(key)), "collection": c.name,
             "where": p["location"], "text": p["text"]} for n, p in enumerate(found, start)]


def _coverage(found, total):
    return f"Read {len(found)} of {total} passages: the opening and the ones about its aim, data, methods, " \
           f"findings and limitations." if len(found) < total else f"Read all {total} passages."


def summarize(workspace, doc, chat):
    """Events for a structured summary of one document."""
    c = _find(workspace, doc["collection"], doc["key"])
    yield {"route": "tool", "tool": "summarize"}
    yield {"stage": "Choosing passages to read"}
    found, total = passages(c, doc["key"], list(PROBES.values()), SUMMARY_CHARS)
    yield {"sources": _sources(c, doc["key"], found)}
    yield {"note": _coverage(found, total)}
    yield {"stage": f"Reading {len(found)} passages"}
    messages = [{"role": "system", "content": SUMMARY_SYSTEM},
                {"role": "user", "content": f"Document: {found[0]['title']}\n\n{_numbered(found)}"}]
    for piece in workspace.models().chat(chat, messages):
        yield {"text": piece}


def _parse(reply):
    try:
        data = json.loads(reply)
    except ValueError:
        m = re.search(r"\{.*\}", reply, re.S)
        try:
            data = json.loads(m.group(0)) if m else {}
        except ValueError:
            data = {}
    return {k: " ".join(str(data.get(k) or "not stated").split()) for k, _ in FIELDS}


def _shift(text, offset):
    """Passage numbers [k] of one document renumbered to its place in the combined list."""
    return re.sub(r"\[(\d+)\]", lambda m: f"[{int(m.group(1)) + offset}]", text)


def _cell(text):
    return text.replace("|", "/").replace("\n", " ")


def extract(workspace, docs, chat, then_compare=False):
    """Events for a table with one row per document and one column per field, then (for compare) the comparison."""
    if not docs:
        raise CollectionError("Choose at least one document.")
    yield {"route": "tool", "tool": "compare" if then_compare else "extract"}
    rows, sources, notes = [], [], []
    for i, doc in enumerate(docs, 1):
        c = _find(workspace, doc["collection"], doc["key"])
        yield {"stage": f"Document {i} of {len(docs)}: choosing passages"}
        found, total = passages(c, doc["key"], list(PROBES.values()), EXTRACT_CHARS)
        offset = len(sources)
        sources += _sources(c, doc["key"], found, offset + 1)
        yield {"sources": sources}
        notes.append(f"{found[0]['title']}: {len(found)} of {total} passages")
        yield {"stage": f"Document {i} of {len(docs)}: reading {len(found)} passages"}
        messages = [{"role": "system", "content": EXTRACT_SYSTEM},
                    {"role": "user", "content": f"Document: {found[0]['title']}\n\n{_numbered(found)}"}]
        reply = "".join(workspace.models().chat(chat, messages, temperature=0, json_schema=SCHEMA))
        rows.append((found[0]["title"], {k: _shift(v, offset) for k, v in _parse(reply).items()}))
    yield {"note": "Read " + "; ".join(notes) + "."}
    head = "| Document | " + " | ".join(label for _, label in FIELDS) + " |"
    table = "\n".join([head, "|" + " --- |" * (len(FIELDS) + 1)] +
                      [f"| {_cell(name)} | " + " | ".join(_cell(r[k]) for k, _ in FIELDS) + " |" for name, r in rows])
    yield {"text": table + "\n"}
    if not then_compare or len(rows) < 2:
        return
    yield {"stage": "Comparing the documents"}
    facts = "\n\n".join(f"{name}\n" + "\n".join(f"- {label}: {re.sub(r'\[\d+\]', '', r[k]).strip()}"
                                                 for k, label in FIELDS) for name, r in rows)
    messages = [{"role": "system", "content": COMPARE_SYSTEM}, {"role": "user", "content": facts}]
    yield {"text": "\n"}
    for piece in workspace.models().chat(chat, messages):
        yield {"text": piece}


def run(workspace, tool, docs, chat):
    """Events for one tool: summarize (one document), extract or compare (one or more)."""
    if tool == "summarize":
        if len(docs) != 1:
            raise CollectionError("Choose one document to summarize.")
        return summarize(workspace, docs[0], chat)
    if tool in ("extract", "compare"):
        if tool == "compare" and len(docs) < 2:
            raise CollectionError("Choose at least two documents to compare.")
        return extract(workspace, docs, chat, then_compare=tool == "compare")
    raise CollectionError(f"Unknown tool: {tool}")


def request_text(tool, docs):
    """What the chat shows as the user's message for a tool run."""
    names = ", ".join(d.get("name") or d["key"].rsplit("/", 1)[-1] for d in docs)
    return {"summarize": f"Summarize {names}", "extract": f"Make a table of aims, data, methods and findings: {names}",
            "compare": f"Compare {names}"}[tool]
