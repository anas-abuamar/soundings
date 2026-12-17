"""Agent teams: several named agents (agents.py) working on one question together.

A team is chosen like a model ("team:<id>"). Three ways of working:
- "panel":  each member answers the question its own way (with its model, instructions and collections, through the
            usual documents, SQL or Connect answer); then the lead combines the answers, saying where they agree,
            where they differ, and what is still open.
- "relay":  the first member answers the question; each next member takes the previous one's work and does its own
            step with it (turn numbers into a plain summary, check it, translate it ...). The last step is the answer.
- "review": the first member (the writer) drafts; the second (the reviewer) critiques the draft against its own
            instructions; the writer revises. One to three rounds. The last revision is the answer.

Each step streams progress ({"stage"}), and each finished step is sent as {"team_step": {...}} so the app can show it
(and the chat keeps it). The final step streams as the answer's text. Everything runs one step after another: a team
of three on a laptop without a graphics card takes several times as long as one answer.

Teams live in collections/teams.json next to agents.json. A ready-made team (TEMPLATES) creates the agents it needs
from agent templates when they are missing.
"""
import datetime as dt
import json
import os
import threading

from . import agents
from . import collection as coll

PREFIX = "team:"
FORMAT = "soundings-team/1"
PATTERNS = ("panel", "relay", "review")
_lock = threading.Lock()

TEMPLATES = {
    "code-review": {
        "title": "Code with a reviewer",
        "description": "Tidy Coder writes the code, Code Reviewer checks it for correctness and readability, Tidy Coder "
                       "revises.",
        "name": "Code Review Team", "pattern": "review", "rounds": 1,
        "members": ["readable-code", "code-reviewer"],
    },
    "data-explained": {
        "title": "Data question, explained",
        "description": "The Maine data analyst finds the numbers and their cautions; a plain-language writer turns them "
                       "into a short summary anyone can read.",
        "name": "Explained Data Team", "pattern": "relay", "rounds": 1,
        "members": ["data-analyst", "plain-writer"],
    },
    "literature-panel": {
        "title": "Data and papers panel",
        "description": "The data analyst and the paper reviewer each answer; the paper reviewer then combines both views.",
        "name": "Data and Papers Panel", "pattern": "panel", "rounds": 1,
        "members": ["data-analyst", "paper-reviewer"], "lead": "paper-reviewer",
    },
}

PANEL_LEAD = """You lead a panel. Other members of the panel answered the user's question; their answers are below, each
under its member's name. Combine them into one answer: what they agree on, where they differ and why, and what is
still open. Refer to members by name. Keep the numbers and citations exactly as the members gave them; add nothing
they did not say."""
RELAY_STEP = """You are one step in a relay. The user's question and the previous step's work are below. Do your own part
with that work, as your instructions say, and give the result: keep every number exactly as it is given."""
REVIEW_STEP = """You review a draft for the user's request, as your instructions say. List the problems you find, most
important first, each with what to change. Only real problems: if the draft is good, say so plainly and stop. Do not
rewrite the draft; the writer does that."""
REVISE_STEP = """Revise your draft for the user's request using the reviewer's comments below. Fix every point you agree
with, say in one line any you do not follow and why, and give the complete revised answer."""


class TeamError(ValueError):
    pass


def path():
    return coll.HOME / "teams.json"


def load():
    try:
        data = json.loads(path().read_text())
    except (OSError, ValueError):
        return []
    return [t for t in data.get("teams", []) if isinstance(t, dict) and t.get("id")]


def _save_all(teams):
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"format": FORMAT, "teams": teams}, indent=1))
    os.replace(tmp, p)


def get(team_id):
    return next((t for t in load() if t["id"] == team_id), None)


def resolve(model):
    """The team a model value names ("team:<id>"), or None."""
    if isinstance(model, str) and model.startswith(PREFIX):
        t = get(model[len(PREFIX):])
        if not t:
            raise TeamError(f"There is no team called {model[len(PREFIX):]} any more. Pick another in the menu.")
        return t
    return None


def clean(data, existing_id=None):
    name = " ".join(str(data.get("name", "")).split())[:60]
    if not name:
        raise TeamError("Give the team a name.")
    pattern = data.get("pattern")
    if pattern not in PATTERNS:
        raise TeamError("Pick how the team works: panel, relay or review.")
    known = {a["id"] for a in agents.load()}
    members = [str(m) for m in data.get("members", []) if str(m)]
    if len(members) < 2:
        raise TeamError("A team needs at least two agents.")
    missing = [m for m in members if m not in known]
    if missing:
        raise TeamError(f"These agents do not exist: {', '.join(missing)}.")
    if pattern == "review" and len(members) != 2:
        raise TeamError("A writer-and-reviewer team has exactly two agents: the writer, then the reviewer.")
    if len(members) > 5:
        raise TeamError("A team has at most five agents.")
    lead = str(data.get("lead") or members[0])
    if pattern == "panel" and lead not in known:
        raise TeamError("Pick the panel's lead from your agents.")
    try:
        rounds = max(1, min(3, int(data.get("rounds", 1))))
    except (TypeError, ValueError):
        rounds = 1
    return {"id": existing_id or agents.slug(name), "name": name, "pattern": pattern, "members": members,
            "lead": lead if pattern == "panel" else "", "rounds": rounds if pattern == "review" else 1,
            "updated": dt.datetime.now().isoformat(timespec="seconds")}


def save(data):
    with _lock:
        teams = load()
        old_id = data.get("id") or None
        if old_id and not any(t["id"] == old_id for t in teams):
            old_id = None
        team = clean(data, old_id)
        taken = {a["id"] for a in agents.load()} | {t["id"] for t in teams if t["id"] != old_id}
        if not old_id and team["id"] in taken:
            raise TeamError(f"The name {team['name']} is taken by an agent or a team. Pick another.")
        teams = [t for t in teams if t["id"] != team["id"]] + [team]
        _save_all(sorted(teams, key=lambda t: t["name"].lower()))
        return team


def delete(team_id):
    with _lock:
        teams = load()
        if not any(t["id"] == team_id for t in teams):
            raise TeamError("There is no such team.")
        _save_all([t for t in teams if t["id"] != team_id])


def from_template(template_id, model):
    """Make a ready-made team, creating from their templates the agents it needs that do not exist yet (named after
    the template, on the given model). Returns (team, [names of agents made])."""
    tpl = TEMPLATES.get(template_id)
    if not tpl:
        raise TeamError("There is no such ready-made team.")
    have = {a.get("template"): a for a in agents.load()}
    made, ids = [], []
    for at in tpl["members"]:
        a = have.get(at)
        if not a:
            t = agents.TEMPLATES[at]
            name, n = t["name"], 2
            while agents.slug(name) in {x["id"] for x in agents.load()}:
                name, n = f"{t['name']} {n}", n + 1
            a = agents.save({"name": name, "model": model, "instructions": t["instructions"], "template": at,
                             "grounding": t["grounding"], "mode": t["mode"], "top_k": t["top_k"],
                             "collections": [c for c in t.get("collections", []) if (coll.HOME / c).exists()]})
            made.append(a["name"])
        ids.append(a["id"])
    lead = ids[tpl["members"].index(tpl["lead"])] if tpl.get("lead") else ""
    name, n = tpl["name"], 2
    while agents.slug(name) in {t["id"] for t in load()} | {a["id"] for a in agents.load()}:
        name, n = f"{tpl['name']} {n}", n + 1
    team = save({"name": name, "pattern": tpl["pattern"], "members": ids, "lead": lead, "rounds": tpl["rounds"]})
    return team, made


def steps_planned(team):
    """How many model answers a team runs, for the app's time estimate."""
    n = len(team["members"])
    return n + 1 if team["pattern"] == "panel" else n if team["pattern"] == "relay" else 1 + 2 * team["rounds"]


# -- running a team ---------------------------------------------------------------------------------------------
def run(ws, question, team, history=None):
    """Yield the events of a team's answer (see the module docstring). ws is the chat's Workspace."""
    members = [agents.get(m) for m in team["members"]]
    if any(m is None for m in members):
        raise TeamError("An agent of this team was deleted. Edit the team.")
    total = steps_planned(team)
    yield {"team": {"id": team["id"], "name": team["name"], "pattern": team["pattern"], "steps": total,
                    "members": [m["name"] for m in members]}}
    count = [0]

    def answer(agent, role):  # a member answers the question itself, through the usual routes
        count[0] += 1
        yield {"stage": f"Step {count[0]} of {total}: {agent['name']} {role}"}
        out = {"text": "", "sources": [], "route": ""}
        for ev in _workspace_for(ws, agent).ask(question, agents.PREFIX + agent["id"], history=history):
            if "text" in ev:
                out["text"] += ev["text"]
            elif "sources" in ev:
                out["sources"] = ev["sources"]
            elif "route" in ev:
                out["route"] = ev["route"]
            elif "sql" in ev:
                out["sql"] = ev.get("sql")
            elif "connect" in ev:
                out["connect"] = {k: ev["connect"].get(k) for k in ("figures", "cautions") if k in ev["connect"]}
            elif "stage" in ev:
                yield {"stage": f"Step {count[0]} of {total}: {agent['name']} {role} ({ev['stage'].lower()})"}
        return out

    def work(agent, role, system_extra, task, stream):  # a member works on earlier steps' output
        count[0] += 1
        yield {"stage": f"Step {count[0]} of {total}: {agent['name']} {role}"}
        w = _workspace_for(ws, agent)
        hits = []
        if agent.get("collections"):
            try:
                hits = w.search(question, agent.get("top_k"))
            except coll.CollectionError:
                hits = []
        sources = "\n\n".join(f"[{h['n']}] {h['file']}{', ' + h['where'] if h['where'] else ''}\n{h['text']}"
                              for h in hits)
        messages = [{"role": "system", "content": agents.system_prompt(agent) + "\n\n" + system_extra},
                    {"role": "user", "content": (f"Sources:\n\n{sources}\n\n" if sources else "") + task}]
        chat = w.chat_model(agent["model"])
        text = ""
        if stream and hits:
            yield {"sources": hits}
        for piece in w.models().chat(chat, messages):
            text += piece
            if stream:
                yield {"text": piece}
        return {"text": text, "sources": hits}

    def step(agent, role, result):
        return {"team_step": {"agent": agent["name"], "role": role, "text": result["text"],
                              "sources": [{"n": s["n"], "file": s["file"], "where": s.get("where", "")}
                                          for s in result.get("sources", [])],
                              **({"sql": result["sql"]} if result.get("sql") else {}),
                              **({"figures": result["connect"].get("figures")} if result.get("connect") else {})}}

    if team["pattern"] == "panel":
        lead = agents.get(team["lead"]) or members[0]
        answers = []
        for m in members:
            r = yield from answer(m, "answers")
            answers.append((m, r))
            yield step(m, "answer", r)
        task = f"Question: {question}\n\n" + "\n\n".join(f"### {m['name']}\n{r['text']}" for m, r in answers)
        r = yield from work(lead, "combines the answers", PANEL_LEAD, task, stream=True)
        yield step(lead, "combined answer", {**r, "sources": []})
    elif team["pattern"] == "relay":
        r = yield from answer(members[0], "answers")
        yield step(members[0], "answer", r)
        prev, prev_agent = r, members[0]
        for i, m in enumerate(members[1:], 1):
            last = i == len(members) - 1
            task = f"Question: {question}\n\nPrevious step, by {prev_agent['name']}:\n{prev['text']}"
            r = yield from work(m, "takes the next step", RELAY_STEP, task, stream=last)
            yield step(m, "next step", r)
            prev, prev_agent = r, m
    else:  # review
        writer, reviewer = members
        draft = yield from answer(writer, "drafts")
        yield step(writer, "draft", draft)
        for rnd in range(team["rounds"]):
            last = rnd == team["rounds"] - 1
            critique = yield from work(reviewer, "reviews the draft", REVIEW_STEP,
                                       f"Request: {question}\n\nDraft by {writer['name']}:\n{draft['text']}", stream=False)
            yield step(reviewer, "review", critique)
            draft = yield from work(writer, "revises", REVISE_STEP,
                                    f"Request: {question}\n\nYour draft:\n{draft['text']}\n\nReview by "
                                    f"{reviewer['name']}:\n{critique['text']}", stream=last)
            yield step(writer, "revision", draft)


def _workspace_for(ws, agent):
    """The workspace a member answers from: its own collections when they exist, else the chat's."""
    names = [c for c in agent.get("collections", []) if (coll.HOME / c).exists()]
    if not names:
        return ws
    try:
        return coll.Workspace.open(names)
    except coll.CollectionError:
        return ws


def describe(team):
    """One line on how a team works, for the app."""
    names = [(agents.get(m) or {"name": m})["name"] for m in team["members"]]
    if team["pattern"] == "panel":
        lead = (agents.get(team["lead"]) or {"name": team["lead"]})["name"]
        return f"Panel: {', '.join(names)} each answer; {lead} combines"
    if team["pattern"] == "relay":
        return "Relay: " + " → ".join(names)
    return f"{names[0]} writes, {names[1]} reviews" + (f", {team['rounds']} rounds" if team["rounds"] > 1 else "")

