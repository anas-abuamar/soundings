"""Offline tests: a fake model server stands in for Ollama, so these run anywhere in a few seconds.
Run: uv run pytest -q"""
import hashlib
import json
import sqlite3
import threading
import urllib.error
import urllib.request
import zipfile

import duckdb
import numpy as np
import pytest
from openpyxl import Workbook

from localrag import collection as coll_mod
from localrag import readers
from localrag import sql as sqlmode
from localrag.collection import Collection, CollectionError
from localrag.models import Models

REAL_CHAT = Models.chat  # before any test replaces it with a fake local model


def fake_embed(self, model, texts):
    """Bag of words hashed into 256 numbers: texts sharing words point the same way."""
    out = []
    for t in texts:
        v = np.zeros(256)
        for w in t.lower().replace("|", " ").split():
            v[int(hashlib.md5(w.strip(".,;:()").encode()).hexdigest(), 16) % 256] += 1
        out.append(list(v))
    return out


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(coll_mod, "HOME", tmp_path / "collections")
    monkeypatch.setattr(Models, "embed", fake_embed)
    monkeypatch.setattr(Models, "installed", lambda self: ["embeddinggemma:latest", "gemma4:e2b"])
    monkeypatch.setattr(Models, "chat", lambda self, model, messages, **kw: iter(["Answer from ", model, " [1]."]))
    return tmp_path


def make_pdf(path, pages):
    """A minimal valid PDF with one line of text per page."""
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", None, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for text in pages:
        stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
        objs.append(f"<< /Length {len(stream)} >>\nstream\n{stream.decode()}\nendstream")
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {len(objs)} 0 R "
                    f"/Resources << /Font << /F1 3 0 R >> >> >>")
        kids.append(f"{len(objs)} 0 R")
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out, offsets = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    path.write_bytes(out)


def make_docx(path, paragraphs):
    w = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
    body = "".join(f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("word/document.xml", f'<w:document xmlns:w="{w}"><w:body>{body}</w:body></w:document>')


def make_pptx(path, slides):
    a = "http://schemas.openxmlformats.org/drawingml/2006/main"
    with zipfile.ZipFile(path, "w") as z:
        for i, text in enumerate(slides, 1):
            z.writestr(f"ppt/slides/slide{i}.xml", f'<p:sld xmlns:p="x" xmlns:a="{a}"><a:p><a:r><a:t>{text}</a:t>'
                                                   f'</a:r></a:p></p:sld>')


# -- readers ----------------------------------------------------------------------------------------------------
def test_split_keeps_everything_and_respects_size():
    text = " ".join(f"Sentence number {i} is about lobsters in the Gulf of Maine." for i in range(200))
    chunks = readers.split(text, size=500, overlap=80)
    assert len(chunks) > 5 and all(len(c) <= 600 for c in chunks)
    assert "Sentence number 199" in chunks[-1] and "Sentence number 0 " in chunks[0]


def test_split_joins_pdf_hyphenation():
    assert readers.split("lob-\nster landings") == ["lobster landings"]


def test_document_readers(tmp_path):
    make_pdf(tmp_path / "a.pdf", ["Landings rose in 2016", "Warming continued"])
    make_docx(tmp_path / "b.docx", ["Gilded trap paper", "Second paragraph"])
    make_pptx(tmp_path / "c.pptx", ["Slide one text", "Slide two text"])
    (tmp_path / "d.html").write_text("<html><script>var x=1</script><p>Bait costs</p><p>Fuel costs</p></html>")
    pdf, notes = readers.read(tmp_path / "a.pdf", 100)
    assert [p.where for p in pdf] == ["page 1", "page 2"] and "2016" in pdf[0].text
    assert notes  # so little text per page looks like a scan, and the user is told
    assert "Second paragraph" in readers.read(tmp_path / "b.docx", 100)[0][0].text
    assert [p.where for p in readers.read(tmp_path / "c.pptx", 100)[0]] == ["slide 1", "slide 2"]
    html = readers.read(tmp_path / "d.html", 100)[0][0].text
    assert "Bait costs" in html and "var x" not in html


def test_table_readers(tmp_path):
    (tmp_path / "t.csv").write_text("year,landings_mlbs\n2015,122.7\n2016,132.6\n")
    wb = Workbook()
    wb.active.append(["port", "boats"])
    wb.active.append(["Stonington", 300])
    wb.save(tmp_path / "t.xlsx")
    con = sqlite3.connect(tmp_path / "t.db")
    con.execute("CREATE TABLE prices(year INT, usd REAL)")
    con.execute("INSERT INTO prices VALUES (2020, 3.45)")
    con.commit()
    con.close()
    dcon = duckdb.connect(str(tmp_path / "t.duckdb"))
    dcon.execute("CREATE TABLE sst AS SELECT 2020 AS year, 12.1 AS deg_c")
    dcon.execute(f"COPY sst TO '{tmp_path / 't.parquet'}' (FORMAT parquet)")
    dcon.close()
    csv = readers.read(tmp_path / "t.csv", 100)[0]
    assert any("year: 2016; landings_mlbs: 132.6" in p.text for p in csv) and all(p.ready for p in csv)
    assert "Stonington" in " ".join(p.text for p in readers.read(tmp_path / "t.xlsx", 100)[0])
    assert readers.supported(tmp_path / "t.db")
    assert "usd: 3.45" in " ".join(p.text for p in readers.read(tmp_path / "t.db", 100)[0])
    assert "deg_c: 12.1" in " ".join(p.text for p in readers.read(tmp_path / "t.duckdb", 100)[0])
    assert "deg_c: 12.1" in " ".join(p.text for p in readers.read(tmp_path / "t.parquet", 100)[0])


def test_big_table_is_sampled_not_embedded(tmp_path):
    (tmp_path / "big.csv").write_text("i,v\n" + "\n".join(f"{i},{i * 2}" for i in range(500)))
    pieces, notes = readers.read(tmp_path / "big.csv", max_rows=100)
    assert len(pieces) == 1 and "500 rows" in pieces[0].text and "first 30 rows" in notes[0]


def test_not_a_sqlite_db_is_skipped(tmp_path):
    (tmp_path / "x.db").write_bytes(b"not sqlite")
    assert not readers.supported(tmp_path / "x.db")


# -- collections ------------------------------------------------------------------------------------------------
def test_update_search_ask_and_incremental(home, tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    make_pdf(docs / "paper.pdf", ["Lobster landings peaked in 2016 at 132 million pounds"])
    (docs / "notes.md").write_text("Herring bait prices doubled after the quota cut.")
    (docs / "skip.xyz").write_text("unsupported")
    c = Collection.create("Lab papers")
    c.link(docs)
    assert c.status()["pending"] == 2
    r = c.update()
    assert (r["added"], r["chunks"]) == (2, 2)
    hits = c.search("herring bait prices")
    assert hits[0]["file"] == "notes.md"
    events = list(c.ask("When did lobster landings peak?"))
    sources = next(e["sources"] for e in events if "sources" in e)
    assert sources[0]["where"] == "page 1"
    assert "".join(e.get("text", "") for e in events) == "Answer from gemma4:e2b [1]."
    # nothing changed: nothing re-read
    assert c.update()["unchanged"] == 2
    # a changed file is re-indexed, a deleted one is dropped
    (docs / "notes.md").write_text("Herring bait prices tripled.")
    (docs / "paper.pdf").unlink()
    r = c.update()
    assert (r["updated"], r["removed"]) == (1, 1)
    assert [f["state"] for f in c.status()["files"]] == ["indexed"]


def test_added_files_and_bad_inputs(home, tmp_path):
    import io

    c = Collection.create("drop")
    data = b"Eelgrass beds shrank in Casco Bay."
    assert c.add_file("../../evil/notes.txt", io.BytesIO(data), len(data)) == "notes.txt"
    assert (c.files_dir / "notes.txt").read_bytes() == data
    with pytest.raises(CollectionError):
        c.add_file("tool.exe", io.BytesIO(b"x"), 1)
    with pytest.raises(CollectionError):
        c.link(tmp_path / "does-not-exist")
    with pytest.raises(CollectionError):
        c.link(coll_mod.HOME)
    with pytest.raises(CollectionError):
        Collection.create("../escape")
    c.update()
    assert c.search("eelgrass")[0]["key"] == "files/notes.txt"
    c.remove_file("files/notes.txt")
    assert c.search("eelgrass") == []


def test_changing_embed_model_rebuilds(home, monkeypatch):
    import io

    c = Collection.create("m")
    c.add_file("a.txt", io.BytesIO(b"alpha beta"), 10)
    c.update()
    c.set(embed_model="nomic-embed-text")
    monkeypatch.setattr(Models, "installed", lambda self: ["nomic-embed-text:latest"])
    assert c.update()["added"] == 1


# -- the web server ---------------------------------------------------------------------------------------------
def test_server_needs_token_and_local_host(home):
    from http.server import ThreadingHTTPServer

    from localrag import app

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"

    def get(path, headers=None):
        try:
            with urllib.request.urlopen(urllib.request.Request(base + path, headers=headers or {})) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    try:
        status, page = get("/")
        assert status == 200 and app.TOKEN.encode() in page
        assert get("/api/collections")[0] == 403
        assert get("/api/collections", {"X-Token": app.TOKEN})[0] == 200
        assert get("/api/collections", {"X-Token": app.TOKEN, "Host": "evil.example:80"})[0] == 403
        req = urllib.request.Request(base + "/api/collections", json.dumps({"name": "web"}).encode(),
                                     {"X-Token": app.TOKEN, "Content-Type": "application/json"})
        assert json.load(urllib.request.urlopen(req)) == {"name": "web"}
    finally:
        httpd.shutdown()


def test_one_update_at_a_time_across_processes(home):
    c = Collection.create("busy")
    other = coll_mod._FileLock(c.root / ".lock")  # stands in for another process holding the lock
    assert other.acquire()
    try:
        with pytest.raises(CollectionError, match="another window"):
            c.update()
    finally:
        other.release()
    assert c.update()["added"] == 0


def test_wide_rows_are_split_and_labelled(tmp_path):
    long = ",".join(["word " * 70] * 6)  # six columns of 350 characters, like a wide metadata table
    (tmp_path / "w.csv").write_text(f"id,a,b,c,d,e,f\n1,s,s,s,s,s,s\n2,{long}\n3,t,t,t,t,t,t\n")
    pieces = readers.read(tmp_path / "w.csv", 100)[0]
    labels = [p.where for p in pieces]
    assert labels[0] == "w, rows 1-1" and labels.count("w, row 2") >= 2 and "w, rows 3-3" in labels
    assert all(len(p.text) < 1500 for p in pieces)



# -- SQL mode ---------------------------------------------------------------------------------------------------
@pytest.fixture
def data_collection(home, tmp_path):
    """A collection with one table of each kind: CSV, SQLite, Excel and DuckDB, plus a document."""
    d = tmp_path / "data"
    d.mkdir()
    (d / "landings.csv").write_text("year,landings_mlbs\n2015,122.7\n2016,132.6\n")
    con = sqlite3.connect(d / "prices.db")
    con.execute("CREATE TABLE prices(year INT, usd REAL)")
    con.executemany("INSERT INTO prices VALUES (?, ?)", [(2015, 4.1), (2016, 3.9)])
    con.commit()
    con.close()
    wb = Workbook()
    wb.active.title = "Boats"
    wb.active.append(["port", "boats"])
    wb.active.append(["Stonington", 300])
    wb.active.append(["Vinalhaven", 180])
    wb.save(d / "ports.xlsx")
    dcon = duckdb.connect(str(d / "ocean.duckdb"))
    dcon.execute("CREATE TABLE series AS SELECT * FROM (VALUES ('E03/lobster/ME/value_usd', 'lobster', 'USD')) t(series_id, species, unit)")
    dcon.execute("CREATE TABLE observations AS SELECT * FROM (VALUES ('E03/lobster/ME/value_usd', 2016, 540414530.0)) t(series_id, year, value)")
    dcon.close()
    (d / "notes.md").write_text("Herring bait prices doubled after the quota cut.")
    c = Collection.create("data")
    c.link(d)
    c.update()
    return c


def fake_sql_chat(replies):
    """A chat model that answers SQL prompts from `replies` in turn, explains results, and cites documents."""
    replies = list(replies)
    seen = []

    def chat(self, model, messages, **kw):
        system = messages[0]["content"]
        seen.append(messages)
        if system.startswith("You write one DuckDB SQL query"):
            return iter([replies.pop(0)])
        if system.startswith("You answer the user's question from the result"):
            return iter(["The result says so."])
        return iter(["From the documents [1]."])
    return chat, seen


def test_tables_are_catalogued_and_queryable(data_collection):
    c = data_collection
    names = {t["name"]: t for t in c.tables()}
    assert set(names) == {"landings", "prices.prices", "ports.boats", "ocean.observations", "ocean.series"}
    assert c.status()["tables"] == 5
    assert c.sql("SELECT sum(landings_mlbs) FROM landings")[1][0][0] == pytest.approx(255.3)
    assert c.sql("SELECT usd FROM prices.prices WHERE year = 2016")[1] == [(3.9,)]
    assert c.sql("SELECT boats FROM ports.boats WHERE port = 'Vinalhaven'")[1] == [(180,)]
    assert c.sql("SELECT o.value FROM ocean.observations o JOIN ocean.series s USING (series_id) "
                 "WHERE s.species = 'lobster'")[1] == [(540414530.0,)]
    years = next(col for col in names["landings"]["info"]["columns"] if col["name"] == "year")
    assert (years["min"], years["max"]) == ("2015", "2016")


def test_sql_is_read_only_and_sandboxed(data_collection, tmp_path):
    c = data_collection
    for bad in [f"COPY (SELECT 1) TO '{tmp_path / 'x.csv'}'", "SELECT 1; DROP TABLE landings",
                "CREATE TABLE x AS SELECT 1", "INSTALL sqlite"]:
        with pytest.raises(sqlmode.SQLError, match="single SELECT"):
            c.sql(bad)
    (tmp_path / "secret.txt").write_text("private")
    with pytest.raises(sqlmode.SQLError, match="disabled"):
        c.sql(f"SELECT * FROM read_text('{tmp_path / 'secret.txt'}')")
    with pytest.raises(sqlmode.SQLError):
        c.sql("SELECT 1 FROM (SELECT set_config('enable_external_access', 'true', false))")
    assert not (tmp_path / "x.csv").exists()


def test_auto_routes_numbers_to_sql_and_shows_the_query(data_collection, monkeypatch):
    chat, seen = fake_sql_chat(["```sql\nSELECT sum(landings_mlbs) AS total FROM landings\n```"])
    monkeypatch.setattr(Models, "chat", chat)
    events = list(data_collection.ask("What were the total landings_mlbs in the landings table?"))
    assert {"route": "tables"} in events
    result = next(e for e in events if "sql" in e)
    assert result["columns"] == ["total"] and result["rows"][0][0] == pytest.approx(255.3)
    assert "".join(e.get("text", "") for e in events) == "The result says so."
    assert "landings" in seen[0][1]["content"]  # the table was described to the model


def test_a_failed_query_gets_one_retry_with_the_error(data_collection, monkeypatch):
    chat, seen = fake_sql_chat(["SELECT sum(nope) FROM landings", "SELECT max(year) FROM landings"])
    monkeypatch.setattr(Models, "chat", chat)
    events = list(data_collection.ask("Latest year in landings?", mode="tables"))
    assert next(e for e in events if "sql" in e)["rows"] == [[2016]]
    assert "nope" in seen[1][-1]["content"]  # DuckDB's error was passed back to the model


def test_auto_falls_back_to_documents_when_tables_cannot_answer(data_collection, monkeypatch):
    chat, _ = fake_sql_chat(["NO_SQL"])
    monkeypatch.setattr(Models, "chat", chat)
    events = list(data_collection.ask("How much did herring bait prices change in the landings data?"))
    routes = [e["route"] for e in events if "route" in e]
    assert routes == ["tables", "documents"] and any("note" in e for e in events)
    assert events[-1] == {"text": "From the documents [1]."}


def test_tables_mode_says_so_when_it_cannot_answer(data_collection, monkeypatch):
    chat, _ = fake_sql_chat(["NO_SQL"])
    monkeypatch.setattr(Models, "chat", chat)
    events = list(data_collection.ask("Who wrote the notes?", mode="tables"))
    assert events[-1]["text"].startswith("I could not answer this from the tables")


def test_old_indexes_get_tables_without_re_embedding(data_collection, monkeypatch):
    c = data_collection
    with c.db() as con:  # an index made before SQL mode existed
        con.execute("DELETE FROM sql_tables")
        con.execute("UPDATE files SET sql_state = NULL")
    monkeypatch.setattr(Models, "embed", lambda *a, **k: pytest.fail("nothing should be re-embedded"))
    r = c.update()
    assert r["added"] == r["updated"] == 0 and len(c.tables()) == 5


def test_sql_names_follow_file_names_and_quote_keywords():
    assert sqlmode.ident("trends_geography__me_lobster landings") == "trends_geography__me_lobster_landings"
    assert sqlmode.ident("2016 data") == "t_2016_data"
    assert [sqlmode.show_name(n) for n in ["year", "group", "Landed Value", "order"]] == \
        ["year", '"group"', '"Landed Value"', '"order"']


def test_extract_sql_and_routing_cues():
    assert sqlmode.extract_sql("Here:\n```sql\nSELECT 1;\n```") == "SELECT 1"
    assert sqlmode.extract_sql("NO_SQL") is None
    assert sqlmode.looks_numeric("Which 3 datasets have the most series?")
    assert sqlmode.looks_numeric("storms with winds above 100")
    assert not sqlmode.looks_numeric("What did Steneck et al. predict?")
    assert not sqlmode.looks_numeric("Which datasets cover bottom temperature?")


# -- chats and follow-up questions -----------------------------------------------------------------------------
def test_chat_store_keeps_titles_history_and_order(home):
    from localrag.chats import ChatStore

    store = ChatStore()
    a, b = store.create("lab"), store.create("lab")
    store.add(a, "user", "When did Maine lobster landings peak, and what drove the rise after 2000?")
    store.add(a, "assistant", "In 2016 [1].", {"route": "documents"})
    store.add(a, "user", "and the value?")
    store.add(a, "assistant", "", {"error": "Ollama stopped"})
    chat = store.get(a)
    assert chat["title"].startswith("When did Maine lobster landings peak") and chat["title"].endswith("...")
    assert [m["role"] for m in chat["messages"]] == ["user", "assistant", "user", "assistant"]
    assert store.history(a) == [("When did Maine lobster landings peak, and what drove the rise after 2000?",
                                 "In 2016 [1].")]  # failed answers are left out
    assert store.list()[0]["id"] == a  # most recently updated first
    store.delete(b)
    assert [c["id"] for c in store.list()] == [a]
    with pytest.raises(CollectionError):
        store.get(b)


def test_follow_ups_are_rewritten_before_searching(home, monkeypatch):
    import io

    c = Collection.create("f")
    c.add_file("notes.txt", io.BytesIO(b"Lobster landed value in 2016 was 540 million dollars."), 53)
    c.update()
    seen = []

    def chat(self, model, messages, **kw):
        seen.append(messages)
        if messages[0]["content"].startswith("Rewrite the user's last message"):
            return iter(["What was the lobster landed value in 2016?"])
        return iter(["540 million dollars [1]."])
    monkeypatch.setattr(Models, "chat", chat)
    events = list(c.ask("and the value?", history=[("When did landings peak?", "In 2016 [1].")]))
    assert {"searched": "What was the lobster landed value in 2016?"} in events
    assert seen[-1][1]["content"].endswith("Question: What was the lobster landed value in 2016?")
    assert "When did landings peak?" in seen[0][1]["content"]  # the conversation was shown to the rewriter
    seen.clear()
    list(c.ask("What was the lobster landed value in 2016?", history=[("When did landings peak?", "In 2016.")]))
    assert len(seen) == 1  # a standalone question is not rewritten


def test_chat_api_streams_and_saves_the_answer(home):
    import io
    from http.server import ThreadingHTTPServer

    from localrag import app

    c = Collection.create("api")
    c.add_file("notes.txt", io.BytesIO(b"Herring bait prices doubled."), 28)
    c.update()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"

    def post(path, body):
        req = urllib.request.Request(base + path, json.dumps(body).encode(),
                                     {"X-Token": app.TOKEN, "Content-Type": "application/json"})
        return urllib.request.urlopen(req)

    try:
        chat_id = json.load(post("/api/chats", {"collection": "api"}))["id"]
        lines = [json.loads(x) for x in post(f"/api/chats/{chat_id}/ask", {"question": "What happened to bait?"})]
        assert lines[-1]["done"] and any("sources" in x for x in lines)
        req = urllib.request.Request(f"{base}/api/chats/{chat_id}", headers={"X-Token": app.TOKEN})
        saved = json.load(urllib.request.urlopen(req))
        assert saved["title"] == "What happened to bait?" and saved["collection"] == "api"
        answer = saved["messages"][1]
        assert answer["content"] == "Answer from gemma4:e2b [1]." and answer["meta"]["route"] == "documents"
        assert answer["meta"]["sources"][0]["file"] == "notes.txt"
    finally:
        httpd.shutdown()


def test_stop_cuts_the_model_connection_even_before_it_answers():
    """A fake model server that accepts the request and then says nothing, like Ollama reading a long prompt."""
    import socket as so
    import time

    from localrag.models import CancelScope, ModelError

    server = so.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()
    port = server.getsockname()[1]
    held = []
    threading.Thread(target=lambda: held.append(server.accept()), daemon=True).start()
    scope, result = CancelScope(), {}

    def ask():
        with scope:
            try:
                list(Models("ollama", f"http://127.0.0.1:{port}").chat("m", [{"role": "user", "content": "hi"}]))
            except ModelError as e:
                result["error"] = str(e)
    t = threading.Thread(target=ask)
    t.start()
    time.sleep(0.5)  # the request is sent; the "model" is silent
    t0 = time.time()
    scope.cancel()
    t.join(5)
    assert not t.is_alive() and time.time() - t0 < 2 and result["error"] == "Stopped."
    server.close()


# -- several collections, paper tools, notebooks (0.3) --------------------------------------------------------
def test_asking_two_collections_ranks_their_passages_together(home):
    import io

    from localrag.collection import Workspace

    a = Collection.create("papers")
    a.add_file("bait.txt", io.BytesIO(b"Herring bait prices doubled after the quota cut."), 48)
    a.update()
    b = Collection.create("reports")
    b.add_file("lobster.txt", io.BytesIO(b"Lobster landings peaked in 2016."), 32)
    b.update()
    ws = Workspace.open(["papers", "reports"])
    hits = ws.search("lobster landings peaked")
    assert [h["n"] for h in hits] == [1, 2]
    assert hits[0]["collection"] == "reports" and hits[1]["collection"] == "papers"
    assert hits[0]["path"].endswith("lobster.txt")
    events = list(ws.ask("When did lobster landings peak?"))
    assert {s["collection"] for e in events if "sources" in e for s in e["sources"]} == {"papers", "reports"}


def test_a_database_in_two_collections_is_offered_once(data_collection, tmp_path):
    import shutil

    from localrag.collection import Workspace

    copy = Collection.create("copy")
    copy.files_dir.mkdir(exist_ok=True)
    shutil.copy2(tmp_path / "data" / "ocean.duckdb", copy.files_dir / "ocean.duckdb")
    other = tmp_path / "other"
    other.mkdir()
    duck = duckdb.connect(str(other / "ocean.duckdb"))  # same name, different content
    duck.execute("CREATE TABLE series AS SELECT 'x' AS series_id")
    duck.close()
    copy.link(other)
    copy.update()
    names = [t["name"] for t in Workspace.open(["data", "copy"]).tables()]
    assert names.count("ocean.series") == 1 and "ocean_2.series" in names
    con = sqlmode.open_tables(Workspace.open(["data", "copy"]).tables())
    try:
        assert sqlmode.run(con, "SELECT count(*) FROM ocean_2.series")[1] == [(1,)]
        assert sqlmode.run(con, "SELECT count(*) FROM prices.prices")[1] == [(2,)]  # a SQLite table, from its collection's cache
    finally:
        con.close()


def test_a_copied_collection_is_not_indexed_again(home, tmp_path):
    import io
    import os
    import shutil

    c = Collection.create("orig")
    c.add_file("a.txt", io.BytesIO(b"Herring bait prices doubled."), 28)
    c.update()
    os.utime(c.files_dir / "a.txt", (1, 1))  # what a copy or an unzip does to file times
    assert c.status()["pending"] == 0
    (c.files_dir / "a.txt").write_bytes(b"Herring bait prices tripled.")  # same size, new content
    assert c.status()["pending"] == 1
    shutil.rmtree(c.files_dir)


def test_strong_number_questions_go_to_sql_without_table_hits(data_collection, monkeypatch):
    chat, seen = fake_sql_chat(["```sql\nSELECT year, landings_mlbs FROM landings ORDER BY year\n```"])
    monkeypatch.setattr(Models, "chat", chat)
    monkeypatch.setattr(Collection, "search", lambda self, q, k=None: [])
    events = list(data_collection.ask("How did landings change from 2015 to 2016?"))
    assert any(e.get("route") == "tables" for e in events)
    assert not sqlmode.strongly_numeric("What did Steneck find in 2011?")


def long_paper(c, name, n):
    import io

    text = "\n\n".join(f"Section {i}. " + ("Methods use a stock model. " if i == 7 else "Findings show landings rose 12% in 2016. " if i == 11 else "Background on the Gulf of Maine fishery. ") * 25 for i in range(n))
    data = text.encode()
    c.add_file(name, io.BytesIO(data), len(data))


def test_paper_tools_read_part_of_a_long_paper_and_cite_it(home, monkeypatch):
    from localrag import papers
    from localrag.collection import Workspace

    c = Collection.create("lit")
    long_paper(c, "steneck.txt", 30)
    c.update()
    ws = Workspace([c])
    docs = papers.documents(ws)
    assert [d["name"] for d in docs] == ["steneck.txt"]
    found, total = papers.passages(c, docs[0]["key"], list(papers.PROBES.values()), 5000)
    assert total > len(found) >= 3 and sum(len(p["text"]) for p in found) <= 5000
    assert found[0]["id"] < found[1]["id"]  # reading order, opening first

    def chat(self, model, messages, **kw):
        if kw.get("json_schema"):
            return iter(['{"question": "Q [1]", "data": "D [2]", "methods": "M [1]", "findings": "F | 12% [3]", "limits": ""}'])
        return iter(["**In one sentence:** about lobsters [1]."])
    monkeypatch.setattr(Models, "chat", chat)
    events = list(papers.run(ws, "summarize", docs, "gemma4:e2b"))
    assert events[0] == {"route": "tool", "tool": "summarize"}
    assert any("Read " in e.get("note", "") for e in events)
    assert next(e for e in events if "sources" in e)["sources"][0]["collection"] == "lit"
    long_paper(c, "other.txt", 30)
    c.update()
    docs = papers.documents(ws)
    events = list(papers.run(ws, "compare", docs, "gemma4:e2b"))
    table = "".join(e.get("text", "") for e in events)
    rows = [line for line in table.splitlines() if line.startswith("| ") and "---" not in line]
    assert len(rows) == 3 and "F / 12%" in rows[1] and "not stated" in rows[1]
    first = len(papers.passages(c, docs[0]["key"], list(papers.PROBES.values()), papers.EXTRACT_CHARS)[0])
    assert f"D [{first + 2}]" in rows[2]  # the second document's passages are numbered after the first's
    with pytest.raises(CollectionError):
        papers.run(ws, "compare", docs[:1], "gemma4:e2b")


def test_notebooks_keep_answers_and_export_markdown_and_word(home):
    import base64

    from localrag.chats import ChatStore
    from localrag.notebooks import NotebookStore, decode_images

    chats, nbs = ChatStore(), NotebookStore()
    chat = chats.create(["data", "papers"])
    assert chats.get(chat)["collections"] == ["data", "papers"]
    chats.add(chat, "user", "Landings by year?")
    sql = {"sql": "SELECT year, v FROM t", "columns": ["year", "v"], "rows": [[2015, 1.5], [2016, 2500000.0]], "more": False}
    mid = chats.add(chat, "assistant", "They rose to **2.5 million** [1].",
                    {"route": "tables", "sql": sql, "model": "gemma4:e2b", "collections": ["data"],
                     "sources": [{"n": 1, "file": "a.pdf", "where": "page 2", "text": "x"}]})
    nb = nbs.create("Lobster")
    question, answer = chats.answer(chat, mid)
    note = nbs.add(nb, "answer", question, answer["content"], {**answer["meta"], "question": question})
    text = nbs.add(nb, "text", "Next steps", "- check DMR\n- ask Bob\n\n| a | b |\n| --- | --- |\n| 1 | 2 |")
    nbs.move(text, -1)
    assert [n["id"] for n in nbs.get(nb)["notes"]] == [text, note]
    nbs.edit(text, content="1. check DMR\n2. ask Bob")
    png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
    images = decode_images({str(note): "data:image/png;base64," + base64.b64encode(png).decode()})
    name, _, md = nbs.export(nb, "md", images)
    md = md.decode()
    assert name == "Lobster.md" and "## Landings by year?" in md and "| 2016 | 2,500,000 |" in md
    assert "[1] a.pdf, page 2" in md and "data:image/png;base64," in md
    name, _, body = nbs.export(nb, "docx", images)
    path = home / name
    path.write_bytes(body)
    with zipfile.ZipFile(path) as z:
        assert {"word/media/image1.png", "word/media/image2.png"} <= set(z.namelist())  # the Bigelow wordmark, the chart
        xml = z.read("word/document.xml").decode()
    assert "Heading1" in xml and 'w:numId w:val="2"' in xml and "<w:tbl>" in xml
    pieces, _ = readers.read(path, 100)
    text = " ".join(p.text for p in pieces)
    assert "They rose to" in text and "2.5 million" in text and "check DMR" in text and "SELECT year, v FROM t" in text
    nbs.remove(note)
    nbs.delete(nb)
    assert nbs.list() == []


def test_api_tool_and_notebook_routes(home, monkeypatch):
    import io
    from http.server import ThreadingHTTPServer

    from localrag import app

    a, b = Collection.create("one"), Collection.create("two")
    a.add_file("a.txt", io.BytesIO(b"Herring bait prices doubled."), 28)
    b.add_file("b.txt", io.BytesIO(b"Lobster landings peaked in 2016."), 32)
    a.update()
    b.update()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"

    def call(path, body=None):
        req = urllib.request.Request(base + path, None if body is None else json.dumps(body).encode(),
                                     {"X-Token": app.TOKEN, "Content-Type": "application/json"})
        return urllib.request.urlopen(req)

    try:
        chat_id = json.load(call("/api/chats", {"collections": ["one", "two"]}))["id"]
        lines = [json.loads(x) for x in call(f"/api/chats/{chat_id}/ask", {"question": "What peaked?"})]
        sources = next(x["sources"] for x in lines if "sources" in x)
        assert {s["collection"] for s in sources} == {"one", "two"}
        docs = json.load(call("/api/documents?c=one&c=two"))
        assert sorted(d["name"] for d in docs) == ["a.txt", "b.txt"]
        lines = [json.loads(x) for x in call(f"/api/chats/{chat_id}/tool", {"tool": "summarize", "docs": docs[:1]})]
        assert lines[-1]["done"]
        saved = json.load(call(f"/api/chats/{chat_id}"))
        assert saved["collections"] == ["one", "two"] and saved["messages"][2]["meta"]["tool"] == "summarize"
        nb = json.load(call("/api/notebooks", {"title": "Notes"}))["id"]
        call(f"/api/notebooks/{nb}/add", {"chat_id": chat_id, "message_id": lines[-1]["message_id"]})
        call(f"/api/notebooks/{nb}/add", {"title": "Idea", "content": "Check the 2016 peak."})
        book = json.load(call(f"/api/notebooks/{nb}"))
        assert [n["kind"] for n in book["notes"]] == ["answer", "text"]
        assert book["notes"][0]["meta"]["question"].startswith("Summarize")
        r = call(f"/api/notebooks/{nb}/export", {"format": "docx"})
        assert r.headers["Content-Disposition"].endswith("Notes.docx") and r.read()[:2] == b"PK"
        status = json.load(call("/api/status"))
        assert "state" in status["ollama"]
        logo = urllib.request.urlopen(base + "/brand/wordmark.png")  # logos load without the page's key
        assert logo.headers["Content-Type"] == "image/png" and logo.read()[:4] == b"\x89PNG"
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(base + "/brand/missing.png")
    finally:
        httpd.shutdown()


# -- Connect: two series lined up by year ----------------------------------------------------------------------
@pytest.fixture
def series_collection(home, tmp_path):
    """A small ocean-accounts-style database: bottom temperature leads lobster landings by three years."""
    import math as m
    d = tmp_path / "ocean"
    d.mkdir()
    temp = {y: 6 + 0.01 * (y - 1980) + 0.6 * m.sin(y * 1.7) for y in range(1980, 2020)}
    obs = [("V07/gom/bottom_temp_annual", str(y), y, v) for y, v in temp.items()]
    obs += [("V07/zone-e/bottom_temp_annual", str(y), y, v + 0.5) for y, v in temp.items()]
    obs += [("E03/lobster/ME/pounds", str(y + 3), y + 3, 20e6 + 5e6 * (v - 6)) for y, v in temp.items()]
    obs += [("E03/lobster/knox/pounds", str(y + 3), y + 3, 2e6 + 4e5 * (v - 6) + 1e4 * m.cos(y)) for y, v in temp.items()]
    obs += [("E03/lobster/ME/pounds", "1979", 1979, None)]  # not published: confidential
    obs += [("V04/bbh/sst_monthly", f"{y}-{mo:02d}", y, 10 + mo * 0.5 + (y - 2000) * 0.1)
            for y in range(2000, 2012) for mo in range(1, 13 if y < 2011 else 7)]  # 2011 has six months only
    con = duckdb.connect(str(d / "ocean_accounts.duckdb"))
    con.execute("CREATE TABLE datasets(dataset_id VARCHAR, title VARCHAR, domain VARCHAR)")
    con.executemany("INSERT INTO datasets VALUES (?, ?, ?)", [
        ("V07", "du Pontavice bias-corrected bottom temperature", "Environmental"),
        ("E03", "DMR lobster landings by county", "Economic"), ("V04", "Boothbay Harbor sea temperature", "Environmental")])
    con.execute("CREATE TABLE series(series_id VARCHAR, dataset_id VARCHAR, variable VARCHAR, unit VARCHAR, "
                "frequency VARCHAR, geo_level VARCHAR, geo_name VARCHAR, sector_or_species VARCHAR, landmine_ids VARCHAR)")
    con.executemany("INSERT INTO series VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", [
        ("V07/gom/bottom_temp_annual", "V07", "bottom_temp_annual", "degC", "annual", "epu", "Gulf of Maine (EDAB EPU)",
         "sea water temperature at sea floor", "L24"),
        ("V07/zone-e/bottom_temp_annual", "V07", "bottom_temp_annual", "degC", "annual", "lobster_zone",
         "Maine lobster zone E", "sea water temperature at sea floor", ""),
        ("E03/lobster/ME/pounds", "E03", "pounds", "lb", "annual", "state", "Maine (TOTAL row)", "American lobster", "L01"),
        ("E03/lobster/knox/pounds", "E03", "pounds", "lb", "annual", "county", "Knox", "American lobster", "L01"),
        ("V04/bbh/sst_monthly", "V04", "sst_monthly", "degC", "monthly", "station", "Boothbay Harbor (DMR pier)",
         "sea surface temperature", "")])
    con.execute("CREATE TABLE observations(series_id VARCHAR, period VARCHAR, year INTEGER, value DOUBLE)")
    con.executemany("INSERT INTO observations VALUES (?, ?, ?, ?)", obs)
    con.execute("CREATE TABLE landmines(landmine_id VARCHAR, type VARCHAR, severity VARCHAR, what_happens VARCHAR, "
                "how_to_handle VARCHAR, break_first_year DOUBLE, break_last_year DOUBLE)")
    con.executemany("INSERT INTO landmines VALUES (?, ?, ?, ?, ?, ?, ?)", [
        ("L01", "Structural break", "Critical", "Mandatory dealer reporting begins in 2004.", "Break the series.", 2002, 2004),
        ("L24", "Source change", "Medium", "The product changes source in 2030.", "", 2030, 2030)])
    con.close()
    (d / "E03.md").write_text("DMR lobster landings by county: dealer reports, mandatory from 2004.")
    c = Collection.create("ocean")
    c.link(d)
    c.update()
    return c


def test_connect_splits_questions_and_finds_series(series_collection):
    from localrag import connect
    from localrag.collection import Workspace
    assert connect.split("How do Gulf of Maine bottom temperatures relate to Maine lobster landings?") == [
        "Gulf of Maine bottom temperatures", "Maine lobster landings"]
    assert connect.split("What is the relationship between Portland rainfall and beach closures since 2000?") == [
        "Portland rainfall", "beach closures"]
    assert connect.split("Effects of warming on lobster catch") == ["warming", "lobster catch"]
    assert connect.split("Bottom temperature vs. lobster landings") == ["Bottom temperature", "lobster landings"]
    assert connect.split("What are lobster landings?") is None
    cat = connect.catalog(connect.find_tables(Workspace.open(["ocean"]).tables()))
    best = lambda q: (cat.search(q) or [{"series_id": None}])[0]["series_id"]  # noqa: E731
    assert best("Gulf of Maine bottom temperatures") == "V07/gom/bottom_temp_annual"
    assert best("Maine lobster landings") == "E03/lobster/ME/pounds"
    assert best("lobster catch") == "E03/lobster/ME/pounds"  # a synonym, and the whole state before a county
    assert best("Knox County lobster landings") == "E03/lobster/knox/pounds"  # the place named comes first
    assert best("sea surface temperature") == "V04/bbh/sst_monthly"
    assert best("cod biomass") is None
    assert cat.get("E03/lobster/ME/pounds")["label"] == "American lobster: pounds"


def test_connect_figures_years_changes_and_delay():
    from localrag import connect
    import math as m
    a = {y: m.sin(y * 1.7) + 0.3 * m.cos(y * 0.9) for y in range(1980, 2020)}
    b = {y + 3: 2 * v + 1 for y, v in a.items()}
    fig = connect.compare(a, b)
    assert (fig["n"], fig["first"], fig["last"]) == (37, 1983, 2019)
    assert fig["lag"]["years"] == 3 and fig["lag"]["r"] > 0.99 and abs(fig["r"]) < 0.9
    text = " ".join(connect.figures_text(fig, "temperature", "landings"))
    assert "landings is compared with temperature from 3 years earlier" in text
    trend = connect.compare({y: y + (y % 2) for y in range(1990, 2020)}, {y: 2 * y + (y % 5 == 0) for y in range(1990, 2020)})
    assert trend["r"] > 0.9 and abs(trend["r_changes"]) < 0.4
    assert "long-term trends" in " ".join(connect.figures_text(trend, "a", "b"))
    # math markup from the model is written plainly; dollar amounts are left alone
    assert "".join(connect.plain(["So ", "$r", " = +0.75$ while value hit $", "540 million and $461 million."])) == \
        "So r = +0.75 while value hit $540 million and $461 million."


def test_auto_routes_relationship_questions_to_connect(series_collection, monkeypatch):
    from localrag.collection import Workspace
    seen = []

    def chat(self, model, messages, **kw):
        seen.append(messages)
        return iter(["They move together, with a delay [1]."])
    monkeypatch.setattr(Models, "chat", chat)
    ws = Workspace.open(["ocean"])
    events = list(ws.ask("How do Gulf of Maine bottom temperatures relate to Maine lobster landings?"))
    assert [e["route"] for e in events if "route" in e] == ["connect"]
    c = next(e["connect"] for e in events if "connect" in e)
    assert (c["a"]["id"], c["b"]["id"]) == ("V07/gom/bottom_temp_annual", "E03/lobster/ME/pounds")
    assert c["figures"]["n"] == 37 and c["figures"]["lag"]["years"] == 3
    assert any(x.startswith("American lobster: pounds: L01") for x in c["cautions"])  # the 2004 break is in range
    assert not any("L24" in x for x in c["cautions"])  # a break in 2030 is not
    assert any("different areas" in x for x in c["cautions"])
    assert "E03/lobster/knox/pounds" in [x["id"] for x in c["alternatives"][1]]
    prompt = seen[-1][1]["content"]
    assert "Series A: Sea water temperature at sea floor" in prompt and "Figures:" in prompt and "Cautions:" in prompt
    # the app's "use another series": the ids chosen win over the words
    events = list(ws.ask("same question", mode="connect",
                         series=["V07/zone-e/bottom_temp_annual", "E03/lobster/knox/pounds"]))
    c = next(e["connect"] for e in events if "connect" in e)
    assert (c["a"]["id"], c["b"]["id"]) == ("V07/zone-e/bottom_temp_annual", "E03/lobster/knox/pounds")
    # a monthly series becomes one mean per year, from years with at least 11 months
    events = list(ws.ask("How does sea surface temperature relate to lobster landings?"))
    c = next(e["connect"] for e in events if "connect" in e)
    assert c["a"]["first"] == 2000 and c["a"]["last"] == 2010 and c["a"]["how"].startswith("mean of monthly values")
    assert c["a"]["points"][0] == [2000, pytest.approx(10 + 6.5 * 0.5)]
    # a question with a cue but no two things in it is answered from the files, without a note
    events = list(ws.ask("What affects dealer reports?"))
    assert [e["route"] for e in events if "route" in e] == ["documents"] and not any("note" in e for e in events)
    # Connect mode says plainly what it could not find
    events = list(ws.ask("How does cod biomass relate to lobster landings?", mode="connect"))
    assert "no series in the database matches “cod biomass”" in "".join(e.get("text", "") for e in events)


def test_connect_answers_export_to_markdown_and_word(series_collection, home, monkeypatch):
    from localrag.collection import Workspace
    from localrag.notebooks import NotebookStore
    monkeypatch.setattr(Models, "chat", lambda self, model, messages, **kw: iter(["A delayed match [1]."]))
    events = list(Workspace.open(["ocean"]).ask("Bottom temperature vs lobster landings"))
    meta = {"route": "connect", "connect": next(e["connect"] for e in events if "connect" in e), "collections": ["ocean"]}
    nbs = NotebookStore()
    nb = nbs.create("Temperature and lobster")
    nbs.add(nb, "answer", "Bottom temperature vs lobster landings", "A delayed match [1].", meta)
    md = nbs.export(nb, "md")[2].decode()
    assert "**Series compared**" in md and "| Delay | 3 years, r +1.00" in md and "| 1983 |" in md
    assert "two series lined up by year" in md
    name, _, body = nbs.export(nb, "docx")
    path = home / name
    path.write_bytes(body)
    text = " ".join(p.text for p in readers.read(path, 100)[0])
    assert "Series compared" in text and "Values by year" in text and "Mandatory dealer reporting" in text


# -- first-time setup and the Models page (0.5) ----------------------------------------------------------------
def test_download_sizes_follow_the_computer(monkeypatch):
    from localrag import models

    monkeypatch.setattr(models, "apple_silicon", lambda: False)
    monkeypatch.setattr(models, "ram_gb", lambda: 64)
    assert models.recommended_chat_model() == ("gemma4:e2b", "4.6 GB")  # no GPU to speak of: the small one
    assert models.download_size("embeddinggemma:latest") == ("620 MB", 0.62)
    assert models.download_size("qwen3:8b") == ("", 0)
    monkeypatch.setattr(models, "apple_silicon", lambda: True)
    for gb, want in ((8, ("gemma4:e2b", "4.6 to 7.5 GB")), (16, ("gemma4:e4b", "6.6 to 9.5 GB")),
                     (32, ("gemma4:26b", "16 to 19 GB"))):
        monkeypatch.setattr(models, "ram_gb", lambda gb=gb: gb)
        assert models.recommended_chat_model() == want
    assert [a["suits"] for a in models.assistant_sizes()] == [True, True, True]
    monkeypatch.setattr(models, "ram_gb", lambda: 16)
    assert [a["suits"] for a in models.assistant_sizes()] == [True, True, False]


def test_setup_downloads_whatever_is_missing_in_one_go(home, monkeypatch):
    from types import SimpleNamespace

    from localrag import app, models, runtime

    monkeypatch.setattr(models, "apple_silicon", lambda: False)
    monkeypatch.setattr(runtime, "ensure", lambda: True)
    monkeypatch.setattr(app.shutil, "disk_usage", lambda p: SimpleNamespace(free=100e9))
    have, pulled = [], []

    def pull(self, model):
        pulled.append(model)
        yield 1, 2, "pulling"
        have.append(model)
    monkeypatch.setattr(Models, "installed", lambda self: list(have))
    monkeypatch.setattr(Models, "pull", pull)
    for fresh in (True, False):
        monkeypatch.setattr(app, "SETUP", {"state": "waiting", "models": [], "message": ""})
        monkeypatch.setattr(app, "PULLS", {})
        app.run_setup()
        assert app.SETUP["state"] == "done"
    assert pulled == ["embeddinggemma", "gemma4:e2b"]  # the first start got both, the second nothing

    have[:] = ["qwen3:8b"]  # a language model of their own is enough; only the search model is fetched
    pulled.clear()
    app.run_setup()
    assert pulled == ["embeddinggemma"]

    have.clear()
    monkeypatch.setattr(app.shutil, "disk_usage", lambda p: SimpleNamespace(free=3e9))
    app.run_setup()
    assert app.SETUP["state"] == "error" and "disk space" in app.SETUP["message"] and not have


def test_model_names_for_your_own_files():
    from localrag.models import ModelError, model_name, name_from_file

    assert name_from_file("/x/BlueGemma E2B.Q4_K_M.gguf") == "bluegemma-e2b.q4_k_m"
    assert model_name(" BlueGemma:v2 ") == "bluegemma:v2"
    for bad in ("", "my model", "../x", "a:b:c"):
        with pytest.raises(ModelError):
            model_name(bad)


def test_adding_a_model_file_sends_it_to_ollama_once(tmp_path):
    """A fake Ollama: it says it lacks the file, takes it, and makes a model from it, as the real one does."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    got = {}

    class FakeOllama(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_HEAD(self):
            self.send_response(200 if "blob" in got else 404)
            self.end_headers()

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            if self.path.startswith("/api/blobs/"):
                got["blob"], got["digest"] = body, self.path.rsplit("/", 1)[1]
                self.send_response(201)
                self.end_headers()
            else:
                got["create"] = json.loads(body)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"status":"parsing GGUF"}\n{"status":"success"}\n')

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), FakeOllama)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        f = tmp_path / "Mine.gguf"
        f.write_bytes(b"GGUF" + bytes(5000))
        m = Models("ollama", f"http://127.0.0.1:{httpd.server_address[1]}")
        steps = [s for *_, s in m.add_file(f, "mine")]
        digest = "sha256:" + hashlib.sha256(f.read_bytes()).hexdigest()
        assert got["blob"] == f.read_bytes() and got["digest"] == digest
        assert got["create"] == {"model": "mine", "files": {"Mine.gguf": digest}, "stream": True}
        assert steps[0] == "Reading the file" and "Copying it into Ollama" in steps and steps[-1] == "success"
        steps = [s for *_, s in m.add_file(f, "mine2")]  # Ollama has the file now: it is not sent again
        assert "Copying it into Ollama" not in steps
    finally:
        httpd.shutdown()


# -- an online service for the answers (0.5) -------------------------------------------------------------------
@pytest.fixture
def service():
    """A fake online service that speaks the OpenAI API: it wants the key sk-test, lists two chat models and one
    embedding model, streams answers, refuses a temperature for the model "picky", and wraps JSON in a code block."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    seen = []

    class Service(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def reply(self, status, obj):
            body = json.dumps(obj).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def allowed(self):
            if self.headers.get("Authorization") != "Bearer sk-test":
                self.reply(401, {"error": {"message": "Incorrect API key provided"}})
                return False
            return True

        def do_GET(self):
            if self.allowed():
                self.reply(200, {"data": [{"id": "good"}, {"id": "picky"}, {"id": "text-embedding-3-small"}]})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.path, body))
            if not self.allowed():
                return
            if body["model"] == "picky" and "temperature" in body:
                return self.reply(400, {"error": {"message": "Unsupported parameter: 'temperature'"}})
            text = '```json\n{"first": "bottom temperature", "second": "lobster landings"}\n```' \
                if "response_format" in body else "From the service [1]."
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for piece in (text[:6], text[6:]):
                self.wfile.write(b"data: " + json.dumps({"choices": [{"delta": {"content": piece}}]}).encode() + b"\n\n")
            self.wfile.write(b'data: {"choices": [], "usage": {"total_tokens": 9}}\n\ndata: [DONE]\n\n')

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Service)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}/v1", seen
    httpd.shutdown()


def test_an_online_service_writes_answers_and_keeps_its_key(home, service, tmp_path):
    import io

    from localrag import online
    from localrag.models import ModelError

    url, seen = service
    local = Models.chat  # the fake local model; online models go to the real code and on to the fake service
    Models.chat = lambda self, model, messages, **kw: (REAL_CHAT(self, model, messages, **kw)
                                                       if self.api_key or model.startswith("online:") else local(self, model, messages, **kw))
    with pytest.raises(ModelError, match="did not accept the API key"):
        online.save(url, "sk-wrong", ["good"])
    assert online.save(url, "sk-test", ["good", "picky"]) == ["good", "picky"]  # the embedding model is left out
    saved = home / "collections" / "online.json"
    assert saved.stat().st_mode & 0o777 == 0o600
    pub = online.public()
    assert pub["models"] == ["online:good", "online:picky"] and "sk-test" not in json.dumps(pub)
    online.save(url, "", ["good", "picky"])  # an empty key keeps the saved one
    assert online.load()["api_key"] == "sk-test"

    c = Collection.create("notes")
    c.add_file("n.txt", io.BytesIO(b"Lobster landings peaked in 2016."), 32)
    c.update()  # the search model stays on this computer (here the fake one)
    answer = "".join(e.get("text", "") for e in c.ask("When did landings peak?", model="online:good", mode="documents"))
    assert answer == "From the service [1]."
    assert seen[-1][0] == "/v1/chat/completions" and "Lobster landings peaked" in json.dumps(seen[-1][1]["messages"])
    picky = "".join(online.chat("online:picky", [{"role": "user", "content": "hi"}]))
    assert picky == "From the service [1]." and "temperature" not in seen[-1][1]  # retried without it
    reply = "".join(online.chat("online:good", [{"role": "user", "content": "split"}], json_schema={"type": "object"}))
    assert json.loads(reply)["second"] == "lobster landings"  # the code block around the JSON is gone

    pack = Collection.create("lab pack")
    (pack.root / "pack.json").write_text(json.dumps({"note": "Holds NOEP (E16) tables: share only inside the lab."}))
    with pytest.raises(CollectionError, match="must stay on this computer"):
        list(pack.ask("Anything?", model="online:good"))
    c.set(local_only=True)
    with pytest.raises(CollectionError, match="must stay on this computer"):
        list(c.ask("Anything?", model="online:good"))
    assert "".join(e.get("text", "") for e in c.ask("Anything?", model="gemma4:e2b", mode="documents"))  # local is fine


def test_setup_skips_the_language_model_when_an_online_service_answers(home, service, monkeypatch):
    from types import SimpleNamespace

    from localrag import app, online, runtime

    url, _ = service
    online.save(url, "sk-test", ["good"])
    monkeypatch.setattr(runtime, "ensure", lambda: True)
    monkeypatch.setattr(app.shutil, "disk_usage", lambda p: SimpleNamespace(free=100e9))
    pulled = []
    monkeypatch.setattr(Models, "installed", lambda self: [])
    monkeypatch.setattr(Models, "pull", lambda self, model: (pulled.append(model), iter([(1, 1, "success")]))[1])
    monkeypatch.setattr(app, "SETUP", {"state": "waiting", "models": [], "message": ""})
    monkeypatch.setattr(app, "PULLS", {})
    app.run_setup()
    assert app.SETUP["state"] == "done" and pulled == ["embeddinggemma"]  # only the small search model
    status = app.status()
    assert status["online"]["models"] == ["online:good"] and "sk-test" not in json.dumps(status)


# -- code collections and named agents (0.7.0) ------------------------------------------------------------------
PY_SOURCE = '''"""A small module."""
import math

RATE = 0.2


# Area of a circle, used by the report.
@staticmethod
def area(r):
    if r < 0:
        raise ValueError("negative radius")
    return math.pi * r * r


class Boat:
    def __init__(self, traps):
        self.traps = traps

    def haul(self):
        return self.traps * RATE
'''


def test_code_reader_keeps_definitions_and_indentation(tmp_path):
    f = tmp_path / "boats.py"
    f.write_text(PY_SOURCE)
    pieces, notes = readers.read(f, 1000)
    assert [p.where.split(": ", 1)[-1] for p in pieces] == ["top of the file", "def area(r):", "class Boat:"]
    assert all(p.raw for p in pieces) and not notes
    assert pieces[1].text.startswith("# Area of a circle")  # the comment above a definition stays with it
    assert "\n        raise ValueError" in pieces[1].text      # indentation is kept
    assert pieces[2].where.startswith("lines 15-")


def test_code_reader_other_languages_and_notebooks(tmp_path):
    js = tmp_path / "app.js"
    js.write_text("const a = 1;\n\nfunction one() {\n  return 1;\n}\n\nexport async function two() {\n  return 2;\n}\n")
    labels = [p.where for p in readers.read(js, 1000)[0]]
    assert len(labels) == 3 and labels[1].endswith("function one() {") and "two()" in labels[2]
    r = tmp_path / "fit.R"
    r.write_text("library(stats)\n\nfit_model <- function(d) {\n  lm(y ~ x, d)\n}\n")
    assert [p.where.split(": ", 1)[-1] for p in readers.read(r, 1000)[0]] == ["top of the file", "fit_model <- function(d) {"]
    nb = tmp_path / "look.ipynb"
    nb.write_text(json.dumps({"cells": [{"cell_type": "markdown", "source": ["# Landings"]},
                                        {"cell_type": "code", "source": ["for y in years:\n", "    print(y)"]}]}))
    cells = readers.read(nb, 1000)[0]
    assert [c.where for c in cells] == ["cell 1 (text)", "cell 2 (code)"] and "\n    print(y)" in cells[1].text
    big = tmp_path / "long.sh"
    big.write_text("\n".join(f"echo line {i}" for i in range(200)))
    windows = readers.read(big, 1000)[0]
    assert len(windows) >= 3 and windows[0].where.startswith("lines 1-")


def test_code_collection_is_indexed_as_written(home, tmp_path):
    src = tmp_path / "proj"
    src.mkdir()
    (src / "boats.py").write_text(PY_SOURCE)
    c = Collection.create("My code")
    c.link(src)
    c.update()
    hits = c.search("haul traps rate")
    assert hits[0]["where"].endswith("class Boat:")
    assert "\n    def haul(self):\n        return" in hits[0]["text"]


def test_agents_are_saved_checked_exported_and_imported(home):
    from localrag import agents
    a = agents.save({"name": "Tidy  Coder", "model": "gemma4:e2b", "instructions": "Write readable code.",
                     "grounding": "guided", "mode": "documents", "collections": ["My code"], "top_k": 99})
    assert (a["id"], a["name"], a["top_k"]) == ("tidy-coder", "Tidy Coder", 20)
    with pytest.raises(agents.AgentError, match="already exists"):
        agents.save({"name": "tidy coder", "model": "gemma4:e2b", "instructions": "x"})
    with pytest.raises(agents.AgentError, match="instructions"):
        agents.save({"name": "Empty", "model": "gemma4:e2b", "instructions": " "})
    with pytest.raises(agents.AgentError, match="model"):
        agents.save({"name": "Loop", "model": "agent:tidy-coder", "instructions": "x"})
    renamed = agents.save({**a, "name": "Neat Coder"})
    assert renamed["id"] == "tidy-coder" and len(agents.load()) == 1  # renaming keeps the id
    exported = agents.export("tidy-coder")
    assert exported["format"] == agents.FORMAT and "id" not in exported["agent"]
    copy = agents.import_(exported)
    assert copy["name"] == "Neat Coder (2)" and copy["id"] == "neat-coder-2"
    with pytest.raises(agents.AgentError):
        agents.import_({"agent": {}})
    agents.delete("tidy-coder")
    assert [x["id"] for x in agents.load()] == ["neat-coder-2"]
    with pytest.raises(agents.AgentError, match="no agent"):
        agents.resolve("agent:tidy-coder")
    assert agents.resolve("gemma4:e2b") is None


def test_an_agent_answers_with_its_model_instructions_and_the_chat(home, tmp_path, monkeypatch):
    from localrag import agents
    from localrag.collection import Workspace
    src = tmp_path / "proj"
    src.mkdir()
    (src / "boats.py").write_text(PY_SOURCE)
    c = Collection.create("My code")
    c.link(src)
    c.update()
    monkeypatch.setattr(Models, "installed", lambda self: ["embeddinggemma:latest", "gemma4:e2b", "qwen2.5-coder:7b"])
    seen = {}

    def chat(self, model, messages, **kw):
        seen.update(model=model, messages=messages)
        return iter(["```python\ndef haul(self):\n    return self.traps * RATE\n```"])

    monkeypatch.setattr(Models, "chat", chat)
    agent = agents.save({"name": "Tidy Coder", "model": "qwen2.5-coder:7b", "instructions": agents.READABLE_CODE,
                         "grounding": "guided", "mode": "documents", "collections": ["My code"], "top_k": 3})
    ws = Workspace.open(["My code"])
    events = list(ws.ask("Add a docstring to haul", "agent:" + agent["id"], history=[("What does haul do?", "It ...")]))
    assert next(e["agent"] for e in events if "agent" in e)["name"] == "Tidy Coder"
    assert seen["model"] == "qwen2.5-coder:7b"
    system = seen["messages"][0]["content"]
    assert system.startswith("You are Tidy Coder") and "people can read" in system and "your own knowledge" in system
    assert [m["role"] for m in seen["messages"]] == ["system", "user", "assistant", "user"]
    assert "class Boat:" in seen["messages"][-1]["content"]  # its collection's code is in the sources
    # a strict agent keeps Soundings' rules: only the sources
    strict = agents.save({"name": "Reviewer", "model": "gemma4:e2b", "instructions": "Review.", "grounding": "strict"})
    list(Workspace.open(["My code"]).ask("What is RATE?", "agent:" + strict["id"]))
    assert "Never guess" in seen["messages"][0]["content"] and seen["model"] == "gemma4:e2b"


def test_saving_an_agent_can_make_an_ollama_model(home, monkeypatch):
    from localrag import agents, app
    made = []
    monkeypatch.setattr(Models, "derive", lambda self, name, base, system: made.append((name, base, system)))
    a = app.save_agent({"name": "Tidy Coder", "model": "gemma4:e2b", "instructions": "Readable code.",
                        "make_ollama": True})
    assert made == [("tidy-coder", "gemma4:e2b", "You are Tidy Coder.\n\nReadable code.")]
    assert agents.get("tidy-coder")["ollama_model"] == "tidy-coder"
    deleted = []
    monkeypatch.setattr(Models, "delete", lambda self, m: deleted.append(m))
    app.delete_agent(a["id"])
    assert deleted == ["tidy-coder"] and agents.load() == []


# -- the one-click updater (0.7.0) -------------------------------------------------------------------------------
def fake_release(tmp_path, version, files):
    """A release zip (top folder local-rag) and the GitHub API answer that points at it."""
    z = tmp_path / f"rel-{version}.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("local-rag/pyproject.toml", f'[project]\nname = "local-rag"\nversion = "{version}"\n')
        for name, text in files.items():
            zf.writestr(f"local-rag/{name}", text)
    api = tmp_path / f"api-{version}.json"
    api.write_text(json.dumps({"tag_name": f"v{version}", "html_url": "https://example.org/rel", "body": "What is new",
                               "assets": [{"name": "soundings-blue-economy.zip", "size": z.stat().st_size,
                                           "browser_download_url": z.as_uri()}]}))
    return api.as_uri()


@pytest.fixture
def app_copy(tmp_path, monkeypatch):
    from localrag import update
    app = tmp_path / "local-rag"
    (app / "localrag").mkdir(parents=True)
    (app / "pyproject.toml").write_text('[project]\nname = "local-rag"\nversion = "0.7.0"\n')
    (app / "localrag" / "core.py").write_text("old")
    (app / "start.sh").write_text("old start")
    (app / ".venv").mkdir()
    (app / ".venv" / "marker").write_text("python")
    cols = app / "collections"
    (cols / "My notes").mkdir(parents=True)
    (cols / "My notes" / "index.sqlite").write_text("mine")
    (cols / "Maine Blue Economy").mkdir()
    (cols / "Maine Blue Economy" / "pack.json").write_text("old pack")
    (cols / "chats.sqlite").write_text("chats")
    (cols / "agents.json").write_text("agents")
    monkeypatch.setattr(update, "APP", app)
    monkeypatch.setattr(update, "WORK", app / ".update")
    monkeypatch.setattr(coll_mod, "HOME", cols)
    update._cache.update(at=0, info=None)
    return app


def test_update_keeps_your_things_replaces_the_program_and_can_be_undone(app_copy, tmp_path, monkeypatch):
    from localrag import update
    monkeypatch.setattr(update, "API", fake_release(tmp_path, "0.8.0", {
        "localrag/core.py": "new", "localrag/extra.py": "added", "start.sh": "new start",
        "collections/Maine Blue Economy/pack.json": "new pack"}))
    info = update.check(force=True)
    assert (info["current"], info["latest"], info["newer"], info["can_update"], info["edition"]) == \
        ("0.7.0", "0.8.0", True, True, "blue-economy")
    assert update.apply() == "0.8.0"
    app, cols = app_copy, app_copy / "collections"
    assert (app / "localrag" / "core.py").read_text() == "new" and (app / "localrag" / "extra.py").exists()
    assert (app / "start.sh").read_text() == "new start" and update.version_of() == "0.8.0"
    assert (cols / "Maine Blue Economy" / "pack.json").read_text() == "new pack"  # the ready-made one is replaced
    for kept, text in (("My notes/index.sqlite", "mine"), ("chats.sqlite", "chats"), ("agents.json", "agents")):
        assert (cols / kept).read_text() == text
    assert (app / ".venv" / "marker").read_text() == "python"
    assert update.check(force=True)["has_backup"] and not update.check()["newer"]
    assert update.undo() == "0.7.0"
    assert (app / "localrag" / "core.py").read_text() == "old" and not (app / "localrag" / "extra.py").exists()
    assert (cols / "Maine Blue Economy" / "pack.json").read_text() == "old pack"
    assert (cols / "My notes" / "index.sqlite").read_text() == "mine" and update.version_of() == "0.7.0"
    with pytest.raises(update.UpdateError, match="no earlier version"):
        update.undo()


def test_update_refuses_checkouts_and_wrong_downloads(app_copy, tmp_path, monkeypatch):
    from localrag import update
    monkeypatch.setattr(update, "API", fake_release(tmp_path, "0.9.0", {"localrag/core.py": "new"}))
    (app_copy / ".git").mkdir()
    info = update.check(force=True)
    assert info["newer"] and not info["can_update"] and "git" in info["why"]
    (app_copy / ".git").rmdir()
    # the API says 0.9.0 but the zip holds another version: nothing changes
    bad = tmp_path / "api-bad.json"
    rel = json.loads(urllib.request.urlopen(update.API).read())
    rel["tag_name"] = "v0.9.1"
    bad.write_text(json.dumps(rel))
    monkeypatch.setattr(update, "API", bad.as_uri())
    with pytest.raises(update.UpdateError, match="not 0.9.1"):
        update.apply()
    assert (app_copy / "localrag" / "core.py").read_text() == "old" and update.version_of() == "0.7.0"
    # unreachable GitHub: no update offered, no error
    monkeypatch.setattr(update, "API", (tmp_path / "missing.json").as_uri())
    assert update.check(force=True)["latest"] is None


# -- agent teams (0.8.0) ----------------------------------------------------------------------------------------
@pytest.fixture
def team_setup(home, tmp_path, monkeypatch):
    from localrag import agents
    src = tmp_path / "proj"
    src.mkdir()
    (src / "boats.py").write_text(PY_SOURCE)
    c = Collection.create("My code")
    c.link(src)
    c.update()
    calls = []

    def chat(self, model, messages, **kw):  # each agent says who it is and what it was asked to do
        system, user = messages[0]["content"], messages[-1]["content"]
        who = system.split(",")[0].replace("You are ", "")
        kind = ("combine" if "lead a panel" in system else "review" if "You review a draft" in system
                else "revise" if "Revise your draft" in system else "relay" if "step in a relay" in system else "answer")
        calls.append((who, kind, model, user))
        return iter([f"{who}:{kind}"])

    monkeypatch.setattr(Models, "chat", chat)
    for name, grounding in (("Writer", "guided"), ("Checker", "guided"), ("Analyst", "strict")):
        agents.save({"name": name, "model": "gemma4:e2b", "instructions": f"{name} does its job.",
                     "grounding": grounding, "mode": "documents", "collections": ["My code"]})
    return calls


def run_team(team_id, question="Add a docstring to haul"):
    from localrag.collection import Workspace
    events = list(Workspace.open(["My code"]).ask(question, "team:" + team_id))
    steps = [e["team_step"] for e in events if "team_step" in e]
    text = "".join(e.get("text", "") for e in events)
    return events, steps, text


def test_teams_are_checked_saved_and_deleted(team_setup):
    from localrag import teams
    with pytest.raises(teams.TeamError, match="at least two"):
        teams.save({"name": "Solo", "pattern": "panel", "members": ["writer"]})
    with pytest.raises(teams.TeamError, match="do not exist"):
        teams.save({"name": "Ghosts", "pattern": "relay", "members": ["writer", "nobody"]})
    with pytest.raises(teams.TeamError, match="exactly two"):
        teams.save({"name": "Crowd", "pattern": "review", "members": ["writer", "checker", "analyst"]})
    with pytest.raises(teams.TeamError, match="taken"):
        teams.save({"name": "Writer", "pattern": "relay", "members": ["writer", "checker"]})
    t = teams.save({"name": "Pair", "pattern": "review", "members": ["writer", "checker"], "rounds": 9})
    assert (t["id"], t["rounds"], teams.steps_planned(t)) == ("pair", 3, 7)
    assert teams.describe(t) == "Writer writes, Checker reviews, 3 rounds"
    teams.delete("pair")
    assert teams.load() == []
    with pytest.raises(teams.TeamError, match="no team"):
        teams.resolve("team:pair")


def test_a_review_team_drafts_reviews_and_revises(team_setup):
    from localrag import teams
    teams.save({"name": "Pair", "pattern": "review", "members": ["writer", "checker"], "rounds": 1})
    events, steps, text = run_team("pair")
    assert next(e["team"] for e in events if "team" in e)["steps"] == 3
    assert [(s["agent"], s["role"]) for s in steps] == [("Writer", "draft"), ("Checker", "review"), ("Writer", "revision")]
    assert text == "Writer:revise"  # only the last step streams as the answer
    kinds = [(w, k) for w, k, _, _ in team_setup]
    assert kinds == [("Writer", "answer"), ("Checker", "review"), ("Writer", "revise")]
    assert "Writer:answer" in team_setup[1][3] and "Checker:review" in team_setup[2][3]  # each step sees the last
    assert any(e.get("stage", "").startswith("Step 2 of 3: Checker") for e in events)


def test_panel_and_relay_teams(team_setup):
    from localrag import teams
    teams.save({"name": "Panel", "pattern": "panel", "members": ["analyst", "writer"], "lead": "checker"})
    _, steps, text = run_team("panel", "What is RATE?")
    assert [(s["agent"], s["role"]) for s in steps] == [("Analyst", "answer"), ("Writer", "answer"),
                                                        ("Checker", "combined answer")]
    assert text == "Checker:combine" and "### Analyst" in team_setup[-1][3]
    team_setup.clear()
    teams.save({"name": "Chain", "pattern": "relay", "members": ["analyst", "writer", "checker"]})
    _, steps, text = run_team("chain", "What is RATE?")
    assert [s["role"] for s in steps] == ["answer", "next step", "next step"] and text == "Checker:relay"
    assert "Previous step, by Writer" in team_setup[-1][3]


def test_ready_made_teams_add_the_agents_they_need(home, monkeypatch):
    from localrag import agents, teams
    team, made = teams.from_template("code-review", "gemma4:e2b")
    assert made == ["Tidy Coder", "Code Reviewer"] and team["pattern"] == "review"
    assert [agents.get(m)["template"] for m in team["members"]] == ["readable-code", "code-reviewer"]
    again, made2 = teams.from_template("code-review", "gemma4:e2b")  # reuses the agents, names the team anew
    assert made2 == [] and again["id"] != team["id"] and again["members"] == team["members"]
    panel, _ = teams.from_template("literature-panel", "gemma4:e2b")
    assert agents.get(panel["lead"])["template"] == "paper-reviewer"
