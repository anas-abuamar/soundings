"""The web app: a small server on this computer only (127.0.0.1) plus one page, web/index.html.

Nothing here talks to the internet. The page talks to this server; this server talks to the model server
(Ollama) on the same computer. Each start makes a random key that only the page knows, so other websites open
in your browser cannot use the server.
"""
import json
import select
import secrets
import socket
import threading
import traceback
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import papers, runtime
from .chats import ChatStore
from .collection import DEFAULTS, Collection, CollectionError, Workspace
from .models import CancelScope, ModelError, Models, is_embed_model, ram_gb, recommended_chat_model
from .notebooks import NotebookStore, decode_images

PAGE = Path(__file__).with_name("web") / "index.html"
BRAND = Path(__file__).with_name("web") / "brand"  # Bigelow Laboratory's logos, for this lab's own use
TOKEN = secrets.token_urlsafe(24)
JOBS = {}    # collection name -> index update progress
PULLS = {}   # model name -> download progress


def _models():
    return Models(DEFAULTS["server"], DEFAULTS["base_url"] or None)


def run_update(c):
    job = JOBS[c.name] = {"state": "running", "message": "Starting", "done": 0, "total": 0, "stop": False}

    def progress(message, done, total):
        job.update(message=message, done=done, total=total)

    try:
        job["report"] = c.update(progress, stop=lambda: job["stop"])
        job["state"] = "stopped" if job["stop"] else "done"
    except (ModelError, CollectionError) as e:
        job.update(state="error", message=str(e))
    except Exception as e:
        traceback.print_exc()
        job.update(state="error", message=f"Unexpected error: {e}")


def run_pull(model):
    job = PULLS[model] = {"state": "running", "completed": 0, "total": 0, "status": "starting"}
    try:
        for completed, total, status in _models().pull(model):
            job.update(completed=completed or job["completed"], total=total or job["total"], status=status)
        job["state"] = "done"
    except Exception as e:
        job.update(state="error", status=str(e))


class Handler(BaseHTTPRequestHandler):
    server_version = "LocalRAG"

    def log_message(self, fmt, *args):  # keep the terminal quiet
        pass

    # -- helpers ------------------------------------------------------------------------------------------------
    def send_json(self, obj, status=200):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def body_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    def allowed(self):
        port = self.server.server_address[1]
        if self.headers.get("Host") not in (f"127.0.0.1:{port}", f"localhost:{port}"):
            return False
        if self.path in ("/", "/index.html") or self.path.startswith("/brand/"):  # the page and its logos
            return True
        return secrets.compare_digest(self.headers.get("X-Token", ""), TOKEN)

    def route(self):
        parsed = urllib.parse.urlparse(self.path)
        parts = [urllib.parse.unquote(p) for p in parsed.path.strip("/").split("/") if p]
        return parts, urllib.parse.parse_qs(parsed.query)

    # -- GET ----------------------------------------------------------------------------------------------------
    def do_GET(self):
        if not self.allowed():
            return self.send_json({"error": "forbidden"}, 403)
        parts, query = self.route()
        try:
            if parts in ([], ["index.html"]):
                body = PAGE.read_text().replace("__TOKEN__", TOKEN).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return self.wfile.write(body)
            if len(parts) == 2 and parts[0] == "brand":
                image = {p.name: p for p in BRAND.glob("*.png")}.get(parts[1])
                if image is None:
                    return self.send_json({"error": "not found"}, 404)
                body = image.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "max-age=86400")
                self.end_headers()
                return self.wfile.write(body)
            if parts == ["api", "status"]:
                return self.send_json(status())
            if parts == ["api", "collections"]:
                return self.send_json([summary(c) for c in Collection.all()])
            if parts == ["api", "chats"]:
                return self.send_json(ChatStore().list())
            if len(parts) == 3 and parts[:2] == ["api", "chats"]:
                return self.send_json(ChatStore().get(parts[2]))
            if parts == ["api", "notebooks"]:
                return self.send_json(NotebookStore().list())
            if len(parts) == 3 and parts[:2] == ["api", "notebooks"]:
                return self.send_json(NotebookStore().get(parts[2]))
            if parts == ["api", "documents"]:
                return self.send_json(papers.documents(Workspace.open(query.get("c", []))))
            if len(parts) == 3 and parts[:2] == ["api", "c"]:
                c = Collection.open(parts[2])
                job = {k: v for k, v in JOBS.get(c.name, {}).items() if k != "stop"}
                tables = [{"name": t["name"], "rows": t["rows"], "columns": len(t["info"]["columns"]),
                           "file": Path(t["key"]).name} for t in c.tables()]
                return self.send_json({**c.status(), "job": job, "table_list": tables})
            self.send_json({"error": "not found"}, 404)
        except CollectionError as e:
            self.send_json({"error": str(e)}, 400)
        except Exception as e:
            traceback.print_exc()
            self.send_json({"error": str(e)}, 500)

    # -- POST ---------------------------------------------------------------------------------------------------
    def do_POST(self):
        if not self.allowed():
            return self.send_json({"error": "forbidden"}, 403)
        parts, query = self.route()
        try:
            if parts == ["api", "collections"]:
                c = Collection.create(self.body_json().get("name", ""))
                return self.send_json({"name": c.name})
            if parts == ["api", "ollama", "start"]:
                runtime.ensure_in_background()
                return self.send_json({"ok": True})
            if parts == ["api", "pull"]:
                model = self.body_json().get("model", "").strip()
                if not model:
                    raise CollectionError("Say which model to download.")
                if PULLS.get(model, {}).get("state") != "running":
                    threading.Thread(target=run_pull, args=(model,), daemon=True).start()
                return self.send_json({"ok": True})
            if len(parts) == 4 and parts[:2] == ["api", "c"]:
                return self.collection_action(Collection.open(parts[2]), parts[3], query)
            if parts == ["api", "chats"]:
                names = _names(self.body_json())
                for name in names:
                    Collection.open(name)  # must exist
                return self.send_json({"id": ChatStore().create(names)})
            if len(parts) == 4 and parts[:2] == ["api", "chats"]:
                return self.chat_action(ChatStore(), parts[2], parts[3], self.body_json())
            if parts == ["api", "notebooks"]:
                return self.send_json({"id": NotebookStore().create(self.body_json().get("title", ""))})
            if len(parts) == 4 and parts[:2] == ["api", "notebooks"]:
                return self.notebook_action(NotebookStore(), parts[2], parts[3], self.body_json())
            if len(parts) == 4 and parts[:2] == ["api", "notes"]:
                return self.note_action(NotebookStore(), int(parts[2]), parts[3], self.body_json())
            self.send_json({"error": "not found"}, 404)
        except (CollectionError, ModelError) as e:
            self.send_json({"error": str(e)}, 400)
        except Exception as e:
            traceback.print_exc()
            self.send_json({"error": str(e)}, 500)

    def collection_action(self, c, action, query):
        running = JOBS.get(c.name, {}).get("state") == "running"
        if action == "upload":
            name = c.add_file(query.get("filename", [""])[0], self.rfile, int(self.headers.get("Content-Length") or 0))
            return self.send_json({"added": name})
        data = self.body_json()
        if action == "update":
            if not running:
                threading.Thread(target=run_update, args=(c,), daemon=True).start()
            return self.send_json({"ok": True})
        if action == "stop":
            if running:
                JOBS[c.name]["stop"] = True
            return self.send_json({"ok": True})
        if running and action in ("link", "unlink", "remove", "delete", "settings"):
            raise CollectionError("Wait for the index update to finish (or stop it) first.")
        if action == "link":
            return self.send_json({"linked": c.link(data.get("path", ""))})
        if action == "unlink":
            c.unlink(data.get("path", ""))
        elif action == "remove":
            c.remove_file(data.get("key", ""))
        elif action == "delete":
            c.delete()
            JOBS.pop(c.name, None)
        elif action == "settings":
            allowed = {k: data[k] for k in ("chat_model", "top_k", "max_rows", "embed_model") if k in data}
            for k in ("top_k", "max_rows"):
                if k in allowed:
                    allowed[k] = max(1, int(allowed[k]))
            c.set(**allowed)
        else:
            return self.send_json({"error": "not found"}, 404)
        self.send_json({"ok": True})

    def chat_action(self, store, chat_id, action, data):
        if action == "ask":
            return self.ask(store, chat_id, data)
        if action == "tool":
            return self.tool(store, chat_id, data)
        if action == "rename":
            store.update(chat_id, title=" ".join(str(data.get("title", "")).split())[:120])
        elif action == "collection":
            names = _names(data)
            for name in names:
                Collection.open(name)
            store.update(chat_id, collections=names)
        elif action == "delete":
            store.delete(chat_id)
        else:
            return self.send_json({"error": "not found"}, 404)
        self.send_json({"ok": True})

    def watch_disconnect(self, scope, finished):
        """While an answer streams, notice the page hanging up and stop the model straight away."""
        while not finished.is_set():
            if _peer_closed(self.connection):
                if not finished.is_set():
                    scope.cancel()
                return

    def workspace(self, store, chat_id, data):
        """The chat and the collections it asks about (those sent with the request, else the chat's own)."""
        chat = store.get(chat_id)
        names = _names(data) or chat["collections"]
        if not names:
            raise CollectionError("Pick a collection to ask about: type # in the message box.")
        ws = Workspace.open(names)
        if names != chat["collections"]:
            store.update(chat_id, collections=names)
        return chat, names, ws

    def ask(self, store, chat_id, data):
        """Answer in a chat: stream the events of Workspace.ask as newline-delimited JSON, then {"done": true},
        and save the question and the answer (with its sources or SQL) to the chat as they finish. If the page
        stops reading (the Stop button), the model is stopped and the partial answer is saved as stopped."""
        question = (data.get("question") or "").strip()
        if not question:
            raise CollectionError("Type a question first.")
        chat, names, ws = self.workspace(store, chat_id, data)
        mode = data.get("mode") or "auto"
        model = ws.chat_model(data.get("model") or None)
        history = store.history(chat_id)
        store.add(chat_id, "user", question, {"collections": names})
        series = [str(x) for x in (data.get("series") or [])][:2] or None
        events = ws.ask(question, model=model, mode=mode, history=history, series=series)
        self.stream(store, chat_id, events, {"collections": names, "mode": mode, "model": model})

    def tool(self, store, chat_id, data):
        """Run a paper tool (summarize, extract, compare) in a chat, streamed and saved like an answer."""
        chat, names, ws = self.workspace(store, chat_id, data)
        tool, docs = data.get("tool", ""), data.get("docs") or []
        model = ws.chat_model(data.get("model") or None)
        events = papers.run(ws, tool, docs, model)  # checks the tool and the number of documents first
        store.add(chat_id, "user", papers.request_text(tool, docs), {"collections": names, "tool": tool, "docs": docs})
        self.stream(store, chat_id, events, {"collections": names, "model": model, "tool": tool})

    def stream(self, store, chat_id, events, meta):
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

        def line(obj):
            self.wfile.write((json.dumps(obj) + "\n").encode())
            self.wfile.flush()

        text, stopped = [], False
        scope, finished = CancelScope(), threading.Event()
        threading.Thread(target=self.watch_disconnect, args=(scope, finished), daemon=True).start()
        try:
            scope.__enter__()
            for event in events:
                if "text" in event:
                    text.append(event["text"])
                elif "sql" in event:
                    meta["sql"] = event
                elif "note" in event:
                    meta.setdefault("notes", []).append(event["note"])
                else:
                    meta.update({k: v for k, v in event.items()
                                 if k in ("route", "sources", "tables", "searched", "connect")})
                line(event)
        except (BrokenPipeError, ConnectionResetError):
            stopped = True
        except Exception as e:  # after Stop, the model's connection is cut and its read fails: not an error
            if scope.cancelled:
                stopped = True
            elif isinstance(e, (CollectionError, ModelError)):
                meta["error"] = str(e)
            else:
                traceback.print_exc()
                meta["error"] = f"Unexpected error: {e}"
        finally:
            finished.set()
            scope.__exit__()
            stopped = stopped or scope.cancelled
            events.close()  # also closes the model's stream, so Ollama stops generating
            if stopped:
                meta["stopped"] = True
            message_id = store.add(chat_id, "assistant", "".join(text), meta)
        if not stopped:
            try:
                line({"error": meta["error"]} if "error" in meta else {"done": True, "message_id": message_id})
            except (BrokenPipeError, ConnectionResetError):
                pass

    # -- notebooks ----------------------------------------------------------------------------------------------
    def notebook_action(self, nbs, notebook_id, action, data):
        if action == "add":
            if data.get("chat_id"):
                question, answer = ChatStore().answer(data["chat_id"], int(data["message_id"]))
                meta = {k: answer["meta"][k] for k in ("collections", "model", "route", "sources", "sql", "searched",
                                                        "tool", "notes", "connect") if answer["meta"].get(k)}
                meta.update(question=question, created=answer["created"], chat_id=data["chat_id"])
                note = nbs.add(notebook_id, "answer", data.get("title") or question, answer["content"], meta)
            else:
                note = nbs.add(notebook_id, "text", data.get("title", ""), data.get("content", ""))
            return self.send_json({"id": note})
        if action == "export":
            name, ctype, body = nbs.export(notebook_id, data.get("format", "md"), decode_images(data.get("images")))
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{urllib.parse.quote(name)}")
            self.end_headers()
            return self.wfile.write(body)
        if action == "rename":
            nbs.rename(notebook_id, data.get("title", ""))
        elif action == "delete":
            nbs.delete(notebook_id)
        else:
            return self.send_json({"error": "not found"}, 404)
        self.send_json({"ok": True})

    def note_action(self, nbs, note_id, action, data):
        if action == "edit":
            nbs.edit(note_id, data.get("title"), data.get("content"))
        elif action == "move":
            nbs.move(note_id, int(data.get("step", 0)))
        elif action == "delete":
            nbs.remove(note_id)
        else:
            return self.send_json({"error": "not found"}, 404)
        self.send_json({"ok": True})


def _names(data):
    """Collection names from a request: {"collections": [...]} or, as older pages send, {"collection": name}."""
    names = data.get("collections")
    if names is None:
        names = [data["collection"]] if data.get("collection") else []
    if not isinstance(names, list):
        raise CollectionError("collections must be a list of names.")
    return [str(n) for n in dict.fromkeys(names) if n]


def _peer_closed(conn):
    """True once the browser has closed its end of the connection (the Stop button aborts the request)."""
    try:
        readable, _, _ = select.select([conn], [], [], 0.5)
        return bool(readable) and conn.recv(1, socket.MSG_PEEK) == b""
    except (OSError, ValueError):  # the connection is already closed
        return True


def summary(c):
    s = c.status()
    return {"name": c.name, "chunks": s["chunks"], "pending": s["pending"], "files": len(s["files"]), "tables": s["tables"]}


def status():
    out = {"ram_gb": round(ram_gb()), "embed_model": DEFAULTS["embed_model"], "pulls": PULLS,
           "ollama": dict(runtime.STATE)}
    out["recommended"], out["recommended_size"] = recommended_chat_model()
    try:
        installed = _models().installed()
        out.update(server=True, installed=installed, chat_models=[m for m in installed if not is_embed_model(m)])
    except ModelError as e:
        out.update(server=False, error=str(e), installed=[], chat_models=[])
    return out


def serve(port=8765, open_browser=True, start_ollama=True):
    for p in range(port, port + 20):
        try:
            httpd = ThreadingHTTPServer(("127.0.0.1", p), Handler)
            break
        except OSError:
            continue
    else:
        raise SystemExit(f"No free port between {port} and {port + 19}.")
    httpd.daemon_threads = True
    url = f"http://127.0.0.1:{httpd.server_address[1]}/"
    print(f"The Blue Economy Assistant is running at {url}\nIt only listens to this computer. Press Ctrl+C to stop it.", flush=True)
    if start_ollama:
        runtime.ensure_in_background()
    if open_browser:
        threading.Timer(0.5, webbrowser.open, args=(url,)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        runtime.stop()
