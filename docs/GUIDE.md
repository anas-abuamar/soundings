# Soundings: the full guide

The [README](../README.md) gets you started. This guide covers everything else: setting up in detail, asking across collections, adding your own files, SQL answers, models and online services, privacy, the command line and Python, how it works, and troubleshooting.

## One command instead (Mac and Linux)

`curl -fsSL https://raw.githubusercontent.com/anas-abuamar/soundings/main/install.sh | bash` downloads the newest
Blue Economy edition into `~/Soundings/local-rag` and starts it. A download made in Terminal is not marked as coming
from the internet, so macOS shows no security warning. Run it again to start Soundings later (it does not download
again), or pass a folder: `curl -fsSL ... | SOUNDINGS_DIR=~/Documents/Soundings bash`.

## Removing Soundings

Close the app, then double-click `uninstall.command` (Mac) or `uninstall.bat` (Windows), or run `bash uninstall.sh`
(Linux), in the `local-rag` folder. It asks before each step: first the models Soundings downloads (`embeddinggemma`
and the `gemma4` sizes; Ollama keeps them in `~/.ollama/models`, shared with any other Ollama app, so answer no if
you used them before), listing any other models, which it leaves alone; then the `local-rag` folder itself, with
Python, Soundings' own Ollama, and your collections, chats and notebooks. Soundings writes nowhere else.

## Named agents

An agent is an assistant you set up for a job and give a name (Agents in the sidebar):
- **Model**: any model in the menu, a model you added yourself (a fine-tuned GGUF), or an online one.
- **Instructions**: what it does and how it answers. The templates are a starting point you can edit.
- **Answers**: *only from its collections, with citations* (like Soundings itself: for data and papers), or *its
  collections first, plus what the model knows* (for writing code or text, which is never only copying passages).
- **Answer mode**, **the collections it knows** and **passages per answer**.
- **Also make an Ollama model**: an Ollama model under the agent's name, built from its model with the instructions
  inside (no new download), for `ollama run tidy-coder` outside Soundings. It does not search your collections there.

Choose the agent in the menu at the top like a model: it also picks its collections and answer mode. SQL and Connect
answers keep their own rules; the documents answer follows the agent's instructions, and a "collections first"
agent also sees the last three turns of the chat, so "now make it shorter" works. Agents are kept in
`collections/agents.json`. **Export** writes one agent to a file (`<name>.soundings-agent.json`) with its model's
name, not the model; **Import an agent file** adds it, and says if its model still has to be downloaded.

**Agent teams.** On the Agents page, under **Teams**, make a team of two to five agents, or a ready-made one (it
adds the agents it needs, on the model you pick). A team is chosen in the menu like a model, and works in one of three
ways:
- **Panel**: each member answers the question its own way (its model, instructions and collections, through the
  usual documents, SQL or Connect answer); the lead then combines the answers, saying where they agree and differ.
- **Relay**: the first member answers; each next one takes the previous one's work and does its own step with it
  (for example, the data analyst finds the numbers and the plain-language writer explains them).
- **Writer and reviewer**: the writer drafts, the reviewer critiques, the writer revises; one to three rounds.
The answer shows a box with each finished step (open one to read it, with its sources or query); the last step is the
answer below it, and the chat keeps them all. Steps run one after another: a team of three on a laptop without a
graphics card takes 10 to 20 minutes. Teams are kept in `collections/teams.json`.

**Code as knowledge.** Collections read source code (`.py`, `.R`, `.jl`, `.js`, `.ts`, `.java`, `.c`, `.cpp`,
`.go`, `.rs`, `.sql`, `.sh`, `.yaml`, `.toml`, `.Rmd`, `.qmd` and more) and Jupyter notebooks. A file becomes one
passage per top-level function or class (with the comments just above it), plus the lines before the first one;
long stretches are cut into windows of about 60 lines. Passages keep their indentation and are labelled with their
line numbers. Link a project folder (hidden folders, `node_modules`, `__pycache__` and virtual environments are
skipped) and **Update index** after changes.

## Two common questions

**Why search the files instead of giving the model everything?** Everything would not fit, and it would be slow and less accurate. The Maine data's documentation alone is about 350,000 tokens (the word-pieces a model reads), and the data itself is 176 MB, far more than any model can read at once. On a laptop the default model reads about 40 tokens a second, so reading just the documentation for every question would take over two hours. Instead Soundings searches first and gives the model only the five most relevant passages, about a page, while the app itself does the arithmetic over the full tables. Models also answer better from a few relevant passages than from a huge pile, and you can see exactly which passages an answer used. New files only need adding to the search index: no retraining.

**How do the models here compare with the best models?** The default model, gemma4:e2b, is small enough to run on a laptop without a graphics card: a few billion parameters in a 4.6 GB download. The leading models from Anthropic, OpenAI and Google are many times larger, run in data centres, and are much better at reasoning, at writing database queries and code, and at following long instructions. In our tests the small model explained the data well when the app did the maths, but often wrote the wrong query for numbers questions. The trade-off: a local model is free, private and works offline; a leading model is smarter and faster, but costs a few cents a question and sees your questions and the passages found for them. Soundings lets you choose: a bigger local model on the Models page, or an online model with your own key, for all questions or for one agent.

## Setting up, step by step

**Get it.** Download the newest `soundings-<version>-blue-economy.zip` (or `soundings-<version>.zip`, the program
alone) from the [Releases page](https://github.com/anas-abuamar/soundings/releases/latest), under **Assets**. Unzip it anywhere you keep programs or documents (not inside a
cloud-synced folder, because the indexes can be large and change often). You get a folder called `local-rag`.

1. **Double-click `start.command`** (Mac), `start.bat` (Windows) or run `./start.sh` (Linux).
   The first time it sets up Python and four small packages inside this folder (a minute or two), then opens the
   app in your browser. On a Mac the first double-click may be blocked, because the file came from the internet:
   right-click `start.command`, choose **Open**, then **Open** again. On macOS 15 (Sequoia) or later there is no
   such choice: click **Done**, open **System Settings → Privacy & Security**, scroll down and click **Open Anyway**
   next to `start.command`. On Windows choose **More info**, then **Run anyway**. Only the first time.
2. **Wait for the one-time setup.** Everything the assistant needs downloads by itself, one item after another,
   with a checklist at the top of the page; there is nothing to click. Keep the page open.
   - **Ollama**, which runs the models. If you already use Ollama, the app uses yours. If this computer has none,
     the app downloads the official build from GitHub into this folder (`.ollama/`) and checks it against its
     published checksum: 187 MB on a Mac, 1.6 GB on Windows (it includes the graphics-card drivers). Nothing is
     installed system-wide. On Linux, install Ollama first: `curl -fsSL https://ollama.com/install.sh | sh`.
   - **The search model** (`embeddinggemma`, 620 MB) and **a chat model that suits your computer** (4.6 GB on
     most laptops, up to 19 GB on a large Apple-silicon Mac; see [Which model](#which-model-on-which-computer)).

   Rather not download a language model? Click **Use an online service instead** in the checklist (see
   [An online service](#an-online-service-instead-of-a-model-on-this-computer)): then only the search model
   comes down. It checks for free disk space before it starts. On a fast connection it all takes a few minutes (in a test in
   December 2026, the 5.2 GB of models took 3.5 minutes). If your own Ollama is too old for these models, and the app
   started it, the app switches to its own newer copy by itself.

![The one-time setup: Ollama and the search model are done, the language model is downloading](screenshots/setup.png)

Then ask. A new chat starts on **Maine Blue Economy** (the ocean accounts and the Gulf of Maine water), already
indexed; the **Maine data library** (the Gilded Trap library's series) is the other ready-made collection, which you can
add with **+**: try one of the starter questions.
- **Your own files:** open **Knowledge** in the sidebar and **make a collection**, one per project ("Lobster
  papers", "Survey data"). Drop files on it, or type the path of a folder or database to read it where it is,
  then click **Update index**.
- **Pick what to ask about** with the chips above the message box: click **+** or type `#` to add a collection,
  **×** to drop one. Ask several at once and their passages are ranked together; each source says which
  collection it came from. Click a citation number to read the passage.
- **Numbers** ("lobster value by year since 2010") are answered with a SQL query over the tables, shown with its
  result as a **chart** or a **table**.
- **Questions across fields** ("How do Gulf of Maine bottom temperatures relate to Maine lobster landings?",
  "Is the NAO linked to Gulf of Maine heatwaves?") are answered by **Connect**. It finds the two series in the
  database, turns each into one value per year, lines them up and works out how closely they move together: the
  yearly values, the year-to-year changes (which take out a trend both share), and with one shifted by up to ten
  years (a delayed response). The two series are drawn one above the other, each on its own scale, with the
  figures, the database's own cautions for both (breaks, suppression, definitions) and an explanation that cites
  the dataset documents. The arithmetic is done by the app, not the model, so the figures can be trusted; whether
  one thing drives the other is for you to judge. **Use another series…** swaps either side for a runner-up
  (another place, source or measure). Auto uses Connect for questions such as "how does X relate to Y", "X vs Y"
  or "the effect of X on Y"; pick **Connect** above the message box to always use it. It needs a database laid
  out as a `series` table and an `observations` table (series id, year, value), as the Maine Blue Economy database is.
- **Tools** (next to the paperclip) **summarizes** a paper, puts several in **a table** of aims, data, methods,
  findings and limits, or **compares** them.
- **Keep what matters:** the bookmark under an answer saves it, with its sources, query and chart, to a
  **notebook**. Add your own notes there, reorder them, and export the notebook to **Word** or **Markdown**.
- The paperclip (or dropping files onto the chat) adds files to the first chosen collection and indexes them
  straight away. **Stop** ends an answer early. Past chats stay in the sidebar, where you can rename or delete
  them.

To stop the app, close the terminal window it opened (or press Ctrl+C in it).

**The look.** The app wears Bigelow Laboratory's logo and colours (navy for headings, sky blue for highlights,
DIN-style headings: DIN Alternate on a Mac, Bahnschrift on Windows), in light and dark. Word exports start with
the Bigelow wordmark. The logos in `localrag/web/brand/` belong to Bigelow Laboratory and are not covered by the
code's MIT licence.

**The name.** Soundings are the depth measurements sailors take to find their way, and a sounding board is where
you try out ideas. The app is called Soundings, and so is the chat model it recommends (the `gemma4` family) in
the menu at the top; point at the name to see the model. With several sizes installed, they are labelled Fast
(`e2b`), Balanced (`e4b`) and Thorough (`26b`). Other models are listed under their own names, online ones marked
"online". The Blue Economy edition is Soundings plus the Maine Blue Economy database. The
folder, the download files and the code keep the technical name `local-rag`, so upgrades and links keep working.
The GitHub repository was first called `local-rag`, then `blue-economy-assistant`; links to those names forward
here.

**Updating to a new version:** from 0.7.0 on, the app checks GitHub when it starts (at most every six hours) and
offers a newer version in a banner; **Update now** downloads it, moves the current program files into
`.update/previous/`, puts the new ones in place and restarts (on Windows, start it again yourself). It keeps
`collections/` (your collections, chats, notebooks, agents and online-service key), `.venv`, `.uv` and `.ollama`, and
the models; the ready-made Maine collections are replaced by the new version's. **Models → Updates** checks by hand
and **undoes the last update**. A git checkout is never updated this way. By hand, or from a version before 0.7.0:
unzip the new version next to the old one, then move your own collections, plus `chats.sqlite` and
`notebooks.sqlite`, from the old folder's `collections` folder into the new one (keep the new
Maine Blue Economy folder: it is a newer build; an old Maine Ocean Accounts folder from version 0.5 or earlier can be
deleted). Your indexes, chats and notebooks come with them; nothing
needs re-indexing unless the release notes say so. The models stay where Ollama keeps them and are not downloaded
again.

---

## Working like a co-scientist

**Ask across collections.** A chat can ask about any number of collections. Search ranks the passages of all of
them together (by meaning and by words, then merged), and SQL questions see every table of every chosen
collection. A database that sits in two collections is offered once; two different files that would get the
same table name are told apart (`ocean_accounts` and `ocean_accounts_2`).

**Charts.** A query result with a year or date column and number columns is drawn as a line chart (up to four
lines, from one column each or one per group); a category column with numbers, up to 30 rows, as a bar chart.
Hover for values; the **Table** tab shows every value. Charts have one axis only: a column on a much smaller scale
is left to the table, with a note saying so.

**Paper tools** (the **Tools** button). A laptop model cannot read a whole paper quickly, so each tool reads a
chosen part of it: the opening passages, then the passages closest to its aim, data, methods, findings and
limitations, about 8,000 characters for a summary and 5,000 per paper for a table. The answer says how many
passages it read and lists them as numbered sources, like any answer.
- **Summarize a document:** one sentence, the question, data and methods, 3 to 5 findings with their numbers,
  limitations.
- **Make a table of several:** one row per document, five columns.
- **Compare documents:** that table, then where they agree, where they differ and what none of them covers.
On the 2018 Intel MacBook Pro, expect about a minute per document.

**Notebooks** (sidebar). The bookmark under an answer copies it into a notebook with its question, sources, query,
result and chart, so it stays even if the chat is deleted. Write your own notes in Markdown, edit any note,
reorder them, and export the notebook as **Word** (`.docx`: headings, lists, tables, the SQL and its result, the
charts as pictures, a source list under each answer) or **Markdown** (the charts embedded as pictures).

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
- **Auto** (default): SQL for number questions when your collections have tables, passages for everything else.
  A total, an average, a count or a trend over years ("from 2010 to 2020", "by year") always tries SQL first;
  other number words ("most", "in 2016") try SQL only when search also finds table passages. If the tables cannot
  answer, it says so and answers from passages.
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

It is not always right. Asked "What was the total value of Maine lobster landings in 2016?", the same model
summed every landings series for 2016, lobster or not ($114,728), instead of the lobster value series. The
query showed the mistake at a glance. With a small model, name the measure the way the data does ("lobster
landed value"), and check the `WHERE` line. A bigger chat model (on an Apple-silicon Mac) writes better joins.

---

## Which model, on which computer

Two models run on your computer: a small **search model** (`embeddinggemma`) that turns text into vectors, and a
**chat model** that writes the answers, shown in the app as Soundings. The app suggests a chat
model that fits your memory; you can switch in the menu at the top.

| your computer | chat model | download |
|---|---|---|
| Apple-silicon Mac (M1 to M4) with 32 GB or more | `gemma4:26b` | 16 to 19 GB |
| Apple-silicon Mac with 16 GB | `gemma4:e4b` | 6.6 to 9.5 GB |
| Intel Mac, Windows or Linux laptop without a big graphics card, or 8 GB of memory | `gemma4:e2b` | 4.6 GB (up to 7.5 GB on an Apple-silicon Mac) |

Ollama keeps two builds of each of these models: one for llama.cpp, which every computer can run, and one for MLX,
Apple's own engine. An Apple-silicon Mac may get the MLX build, hence the ranges.

A PC with an NVIDIA card with 16 GB or more can run the bigger models too.

### Choosing and adding models

Open **Models** in the sidebar (or **Manage models…** at the bottom of the model menu):

- **On this computer** lists every model Ollama has, with its size. **Use** makes a chat model the one that answers;
  the trash button removes a model to free its space. The search model your collections use cannot be removed.
- **Download another**: the assistant's other sizes (Fast `gemma4:e2b`, Balanced `gemma4:e4b`, Thorough
  `gemma4:26b`), marked by whether they suit this computer, or **any model by name**: one from
  [ollama.com/library](https://ollama.com/library) (`qwen3:8b`), or a GGUF model from Hugging Face
  (`hf.co/<user>/<repository>`, optionally with `:<quantization>`).
- **Your own model**: give the full path of a `.gguf` file, such as a model you fine-tuned, and a name. Ollama
  keeps its own copy (so you need its size in free space once more), and the model appears in the menu. Most
  fine-tuning tools can save GGUF; llama.cpp's `convert_hf_to_gguf.py` turns a Hugging Face model into one.

Every chat model downloaded or added this way shows in the menu at the top: the assistant's own sizes as **Blue
Economy Assistant · Fast / Balanced / Thorough**, the rest under **Other models on this computer**. The app's
prompts were written and tested with `gemma4`; other models work, but check their answers before you rely on them.

![The Models page: the models on this computer, an online service, the assistant's three sizes, any model by name, and your own model file](screenshots/models.png)

### An online service instead of a model on this computer

A computer that is too slow for a language model, or has no room for one, can have an online service write the
answers, with your own API key. On the **Models** page, under **Online service**, pick the service (OpenAI,
Google Gemini, Anthropic Claude, OpenRouter, or **Other** for anything that speaks the OpenAI API, such as Groq,
Mistral or a lab server running vLLM), paste your API key and click **Save**. The app checks the key and lists the
service's models; pick one and **Save** again. It appears in the menu at the top under **Online**, next to the
models on this computer, and you can switch between them per question.

![The Online service card on the Models page: service, address, API key and model](screenshots/online.png)

- **What leaves the computer:** each question, and the passages or table rows found for it, go to the service,
  which may keep or charge for them under its own terms. Your files, the index and the search model stay here, so
  Ollama and the 620 MB search model are still needed. The line under the app's name says **Answers from
  <service>** while an online model is chosen.
- **What never leaves:** a collection marked **Keep on this computer** (in its Settings) is never sent; asking it
  with an online model is refused. The ready-made Maine Blue Economy collection holds public data only, so it is
  not marked; mark it yourself if you prefer.
- **The key** is kept in `collections/online.json`, readable only by your user account, and is never shown again
  (only its last four characters). Or set `LOCALRAG_ONLINE_KEY` in the environment instead. **Forget this service**
  deletes it.
- **Command line:** `./rag ask papers "X?" --model online:<model>`.
- Only an OpenAI-compatible service on this computer has been tried so far (December 2026); the app retries
  without settings a service refuses (temperature, `max_tokens`, JSON schemas), but a real service may still
  behave differently: report one that does.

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
- The models run in Ollama on this computer. Your files, questions and answers do not leave it, unless you choose
  an online model: then each question, with the passages or table rows found for it, goes to that service (see
  [An online service](#an-online-service-instead-of-a-model-on-this-computer)). Collections marked **Keep on this
  computer** are never sent.
- Each collection is one folder in `collections/`: `files/` (copies of dropped files), `index.sqlite` (the
  passages and their vectors) and `settings.json`. **The index contains the text of your files**, so treat it
  like the files themselves. Deleting a collection in the app deletes that folder; linked folders and databases
  are never changed.
- Chats are kept in `collections/chats.sqlite`, and notebooks in `collections/notebooks.sqlite`, with the
  passages and query results each answer used. Delete a chat or a notebook in the app to remove it.
- The only downloads are the ones you see: uv and Python on first start, Ollama from its official GitHub release
  if you have none (checked against its published SHA-256), and the models from Ollama's library.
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
./rag ask "papers+Maine Blue Economy" "What do the papers and the database say about lobster value since 2010?"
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
| search | `collection.search` | ranks passages by meaning (vectors) and by exact words (SQLite FTS5), across all the chosen collections, then merges the two rankings (reciprocal rank fusion). Words catch codes, names and numbers that vectors miss |
| answer | `Workspace.ask` | gives the chat model the 5 best passages, numbered, and tells it to answer only from them, cite them, and say so when they do not contain the answer. A `Workspace` is one or more collections asked as one |
| tables | `localrag/sql.py` | at index time, describes every table (columns, types, ranges, short value lists); at question time, picks tables, writes and checks the SQL, runs it in the sandbox |
| chats | `localrag/chats.py`, `Workspace.condense` | saves each chat; rewrites a follow-up into a standalone question before searching |
| paper tools | `localrag/papers.py` | picks a paper's passages (opening, then closest to aim, data, methods, findings, limits), asks for a summary or for JSON of five fields, builds the table, compares |
| connect | `localrag/connect.py` | splits "how does X relate to Y", finds each in the series catalog (keyword search with synonyms, the place named or the whole state first), makes one value per year, and computes r for the yearly values, the year-to-year changes and shifts of up to ten years; cautions from the database's landmines |
| notebooks | `localrag/notebooks.py`, `localrag/docx.py` | saved answers and notes; Markdown export, and a Word writer that needs no extra package |
| Ollama | `localrag/runtime.py` | finds or starts Ollama, or downloads the pinned official build (0.40.13) into `.ollama/` and checks its SHA-256 |
| app | `localrag/app.py`, `localrag/web/index.html` | a small local web server and one page, no outside libraries: chats in a sidebar, a message box with the collection picker and answer mode, a Knowledge page for files and indexes. Stop cuts the connection to Ollama, so the model stops working on an answer nobody will read |

Only new or changed files are re-read (the index keeps each file's size, date and checksum). Changing the search
model rebuilds the index, because vectors from different models cannot be compared.

**Another model server.** For an online service with a key, use the Models page (above). LM Studio or a
llama.cpp server on this computer works too, for search and answers: set `"server": "openai"` and
`"base_url": "http://localhost:1234"` in the collection's `settings.json`.

**Tests:** `uv run pytest -q` (about 12 s; a fake model stands in for Ollama).

**Making a release:** bump `version` in `pyproject.toml` and `uv.lock`, run the tests, then:
- `dev/package.sh` writes `../dist/soundings-<version>.zip`, the program only.
- `dev/package.sh --lab` writes `../dist/soundings-<version>-blue-economy.zip`, the program plus the ready-made Maine
  Blue Economy collection. It builds that collection first, if `build/pack` does not have it, with
  `dev/build_ocean_pack.py` from `../maine-ocean-accounts-db` (it reuses vectors from an index you already have,
  so it takes seconds instead of ten minutes).
Neither zip holds your own collections, chats, notebooks, `.venv`, `.ollama`, caches or git history. Attach both,
and the data download from `../maine-ocean-accounts-db` (`build/make_zip.py`), to the GitHub release.

---

## Troubleshooting

| you see | do this |
|---|---|
| "The setup stopped": not enough free disk space | free up the space it names, then click **Try again**. The models are kept in `~/.ollama/models` |
| "needs a newer Ollama than the one on this computer" | your own Ollama is too old for the model. Update it from ollama.com/download (the Ollama app can update itself from its menu), then click **Try again** |
| red bar "Ollama is not running" | click **Try again**. If it still fails, the bar says why: no internet for the first download, or (on Linux) Ollama is not installed. You can also open the Ollama app yourself |
| the Ollama download is slow on Windows | it is 1.6 GB once (it includes graphics-card drivers). If you already have Ollama installed, the app uses it instead |
| a file marked **problem** | the note under it says why: often a password-protected or damaged file |
| "little or no text found" on a PDF | it is a scan; run OCR on it first |
| a SQL answer looks wrong | open "SQL query" under the result and check the filters; ask again naming the table or column, or switch to **Tables (SQL)** / **Documents** |
| a number question was answered from documents | switch the mode to **Tables (SQL)**, or name the years or say "total" or "by year" |
| answers say "I could not find this in your files" | try the words your documents use; in Knowledge, open the collection's **Settings** and raise "Passages per answer" to 8; check the file is marked **indexed** |
| answers are slow | use a smaller chat model, or lower "Passages per answer" to 3 |
| `start.bat` stops with an error on Windows | the Windows launcher has not been tried on a Windows PC yet. Fallback: install uv (docs.astral.sh/uv), then in this folder run `uv sync` and `uv run python -m localrag` |
| the app does not open | the terminal window shows the address, usually `http://127.0.0.1:8765/`; open it in your browser |
