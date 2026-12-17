"""Talk to the model server running on this computer.

Ollama (https://ollama.com) is the default. Any OpenAI-compatible server on this computer (LM Studio, llama.cpp
server) also works: set "server": "openai" and "base_url": "http://localhost:1234" in settings. An online service
with your own API key can write the answers instead (online.py); its models are named "online:<name>".
Only the Python standard library is used, so there is nothing extra to install.
"""
import hashlib
import http.client
import json
import platform
import re
import socket
import subprocess
import threading
import urllib.parse
from pathlib import Path

OLLAMA_URL = "http://localhost:11434"

# Embedding models work best when queries and documents carry the prefixes they were trained with.
# Keys are the model name before the ":" tag. Unknown models get no prefix, which still works.
EMBED_PREFIXES = {
    "embeddinggemma": ("task: search result | query: ", "title: {title} | text: "),
    "nomic-embed-text": ("search_query: ", "search_document: "),
    "mxbai-embed-large": ("Represent this sentence for searching relevant passages: ", ""),
    "qwen3-embedding": ("Instruct: Given a question, retrieve passages that answer it\nQuery: ", ""),
    "snowflake-arctic-embed": ("Represent this sentence for searching relevant passages: ", ""),
}

# Models that only make embeddings. They are hidden from the chat-model menu.
EMBED_ONLY = ("embed", "bge-", "minilm", "e5-", "gte-")


class ModelError(RuntimeError):
    """The model server is missing, stopped, or refused a request. The message says what to do."""


_local = threading.local()


class CancelScope:
    """Lets another thread abort the model requests this thread makes, as the app's Stop button does.

        with CancelScope() as scope:   # in the thread that talks to the model
            ...                        # another thread may call scope.cancel()

    cancel() shuts the open connections to the model server, so a request waiting for the model returns at once
    and the server stops working on it, instead of finishing an answer nobody will read."""

    def __init__(self):
        self.cancelled = False
        self._open = set()
        self._lock = threading.Lock()

    def __enter__(self):
        _local.scope = self
        return self

    def __exit__(self, *exc):
        _local.scope = None

    def track(self, sock):
        """Register a connection's socket as soon as it is open, before the model has sent anything back."""
        with self._lock:
            if self.cancelled:
                _shut(sock)
                raise ModelError("Stopped.")
            self._open.add(sock)

    def cancel(self):
        with self._lock:
            self.cancelled = True
            for sock in self._open:
                _shut(sock)


def _shut(sock):
    """Shut a socket so that a read blocked on it in another thread returns at once."""
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def _base(name):
    return name.split(":")[0].split("/")[-1].lower()


def query_text(model, text):
    return EMBED_PREFIXES.get(_base(model), ("", ""))[0] + text


def document_text(model, text, title="none"):
    prefix = EMBED_PREFIXES.get(_base(model), ("", ""))[1]
    return prefix.replace("{title}", title or "none") + text


def is_embed_model(name):
    return any(k in name.lower() for k in EMBED_ONLY)


def ram_gb():
    """Installed memory in GB (0 if unknown)."""
    try:
        system = platform.system()
        if system == "Darwin":
            return int(subprocess.check_output(["sysctl", "-n", "hw.memsize"])) / 2**30
        if system == "Linux":
            with open("/proc/meminfo") as f:
                return int(f.readline().split()[1]) / 2**20
        if system == "Windows":
            import ctypes

            class MS(ctypes.Structure):
                _fields_ = [("len", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong),
                            ("avail", ctypes.c_ulonglong), ("tp", ctypes.c_ulonglong), ("ap", ctypes.c_ulonglong),
                            ("tv", ctypes.c_ulonglong), ("av", ctypes.c_ulonglong), ("ae", ctypes.c_ulonglong)]
            m = MS()
            m.len = ctypes.sizeof(MS)
            ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
            return m.total / 2**30
    except Exception:
        pass
    return 0


# Download sizes in GB, from Ollama's registry (2026-12-14). Each gemma4 tag holds two builds: (llama.cpp, MLX).
# Every computer can run the llama.cpp build (Q4_K_M); an Apple-silicon Mac may get the MLX build instead.
SIZES_GB = {"embeddinggemma": (0.62, 0.62), "gemma4:e2b": (4.6, 7.5), "gemma4:e4b": (6.6, 9.5), "gemma4:26b": (18.7, 16)}
# The assistant's own model in its three sizes, smallest first, with the names the app shows for them.
ASSISTANT_SIZES = (("gemma4:e2b", "Fast"), ("gemma4:e4b", "Balanced"), ("gemma4:26b", "Thorough"))


def apple_silicon():
    return platform.machine() == "arm64" and platform.system() == "Darwin"


def gb_label(gb):
    return f"{round(gb * 1000)} MB" if gb < 1 else f"{gb:.1f} GB" if gb < 10 else f"{round(gb)} GB"


def download_size(model):
    """(label, most GB it may take) for a model the app knows, on this computer; ("", 0) for any other model."""
    sizes = SIZES_GB.get(model.removesuffix(":latest"))
    if not sizes:
        return "", 0
    lo, hi = (min(sizes), max(sizes)) if apple_silicon() else (sizes[0], sizes[0])
    (a, unit_a), (b, unit_b) = gb_label(lo).split(), gb_label(hi).split()
    label = f"{b} {unit_b}" if a == b else f"{a} to {b} {unit_b}" if unit_a == unit_b else f"{a} {unit_a} to {b} {unit_b}"
    return label, hi


def recommended_chat_model():
    """A chat model that fits this computer, with its download size.

    Apple-silicon Macs run models on their GPU, so they can take bigger ones. Other computers are sized for the
    processor alone: on a 2018 Intel MacBook Pro, gemma4:e2b reads a five-source question in about 30 s and writes
    11 words/s, while qwen3:8b is four times slower. A PC with a big NVIDIA GPU can pick a larger model by hand.
    On an Apple-silicon Mac the download may be the larger MLX build, so its sizes are ranges (see SIZES_GB)."""
    gb = ram_gb()
    model = "gemma4:e2b"
    if apple_silicon():
        model = "gemma4:26b" if gb >= 32 else "gemma4:e4b" if gb >= 16 else "gemma4:e2b"
    return model, download_size(model)[0]


def assistant_sizes():
    """The assistant's model in each size: its download size, and whether it suits this computer (the recommended
    size and the smaller ones do; a bigger one runs, but slowly)."""
    best = [m for m, _ in ASSISTANT_SIZES].index(recommended_chat_model()[0])
    return [{"model": m, "tier": tier, "size": download_size(m)[0], "suits": i <= best}
            for i, (m, tier) in enumerate(ASSISTANT_SIZES)]


def model_name(text):
    """A name Ollama accepts for a model of your own, like bluegemma or bluegemma:v2."""
    name = text.strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,79}(:[a-z0-9][a-z0-9._-]{0,39})?", name):
        raise ModelError("Name the model with letters, digits, dashes and dots, like bluegemma or bluegemma:v2.")
    return name


def name_from_file(path):
    """A model name made from a file name: BlueGemma-E2B.Q4_K_M.gguf -> bluegemma-e2b.q4_k_m"""
    return re.sub(r"[^a-z0-9._-]+", "-", Path(path).stem.lower()).strip("-._")[:80] or "my-model"


class Models:
    def __init__(self, server="ollama", base_url=None, api_key=None):
        """server "ollama", or "openai" for any server that speaks the OpenAI API. Its base_url may include the API's
        path (https://api.openai.com/v1, https://openrouter.ai/api/v1); a bare address gets /v1."""
        self.server, self.api_key = server, api_key or ""
        self.base_url = (base_url or OLLAMA_URL).rstrip("/")
        if server == "openai" and not urllib.parse.urlsplit(self.base_url).path.strip("/"):
            self.base_url += "/v1"
        self.host = urllib.parse.urlsplit(self.base_url).hostname or self.base_url

    # -- plumbing ---------------------------------------------------------------------------------------------
    def _connection(self, path, timeout):
        url = urllib.parse.urlsplit(self.base_url + path)
        cls = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
        return cls(url.hostname, url.port, timeout=timeout), url

    def _request(self, path, body=None, timeout=30, method=None):
        """An open HTTP response (use it in a with block). http.client is used directly, rather than urllib, so
        the socket can be handed to a CancelScope while the model is still working and has sent nothing back."""
        conn, url = self._connection(path, timeout)
        scope = getattr(_local, "scope", None)
        try:
            conn.connect()
            if scope is not None:
                scope.track(conn.sock)
            data = json.dumps(body).encode() if body is not None else None
            headers = {"Content-Type": "application/json"}
            if self.api_key:
                headers["Authorization"] = f"Bearer {self.api_key}"
                if self.host.endswith("anthropic.com"):  # Anthropic's own header, for its model list
                    headers.update({"x-api-key": self.api_key, "anthropic-version": "2023-06-01"})
            conn.request(method or ("POST" if data is not None else "GET"), url.path + (f"?{url.query}" if url.query else ""),
                         body=data, headers=headers)
            response = conn.getresponse()
        except (OSError, http.client.HTTPException) as e:
            conn.close()
            if scope is not None and scope.cancelled:
                raise ModelError("Stopped.") from None
            if self.api_key:
                raise ModelError(f"Cannot reach {self.host} ({e}). Check the address and your internet connection.") from None
            name = "Ollama" if self.server == "ollama" else "the model server"
            raise ModelError(f"Cannot reach {name} at {self.base_url} ({e}). "
                             f"Start {name} (on a Mac, open the Ollama app) and try again.") from None
        if response.status >= 400:
            detail = response.read().decode(errors="replace")
            conn.close()
            try:
                detail = json.loads(detail)
                detail = detail[0] if isinstance(detail, list) and detail else detail  # Gemini wraps it in a list
                detail = detail.get("error", detail)
                if isinstance(detail, dict):
                    detail = detail.get("message", str(detail))
            except (ValueError, AttributeError):
                pass
            detail = " ".join(str(detail).split())[:400]
            if self.api_key and response.status in (401, 403):
                raise ModelError(f"{self.host} did not accept the API key ({response.status}: {detail}).")
            if self.api_key and response.status == 429:
                raise ModelError(f"{self.host} says there were too many requests, or the account has no credit left: {detail}")
            raise ModelError(f"{self.host if self.api_key else 'The model server'} said: {detail}")
        return response

    def _json(self, path, body=None, timeout=30):
        with self._request(path, body, timeout) as r:
            return json.load(r)

    # -- what is installed ------------------------------------------------------------------------------------
    def installed(self):
        """Names of the models on this computer. Raises ModelError if the server is not running."""
        if self.server == "ollama":
            return sorted(m["name"] for m in self._json("/api/tags", timeout=5).get("models", []))
        return sorted(m["id"] for m in self._json("/models", timeout=15 if self.api_key else 5).get("data", []))

    def has(self, model):
        names = self.installed()
        return model in names or f"{model}:latest" in names

    def details(self):
        """The models on this computer, with their size on disk and a few facts about each, for the Models page."""
        if self.server != "ollama":
            return [{"name": n, "embed": is_embed_model(n)} for n in self.installed()]
        out = []
        for m in self._json("/api/tags", timeout=5).get("models", []):
            d = m.get("details") or {}
            out.append({"name": m["name"], "size": m.get("size", 0), "embed": is_embed_model(m["name"]),
                        "params": d.get("parameter_size", ""), "quant": d.get("quantization_level", "")})
        return sorted(out, key=lambda m: (m["embed"], m["name"]))

    def delete(self, model):
        """Remove a model from this computer (Ollama only)."""
        if self.server != "ollama":
            raise ModelError("Removing models only works with Ollama. Use your model server's own app.")
        with self._request("/api/delete", {"model": model}, method="DELETE") as r:
            r.read()

    def pull(self, model):
        """Download a model through Ollama. Yields (completed_bytes, total_bytes, status) as it goes."""
        if self.server != "ollama":
            raise ModelError("Downloading models only works with Ollama. Use your model server's own app.")
        with self._request("/api/pull", {"model": model, "stream": True}, timeout=3600) as r:
            for line in r:
                msg = json.loads(line)
                if msg.get("error"):
                    raise ModelError(msg["error"])
                yield msg.get("completed", 0), msg.get("total", 0), msg.get("status", "")

    def add_file(self, path, name):
        """Add a model file from this computer (GGUF, the format llama.cpp and Ollama use) to Ollama as `name`.
        Yields (done_bytes, total_bytes, status) while it checks the file, copies it in, and makes the model."""
        if self.server != "ollama":
            raise ModelError("Adding a model file only works with Ollama. Use your model server's own app.")
        path, total = Path(path), Path(path).stat().st_size
        h, done = hashlib.sha256(), 0
        with open(path, "rb") as f:
            while block := f.read(1 << 22):
                h.update(block)
                done += len(block)
                yield done, total, "Reading the file"
        digest = "sha256:" + h.hexdigest()
        conn, _ = self._connection(f"/api/blobs/{digest}", 600)
        try:
            conn.request("HEAD", f"/api/blobs/{digest}")
            r = conn.getresponse()
            r.read()
            if r.status != 200:  # Ollama does not have this file yet: send it
                conn.close()
                conn, _ = self._connection(f"/api/blobs/{digest}", 600)
                conn.putrequest("POST", f"/api/blobs/{digest}")
                conn.putheader("Content-Length", str(total))
                conn.endheaders()
                sent = 0
                with open(path, "rb") as f:
                    while block := f.read(1 << 22):
                        conn.send(block)
                        sent += len(block)
                        yield sent, total, "Copying it into Ollama"
                r = conn.getresponse()
                detail = r.read().decode(errors="replace")
                if r.status >= 400:
                    raise ModelError(f"Ollama did not take the file: {detail}")
        except (OSError, http.client.HTTPException) as e:
            raise ModelError(f"Cannot reach Ollama at {self.base_url} ({e}).") from None
        finally:
            conn.close()
        with self._request("/api/create", {"model": name, "files": {path.name: digest}, "stream": True},
                           timeout=3600) as r:
            for line in r:
                msg = json.loads(line)
                if msg.get("error"):
                    raise ModelError(msg["error"])
                yield total, total, msg.get("status", "")

    def derive(self, name, base, system):
        """Make an Ollama model called name from base with built-in instructions (no new download: the weights are
        shared). For a named agent, so it can also be used outside Soundings: ollama run <name>."""
        out = self._json("/api/create", {"model": name, "from": base, "system": system, "stream": False}, timeout=600)
        if isinstance(out, dict) and out.get("error"):
            raise ModelError(out["error"])

    # -- embeddings and chat ----------------------------------------------------------------------------------
    def embed(self, model, texts):
        """One vector per text."""
        if self.server == "ollama":
            out = self._json("/api/embed", {"model": model, "input": texts, "truncate": True,
                                            "keep_alive": "15m"}, timeout=900)
            return out["embeddings"]
        out = self._json("/embeddings", {"model": model, "input": texts}, timeout=900)
        return [d["embedding"] for d in sorted(out["data"], key=lambda d: d["index"])]

    def chat(self, model, messages, num_ctx=8192, temperature=0.1, max_tokens=None, json_schema=None,
             max_completion_tokens=None):
        """Stream the reply as text pieces. json_schema makes the server reply with JSON of that shape. A model named
        online:<name> is sent to the online service instead (online.py), whatever server this is."""
        if model.startswith("online:") and not self.api_key:
            from . import online
            yield from online.chat(model, messages, temperature=temperature, max_tokens=max_tokens,
                                   json_schema=json_schema)
            return
        if self.server == "ollama":
            options = {"num_ctx": num_ctx, "temperature": temperature}
            if max_tokens:
                options["num_predict"] = max_tokens
            body = {"model": model, "messages": messages, "stream": True, "think": False, "keep_alive": "30m",
                    "options": options}
            if json_schema:
                body["format"] = json_schema
            try:
                r = self._request("/api/chat", body, timeout=1800)
            except ModelError as e:  # a model without a thinking switch can refuse "think"
                if "think" not in str(e).lower():
                    raise
                body.pop("think")
                r = self._request("/api/chat", body, timeout=1800)
            with r:
                for line in r:
                    msg = json.loads(line)
                    if msg.get("error"):
                        raise ModelError(msg["error"])
                    piece = msg.get("message", {}).get("content", "")
                    if piece:
                        yield piece
            return
        body = {"model": model, "messages": messages, "stream": True}
        for key, value in (("temperature", temperature), ("max_tokens", max_tokens),
                           ("max_completion_tokens", max_completion_tokens)):
            if value is not None:
                body[key] = value
        if json_schema:
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "reply", "schema": json_schema}}
        with self._request("/chat/completions", body, timeout=1800) as r:
            for raw in r:
                line = raw.decode(errors="replace").strip()
                if not line.startswith("data:") or line[5:].strip() == "[DONE]":
                    continue  # also skips keep-alive comments (": PROCESSING")
                msg = json.loads(line[5:])
                if msg.get("error"):
                    err = msg["error"]
                    raise ModelError(f"{self.host} said: {err.get('message', err) if isinstance(err, dict) else err}")
                for choice in msg.get("choices") or []:  # a last chunk may hold only token counts
                    piece = (choice.get("delta") or {}).get("content")
                    if piece:
                        yield piece
