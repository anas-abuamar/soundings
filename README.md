# Local RAG

Ask questions about your own PDFs, documents, spreadsheets and databases, and get answers with citations,
from an AI model that runs **on your computer**. Nothing is uploaded and nobody has to hand their data over:
each person builds their own private search index from their own files, in a few clicks.

```
 your files ──► split into short passages ──► each passage becomes a vector ──► index (one file per collection)
                                                                                     │
 your question ──► vector + keywords ──► the 5 closest passages ──► local model writes the answer, citing [1]…[5]

 a how-much question ──► the best-matching tables ──► local model writes one SQL query ──► run read-only
                                                                     ──► the query, its result, and the answer
```

Version 0.2.0 (November 2026). Mac, Windows and Linux.

"RAG" means retrieval-augmented generation: the model looks your passages up before it answers, instead of
answering from memory. Nothing is trained or fine-tuned. Adding a file only adds it to the search index, so a
new file can be asked about right after the index update.

---

## Start in three steps

Unzip `local-rag-0.2.0.zip` anywhere you keep programs or documents (not inside a cloud-synced folder, because
the indexes can be large and change often). You get a folder called `local-rag`.

1. **Install Ollama**, which runs the AI models: [ollama.com/download](https://ollama.com/download) (free, Mac,
   Windows, Linux). Open it once.
2. **Double-click `start.command`** (Mac), `start.bat` (Windows) or run `./start.sh` (Linux).
   The first time it sets up Python and four small packages inside this folder (a minute or two), then opens the
   app in your browser. On a Mac the first double-click may be blocked: right-click `start.command`, choose
   **Open**, then **Open** again. On Windows choose **More info**, then **Run anyway**.
3. **In the app:**
   - If a yellow bar offers to **download the search model** (`embeddinggemma`, 620 MB) or a **chat model**, click
     it. This happens once.
   - Open **Knowledge** in the sidebar and **make a collection**, one per project ("Lobster papers", "Survey
     data"). Drop files on it, or type the path of a folder or database to read it where it is, then click
     **Update index**.
   - Click **New chat** and ask. The chip above the message box shows which collection you are asking about; click
     it, or type `#` in the message, to pick another. Click a citation number to read the passage it came from.
     Questions about numbers in your tables ("total landings by year since 2015") are answered with a SQL query,
     shown with its result.
   - The paperclip (or dropping files onto the chat) adds files to the current collection and indexes them
     straight away. **Stop** ends an answer early. Past chats stay in the sidebar, where you can rename or delete
     them.

To stop the app, close the terminal window it opened (or press Ctrl+C in it).

**Updating to a new version:** unzip the new version next to the old one, then move the old folder's `collections`
folder into the new one. Your indexes and added files come with it; nothing needs re-indexing unless the release
notes say so.

---

## What you can add

| kind | files | how it is read |
|---|---|---|
| documents | PDF, Word (`.docx`), PowerPoint (`.pptx`), text, Markdown, HTML, LaTeX | text split into passages of about 1,000 characters; PDFs keep page numbers, slides keep slide numbers |
| tables | CSV, TSV, Excel (`.xlsx`), Parquet | each row becomes a line like `year: 2016; landings_mlbs: 132.6`, about a dozen rows per passage |
| databases | SQLite (`.sqlite`, `.db`), DuckDB (`.duckdb`) | every table and view is read like a table above; the database is opened read-only |

**Two ways to add:**
- **Drop files** on the app. They are *copied* into the collection, so the collection is self-contained and can be
  zipped and shared.
- **Link a path** (a folder, a single file or a database). It is read *where it is*: nothing is copied, sub-folders
  are included, and new, changed or deleted files are picked up at the next **Update index**. Use this for big
  folders and for data that keeps changing.

**What works well, and what does not:**
- Questions whose answer is written somewhere: "What did the 2011 paper predict about…?", "Which datasets cover
  sea surface temperature?", "What was the 2016 value in the landings table?"
- **Scanned PDFs** have no text layer. The app flags them; run them through OCR first (for example Adobe Acrobat's
  "Recognize text", or the free `ocrmypdf`).
- **Big tables** are answered with SQL (next section). For search, a table over 10,000 rows is only described (its
  columns and first 30 rows), because embedding millions of rows would take hours on a laptop. Raise the limit
  under the collection's **Settings** (in Knowledge) if you want more rows findable by search.
- **Follow-up questions work.** In a chat, "and in 2019?" or "what about Hancock?" is first rewritten into a
  standalone question using the last few answers; the rewrite is shown as "Searched for" under the answer. That
  costs one short extra model call (about 10 s on a laptop without a GPU), so a question that names everything
  it needs is a little faster.

---

## Questions about numbers: SQL mode

Search finds passages; it cannot add up a column. So for questions like *how much, how many, total, average,
trend, top 5, above 100, in 2016*, the app answers from your tables instead:

1. It picks the few tables that fit the question best: the question's words in table and column names and in the
   data itself, years that fall inside a year column, and which tables search ranked highly.
2. It shows the model those tables (columns, types, ranges, one row, and values that contain the question's words,
   such as `'E03/lobster/ME/value_usd'` for "lobster value") and asks for **one SQL query**.
3. It runs the query, read-only, and shows you **the query and its result table**, then the model explains the
   result in a sentence. If the query fails, the error goes back to the model once to fix it.

Pick where answers come from with the switch above the message box:
- **Auto** (default): SQL for number questions when your collection has tables, passages for everything else. If
  the tables cannot answer, it says so and answers from passages.
- **Documents**: always passages, with citations.
- **Tables (SQL)**: always a query.

Every table in a CSV, TSV, Parquet, Excel, SQLite or DuckDB file can be queried, at any size: SQL reads the whole
table, not the 10,000-row search sample. Each collection's page in Knowledge lists them under "tables can answer questions with SQL".

**Safe by design.** Each question gets a throwaway in-memory DuckDB that holds only views of the chosen tables.
Your files are opened read-only, every other file on the computer is blocked, the settings are locked, only a
single `SELECT` is accepted, and a query stops after 60 seconds. SQLite and Excel tables are copied once, at index
time, into `collections/<name>/tables.duckdb`, because DuckDB cannot read them without downloading an extension.

**Check the query.** A small model can join the wrong table or filter too narrowly, and it says the result
confidently either way. The query is always shown so you can check it; you can also run your own:
`./rag sql <collection> "SELECT ..."`.

Measured on the 2018 Intel MacBook Pro with `gemma4:e2b` and the ocean-accounts DuckDB (13 tables, 1.5 million
observations): five questions about the data all got a correct query, checked by hand. They included a join from
observations to series on the right series id ("Maine's total lobster landed value in 2016": 540,414,530), yearly
totals for 2014 to 2018, a count of storms above 100 knots, the top 3 datasets by series, and the landmines rated
Critical. Each took 37 to 85 s: the model reads the table descriptions, writes a query, then explains the result.
A question the tables cannot answer, forced into **Tables (SQL)**, got a pointless query that found nothing, and
the app said it could not answer from the tables.

---

## Which model, on which computer

Two models run on your computer: a small **search model** (`embeddinggemma`) that turns text into vectors, and a
**chat model** that writes the answers. The app suggests a chat model that fits your memory; you can switch in the
menu at the top.

| your computer | chat model | download |
|---|---|---|
| Apple-silicon Mac (M1 to M4) with 32 GB or more | `gemma4:26b` | 19 GB |
| Apple-silicon Mac with 16 GB | `gemma4:e4b` | 6.6 GB |
| Intel Mac, Windows or Linux laptop without a big graphics card, or 8 GB of memory | `gemma4:e2b` | 4.6 GB |

A PC with an NVIDIA card with 16 GB or more can run the bigger models too. Download any other model with
`ollama pull <name>`; it appears in the menu.

**Speed, measured on a 2018 Intel MacBook Pro (6-core i7, 32 GB, no usable GPU)**, the slowest kind of machine
this is meant for:

| step | speed |
|---|---|
| indexing prose (`embeddinggemma`) | about 2.6 passages per second: a 20-page paper in about 25 s |
| indexing a real mix | 87 Markdown catalog cards, a Word file, a PDF and a 24 MB DuckDB (12 tables): 1,072 passages in 11.5 minutes. Database rows full of numbers and codes are slower than prose |
| an answer with `gemma4:e2b` | usually 40 to 60 s in all, most of it spent reading the five passages |
| an answer with `qwen3:8b` | 3 to 4 minutes (too slow without a GPU) |

Indexing happens once per file; after that only new or changed files are read. An Apple-silicon Mac is many times
faster at both steps.

---

## Privacy

- The app listens only to this computer (`127.0.0.1`), and each start makes a random key that only its own page
  knows, so other websites open in your browser cannot reach it.
- The models run in Ollama on this computer. Your files, questions and answers do not leave it.
- Each collection is one folder in `collections/`: `files/` (copies of dropped files), `index.sqlite` (the
  passages and their vectors) and `settings.json`. **The index contains the text of your files**, so treat it
  like the files themselves. Deleting a collection in the app deletes that folder; linked folders and databases
  are never changed.
- Chats are kept in `collections/chats.sqlite`, with the passages and query results each answer used. Delete a
  chat from the sidebar to remove it.
- To share a collection, drop its files in (so they are copied) and zip its folder. Someone who unzips it into
  their own `collections/` can ask questions straight away.

---

## Command line and Python

Mac and Linux use `./rag`; on Windows use `rag` (the `rag.bat` file) in a Command Prompt opened in this folder.

```bash
./rag new papers
```

```bash
./rag link papers ~/Documents/Papers ~/Data/survey.duckdb
```

```bash
./rag update papers
```

```bash
./rag ask papers "What did Steneck et al. predict for lobster landings?"
```

```bash
./rag search papers "bait costs"
```

```bash
./rag ask data "Total lobster landings by year since 2015?" --mode tables
```

```bash
./rag tables data
```

```bash
./rag sql data "SELECT year, sum(value) FROM ocean_accounts.observations GROUP BY year ORDER BY year"
```

`./rag list` shows collections; `./rag list papers` shows each file's state and any problems.
`./rag set papers chat_model=gemma4:e4b top_k=8` changes settings.

From Python (a notebook, a script):

```python
import sys; sys.path.insert(0, "/path/to/local-rag")
from localrag import Collection

c = Collection.open("papers")        # or Collection.create("papers")
c.link("~/Documents/Papers")
c.update()                            # prints nothing; returns a report of what changed
print(c.answer("What did Steneck et al. predict for lobster landings?"))
print(c.answer("Total lobster value by year since 2015?", mode="tables"))   # the answer, the query, the result
hits = c.search("bait costs", k=10)   # just the passages, no model answer
columns, rows, more = c.sql("SELECT count(*) FROM landings")             # your own read-only query
for event in c.ask("..."):            # what the app streams: stage, route, sources or sql, text
    print(event)
```

---

## How it works, and where to change it

| step | file | what it does |
|---|---|---|
| read | `localrag/readers.py` | one reader per file type; add a type by writing a reader and adding it to `READERS` |
| split | `readers.split` | about 1,000 characters per passage, at paragraph then sentence breaks, 150 characters of overlap |
| embed | `localrag/models.py` | sends passages to Ollama's `/api/embed`, with the prefixes each search model was trained with |
| store | `localrag/collection.py` | SQLite: passages, one vector per passage, and a full-text (keyword) index |
| search | `Collection.search` | ranks passages by meaning (vectors) and by exact words (SQLite FTS5), then merges the two rankings (reciprocal rank fusion). Words catch codes, names and numbers that vectors miss |
| answer | `Collection.ask` | gives the chat model the 5 best passages, numbered, and tells it to answer only from them, cite them, and say so when they do not contain the answer |
| tables | `localrag/sql.py` | at index time, describes every table (columns, types, ranges, short value lists); at question time, picks tables, writes and checks the SQL, runs it in the sandbox |
| chats | `localrag/chats.py`, `Collection.condense` | saves each chat; rewrites a follow-up into a standalone question before searching |
| app | `localrag/app.py`, `localrag/web/index.html` | a small local web server and one page, no outside libraries: chats in a sidebar, a message box with the collection picker and answer mode, a Knowledge page for files and indexes. Stop cuts the connection to Ollama, so the model stops working on an answer nobody will read |

Only new or changed files are re-read (the index keeps each file's size, date and checksum). Changing the search
model rebuilds the index, because vectors from different models cannot be compared.

**Another model server.** LM Studio or a llama.cpp server works too: set `"server": "openai"` and
`"base_url": "http://localhost:1234"` in the collection's `settings.json`.

**Tests:** `uv run pytest -q` (about 8 s; a fake model stands in for Ollama).

**Making a release:** bump `version` in `pyproject.toml`, run the tests, then `./package.sh`. It writes
`../dist/local-rag-<version>.zip` with the program only: never your `collections`, `.venv` or caches.

---

## Troubleshooting

| you see | do this |
|---|---|
| red bar "Ollama is not running" | open the Ollama app (Mac: Applications; Windows: Start menu), then **Check again** |
| a file marked **problem** | the note under it says why: often a password-protected or damaged file |
| "little or no text found" on a PDF | it is a scan; run OCR on it first |
| a SQL answer looks wrong | open "SQL query and result" under the answer and check the filters; ask again naming the table or column, or switch to **Tables (SQL)** / **Documents** |
| answers say "I could not find this in your files" | try the words your documents use; in Knowledge, open the collection's **Settings** and raise "Passages per answer" to 8; check the file is marked **indexed** |
| answers are slow | use a smaller chat model, or lower "Passages per answer" to 3 |
| `start.bat` stops with an error on Windows | the Windows launcher has not been tried on a Windows PC yet. Fallback: install uv (docs.astral.sh/uv), then in this folder run `uv sync` and `uv run python -m localrag` |
| the app does not open | the terminal window shows the address, usually `http://127.0.0.1:8765/`; open it in your browser |
