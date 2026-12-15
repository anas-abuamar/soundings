"""An online model service for the answers, for computers that should not run a language model themselves.

Any service that speaks the OpenAI chat API works with your own API key: OpenAI, Google Gemini, Anthropic Claude,
OpenRouter, Groq, Mistral, or a lab server running vLLM. The search model still runs on this computer, so your files
and the index stay here; each question sends the question, and the passages or table rows found for it, to the
service. Collections marked to stay on this computer (local_only) are never sent: see Workspace.chat_model.

In the app an online model is named "online:<its name>", so it sits in the same menu as the models on this computer.
The address, key and model names are kept in collections/online.json, readable only by you, or the key can come from
the LOCALRAG_ONLINE_KEY environment variable instead.
"""
import json
import os
import re
import urllib.parse

from .models import ModelError, Models, is_embed_model

PREFIX = "online:"
# Models a chat service lists that cannot write answers (pictures, speech, moderation, embeddings)
NOT_CHAT = re.compile(r"embed|whisper|tts|dall-e|image|audio|realtime|transcribe|moderation|search|computer-use|"
                      r"babbage|davinci|veo|imagen|lyria|aqa", re.I)


def _file():
    from . import collection  # here, not at the top: collection imports models, which imports this module
    return collection.HOME / "online.json"


def load():
    """{"base_url", "api_key", "models"}; empty values when nothing is set up."""
    try:
        cfg = json.loads(_file().read_text())
    except (OSError, ValueError):
        cfg = {}
    cfg = {"base_url": cfg.get("base_url", ""), "api_key": cfg.get("api_key", ""), "models": cfg.get("models", [])}
    if os.environ.get("LOCALRAG_ONLINE_KEY"):
        cfg["api_key"] = os.environ["LOCALRAG_ONLINE_KEY"]
    return cfg


def models():
    """The online models the person picked, as the app names them (online:<name>)."""
    cfg = load()
    return [PREFIX + m for m in cfg["models"]] if cfg["base_url"] else []


def is_online(model):
    return bool(model) and model.startswith(PREFIX)


def host(base_url):
    return urllib.parse.urlsplit(base_url).hostname or base_url


def check_url(base_url):
    base_url = base_url.strip().rstrip("/")
    parts = urllib.parse.urlsplit(base_url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ModelError("Give the service's full address, starting with https://, like https://api.openai.com/v1.")
    if parts.scheme == "http" and parts.hostname not in ("localhost", "127.0.0.1", "::1"):
        raise ModelError("Use the https:// address, so your key and questions travel encrypted.")
    return base_url


def client(base_url=None, api_key=None):
    cfg = load()
    base_url = base_url or cfg["base_url"]
    if not base_url:
        raise ModelError("No online service is set up. Add one on the Models page.")
    return Models("openai", base_url, api_key if api_key is not None else cfg["api_key"])


def list_models(base_url, api_key):
    """The chat models the service offers, or [] if it does not list them. Raises ModelError for a wrong key."""
    names = sorted(str(m.get("id", "")) for m in client(base_url, api_key)._json("/models", timeout=15).get("data", []))
    return [n for n in names if n and not is_embed_model(n) and not NOT_CHAT.search(n)]


def save(base_url, api_key, names):
    """Keep the service, after checking the key with it. An empty api_key keeps the one saved before."""
    base_url, old = check_url(base_url), load()
    api_key = api_key.strip() or (old["api_key"] if old["base_url"] == base_url else "")
    names = [n.strip().removeprefix(PREFIX) for n in names if n and n.strip()]
    offered = []
    try:
        offered = list_models(base_url, api_key)
    except ModelError as e:
        if "not found" not in str(e).lower() and "404" not in str(e):  # a service without a model list is fine
            raise
    path = _file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"base_url": base_url, "api_key": api_key if not os.environ.get("LOCALRAG_ONLINE_KEY")
                                else "", "models": list(dict.fromkeys(names))}, indent=2))
    path.chmod(0o600)
    return offered


def forget():
    _file().unlink(missing_ok=True)


def public():
    """What the page may see: never the key itself."""
    cfg = load()
    key = cfg["api_key"]
    return {"base_url": cfg["base_url"], "host": host(cfg["base_url"]) if cfg["base_url"] else "",
            "key_set": bool(key), "key_hint": f"…{key[-4:]}" if len(key) >= 12 else "",
            "key_from_env": bool(os.environ.get("LOCALRAG_ONLINE_KEY")), "models": models()}


def chat(model, messages, temperature=0.1, max_tokens=None, json_schema=None):
    """Stream an answer from the online service. Services differ in what they accept (some refuse a temperature,
    want max_completion_tokens, or ignore JSON schemas), so a refused request is retried without what it named."""
    name = model.removeprefix(PREFIX)
    c = client()
    options = {"temperature": temperature, "max_tokens": max_tokens, "json_schema": json_schema}
    for _ in range(4):
        try:
            pieces = c.chat(name, messages, **options)
            if json_schema:  # the whole reply, as plain JSON even if the service wrapped it in a code block
                text = "".join(pieces).strip()
                yield re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
                return
            first = next(pieces, None)  # a refused request fails here, before anything is shown
            if first is not None:
                yield first
                yield from pieces
            return
        except ModelError as e:
            said = str(e).lower()
            if "max_tokens" in said and options.get("max_tokens") and "max_completion_tokens" not in options:
                options["max_completion_tokens"] = options.pop("max_tokens")
            elif "temperature" in said and options.get("temperature") is not None:
                options["temperature"] = None
            elif ("response_format" in said or "json_schema" in said) and options.get("json_schema"):
                options["json_schema"] = None
            else:
                raise
    raise ModelError(f"{host(load()['base_url'])} kept refusing the request.")
