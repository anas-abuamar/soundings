"""Updating Soundings in place, from its GitHub releases, keeping everything that is the user's.

check()  asks GitHub for the newest release (at most every six hours) and compares it with this version.
apply()  downloads the matching zip (the Blue Economy edition if this copy has its ready-made collections, else the
         program alone), unpacks it beside this folder's files, moves the current program files into
         .update/previous/, and puts the new ones in their place. It keeps:
           - collections/: your collections, chats, notebooks, agents and online-service key (the ready-made
             collections of the Blue Economy edition are replaced by the new version's, the old ones kept in the
             backup);
           - .venv, .uv and .ollama: Python, its packages and Soundings' own Ollama (start.sh brings the packages up
             to date); the models, which Ollama keeps in your home folder.
         Then the app restarts itself (Mac and Linux) or asks to be started again (Windows).
undo()   puts the previous version back from .update/previous/ (the version you updated from).

A copy that is a git checkout (a developer's) is never updated this way: use git there.
SOUNDINGS_UPDATE_API may point at another release API (for tests), for example a file:// URL of a saved answer.
"""
import json
import os
import re
import shutil
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

from . import collection as coll

APP = Path(__file__).resolve().parent.parent
API = os.environ.get("SOUNDINGS_UPDATE_API", "https://api.github.com/repos/anas-abuamar/soundings/releases/latest")
WORK = APP / ".update"
KEEP = {"collections", ".venv", ".uv", ".ollama", ".update", ".git", ".DS_Store"}
PACKS = ("Maine Blue Economy", "Maine data library")
CHECK_EVERY = 6 * 3600
STATE = {"state": "idle", "message": "", "done": 0, "total": 0}  # idle, downloading, installing, restarting, error
_cache = {"at": 0, "info": None}
_lock = threading.Lock()


class UpdateError(RuntimeError):
    pass


def version_of(folder=None):
    m = re.search(r'^version = "([^"]+)"', (Path(folder or APP) / "pyproject.toml").read_text(), re.M)
    return m.group(1) if m else "0"


def newer(a, b):
    """Is version a newer than version b? ("0.7.0" > "0.6.2"; anything after a dash is ignored)"""
    key = lambda v: tuple(int(x) for x in re.findall(r"\d+", v.split("-")[0])[:3])  # noqa: E731
    return key(a) > key(b)


def is_checkout():
    return (APP / ".git").exists()


def edition():
    """"blue-economy" when this copy has the ready-made collections, else "program"."""
    return "blue-economy" if any((coll.HOME / p / "pack.json").exists() for p in PACKS) else "program"


def check(force=False):
    """{current, latest, newer, notes, url, asset, size, can_update, why} (latest None when GitHub cannot be reached)."""
    now = time.time()
    if not force and _cache["info"] and now - _cache["at"] < CHECK_EVERY:
        return _cache["info"]
    current = version_of()
    info = {"current": current, "latest": None, "newer": False, "notes": "", "url": "", "asset": "", "size": 0,
            "can_update": False, "why": "", "edition": edition(), "has_backup": (WORK / "previous").exists()}
    try:
        req = urllib.request.Request(API, headers={"Accept": "application/vnd.github+json",
                                                   "User-Agent": "Soundings-updater"})
        with urllib.request.urlopen(req, timeout=10) as r:
            rel = json.load(r)
    except (OSError, ValueError) as e:
        info["why"] = f"Could not reach GitHub ({e.__class__.__name__})."
        _cache.update(at=now - CHECK_EVERY + 600, info=info)  # try again in ten minutes
        return info
    latest = str(rel.get("tag_name", "")).lstrip("v")
    want = "soundings-blue-economy.zip" if info["edition"] == "blue-economy" else "soundings.zip"
    asset = next((a for a in rel.get("assets", []) if a.get("name") == want), None)
    info.update(latest=latest, newer=bool(latest) and newer(latest, current), notes=str(rel.get("body", ""))[:6000],
                url=str(rel.get("html_url", "")))
    if asset:
        info.update(asset=asset.get("browser_download_url", ""), size=int(asset.get("size") or 0))
    if is_checkout():
        info["why"] = "This copy is a git checkout: update it with git pull."
    elif info["newer"] and not asset:
        info["why"] = f"The release has no {want}."
    info["can_update"] = info["newer"] and bool(asset) and not is_checkout()
    _cache.update(at=now, info=info)
    return info


def _say(state, message, **extra):
    STATE.update(state=state, message=message, **extra)


def _download(url, dest, total):
    req = urllib.request.Request(url, headers={"User-Agent": "Soundings-updater"})
    with urllib.request.urlopen(req, timeout=60) as r, open(dest, "wb") as f:
        total = int(r.headers.get("Content-Length") or total or 0)
        done = 0
        while block := r.read(1 << 20):
            f.write(block)
            done += len(block)
            _say("downloading", "Downloading the new version", done=done, total=total)


def _move_into(src_dir, names, dest_dir):
    dest_dir.mkdir(parents=True, exist_ok=True)
    for name in names:
        if (src_dir / name).exists() or (src_dir / name).is_symlink():
            shutil.move(str(src_dir / name), str(dest_dir / name))


def _swap(new_root, backup):
    """Move this copy's program files (and its ready-made collections) to backup, then the new ones into place."""
    program = [p.name for p in APP.iterdir() if p.name not in KEEP]
    _move_into(APP, program, backup)
    _move_into(new_root, [p.name for p in new_root.iterdir() if p.name != "collections"], APP)
    packs = [p.name for p in (new_root / "collections").iterdir()] if (new_root / "collections").exists() else []
    if packs:
        _move_into(coll.HOME, [p for p in packs if (coll.HOME / p).exists()], backup / "collections")
        _move_into(new_root / "collections", packs, coll.HOME)


def apply():
    """Download and install the newest release. Returns the new version. Runs once at a time."""
    if not _lock.acquire(blocking=False):
        raise UpdateError("An update is already running.")
    STATE["swapping"] = False
    try:
        info = check(force=True)
        if not info["can_update"]:
            raise UpdateError(info["why"] or "Soundings is up to date.")
        if WORK.exists():
            shutil.rmtree(WORK)
        WORK.mkdir()
        zpath = WORK / "new.zip"
        _download(info["asset"], zpath, info["size"])
        _say("installing", "Installing it")
        with zipfile.ZipFile(zpath) as z:
            names = z.namelist()
            if not names or any(n.startswith("/") or ".." in Path(n).parts for n in names):
                raise UpdateError("The download is not a Soundings release.")
            z.extractall(WORK / "new")
        new_root = WORK / "new" / "local-rag"
        if not (new_root / "pyproject.toml").exists() or not (new_root / "localrag").is_dir():
            raise UpdateError("The download is not a Soundings release.")
        got = version_of(new_root)
        if got != info["latest"]:
            raise UpdateError(f"The download is version {got}, not {info['latest']}.")
        backup = WORK / "previous"  # undo() works from here, also after a swap that stopped partway
        backup.mkdir()
        (backup / "VERSION").write_text(info["current"])
        _say("installing", "Installing it", swapping=True)
        _swap(new_root, backup)
        shutil.rmtree(WORK / "new", ignore_errors=True)
        zpath.unlink(missing_ok=True)
        _cache.update(at=0, info=None)
        _say("installed", f"Updated to {got}", done=0, total=0, swapping=False)
        return got
    except UpdateError as e:
        _say("error", str(e))
        raise
    except Exception as e:
        if STATE.get("swapping"):
            _say("error", f"The update stopped partway ({e}). Use Undo the update to go back to {version_of(WORK / 'previous') if (WORK / 'previous' / 'pyproject.toml').exists() else 'the earlier version'}.")
        else:
            _say("error", f"The update failed ({e}). Your version is unchanged.")
        raise UpdateError(STATE["message"]) from e
    finally:
        _lock.release()


def undo():
    """Put back the version this copy was updated from."""
    prev = WORK / "previous"
    if not prev.exists():
        raise UpdateError("There is no earlier version to go back to.")
    old = (prev / "VERSION").read_text().strip() if (prev / "VERSION").exists() else "the earlier version"
    (prev / "VERSION").unlink(missing_ok=True)
    undone = WORK / f"undone-{version_of()}"
    if undone.exists():
        shutil.rmtree(undone)
    _swap(prev, undone)
    shutil.rmtree(prev, ignore_errors=True)
    _cache.update(at=0, info=None)
    _say("installed", f"Back to {old}")
    return old
