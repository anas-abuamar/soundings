"""SQL mode: answer questions about tables by having the model write one read-only DuckDB query.

Search finds passages, but it cannot add up a column, and a table of a million rows is never indexed row by row.
For "how much / how many / average / trend" questions the model is instead shown the few tables that best match
the question (their columns, types, ranges, two rows, and values that contain the question's words), writes one
SELECT, and both the query and its result are shown next to the answer, so every number can be checked.

Where tables come from:
- CSV, TSV and Parquet files are read in place.
- DuckDB files are attached read-only.
- SQLite and Excel tables are copied once, at index time, into the collection's tables.duckdb (DuckDB cannot read
  them offline without an extension download).

Safety: each question gets a throwaway in-memory DuckDB that holds only views of the chosen tables. Their files are
opened read-only, every other file is blocked, the settings are locked, only a single SELECT is accepted, and a
query is stopped after 60 seconds.
"""
import csv
import datetime as dt
import decimal
import hashlib
import math
import os
import re
import tempfile
import threading
from pathlib import Path

import duckdb

from . import readers
from .readers import _fmt, _quote as q, _string as lit

TABLE_SUFFIXES = {".csv", ".tsv", ".parquet", ".xlsx", ".xlsm", ".duckdb", ".sqlite", ".sqlite3", ".db"}
MAX_ROWS = 200           # rows of a result kept and shown
PROMPT_ROWS = 30         # rows of a result the model reads
TIMEOUT_S = 60
MAX_TABLES = 5
NUMERIC = re.compile(r"^(U?(TINY|SMALL|BIG|HUGE)?INT(EGER)?|FLOAT|DOUBLE|REAL|DECIMAL.*|DATE|TIMESTAMP.*|TIME)$")
CUES = re.compile(r"\b(how (many|much)|total|sum|average|mean|median|max(imum)?|min(imum)?|highest|lowest|largest|"
                  r"smallest|biggest|count|number of|per (year|month|county|port|species|state|town)|by (year|month|"
                  r"county|port|species|state|region|town)|trend|rank(ed)?|top \d+|percent(age)?|share of|growth|"
                  r"grew|fell|rose|change[ds]?|compare[ds]?|between \d{4} and \d{4}|from \d{4} to \d{4}|in \d{4}|"
                  r"since \d{4}|each year|annual(ly)?|most|least|fewest|(more|fewer|less|greater) than|"
                  r"(above|below|over|under) \d+|at (least|most)|which \d+|bottom \d+)\b", re.I)
QUERY_WORDS = set("""total average mean median many much number count highest lowest largest smallest biggest most
least each every show list give table tables data between from since during year years month months annual
annually trend change changes changed compare compared percent percentage share sum rank ranked""".split())

SQL_SYSTEM = """You write one DuckDB SQL query that answers the question from the tables below.
Rules:
- Reply with the query only, inside ```sql fences, with no explanation.
- One SELECT statement. Use only the tables and columns listed, spelled exactly as shown.
- Match text with ILIKE and % wildcards, for example name ILIKE '%lobster%', unless the exact value is listed.
- Return the columns needed to read the answer, such as year and value, ordered sensibly, at most 50 rows.
- If these tables cannot answer the question, reply NO_SQL."""

ANSWER_SYSTEM = """You answer the user's question from the result of a database query that was run for it.
- Use only the result. Copy numbers exactly, with the years and units shown in the column names or values.
- If the result does not answer the question, say so.
- Be brief: one to three sentences or a short list. Do not repeat the whole table."""


class SQLError(RuntimeError):
    """A query that could not run, with DuckDB's message (which often names the right column)."""


def is_table_file(path):
    return Path(path).suffix.lower() in TABLE_SUFFIXES


def ident(name):
    """A plain SQL name: the file or table name in lower case, with anything but letters, digits and underscores
    turned into underscores, so trends__landings.csv stays trends__landings."""
    s = re.sub(r"[^0-9a-zA-Z_]+", "_", str(name)).strip("_").lower() or "t"
    return f"t_{s}" if s[0].isdigit() else s


_KEYWORDS = None


def show_name(name):
    """A column name as the model should write it: bare if simple, double-quoted if it has spaces or capitals or
    is an SQL keyword such as group or order."""
    global _KEYWORDS
    if _KEYWORDS is None:
        _KEYWORDS = {k.lower() for (k,) in duckdb.sql(
            "SELECT keyword_name FROM duckdb_keywords() WHERE keyword_category != 'unreserved'").fetchall()}
    simple = re.fullmatch(r"[a-z_][a-z0-9_]*", name) and name not in _KEYWORDS
    return name if simple else q(name)


def unique(name, seen):
    out, i = name, 2
    while out in seen:
        out, i = f"{name}_{i}", i + 1
    seen.add(out)
    return out


def qualified(name):
    """schema.table, each part quoted, for SQL this module writes itself."""
    return ".".join(q(part) for part in name.split("."))


def cache_schema(key):
    return "k" + hashlib.sha1(key.encode()).hexdigest()[:12]


STRONG_CUES = re.compile(r"\b(how (many|much)|total|sum of|average|mean|median|count|number of|per (year|month)|"
                         r"by (year|month)|each year|annual(ly)?|trend|from (19|20)\d\d to (19|20)\d\d|between (19|20)\d\d "
                         r"and (19|20)\d\d|since (19|20)\d\d|top \d+|rank(ed)?)\b", re.I)


def strongly_numeric(question):
    """A question that only a calculation over a table can answer well, such as a total or a trend over years."""
    return bool(STRONG_CUES.search(question))


def looks_numeric(question):
    return bool(CUES.search(question))


def _numeric_type(t):
    return bool(NUMERIC.match(t.upper()))


# -- describing tables at index time --------------------------------------------------------------------------------
def profile(con, rel):
    """Columns, types, ranges, small sets of values and two sample rows of one table, for the model's prompt.
    One thread, so the sample rows (and the order of a view's rows) are the same every time the index is built:
    with several threads DuckDB returns LIMIT rows in no fixed order, and a different sample row can change the
    SQL a small model writes."""
    con.execute("SET threads TO 1")
    cols = [{"name": c[0], "type": c[1]} for c in con.execute(f"DESCRIBE SELECT * FROM {rel}").fetchall()]
    n = con.execute(f"SELECT count(*) FROM {rel}").fetchone()[0]
    shown = cols[:60]
    texts = [c for c in shown if c["type"] == "VARCHAR"]
    nums = [c for c in shown if _numeric_type(c["type"])]
    exprs = [f"approx_count_distinct({q(c['name'])})" for c in texts]
    exprs += [f"min({q(c['name'])}), max({q(c['name'])})" for c in nums]
    if exprs and n:
        row = con.execute(f"SELECT {', '.join(exprs)} FROM {rel}").fetchone()
        for i, c in enumerate(texts):
            c["distinct"] = row[i]
        for j, c in enumerate(nums):
            c["min"], c["max"] = _fmt(row[len(texts) + 2 * j]), _fmt(row[len(texts) + 2 * j + 1])
        for c in texts:
            if c["distinct"] and c["distinct"] <= 20:
                c["values"] = [str(v)[:60] for (v,) in con.execute(
                    f"SELECT DISTINCT {q(c['name'])} FROM {rel} WHERE {q(c['name'])} IS NOT NULL ORDER BY 1 LIMIT 20"
                ).fetchall()]
    sample = con.execute(f"SELECT * FROM {rel} LIMIT 2").fetchall()
    return {"rows": n, "info": {"columns": cols, "sample": [[_fmt(v)[:40] for v in r] for r in sample]}}


def _plain(v):
    if v is None:
        return ""
    if isinstance(v, (dt.date, dt.datetime, dt.time)):
        return v.isoformat()
    if isinstance(v, (bytes, bytearray, memoryview)):
        return ""
    return v


def _load(cache, schema, table, columns, rows):
    """Copy rows into the cache database through a temporary CSV, letting DuckDB work out the column types."""
    fd, tmp = tempfile.mkstemp(suffix=".csv")
    try:
        with os.fdopen(fd, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow([str(c) for c in columns])
            for r in rows:
                w.writerow([_plain(v) for v in r])
        target = f"{q(schema)}.{q(table)}"
        for options in ("header = true", "header = true, sample_size = -1", "header = true, all_varchar = true"):
            try:
                cache.execute(f"CREATE OR REPLACE TABLE {target} AS SELECT * FROM read_csv({lit(tmp)}, {options})")
                return
            except duckdb.Error:
                continue
        cols = ", ".join(f"{q(str(c))} VARCHAR" for c in columns)  # header only: an empty table
        cache.execute(f"CREATE OR REPLACE TABLE {target} ({cols})")
    finally:
        os.unlink(tmp)


def catalog_file(path, key, cache_path):
    """Describe every table in one file. Returns [{"title", "table", "kind", "ref", "rows", "info"}], where title
    matches the reader's table title (so search hits can be mapped to tables) and table is a plain name."""
    path, suffix = Path(path), Path(path).suffix.lower()
    out, seen = [], set()
    if suffix in (".csv", ".tsv", ".parquet"):
        fn = "read_parquet" if suffix == ".parquet" else "read_csv"
        con = duckdb.connect()
        try:
            out.append({"title": path.stem, "table": "", "kind": "parquet" if fn == "read_parquet" else "csv",
                        "ref": [], **profile(con, f"{fn}({lit(path)})")})
        finally:
            con.close()
    elif suffix == ".duckdb":
        con = duckdb.connect(str(path), read_only=True)
        try:
            names = con.execute("SELECT schema_name, table_name FROM duckdb_tables() WHERE NOT internal "
                                "UNION ALL SELECT schema_name, view_name FROM duckdb_views() WHERE NOT internal "
                                "ORDER BY 1, 2").fetchall()
            for s, t in names:
                title = t if s == "main" else f"{s}.{t}"
                out.append({"title": title, "table": unique(ident(title), seen), "kind": "duckdb", "ref": [s, t],
                            **profile(con, f"{q(s)}.{q(t)}")})
        finally:
            con.close()
    else:  # SQLite or Excel: copy into the cache
        schema = cache_schema(key)
        cache = duckdb.connect(str(cache_path))
        try:
            cache.execute(f"DROP SCHEMA IF EXISTS {q(schema)} CASCADE")
            cache.execute(f"CREATE SCHEMA {q(schema)}")
            for title, columns, rows in _source_tables(path):
                table = unique(ident(title.split(" / ", 1)[-1]), seen)
                _load(cache, schema, table, columns, rows)
                out.append({"title": title, "table": table, "kind": "cache", "ref": [schema, table],
                            **profile(cache, f"{q(schema)}.{q(table)}")})
        finally:
            cache.close()
    return out


def _source_tables(path):
    """(title, columns, rows) for each table of a SQLite file or sheet of an Excel workbook."""
    if Path(path).suffix.lower() in (".xlsx", ".xlsm"):
        from openpyxl import load_workbook

        wb = load_workbook(path, read_only=True, data_only=True)
        try:
            for ws in wb.worksheets:
                rows = (r for r in ws.iter_rows(values_only=True) if any(v is not None for v in r))
                header = next(rows, None)
                if header is not None:
                    columns = [_fmt(h) or f"column {j + 1}" for j, h in enumerate(header)]
                    yield f"{Path(path).stem} / {ws.title}", columns, rows
        finally:
            wb.close()
        return
    import sqlite3

    con = sqlite3.connect(f"file:{Path(path).resolve()}?mode=ro", uri=True)
    try:
        for (name,) in con.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'view') "
                                   "AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall():
            cur = con.execute(f"SELECT * FROM {q(name)}")
            yield name, [d[0] for d in cur.description], readers._rows(cur)
    finally:
        con.close()


def drop_unused_cache(cache_path, keep):
    """Remove cached copies of SQLite/Excel files that are no longer in the collection."""
    if not Path(cache_path).exists():
        return
    cache = duckdb.connect(str(cache_path))
    try:
        for (s,) in cache.execute("SELECT schema_name FROM duckdb_schemas() WHERE NOT internal").fetchall():
            if s.startswith("k") and len(s) == 13 and s not in keep:
                cache.execute(f"DROP SCHEMA {q(s)} CASCADE")
    finally:
        cache.close()


# -- answering ------------------------------------------------------------------------------------------------------
def open_tables(tables, cache_path=None):
    """A locked-down in-memory DuckDB with one view per table, named as the model sees it. SQLite and Excel tables
    are read from the cache file of their collection (t["cache"], or cache_path)."""
    con = duckdb.connect()
    allowed, attached = set(), {}
    try:
        for t in tables:
            schema, _, view = t["name"].rpartition(".")
            if schema:
                con.execute(f"CREATE SCHEMA IF NOT EXISTS {q(schema)}")
            target = f"{q(schema)}.{q(view)}" if schema else q(view)
            path = t["path"]
            if t["kind"] in ("csv", "parquet"):
                src = f"{'read_parquet' if t['kind'] == 'parquet' else 'read_csv'}({lit(path)})"
                allowed.add(path)
            else:
                file = path if t["kind"] == "duckdb" else str(t.get("cache") or cache_path)
                if file not in attached:
                    attached[file] = f"__src{len(attached)}"
                    con.execute(f"ATTACH {lit(file)} AS {attached[file]} (READ_ONLY)")
                    allowed.add(file)
                src = f"{attached[file]}.{q(t['ref'][0])}.{q(t['ref'][1])}"
            con.execute(f"CREATE OR REPLACE VIEW {target} AS SELECT * FROM {src}")
        if allowed:
            con.execute(f"SET allowed_paths = [{', '.join(lit(p) for p in sorted(allowed))}]")
        con.execute("SET enable_external_access = false")
        con.execute("SET lock_configuration = true")
    except duckdb.Error as e:
        con.close()
        raise SQLError(f"Could not open the tables: {str(e).splitlines()[0]}") from None
    return con


def run(con, sql, limit=MAX_ROWS, timeout=TIMEOUT_S):
    """(columns, rows, more) for one SELECT. Anything else is refused."""
    try:
        statements = con.extract_statements(sql)
    except duckdb.Error as e:
        raise SQLError(_short(e)) from None
    if len(statements) != 1 or statements[0].type != duckdb.StatementType.SELECT:
        raise SQLError("Only a single SELECT query is allowed.")
    timer = threading.Timer(timeout, con.interrupt)
    timer.start()
    try:
        cur = con.execute(sql)
        columns = [d[0] for d in cur.description]
        rows = cur.fetchmany(limit + 1)
    except duckdb.Error as e:
        if "interrupt" in str(e).lower():
            raise SQLError(f"The query took longer than {timeout} s and was stopped.") from None
        raise SQLError(_short(e)) from None
    finally:
        timer.cancel()
    return columns, rows[:limit], len(rows) > limit


def _short(e):
    return " ".join(str(e).split())[:500]


def cell(v):
    """A JSON-safe value for the app."""
    if v is None or isinstance(v, (bool, int)):
        return v
    if isinstance(v, float):
        return v if math.isfinite(v) else str(v)
    if isinstance(v, decimal.Decimal):
        return float(v)
    return _fmt(v)


STOPWORDS = set("""what when where which with from that this they their there these about into than then them were
have does will would could should your""".split())


def words_of(question):
    out = []
    for w in re.findall(r"[a-zA-Z]{4,}", question.lower()):
        if w in QUERY_WORDS or w in STOPWORDS:
            continue
        out.append(w[:-1] if w.endswith("s") and len(w) > 4 else w)
    return list(dict.fromkeys(out))[:5]



YEAR = re.compile(r"\b(1[89]\d\d|20\d\d)\b")


def _year_range(c):
    """(first, last) year of a year or date column, else None."""
    if not re.search(r"year|date|period|time", c["name"], re.I) and not c["type"].upper().startswith(("DATE", "TIMESTAMP")):
        return None
    lo, hi = str(c.get("min") or "")[:4], str(c.get("max") or "")[:4]
    return (int(lo), int(hi)) if lo.isdigit() and hi.isdigit() else None


def rank_tables(tables, hits, question):
    """Tables ordered by how well they fit the question, without reading any data: the question's words in table
    and column names and in short value lists, how high search ranked the table's passages, whether a year in the
    question falls inside a year column, and (for how-much questions) whether the table has numbers to add up."""
    words, years, numeric = words_of(question), [int(y) for y in YEAR.findall(question)], looks_numeric(question)
    by_title = {(t["path"], t["title"]): t for t in tables}
    first_hit = {}
    for rank, h in enumerate(hits):
        m = re.match(r"^(.*), (rows \d+-\d+|row \d+|description)$", h.get("where") or "")
        t = by_title.get((h.get("path", h["key"]), m.group(1))) if m else None
        if t:
            first_hit.setdefault(t["name"], rank)
    scores = {}
    for t in tables:
        cols = t["info"]["columns"]
        names = " ".join(c["name"].lower() for c in cols)
        values = " ".join(str(v).lower() for c in cols for v in c.get("values", []))
        sc = 2 * sum(w in names for w in words) + sum(w in t["name"].lower() for w in words)
        sc += sum(w in values for w in words)
        if t["name"] in first_hit:
            sc += 3 / (1 + first_hit[t["name"]])
        if years and any((r := _year_range(c)) and r[0] <= y <= r[1] for c in cols for y in years):
            sc += 1.5
        if numeric and any(_numeric_type(c["type"]) and not _year_range(c) for c in cols):
            sc += 0.5
        scores[t["name"]] = sc
    return sorted(tables, key=lambda t: scores[t["name"]], reverse=True), scores


def _key_like(name):
    return bool(re.search(r"(^|_)(id|code|key|fips|geoid)$", name, re.I))


def partners(table, pool):
    """Tables from the same file that share an id-like column with this one, such as series_id: likely joins."""
    keys = {c["name"] for c in table["info"]["columns"] if _key_like(c["name"])}
    return [o for o in pool if o is not table and o["path"] == table["path"]
            and keys & {c["name"] for c in o["info"]["columns"]}]


def value_matches(con, tables, question):
    """{table: {column: (number of question words matched, [values])}}: the values that contain the most of the
    question's words. This is how the model learns that "lobster value" is spelled 'E01/dmr/ME/lobster/value'."""
    words = words_of(question)
    out = {}
    if not words:
        return out
    for t in tables:
        for c in t["info"]["columns"][:60]:
            if c["type"] != "VARCHAR" or c.get("values"):
                continue
            col = q(c["name"])
            score = " + ".join(f"({col} ILIKE {lit('%' + w + '%')})::INT" for w in words)
            sql = (f"SELECT v, s FROM (SELECT DISTINCT {col} AS v, {score} AS s FROM {qualified(t['name'])}) "
                   f"WHERE s > 0 AND length(v) <= 80 ORDER BY s DESC, length(v), v LIMIT 3")
            try:
                found = run(con, sql, limit=3, timeout=10)[1]
            except SQLError:
                continue
            if found:
                out.setdefault(t["name"], {})[c["name"]] = (found[0][1], [str(v)[:60] for v, _ in found])
    return out


def choose(pool, scores, matches, question):
    """(detailed, brief): the two best tables plus their join partners get a full description; the others get
    one line each. Words matched in the data count more when few tables contain them."""
    words = words_of(question)
    holders = {w: [t["name"] for t in pool if any(w in str(v).lower() for _, vals in matches.get(t["name"], {}).values()
                                                   for v in vals)] for w in words}
    final = {}
    for t in pool:
        bonus = sum(2 / len(holders[w]) for w in words if t["name"] in holders[w])
        final[t["name"]] = scores[t["name"]] + bonus
    ranked = sorted(pool, key=lambda t: final[t["name"]], reverse=True)
    detailed = ranked[:1] + [t for t in ranked[1:2] if final[t["name"]] >= 0.5 * final[ranked[0]["name"]]]
    for t in list(detailed):
        for o in sorted(partners(t, pool), key=lambda o: final[o["name"]], reverse=True):
            if len(detailed) < MAX_TABLES - 1 and o not in detailed and final[o["name"]] > 0:
                detailed.append(o)
    return detailed, [t for t in ranked if t not in detailed]


def schema_prompt(detailed, brief, matches):
    parts = []
    for t in detailed:
        lines = [f"TABLE {t['name']}  ({t['rows']:,} rows)"]
        found = matches.get(t["name"], {})
        best = sorted(found, key=lambda c: found[c][0], reverse=True)[:4]
        for c in t["info"]["columns"][:60]:
            line = f"  {show_name(c['name'])} {c['type']}"
            if c.get("values") and max(len(str(v)) for v in c["values"]) <= 40:  # categories, not prose
                line += "  values: " + ", ".join(repr(str(v)) for v in c["values"][:12])
            elif c.get("min") not in (None, ""):
                line += f"  from {c['min']} to {c['max']}"
            if c["name"] in best:
                line += "  e.g. " + ", ".join(repr(v) for v in found[c["name"]][1])
            lines.append(line)
        if t["info"]["sample"]:
            lines.append("  first row: " + " | ".join(v[:30] for v in t["info"]["sample"][0]))
        parts.append("\n".join(lines))
    if brief:
        parts.append("Other tables (columns only):\n" + "\n".join(
            f"  {t['name']} ({t['rows']:,} rows): " + ", ".join(show_name(c["name"]) for c in t["info"]["columns"][:25])
            for t in brief))
    return "\n\n".join(parts)


def extract_sql(reply):
    """The query from a model reply, or None if the model said the tables cannot answer."""
    m = re.search(r"```(?:sql|duckdb)?\s*(.*?)```", reply, re.S | re.I)
    text = (m.group(1) if m else reply).strip()
    if "NO_SQL" in text and not re.search(r"(?i)\bselect\b", text):
        return None
    m = re.search(r"(?is)\b(with|select|from)\b.*", text)
    return m.group(0).strip().rstrip(";").strip() if m else None


def show_value(v):
    """A result value written out in full: 540,183,456.78 rather than 5.40183e+08."""
    if isinstance(v, decimal.Decimal):
        v = float(v)
    if isinstance(v, float) and math.isfinite(v):
        if abs(v) >= 1000:
            return f"{v:,.2f}".rstrip("0").rstrip(".")
        return f"{v:.6g}"
    return _fmt(v)


def result_text(columns, rows, more):
    shown = rows[:PROMPT_ROWS]
    lines = [" | ".join(columns)] + [" | ".join(show_value(v) for v in r) for r in shown]
    note = f"{len(rows)}{'+' if more else ''} rows" + (f", first {len(shown)} shown" if len(rows) > len(shown) else "")
    return f"({note})\n" + "\n".join(lines)
