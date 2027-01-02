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
from functools import lru_cache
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
from sloop import learning, memory_words, slides_update  # noqa: E402

STATIC_TYPES = {".js": "application/javascript; charset=utf-8", ".css": "text/css; charset=utf-8", ".woff2": "font/woff2",
                ".png": "image/png", ".svg": "image/svg+xml"}  # what /web/ and /vendor/ serve
WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
AGENT_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,120}$")
ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-_]")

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


from sloop.app_terminal import ask, child_env  # noqa: E402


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
            rec / "claims.jsonl", rec / "hypotheses.jsonl", rec / "findings.jsonl", rec / "decisions.jsonl",
            rec / "progress.json", rec / "knowledge.jsonl", root / "knowledge-state.json", root / "feed.jsonl",
            root / "record-pending.json", repo / H.RESULTS_FILE,
        )),
        "feed": ":".join(sig(f) for f in (root / "feed.jsonl", repo / H.RESULTS_FILE,
                                            rec / "claims.jsonl", rec / "hypotheses.jsonl")),
        "briefing": ":".join(sig(f) for f in (rec / "hypotheses.jsonl", rec / "claims.jsonl", rec / "knowledge.jsonl",
                                               repo / H.RESULTS_FILE, root / "feed.jsonl")) + ":".join(sig(root / name) for name in (
            "briefing.json", "briefing.busy", "briefing-status.json", "briefing-status.busy",
            "knowledge-state.json", "NOTEBOOK.md", "INSTRUCTIONS.md")),
        "glossary": sig(root / "glossary.json"),
        "plain": f"{sig(root / 'plain.json')}:{sig(root / 'plain.busy')}",
        "slides": ":".join(sig(p) for p in (
            root / "slides" / "versions.jsonl", root / "slides" / "deck.html",
            root / "slides" / "busy.json", root / "slides" / "last-error.json",
            root / "slides" / "update-state.json", root / "slides" / "story.md", root / "NOTEBOOK.md", root / "INSTRUCTIONS.md",
        )),
        "chat": sig(chat_file(repo)),
        "viz": sig(H.viz_index_file(repo)),
        "memory": ":".join(sig(p) for p in (
            root / "NOTEBOOK.md", root / "INSTRUCTIONS.md", root / "NOTES.md", root / "state.json", memory_words.cache_file(repo),
            rec / "hypotheses.jsonl", root / "skills" / "global-drafts.json", root / "skills" / "assessments.jsonl",
            root / "skills" / "settings.json", root / "skills" / "recovered.json", root / "skills" / "learned.json", root / "skills" / "learning.json",
        )),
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
            needs = int(
                s["needs_human"] if s.get("needs_human") is not None
                else (len(s.get("pending") or []) + len(s.get("review_errors") or []))
            )
            d.update(running=True, starting=bool(s.get("starting")),
                     pending=needs,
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
    elif d["exists"]:
        d["ready"] = H.has_record(repo)
    if H.loop_key(repo) in FAILED:
        d["failed"] = True
    return d


def setup_info(repo: Path) -> dict:
    d = {"no_ask": H.Paths(repo).no_ask, "path": str(repo), "name": repo.name, "exists": repo.is_dir(), "git": False, "branch": None,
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
    d["record"] = H.has_record(repo)
    d["can_create_objective"] = not H.has_record_files(repo) and not H.Paths(repo).state.exists()
    pf = H._config.preflight_roles(
        path=child_env().get("PATH"),
        include_reporter=bool(H.SLIDES_AFTER_CHECKPOINT and (d["record"] or d["can_create_objective"])),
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
                    "every": st.get("checkpoint_every"), "detached_jobs": st.get("detached_jobs", []),
                    "jobs": [dict(team=tid, wait=t["wait"]) for tid, t in st.get("teams", {}).items() if t.get("wait")],
                    "teams": [{"id": t, "workstream": v.get("workstream")}
                              for t, v in sorted(st.get("teams", {}).items()) if v.get("active")],
                    "convo": [{"t": time.strftime("%b %d %H:%M", time.localtime(c["t"])), "who": c["who"],
                               "text": c["text"]} for c in st.get("convo", [])[-6:]]}
    from sloop import skills as _skills
    _spec = _skills.settings(H.Paths(repo))
    d["skill_settings"] = {
        "learn": _skills.learning_enabled(_spec),
        "share": _skills.share_mode(_spec),
        "team": _spec.get("team", "t1"),
        "configured": bool(_spec),
    }
    return d


def memory_opt_in(body: dict) -> str:
    # An older app tab may still explicitly request inspection only.
    if body.get("inspect") is True:
        return "inspect"
    return body.get("memory") if body.get("memory") in ("inspect", "auto") else ""


def initialize_project(repo: Path, body: dict) -> dict:
    """Create the record only. The first Start goes through the normal new-run path."""
    from sloop.cli import prepare_project
    with LOCK:
        if not repo.is_dir() or live_info(repo) or starting_proc(repo):
            raise ValueError("This project is unavailable or already running.")
        branch = prepare_project(H.Paths(repo), str(body.get("objective") or ""), time.strftime("%Y%m%d-%H%M"),
                                 new_branch=body.get("branch") is True, yes=True)
    return {"ok": True, "branch": branch}


def start_run(repo: Path, body: dict) -> dict:
    with LOCK:
        if live_info(repo) or starting_proc(repo):
            raise ValueError("A loop is already running for this project.")
        if not repo.is_dir():
            raise ValueError(f"The folder {repo} doesn't exist any more.")
        from sloop import conversion
        if reason := conversion.hold(H.Paths(repo)):
            raise ValueError(reason)
        if conversion.required(H.Paths(repo)):
            raise ValueError("Review this project's earlier milestones before starting. "
                             "The record remains available. Run herdr_loop.py convert-record --repo "
                             + str(repo) + " to preview the conversion.")
        key = H.loop_key(repo)
        prev = PROCS.get(key)
        if prev is not None and prev.poll() is None:  # the last loop is still shutting down
            try:
                prev.wait(15)
            except subprocess.TimeoutExpired:
                raise ValueError("The last loop is still shutting down. Try again in a moment.")
        if body.get("first_run") and (body.get("mode") != "new" or H.Paths(repo).state.exists() or not H.has_record(repo)):
            raise ValueError("The project changed. Refresh Overview before starting.")
        creating = body.get("create_objective") is True or body.get("quick_task") is True
        if creating:
            if body.get("mode") != "new" or H.has_record_files(repo) or H.Paths(repo).state.exists():
                raise ValueError("Existing project files found. Resume or finish setup in the editor.")
            if not str(body.get("prompt") or "").strip():
                raise ValueError("Enter a scientific objective to start.")
            for ref in body.get("goal_files") or []:
                path = (repo / str(ref)).resolve()
                if not path.is_file() or repo.resolve() not in path.parents:
                    raise ValueError(f"Invalid project reference: {ref}")
        ensure_herdr()
        pf = H._config.preflight_roles(
            path=child_env().get("PATH"),
            include_reporter=bool(H.SLIDES_AFTER_CHECKPOINT and (creating or H.has_record(repo))),
        )
        if not pf["ok"]:
            raise ValueError(pf["message"])
        mode = body.get("mode")
        cmd = [sys.executable, "-u", str(HERE / "herdr_loop.py"), "run", "--repo", str(repo), "--yes"]
        kick = None
        if mode == "new":
            if creating:
                cmd.append("--create-objective")
            if "checkin" in body:
                cmd.append("--checkin" if body["checkin"] else "--no-checkin")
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
                    if repo.resolve() in gp.parents and gp.is_file():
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
        if mode == "new" and not (repo / H.LOOP / "state.json").exists():
            from sloop.skills import configure, settings as skill_settings
            if isinstance(body.get("learn"), bool):
                cur = skill_settings(H.Paths(repo))
                if not cur or cur.get("learn") != body["learn"]:
                    configure(repo, {"op": "settings", "learn": body["learn"],
                                     "share": cur.get("share", "auto") if cur else "auto"})
            elif memory_opt_in(body):
                configure(repo, {"op": memory_opt_in(body)})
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
from sloop import app_advisor as _app_advisor  # noqa: E402
from sloop.app_advisor import (  # noqa: E402, F401
    CHAT_DRAFT,
    CHAT_INTRO,
    CHAT_KINDS,
    CHAT_LOCK,
    CHAT_RUNS,
    SANDBOX_EXEC,
    _open_questions_hint,
    _thread_request_qid,
    chat_call,
    chat_command,
    chat_drafts,
    chat_file,
    chat_guard,
    chat_load,
    chat_models,
    chat_parse,
    chat_post,
    chat_prompt,
    chat_reply,
    chat_save,
    chat_thread,
    chat_view,
    guarded,
    kill_group,
)
_app_advisor.log_error = log_error


def record_save(repo: Path, body: dict) -> dict:
    """The record editor's Save: through the loop if one is running (it applies the change at the next checkpoint),
    otherwise written and committed now."""
    goals, ms, why = str(body.get("goals") or ""), str(body.get("milestones") or ""), str(body.get("why") or "")
    caps = str(body["capabilities"]) if "capabilities" in body and body.get("capabilities") is not None else None
    if not goals.strip():
        raise ValueError("Enter a scientific objective.")
    paths = H.Paths(repo)
    if (("expected_goals" in body and H.read_text(paths.objective) != body["expected_goals"])
            or ("expected_capabilities" in body and H.read_text(paths.capabilities) != body["expected_capabilities"])):
        raise ValueError("Project changed during editing. Reopen the editor to review current standards.")
    current = H.read_text(paths.milestones)
    if "milestones" in body and ms.strip() != current.strip():
        raise ValueError("Earlier milestones are read-only. Edit the objective or capability success bar.")
    if body.get("milestones") is None:
        ms = current
    elif "prior_milestones" in body and body["prior_milestones"] != current:
        raise ValueError("Milestones changed while the editor was open. Reopen it before saving.")
    if live_info(repo):
        out = []
        payload = {"goals": goals, "milestones": ms, "why": why}
        if caps is not None:
            payload["capabilities"] = caps
        ask(loop_sock(repo), "record_edit", [json.dumps(payload)], timeout=30, on_resp=out.append)
        last = out[-1] if out else {"ok": False, "msg": "no answer from the loop"}
        return {"ok": bool(last.get("ok")), "msg": last.get("msg", ""), "held": True}
    r = H.write_record(repo, goals, ms, "Update the scientific objective and capabilities (from Sloop)",
                       capabilities=caps, why=why)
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
from sloop import app_snapshot as _app_snapshot  # noqa: E402
from sloop.app_snapshot import (  # noqa: E402, F401
    SNAP_BUILT,
    SNAP_CODE,
    SNAP_CSP,
    SNAP_DROP,
    SNAP_HEAD,
    SNAP_IMAGES_MAX,
    SNAP_IMG,
    SNAP_SAVED,
    _snap_join,
    _snap_pack,
    _snap_script,
    _snap_scrub,
    _snap_strings,
    snapshot_build,
    snapshot_data,
    snapshot_html,
    snapshot_reveal,
    snapshot_save,
)

# ─────────────────────────────── terminals ───────────────────────────────
from sloop.app_terminal import CTTY, Term, ws_frame, ws_read  # noqa: E402, F401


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
    status_only = op == "status"
    key = H.loop_key(repo) + (":status" if status_only else "")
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
    if op not in ("refresh", "status"):
        return {"ok": False, "msg": "unknown briefing op"}
    model_override = str(body.get("model") or "").strip()
    chosen, _, eff_name, _ = H.resolve_briefing_model(model_override)
    if not chosen or not chosen.get("ok"):
        return {"ok": False, "msg": f"Briefing model '{eff_name}' isn't available on PATH."}
    with BRIEF_LOCK:
        busy_now = H.status_busy(repo) if status_only else H.is_briefing_busy(repo)
        if key in BRIEF_RUNS or busy_now:
            return {"ok": True, "busy": True, "model": eff_name}
        BRIEF_RUNS[key] = {"proc": None, "stopped": False, "model": chosen["name"]}

    def worker() -> None:
        try:
            generate = H.generate_status if status_only else H.generate_briefing
            generate(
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


_app_snapshot.LOCK = LOCK
_app_snapshot.HERE = HERE
_app_snapshot.project_text_preview = project_text_preview
_app_snapshot.reveal = reveal


_RECORD_HTTP_CACHE: dict = {}
_RECORD_HTTP_LOCK = threading.Lock()


def _record_cache_sig(repo: Path, editor: bool) -> tuple:
    """Stat fingerprint covering every file that feeds /api/record (returns None on unexpected error)."""
    p = H.Paths(repo)
    paths = [
        repo, p.record, p.root, p.slides, p.directives, repo / ".git" / "HEAD",
        p.objective, p.record / H.OLD_OBJECTIVE_FILE, p.capabilities, p.milestones, p.progress,
        p.claims, p.findings, p.hypotheses, p.knowledge, p.decisions, p.results,
        p.feed, p.state, p.pending, p.steering, p.root / "plain.json", H.plain_busy_file(repo),
        p.root / "reading-links.json", p.root / "objective-conversion.json",
        p.slides / "versions.jsonl", p.slides / "storyline.json", p.slides / "deck.html",
        HERE / "herdr_loop_config.py",
    ]
    sig = [editor, bool(H.is_plain_busy(repo))]
    for path in paths:
        try:
            st = path.stat()
            sig.append((st.st_mtime_ns, st.st_size))
        except OSError:
            sig.append(None)
    return tuple(sig)


_RECORD_SUMMARY_CACHE: dict = {}


def _cached_record_data(repo: Path, editor: bool) -> tuple:
    """Cache parsed record dict + serialized JSON bytes by file-stat signature."""
    key = (str(repo.resolve()), editor)
    sig = _record_cache_sig(repo, editor)
    with _RECORD_HTTP_LOCK:
        hit = _RECORD_HTTP_CACHE.get(key)
        if hit and hit[0] == sig:
            return hit[1], hit[2]
    data = record_payload(repo, editor=editor)
    if data.get("on") and not editor:
        # Interactive view only. Private steering never enters a snapshot or agent input.
        p = H.Paths(repo)
        if not p.steering.is_symlink() and not p.root.is_symlink():
            data["steering"] = [{k: m.get(k) for k in ("id", "t", "prompt", "done")}
                                for m in H.jsonl_dicts(p.steering) if m.get("done")]
    raw = json.dumps(data).encode()
    with _RECORD_HTTP_LOCK:
        if len(_RECORD_HTTP_CACHE) >= 8 and key not in _RECORD_HTTP_CACHE:
            _RECORD_HTTP_CACHE.pop(next(iter(_RECORD_HTTP_CACHE)))
        _RECORD_HTTP_CACHE[key] = (sig, data, raw)
    return data, raw


@lru_cache(maxsize=4)
def _experiment_index(repo, signature):
    # Keep only the small navigation index. Searching and paging must not rebuild Progress.
    from sloop import narrative
    return narrative.experiment_index(narrative.view(repo))


def _cached_record_json(repo: Path, editor: bool) -> bytes:
    return _cached_record_data(repo, editor)[1]


def _cached_record_summary_json(repo: Path) -> bytes:
    key = str(repo.resolve())
    sig = _record_cache_sig(repo, False)
    with _RECORD_HTTP_LOCK:
        hit = _RECORD_SUMMARY_CACHE.get(key)
        if hit and hit[0] == sig:
            return hit[1]
    raw = json.dumps(H.record_summary_view(repo)).encode()
    with _RECORD_HTTP_LOCK:
        if len(_RECORD_SUMMARY_CACHE) >= 12 and key not in _RECORD_SUMMARY_CACHE:
            _RECORD_SUMMARY_CACHE.pop(next(iter(_RECORD_SUMMARY_CACHE)))
        _RECORD_SUMMARY_CACHE[key] = (sig, raw)
    return raw


def record_payload(repo: Path, *, editor=False, applied_only=False, snapshot=None) -> dict:
    """The Explorer's record, with its plain-words versions (sloop/plain.py)."""
    rv = H.record_view(repo, applied_only=applied_only, snapshot=snapshot)
    if rv.get("on") and not editor:
        from sloop.slides import latest_navigation
        from sloop.record import comparison_previews
        rv["slide_nav"] = latest_navigation(repo)
        rv["comparison_previews"] = comparison_previews(rv.get("experiments") or [])
        if not applied_only:
            from sloop.reading import attach_links
            from sloop.plain import plain_file
            attach_links(rv, H.load_json(plain_file(repo), {}), repo=repo)
    if editor:
        rv["reserved_milestones"] = sorted(H.reserved_milestones(H.Paths(repo), {m["id"] for m in rv.get("milestones", [])}))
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
    from sloop import reading
    if op == "previous_summary":
        try:
            return dict(ok=True, **reading.previous_version(repo, str(body.get("key")), body.get("restore")))
        except (ValueError, BlockingIOError) as exc:
            return dict(ok=False, msg=str(exc))
    if op == "reading_links":
        try:
            return dict(ok=True, **reading.review_links(repo, str(body.get("first") or ""), str(body.get("last") or ""),
                                                         body.get("choices")))
        except (ValueError, BlockingIOError) as exc:
            return dict(ok=False, msg="A summary is being written. Try again shortly." if isinstance(
                exc, BlockingIOError) else str(exc))
    if op == "preview_history":
        try:
            return dict(ok=True, **reading.prepare(repo, str(body.get("first")), str(body.get("last")),
                                                   str(body.get("mode") or "both")))
        except ValueError as exc:
            return {"ok": False, "msg": str(exc)}
    if op not in ("refresh", "rewrite", "resume"):
        return {"ok": False, "msg": "unknown op"}
    is_resume = op == "resume"
    job = H.resumable_plain_job(repo) if is_resume else {}
    if is_resume and not job:
        return {"ok": True, "resumed": False}
    milestone = str(job.get("scope") if is_resume else (body.get("milestone") or "")).strip()
    experiment_scope = re.fullmatch(
        r"comparisons:(?:recent|older)|(?:comparison|runs):(?:cg|step):[a-f0-9]{24}|comparison:exp:[\w.:-]{1,200}", milestone)
    historical = reading.SCOPE.fullmatch(milestone)
    if historical:
        try:
            preview = reading.prepare(repo, *historical.groups()[:3])
        except ValueError as exc:
            return {"ok": False, "msg": str(exc)}
        if (not reading.same_inputs(preview["scope"], milestone)
                or not is_resume and preview["scope"] != milestone):
            return {"ok": False, "msg": "This range or its settings changed. Preview again."}
        if not preview["calls"]:
            return {"ok": True, "up_to_date": True}
    if milestone and not historical and milestone != "timeline:older" and not experiment_scope and not re.fullmatch(r"[A-Za-z0-9_-]{1,24}", milestone):
        return {"ok": False, "msg": "invalid milestone id"}
    force = bool(job.get("force", True)) if is_resume else (op == "rewrite")
    writer, reviewer = H.plain_models()
    if not writer:
        return {"ok": False, "msg": "No model is installed to write the plain words. Choose one in Research Record."}
    if experiment_scope and not reviewer:
        return {"ok": False, "msg": "Choose an available reviewer before writing experiment summaries."}
    if milestone in ("research", "chapters", "timeline", "timeline:older") and not reviewer:
        return {"ok": False, "msg": "Choose an available reviewer before writing research answers."}
    if op == "refresh" and not historical:
        rv = H.record_view(repo)
        counts = H.plain_view(repo, rv) if rv.get("on") else {}
        if not counts or not (milestone in ("timeline", "timeline:older") or experiment_scope or counts.get("stale") or counts.get("comparisons", {}).get("recent")):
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
                marker = H.plain_busy_file(repo)
                if (H.load_json(marker, {}) or {}).get("pid") == os.getpid():
                    marker.unlink()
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
    if op not in ("regenerate", "update", "change", "resume", "outline"):
        return {"ok": False, "msg": "unknown slides op"}
    if not H.has_record(repo):
        return {"ok": False, "msg": "Add a scientific objective to generate Overview Slides."}
    if op == "outline":
        model_override = str(body.get("model") or "").strip()
        req_text = str(body.get("request") or "").strip()
        chosen, _, eff_name, _ = H.resolve_reporter_model(model_override)
        if not chosen or not chosen.get("ok"):
            return {"ok": False, "msg": f"Outline model '{eff_name}' isn't available on PATH."}
        with SLIDES_LOCK:
            if key in SLIDES_RUNS or H.is_slides_busy(repo):
                return {"ok": True, "busy": True, "model": eff_name, "via": "outline"}
            job_run = SLIDES_RUNS[key] = {"proc": None, "stopped": False, "model": chosen["name"],
                                "reviewer": "", "trigger": "outline", "stage": "storyline",
                                "progress": {"stage": "storyline", "pct": 25, "started_at": time.time()}, "thread": None}
        def on_outline_proc(p) -> None:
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
        def outline_worker() -> None:
            try:
                H.generate_outline(
                    repo, request=req_text, model_override=model_override, env=child_env(),
                    on_proc=on_outline_proc,
                    is_stopped=lambda: APP_SHUTTING_DOWN.is_set() or job_run["stopped"],
                    reason="manual",
                )
            except Exception:
                log_error(traceback.format_exc())
            finally:
                with SLIDES_LOCK:
                    SLIDES_RUNS.pop(key, None)
        th = threading.Thread(target=outline_worker, daemon=True, name="outline")
        with SLIDES_LOCK:
            if key in SLIDES_RUNS:
                SLIDES_RUNS[key]["thread"] = th
        th.start()
        return {"ok": True, "busy": True, "model": chosen["name"], "via": "outline"}
    if op == "update" and slides_update.current(repo):
        return {"ok": True, "unchanged": True, "msg": "The slides are up to date."}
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
            job = H.resumable_plain_job(repo)
            if job and not str(job.get("scope", "")).startswith("history:"):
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
    procs, threads = [], learning.stop() + memory_words.stop()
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
    if not H.has_record(repo):
        return {"ok": False, "msg": "Add a scientific objective to generate Overview Slides."}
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
    """Create, refine, re-run, stop, or delete a Visualization item."""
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
            use_gzip = (len(body) >= 2048 and ctype.startswith(("application/json", "text/"))
                        and "gzip" in (self.headers.get("Accept-Encoding") or "").lower())
            if use_gzip:
                body = gzip.compress(body, compresslevel=5)
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            if use_gzip:
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Vary", "Accept-Encoding")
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
                    repo = known_project(q["repo"]) if q.get("repo") else None
                    return self._json(H._config.editable_config(path=child_env().get("PATH"), repo=repo))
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
                    projs = [project_summary(p) for p in listed]
                    mac_dock_badge(any(p.get("pending") for p in projs))
                    return self._json({"projects": projs, "closed": closed_view(listed),
                                       "herdr": dict(HERDR, found=bool(shutil.which("herdr"))),
                                       "window": MODE["window"], "hold_sec": H.TYPING_HOLD_SEC})
                if u.path == "/api/state":
                    repo = known_project(q.get("repo", ""))
                    info = live_info(repo)
                    old = False
                    pi = memory_words.instructions_view(repo)
                    if info:
                        try:
                            r = ask(Path(info["sock"]), "state", [], timeout=5)
                            if r.get("ok"):
                                enrich_agents_models(r["state"].get("agents_info") or [])
                                enrich_refactor_progress(repo, r["state"])
                                for team in r["state"].get("teams", []):
                                    wait = team.get("wait") or {}
                                    directive = wait.get("directive") or team.get("directive")
                                    words = H.directive_plain(repo / H.LOOP, directive, team["id"])
                                    team["plain_summary"] = words.get("summary", "")
                                    if words.get("title"):
                                        team["plain"] = words["title"]
                                cps = r["state"].get("checkpoint_list")
                                if isinstance(cps, list) and cps and "feed_n" not in cps[0]:
                                    st_disk = read_state(repo) or {}
                                    disk_cps = st_disk.get("checkpoints") or cps
                                    r["state"]["checkpoint_list"] = H.checkpoint_list_view(
                                        repo, disk_cps, run_id=str(r["state"].get("run") or st_disk.get("run_id") or ""),
                                    )
                                    r["state"].setdefault("checkpoints_total", len(disk_cps))
                                return self._json({"running": True, "state": r["state"], "project_instructions": pi})
                            old = "unknown command" in str(r.get("msg", ""))  # a loop from before the app
                        except (OSError, ValueError) as e:
                            log_error(f"state for {repo}: {e}")
                    return self._json({"running": False, "setup": dict(setup_info(repo), old_loop=old), "project_instructions": pi})
                if u.path == "/api/setup":
                    return self._json(setup_info(known_project(q.get("repo", ""))))
                if u.path == "/api/storage":
                    repo = known_project(q.get("repo", ""))
                    active, _, _ = storage_ctx(repo)
                    return self._json(H.storage_scan(repo, force=(q.get("refresh") == "1"), active_teams=active))
                if u.path == "/api/record":  # the Explorer: objective, milestones, claims, sub-goals (from files)
                    repo = known_project(q.get("repo", ""))
                    return self._send(200, _cached_record_json(repo, q.get("editor") == "1"), "application/json")
                if u.path == "/api/record/summary":  # fast lightweight summary (<100 KB gzipped)
                    repo = known_project(q.get("repo", ""))
                    return self._send(200, _cached_record_summary_json(repo), "application/json")
                if u.path == "/api/record/story":  # validated Story -> Capabilities slice (no full experiment dump)
                    repo = known_project(q.get("repo", ""))
                    data, _ = _cached_record_data(repo, False)
                    return self._json(H.slice_story(data))
                if u.path == "/api/record/experiments":  # paginated, server-filtered scientific comparisons
                    repo = known_project(q.get("repo", ""))
                    data, _ = _cached_record_data(repo, False)
                    index = _experiment_index(repo, _record_cache_sig(repo, False)) if data.get("experiments") else None
                    return self._json(H.slice_experiments(data, q, index=index))
                if u.path == "/api/record/experiment":  # single experiment + comparison group detail
                    repo = known_project(q.get("repo", ""))
                    data, _ = _cached_record_data(repo, False)
                    return self._json(H.slice_experiment_detail(data, str(q.get("id") or "")))
                if u.path == "/api/record/records":  # formal claims, hypotheses, decisions, specs
                    repo = known_project(q.get("repo", ""))
                    data, _ = _cached_record_data(repo, False)
                    return self._json(H.slice_records(data))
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
                if u.path == "/api/steering":
                    from sloop.steering import view
                    return self._json(view(known_project(q.get("repo", "")), q.get("before")))
                if u.path == "/api/briefing":  # independent read-only Project Brief + staleness & model info
                    repo = known_project(q.get("repo", ""))
                    res = H.briefing_view(repo, float(q.get("since") or 0))
                    with BRIEF_LOCK:
                        run = BRIEF_RUNS.get(H.loop_key(repo))
                        if H.loop_key(repo) + ":status" in BRIEF_RUNS:
                            res["status_busy"] = True
                    if run:
                        res["busy"] = True
                        res["busy_model"] = run.get("model") or res.get("busy_model") or ""
                    return self._json(res)
                if u.path == "/api/skills":
                    from sloop.skills import view
                    repo = known_project(q.get("repo", ""))
                    default, label = learning.memory_model()
                    data = view(repo, include_drafts=False)
                    words = memory_words.view(repo, data)
                    if words["missing"]:
                        words["writer"] = learning.memory_model(setting="MEMORY_MODEL")[1]
                    return self._json(dict(data, learning=learning.status(repo), words=words,
                                           default_model=(default or {}).get("spec", ""), default_label=label))
                if u.path == "/api/skills/learn":
                    return self._json(learning.status(known_project(q.get("repo", ""))))
                if u.path == "/api/search":  # search within the selected project (Cmd-K, interactive human search)
                    return self._json(H.search_project(known_project(q.get("repo", "")), q.get("q", ""),
                                                       int(q.get("limit") or 40), include_private=True))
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
                if u.path == "/api/assignment":
                    from sloop.util import assignment_source
                    return self._json(assignment_source(known_project(q.get("repo", "")), q.get("file", ""),
                                                        q.get("sha256", "")))
                if u.path == "/api/timeline":
                    from sloop.narrative import view
                    repo = known_project(q.get("repo", ""))
                    busy = H.is_plain_busy(repo)
                    return self._json(dict(view(repo), canWrite=not busy and H.has_record(repo),
                                           writing=busy.get("scope") in ("timeline", "timeline:older")
                                           or str(busy.get("scope")).startswith("history:"),
                                           progress=[busy.get("done", 0), busy.get("total", 0)]))
                if u.path == "/api/feed":  # the Research Feed (from files)
                    return self._json(H.feed_view(known_project(q.get("repo", "")), q.get("team", ""),
                                                  q.get("kind", ""), q.get("milestone", ""),
                                                  int(q.get("limit") or 60), query=q.get("query", ""),
                                                  before=q.get("before"), after=q.get("after"), around=q.get("around"),
                                                  since=float(q["since"]) if q.get("since") else None))
                if u.path == "/api/file":  # an image in a project, for agent content (see web/render.js)
                    try:
                        f = project_image(known_project(q.get("repo", "")), q.get("path", ""))
                    except (FileNotFoundError, ValueError, OSError):
                        return self._send(404, b"not found", "text/plain")
                    return self._send(200, f.read_bytes(), IMAGE_TYPES[f.suffix.lower()], sandbox=True)
                if u.path == "/api/chat":  # the chat about a project, or the record editor's (see chat_view)
                    return self._json(chat_view(known_project(q.get("repo", "")), q.get("mode", "chat")))
                if u.path == "/api/viz":  # Visualization library list + staleness + starters + data catalog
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
                if u.path == "/api/viz/item":  # Single Visualization item details & provenance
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
                    values = body["values"] if isinstance(body.get("values"), dict) else body
                    repo = known_project(body["repo"]) if body.get("repo") else None
                    updated = H._config.update_user_config(values, repo=repo)
                    H.reload_config()
                    guards_res = None
                    if repo is not None and isinstance(body.get("guards"), dict):
                        from sloop import guards as _guards
                        guards_res = _guards.save(repo, body["guards"].get("frozen_paths"), body["guards"].get("sealed_paths"))
                    return self._json({"ok": True, **updated, **({"guards": guards_res} if guards_res is not None else {})})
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
                    from sloop import skills as _skills
                    op = body.get("op")
                    if op in ("recovery_preview", "recovery_stage"):
                        from sloop.skill_recovery import recover
                        return self._json(recover(repo, body.get("token", "") if op == "recovery_stage" else None))
                    if op == "global_preview":
                        return self._json(_skills.preview_global_promotion(repo, str(body.get("id") or "")))
                    if op == "global_promote":
                        return self._json(_skills.promote_to_global(repo, str(body.get("id") or "")))
                    if op == "global_import":
                        return self._json(_skills.seed_global_priors(repo))
                    result = _skills.configure(repo, body)
                    if op == "mode" and body.get("mode") == "off":
                        learning.stop(repo)
                        memory_words.stop(repo)
                    return self._json(result)
                if path == "/api/questions":
                    from sloop.questions import organize
                    return self._json(organize(repo, body, child_env(), APP_SHUTTING_DOWN.is_set))
                if path == "/api/knowledge":
                    from sloop import knowledge as _knowledge
                    return self._json(_knowledge.configure(repo, body))
                if path == "/api/skills/words":
                    if body.get("op") == "stop":
                        memory_words.stop(repo)
                        return self._json({"ok": True})
                    return self._json(memory_words.refresh(repo, body.get("stamp"), child_env(), APP_SHUTTING_DOWN.is_set))
                if path == "/api/skills/invite":
                    return self._json(learning.invitation(repo, body.get("op")))
                if path == "/api/skills/learn":
                    if body.get("op") == "stop":
                        learning.stop(repo)
                        return self._json({"ok": True})
                    if body.get("op") != "start" or APP_SHUTTING_DOWN.is_set():
                        raise ValueError("Cannot start history review.")
                    return self._json(learning.start(repo, str(body.get("model") or ""), child_env(),
                                                     digest=body.get("digest") or "",
                                                     opt_in=memory_opt_in(body)))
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
                if path == "/api/record/assessments":
                    from sloop.evidence import EvidenceSnapshot
                    from sloop.standards import Assessment
                    snap = EvidenceSnapshot(repo)
                    assessment = Assessment(snap, {c["id"]: c for c in snap.claims if c.get("id")},
                                            H.read_text(snap.p.objective), H.read_text(snap.p.capabilities))
                    return self._json(dict(ok=True, losses=assessment.invalidated(
                        str(body.get("goals", "")), str(body.get("capabilities", "")))))
                if path == "/api/record/initialize":
                    return self._json(initialize_project(repo, body))
                if path == "/api/record/draft_objective":
                    return self._json(H.draft_objective_amendment(repo))
                if path == "/api/record/save":
                    return self._json(record_save(repo, body))
                if path == "/api/storage":
                    return self._json(storage_post(repo, body))
                if path == "/api/cmd":
                    cmd, args = str(body.get("cmd", "")), [str(a) for a in body.get("args", [])]
                    if cmd == "no-ask" and not live_info(repo):
                        return self._json({"ok": True, "msg": H.Paths(repo).set_no_ask(args)})
                    sock = loop_sock(repo)
                    if cmd in ("say", "msg", "steer", "followup"):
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


_app_snapshot.record_payload = record_payload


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


_DOCK_LOCK = threading.Lock()
_DOCK_STATE: dict = {"active": None, "plain": None, "badged": None}


def _mac_dock_images():
    """Lazily load plain and red-dot-badged NSImage variants of icon.png (macOS AppKit only)."""
    if _DOCK_STATE["plain"] is not None:
        return _DOCK_STATE["plain"], _DOCK_STATE["badged"]
    icon = HERE / "icon.png"
    if not icon.exists():
        return None, None
    from AppKit import (
        NSBezierPath,
        NSBitmapImageRep,
        NSColor,
        NSCompositingOperationSourceOver,
        NSGraphicsContext,
        NSImage,
        NSMakeRect,
        NSMakeSize,
        NSShadow,
    )
    from Foundation import NSZeroRect

    plain = NSImage.alloc().initWithContentsOfFile_(str(icon))
    if plain is None:
        return None, None
    w, h = plain.size().width, plain.size().height
    rep = NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
        None, int(w), int(h), 8, 4, True, False, "NSCalibratedRGBColorSpace", 0, 0
    )
    ctx = NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep)
    NSGraphicsContext.saveGraphicsState()
    try:
        NSGraphicsContext.setCurrentContext_(ctx)
        plain.drawInRect_fromRect_operation_fraction_(
            NSMakeRect(0, 0, w, h), NSZeroRect, NSCompositingOperationSourceOver, 1.0
        )
        cx, cy = w * 0.855, h * 0.855
        r_ring, r_dot = w * 0.104, w * 0.084
        sh = NSShadow.alloc().init()
        sh.setShadowOffset_(NSMakeSize(0, -h * 0.008))
        sh.setShadowBlurRadius_(h * 0.022)
        sh.setShadowColor_(NSColor.colorWithCalibratedRed_green_blue_alpha_(0.0, 0.0, 0.0, 0.34))
        sh.set()
        NSColor.whiteColor().setFill()
        NSBezierPath.bezierPathWithOvalInRect_(NSMakeRect(cx - r_ring, cy - r_ring, 2 * r_ring, 2 * r_ring)).fill()
        NSShadow.alloc().init().set()
        NSColor.colorWithCalibratedRed_green_blue_alpha_(0.95, 0.12, 0.16, 1.0).setFill()
        NSBezierPath.bezierPathWithOvalInRect_(NSMakeRect(cx - r_dot, cy - r_dot, 2 * r_dot, 2 * r_dot)).fill()
    finally:
        NSGraphicsContext.restoreGraphicsState()
    badged = NSImage.alloc().initWithSize_(NSMakeSize(w, h))
    badged.addRepresentation_(rep)
    _DOCK_STATE["plain"] = plain
    _DOCK_STATE["badged"] = badged
    return plain, badged


def mac_icon(badged: bool = False) -> None:
    if sys.platform != "darwin":
        return
    try:
        from AppKit import NSApplication
        plain, dot = _mac_dock_images()
        img = dot if badged else plain
        if img is not None:
            app = NSApplication.sharedApplication()
            app.setApplicationIconImage_(img)
            tile = app.dockTile()
            if tile is not None:
                tile.display()
    except Exception:
        pass


def mac_dock_badge(active: bool, force: bool = False) -> None:
    """Show or clear the little red notification dot on the macOS Dock icon (thread-safe, idempotent)."""
    if sys.platform != "darwin" or not MODE.get("window"):
        return
    want = bool(active)
    with _DOCK_LOCK:
        if not force and _DOCK_STATE["active"] is want:
            return
        _DOCK_STATE["active"] = want

    def _apply() -> None:
        mac_icon(badged=want)

    try:
        if threading.current_thread() is threading.main_thread():
            _apply()
        else:
            from PyObjCTools import AppHelper
            AppHelper.callAfter(_apply)
    except Exception:
        pass


def any_project_needs_human() -> bool:
    """True if any active project currently needs the human (questions, review outages, prompts, proposals, errors)."""
    for repo in project_paths():
        try:
            if project_summary(repo).get("pending"):
                return True
        except Exception:
            continue
    return False


def _dock_badge_watcher(stop_ev: threading.Event, interval: float = 3.0) -> None:
    """Background watcher keeping the macOS Dock red dot current even when the window is minimized or hidden."""
    # Brief initial pause so pywebview finishes initializing the Cocoa app before the first paint.
    if stop_ev.wait(0.8):
        return
    first = True
    while not stop_ev.is_set():
        try:
            mac_dock_badge(any_project_needs_human(), force=first)
            first = False
        except Exception:
            pass
        stop_ev.wait(interval)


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
    with _DOCK_LOCK:
        _DOCK_STATE["active"] = None
    dock_stop = threading.Event()
    if sys.platform == "darwin":
        threading.Thread(target=_dock_badge_watcher, args=(dock_stop,), daemon=True, name="dock-badge").start()
    try:
        try:
            webview.start(**kw)
        except TypeError:  # an older pywebview without some of these options
            webview.start()
    finally:
        dock_stop.set()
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
