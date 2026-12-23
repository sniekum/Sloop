#!/usr/bin/env python3
"""
herdr_app.py: the Sloop app. One window for everything: your projects, starting and resuming
runs, the dashboard, and live terminals into every agent.

    python3 herdr_loop.py app             # opens the app window (pywebview), or your browser without it
    python3 herdr_loop.py app --browser   # use your browser even if pywebview is installed
    python3 herdr_loop.py app --serve     # only run the app's server and print its address

Loops run as their own background processes: closing the window never stops a run, and reopening
it reconnects. The app also starts herdr's background server if it isn't running, so you never need
a herdr pane open. Its server listens on 127.0.0.1 only and needs a secret token (kept in
~/.local/state/herdr-loop/app.json), so the address stays the same between launches.
"""
from __future__ import annotations

import atexit
import base64
import fcntl
import gzip
import hashlib
import json
import os
import re
import secrets
import shutil
import signal
import socket
import struct
import subprocess
import sys
import termios
import threading
import time
import traceback
import urllib.request
import webbrowser
from html import escape as html_escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
if getattr(sys.modules.get("__main__"), "Loop", None) and Path(sys.modules["__main__"].__file__).stem == "herdr_loop":
    H = sys.modules["__main__"]  # started as `herdr_loop.py app`: reuse the loaded module
else:
    import herdr_loop as H  # noqa: E402

from sloop.render_assets import IMAGE_TYPES, project_image, inline_katex_css  # noqa: E402
from sloop.refactor import enrich_refactor_progress  # noqa: E402

STATIC_TYPES = {".js": "application/javascript; charset=utf-8", ".css": "text/css; charset=utf-8", ".woff2": "font/woff2",
                ".png": "image/png", ".svg": "image/svg+xml"}  # what /web/ and /vendor/ serve
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
AGENT_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,120}$")
ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-_]")
CTTY = ("import fcntl, os, sys, termios\n"  # make the pty the child's controlling terminal, then run the command
        "req = getattr(termios, 'TIOCSCTTY', 0x20007461 if sys.platform == 'darwin' else 0x540E)\n"
        "try:\n    fcntl.ioctl(0, req, 0)\nexcept OSError:\n"
        "    try:\n        os.close(os.open(os.ttyname(0), os.O_RDWR))\n    except OSError:\n        pass\n"
        "os.execvp(sys.argv[1], sys.argv[1:])")

LOCK = threading.RLock()
PROCS: dict = {}    # project key -> Popen of a loop this app started
FAILED: dict = {}   # project key -> exit code of a loop that stopped while starting
JOBS: dict = {}     # job id -> {"done", "responses"}: slow commands (messages to agents)
HERDR = {"state": "unknown", "detail": "", "warn": ""}  # warn: herdr isn't the version Sloop was tested with
MODE = {"window": False}


def log_error(msg: str) -> None:
    try:
        logf = H.state_dir() / "app.log"
        H.rotate_file_if_large(logf)
        with open(logf, "a") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg.rstrip() + "\n")
    except OSError:
        pass


# ─────────────────────────────── environment ───────────────────────────────
def augment_path() -> None:
    """Apps opened from the Dock get a bare PATH; add the usual places for herdr and the agent CLIs."""
    home = Path.home()
    extra = ["/opt/homebrew/bin", "/opt/homebrew/sbin", "/usr/local/bin", str(home / ".local/bin"),
             str(home / ".cargo/bin"), str(home / ".bun/bin"), str(home / ".npm-global/bin"), str(home / "bin")]
    parts = os.environ.get("PATH", "").split(os.pathsep)
    for d in extra:
        if d not in parts and os.path.isdir(d):
            parts.append(d)
    os.environ["PATH"] = os.pathsep.join(p for p in parts if p)


def child_env() -> dict:
    env = dict(os.environ)
    env.pop("PYTHONHOME", None)
    env["PYTHONUNBUFFERED"] = "1"
    return env


# ─────────────────────────────── herdr's server ───────────────────────────────
sock_alive = H.sock_alive


def ensure_herdr() -> str:
    """Make sure herdr's background server is up (it owns the agents' terminals)."""
    with LOCK:
        hb = shutil.which("herdr")
        if not hb:
            HERDR.update(state="missing", detail="herdr isn't on your PATH")
            raise ValueError("herdr isn't installed or isn't on your PATH. Install it (herdr.dev), then try again.")
        if H.herdr_server_up():
            if HERDR["state"] != "started":
                HERDR.update(state="running", detail="")
            HERDR["warn"] = H.herdr_check()
            return HERDR["state"]
        logf = H.state_dir() / "herdr-server.log"
        H.rotate_file_if_large(logf)
        with open(logf, "ab") as f:
            f.write(f"=== {time.strftime('%Y-%m-%d %H:%M:%S')} starting `herdr server`\n".encode())
            f.flush()
            subprocess.Popen(H.herdr_server_argv(), stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT,
                             start_new_session=True, cwd=str(Path.home()), env=child_env())
        for _ in range(60):
            time.sleep(0.25)
            if H.herdr_server_up():
                HERDR.update(state="started", detail="the app started herdr's background server", warn=H.herdr_check())
                return "started"
        HERDR.update(state="unknown", detail=f"started `herdr server` but couldn't confirm it; see {logf}")
        return "unknown"


# ─────────────────────────────── projects and loops ───────────────────────────────
def projects_file() -> Path:
    return H.state_dir() / "projects.json"


CLOSED_MAX = 8   # how many closed projects the list remembers


def _projects_data() -> dict:
    try:
        data = json.loads(projects_file().read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def load_projects() -> list:
    return [p for p in _projects_data().get("projects", []) if isinstance(p, dict) and p.get("path")]


def load_closed() -> list:
    """Projects closed from the list, newest first (`pid`: the run that was stopping when it was closed)."""
    return [c for c in _projects_data().get("closed", []) if isinstance(c, dict) and c.get("path")]


def save_projects(items: list, closed=None) -> None:
    H.save_json(projects_file(), {"projects": items, "closed": load_closed() if closed is None else closed})


def add_project(path: str) -> Path:
    p = Path(path).expanduser()
    if not p.is_dir():
        raise ValueError(f"No folder at {path}")
    repo = H.find_repo(str(p))
    with LOCK:
        items = load_projects()
        if not any(x["path"] == str(repo) for x in items):
            items.append({"path": str(repo), "added": time.time()})
        save_projects(items, [c for c in load_closed() if c["path"] != str(repo)])
    return repo


def remove_project(path: str) -> dict:
    """Close a project: off the list and onto Recently closed. A run still going stops after its current turns."""
    repo = Path(path)
    if starting_proc(repo):
        raise ValueError("Its run is still starting. Close it once it's up.")
    info = live_info(repo)
    if info:
        r = ask(Path(info["sock"]), "stop", [], timeout=10)
        if not r.get("ok"):
            raise ValueError(f"Couldn't stop its run: {r.get('msg') or 'no answer'}")
    entry = {"path": path, "closed": time.time()}
    if info:
        entry["pid"] = info.get("pid")   # so the list doesn't take it back while that run winds down
    with LOCK:
        closed = [entry] + [c for c in load_closed() if c["path"] != path]
        save_projects([x for x in load_projects() if x["path"] != path], closed[:CLOSED_MAX])
    return {"stopped": bool(info)}


def closed_view(listed: list) -> list:
    """Recently closed, for the project list: folders that still exist and aren't listed again."""
    shown = {str(p) for p in listed}
    return [{"path": c["path"], "name": Path(c["path"]).name, "closed": c.get("closed")}
            for c in load_closed() if c["path"] not in shown and Path(c["path"]).is_dir()]


def project_paths() -> list:
    items = load_projects()
    known = {x["path"] for x in items}
    closed = load_closed()
    stopping = {c["path"]: c.get("pid") for c in closed if c.get("pid")}
    for info in H.live_loops():  # loops started elsewhere (a terminal) show up too
        repo = info.get("repo")
        if not repo or repo in known or (repo in stopping and stopping[repo] == info.get("pid")):
            continue
        items.append({"path": repo, "added": time.time()})
        known.add(repo)
        with LOCK:
            save_projects(items, [c for c in load_closed() if c["path"] != repo])
    return [Path(x["path"]) for x in items]


def static_file(base: Path, rel: str):
    """A file under `base` (web/ or vendor/) that the page may load, or None."""
    f = (base / rel).resolve()
    if not str(f).startswith(str(base.resolve()) + os.sep) or not f.is_file() or f.suffix not in STATIC_TYPES:
        return None
    return f


def project_text_preview(repo: Path, rel_path: str, max_bytes: int = 60_000) -> dict:
    """Read-only preview of a text/code/Markdown/image file inside a project (never escaping repo, never in .git)."""
    root = repo.resolve()
    rel_clean = str(rel_path or "").strip().lstrip("/")
    if not rel_clean:
        raise FileNotFoundError("empty path")
    f = (root / rel_clean).resolve()
    if not str(f).startswith(str(root) + os.sep):
        raise FileNotFoundError(rel_clean)
    parts = f.relative_to(root).parts
    if ".git" in parts or not f.is_file():
        raise FileNotFoundError(rel_clean)
    name_low = f.name.lower()
    if name_low == ".env" or name_low.startswith(".env.") or f.suffix.lower() in (".pem", ".key", ".p12", ".pfx"):
        raise PermissionError("sensitive file hidden from preview")
    size = f.stat().st_size
    if f.suffix.lower() in IMAGE_TYPES:
        return {"kind": "image", "path": H.rel(f, root), "size": size}
    with open(f, "rb") as fp:
        raw = fp.read(max_bytes + 1)
    truncated = len(raw) > max_bytes
    raw = raw[:max_bytes]
    if b"\x00" in raw[:4096]:
        return {"kind": "binary", "path": H.rel(f, root), "size": size, "content": ""}
    return {
        "kind": "file",
        "path": H.rel(f, root),
        "ext": f.suffix.lower(),
        "size": size,
        "truncated": truncated,
        "markdown": f.suffix.lower() in (".md", ".markdown"),
        "content": raw.decode("utf-8", "replace"),
    }


def project_fingerprint(repo: Path) -> dict:
    """Cheap stat()-only change fingerprint for SSE live ticks (zero subprocesses)."""
    def sig(p: Path) -> str:
        try:
            st = p.stat()
            return f"{int(st.st_mtime_ns)}:{st.st_size}"
        except OSError:
            return "0"

    root = repo / H.LOOP
    rec = repo / H.RECORD_DIR
    live = live_info(repo)
    return {
        "state": f"{live['pid'] if live else 0}:{sig(root / 'state.json')}:{sig(root / 'NOTES.md')}",
        "record": ":".join(sig(p) for p in (
            rec / "MILESTONES.md", rec / "OBJECTIVE.md", rec / "GOALS.md", rec / H._config.CAPABILITIES_FILE,
            rec / "claims.jsonl", rec / "findings.jsonl", rec / "decisions.jsonl",
            rec / "progress.json", root / "record-pending.json", repo / H.RESULTS_FILE,
        )),
        "feed": sig(root / "feed.jsonl"),
        "briefing": f"{sig(root / 'briefing.json')}:{sig(root / 'briefing.busy')}",
        "glossary": sig(root / "glossary.json"),
        "plain": f"{sig(root / 'plain.json')}:{sig(root / 'plain.busy')}",
        "slides": ":".join(sig(p) for p in (
            root / "slides" / "versions.jsonl", root / "slides" / "deck.html",
            root / "slides" / "busy.json", root / "slides" / "last-error.json",
        )),
        "chat": sig(chat_file(repo)),
        "viz": sig(H.viz_index_file(repo)),
        "storage": f"{sig(root / 'storage.json')}:{sig(root / 'storage-config.json')}",
    }


def known_project(path: str) -> Path:
    p = str(Path(path).expanduser())
    if p not in {str(x) for x in project_paths()}:
        raise ValueError("That folder isn't one of your projects.")
    return Path(p)


def live_info(repo: Path):
    f = H.state_dir() / f"{H.loop_key(repo)}.json"
    try:
        info = json.loads(f.read_text())
        os.kill(int(info["pid"]), 0)
    except (OSError, KeyError, ValueError, json.JSONDecodeError):
        return None
    return info if sock_alive(Path(info["sock"]), 0.5) else None


def ask(sock: Path, cmd: str, args: list, timeout: float = 5.0, on_resp=None) -> dict:
    """One command to a loop's control socket; returns the last response."""
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(timeout)
    try:
        s.connect(str(sock))
        s.sendall((json.dumps({"cmd": cmd, "args": [str(a) for a in args]}) + "\n").encode())
        last = {"ok": False, "msg": "no response"}
        with s.makefile("r") as f:
            for line in f:
                last = json.loads(line)
                if on_resp:
                    on_resp(last)
        return last
    finally:
        s.close()


def read_state(repo: Path):
    try:
        return json.loads((repo / H.LOOP / "state.json").read_text())
    except (OSError, json.JSONDecodeError):
        return None


def run_out(repo: Path) -> Path:
    d = H.state_dir() / "runs"
    d.mkdir(exist_ok=True)
    return d / f"{H.loop_key(repo)}.out"


def tail(path: Path, lines: int = 40) -> str:
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 32_000))
            text = f.read().decode("utf-8", "replace")
    except OSError:
        return ""
    return "\n".join(ANSI.sub("", text).splitlines()[-lines:])


def reap() -> None:
    with LOCK:
        for k, p in list(PROCS.items()):
            if p.poll() is not None:
                if p.returncode not in (0, 130, 143, -signal.SIGTERM, -signal.SIGINT):  # not a stop you asked for
                    FAILED[k] = p.returncode
                PROCS.pop(k, None)


def starting_proc(repo: Path):
    """The loop process this app launched, if it hasn't opened its control socket yet."""
    p = PROCS.get(H.loop_key(repo))
    return p if p is not None and p.poll() is None and not getattr(p, "up", False) else None


def mark_up(repo: Path) -> None:
    p = PROCS.get(H.loop_key(repo))
    if p is not None:
        p.up = True


_HERDR_SESS_CACHE = {"t": 0.0, "by_name": {}}


def herdr_agent_sessions() -> dict:
    """Cached map of live herdr agent name -> session id (15s TTL) so the Agents tab can resolve live models."""
    now = time.time()
    if now - _HERDR_SESS_CACHE["t"] < 15.0:
        return _HERDR_SESS_CACHE["by_name"]
    by_name = {}
    if shutil.which("herdr"):
        try:
            p = subprocess.run(["herdr", "agent", "list"], stdin=subprocess.DEVNULL, capture_output=True,
                               text=True, timeout=3, env=child_env())
            if p.returncode == 0 and p.stdout.strip():
                data = json.loads(p.stdout)
                for a in (data.get("result") or {}).get("agents") or []:
                    nm = a.get("name")
                    sid = (a.get("agent_session") or {}).get("value") if isinstance(a.get("agent_session"), dict) else ""
                    if nm and sid:
                        by_name[nm] = str(sid)
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    _HERDR_SESS_CACHE["t"] = now
    _HERDR_SESS_CACHE["by_name"] = by_name
    return by_name


def enrich_agents_models(agents: list) -> list:
    """Ensure every agent dict carries its resolved concrete model label (works even for already-running loops)."""
    sess = herdr_agent_sessions() if any(a.get("kind") == "claude" for a in agents or []) else {}
    for a in agents or []:
        if a.get("role") in ("explorer", "synthesizer") and a.get("model"):
            continue
        sid = sess.get(a.get("name") or "", "")
        lbl = H._config.agent_model_label(a.get("kind") or "", a.get("role") or "", session_id=sid)
        if lbl or not a.get("model"):
            a["model"] = lbl
    return agents


def agents_from_state(st: dict) -> list:
    out = []
    teams = st.get("teams", {})
    for aid, a in st.get("agents", {}).items():
        team = a.get("team")
        if team and not teams.get(team, {}).get("active"):
            continue
        out.append({"label": aid.replace(".", "-"), "name": a.get("name"), "role": a.get("role"), "team": team,
                    "kind": a.get("kind"), "model": a.get("model") or "",
                    "approach": a.get("approach") or "", "swarm_slot": a.get("swarm_slot") or "",
                    "activity": "", "min": 0, "held": None,
                    "turns": int(a.get("turns", 0) or 0),
                    "turns_since_reset": int(a.get("turns_since_reset", a.get("turns", 0)) or 0)})
    return enrich_agents_models(out)


def project_summary(repo: Path) -> dict:
    d = {"path": str(repo), "name": repo.name, "exists": repo.is_dir(), "running": False, "starting": False,
         "pending": 0, "paused": False, "stopping": False, "phase": None, "teams": [], "run": None}
    info = live_info(repo)
    if info:
        mark_up(repo)
        try:
            s = ask(Path(info["sock"]), "status", [], timeout=3).get("status") or {}
            d.update(running=True, starting=bool(s.get("starting")),
                     pending=len(s.get("pending") or []) + len(s.get("review_errors") or []),
                     review_errors=len(s.get("review_errors") or []),
                     paused=bool(s.get("paused")), stopping=bool(s.get("stopping")), phase=s.get("phase"),
                     teams=[t["id"] for t in s.get("teams", [])], run=s.get("run"),
                     checkpoint=bool(s.get("checkpoint")))
            return d
        except (OSError, ValueError):
            pass
    if starting_proc(repo):
        d["starting"] = True
    st = read_state(repo) if d["exists"] else None
    if st:
        d.update(run=st.get("run_id"), phase=st.get("phase"), paused=bool(st.get("paused")),
                 teams=sorted(t for t, v in st.get("teams", {}).items() if v.get("active")))
    if H.loop_key(repo) in FAILED:
        d["failed"] = True
    return d


def setup_info(repo: Path) -> dict:
    d = {"path": str(repo), "name": repo.name, "exists": repo.is_dir(), "git": False, "branch": None,
         "dirty": False, "goal_files": [], "run": None, "agents": [],
         "defaults": {"checkpoint_every": H.CHECKPOINT_EVERY,
                      "name": re.sub(r"[^a-z0-9]+", "-", repo.name.lower()).strip("-")[:20] or "loop"},
         "output": tail(run_out(repo)), "herdr": dict(HERDR, found=bool(shutil.which("herdr"))),
         "starting": bool(starting_proc(repo))}
    if H.loop_key(repo) in FAILED:
        d["failed"] = FAILED[H.loop_key(repo)]
    if not d["exists"]:
        return d
    d["git"] = H.is_git(repo)
    if d["git"]:
        try:
            d["branch"] = H.git(repo, "rev-parse", "--abbrev-ref", "HEAD")
        except RuntimeError:
            d["branch"] = None
        d["dirty"] = H.dirty(repo)
    d["goal_files"] = H.discover_goal_files(repo)
    d["record"] = (repo / H.RECORD_DIR / "MILESTONES.md").exists()
    pf = H._config.preflight_roles(
        path=child_env().get("PATH"),
        include_reporter=bool(H.SLIDES_AFTER_CHECKPOINT and d["record"]),
    )
    d["preflight"] = {k: pf[k] for k in ("ok", "installed_clis", "missing", "fallbacks", "message", "fallback_note")}
    d["prior_work"] = H.repo_prior_work(repo)
    d["disk_alerts"] = H.storage_alerts_fast(repo)
    if d["record"]:
        ms_list = H.parse_milestones(H.read_text(repo / H.RECORD_DIR / "MILESTONES.md"))
        obj_txt = H.read_text(H.objective_file(repo / H.RECORD_DIR))
        t_clean = re.sub(r"^\s*#\s+[^\n]*\n", "", obj_txt)
        m_q = (re.search(r"^##[ \t]*(?:the[ \t]+)?question\b[^\n]*\n+([\s\S]*?)(?=\n[ \t]*\n|\n#|$)", t_clean, re.I | re.M)
               or re.search(r"^(?!#)(\S[\s\S]*?)(?=\n[ \t]*\n|\n#|$)", t_clean, re.M))
        gist = H.clip_words(re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", m_q.group(1).strip()), 240) if m_q else ""
        d["record_summary"] = {
            "objective_gist": gist,
            "capabilities": len(H.parse_capabilities(H.read_text(repo / H.RECORD_DIR / H._config.CAPABILITIES_FILE))),
            "total": len(ms_list),
            "done": sum(1 for m in ms_list if m.get("status") == "done"),
            "active": [{"id": m["id"], "title": m["title"]} for m in ms_list if m.get("status") == "active"][:3],
            "first": {"id": ms_list[0]["id"], "title": ms_list[0]["title"]} if ms_list else None,
        }
    st = read_state(repo)
    if st:
        d["agents"] = agents_from_state(st)
        d["run"] = {"id": st.get("run_id"), "phase": st.get("phase"), "version": st.get("version", 2),
                    "plan": f"P{int(st.get('plan_no') or 0):03d}", "checkpoints": len(st.get("checkpoints", [])),
                    "paused": bool(st.get("paused")), "branch": st.get("branch"), "code_cleanup": st.get("code_cleanup"),
                    "every": st.get("checkpoint_every"),
                    "teams": [{"id": t, "workstream": v.get("workstream")}
                              for t, v in sorted(st.get("teams", {}).items()) if v.get("active")],
                    "convo": [{"t": time.strftime("%b %d %H:%M", time.localtime(c["t"])), "who": c["who"],
                               "text": c["text"]} for c in st.get("convo", [])[-6:]]}
    return d


def start_run(repo: Path, body: dict) -> dict:
    with LOCK:
        if live_info(repo) or starting_proc(repo):
            raise ValueError("A loop is already running for this project.")
        if not repo.is_dir():
            raise ValueError(f"The folder {repo} doesn't exist any more.")
        key = H.loop_key(repo)
        prev = PROCS.get(key)
        if prev is not None and prev.poll() is None:  # the last loop is still shutting down
            try:
                prev.wait(15)
            except subprocess.TimeoutExpired:
                raise ValueError("The last loop is still shutting down. Try again in a moment.")
        ensure_herdr()
        pf = H._config.preflight_roles(
            path=child_env().get("PATH"),
            include_reporter=bool(H.SLIDES_AFTER_CHECKPOINT and (repo / H.RECORD_DIR / "MILESTONES.md").exists()),
        )
        if not pf["ok"]:
            raise ValueError(pf["message"])
        mode = body.get("mode")
        cmd = [sys.executable, "-u", str(HERE / "herdr_loop.py"), "run", "--repo", str(repo), "--yes"]
        kick = None
        if mode == "new":
            if (repo / H.LOOP / "state.json").exists():  # an earlier run (even an unreadable one) gets archived
                cmd.append("--fresh")
            prompt = str(body.get("prompt") or "").strip()
            if prompt:
                kick = H.state_dir() / f"kickoff-{key}.md"
                kick.write_text(prompt + "\n")
                os.chmod(kick, 0o600)
                cmd += ["--prompt-file", str(kick)]
            if not body.get("branch", True):
                cmd.append("--no-branch")
            name = re.sub(r"[^a-z0-9-]+", "-", str(body.get("name") or "").lower()).strip("-")
            if name:
                cmd += ["--name", name[:20]]
            goals = body.get("goal_files")
            if isinstance(goals, list):
                ok = []
                for g in goals:
                    gp = (repo / str(g)).resolve()
                    if str(gp).startswith(str(repo.resolve())) and gp.is_file():
                        ok.append(H.rel(gp, repo.resolve()))
                cmd += ["--goal-files"] + ok
        elif mode != "resume":
            raise ValueError("mode must be 'new' or 'resume'")
        elif isinstance(body.get("cleanup"), dict):  # the File Explorer's code cleanup, starting a stopped run for it
            cmd += ["--cleanup", json.dumps({k: body["cleanup"].get(k) for k in ("size", "others", "note", "after")})]
        try:
            every = int(body.get("checkpoint_every") or 0)
        except (TypeError, ValueError):
            every = 0
        if every > 0:
            cmd += ["--checkpoint-every", str(every)]
        out = run_out(repo)
        if out.exists() and out.stat().st_size > 2_000_000:
            out.replace(out.with_suffix(".out.1"))
        with open(out, "ab") as f:
            f.write(f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} {'resumed' if mode == 'resume' else 'new run'}"
                    " from the app\n".encode())
            f.flush()
            proc = subprocess.Popen(cmd, cwd=str(repo), stdin=subprocess.DEVNULL, stdout=f, stderr=subprocess.STDOUT,
                                    start_new_session=True, env=child_env())
        PROCS[key] = proc
        FAILED.pop(key, None)
    deadline = time.time() + 45
    while time.time() < deadline:
        if live_info(repo):
            mark_up(repo)
            if kick:
                kick.unlink(missing_ok=True)
            return {"ok": True, "msg": "Started. The agents are starting up."}
        if proc.poll() is not None:
            FAILED[key] = proc.returncode
            return {"ok": False, "msg": "The run stopped right away. Its last output is below.", "output": tail(out, 25)}
        time.sleep(0.25)
    return {"ok": True, "msg": "Still starting (this can take a minute)."}


def loop_sock(repo: Path) -> Path:
    info = live_info(repo)
    if not info:
        raise ValueError("This project's loop isn't running.")
    return Path(info["sock"])


def run_job(sock: Path, cmd: str, args: list) -> str:
    jid = secrets.token_hex(6)
    JOBS[jid] = {"done": False, "responses": [], "t": time.time()}

    def work():
        try:
            ask(sock, cmd, args, timeout=None, on_resp=lambda r: JOBS[jid]["responses"].append(r))
        except (OSError, ValueError) as e:
            JOBS[jid]["responses"].append({"ok": False, "msg": f"lost the loop: {e}"})
        JOBS[jid]["done"] = True
    threading.Thread(target=work, daemon=True).start()
    for k in [k for k, v in JOBS.items() if v["done"] and time.time() - v["t"] > 3600]:
        JOBS.pop(k, None)
    return jid


# ─────────────────────────────── chat about a project ───────────────────────────────
# A question goes to a command-line agent run headless on the user's subscription (claude -p, codex exec, agy -p), in
# the project's folder. It can read the project but not change it: on macOS a sandbox profile refuses every write
# inside the folder, since Codex and Antigravity don't reliably keep to their own read-only settings. Changes it's
# asked for come back as drafts (SLIDES: and PLANNER: lines) that the human sends with a click. Conversations are
# kept in the app's state folder, not in the project.
CHAT_KINDS = ("claude", "codex", "agy")
CHAT_LOCK = threading.Lock()
CHAT_RUNS: dict = {}  # "<repo key>/<thread id>" -> {"proc": Popen or None, "stopped": bool}
CHAT_DRAFT = re.compile(r"^[ \t>*_`-]*(SLIDES|PLANNER|VIZ|ANSWER(?:\s*\(?#?q\d+\)?)?):[ \t]*(.+?)[ \t*_`]*$", re.M)
SANDBOX_EXEC = "/usr/bin/sandbox-exec"
CHAT_INTRO = """# Research Advisor (read-only) for a research project

You're the researcher's **read-only Research Advisor**, helping them understand, critique, and steer an ongoing \
research project run by AI agents with Sloop. A planner sets the plan, and teams (coder + bug reviewer + science \
reviewer) take steps toward it. At checkpoints the reviewers assess progress and the planner re-plans. Answer from \
what's actually in this folder.

**You can read this folder but not change it — and you do not steer the loop directly.** Don't edit, create or \
delete files, and don't run anything that writes.

Pedagogical stance:
- **Ground abstract ideas** in the concrete running examples in `research/OBJECTIVE.md` whenever they exist.
- **Think critically when asked to red-team or advise on a decision:** name hidden assumptions, confounds, \
missing controls, pre-mortem failure modes, and the single cheapest experiment that would settle a doubt.
- **Be honest about uncertainty and reviewer disagreements:** check `.herdr-loop/steps/` and `.herdr-loop/checkpoints/` \
for dissent or overruled concerns, not just the final summary.

Where things are, when they exist:
- `research/OBJECTIVE.md` (`research/GOALS.md` in older projects), `research/CAPABILITIES.md` (when present), and \
`research/MILESTONES.md`: the scientific objective, technical capabilities (stable ideas + evolving approaches), \
running examples, glossary terms, and milestones.
- `research/CLAIMS.md`: the claims, with their status and evidence (details in `research/claims.jsonl`). \
`research/decisions.jsonl`: the researcher's decisions.
- `.herdr-loop/NOTEBOOK.md`: the planner's summary at the last checkpoint. `.herdr-loop/PLAN.md`: the plan. \
`.herdr-loop/STATUS.md`: where the loop is now.
- `.herdr-loop/feed.jsonl`: what happened, one line per step, checkpoint, question and answer.
- `.herdr-loop/steps/NNNN/` and `.herdr-loop/checkpoints/cNN/`: reports and reviews (older ones are archived in \
`.herdr-loop/archive/`).
- `.herdr-loop/results.jsonl`: the experiment registry (including pre-registered hypotheses and expected outcomes).
- `.herdr-loop/slides/deck.html`: the slides, which a reporter agent keeps (one `<section>` per slide).

When the researcher wants a change to happen in the running loop, don't make it yourself: draft it for them to send \
with one click, as a line at the very end of your reply:
- An answer to an open question waiting on the researcher (e.g. `q6`): \
`ANSWER q6: <the answer, in the researcher's voice>` (ALWAYS use `ANSWER <qid>:` rather than `PLANNER:` when \
drafting an answer to an open waiting question, so sending it clears the blockage and unblocks the waiting agent)
- A change to the slides: `SLIDES: <the change, as a request to the reporter>`
- A change to the scientific objective, milestones, or direction of work (not answering a specific open question): \
`PLANNER: <a message to the planner, in the researcher's voice>`
- A data visualization or visual explainer to build in the DataViz tab: \
`VIZ: <what to plot or visually explain>`

One line per draft. They see each draft and decide whether to open or send it."""
RECORD_INTRO = """# The scientific objective, technical capabilities, and milestones of a research project

You're helping a researcher {task}. AI agents work on the project with Sloop, and this record is what they work \
toward:
1. the **scientific objective** (`research/OBJECTIVE.md`): what the project is trying to find out, why it matters, and what counts as scientific proof;
2. the **technical capabilities** (`research/CAPABILITIES.md`, optional but recommended): the 3–6 conceptual pieces/capabilities the approach needs — separating each piece's stable **Idea** (what it must accomplish) from its evolvable **Approach** (current or planned method, which can say *"Open — to be explored in M2"* when unsettled at project start);
3. the **milestones** (`research/MILESTONES.md`): the chronological validation stages toward the objective, each with checkable criteria for when it's done.

**You can read this folder but not change it.** The researcher edits your drafts in the app and saves them there.

Whenever you write or change a draft, put the whole of it in your reply, in a fenced block tagged `objective`, \
`capabilities`, or `milestones`. The researcher's editor takes them from there.

The capabilities (when drafted) must follow this format:

```capabilities
# Technical capabilities

A short sentence on how the pieces connect end-to-end.

## C1: <short conceptual name>
- Status: planned
- Idea: <what this capability must accomplish and what it hands off (stable)>
- Approach: <current or planned technical method/algorithm — or "Open — to be explored in M2" if unsettled>
- Success bar: <what makes this capability count as working vs. failing/declining>
- Milestones: M1, M2
- Source: <where it came from, if imported>

## C2: <short conceptual name>
- Status: planned
...
```

A capability status is one of planned, partial, done, blocked or dropped.

The milestones must follow this format exactly:

```milestones
# Milestones

## M1: <short title>
- Status: active
- Objective: <one or two sentences, on one line>
- Done when:
  - <a criterion a reviewer could check>
  - <another>
- Depends on: <milestone ids, if any>
- Source: <where it came from, if imported>

## M2: <short title>
- Status: planned
...
```

A milestone status is one of planned, active, done, blocked or dropped. Anything else under a capability or milestone is kept as a note."""
RECORD_TASKS = {"setup": "set up the scientific objective, technical capabilities, and milestones of their project",
                "import": "turn their own planning documents into the scientific objective, technical capabilities, and "
                          "milestones of their project",
                "edit": "change the scientific objective, technical capabilities, and milestones of their project (the "
                        "current ones are in `research/`)"}
RECORD_BLOCK = re.compile(r"^```[ \t]*(objective|goals|capabilities|milestones)[^\n]*\n(.*?)^```[ \t]*$", re.M | re.S)


def chat_file(repo: Path) -> Path:
    return H.state_dir() / "chat" / f"{H.loop_key(repo)}.json"


def chat_load(repo: Path) -> dict:
    try:
        d = json.loads(chat_file(repo).read_text())
    except (OSError, ValueError):
        d = {}
    d.setdefault("threads", [])
    d.setdefault("current", "")         # the chat's conversation
    d.setdefault("current_record", "")  # the record editor's
    return d


def chat_save(repo: Path, d: dict) -> None:
    f = chat_file(repo)
    f.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(d))
    os.replace(tmp, f)


def chat_thread(d: dict, tid: str):
    return next((t for t in d["threads"] if t["id"] == tid), None)


def chat_models() -> list:
    out = []
    for m in H.CHAT_MODELS:
        kind = str(m.get("kind", ""))
        out.append({"name": str(m.get("name") or kind), "kind": kind,
                    "ok": kind in CHAT_KINDS and bool(shutil.which(kind))})
    return out


def chat_guard() -> bool:
    return sys.platform == "darwin" and os.path.exists(SANDBOX_EXEC)


def guarded(cmd: list, repo: Path) -> list:
    """cmd, run so that nothing inside the project's folder can be written (macOS; elsewhere cmd as it is)."""
    if not chat_guard():
        return cmd
    real = os.path.realpath(str(repo)).replace("\\", "\\\\").replace('"', '\\"')
    return [SANDBOX_EXEC, "-p", f'(version 1)(allow default)(deny file-write* (subpath "{real}"))'] + cmd


def chat_command(kind: str, args: list, prompt: str, session: str, repo: Path) -> list:
    """The tool's headless command line: read-only where the tool offers it, resuming its session if there is one."""
    args = [str(a) for a in args]
    if kind == "claude":  # the safety flags last, so they win over the user's
        return (["claude", "-p", prompt, "--output-format", "json"] + (["--resume", session] if session else [])
                + args + ["--permission-mode", "dontAsk", "--allowedTools", "Read,Grep,Glob"])
    if kind == "codex":
        if session:
            return (["codex", "exec", "resume", "--json", "--skip-git-repo-check"] + args
                    + ["-c", 'sandbox_mode="read-only"', session, prompt])
        return ["codex", "exec", "--json", "--skip-git-repo-check", "-C", str(repo)] + args + ["-s", "read-only", prompt]
    has_mode = any(a == "--mode" or a.startswith("--mode=") for a in args)
    extra = ["--mode=auto"] if (not has_mode and chat_guard()) else []
    return ["agy", "-p", prompt, "--output-format", "json"] + (["--conversation", session] if session else []) + extra + args


def chat_parse(kind: str, out: str) -> tuple:
    """(reply, session id, error) from a tool's output."""
    if kind == "codex":  # JSON lines: the session, progress messages, the final answer
        sid, texts, err = "", [], ""
        for line in out.splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            item = e.get("item") or {}
            if e.get("type") == "thread.started":
                sid = str(e.get("thread_id") or "")
            elif e.get("type") == "item.completed" and item.get("type") == "agent_message":
                texts.append((item.get("phase") == "final_answer", str(item.get("text") or "")))
            elif e.get("type") in ("error", "turn.failed"):
                err = str(e.get("message") or (e.get("error") or {}).get("message") or "the turn failed")
        final = [t for f, t in texts if f] or [t for _, t in texts]
        return (final[-1] if final else ""), sid, err
    d: dict = {}
    for cand in (out, *reversed(out.strip().splitlines())):
        try:
            d = json.loads(cand)
            break
        except ValueError:
            continue
    if not isinstance(d, dict):
        d = {}
    if kind == "claude":
        res = str(d.get("result") or "")
        return ("", "", res or "it failed") if d.get("is_error") else (res, str(d.get("session_id") or ""), "")
    ok = d.get("status") in (None, "SUCCESS")
    return (str(d.get("response") or "") if ok else ""), str(d.get("conversation_id") or ""), \
        ("" if ok else str(d.get("error") or d.get("status")))


def _thread_request_qid(th: dict) -> str:
    """Return the most recent request question ID (e.g. 'q6') attached in this thread, if any."""
    if not th:
        return ""
    for m in reversed(th.get("msgs") or []):
        ab = m.get("about")
        if not isinstance(ab, dict):
            continue
        if ab.get("kind") == "request" and ab.get("id"):
            return str(ab["id"]).lower()
        found = re.search(r"\bquestion\s+(q\d+)\b", str(ab.get("label") or ""), re.I)
        if found:
            return found.group(1).lower()
    return ""


def _open_questions_hint(repo: Path) -> str:
    """One-line summary of open waiting questions from state.json so Advisor uses ANSWER <qid>:."""
    if not repo:
        return ""
    st = H.load_json(repo / H.LOOP / "state.json", None)
    pend = (st or {}).get("pending") if isinstance(st, dict) else None
    if not pend:
        return ""
    bits = [f"{q.get('id')} (from {q.get('agent') or 'an agent'})" for q in pend if q.get("id")]
    if not bits:
        return ""
    return ("Open waiting question(s) in Command Center: " + ", ".join(bits)
            + ". When drafting an answer to one of them, use `ANSWER <qid>: <reply>` — NOT `PLANNER:`.")


def chat_drafts(text: str, mode: str = "chat", default_qid: str = "") -> tuple:
    """The reply without its drafts, and the drafts: ANSWER/SLIDES/PLANNER/VIZ lines in the chat, or the whole
    objective and milestones in fenced blocks in the record editor (an objective draft keeps its old kind, "goals")."""
    if mode == "record":
        drafts = [{"kind": "goals" if k == "objective" else k, "text": v.strip() + "\n", "sent": 0}
                  for k, v in RECORD_BLOCK.findall(text)]
        return RECORD_BLOCK.sub("", text).strip(), drafts
    drafts = []
    for k, v in CHAT_DRAFT.findall(text):
        ku = k.upper()
        if ku.startswith("ANSWER"):
            qm = re.search(r"(q\d+)", ku, re.I)
            qid = qm.group(1).lower() if qm else str(default_qid or "").lower()
            drafts.append({"kind": "answer", "qid": qid, "text": v.strip(), "sent": 0})
        else:
            drafts.append({"kind": k.lower(), "text": v.strip(), "sent": 0})
    return CHAT_DRAFT.sub("", text).strip(), drafts


def chat_prompt(th: dict, first: bool, repo: Path = None) -> str:
    q = th["msgs"][-2]  # the question; the last message is the reply being written
    parts = []
    if first and th.get("mode") == "record":
        rules = H.load_rules()
        parts += [RECORD_INTRO.format(task=RECORD_TASKS.get(th.get("task", ""), RECORD_TASKS["setup"])),
                  "## How to go about it\n\n" + rules["setup"],
                  "## How to write the objective and milestones\n\n" + rules["goals_milestones"],
                  "## How to write for them\n\n" + rules["writing"]]
        if th.get("files"):
            parts.append("The documents to import:\n" + "\n".join(f"- `{f}`" for f in th["files"]))
    elif first:
        parts += [CHAT_INTRO, "## How to write for them\n\n" + H.load_rules()["writing"]]
    if first:
        earlier = [m for m in th["msgs"][:-2] if m.get("text")][-20:]  # (when switching models)
        if earlier:
            parts.append("## The conversation so far\n\n" + "\n\n".join(
                f"**{'The researcher' if m['who'] == 'you' else m['who']}:**\n{m['text']}" for m in earlier))
    if q.get("looking"):
        parts.append(f"They're looking at {q['looking']} in the app.")
    if q.get("depth") == "technical":
        parts.append("Explanation depth: **Technical** — include exact metrics, equations, statistical checks, file "
                     "paths, and implementation/method details where relevant.")
    elif q.get("depth") == "plain":
        parts.append("Explanation depth: **Plain** — lead with intuition, plain language, and concrete running "
                     "examples; keep code and file paths minimal unless directly asked.")
    if q.get("about"):  # an item they pressed Ask on, or text they selected
        parts.append(f"They're asking about {q['about']['label']}. What the app shows of it:\n\n"
                     + q["about"]["detail"])
    if th.get("mode", "chat") == "chat":
        req_qid = _thread_request_qid(th)
        if req_qid:
            parts.append(f"This conversation concerns open question `{req_qid}`. If you draft a reply to it, "
                         f"use `ANSWER {req_qid}: <the answer>` (not `PLANNER:`) so sending it clears `{req_qid}`.")
        elif repo:
            oh = _open_questions_hint(repo)
            if oh:
                parts.append(oh)
    if q.get("editor"):  # the record editor's text, which may have changes the files don't
        parts.append("What their editor has now (maybe not saved yet):\n\n" + "\n\n".join(
            f"```{'objective' if k == 'goals' else k}\n{v.strip()}\n```" for k, v in q["editor"].items() if v.strip()))
    parts.append("Their question:\n\n" + "\n".join("> " + x for x in q["text"].splitlines()))
    return "\n\n".join(parts)


def kill_group(p, sig) -> None:
    try:
        os.killpg(p.pid, sig)
    except OSError:  # it already ended
        pass


def chat_call(repo: Path, key: str, m: dict, prompt: str, session: str) -> tuple:
    cmd = guarded(chat_command(m["kind"], m.get("args") or [], prompt, session, repo), repo)
    p = subprocess.Popen(cmd, cwd=str(repo), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, env=child_env(), start_new_session=True)
    with CHAT_LOCK:
        run = CHAT_RUNS.setdefault(key, {"stopped": False})
        run["proc"] = p
        stopped = run["stopped"]
    if stopped:
        kill_group(p, signal.SIGTERM)
    try:
        out, err_out = p.communicate(timeout=H.CHAT_TIMEOUT_SEC)
    except subprocess.TimeoutExpired:
        kill_group(p, signal.SIGKILL)
        p.communicate()
        return "", "", f"No reply after {H.CHAT_TIMEOUT_SEC // 60} minutes."
    if CHAT_RUNS.get(key, {}).get("stopped"):
        return "", "", "Stopped."
    text, sid, err = chat_parse(m["kind"], out.decode(errors="replace"))
    if not text and not err:
        lines = err_out.decode(errors="replace").strip().splitlines()
        err = lines[-1][:300] if lines else f"It stopped without a reply (exit code {p.returncode})."
    return text, sid, err


def chat_reply(repo: Path, tid: str, chosen: dict) -> None:
    """Runs in a thread: asks the model, then stores its reply."""
    key = f"{H.loop_key(repo)}/{tid}"
    sess_key = str(chosen.get("spec") or chosen.get("name") or chosen.get("kind") or "")
    text, sid, err = "", "", ""
    try:
        with CHAT_LOCK:
            th = chat_thread(chat_load(repo), tid)
        session = th["sessions"].get(sess_key, "")
        text, sid, err = chat_call(repo, key, chosen, chat_prompt(th, not session, repo), session)
        if session and not text and err != "Stopped.":  # the tool may have cleaned the session up: start a new one
            text, sid, err = chat_call(repo, key, chosen, chat_prompt(th, True, repo), "")
    except Exception as e:
        log_error(traceback.format_exc())
        err = f"error: {e}"
    real = os.path.realpath(str(repo))
    for base in {str(repo), real}:  # links to files in the project, relative (Antigravity writes file:// links)
        text = text.replace(f"file://{base}/", "")
    with CHAT_LOCK:
        d = chat_load(repo)
        th = chat_thread(d, tid)
        body, drafts = chat_drafts(text, th.get("mode", "chat") if th else "chat", default_qid=_thread_request_qid(th))
        if th:
            th["msgs"][-1].update(text=body, drafts=drafts, busy=False, error="" if text else err, t=time.time())
            if sid:
                th["sessions"][sess_key] = sid
            chat_save(repo, d)
        CHAT_RUNS.pop(key, None)


def chat_view(repo: Path, mode: str = "chat") -> dict:
    key = H.loop_key(repo)
    with CHAT_LOCK:
        d = chat_load(repo)
        lost = [m for th in d["threads"] if f"{key}/{th['id']}" not in CHAT_RUNS for m in th["msgs"] if m.get("busy")]
        for m in lost:
            m.update(busy=False, error="The app restarted before the reply came.")
        if lost:
            chat_save(repo, d)
    th = chat_thread(d, d["current_record" if mode == "record" else "current"])
    chosen, configured, eff_name, _ = H.resolve_model_setting("ADVISOR_MODEL")
    return {"models": chat_models(), "guard": chat_guard(), "current": th["id"] if th else "", "thread": th,
            "model_configured": configured, "model_effective": eff_name, "model_ok": bool(chosen and chosen.get("ok")),
            "threads": [{"id": t["id"], "title": t["title"], "t": t["t"]} for t in reversed(d["threads"])
                        if t.get("mode", "chat") == mode]}


def chat_post(repo: Path, body: dict) -> dict:
    op, tid = str(body.get("op", "")), str(body.get("thread") or "")
    key = H.loop_key(repo)
    mode = "record" if body.get("mode") == "record" else "chat"
    cur = "current_record" if mode == "record" else "current"
    if op == "ask":
        text = str(body.get("text", "")).strip()
        model_req = str(body.get("model") or "").strip()
        chosen, _, eff_name, _ = H.resolve_model_setting("ADVISOR_MODEL", model_req)
        if not text:
            return {"ok": False, "msg": "Write a question first."}
        if not chosen or not chosen.get("ok"):
            return {"ok": False, "msg": f"{eff_name or 'That model'} isn't available: its CLI command wasn't found."}
        model = chosen["name"]
        with CHAT_LOCK:
            d = chat_load(repo)
            th = chat_thread(d, tid) if tid else None
            ab = body.get("about") if mode == "chat" and isinstance(body.get("about"), dict) else {}
            about = {
                "label": str(ab.get("label") or "")[:200],
                "detail": str(ab.get("detail") or "")[:8000],
                **({"kind": str(ab.get("kind"))[:40]} if ab.get("kind") else {}),
                **({"id": str(ab.get("id"))[:120]} if ab.get("id") else {}),
            }
            if th is None:
                title = f"About {about['label']}: {text}" if about["label"] else text
                th = {"id": f"c{int(time.time() * 1000)}", "t": time.time(), "title": title[:80], "sessions": {},
                      "msgs": [], "mode": mode}
                if mode == "record":
                    th["task"] = body.get("task") if body.get("task") in RECORD_TASKS else "setup"
                    th["files"] = [f for f in (str(x) for x in body.get("files") or [])
                                   if f and (repo / f).resolve().is_relative_to(repo.resolve())][:20]
                d["threads"] = (d["threads"] + [th])[-40:]
            if f"{key}/{th['id']}" in CHAT_RUNS:
                return {"ok": False, "msg": "Still waiting for the last reply."}
            now = time.time()
            ed = body.get("editor") if mode == "record" and isinstance(body.get("editor"), dict) else {}
            depth = str(body.get("depth") or "").lower()
            if depth not in ("plain", "technical"):
                depth = ""
            th["msgs"] += [{"who": "you", "text": text, "t": now, "looking": str(body.get("looking") or "")[:300],
                            **({"depth": depth} if depth else {}),
                            "editor": {k: str(ed.get(k) or "")[:40000] for k in ("goals", "capabilities", "milestones") if ed.get(k)},
                            **({"about": about} if about["label"] else {})},
                           {"who": model, "text": "", "t": now, "busy": True}]
            d[cur] = th["id"]
            chat_save(repo, d)
            CHAT_RUNS[f"{key}/{th['id']}"] = {"proc": None, "stopped": False}
        threading.Thread(target=chat_reply, args=(repo, th["id"], dict(chosen)), daemon=True).start()
        return {"ok": True, "thread": th["id"]}
    if op == "stop":
        with CHAT_LOCK:
            run = CHAT_RUNS.get(f"{key}/{tid}")
            if run:
                run["stopped"] = True
                p = run.get("proc")
                if p and p.poll() is None:
                    kill_group(p, signal.SIGTERM)
        return {"ok": True}
    with CHAT_LOCK:
        d = chat_load(repo)
        if op == "open":  # "" starts a new conversation
            if tid and not chat_thread(d, tid):
                return {"ok": False, "msg": "That conversation is gone."}
            d[cur] = tid
        elif op == "sent":  # the human sent one of the drafts (the page sends it through the loop)
            th = chat_thread(d, tid)
            try:
                dr = th["msgs"][int(body.get("i", -1))]["drafts"][int(body.get("j", -1))]
            except (TypeError, IndexError, KeyError, ValueError):
                return {"ok": False, "msg": "That draft is gone."}
            dr.update(sent=time.time(), text=str(body.get("text") or dr["text"]))
            if body.get("answered_qid"):
                dr["answered_qid"] = str(body["answered_qid"])[:40]
        else:
            return {"ok": False, "msg": f"unknown chat request: {op}"}
        chat_save(repo, d)
    return {"ok": True}


def record_save(repo: Path, body: dict) -> dict:
    """The record editor's Save: through the loop if one is running (it applies the change at the next checkpoint),
    otherwise written and committed now."""
    goals, ms, why = str(body.get("goals") or ""), str(body.get("milestones") or ""), str(body.get("why") or "")
    caps = str(body["capabilities"]) if "capabilities" in body and body.get("capabilities") is not None else None
    if live_info(repo):
        out = []
        payload = {"goals": goals, "milestones": ms, "why": why}
        if caps is not None:
            payload["capabilities"] = caps
        ask(loop_sock(repo), "record_edit", [json.dumps(payload)], timeout=30, on_resp=out.append)
        last = out[-1] if out else {"ok": False, "msg": "no answer from the loop"}
        return {"ok": bool(last.get("ok")), "msg": last.get("msg", ""), "held": True}
    r = H.write_record(repo, goals, ms, "Set the project's scientific objective and milestones (from the Sloop app)",
                       capabilities=caps)
    if not r["changed"]:
        return {"ok": True, "msg": "Nothing changed."}
    return {"ok": True, "msg": "Saved" + (" and committed to git." if r["commit"] == "committed"
                                          else f", but {r['commit']}." if r["commit"] else ".")}


def reveal(path: Path) -> None:
    opener = "open" if sys.platform == "darwin" else shutil.which("xdg-open")
    if opener:
        subprocess.Popen([opener, str(path)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)


def storage_ctx(repo: Path) -> tuple:
    """Return (active_teams_set, main_branch, pending_integrate_set) from state.json if present."""
    st = read_state(repo) or {}
    if not isinstance(st, dict):
        return set(), None, set()
    teams = st.get("teams") or {}
    active = {tid for tid, v in teams.items() if isinstance(v, dict) and v.get("active")}
    lead = teams.get(H.LEAD) if isinstance(teams.get(H.LEAD), dict) else {}
    return active, st.get("branch"), set(lead.get("integrate") or [])


def storage_post(repo: Path, body: dict) -> dict:
    op = str(body.get("op") or "").strip()
    active, branch, pend = storage_ctx(repo)
    if op == "clean":
        action = str(body.get("action") or "").strip()
        return H.storage_clean(repo, action, active_teams=active, main_branch=branch, pending_integrate=pend)
    if op == "clean_many":  # the storage dialog's "Delete selected": [{action, keep}]
        picks = [x for x in body.get("picks") or [] if isinstance(x, dict)]
        return H.storage_clean_many(repo, picks, active_teams=active, main_branch=branch, pending_integrate=pend)
    if op == "set_budget":
        H.set_project_budget(repo, body.get("budget_gb", 0))
        return {"ok": True, "msg": "Project disk budget updated.",
                "storage": H.storage_scan(repo, force=True, active_teams=active)}
    if op == "reveal":
        rel_p = str(body.get("path") or "").strip().lstrip("/")
        root = repo.resolve()
        target = (root / rel_p).resolve() if rel_p else root
        if target != root and not str(target).startswith(str(root) + os.sep):
            raise ValueError("path must stay inside the project folder")
        if not target.exists():
            raise ValueError(f"path not found: {rel_p}")
        if sys.platform == "darwin" and target != root:
            subprocess.Popen(["open", "-R", str(target)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
        else:
            reveal(target if target.is_dir() else target.parent)
        return {"ok": True}
    return {"ok": False, "msg": f"unknown storage op: {op}"}


def pick_folder_native():
    """A folder dialog for browser mode (the window uses its own)."""
    try:
        if sys.platform == "darwin":
            r = subprocess.run(["osascript", "-e", 'POSIX path of (choose folder with prompt "Choose a project folder")'],
                               capture_output=True, text=True, timeout=600)
            return r.stdout.strip() or None
        if shutil.which("zenity"):
            r = subprocess.run(["zenity", "--file-selection", "--directory"], capture_output=True, text=True, timeout=600)
            return r.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        pass
    return None


# ─────────────────────────────── a snapshot to send ───────────────────────────────
# A read-only copy of a project in one HTML file that opens in any browser, with nothing to install: the app's page with
# its scripts and styles inlined and the answers to its requests built in (web/snapshot.js gives them to the page). It
# has the Command Center's brief and feed, the Explorer, the slides and the charts, plus text previews of the files the
# record points to and the images it shows. It leaves out the agents, the Advisor, the Code tab and source code (commits
# keep their message and list of files, not their changes), search, the app's token and this computer's paths. The
# export dialog describes one build and Save writes that same build.
SNAP_DROP = ("/vendor/xterm.css", "/vendor/xterm.js", "/vendor/addon-fit.js")  # no terminals in a snapshot
SNAP_IMAGES_MAX = 20_000_000  # all of a snapshot's images together
SNAP_CODE = (".py", ".ipynb", ".js", ".jsx", ".ts", ".tsx", ".rs", ".go", ".c", ".cc", ".cpp", ".h", ".hpp", ".cu",
             ".java", ".kt", ".scala", ".swift", ".jl", ".r", ".m", ".rb", ".pl", ".lua", ".sh")
SNAP_IMG = re.compile(r"!\[[^\]]*\]\(\s*<?([^)\s>]+)|<img\b[^>]*?\bsrc\s*=\s*[\"']?([^\"'\s>]+)", re.I)
SNAP_CSP = ("default-src 'none'; script-src 'unsafe-inline' 'unsafe-eval'; style-src 'unsafe-inline'; "
            "img-src data: blob:; font-src data:; frame-src about: data: blob:; connect-src 'none'; "
            "form-action 'none'; base-uri 'none'")  # nothing it shows can reach the network
SNAP_HEAD = ("name", "repo", "taken", "tabs", "files")  # what the page needs at once (the rest is packed)
SNAP_BUILT: dict = {}  # the last build: its project's key, time, file name and document
SNAP_SAVED: dict = {}  # project key -> the file its last snapshot was saved to


def _snap_join(base: str, rel: str):
    """joinPath in web/render.js: a path inside the project, or None if it would leave it."""
    out = []
    for part in (("" if rel.startswith("/") else base or "") + "/" + rel).split("/"):
        if not part or part == ".":
            continue
        if part == "..":
            if not out:
                return None
            out.pop()
        else:
            out.append(part)
    return "/".join(out)


def _snap_scrub(obj, subs: list):
    """obj with this computer's paths replaced (the project's folder by nothing, the home folder by ~)."""
    if isinstance(obj, str):
        for a, b in subs:
            obj = obj.replace(a, b)
        return obj
    if isinstance(obj, dict):
        return {_snap_scrub(k, subs): _snap_scrub(v, subs) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_snap_scrub(x, subs) for x in obj]
    return obj


def _snap_strings(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _snap_strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _snap_strings(v)


def snapshot_data(repo: Path) -> tuple:
    """What a snapshot's page reads (see web/snapshot.js), without this computer's paths, and what it holds."""
    subs = []
    for p in sorted({str(repo), str(repo.resolve())}, key=len, reverse=True):
        subs += [(p + "/", ""), (p, repo.name)]
    home = str(Path.home())
    subs += [(home + "/", "~/"), (home, "~")]
    feed = H.feed_view(repo, limit=500)
    # The live timeline can show pending edits. Published snapshots cannot.
    feed["entries"] = [{k: v for k, v in e.items() if k not in ("record", "objections")}
                       if e.get("kind") == "step" else e for e in feed["entries"]]
    s0 = H.slides_view(repo, 0)
    slides = {str(s0["v"]): s0}
    for x in s0.get("versions") or []:
        if str(x["v"]) not in slides:
            slides[str(x["v"])] = H.slides_view(repo, x["v"])
    for s in slides.values():  # an earlier version is in the snapshot by itself (web/snapshot.js pairs them)
        s.pop("prev_deck", None)
        s.pop("prev_format", None)
        s["busy"] = None
        s["last_error"] = ""
    viz, items, frames = H.viz_list_view(repo, set()), {}, {}
    viz.pop("catalog", None)
    for it in viz.get("items") or []:
        try:
            d0 = H.viz_item_view(repo, it["id"], 0, set())
            views = {str(d0["v"]): d0}
            for x in d0.get("versions") or []:
                if str(x["v"]) not in views:
                    views[str(x["v"])] = H.viz_item_view(repo, it["id"], x["v"], set())
            for d in views.values():
                d.update(busy=False, stale=False)
                for theme in ("light", "dark") if d.get("has_spec") or d.get("has_html") else ():
                    doc = H.render_viz_frame_html(repo, it["id"], d["v"], theme)[1]  # its policy names the app's Plotly
                    frames[f"{it['id']}|{d['v']}|{theme}"] = doc.replace(" /vendor/plotly-cartesian.min.js;", ";")
        except FileNotFoundError:
            continue
        it.update(busy=False, stale=False)
        items[it["id"]] = {"latest": d0["v"], "v": views}
    viz["items"] = [it for it in viz.get("items") or [] if it["id"] in items]
    rec = record_payload(repo)
    if rec.get("plain"):
        rec["plain"].update(busy=None, stale=0, last_error="")  # nothing is being written in a snapshot
    data = _snap_scrub({"record": rec, "feed": feed, "briefing": dict(H.briefing_view(repo, 0.0), busy=False),
                        "glossary": H.glossary_view(repo),
                        "slides": slides, "slidesLatest": s0["v"], "viz": viz, "vizItems": items, "frames": frames}, subs)

    rec, refs, shas, imgs = data["record"], set(), set(), set()

    def evidence(e):
        if e.get("kind") == "commit":
            shas.add(str(e.get("ref") or ""))
        elif e.get("kind") == "result":
            shas.add(str((e.get("result") or {}).get("commit") or ""))
        elif e.get("ref"):
            refs.add(str(e["ref"]))
    for c in (rec.get("claims") or {}).values():
        for e in c.get("evidence") or []:
            evidence(e)
    for e in rec.get("pending") or []:
        if e.get("do") == "claim_evidence":
            evidence(e)
    for x in rec.get("experiments") or []:
        refs.update(str(a["path"]) for a in x.get("artifacts") or [] if a.get("path"))
        shas.add(str(x.get("commit") or ""))
    for e in data["feed"]["entries"]:
        shas.update(str(c)[:7] for c in e.get("commits") or [])  # the feed opens a commit by its short hash
    for it in items.values():
        for d in it["v"].values():
            refs.update(str(s["path"]) for s in d.get("sources") or [] if s.get("path"))
            if (d.get("ref") or {}).get("kind") == "file":
                refs.add(str(d["ref"].get("id") or ""))
    refs.discard("")
    shas.discard("")
    previews, n_text, n_code, n_commits = {}, 0, 0, 0
    for ref in sorted(refs):
        if Path(ref).suffix.lower() in SNAP_CODE:
            previews["file:" + ref] = {"ok": False, "msg": "Source code isn't part of this snapshot."}
            n_code += 1
            continue
        try:
            r = project_text_preview(repo, ref)
        except (OSError, ValueError):  # missing, outside the project, or hidden (PermissionError is an OSError)
            continue
        if r["kind"] == "image":
            imgs.add(r["path"])
        else:
            n_text += 1
        previews["file:" + ref] = _snap_scrub(r, subs)
    for sha, r in H.commit_summaries(repo, shas).items():
        r["patch"] = "The code changes aren't part of this snapshot."
        previews["commit:" + sha] = _snap_scrub(r, subs)
        n_commits += 1

    def text_images(s: str, bases: tuple) -> None:  # images in agent text, as web/render.js finds them
        for m in SNAP_IMG.finditer(s):
            src = re.split(r"[?#]", m.group(1) or m.group(2))[0]
            if src and not re.match(r"[a-z][a-z0-9+.-]*:", src, re.I) and not src.startswith("//"):
                imgs.update(p for p in (_snap_join(b, src) for b in bases) if p)
    for s in _snap_strings({k: data[k] for k in ("record", "feed", "briefing", "slides")}):
        if "](" in s or "<img" in s.lower():
            text_images(s, ("", "research/"))
    for r in previews.values():
        if r.get("markdown"):
            text_images(r.get("content") or "", (r["path"].rpartition("/")[0],))
    for c in (rec.get("claims") or {}).values():
        imgs.update(str(e["ref"]) for e in c.get("evidence") or [] if e.get("image") and e.get("ref"))
    for x in rec.get("experiments") or []:
        imgs.update(str(a["path"]) for a in x.get("artifacts") or [] if a.get("image") and a.get("path"))
    files, total, n_left = {}, 0, 0
    for rel in sorted({_snap_join("", p) for p in imgs} - {None, ""}):
        try:
            f = project_image(repo, rel)
            b = f.read_bytes()
        except (OSError, ValueError):
            continue
        if total + len(b) > SNAP_IMAGES_MAX:
            n_left += 1
            continue
        total += len(b)
        files[rel] = f"data:{IMAGE_TYPES[f.suffix.lower()]};base64,{base64.b64encode(b).decode()}"

    tabs = ["overview"] + ["explorer"] * bool(rec.get("on")) + ["slides"] * bool(s0["deck"].strip()) + ["viz"] * bool(items)
    data.update(name=repo.name, repo=repo.name, taken=time.time(), tabs=tabs, previews=previews, files=files,
                feedKinds={k: list(v) for k, v in H._config.FEED_KINDS.items()})
    summary = {"name": repo.name, "brief": bool((data["briefing"].get("brief") or {}).get("text")),
               "feed": len(feed["entries"]), "capabilities": len(rec.get("capabilities") or []),
               "milestones": len(rec.get("milestones") or []),
               "findings": len(rec.get("findings") or {}), "claims": len(rec.get("claims") or {}),
               "experiments": len(rec.get("experiments") or []),
               "slides": len(H.split_slides(s0["deck"])) if s0["deck"].strip() else 0,
               "versions": len(s0.get("versions") or []), "charts": len(items), "files": n_text, "code": n_code,
               "commits": n_commits, "images": len(files), "images_left": n_left}
    return data, summary


def _snap_pack(b: bytes) -> str:
    """gzip, as base64: the snapshot's data and big libraries (web/snapshot.js unpacks them), a third of the size."""
    return base64.b64encode(gzip.compress(b, 9)).decode()


def _snap_script(text: str) -> str:
    """Script text that can't end its <script> element early (the same code, written differently)."""
    return re.sub(r"</(script)", r"<\\/\1", text, flags=re.I).replace("<!--", "<\\x21--")


def snapshot_html(repo: Path) -> tuple:
    """A project's snapshot: its file name, the document, and what it holds."""
    data, summary = snapshot_data(repo)
    page = (HERE / "web" / "index.html").read_text()
    page = page.replace("<title>Sloop</title>", f"<title>{html_escape(repo.name)} · Sloop snapshot</title>", 1)
    page = page.replace('<meta charset="utf-8">', f'<meta charset="utf-8"><meta http-equiv="Content-Security-Policy" '
                                                  f'content="{SNAP_CSP}">', 1)
    logo = base64.b64encode((HERE / "web" / "logo.png").read_bytes()).decode()
    page = page.replace('src="/web/logo.png"', f'src="data:image/png;base64,{logo}"')

    def inline(m):
        url = m.group(1) or m.group(2)
        if url in SNAP_DROP:
            return ""
        if url.endswith(".css"):
            css = inline_katex_css() if url.endswith("/katex.min.css") else (HERE / url.lstrip("/")).read_text()
            return "<style>\n" + css.replace("</style", "<\\/style") + "\n</style>"
        js = "<script>\n" + _snap_script((HERE / url.lstrip("/")).read_text()) + "\n</script>"
        if url == "/web/core.js":  # its get() and post() hand the page's requests to snapshot.js
            js += "\n<script>\n" + _snap_script((HERE / "web" / "snapshot.js").read_text()) + "\n</script>"
        return js
    page = re.sub(r'<link rel="stylesheet" href="(/(?:web|vendor)/[^"]+)">|<script src="(/(?:web|vendor)/[^"]+)"></script>',
                  inline, page)
    parts = {"snap-data": json.dumps({k: v for k, v in data.items() if k not in SNAP_HEAD}, separators=(",", ":")).encode(),
             "snap-lib-mermaid": (HERE / "vendor" / "mermaid.tiny.js").read_bytes()}  # when a page first draws a diagram
    if any("/vendor/plotly-cartesian.min.js" in x for x in data["frames"].values()):  # for the charts' frames
        parts["snap-lib-plotly"] = (HERE / "vendor" / "plotly-cartesian.min.js").read_bytes()
    packed = "".join(f'<script type="text/plain" id="{k}">{_snap_pack(v)}</script>\n' for k, v in parts.items())
    blob = json.dumps({k: data[k] for k in SNAP_HEAD}, separators=(",", ":"))
    blob = blob.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    token_line = '<script>const TOKEN = "__TOKEN__";</script>'
    if token_line not in page:
        raise RuntimeError("web/index.html has changed: the snapshot can't find where the token goes")
    # before the page's scripts, which ask for the data as they start
    page = page.replace(token_line, f'{packed}<script>const TOKEN = "";\nconst SNAPSHOT = {blob};</script>', 1)
    name = re.sub(r"[^A-Za-z0-9._-]", "_", repo.name) or "project"
    summary["size"] = len(page.encode("utf-8"))
    return f"{name}-snapshot-{time.strftime('%Y-%m-%d')}.html", page, summary


def snapshot_build(repo: Path) -> dict:
    """Build a project's snapshot for the export dialog to describe."""
    name, doc, summary = snapshot_html(repo)
    with LOCK:
        SNAP_BUILT.clear()
        SNAP_BUILT.update(key=H.loop_key(repo), t=time.time(), name=name, doc=doc)
    return dict(summary, ok=True, file=name)


def snapshot_save(repo: Path) -> dict:
    """Save the build the dialog described (or a new one, after half an hour) in Downloads, never over another file."""
    with LOCK:
        b = dict(SNAP_BUILT)
    if b.get("key") != H.loop_key(repo) or time.time() - b["t"] > 1800:
        snapshot_build(repo)
        with LOCK:
            b = dict(SNAP_BUILT)
    folder = Path.home() / "Downloads"
    if not folder.is_dir():
        folder = Path.home()
    f, n = folder / b["name"], 1
    while f.exists():
        n += 1
        f = folder / f"{b['name'][:-5]}-{n}.html"
    f.write_text(b["doc"], encoding="utf-8")
    SNAP_SAVED[H.loop_key(repo)] = f
    return {"ok": True, "name": f.name, "folder": "Downloads" if folder.name == "Downloads" else "home"}


def snapshot_reveal(repo: Path) -> dict:
    f = SNAP_SAVED.get(H.loop_key(repo))
    if not f or not f.exists():
        return {"ok": False, "msg": "The snapshot isn't where it was saved any more."}
    if sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(f)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    else:
        reveal(f.parent)
    return {"ok": True}


# ─────────────────────────────── terminals ───────────────────────────────
class Term:
    """`herdr agent attach <agent>` running in a pseudo-terminal."""

    def __init__(self, argv: list, cols: int, rows: int):
        self.master, slave = os.openpty()
        self.resize(cols, rows)
        env = child_env()
        env.update(TERM="xterm-256color", COLORTERM="truecolor")
        if not env.get("LANG"):
            env["LANG"] = "en_US.UTF-8"
        try:
            self.proc = subprocess.Popen([sys.executable, "-I", "-c", CTTY] + argv, stdin=slave, stdout=slave,
                                         stderr=slave, start_new_session=True, close_fds=True, env=env,
                                         cwd=str(Path.home()))
        finally:
            os.close(slave)
        self.recent = b""

    def resize(self, cols: int, rows: int) -> None:
        cols, rows = max(20, min(int(cols), 500)), max(5, min(int(rows), 300))
        fcntl.ioctl(self.master, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    def write(self, data: bytes) -> None:
        while data:
            n = os.write(self.master, data)
            data = data[n:]

    def pump(self, send) -> None:
        while True:
            try:
                data = os.read(self.master, 65536)
            except OSError:
                break
            if not data:
                break
            self.recent = (self.recent + data)[-4000:]
            send(data)

    def close(self) -> None:
        """Hang up: the attach client exits, which detaches it (the agent keeps running in herdr)."""
        for sig in (signal.SIGHUP, signal.SIGTERM, signal.SIGKILL):
            if self.proc.poll() is not None:
                break
            try:
                os.killpg(self.proc.pid, sig)
            except OSError:
                break
            try:
                self.proc.wait(1.0)
            except subprocess.TimeoutExpired:
                continue
        try:
            os.close(self.master)
        except OSError:
            pass


def ws_frame(op: int, payload: bytes) -> bytes:
    n = len(payload)
    if n < 126:
        head = struct.pack("!BB", 0x80 | op, n)
    elif n < 65536:
        head = struct.pack("!BBH", 0x80 | op, 126, n)
    else:
        head = struct.pack("!BBQ", 0x80 | op, 127, n)
    return head + payload


def ws_read(rfile):
    """One client frame: (fin, opcode, payload), or None when the connection is gone."""
    head = rfile.read(2)
    if len(head) < 2:
        return None
    fin, op, masked, n = head[0] & 0x80, head[0] & 0x0F, head[1] & 0x80, head[1] & 0x7F
    if n == 126:
        n = struct.unpack("!H", rfile.read(2))[0]
    elif n == 127:
        n = struct.unpack("!Q", rfile.read(8))[0]
    if n > 4_000_000:
        return None
    mask = rfile.read(4) if masked else b""
    data = rfile.read(n)
    if len(data) < n:
        return None
    if masked and n:
        k = (mask * (n // 4 + 1))[:n]
        data = (int.from_bytes(data, "big") ^ int.from_bytes(k, "big")).to_bytes(n, "big")
    return fin, op, data


# ─────────────────────────────── the server ───────────────────────────────
def app_conf_file() -> Path:
    return H.state_dir() / "app.json"


def load_conf() -> dict:
    try:
        c = json.loads(app_conf_file().read_text())
    except (OSError, json.JSONDecodeError):
        c = {}
    if not c.get("token"):
        c["token"] = secrets.token_urlsafe(24)
    return c


def save_conf(c: dict) -> None:
    H.save_json(app_conf_file(), c)
    os.chmod(app_conf_file(), 0o600)


BRIEF_LOCK = threading.Lock()
BRIEF_RUNS: dict = {}  # loop_key -> {"proc": Popen|None, "stopped": bool, "model": str}


def briefing_post(repo: Path, body: dict) -> dict:
    """Start or stop an on-demand read-only Project Brief synthesis."""
    op = str(body.get("op") or "refresh")
    key = H.loop_key(repo)
    if op == "stop":
        with BRIEF_LOCK:
            run = BRIEF_RUNS.get(key)
            if run:
                run["stopped"] = True
                p = run.get("proc")
            else:
                p = None
        if p and p.poll() is None:
            kill_group(p, signal.SIGTERM)
        return {"ok": True}
    if op != "refresh":
        return {"ok": False, "msg": "unknown briefing op"}
    model_override = str(body.get("model") or "").strip()
    chosen, _, eff_name, _ = H.resolve_briefing_model(model_override)
    if not chosen or not chosen.get("ok"):
        return {"ok": False, "msg": f"Briefing model '{eff_name}' isn't available on PATH."}
    with BRIEF_LOCK:
        if key in BRIEF_RUNS or H.is_briefing_busy(repo):
            return {"ok": True, "busy": True, "model": eff_name}
        BRIEF_RUNS[key] = {"proc": None, "stopped": False, "model": chosen["name"]}

    def worker() -> None:
        try:
            H.generate_briefing(
                repo, trigger="manual", model_override=model_override, env=child_env(),
                on_proc=lambda p: BRIEF_RUNS.get(key, {}).update(proc=p),
                is_stopped=lambda: bool(BRIEF_RUNS.get(key, {}).get("stopped")),
            )
        except Exception:
            log_error(traceback.format_exc())
        finally:
            with BRIEF_LOCK:
                BRIEF_RUNS.pop(key, None)

    threading.Thread(target=worker, daemon=True, name="briefing").start()
    return {"ok": True, "busy": True, "model": chosen["name"]}


APP_SHUTTING_DOWN = threading.Event()
PLAIN_LOCK = threading.Lock()
PLAIN_RUNS: dict = {}  # loop_key -> {"procs": set[Popen], "stopped": bool, "thread": Thread|None}


def record_payload(repo: Path) -> dict:
    """The Explorer's record, with its plain-words versions (sloop/plain.py)."""
    rv = H.record_view(repo)
    return dict(rv, plain=H.plain_view(repo, rv)) if rv.get("on") else rv


def cancel_generation(repo: Path, kind: str) -> dict:
    """Route an explicit cancellation to the process that owns this generation."""
    key = H.loop_key(repo)
    if kind == "slides":
        lock, runs, clear = SLIDES_LOCK, SLIDES_RUNS, H.clear_slides_job
    else:
        lock, runs, clear = PLAIN_LOCK, PLAIN_RUNS, H.clear_plain_job
    with lock:
        run = runs.get(key)
        if run:
            run["stopped"] = True
            clear(repo)
            procs = list(run.get("procs") or ()) if kind == "plain" else [run.get("proc")]
    if not run:
        info = live_info(repo)
        if info:
            result = ask(Path(info["sock"]), "cancel_generation", [kind])
            if not result.get("ok") and "unknown command" in str(result.get("msg")):
                return {"ok": False, "msg": "This loop predates cancellation. Restart the loop to enable it."}
            return result
        clear(repo)
        return {"ok": True}
    for proc in procs:
        if proc and proc.poll() is None:
            kill_group(proc, signal.SIGTERM)
    return {"ok": True}


def plain_post(repo: Path, body: dict) -> dict:
    """Start (incremental 'refresh', scoped/full 'rewrite', or 'resume') or stop writing plain words."""
    op = str(body.get("op") or "")
    key = H.loop_key(repo)
    if op == "stop":
        return cancel_generation(repo, "plain")
    if op not in ("refresh", "rewrite", "resume"):
        return {"ok": False, "msg": "unknown op"}
    is_resume = op == "resume"
    job = H.resumable_plain_job(repo) if is_resume else {}
    if is_resume and not job:
        return {"ok": True, "resumed": False}
    milestone = str(job.get("scope") if is_resume else (body.get("milestone") or "")).strip()
    if milestone and not re.fullmatch(r"[A-Za-z0-9_-]{1,24}", milestone):
        return {"ok": False, "msg": "invalid milestone id"}
    force = bool(job.get("force", True)) if is_resume else (op == "rewrite")
    writer, reviewer = H.plain_models()
    if not writer:
        return {"ok": False, "msg": "No model is installed to write the plain words. Choose one in Milestones."}
    if op == "refresh":
        rv = H.record_view(repo)
        if not rv.get("on") or H.plain_view(repo, rv).get("stale", 0) == 0:
            return {"ok": True, "busy": False, "up_to_date": True}
    with PLAIN_LOCK:
        if key in PLAIN_RUNS or H.is_plain_busy(repo):
            return {"ok": True, "busy": True}
        job_run = PLAIN_RUNS[key] = {"procs": set(), "stopped": False, "thread": None}
    # Write initial busy marker synchronously so immediate Explorer refresh shows progress + Stop with zero race
    init_done = len(job.get("done_keys") or []) if is_resume else 0
    init_total = int(job.get("total") or len(job.get("pending_keys") or [])) if is_resume else 0
    init_started = float(job.get("started_at") or time.time()) if is_resume else time.time()
    init_pct = H.plain_progress_pct(init_done, init_total, [], has_reviewer=bool(reviewer))
    try:
        H.Paths(repo).root.mkdir(parents=True, exist_ok=True)
        H.save_json(H.plain_busy_file(repo), {
            "pid": os.getpid(), "t": time.time(), "started_at": init_started, "model": writer["name"],
            "reviewer": (reviewer or {}).get("name", ""), "trigger": op, "scope": milestone,
            "done": init_done, "total": init_total, "stage": "writing", "pct": init_pct,
            "active_chunks": 0, "chunks_done": 0, "chunks_total": 0,
        })
    except OSError:
        pass

    def on_proc(p) -> None:
        if not p:
            return
        with PLAIN_LOCK:
            run = PLAIN_RUNS.get(key)
            if not run or run.get("stopped") or APP_SHUTTING_DOWN.is_set():
                kill_now = True
            else:
                run["procs"] = {x for x in run["procs"] if x and x.poll() is None}
                run["procs"].add(p)
                kill_now = False
        if kill_now and p.poll() is None:
            kill_group(p, signal.SIGTERM)

    def worker() -> None:
        try:
            H.generate_plain(repo, trigger=op, env=child_env(), force=force,
                             milestone=milestone or None, resume=is_resume,
                             on_proc=on_proc,
                             is_stopped=lambda: APP_SHUTTING_DOWN.is_set() or job_run["stopped"],
                             keep_job_on_stop=lambda: APP_SHUTTING_DOWN.is_set() and not job_run["stopped"])
        except Exception:
            log_error(traceback.format_exc())
        finally:
            try:
                H.plain_busy_file(repo).unlink()
            except OSError:
                pass
            with PLAIN_LOCK:
                if job_run["stopped"]:
                    H.clear_plain_job(repo)
                PLAIN_RUNS.pop(key, None)

    th = threading.Thread(target=worker, daemon=True, name="plain")
    with PLAIN_LOCK:
        if key in PLAIN_RUNS:
            PLAIN_RUNS[key]["thread"] = th
    th.start()
    return {"ok": True, "busy": True, "resumed": is_resume}


SLIDES_LOCK = threading.Lock()
SLIDES_RUNS: dict = {}  # loop_key -> {"proc": Popen|None, "stopped": bool, "model": str, "trigger": str, "thread": Thread|None}


def slides_post(repo: Path, body: dict) -> dict:
    """Regenerate, update, or resume Overview Slides (routes to live loop when running, else standalone CLI)."""
    op = str(body.get("op") or "regenerate")
    key = H.loop_key(repo)
    if op == "stop":
        return cancel_generation(repo, "slides")
    if op not in ("regenerate", "update", "change", "resume"):
        return {"ok": False, "msg": "unknown slides op"}
    if not (repo / H.RECORD_DIR / "MILESTONES.md").exists():
        return {"ok": False, "msg": "Overview Slides need a project record (research/MILESTONES.md)."}
    is_resume = op == "resume"
    job = H.resumable_slides_job(repo) if is_resume else {}
    if is_resume and not job:
        return {"ok": True, "resumed": False}
    req_text = str(body.get("request") or "").strip()
    if op == "change" and not req_text:
        return {"ok": False, "msg": "Describe the change you want."}

    # If a loop is live for this project, route to its reporter (which live-reloads REPORTER_MODEL)
    info = live_info(repo)
    if info:
        if is_resume:
            return {"ok": True, "resumed": False, "via": "loop"}
        cmd_args = (["--fresh"] if op == "regenerate" else []) + ([req_text] if req_text else [])
        r = ask(Path(info["sock"]), "slides", cmd_args, timeout=30)
        return {"ok": bool(r.get("ok")), "msg": str(r.get("msg") or ""), "via": "loop"}

    # Standalone generation when no loop is running
    model_override = str(job.get("model_override") if is_resume else (body.get("model") or "")).strip()
    chosen, _, eff_name, _ = H.resolve_reporter_model(model_override)
    if not chosen or not chosen.get("ok"):
        return {"ok": False, "msg": f"Slides model '{eff_name}' isn't available on PATH."}
    rev_chosen, _, _ = H.slides_reviewer_model(chosen["kind"])
    rebuild = bool(job.get("rebuild", True)) if is_resume else (op == "regenerate")
    trigger = "regenerate" if rebuild else "change"
    story_on = bool(getattr(H, "SLIDES_STORY", True))
    cold_on = bool(getattr(H, "SLIDES_COLD_READ", True))
    two_stage = bool(job.get("two_stage")) if (is_resume and "two_stage" in job) else bool(story_on and rebuild)
    if is_resume and job.get("stage_done") in ("lint_done", "revise_done"):
        init_stage = "cold_reading" if (cold_on and rev_chosen) else "reviewing"
    elif is_resume and job.get("stage_done") == "story_done":
        init_stage = "writing"
    else:
        init_stage = "storyline" if two_stage else "writing"
    init_started = float(job.get("started_at") or time.time()) if is_resume else time.time()
    init_rnd = int(job.get("next_review_round") or 0) + 1 if (is_resume and job.get("stage_done") in ("lint_done", "revise_done")) else 0
    init_prog = H.slides_progress(
        init_stage, two_stage=two_stage, has_reviewer=bool(rev_chosen), cold_on=cold_on,
        rnd=init_rnd, prev_pct=int(job.get("pct") or 0) if is_resume else 0,
    )
    init_prog["started_at"] = init_started
    with SLIDES_LOCK:
        if key in SLIDES_RUNS or H.is_slides_busy(repo):
            return {"ok": True, "busy": True, "model": eff_name, "via": "standalone"}
        job_run = SLIDES_RUNS[key] = {"proc": None, "stopped": False, "model": chosen["name"],
                            "reviewer": (rev_chosen or {}).get("name", ""), "trigger": trigger,
                            "stage": init_stage, "progress": init_prog, "thread": None}
    try:
        H.Paths(repo).slides.mkdir(parents=True, exist_ok=True)
        H.save_json(H.slides_busy_file(repo), {
            "pid": os.getpid(), "t": time.time(), "model": chosen["name"],
            "reviewer": (rev_chosen or {}).get("name", ""), "trigger": trigger, **init_prog,
        })
    except OSError:
        pass

    def on_proc(p) -> None:
        if not p:
            return
        with SLIDES_LOCK:
            run = SLIDES_RUNS.get(key)
            if not run or run.get("stopped") or APP_SHUTTING_DOWN.is_set():
                kill_now = True
            else:
                run["proc"] = p
                kill_now = False
        if kill_now and p.poll() is None:
            kill_group(p, signal.SIGTERM)

    def worker() -> None:
        try:
            H.generate_slides(
                repo, request=req_text, rebuild=rebuild, model_override=model_override, env=child_env(),
                resume=is_resume, on_proc=on_proc,
                is_stopped=lambda: APP_SHUTTING_DOWN.is_set() or job_run["stopped"],
                keep_job_on_stop=lambda: APP_SHUTTING_DOWN.is_set() and not job_run["stopped"],
            )
        except Exception:
            log_error(traceback.format_exc())
        finally:
            try:
                H.slides_busy_file(repo).unlink()
            except OSError:
                pass
            with SLIDES_LOCK:
                if job_run["stopped"]:
                    H.clear_slides_job(repo)
                SLIDES_RUNS.pop(key, None)

    th = threading.Thread(target=worker, daemon=True, name="slides")
    with SLIDES_LOCK:
        if key in SLIDES_RUNS:
            SLIDES_RUNS[key]["thread"] = th
    th.start()
    return {"ok": True, "busy": True, "model": chosen["name"], "via": "standalone", "resumed": is_resume}


def resume_interrupted_jobs() -> dict:
    """Auto-resume any Milestones plain-language or standalone Slides jobs interrupted when Sloop closed."""
    resumed = {"plain": [], "slides": []}
    if APP_SHUTTING_DOWN.is_set():
        return resumed
    for project in load_projects():
        repo = Path(project["path"])
        if not repo.is_dir():
            continue
        try:
            if H.resumable_plain_job(repo):
                r = plain_post(repo, {"op": "resume"})
                if r.get("resumed"):
                    resumed["plain"].append(str(repo))
        except Exception as e:
            log_error(f"resume plain ({repo.name}): {e}")
        try:
            if H.resumable_slides_job(repo) and not live_info(repo):
                r = slides_post(repo, {"op": "resume"})
                if r.get("resumed"):
                    resumed["slides"].append(str(repo))
        except Exception as e:
            log_error(f"resume slides ({repo.name}): {e}")
    return resumed


def shutdown_background_jobs() -> None:
    """Cleanly stop in-flight app-owned CLI subprocesses on exit while preserving job checkpoints for auto-resume."""
    if APP_SHUTTING_DOWN.is_set():
        return
    APP_SHUTTING_DOWN.set()
    procs, threads = [], []
    with PLAIN_LOCK:
        for run in PLAIN_RUNS.values():
            procs.extend(p for p in (run.get("procs") or ()) if p)
            if run.get("thread"):
                threads.append(run["thread"])
    with SLIDES_LOCK:
        for run in SLIDES_RUNS.values():
            if run.get("proc"):
                procs.append(run["proc"])
            if run.get("thread"):
                threads.append(run["thread"])
    with VIZ_RUNS_LOCK:
        for run in VIZ_RUNS.values():
            if run.get("proc"):
                procs.append(run["proc"])
            if run.get("thread"):
                threads.append(run["thread"])
    with BRIEF_LOCK:
        for run in BRIEF_RUNS.values():
            run["stopped"] = True
            if run.get("proc"):
                procs.append(run["proc"])
    for p in procs:
        if p.poll() is None:
            kill_group(p, signal.SIGTERM)
    deadline = time.time() + 2.0
    for th in threads:
        rem = deadline - time.time()
        if rem > 0 and th.is_alive():
            th.join(timeout=rem)


atexit.register(shutdown_background_jobs)


def slides_story_save(repo: Path, body: dict) -> dict:
    """Save a human-edited story.md contract and trigger a fresh storyline + slides pass."""
    if not (repo / H.RECORD_DIR / "MILESTONES.md").exists():
        return {"ok": False, "msg": "Overview Slides need a project record (research/MILESTONES.md)."}
    text = str(body.get("story") or "")
    probs = H.story_problems(text)
    if probs:
        return {"ok": False, "msg": " ".join(probs), "problems": probs}
    if live_info(repo):
        r = ask(loop_sock(repo), "story_save", [text], timeout=30)
        return {"ok": bool(r.get("ok")), "msg": str(r.get("msg") or ""), "via": "loop"}
    H.write_story(repo, text, human_edited=True, strict=True)
    # Mirror to research/slides/story.md when no loop is running so it stays visible alongside deck.html
    try:
        rsf = H.record_story_file(repo)
        rsf.parent.mkdir(parents=True, exist_ok=True)
        rsf.write_text(text.strip() + "\n")
    except OSError:
        pass
    if body.get("update", True):
        res = slides_post(repo, {"op": "regenerate"})
        if res.get("ok"):
            return {"ok": True, "msg": "Saved the story contract and started updating the slides.",
                    "busy": bool(res.get("busy")), "via": "standalone"}
        return {"ok": True, "msg": "Saved the story contract (couldn't start slide update: " + str(res.get("msg") or "") + ").",
                "via": "saved_only"}
    return {"ok": True, "msg": "Saved the story contract.", "via": "saved_only"}


VIZ_RUNS_LOCK = threading.Lock()
VIZ_RUNS: dict = {}  # f"{loop_key}/{vid}" -> {"proc": Popen|None, "stopped": bool}


def active_viz_ids(repo: Path) -> set:
    prefix = H.loop_key(repo) + "/"
    with VIZ_RUNS_LOCK:
        return {k[len(prefix):] for k in VIZ_RUNS if k.startswith(prefix)}


def viz_post(repo: Path, body: dict) -> dict:
    """Create, refine, re-run, stop, or delete a DataViz item."""
    op = str(body.get("op") or "").strip()
    vid = str(body.get("id") or "").strip()
    key_prefix = H.loop_key(repo) + "/"
    if op == "delete":
        with VIZ_RUNS_LOCK:
            run = VIZ_RUNS.get(key_prefix + vid)
            if run:
                run["stopped"] = True
                p = run.get("proc")
            else:
                p = None
        if p and p.poll() is None:
            kill_group(p, signal.SIGTERM)
        return H.delete_viz(repo, vid)
    if op == "stop":
        with VIZ_RUNS_LOCK:
            run = VIZ_RUNS.get(key_prefix + vid)
            if run:
                run["stopped"] = True
                p = run.get("proc")
            else:
                p = None
        if p and p.poll() is None:
            kill_group(p, signal.SIGTERM)
        return {"ok": True}
    if op == "rerun":
        return H.rerun_viz_data(repo, vid, int(body.get("v") or 0))
    if op in ("create", "refine", "regenerate"):
        prompt = str(body.get("prompt") or "").strip()
        ref = body.get("ref") if isinstance(body.get("ref"), dict) else None
        scope = body.get("scope") if isinstance(body.get("scope"), dict) else None
        item, chosen, err = H.create_viz_job(repo, prompt, ref=ref, vid=vid, mode=op, scope=scope)
        if err or not item:
            return {"ok": False, "msg": err or "Couldn't start visualization."}
        run_prompt = prompt if op != "regenerate" else str(item.get("prompt") or prompt)
        rkey = key_prefix + item["id"]
        run = {"proc": None, "stopped": False}

        def worker() -> None:
            try:
                H.run_viz_job(
                    repo, item["id"], run_prompt, chosen, is_refine=(op == "refine"), env=child_env(),
                    on_proc=lambda p: run.update(proc=p),
                    is_stopped=lambda: run["stopped"] or APP_SHUTTING_DOWN.is_set(),
                )
            except Exception:
                log_error(traceback.format_exc())
            finally:
                with VIZ_RUNS_LOCK:
                    if VIZ_RUNS.get(rkey) is run:
                        VIZ_RUNS.pop(rkey, None)

        run["thread"] = threading.Thread(target=worker, daemon=True, name="dataviz")
        with VIZ_RUNS_LOCK:
            VIZ_RUNS[rkey] = run
        run["thread"].start()
        return {"ok": True, "id": item["id"], "model": chosen["name"]}
    return {"ok": False, "msg": f"unknown viz op: {op}"}


def make_handler(conf: dict):
    token = conf["token"]
    page_file = HERE / "web" / "index.html"

    class Handler(BaseHTTPRequestHandler):
        server_version = "ResearchLoop"

        def log_message(self, *a):
            pass

        def _send(self, code: int, body: bytes, ctype: str, cache: bool = False, sandbox: bool = False) -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "max-age=86400" if cache else "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            if sandbox:  # a project's file: nothing in it runs, even if it's opened on its own (an SVG with a script)
                self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; sandbox")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj, code: int = 200) -> None:
            self._send(code, json.dumps(obj).encode(), "application/json")

        def _host_ok(self) -> bool:  # blocks DNS-rebinding tricks
            host = self.headers.get("Host", "")
            port = self.server.server_address[1]
            return host in (f"127.0.0.1:{port}", f"localhost:{port}")

        def _origin_ok(self) -> bool:
            o = self.headers.get("Origin")
            port = self.server.server_address[1]
            return o is None or o in (f"http://127.0.0.1:{port}", f"http://localhost:{port}")

        def do_GET(self):
            if not self._host_ok():
                return self._send(403, b"forbidden", "text/plain")
            u = urlsplit(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            for prefix, cache in (("/vendor/", True), ("/web/", False)):  # the page's own files (no secrets in them)
                if u.path.startswith(prefix):
                    f = static_file(HERE / prefix.strip("/"), u.path[len(prefix):])
                    if f:
                        return self._send(200, f.read_bytes(), STATIC_TYPES[f.suffix], cache=cache)
                    return self._send(404, b"not found", "text/plain")
            if q.get("t") != token:
                return self._send(403, b"Open the app with: herdr_loop.py app", "text/plain")
            try:
                if u.path == "/":
                    html = page_file.read_text().replace("__TOKEN__", token)
                    html = html.replace("__WINDOW__", "true" if MODE["window"] else "false")
                    return self._send(200, html.encode(), "text/html; charset=utf-8")
                if u.path == "/ws/term":
                    return self.terminal(q)
                if u.path == "/api/config":  # safe settings editor for herdr_loop_config.py
                    return self._json(H._config.editable_config(path=child_env().get("PATH")))
                if u.path == "/api/models":  # grouped base models + ordered thinking efforts across installed CLIs
                    cat = H._config.model_catalog(force=q.get("refresh") == "1")
                    vals = {k: getattr(H._config, k, "") for k in (*H._config.MODEL_SETTING_KEYS, *H._config.ROLE_MODEL_KEYS)}
                    return self._json({
                        "ok": True,
                        "groups": cat["groups"],
                        "efforts": cat["efforts"],
                        "effort_order": cat["effort_order"],
                        "labels": cat["labels"],
                        "agy_reverse": cat["agy_reverse"],
                        "values": vals,
                    })
                if u.path == "/api/events":  # Server-Sent Events stream of lightweight file fingerprints
                    repo = known_project(q.get("repo", "")) if q.get("repo") else None
                    return self.sse_events(repo)
                if u.path == "/api/ping":
                    return self._json({"ok": True, "pid": os.getpid()})
                if u.path == "/api/phone":  # is the phone remote (sloop/phone.py) on?
                    from sloop import phone
                    return self._json(dict(phone.remote_status(), ok=True))
                if u.path == "/api/overview":
                    reap()
                    listed = project_paths()
                    return self._json({"projects": [project_summary(p) for p in listed], "closed": closed_view(listed),
                                       "herdr": dict(HERDR, found=bool(shutil.which("herdr"))),
                                       "window": MODE["window"], "hold_sec": H.TYPING_HOLD_SEC})
                if u.path == "/api/state":
                    repo = known_project(q.get("repo", ""))
                    info = live_info(repo)
                    old = False
                    if info:
                        try:
                            r = ask(Path(info["sock"]), "state", [], timeout=5)
                            if r.get("ok"):
                                enrich_agents_models(r["state"].get("agents_info") or [])
                                enrich_refactor_progress(repo, r["state"])
                                cps = r["state"].get("checkpoint_list")
                                if isinstance(cps, list) and cps and "headline" not in cps[0]:
                                    st_disk = read_state(repo) or {}
                                    disk_cps = st_disk.get("checkpoints") or cps
                                    r["state"]["checkpoint_list"] = H.checkpoint_list_view(
                                        repo, disk_cps, run_id=str(r["state"].get("run") or st_disk.get("run_id") or ""),
                                    )
                                    r["state"].setdefault("checkpoints_total", len(disk_cps))
                                return self._json({"running": True, "state": r["state"]})
                            old = "unknown command" in str(r.get("msg", ""))  # a loop from before the app
                        except (OSError, ValueError) as e:
                            log_error(f"state for {repo}: {e}")
                    return self._json({"running": False, "setup": dict(setup_info(repo), old_loop=old)})
                if u.path == "/api/setup":
                    return self._json(setup_info(known_project(q.get("repo", ""))))
                if u.path == "/api/storage":
                    repo = known_project(q.get("repo", ""))
                    active, _, _ = storage_ctx(repo)
                    return self._json(H.storage_scan(repo, force=(q.get("refresh") == "1"), active_teams=active))
                if u.path == "/api/record":  # the Explorer: objective, milestones, claims, sub-goals (from files)
                    return self._json(record_payload(known_project(q.get("repo", ""))))
                if u.path == "/api/glossary":  # merged project + core glossary for instant hover tooltips
                    return self._json(H.glossary_view(known_project(q.get("repo", ""))))
                if u.path == "/api/slides":  # the Slides tab (from files)
                    repo = known_project(q.get("repo", ""))
                    res = H.slides_view(repo, int(q.get("v") or 0))
                    with SLIDES_LOCK:
                        run = SLIDES_RUNS.get(H.loop_key(repo))
                    if run and not res.get("busy"):
                        res["busy"] = {"model": run.get("model") or "", "reviewer": run.get("reviewer") or "",
                                       "trigger": run.get("trigger") or "regenerate", "stage": run.get("stage") or "writing",
                                       **(run.get("progress") or {})}
                    return self._json(res)
                if u.path == "/api/slides/export":  # standalone single-file HTML slide deck download
                    try:
                        quiz = str(q.get("quiz") or "").strip().lower() in ("1", "true", "yes")
                        fname, doc = H.export_slides_html(
                            known_project(q.get("repo", "")), int(q.get("v") or 0), check_yourself=quiz,
                        )
                    except FileNotFoundError:
                        return self._send(404, b"no slides to export", "text/plain")
                    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", fname) or "slides.html"
                    body = doc.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Disposition", f'attachment; filename="{safe_name}"')
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.send_header("Referrer-Policy", "no-referrer")
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if u.path == "/api/snapshot":  # build a read-only copy of the project to send; says what it holds
                    return self._json(snapshot_build(known_project(q.get("repo", ""))))
                if u.path == "/api/briefing":  # independent read-only Project Brief + staleness & model info
                    repo = known_project(q.get("repo", ""))
                    res = H.briefing_view(repo, float(q.get("since") or 0))
                    with BRIEF_LOCK:
                        run = BRIEF_RUNS.get(H.loop_key(repo))
                    if run:
                        res["busy"] = True
                        res["busy_model"] = run.get("model") or res.get("busy_model") or ""
                    return self._json(res)
                if u.path == "/api/skills":
                    from sloop.skills import view
                    return self._json(view(known_project(q.get("repo", ""))))
                if u.path == "/api/search":  # search within the selected project (Cmd-K)
                    return self._json(H.search_project(known_project(q.get("repo", "")), q.get("q", ""),
                                                       int(q.get("limit") or 40)))
                if u.path == "/api/preview":  # read-only artifact file or git commit diff preview
                    repo = known_project(q.get("repo", ""))
                    kind, ref = q.get("kind", "file"), q.get("ref", "")
                    try:
                        if kind == "commit":
                            return self._json(H.commit_diff(repo, ref))
                        return self._json(project_text_preview(repo, ref))
                    except FileNotFoundError:
                        return self._send(404, b"not found", "text/plain")
                    except PermissionError as e:
                        return self._json({"ok": False, "msg": str(e)}, 403)
                if u.path == "/api/feed":  # the Research Feed (from files)
                    return self._json(H.feed_view(known_project(q.get("repo", "")), q.get("team", ""),
                                                  q.get("kind", ""), q.get("milestone", ""),
                                                  int(q.get("limit") or 60)))
                if u.path == "/api/file":  # an image in a project, for agent content (see web/render.js)
                    try:
                        f = project_image(known_project(q.get("repo", "")), q.get("path", ""))
                    except (FileNotFoundError, ValueError, OSError):
                        return self._send(404, b"not found", "text/plain")
                    return self._send(200, f.read_bytes(), IMAGE_TYPES[f.suffix.lower()], sandbox=True)
                if u.path == "/api/chat":  # the chat about a project, or the record editor's (see chat_view)
                    return self._json(chat_view(known_project(q.get("repo", "")), q.get("mode", "chat")))
                if u.path == "/api/viz":  # DataViz library list + staleness + starters + data catalog
                    repo = known_project(q.get("repo", ""))
                    return self._json(H.viz_list_view(repo, active_viz_ids(repo)))
                if u.path == "/api/viz/sources":  # Curated experiments & project data files catalog for manual scope control
                    return self._json(H.viz_data_catalog(known_project(q.get("repo", ""))))
                if u.path == "/api/code/stats":  # Code tab's top line: lines of code, and the project's size on disk
                    repo = known_project(q.get("repo", ""))
                    active, _, _ = storage_ctx(repo)
                    size, disk = H.code_size(repo), H.storage_scan(repo, active_teams=active)
                    return self._json({"lines": size.get("lines"), "files": size.get("files"),
                                       "breakdown": size.get("breakdown"),
                                       "bytes": (disk.get("buckets") or {}).get("total_bytes"),
                                       "partial": bool(disk.get("truncated"))})
                if u.path == "/api/code/tree":  # Code tab file list + claim/experiment backlinks
                    return self._json(H.code_tree(known_project(q.get("repo", ""))))
                if u.path == "/api/code/file":  # Code tab read-only file viewer
                    repo = known_project(q.get("repo", ""))
                    try:
                        return self._json(H.code_file(repo, q.get("path", "")))
                    except FileNotFoundError:
                        return self._send(404, b"not found", "text/plain")
                    except PermissionError as e:
                        return self._json({"ok": False, "msg": str(e)}, 403)
                if u.path == "/api/code/commit":  # Code tab commit diff + changed line ranges
                    repo = known_project(q.get("repo", ""))
                    try:
                        return self._json(H.code_commit(repo, q.get("sha", "")))
                    except FileNotFoundError:
                        return self._send(404, b"not found", "text/plain")
                if u.path == "/api/code/context":  # Code tab claim/experiment/finding/milestone/step tracer
                    repo = known_project(q.get("repo", ""))
                    return self._json(H.code_context(repo, q.get("kind", ""), q.get("id", "")))
                if u.path == "/api/viz/item":  # Single DataViz item details & provenance
                    repo = known_project(q.get("repo", ""))
                    try:
                        return self._json(H.viz_item_view(repo, q.get("id", ""), int(q.get("v") or 0), active_viz_ids(repo)))
                    except FileNotFoundError:
                        return self._send(404, b"not found", "text/plain")
                if u.path == "/api/viz/frame":  # HTML payload fetched by host page into sandboxed iframe srcdoc
                    repo = known_project(q.get("repo", ""))
                    host = self.headers.get("Host", "")
                    try:
                        _, doc = H.render_viz_frame_html(
                            repo, q.get("id", ""), int(q.get("v") or 0),
                            theme=q.get("theme", "light"), host_base=f"http://{host}", standalone=False,
                        )
                    except FileNotFoundError:
                        return self._send(404, b"not found", "text/plain")
                    return self._send(200, doc.encode("utf-8"), "text/html; charset=utf-8")
                if u.path == "/api/viz/export":  # Standalone single-file offline HTML visualization download
                    repo = known_project(q.get("repo", ""))
                    try:
                        fname, doc = H.render_viz_frame_html(
                            repo, q.get("id", ""), int(q.get("v") or 0),
                            theme=q.get("theme", "light"), standalone=True,
                        )
                    except FileNotFoundError:
                        return self._send(404, b"not found", "text/plain")
                    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", fname) or "viz.html"
                    body = doc.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Disposition", f'attachment; filename="{safe_name}"')
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.send_header("Referrer-Policy", "no-referrer")
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if u.path == "/api/job":
                    j = JOBS.get(q.get("id", ""))
                    return self._json(j or {"done": True, "responses": [{"ok": False, "msg": "unknown job"}]})
                return self._send(404, b"not found", "text/plain")
            except ValueError as e:
                return self._json({"ok": False, "msg": str(e)}, 400)
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as e:
                log_error(traceback.format_exc())
                return self._json({"ok": False, "msg": f"error: {e}"}, 500)

        def do_POST(self):
            if not self._host_ok() or not self._origin_ok() or self.headers.get("X-Token") != token:
                return self._send(403, b"forbidden", "text/plain")
            path = urlsplit(self.path).path
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                if path == "/api/config":
                    updated = H._config.update_user_config(body.get("values") if isinstance(body.get("values"), dict) else body)
                    H.reload_config()
                    return self._json({"ok": True, **updated})
                if path == "/api/projects/add":
                    repo = add_project(str(body.get("path", "")))
                    return self._json({"ok": True, "path": str(repo)})
                if path == "/api/projects/remove":
                    return self._json(dict(remove_project(str(body.get("path", ""))), ok=True))
                if path == "/api/pick-folder":
                    supported = sys.platform == "darwin" or bool(shutil.which("zenity"))
                    return self._json({"ok": True, "path": pick_folder_native() if supported else None,
                                       "supported": supported})
                if path == "/api/phone":  # Settings' On/Off buttons for the phone remote; it outlives the app
                    from sloop import phone
                    op = body.get("op")
                    if op == "start":
                        return self._json(phone.start_remote(env=child_env()))
                    if op == "stop":
                        return self._json(phone.stop_remote())
                    return self._json({"ok": False, "msg": "unknown op"}, 400)
                repo = known_project(str(body.get("repo", "")))
                if path == "/api/skills":
                    from sloop.skills import configure
                    return self._json(configure(repo, body))
                if path == "/api/history/import":
                    from sloop.history import import_reviews
                    return self._json(import_reviews(repo))
                if path == "/api/start":
                    return self._json(start_run(repo, body))
                if path == "/api/reveal":
                    reveal(repo)
                    return self._json({"ok": True})
                if path == "/api/snapshot":  # save the build the dialog described, or show the saved file
                    op = body.get("op")
                    return self._json(snapshot_save(repo) if op == "save" else snapshot_reveal(repo) if op == "reveal"
                                      else {"ok": False, "msg": "unknown op"})
                if path == "/api/chat":
                    return self._json(chat_post(repo, body))
                if path == "/api/viz":
                    return self._json(viz_post(repo, body))
                if path == "/api/briefing":
                    return self._json(briefing_post(repo, body))
                if path == "/api/plain":  # write or stop writing the Explorer's plain words
                    return self._json(plain_post(repo, body))
                if path == "/api/slides":  # regenerate or update Overview Slides (running or stopped)
                    return self._json(slides_post(repo, body))
                if path == "/api/slides/story":  # save human-edited story.md contract + queue full storyline pass
                    return self._json(slides_story_save(repo, body))
                if path == "/api/slides/fit":  # record browser-measured render fit (--fit / overflow) for a slide version
                    return self._json(H.save_fit_report(repo, body.get("v", 0), body.get("slides") or []))
                if path == "/api/glossary/explain":
                    return self._json(H.explain_term(
                        repo, str(body.get("term", "")), str(body.get("context", "")), env=child_env()
                    ))
                if path == "/api/record/parse":  # the record editor: Markdown -> milestones or capabilities, and any problem
                    if str(body.get("kind") or "").lower() == "capabilities":
                        return self._json(H.capabilities_parts(str(body.get("text", ""))))
                    return self._json(H.milestones_parts(str(body.get("text", ""))))
                if path == "/api/record/save":
                    return self._json(record_save(repo, body))
                if path == "/api/storage":
                    return self._json(storage_post(repo, body))
                if path == "/api/cmd":
                    cmd, args = str(body.get("cmd", "")), [str(a) for a in body.get("args", [])]
                    sock = loop_sock(repo)
                    if cmd in ("say", "msg", "followup"):
                        return self._json({"ok": True, "job": run_job(sock, cmd, args)})
                    out = []
                    ask(sock, cmd, args, timeout=30, on_resp=out.append)
                    return self._json({"ok": bool(out and out[-1].get("ok")), "responses": out})
                return self._send(404, b"not found", "text/plain")
            except ValueError as e:
                return self._json({"ok": False, "msg": str(e), "responses": [{"ok": False, "msg": str(e)}]}, 400)
            except OSError as e:
                return self._json({"ok": False, "msg": f"couldn't reach the loop: {e}",
                                   "responses": [{"ok": False, "msg": f"couldn't reach the loop: {e}"}]}, 502)
            except Exception as e:
                log_error(traceback.format_exc())
                return self._json({"ok": False, "msg": f"error: {e}"}, 500)

        # ── lightweight SSE change stream (replaces noisy fixed polling across tabs) ──
        def sse_events(self, repo) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "keep-alive")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.close_connection = True
            prev = None
            started, last_ping = time.time(), time.time()
            try:
                while time.time() - started < 300:
                    fp = project_fingerprint(repo) if repo else {"projects": len(project_paths())}
                    if fp != prev:
                        msg = f"event: tick\ndata: {json.dumps(fp)}\n\n".encode("utf-8")
                        self.wfile.write(msg)
                        self.wfile.flush()
                        prev = fp
                        last_ping = time.time()
                    elif time.time() - last_ping >= 15:
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                        last_ping = time.time()
                    time.sleep(1.2)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

        # ── a live terminal: WebSocket <-> pty running `herdr agent attach` ──
        def terminal(self, q: dict) -> None:
            if not self._origin_ok() or self.headers.get("Upgrade", "").lower() != "websocket":
                return self._send(400, b"websocket only", "text/plain")
            repo = known_project(q.get("repo", ""))
            name, label = q.get("name", ""), q.get("label", "")
            if not AGENT_NAME.match(name) or not AGENT_NAME.match(label or "x"):
                return self._send(400, b"bad agent", "text/plain")
            hb = shutil.which("herdr")
            if not hb:
                return self._send(503, b"herdr not found", "text/plain")
            key = self.headers.get("Sec-WebSocket-Key", "")
            accept = base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()
            self.wfile.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                              f"Sec-WebSocket-Accept: {accept}\r\n\r\n").encode())  # browsers need HTTP/1.1 here
            self.wfile.flush()
            self.close_connection = True
            conn, wlock = self.connection, threading.Lock()

            def send(op: int, payload: bytes) -> None:
                with wlock:
                    conn.sendall(ws_frame(op, payload))

            argv = H.herdr_attach_argv(name, q.get("takeover") == "1")
            try:
                term = Term(argv, int(q.get("cols") or 100), int(q.get("rows") or 30))
            except (OSError, ValueError) as e:
                send(1, json.dumps({"t": "exit", "code": -1, "tail": f"couldn't start a terminal: {e}"}).encode())
                return
            last_hold = [0.0]

            def typing():
                if not label or time.time() - last_hold[0] < 3:  # renew often, so it ends ~TYPING_HOLD_SEC after the last key
                    return
                last_hold[0] = time.time()

                def go():
                    try:
                        ask(loop_sock(repo), "hold", [label, str(H.TYPING_HOLD_SEC)], timeout=5)
                    except (OSError, ValueError):
                        pass  # no loop running: nothing to hold
                threading.Thread(target=go, daemon=True).start()

            def pump():
                try:
                    term.pump(lambda d: send(2, d))
                    try:
                        code = term.proc.wait(3)
                    except subprocess.TimeoutExpired:
                        code = None
                    msg = ANSI.sub("", term.recent.decode("utf-8", "replace")).strip()[-600:]
                    send(1, json.dumps({"t": "exit", "code": code, "tail": msg}).encode())
                    send(8, b"")
                except OSError:
                    pass
                finally:
                    try:
                        conn.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
            threading.Thread(target=pump, daemon=True).start()
            try:
                frag = b""
                while True:
                    fr = ws_read(self.rfile)
                    if fr is None:
                        break
                    fin, op, data = fr
                    if op == 0:
                        frag += data
                        if not fin:
                            continue
                        data, op, frag = frag, 2, b""
                    elif not fin:
                        frag = data
                        continue
                    if op == 8:
                        break
                    if op == 9:
                        send(10, data)
                    elif op == 2 and data:
                        term.write(data)  # keys, pastes, and the terminal's own automatic replies
                    elif op == 1:
                        try:
                            m = json.loads(data)
                        except json.JSONDecodeError:
                            continue
                        if m.get("t") == "resize":
                            term.resize(m.get("cols", 100), m.get("rows", 30))
                        elif m.get("t") == "typing":  # the page saw a real key or paste
                            typing()
            except (OSError, ValueError, struct.error):
                pass
            finally:
                term.close()

    return Handler


class AppServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def ping(port: int, token: str) -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://127.0.0.1:{port}/api/ping?t={token}", timeout=1.5) as r:
            return r.status == 200
    except OSError:
        return False


def start_server(conf: dict) -> AppServer:
    base = int(H.APP_PORT or 8765)
    ports = [base] + [base + i for i in range(1, 20)]
    srv = None
    for port in ports:
        try:
            srv = AppServer(("127.0.0.1", port), make_handler(conf))
            break
        except OSError:
            continue
    if srv is None:
        srv = AppServer(("127.0.0.1", 0), make_handler(conf))
    conf.update(port=srv.server_address[1], pid=os.getpid())
    save_conf(conf)
    threading.Thread(target=srv.serve_forever, daemon=True, name="app-server").start()
    threading.Thread(target=lambda: _try(ensure_herdr), daemon=True).start()
    threading.Thread(target=lambda: _try(resume_interrupted_jobs), daemon=True, name="resume-jobs").start()
    return srv


def _try(fn):
    try:
        return fn()
    except Exception as e:  # shown in the app's herdr status instead
        log_error(f"{fn.__name__}: {e}")


def app_url(conf: dict) -> str:
    return f"http://127.0.0.1:{conf['port']}/?t={conf['token']}"


# ─────────────────────────────── the window ───────────────────────────────
def mac_tweaks() -> None:
    """Name the app in the menu bar and Dock instead of 'Python'."""
    if sys.platform != "darwin":
        return
    try:
        from Foundation import NSBundle  # pyobjc, installed with pywebview
        b = NSBundle.mainBundle()
        info = b.localizedInfoDictionary() or b.infoDictionary()
        if info is not None:
            info["CFBundleName"] = H.APP_TITLE
    except Exception:
        pass


def mac_icon() -> None:
    if sys.platform != "darwin":
        return
    try:
        from AppKit import NSApplication, NSImage
        icon = HERE / "icon.png"
        if icon.exists():
            NSApplication.sharedApplication().setApplicationIconImage_(NSImage.alloc().initWithContentsOfFile_(str(icon)))
    except Exception:
        pass


def run_window(url: str) -> bool:
    try:
        import webview
    except Exception:
        return False
    MODE["window"] = True
    holder = {}

    class Api:
        def copy_text(self, text):
            """Put text on the Mac clipboard (WebKit inside an app can refuse the web clipboard)."""
            if sys.platform != "darwin":
                return False
            try:
                from AppKit import NSPasteboard, NSPasteboardTypeString
                pb = NSPasteboard.generalPasteboard()
                pb.clearContents()
                return bool(pb.setString_forType_(str(text), NSPasteboardTypeString))
            except Exception as e:
                log_error(f"copy: {e}")
                return False

        def paste_text(self):
            if sys.platform != "darwin":
                return None
            try:
                from AppKit import NSPasteboard, NSPasteboardTypeString
                return NSPasteboard.generalPasteboard().stringForType_(NSPasteboardTypeString)
            except Exception as e:
                log_error(f"paste: {e}")
                return None

        def open_print(self, repo):
            """Open the slides' print view in the browser (the window itself can't print)."""
            try:
                repo = known_project(str(repo))
            except ValueError:
                return False
            webbrowser.open(url + "&print=slides&repo=" + quote(str(repo), safe=""))
            return True

        def pick_folder(self):
            w = holder.get("w")
            kind = getattr(getattr(webview, "FileDialog", None), "FOLDER", None)
            if kind is None:
                kind = getattr(webview, "FOLDER_DIALOG", 20)
            try:
                r = w.create_file_dialog(kind)
            except Exception as e:
                log_error(f"folder dialog: {e}")
                return None
            if not r:
                return None
            return r[0] if isinstance(r, (list, tuple)) else str(r)

    mac_tweaks()
    mac_icon()
    w = webview.create_window(H.APP_TITLE, url, js_api=Api(), width=1440, height=920, min_size=(980, 640),
                              text_select=True, zoomable=True, background_color="#F3F6FA")
    holder["w"] = w
    storage = H.state_dir() / "webview"
    storage.mkdir(exist_ok=True)
    kw = {"private_mode": False, "storage_path": str(storage)}
    icon = HERE / "icon.png"
    if icon.exists():
        kw["icon"] = str(icon)
    try:
        webview.start(**kw)
    except TypeError:  # an older pywebview without some of these options
        webview.start()
    return True


def main(argv: list) -> int:
    try:
        return _run_app(argv)
    finally:
        # Python joins thread-pool workers before atexit. Signal cancellation before those joins.
        shutdown_background_jobs()


def _run_app(argv: list) -> int:
    augment_path()
    def _on_term(_signum, _frame):
        shutdown_background_jobs()
        raise SystemExit(0)
    try:
        signal.signal(signal.SIGTERM, _on_term)
    except (ValueError, OSError):
        pass
    conf = load_conf()
    browser, serve_only = "--browser" in argv, "--serve" in argv
    existing = bool(conf.get("port")) and conf.get("pid") != os.getpid() and ping(conf["port"], conf["token"])
    srv = None if existing else start_server(conf)
    url = app_url(conf)
    if serve_only:
        print(url, flush=True)
    elif browser:
        webbrowser.open(url)
    else:
        if run_window(url):
            return 0  # the window was closed (loops keep running)
        print("pywebview isn't installed, so the app opens in your browser instead "
              "(run install_app.sh, or `pip install pywebview`, for its own window).", flush=True)
        webbrowser.open(url)
    if srv is None:  # another app process is serving it
        if not serve_only:
            print(url)
        return 0
    if not serve_only:
        print(f"The app is at {url}\nKeep this running while you use it in the browser; Ctrl-C quits "
              "(your loops keep running).", flush=True)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
