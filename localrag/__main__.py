"""Command line.

    python -m localrag                                  open the app in your browser (same as: serve)
    python -m localrag new papers                       make a collection called "papers"
    python -m localrag link papers ~/Documents/PDFs     index a folder, file or database where it is
    python -m localrag update papers                    read, chunk and embed anything new or changed
    python -m localrag ask papers "What did we find about X?"
    python -m localrag ask "papers+Maine Ocean Accounts" "X?"   ask several collections at once (join with +)
    python -m localrag ask data "Total landings by year since 2015?" --mode tables     answer with a SQL query
    python -m localrag search papers "X"                show the passages a question would retrieve
    python -m localrag tables data                      list the tables SQL questions can use
    python -m localrag sql data "SELECT count(*) FROM landings"                       your own read-only query
    python -m localrag list                             collections and their files
    python -m localrag set papers chat_model=qwen3:8b   change a setting (top_k, max_rows, embed_model ...)
"""
import argparse
import sys
import textwrap
from pathlib import Path

from . import runtime
from .collection import Collection, CollectionError, Workspace
from .models import ModelError
from .sql import SQLError, show_value


def print_table(columns, rows, more, limit=25):
    cells = [[str(c) for c in columns]] + [[show_value(v) for v in r] for r in rows[:limit]]
    widths = [min(40, max(len(r[i]) for r in cells)) for i in range(len(columns))]
    for j, r in enumerate(cells):
        print("  " + "  ".join(v[:40].ljust(w) for v, w in zip(r, widths)))
        if j == 0:
            print("  " + "  ".join("-" * w for w in widths))
    shown = min(len(rows), limit)
    if len(rows) > shown or more:
        print(f"  ... {shown} of {len(rows)}{'+' if more else ''} rows shown")


def ask(c, a):
    """Print an answer as it streams, then the query and its result, or the sources."""
    after = []
    for ev in c.ask(a.question, a.model, a.k, a.mode):
        if "text" in ev:
            print(ev["text"], end="", flush=True)
        elif "route" in ev:
            print(f"(answering from {'tables, with SQL' if ev['route'] == 'tables' else 'documents'})", flush=True)
        elif "note" in ev:
            print(f"\n(note: {ev['note']})", flush=True)
        elif "sql" in ev:
            after.append(("sql", ev))
        elif "sources" in ev:
            after.append(("sources", ev["sources"]))
    print()
    for kind, ev in after:
        if kind == "sql":
            print("\nSQL:\n" + textwrap.indent(ev["sql"], "  "))
            if "rows" in ev:
                print_table(ev["columns"], ev["rows"], ev["more"])
            else:
                print(f"  ({ev['error']})")
        else:
            print("\nSources:")
            for h in ev:
                print(f"[{h['n']}] {h['file']}{', ' + h['where'] if h['where'] else ''}")


def ollama():
    """Start Ollama (downloading it the first time) if it is not running, showing progress."""
    if runtime.running():
        return
    import threading
    import time
    t = threading.Thread(target=runtime.ensure, daemon=True)
    t.start()
    while t.is_alive():
        st = runtime.STATE
        pct = f" {100 * st['done'] // st['total']}%" if st["total"] else ""
        print(f"\r{st['message']}{pct}".ljust(70), end="", flush=True)
        time.sleep(0.5)
    print(f"\r{runtime.STATE['message']}".ljust(70))
    if runtime.STATE["state"] != "ready":
        raise ModelError(runtime.STATE["message"])


def main(argv=None):
    ap = argparse.ArgumentParser(prog="localrag", description="Blue Economy Assistant: ask questions about your own files, on your computer.",
                                 formatter_class=argparse.RawDescriptionHelpFormatter, epilog=__doc__)
    sub = ap.add_subparsers(dest="cmd")
    s = sub.add_parser("serve", help="open the app")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--no-browser", action="store_true")
    sub.add_parser("new", help="make a collection").add_argument("name")
    s = sub.add_parser("link", help="index files, folders or databases where they are")
    s.add_argument("name")
    s.add_argument("paths", nargs="+")
    s = sub.add_parser("unlink", help="stop indexing a linked path")
    s.add_argument("name")
    s.add_argument("path")
    sub.add_parser("update", help="bring the index up to date").add_argument("name")
    for cmd in ("ask", "search"):
        s = sub.add_parser(cmd, help="answer a question" if cmd == "ask" else "show what a question retrieves")
        s.add_argument("name")
        s.add_argument("question")
        s.add_argument("-k", type=int, help="how many chunks to retrieve (default 5)")
        if cmd == "ask":
            s.add_argument("--model", help="chat model (default: the collection's, else the suggested one)")
            s.add_argument("--mode", choices=["auto", "documents", "tables"], default="auto",
                           help="tables: answer with a SQL query; documents: from passages; auto: picks (default)")
    sub.add_parser("tables", help="list the tables SQL questions can use").add_argument("name")
    s = sub.add_parser("sql", help="run your own read-only SELECT over the tables")
    s.add_argument("name")
    s.add_argument("query")
    sub.add_parser("list", help="list collections").add_argument("name", nargs="?")
    s = sub.add_parser("set", help="change settings, e.g. chat_model=gemma4:e4b top_k=8")
    s.add_argument("name")
    s.add_argument("pairs", nargs="+")
    a = ap.parse_args(argv)

    try:
        if a.cmd in ("update", "search", "ask"):
            ollama()
        if a.cmd in (None, "serve"):
            from .app import serve
            serve(getattr(a, "port", 8765), not getattr(a, "no_browser", False))
        elif a.cmd == "new":
            c = Collection.create(a.name)
            print(f"Made {c.root}. Next: python -m localrag link {a.name!r} <folder>")
        elif a.cmd == "link":
            c = Collection.open(a.name)
            for p in a.paths:
                print("linked", c.link(p))
        elif a.cmd == "unlink":
            Collection.open(a.name).unlink(a.path)
        elif a.cmd == "update":
            c = Collection.open(a.name)
            last = [""]

            def progress(message, done, total):
                line = f"\r[{done}/{total}] {message}"[:110]
                print(line.ljust(len(last[0])), end="", flush=True)
                last[0] = line

            r = c.update(progress)
            print(f"\nAdded {r['added']}, updated {r['updated']}, removed {r['removed']}, unchanged {r['unchanged']} "
                  f"files; {r['chunks']} new chunks.")
            for line in r["errors"] + r["notes"]:
                print("  note:", line)
        elif a.cmd == "search":
            for h in Workspace.open(a.name.split("+")).search(a.question, a.k):
                print(f"[{h['n']}] {h['file']}{', ' + h['where'] if h['where'] else ''} (similarity {h['similarity']})")
                print(textwrap.indent(textwrap.shorten(h["text"], 400), "    "))
        elif a.cmd == "ask":
            ask(Workspace.open(a.name.split("+")), a)
        elif a.cmd == "tables":
            for t in Collection.open(a.name).tables():
                cols = ", ".join(c["name"] for c in t["info"]["columns"])
                print(f"{t['name']}  ({t['rows']:,} rows, from {Path(t['key']).name})\n    {textwrap.shorten(cols, 300)}")
        elif a.cmd == "sql":
            columns, rows, more = Collection.open(a.name).sql(a.query)
            print_table(columns, rows, more)
        elif a.cmd == "list":
            for c in [Collection.open(a.name)] if a.name else Collection.all():
                st = c.status()
                print(f"{c.name}: {len(st['files'])} files, {st['chunks']} chunks, {st['pending']} waiting for update"
                      f" (search model {st['settings']['embed_model']}, chat model "
                      f"{st['settings']['chat_model'] or 'first installed'})")
                if a.name:
                    for f in st["files"]:
                        extra = f["error"] or f["notes"]
                        print(f"  {f['state']:8} {f['chunks']:6} chunks  {f['key']}" + (f"  ({extra})" if extra else ""))
            if not a.name and not Collection.all():
                print("No collections yet. Make one: python -m localrag new <name>")
        elif a.cmd == "set":
            changes = {}
            for pair in a.pairs:
                key, _, value = pair.partition("=")
                changes[key] = int(value) if value.isdigit() else value
            Collection.open(a.name).set(**changes)
    except (CollectionError, ModelError, SQLError) as e:
        sys.exit(f"Error: {e}")


if __name__ == "__main__":
    main()
