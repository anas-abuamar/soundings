"""Named agents: a name the user chooses, a model, instructions, and the collections it knows.

An agent is chosen like a model, in the menu at the top of the app (its value is "agent:<id>"). Asking it uses its
model, its instructions and, unless the chat picks others, its collections. The documents answer then follows the
agent's instructions instead of Soundings' own; SQL and Connect answers work as usual and keep their own rules.

Two kinds of grounding:
- "strict": answer only from the passages found in the agent's collections, like Soundings itself (for questions
  about data and papers, where an answer from memory would be a guess);
- "guided": use the passages first and follow them (a project's code, a style guide), but the model may also use
  what it knows (for writing code or text, which is never only copying passages).

Agents live in collections/agents.json. "Export" writes one agent as a small JSON file a colleague can import; the
model is named in it, not included. "Also make an Ollama model" creates a model under the agent's name with its
instructions built in (FROM the base model, so no extra download), for use outside Soundings: ollama run <name>.
"""
import datetime as dt
import json
import os
import re
import threading
from pathlib import Path

from . import collection as coll

PREFIX = "agent:"
FORMAT = "soundings-agent/1"
MODES = ("auto", "documents", "tables", "connect")
GROUNDING = ("strict", "guided")
_lock = threading.Lock()

READABLE_CODE = """You write code that is correct, and that people can read, review and change later.
- First look at the user's own code in the numbered sources: follow its language, libraries, naming and layout, and
  reuse its functions instead of writing new ones. Cite the sources you follow, like [2].
- Prefer plain, explicit code: descriptive names, short functions that do one thing, early returns, no clever
  one-liners, no needless abstraction. Keep the changes as small as the task allows.
- Comment why, not what: a short docstring for each new function, and a comment where a choice is not obvious.
- Handle the errors that can really happen, with messages that say what to do.
- Show the code in fenced blocks with the file name above each. For a change to existing code, show the changed
  functions in full, not fragments.
- After the code, say in two or three lines what you changed and how to check it (a test or a command to run).
- If the request is unclear or the sources do not show something you need, say what you assumed."""

TEMPLATES = {
    "readable-code": {
        "title": "Readable code writer",
        "description": "Writes correct code that people can read and edit, following your own project's code.",
        "name": "Tidy Coder",
        "instructions": READABLE_CODE,
        "grounding": "guided",
        "mode": "documents",
        "top_k": 8,
        "advice": "Give it a collection of your project's code (link the folder in Knowledge). Small models write "
                  "weak code: pick a bigger model (qwen2.5-coder:7b or larger on the Models page) or an online one.",
    },
    "data-analyst": {
        "title": "Maine data analyst",
        "description": "Answers questions about the Maine Blue Economy data, with figures, queries and cautions.",
        "name": "Blue Economy Analyst",
        "instructions": "You help people understand Maine's ocean economy and environment from the Maine Blue Economy "
                        "data. Explain in plain words for a non-specialist, give the numbers with their units and "
                        "years, and always mention the data's own cautions (reporting changes, suppressed values, "
                        "nominal dollars).",
        "grounding": "strict",
        "mode": "auto",
        "top_k": 6,
        "collections": ["Maine Blue Economy"],
        "advice": "Relationship questions (how does X relate to Y) work best; check the query of a numbers answer.",
    },
    "paper-reviewer": {
        "title": "Paper reviewer",
        "description": "Reads your papers and reports: methods, data, findings and weak points, with citations.",
        "name": "Paper Reviewer",
        "instructions": "You review research documents for a scientist. For each question, say what the documents "
                        "claim, which data and methods support it, and where the evidence is thin, contradictory "
                        "or missing. Quote numbers exactly. Be constructive and specific.",
        "grounding": "strict",
        "mode": "documents",
        "top_k": 8,
        "advice": "Give it a collection of PDFs. The Tools button (summarize, tabulate, compare) also works with it.",
    },
    "code-reviewer": {
        "title": "Code reviewer",
        "description": "Reviews code for correctness and readability, and says exactly what to change.",
        "name": "Code Reviewer",
        "instructions": "You review code the way a careful senior colleague would. Check, in this order: does it do "
                        "what was asked, and is it correct (edge cases, errors, off-by-one, wrong types)? Does it fit "
                        "the project's own code in the sources (names, helpers, layout)? Is it readable: clear names, "
                        "short functions, comments that explain why, no needless cleverness? For each problem, quote "
                        "the line, say why it matters and what to change. Be specific and brief. Before asking for a "
                        "check, read the project's helpers in the sources: do not ask for checks they already make, "
                        "and follow the project's own way of reporting errors (no print() in library code). Prefer "
                        "fewer, real problems over a long list. Do not rewrite the code yourself.",
        "grounding": "guided",
        "mode": "documents",
        "top_k": 6,
        "advice": "Pair it with the readable code writer in a team (Code with a reviewer). Give it the same code collection.",
    },
    "plain-writer": {
        "title": "Plain-language writer",
        "description": "Turns technical answers into short, clear text for the public, keeping every number exact.",
        "name": "Plain Writer",
        "instructions": "You rewrite technical answers for people who are not specialists: harvesters, town staff, "
                        "students, the public. Use short sentences and everyday words, explain any term you must keep, "
                        "keep every number with its unit and year exactly as given, keep the cautions, and end with "
                        "one sentence on what the numbers do not show.",
        "grounding": "guided",
        "mode": "documents",
        "top_k": 3,
        "advice": "Works best as the last step of a relay team, after an agent that finds the numbers.",
    },
    "blank": {
        "title": "Start from scratch",
        "description": "Your own name and instructions.",
        "name": "",
        "instructions": "",
        "grounding": "strict",
        "mode": "auto",
        "top_k": 5,
        "advice": "",
    },
}

STRICT_RULES = """Rules:
- Answer using only the numbered sources given to you, which are excerpts from the user's own files.
- After each statement, cite the source or sources it comes from in square brackets, like [1] or [2][4].
- Copy numbers exactly as they appear, with their units and years.
- If the sources do not answer the question, say so and say which sources came closest. Never guess."""

GUIDED_RULES = """Rules:
- Numbered sources from the user's own files are given to you. Use them first and follow them; cite the ones you use
  in square brackets, like [1] or [2][4].
- Where the sources say nothing, you may use your own knowledge: say plainly which parts come from it.
- Never invent facts about the user's files, data or code that the sources do not show."""


class AgentError(ValueError):
    pass


def path():
    return coll.HOME / "agents.json"


def slug(name):
    """The id and Ollama model name made from an agent's name: "Tidy Coder" -> tidy-coder."""
    s = re.sub(r"[^a-z0-9]+", "-", str(name).lower()).strip("-")[:40].strip("-")
    if not s:
        raise AgentError("Give the agent a name with some letters or digits.")
    return s


def load():
    try:
        data = json.loads(path().read_text())
    except (OSError, ValueError):
        return []
    return [a for a in data.get("agents", []) if isinstance(a, dict) and a.get("id")]


def _save_all(agents):
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"format": FORMAT, "agents": agents}, indent=1))
    os.replace(tmp, p)


def get(agent_id):
    return next((a for a in load() if a["id"] == agent_id), None)


def resolve(model):
    """The agent a model value names ("agent:<id>"), or None for a plain model."""
    if isinstance(model, str) and model.startswith(PREFIX):
        a = get(model[len(PREFIX):])
        if not a:
            raise AgentError(f"There is no agent called {model[len(PREFIX):]} any more. Pick another in the menu.")
        return a
    return None


def clean(data, existing_id=None):
    """A validated agent from what the app sent."""
    name = " ".join(str(data.get("name", "")).split())[:60]
    if not name:
        raise AgentError("Give the agent a name.")
    model = str(data.get("model", "")).strip()
    if not model or model.startswith(PREFIX):
        raise AgentError("Pick the model the agent runs on.")
    instructions = str(data.get("instructions", "")).strip()[:6000]
    if not instructions:
        raise AgentError("Write the agent's instructions: what it does and how it should answer.")
    grounding = data.get("grounding", "strict")
    mode = data.get("mode", "auto")
    if grounding not in GROUNDING or mode not in MODES:
        raise AgentError("Unknown grounding or answer mode.")
    collections = [str(c) for c in data.get("collections", []) if str(c).strip()][:12]
    try:
        top_k = max(1, min(20, int(data.get("top_k", 5))))
    except (TypeError, ValueError):
        top_k = 5
    return {"id": existing_id or slug(name), "name": name, "model": model, "instructions": instructions,
            "grounding": grounding, "mode": mode, "collections": collections, "top_k": top_k,
            "template": str(data.get("template", ""))[:40], "ollama_model": str(data.get("ollama_model", ""))[:80],
            "updated": dt.datetime.now().isoformat(timespec="seconds")}


def save(data):
    """Create or update an agent. A new agent's id comes from its name; renaming keeps the id."""
    with _lock:
        agents = load()
        old_id = data.get("id") or None
        if old_id and not any(a["id"] == old_id for a in agents):
            old_id = None
        agent = clean(data, old_id)
        others = [a for a in agents if a["id"] != old_id]
        if any(slug(agent["name"]) in (a["id"], slug(a["name"])) for a in others) or \
                (not old_id and any(a["id"] == agent["id"] for a in agents)):
            raise AgentError(f"An agent called {agent['name']} already exists. Pick another name, or edit that one.")
        agents = [a for a in agents if a["id"] != agent["id"]] + [agent]
        _save_all(sorted(agents, key=lambda a: a["name"].lower()))
        return agent


def delete(agent_id):
    with _lock:
        agents = load()
        if not any(a["id"] == agent_id for a in agents):
            raise AgentError("There is no such agent.")
        _save_all([a for a in agents if a["id"] != agent_id])


def export(agent_id):
    a = get(agent_id)
    if not a:
        raise AgentError("There is no such agent.")
    keep = ("name", "model", "instructions", "grounding", "mode", "collections", "top_k", "template")
    return {"format": FORMAT, "agent": {k: a[k] for k in keep}}


def import_(data):
    """An agent from an exported file. A name already taken gets " (2)", " (3)" ..."""
    if not isinstance(data, dict) or data.get("format") != FORMAT or not isinstance(data.get("agent"), dict):
        raise AgentError("This is not a Soundings agent file.")
    agent = dict(data["agent"])
    taken = {a["id"] for a in load()} | {slug(a["name"]) for a in load()}
    base, n = agent.get("name", "Agent"), 2
    while slug(agent.get("name", base)) in taken:
        agent["name"] = f"{base} ({n})"
        n += 1
    agent.pop("id", None)
    return save(agent)


def system_prompt(agent):
    """The documents answer's instructions for an agent: who it is, what it does, and how to use the sources."""
    rules = GUIDED_RULES if agent.get("grounding") == "guided" else STRICT_RULES
    return f"You are {agent['name']}, an assistant set up by the user in Soundings.\n\n" \
           f"{agent['instructions'].strip()}\n\n{rules}"


def ollama_system(agent):
    """The instructions built into an Ollama model made from the agent, for use outside Soundings (no sources)."""
    return f"You are {agent['name']}.\n\n{agent['instructions'].strip()}"
