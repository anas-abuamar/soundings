"""Turn files into text.

Each reader yields Piece objects: a short location label ("page 3", "rows 41-60"), the text, and whether the text
is already one search-sized chunk (table rows are; pages of prose still need splitting).
To support a new file type, write a reader and add it to READERS.
"""
import csv
import datetime as dt
import html.parser
import json
import re
import sqlite3
import zipfile
from dataclasses import dataclass
from pathlib import Path
from xml.etree import ElementTree as ET

CHUNK_CHARS = 1000      # about 250 tokens: small enough for a laptop model to read five of them quickly
TABLE_SAMPLE_ROWS = 30  # rows shown for a table too big to index row by row


@dataclass
class Piece:
    where: str
    text: str
    ready: bool = False  # True: already a chunk, do not split
    raw: bool = False    # True: code, kept exactly as written (indentation matters), not cleaned or split


class Notes(list):
    """Warnings about a file (scanned PDF, table too large ...), shown next to it in the app."""


# -- prose documents ------------------------------------------------------------------------------------------
def read_pdf(path, notes, **_):
    from pypdf import PdfReader

    reader = PdfReader(path)
    if reader.is_encrypted:
        reader.decrypt("")
    chars = 0
    for i, page in enumerate(reader.pages, 1):
        try:
            text = page.extract_text() or ""
        except Exception as e:  # one damaged page should not lose the whole file
            notes.append(f"page {i} could not be read ({e.__class__.__name__})")
            continue
        chars += len(text.strip())
        yield Piece(f"page {i}", text)
    if reader.pages and chars < 50 * len(reader.pages):
        notes.append("little or no text found: this may be a scanned PDF, which needs OCR first")


W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"


def _paragraphs(root, para_tag, text_tag, extra=()):
    for p in root.iter(para_tag):
        parts = []
        for node in p.iter():
            if node.tag == text_tag:
                parts.append(node.text or "")
            elif node.tag in extra:
                parts.append(extra[node.tag])
        yield "".join(parts)


def read_docx(path, notes, **_):
    with zipfile.ZipFile(path) as z:
        root = ET.fromstring(z.read("word/document.xml"))
    text = "\n\n".join(p for p in _paragraphs(root, W + "p", W + "t", {W + "tab": "\t", W + "br": "\n"}) if p.strip())
    yield Piece("", text)


def read_pptx(path, notes, **_):
    with zipfile.ZipFile(path) as z:
        slides = sorted((n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                        key=lambda n: int(re.search(r"\d+", n.rsplit("/", 1)[1]).group()))
        for n in slides:
            root = ET.fromstring(z.read(n))
            text = "\n".join(p for p in _paragraphs(root, A + "p", A + "t") if p.strip())
            yield Piece(f"slide {re.search(r'(\d+)', n.rsplit('/', 1)[1]).group(1)}", text)


class _HTMLText(html.parser.HTMLParser):
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section", "article", "table"}

    def __init__(self):
        super().__init__()
        self.parts, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript"):
            self.skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript"):
            self.skip = max(0, self.skip - 1)

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def read_html(path, notes, **_):
    p = _HTMLText()
    p.feed(Path(path).read_text(errors="replace"))
    yield Piece("", "".join(p.parts))


def read_text(path, notes, **_):
    yield Piece("", Path(path).read_text(errors="replace"))


# -- source code ----------------------------------------------------------------------------------------------
CODE_CHARS = 2400   # a code passage: one function or class, or about 60 lines; longer ones are cut into windows
CODE_WINDOW = 60    # lines per window when a file or a definition is too long for one passage
CODE_EXTENSIONS = (".py", ".r", ".jl", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".java", ".kt", ".scala", ".c",
                   ".h", ".cpp", ".cc", ".hpp", ".cs", ".go", ".rs", ".rb", ".php", ".swift", ".m", ".sh", ".bash",
                   ".zsh", ".ps1", ".sql", ".lua", ".pl", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".rmd", ".qmd",
                   ".css", ".scss", ".vue", ".svelte", ".dart", ".f90", ".mat")
# A line that starts a top-level definition in the common languages (Python is read with its own parser).
_DEF = re.compile(r"^(?:export\s+(?:default\s+)?)?(?:async\s+)?(?:function\b|class\b|interface\b|type\s+\w+\s*=|enum\b|"
                  r"def\b|fn\b|pub\s+(?:fn|struct|enum|trait)\b|func\b|impl\b|struct\b|module\b|"
                  r"(?:public|private|protected|static|internal)\b|CREATE\b|[A-Za-z_.][\w.]*\s*(?:<-|=)\s*function\b|"
                  r"(?:const|let|var)\s+\w+\s*=\s*(?:async\s*)?(?:function|\([^)]*\)\s*=>))", re.I)


def _windows(lines, first, label):
    """Pieces of at most CODE_WINDOW lines (CODE_CHARS characters), each labelled with its line numbers."""
    out, i = [], 0
    while i < len(lines):
        j, size = i, 0
        while j < len(lines) and j - i < CODE_WINDOW and (size + len(lines[j]) < CODE_CHARS or j == i):
            size += len(lines[j]) + 1
            j += 1
        text = "\n".join(lines[i:j]).strip("\n")
        if text.strip():
            here = label if not out else f"{label} (continued)" if label and label != "top of the file" else ""
            out.append(Piece(f"lines {first + i}-{first + j - 1}{': ' + here if here else ''}", text, raw=True))
        i = j
    return out


def _blocks(lines, starts):
    """Split lines into blocks at the given 0-based start lines; the lines before the first start are a block too."""
    edges = sorted(set([0] + [s for s in starts if 0 < s < len(lines)])) + [len(lines)]
    return [(a, b) for a, b in zip(edges, edges[1:]) if "".join(lines[a:b]).strip()]


def _python_starts(text):
    import ast
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return None
    starts = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            line = min([node.lineno] + [d.lineno for d in node.decorator_list]) - 1
            starts.append(line)
    return starts


def _label(first_line):
    s = first_line.strip()
    return s[:70] + ("..." if len(s) > 70 else "")


def read_code(path, notes, **_):
    """A source file as passages that keep its indentation: one per top-level function or class (with the comments
    just above it), the lines before the first one (imports, settings) as another, and long stretches cut into
    windows of about 60 lines. Each passage is labelled with its line numbers and the line that starts it."""
    text = Path(path).read_text(errors="replace").replace("\r\n", "\n").replace("\x00", "")
    lines = text.split("\n")
    if Path(path).suffix.lower() == ".py":
        starts = _python_starts(text)
        if starts is None:
            notes.append("it has a Python syntax error, so it was indexed in plain windows of lines")
            starts = []
    else:
        starts = [i for i, l in enumerate(lines) if _DEF.match(l)]
    # Comments right above a definition belong to it.
    starts = [next((k for k in range(s, -1, -1) if k == 0 or not re.match(r"\s*(#|//|--|/\*|\*|@)", lines[k - 1])), s)
              for s in starts]
    pieces = []
    for a, b in _blocks(lines, starts):
        block = lines[a:b]
        head = next((l for l in block if l.strip() and not re.match(r"\s*(#|//|--|/\*|\*|@)", l)), block[0])
        label = _label(head) if a in starts else ("top of the file" if a == 0 else "")
        if len("\n".join(block)) <= CODE_CHARS * 1.5 and len(block) <= CODE_WINDOW * 1.5:
            body = "\n".join(block).strip("\n")
            pieces.append(Piece(f"lines {a + 1}-{b}: {label}" if label else f"lines {a + 1}-{b}", body, raw=True))
        else:
            pieces.extend(_windows(block, a + 1, label))
    return pieces


def read_notebook(path, notes, **_):
    """A Jupyter notebook: each code cell, and each text cell, as a passage, kept as written."""
    nb = json.loads(Path(path).read_text(errors="replace"))
    for i, cell in enumerate(nb.get("cells", []), 1):
        src = cell.get("source", "")
        src = "".join(src) if isinstance(src, list) else str(src)
        if not src.strip():
            continue
        kind = "code" if cell.get("cell_type") == "code" else "text"
        if kind == "code" and len(src) > CODE_CHARS * 1.5:
            yield from _windows(src.split("\n"), 1, f"cell {i}")
        else:
            yield Piece(f"cell {i} ({kind})", src.strip("\n"), raw=kind == "code")


# -- tables ---------------------------------------------------------------------------------------------------
def _fmt(v):
    if v is None:
        return ""
    if isinstance(v, float):
        return f"{v:.6g}"
    if isinstance(v, (dt.date, dt.datetime)):
        return v.isoformat()
    if isinstance(v, (bytes, bytearray, memoryview)):
        return "<binary>"
    s = str(v).strip()
    return s if len(s) <= 400 else s[:400] + "..."


def table_pieces(title, columns, rows, n_rows, notes, max_rows):
    """Describe a table, then index its rows as "column: value" lines, about CHUNK_CHARS per chunk.

    Rows become searchable text, which suits lookups ("what was the 2016 value for X?"). A table over max_rows
    rows is described and sampled only: embedding millions of rows would take hours on a laptop, and sums or
    averages over a big table need SQL, not search."""
    columns = [str(c) for c in columns]
    head = f"Table {title} ({n_rows:,} rows). Columns: {', '.join(columns)}."
    lines, first, i = [], 1, 0
    full = n_rows <= max_rows
    sample = []
    for i, row in enumerate(rows, 1):
        line = "; ".join(f"{c}: {s}" for c, v in zip(columns, row) if (s := _fmt(v)))
        if not full:
            sample.append(line)
            if i >= TABLE_SAMPLE_ROWS:
                break
            continue
        wide = len(line) > CHUNK_CHARS * 1.5  # one row of long text, split below
        if lines and (wide or sum(map(len, lines)) + len(line) > CHUNK_CHARS):
            yield Piece(f"{title}, rows {first}-{i - 1}", f"Table {title}, rows {first}-{i - 1}:\n" + "\n".join(lines),
                        ready=True)
            lines, first = [], i
        if wide:
            for part in split(line.replace("; ", "\n"), CHUNK_CHARS, overlap=0):
                yield Piece(f"{title}, row {i}", f"Table {title}, row {i}:\n{part.replace(chr(10), '; ')}", ready=True)
            first = i + 1
            continue
        lines.append(line)
    if full:
        if lines:
            yield Piece(f"{title}, rows {first}-{i}", f"Table {title}, rows {first}-{i}:\n" + "\n".join(lines),
                        ready=True)
        yield Piece(f"{title}, description", head, ready=True)
    else:
        notes.append(f"table {title} has {n_rows:,} rows, over the {max_rows:,}-row limit: only its columns and "
                     f"first {len(sample)} rows were indexed")
        yield Piece(f"{title}, description", head + f"\nFirst {len(sample)} rows:\n" + "\n".join(sample)[:4000],
                    ready=True)


def _rows(cur):
    while batch := cur.fetchmany(2000):
        yield from batch


def _quote(name):
    """A SQL identifier: "name"."""
    return '"' + str(name).replace('"', '""') + '"'


def _string(value):
    """A SQL string literal: 'value'."""
    return "'" + str(value).replace("'", "''") + "'"


def _duck_tables(con, notes, max_rows, relations):
    con.execute("SET threads TO 1")  # rows in the same order on every build (see sql.profile)
    for title, rel in relations:
        n = con.execute(f"SELECT count(*) FROM {rel}").fetchone()[0]
        limit = "" if n <= max_rows else f" LIMIT {TABLE_SAMPLE_ROWS}"
        cur = con.execute(f"SELECT * FROM {rel}{limit}")
        yield from table_pieces(title, [d[0] for d in cur.description], _rows(cur), n, notes, max_rows)


def read_csv(path, notes, max_rows, **_):
    import duckdb

    con = duckdb.connect()
    try:
        pieces = list(_duck_tables(con, notes, max_rows, [(Path(path).stem, f"read_csv({_string(path)})")]))
    except duckdb.Error:  # an odd file: fall back to the plain csv module, every value as text
        with open(path, newline="", errors="replace") as f:
            sample = f.read(4096)
            f.seek(0)
            try:
                dialect = csv.Sniffer().sniff(sample)
            except csv.Error:
                dialect = csv.excel
            rows = list(csv.reader(f, dialect))
        pieces = list(table_pieces(Path(path).stem, rows[0], iter(rows[1:]), len(rows) - 1, notes, max_rows)) \
            if rows else []
    finally:
        con.close()
    yield from pieces


def read_parquet(path, notes, max_rows, **_):
    import duckdb

    con = duckdb.connect()
    try:
        yield from _duck_tables(con, notes, max_rows, [(Path(path).stem, f"read_parquet({_string(path)})")])
    finally:
        con.close()


def read_duckdb(path, notes, max_rows, **_):
    import duckdb

    con = duckdb.connect(str(path), read_only=True)
    try:
        names = con.execute("SELECT schema_name, table_name FROM duckdb_tables() WHERE NOT internal "
                            "UNION ALL SELECT schema_name, view_name FROM duckdb_views() WHERE NOT internal "
                            "ORDER BY 1, 2").fetchall()
        rels = [(t if s == "main" else f"{s}.{t}", f"{_quote(s)}.{_quote(t)}") for s, t in names]
        yield from _duck_tables(con, notes, max_rows, rels)
    finally:
        con.close()


def read_sqlite(path, notes, max_rows, **_):
    con = sqlite3.connect(f"file:{Path(path).resolve()}?mode=ro", uri=True)
    try:
        names = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'view') "
                                           "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        for name in names:
            n = con.execute(f"SELECT count(*) FROM {_quote(name)}").fetchone()[0]
            cur = con.execute(f"SELECT * FROM {_quote(name)}")
            yield from table_pieces(name, [d[0] for d in cur.description], _rows(cur), n, notes, max_rows)
    finally:
        con.close()


def read_xlsx(path, notes, max_rows, **_):
    from openpyxl import load_workbook

    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        for ws in wb.worksheets:
            rows = (r for r in ws.iter_rows(values_only=True) if any(v is not None for v in r))
            header = next(rows, None)
            if header is None:
                continue
            columns = [_fmt(h) or f"column {j + 1}" for j, h in enumerate(header)]
            n = max((ws.max_row or 1) - 1, 0)
            yield from table_pieces(f"{Path(path).stem} / {ws.title}", columns, rows, n, notes, max_rows)
    finally:
        wb.close()


def is_sqlite(path):
    with open(path, "rb") as f:
        return f.read(16) == b"SQLite format 3\x00"


READERS = {
    ".pdf": read_pdf, ".docx": read_docx, ".pptx": read_pptx, ".html": read_html, ".htm": read_html,
    ".txt": read_text, ".md": read_text, ".markdown": read_text, ".rst": read_text, ".tex": read_text,
    ".csv": read_csv, ".tsv": read_csv, ".parquet": read_parquet, ".xlsx": read_xlsx, ".xlsm": read_xlsx,
    ".duckdb": read_duckdb, ".sqlite": read_sqlite, ".sqlite3": read_sqlite, ".db": read_sqlite,
    ".ipynb": read_notebook, **{ext: read_code for ext in CODE_EXTENSIONS},
}
KINDS = {".pdf": "PDF", ".docx": "Word", ".pptx": "PowerPoint", ".html": "web page", ".htm": "web page",
         ".csv": "table", ".tsv": "table", ".parquet": "table", ".xlsx": "Excel", ".xlsm": "Excel",
         ".duckdb": "database", ".sqlite": "database", ".sqlite3": "database", ".db": "database",
         ".ipynb": "notebook", **{ext: "code" for ext in CODE_EXTENSIONS}}


def supported(path):
    p = Path(path)
    if p.name.startswith((".", "~$")):
        return False
    if p.suffix.lower() == ".db":
        try:
            return is_sqlite(p)
        except OSError:
            return False
    return p.suffix.lower() in READERS


def kind(path):
    return KINDS.get(Path(path).suffix.lower(), "text")


def read(path, max_rows):
    """(pieces, notes) for one file. pieces is a list; notes are warnings to show the user."""
    notes = Notes()
    pieces = list(READERS[Path(path).suffix.lower()](path, notes, max_rows=max_rows))
    return pieces, notes


# -- splitting prose into chunks ------------------------------------------------------------------------------
def clean(text):
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    text = re.sub(r"(\w)-\n(\w)", r"\1\2", text)          # words hyphenated across PDF lines
    text = re.sub(r"[ \t\f\v]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def split(text, size=CHUNK_CHARS, overlap=150):
    """Split prose into chunks of about `size` characters at paragraph, then sentence, boundaries. Each chunk
    after the first starts with the end of the one before it, so a fact cut in two still appears whole once."""
    text = clean(text)
    if len(text) <= size:
        return [text] if text else []
    units = []
    for para in re.split(r"\n\s*\n", text):
        if len(para) <= size:
            units.append(para)
            continue
        for sent in re.split(r"(?<=[.!?;:])\s+", para):
            units.extend(sent[i:i + size] for i in range(0, len(sent), size))
    chunks, cur = [], ""
    for u in units:
        if cur and len(cur) + len(u) + 1 > size:
            chunks.append(cur)
            tail = cur[-overlap:] if overlap > 0 else ""
            cur = tail[tail.find(" ") + 1:] if " " in tail else ""
        cur = f"{cur}\n{u}" if cur else u
    if cur.strip():
        chunks.append(cur)
    return chunks
