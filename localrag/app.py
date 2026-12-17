"""The web app: a small server on this computer only (127.0.0.1) plus one page, web/index.html.

Nothing here talks to the internet. The page talks to this server; this server talks to the model server
(Ollama) on the same computer. Each start makes a random key that only the page knows, so other websites open
in your browser cannot use the server.
"""
import json
import os
import select
import secrets
import shutil
import socket
import sys
import threading
import time
import traceback
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import online, papers, runtime
from . import agents
from . import teams
from . import update
from .chats import ChatStore
from .collection import DEFAULTS, Collection, CollectionError, Workspace
from .models import (SIZES_GB, CancelScope, ModelError, Models, assistant_sizes, download_size, gb_label,
                     is_embed_model, model_name, name_from_file, ram_gb, recommended_chat_model)
from .notebooks import NotebookStore, decode_images

PAGE = Path(__file__).with_name("web") / "index.html"
BRAND = Path(__file__).with_name("web") / "brand"  # Bigelow Laboratory's logos, for this lab's own use
TOKEN = secrets.token_urlsafe(24)
JOBS = {}    # collection name -> index update progress
PULLS = {}   # model name -> download progress (also models being added from a file)
SETUP = {"state": "waiting", "models": [], "message": ""}  # the one-time setup: waiting, running, done, error
_PULL_SCOPES = {}  # model name -> the CancelScope of its download, so it can be stopped
_setup_lock = threading.Lock()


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


OLD_OLLAMA = "newer version of Ollama"  # what Ollama says when a model's build is too new for it


def run_pull(model, steps=None):
    """Download a model (or, with steps, add one from a file), keeping its progress in PULLS for the page. If the
    Ollama this app started is too old for the model, the app's own newer copy takes over and the download restarts."""
    job = PULLS[model] = {"state": "running", "completed": 0, "total": 0, "status": "starting"}

    scope = _PULL_SCOPES[model] = CancelScope()

    def follow(progress):
        parts = {}  # a model comes in parts ("pulling 6dd7ac24fe13"); show them added up, in bytes
        for completed, total, status in progress:
            if status.startswith("pulling ") and total:
                parts[status] = (completed, total)
                job.update(completed=sum(c for c, _ in parts.values()), total=sum(t for _, t in parts.values()),
                           status="downloading")
            else:
                job.update(completed=completed or job["completed"], total=total or job["total"], status=status)
    try:
        scope.__enter__()
        try:
            follow(steps or _models().pull(model))
        except ModelError as e:
            if steps or OLD_OLLAMA not in str(e):
                raise
            job.update(status="this Ollama is too old for the model: switching to the app's own copy")
            if not runtime.use_own():
                raise ModelError(f"{model} needs a newer Ollama than the one on this computer "
                                 f"({runtime.running_version() or 'an old version'}). Update Ollama from "
                                 "ollama.com/download, then try again.") from None
            follow(_models().pull(model))
        job["state"] = "done"
    except Exception as e:
        if scope.cancelled:
            job.update(state="stopped", status="Stopped.")
        else:
            job.update(state="error", status=str(e))
    finally:
        scope.__exit__()


def start_update(action):
    """Run an update (or its undo) in the background; on Mac and Linux, restart the app when it is done."""
    if update.STATE["state"] in ("downloading", "installing", "restarting"):
        raise CollectionError("An update is already running.")
    undo = action is update.undo
    update.STATE.update(state="installing" if undo else "downloading",
                        message="Going back to the earlier version" if undo else "Starting", done=0, total=0)

    def run():
        try:
            action()
        except update.UpdateError:
            return
        if os.name == "nt":
            update.STATE.update(state="installed", message=update.STATE["message"] + ". Close the Soundings window "
                                "and start it again (double-click start.bat).")
            return
        update.STATE.update(state="restarting", message=update.STATE["message"] + ". Restarting…")
        threading.Timer(1.5, restart).start()

    threading.Thread(target=run, daemon=True).start()
    return dict(update.STATE)


def restart():
    """Start this app again through start.sh (which brings the Python packages up to date), on the same port and
    without opening another browser tab. exec replaces this process, so the port is free for the new one."""
    args = [a for a in sys.argv[1:] if a != "serve"]
    if "--no-browser" not in args:
        args.append("--no-browser")
    if "--port" not in args and SERVED_PORT:
        args += ["--port", str(SERVED_PORT)]
    sys.stdout.flush()
    os.execv("/bin/bash", ["bash", str(update.APP / "start.sh"), *args])


def base_model(model):
    """The model an agent runs on, for a model value that names one (a team: its first member's); else unchanged."""
    team = teams.resolve(model)
    if team:
        model = agents.PREFIX + team["members"][0]
    agent = agents.resolve(model)
    return agent["model"] if agent else model


def save_agent(data):
    """Save an agent; with make_ollama, also make an Ollama model under its name with its instructions built in."""
    agent = agents.save(data)
    if data.get("make_ollama") and not online.is_online(agent["model"]):
        name = agents.slug(agent["name"])
        if name in {m.removesuffix(":latest") for m in _models().installed()} and name != agent.get("ollama_model"):
            raise agents.AgentError(f"Ollama already has a model called {name}; the agent was saved without one.")
        _models().derive(name, agent["model"], agents.ollama_system(agent))
        agent = agents.save({**agent, "ollama_model": name})
    return agent


def delete_agent(agent_id):
    """Delete an agent, and the Ollama model made for it, if any."""
    agent = agents.get(agent_id)
    agents.delete(agent_id)
    if agent and agent.get("ollama_model"):
        try:
            _models().delete(agent["ollama_model"])
        except ModelError:
            pass
    return {"deleted": agent_id}


def stop_pull(model):
    if PULLS.get(model, {}).get("state") == "running" and model in _PULL_SCOPES:
        _PULL_SCOPES[model].cancel()


def models_folder():
    """The folder Ollama keeps its models in (or the nearest one that exists), to check its free space."""
    p = Path(os.environ.get("OLLAMA_MODELS") or Path.home() / ".ollama" / "models")
    while not p.exists() and p != p.parent:
        p = p.parent
    return p


def check_space(need_gb, what):
    free = shutil.disk_usage(models_folder()).free / 1e9
    if need_gb and free < need_gb + 1:  # and keep 1 GB spare
        raise ModelError(f"Not enough free disk space: {what} about {gb_label(need_gb)}, and this computer has "
                         f"{gb_label(free)} free. Free up some space, then try again.")


def run_setup():
    """The one-time setup, all in one go: Ollama (downloaded if this computer has none), then the search model and
    a language model sized for this computer, whichever are missing. Runs when the app starts and when Try again is
    clicked, and does nothing more once everything is there."""
    if not _setup_lock.acquire(blocking=False):
        return  # already running
    try:
        SETUP.update(state="running", models=[], message="")
        if not runtime.ensure():
            SETUP.update(state="waiting")  # Ollama's own problem is in runtime.STATE, and the page shows it
            return
        if DEFAULTS["server"] != "ollama":
            SETUP.update(state="done")
            return
        installed = _models().installed()
        plan = [] if {DEFAULTS["embed_model"], DEFAULTS["embed_model"] + ":latest"} & set(installed) else [DEFAULTS["embed_model"]]
        if not [m for m in installed if not is_embed_model(m)] and not online.models():
            plan.append(recommended_chat_model()[0])
        SETUP["models"] = plan
        if plan:
            check_space(sum(download_size(m)[1] for m in plan), "the models need")
            print(f"First-time setup: downloading {' and '.join(plan)}. Keep this window open.", flush=True)
        for model in plan:
            if model != DEFAULTS["embed_model"] and online.models():
                continue  # an online service was set up meanwhile: no language model to download
            if PULLS.get(model, {}).get("state") != "running":  # it may already be downloading
                run_pull(model)
            while PULLS[model]["state"] == "running":
                time.sleep(1)
            if PULLS[model]["state"] == "stopped":
                continue
            if PULLS[model]["state"] == "error":
                raise ModelError(f"Could not download {model}: {PULLS[model]['status']}")
        if plan:
            print("Setup finished: the assistant is ready.", flush=True)
        SETUP.update(state="done")
    except ModelError as e:
        SETUP.update(state="error", message=str(e))
    except Exception as e:
        traceback.print_exc()
        SETUP.update(state="error", message=f"Unexpected error: {e}")
    finally:
        _setup_lock.release()


def search_models_in_use():
    return {DEFAULTS["embed_model"]} | {c.settings["embed_model"].removesuffix(":latest") for c in Collection.all()}


def start_setup():
    threading.Thread(target=run_setup, daemon=True).start()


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
            if parts == ["api", "online"]:
                return self.send_json(online.public())
            if parts == ["api", "online", "offered"]:  # the service's models, for the Model box
                try:
                    return self.send_json({"offered": online.list_models(online.load()["base_url"], online.load()["api_key"])})
                except ModelError as e:
                    return self.send_json({"offered": [], "error": str(e)})
            if parts == ["api", "models"]:
                used = search_models_in_use()
                return self.send_json([{**m, "removable": m["name"].removesuffix(":latest") not in used}
                                       for m in _models().details()])
            if parts == ["api", "collections"]:
                return self.send_json([summary(c) for c in Collection.all()])
            if parts == ["api", "update"]:
                return self.send_json({**update.check(), "progress": dict(update.STATE)})
            if parts == ["api", "update", "progress"]:
                return self.send_json(dict(update.STATE))
            if parts == ["api", "agents"]:
                return self.send_json({"agents": agents.load(), "templates": agents.TEMPLATES,
                                       "teams": [{**t, "about": teams.describe(t), "steps": teams.steps_planned(t)}
                                                 for t in teams.load()],
                                       "team_templates": teams.TEMPLATES})
            if len(parts) == 4 and parts[:2] == ["api", "agents"] and parts[3] == "export":
                return self.send_json(agents.export(parts[2]))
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
                fixed = c.local_only and str(c.settings.get("local_only")).lower() not in ("true", "1", "yes")
                return self.send_json({**c.status(), "job": job, "table_list": tables, "local_only": c.local_only,
                                       "local_only_fixed": fixed})
            self.send_json({"error": "not found"}, 404)
        except (CollectionError, agents.AgentError, teams.TeamError) as e:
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
            if parts in (["api", "setup"], ["api", "ollama", "start"]):
                start_setup()
                return self.send_json({"ok": True})
            if parts == ["api", "pull"]:
                model = self.body_json().get("model", "").strip()
                if not model or any(c.isspace() for c in model):
                    raise CollectionError("Say which model to download, like qwen3:8b.")
                if PULLS.get(model, {}).get("state") != "running":
                    check_space(download_size(model)[1], f"{model} needs")
                    threading.Thread(target=run_pull, args=(model,), daemon=True).start()
                return self.send_json({"ok": True})
            if parts == ["api", "models", "delete"]:
                model = self.body_json().get("model", "")
                if model.removesuffix(":latest") in search_models_in_use():
                    raise ModelError("Your collections use this search model to find passages, so it stays.")
                _models().delete(model)
                return self.send_json({"ok": True})
            if parts == ["api", "models", "add"]:
                return self.add_model(self.body_json())
            if parts == ["api", "online"]:
                data = self.body_json()
                offered = online.save(str(data.get("base_url", "")), str(data.get("api_key", "")),
                                      [str(m) for m in data.get("models") or []])
                if online.models() and SETUP["state"] == "running":  # no need to download a language model now
                    for model in SETUP["models"]:
                        if model != DEFAULTS["embed_model"]:
                            stop_pull(model)
                return self.send_json({**online.public(), "offered": offered})
            if parts == ["api", "online", "forget"]:
                online.forget()
                return self.send_json(online.public())
            if len(parts) == 4 and parts[:2] == ["api", "c"]:
                return self.collection_action(Collection.open(parts[2]), parts[3], query)
            if parts == ["api", "update", "check"]:
                return self.send_json(update.check(force=True))
            if parts == ["api", "update"]:
                return self.send_json(start_update(update.apply))
            if parts == ["api", "update", "undo"]:
                return self.send_json(start_update(update.undo))
            if parts == ["api", "teams"]:
                return self.send_json(teams.save(self.body_json()))
            if parts == ["api", "teams", "template"]:
                data = self.body_json()
                team, made = teams.from_template(str(data.get("template", "")), str(data.get("model", "")))
                return self.send_json({"team": team, "made": made})
            if len(parts) == 4 and parts[:2] == ["api", "teams"] and parts[3] == "delete":
                teams.delete(parts[2])
                return self.send_json({"deleted": parts[2]})
            if parts == ["api", "agents"]:
                return self.send_json(save_agent(self.body_json()))
            if parts == ["api", "agents", "import"]:
                return self.send_json(agents.import_(self.body_json()))
            if len(parts) == 4 and parts[:2] == ["api", "agents"] and parts[3] == "delete":
                return self.send_json(delete_agent(parts[2]))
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
        except (CollectionError, ModelError, agents.AgentError, teams.TeamError) as e:
            self.send_json({"error": str(e)}, 400)
        except Exception as e:
            traceback.print_exc()
            self.send_json({"error": str(e)}, 500)

    def add_model(self, data):
        """Add a model file (GGUF) from this computer, under a name of the user's choosing."""
        path = Path(str(data.get("path", "")).strip().strip('"\'')).expanduser()
        if not path.is_file():
            raise ModelError(f"There is no file at {path}. Give the full path to a .gguf file.")
        if path.suffix.lower() != ".gguf":
            raise ModelError("Pick a .gguf file: that is the model format Ollama reads. Most fine-tuning tools can "
                             "save one (llama.cpp's convert_hf_to_gguf.py turns a Hugging Face model into one).")
        name, installed = model_name(data.get("name") or name_from_file(path)), _models().installed()
        if name in installed or f"{name}:latest" in installed:
            raise ModelError(f"A model called {name} is already on this computer. Pick another name.")
        if PULLS.get(name, {}).get("state") == "running":
            raise ModelError(f"{name} is already being added.")
        check_space(path.stat().st_size / 1e9, "the copy Ollama keeps needs")
        steps = _models().add_file(path, name)
        threading.Thread(target=run_pull, args=(name, steps), daemon=True).start()
        return self.send_json({"name": name})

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
            allowed = {k: data[k] for k in ("chat_model", "top_k", "max_rows", "embed_model", "local_only") if k in data}
            if "local_only" in allowed:
                allowed["local_only"] = bool(allowed["local_only"])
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
        model = ws.chat_model(base_model(data.get("model")) or None)  # an agent's tools use its model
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
                    if "team_step" in event:
                        meta.setdefault("team_steps", []).append(event["team_step"])
                    meta.update({k: v for k, v in event.items()
                                 if k in ("route", "sources", "tables", "searched", "connect", "agent", "team")})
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
    return {"name": c.name, "chunks": s["chunks"], "pending": s["pending"], "files": len(s["files"]), "tables": s["tables"],
            "local_only": c.local_only}


def status():
    out = {"ram_gb": round(ram_gb()), "embed_model": DEFAULTS["embed_model"], "pulls": PULLS,
           "ollama": dict(runtime.STATE), "setup": dict(SETUP), "model_server": DEFAULTS["server"],
           "sizes": {m: download_size(m)[0] for m in SIZES_GB}, "assistant_sizes": assistant_sizes(),
           "online": online.public()}
    out["recommended"], out["recommended_size"] = recommended_chat_model()
    try:
        installed = _models().installed()
        out.update(server=True, installed=installed, chat_models=[m for m in installed if not is_embed_model(m)])
    except ModelError as e:
        out.update(server=False, error=str(e), installed=[], chat_models=[])
    return out


SERVED_PORT = None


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
    global SERVED_PORT
    SERVED_PORT = httpd.server_address[1]
    url = f"http://127.0.0.1:{httpd.server_address[1]}/"
    print(f"Soundings is running at {url}\nIt only listens to this computer. Press Ctrl+C to stop it.", flush=True)
    if start_ollama:
        start_setup()
    if open_browser:
        threading.Timer(0.5, webbrowser.open, args=(url,)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        runtime.stop()
