"""Talk to the model server running on this computer.

Ollama (https://ollama.com) is the default. Any OpenAI-compatible server on this computer (LM Studio, llama.cpp
server) also works: set "server": "openai" and "base_url": "http://localhost:1234" in settings.
Only the Python standard library is used, so there is nothing extra to install.
"""
import json
import platform
import subprocess
import urllib.error
import urllib.request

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


def recommended_chat_model():
    """A chat model that fits this computer, with its download size.

    Apple-silicon Macs run models on their GPU, so they can take bigger ones. Other computers are sized for the
    processor alone: on a 2018 Intel MacBook Pro, gemma4:e2b reads a five-source question in about 30 s and writes
    11 words/s, while qwen3:8b is four times slower. A PC with a big NVIDIA GPU can pick a larger model by hand."""
    gb, apple = ram_gb(), platform.machine() == "arm64" and platform.system() == "Darwin"
    if apple and gb >= 32:
        return "gemma4:26b", "19 GB"
    if apple and gb >= 16:
        return "gemma4:e4b", "6.6 GB"
    return "gemma4:e2b", "4.6 GB"


class Models:
    def __init__(self, server="ollama", base_url=None):
        self.server = server
        self.base_url = (base_url or OLLAMA_URL).rstrip("/")

    # -- plumbing ---------------------------------------------------------------------------------------------
    def _request(self, path, body=None, timeout=30):
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.base_url + path, data=data, headers={"Content-Type": "application/json"})
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")
            try:
                detail = json.loads(detail).get("error", detail)
                if isinstance(detail, dict):
                    detail = detail.get("message", str(detail))
            except ValueError:
                pass
            raise ModelError(f"The model server said: {detail}") from None
        except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
            name = "Ollama" if self.server == "ollama" else "the model server"
            raise ModelError(f"Cannot reach {name} at {self.base_url} ({getattr(e, 'reason', e)}). "
                             f"Start {name} (on a Mac, open the Ollama app) and try again.") from None

    def _json(self, path, body=None, timeout=30):
        with self._request(path, body, timeout) as r:
            return json.load(r)

    # -- what is installed ------------------------------------------------------------------------------------
    def installed(self):
        """Names of the models on this computer. Raises ModelError if the server is not running."""
        if self.server == "ollama":
            return sorted(m["name"] for m in self._json("/api/tags", timeout=5).get("models", []))
        return sorted(m["id"] for m in self._json("/v1/models", timeout=5).get("data", []))

    def has(self, model):
        names = self.installed()
        return model in names or f"{model}:latest" in names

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

    # -- embeddings and chat ----------------------------------------------------------------------------------
    def embed(self, model, texts):
        """One vector per text."""
        if self.server == "ollama":
            out = self._json("/api/embed", {"model": model, "input": texts, "truncate": True,
                                            "keep_alive": "15m"}, timeout=900)
            return out["embeddings"]
        out = self._json("/v1/embeddings", {"model": model, "input": texts}, timeout=900)
        return [d["embedding"] for d in sorted(out["data"], key=lambda d: d["index"])]

    def chat(self, model, messages, num_ctx=8192, temperature=0.1, max_tokens=None):
        """Stream the reply as text pieces."""
        if self.server == "ollama":
            options = {"num_ctx": num_ctx, "temperature": temperature}
            if max_tokens:
                options["num_predict"] = max_tokens
            body = {"model": model, "messages": messages, "stream": True, "think": False, "keep_alive": "30m",
                    "options": options}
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
        body = {"model": model, "messages": messages, "stream": True, "temperature": temperature,
                **({"max_tokens": max_tokens} if max_tokens else {})}
        with self._request("/v1/chat/completions", body, timeout=1800) as r:
            for raw in r:
                line = raw.decode().strip()
                if not line.startswith("data:") or line == "data: [DONE]":
                    continue
                delta = json.loads(line[5:])["choices"][0].get("delta", {})
                if delta.get("content"):
                    yield delta["content"]
