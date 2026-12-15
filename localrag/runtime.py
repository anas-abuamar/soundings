"""Make sure Ollama, the program that runs the models, is there and running, so nobody has to install it by hand.

In order, it uses:
1. an Ollama that is already running on this computer;
2. an installed Ollama (the Mac or Windows app, or the `ollama` command), which it starts;
3. the official Ollama build from GitHub, downloaded once into this folder (.ollama/), checked against its published
   SHA-256, and started in the background. Nothing is installed system-wide, and it stops when the app stops.

The models themselves are kept where Ollama always keeps them (~/.ollama/models), so a later Ollama install, or a
second copy of this app, finds them without downloading again.
"""
import hashlib
import os
import platform
import re
import shutil
import subprocess
import tarfile
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

from .models import ModelError, Models

VERSION = "0.40.13"  # pinned; the checksums below are the ones GitHub publishes for these files
ASSETS = {
    "darwin": ("ollama-darwin.tgz", 186_689_993,
               "bae29252232b9e1358cf5801a7d65a07442af18fb5467cb68c7fc3711f59c511"),
    "windows-amd64": ("ollama-windows-amd64.zip", 1_601_969_847,
                      "7afa38624fa62ee5d8293422d0ab084c1bb4603134c7f4dafce11a033b57cc19"),
    "windows-arm64": ("ollama-windows-arm64.zip", 215_929_275,
                      "32324e770eef0416abb77e42a31a9d79bd752bd9c28582e422666ba24550d56c"),
}
URL = "https://github.com/ollama/ollama/releases/download/v{version}/{name}"
HOME = Path(os.environ.get("LOCALRAG_OLLAMA_DIR", Path(__file__).resolve().parent.parent / ".ollama"))
LINUX_HELP = "On Linux, install Ollama with: curl -fsSL https://ollama.com/install.sh | sh"

# What the app shows while this runs. state: checking, downloading, starting, ready, error
STATE = {"state": "checking", "message": "Looking for Ollama", "done": 0, "total": 0, "source": ""}
_lock = threading.Lock()
_proc = None


def _say(state, message, **extra):
    STATE.update(state=state, message=message, **extra)


def running():
    try:
        Models().installed()
        return True
    except ModelError:
        return False


def platform_key():
    system, machine = platform.system(), platform.machine().lower()
    if system == "Darwin":
        return "darwin"
    if system == "Windows":
        return "windows-arm64" if machine in ("arm64", "aarch64") else "windows-amd64"
    return None


def _exe_name():
    return "ollama.exe" if platform.system() == "Windows" else "ollama"


def find_installed():
    """(path, kind) of an Ollama on this computer: "app" for the Mac app, "cli" for a command. Or (None, None)."""
    if platform.system() == "Darwin":
        for app in (Path("/Applications/Ollama.app"), Path.home() / "Applications" / "Ollama.app"):
            if app.exists():
                return app, "app"
    found = shutil.which("ollama")
    if found:
        return Path(found), "cli"
    if platform.system() == "Windows":
        p = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Ollama" / "ollama.exe"
        if p.exists():
            return p, "cli"
    own = HOME / "bin" / _exe_name()
    if own.exists():
        return own, "own"
    return None, None


def _download(key):
    """Fetch the official build into .ollama/bin, checking its size and SHA-256 first."""
    name, size, sha = ASSETS[key]
    HOME.mkdir(parents=True, exist_ok=True)
    part = HOME / (name + ".part")
    _say("downloading", f"Downloading Ollama {VERSION} from GitHub (once)", done=0, total=size,
         source="github.com/ollama/ollama")
    h = hashlib.sha256()
    req = urllib.request.Request(URL.format(version=VERSION, name=name), headers={"User-Agent": "local-rag"})
    with urllib.request.urlopen(req, timeout=60) as r, open(part, "wb") as out:
        done = 0
        while block := r.read(1 << 20):
            out.write(block)
            h.update(block)
            done += len(block)
            STATE["done"] = done
    if done != size or h.hexdigest() != sha:
        part.unlink(missing_ok=True)
        raise RuntimeError("the Ollama download did not match its published checksum, so it was deleted. Try again.")
    _say("starting", "Unpacking Ollama")
    dest = HOME / "bin"
    shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True)
    if name.endswith(".zip"):
        with zipfile.ZipFile(part) as z:
            z.extractall(dest)
    else:
        with tarfile.open(part) as t:
            t.extractall(dest, filter="data")
    part.unlink()
    exe = dest / _exe_name()
    if not exe.exists():  # some builds keep the program in a subfolder
        exe = next(dest.rglob(_exe_name()))
    exe.chmod(0o755)
    return exe


def _start(path, kind):
    global _proc
    if kind == "app":
        subprocess.run(["open", "-g", "-a", str(path)], check=False)
        return
    HOME.mkdir(parents=True, exist_ok=True)
    log = open(HOME / "serve.log", "ab")
    env = {**os.environ, "OLLAMA_HOST": "127.0.0.1:11434"}
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    _proc = subprocess.Popen([str(path), "serve"], stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                             env=env, creationflags=flags)


def ensure(wait=45):
    """Get Ollama running. Returns True when it answers. Progress and problems are kept in STATE."""
    if not _lock.acquire(blocking=False):
        return False  # another thread is already on it
    try:
        _say("checking", "Looking for Ollama", done=0, total=0)
        if running():
            _say("ready", "Ollama is running", source="already running")
            return True
        path, kind = find_installed()
        if path is None:
            key = platform_key()
            if key is None:
                _say("error", f"Ollama is not installed. {LINUX_HELP}, then start this app again.")
                return False
            path, kind = _download(key), "own"
        _say("starting", "Starting Ollama", source={"app": "the Ollama app", "cli": str(path), "own": "this folder"}[kind])
        _start(path, kind)
        for _ in range(wait * 2):
            if running():
                _say("ready", "Ollama is running")
                return True
            if _proc is not None and _proc.poll() is not None:
                break
            time.sleep(0.5)
        _say("error", "Ollama did not start. " + (f"Its log is in {HOME / 'serve.log'}." if _proc else
                                                  "Open the Ollama app yourself, then click Try again."))
        return False
    except Exception as e:
        _say("error", f"Could not set up Ollama: {e}")
        return False
    finally:
        _lock.release()


def _version(text):
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", text or "")
    return tuple(map(int, m.groups())) if m else None


def running_version():
    """The running Ollama's version, like "0.40.13", or "" if none answers."""
    try:
        return Models()._json("/api/version", timeout=5).get("version", "")
    except ModelError:
        return ""


def too_old():
    """True if the running Ollama is older than the one this app brings. New builds of models (gemma4's among them)
    refuse to download into an old Ollama: "requires a newer version of Ollama"."""
    v = _version(running_version())
    return v is not None and v < _version(VERSION)


def use_own(wait=45):
    """Swap an Ollama that is too old for a model for this app's own copy (downloaded once into .ollama/), and
    return True once a new enough Ollama runs. Only an old Ollama that this app started is swapped: one you started
    yourself, or the Ollama app, is left alone (and False is returned). The models stay where they are."""
    with _lock:
        if not too_old():
            return True
        if _proc is None or platform_key() is None:
            return False
        try:
            stop()
            own = HOME / "bin" / _exe_name()
            if own.exists():
                said = subprocess.run([str(own), "--version"], capture_output=True, text=True, timeout=20)
            exe = own if own.exists() and _version(said.stdout + said.stderr) == _version(VERSION) else _download(platform_key())
            _say("starting", "Starting this app's own Ollama", source="this folder")
            _start(exe, "own")
            for _ in range(wait * 2):
                if running():
                    _say("ready", "Ollama is running")
                    return not too_old()
                if _proc.poll() is not None:
                    break
                time.sleep(0.5)
            _say("error", f"Ollama did not start. Its log is in {HOME / 'serve.log'}.")
        except Exception as e:
            _say("error", f"Could not set up Ollama: {e}")
        return False


def stop():
    """Stop the Ollama this app started (an Ollama you run yourself is left alone)."""
    global _proc
    if _proc is not None and _proc.poll() is None:
        _proc.terminate()
        try:
            _proc.wait(10)
        except subprocess.TimeoutExpired:
            _proc.kill()
    _proc = None
