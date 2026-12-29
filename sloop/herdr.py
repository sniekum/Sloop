"""Every command Sloop sends to herdr (plus optional headless reviewer turns), in one place."""
from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import time
from pathlib import Path

from . import config as cfg
from .util import strip_ansi


class HerdrError(RuntimeError):
    def __init__(self, args: tuple, payload: dict, elapsed: float):
        self.cmd, self.payload, self.elapsed = args, payload, elapsed
        self.code = _find(payload, "code")
        super().__init__(f"herdr {' '.join(args[:2])}: {self.code or payload}")


class StopLoop(Exception):
    pass


class AgentGone(Exception):
    pass


def _find(obj, key):
    """First string value for `key` anywhere in nested JSON."""
    if isinstance(obj, dict):
        if isinstance(obj.get(key), str):
            return obj[key]
        obj = list(obj.values())
    if isinstance(obj, list):
        for v in obj:
            r = _find(v, key)
            if r is not None:
                return r
    return None


def herdr(*args: str, timeout=None) -> dict:
    t0 = time.time()
    proc = subprocess.run(["herdr", *args], capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        try:
            payload = json.loads(proc.stderr)
        except json.JSONDecodeError:
            payload = {"message": (proc.stderr or proc.stdout).strip()}
        raise HerdrError(args, payload, time.time() - t0)
    out = proc.stdout.strip()
    try:
        return json.loads(out) if out else {}
    except json.JSONDecodeError:
        return {"raw": proc.stdout.strip("\n")}  # a screen: its first line keeps its indent


def agent_status(resp: dict):
    agent = (resp.get("result") or {}).get("agent") or {}
    s = agent.get("agent_status") or agent.get("status") or agent.get("state")
    return s if isinstance(s, str) else None


def agent_read_tail(name: str, lines: int = 25, *, recent=False, **options) -> str:
    """Read terminal text without attaching. Diagnostics prefer the visible screen, the Advisor wants scrollback."""
    for source in (("recent", "visible") if recent else ("visible", "recent")):
        try:
            resp = herdr("agent", "read", name, "--source", source, "--lines", str(lines), **options)
        except HerdrError:
            continue
        text = (
            _find(resp, "text")
            or _find(resp, "content")
            or _find(resp, "output")
            or resp.get("raw")
            or ""
        )
        if not text and isinstance(resp.get("result"), dict):
            res = resp["result"]
            if isinstance(res.get("lines"), list):
                text = "\n".join(str(x) for x in res["lines"])
        clean = strip_ansi(str(text)).strip("\n")  # not the first line's indent: a menu's layout depends on it
        if clean.strip():
            return "\n".join(clean.splitlines()[-lines:])
    return ""


def herdr_sockets() -> list:
    """Where herdr's server listens: HERDR_SOCKET_PATH, else under the config folder (per session, if one is set)."""
    env = os.environ
    if env.get("HERDR_SOCKET_PATH"):
        return [Path(env["HERDR_SOCKET_PATH"]).expanduser()]
    out = []
    for base in (Path(env["XDG_CONFIG_HOME"]) if env.get("XDG_CONFIG_HOME") else None, Path.home() / ".config"):
        if base is None:
            continue
        if env.get("HERDR_SESSION"):
            out.append(base / "herdr" / "sessions" / env["HERDR_SESSION"] / "herdr.sock")
        out.append(base / "herdr" / "herdr.sock")
    return out


def sock_alive(p: Path, timeout: float = 1.0) -> bool:
    if not p.exists():
        return False
    s = socket.socket(socket.AF_UNIX)
    s.settimeout(timeout)
    try:
        s.connect(str(p))
        return True
    except OSError:
        return False
    finally:
        s.close()


def herdr_server_up() -> bool:
    if any(sock_alive(p) for p in herdr_sockets()):
        return True
    hb = shutil.which("herdr")
    if not hb:
        return False
    try:  # a socket somewhere we don't know about?
        r = subprocess.run([hb, "status", "server"], capture_output=True, text=True, timeout=5,
                           stdin=subprocess.DEVNULL)
        text = (r.stdout + r.stderr).lower()
        return r.returncode == 0 and not re.search(r"not running|no server|stopped|unreachable|refused", text)
    except (OSError, subprocess.SubprocessError):
        return False


def herdr_server_argv() -> list:
    """Runs herdr's server in the foreground, with no window (the agents' terminals live in it)."""
    return [shutil.which("herdr") or "herdr", "server"]


def herdr_attach_argv(name: str, takeover: bool = False) -> list:
    """A live terminal into an agent: the rendered screen, then live frames; one client types at a time."""
    return [shutil.which("herdr") or "herdr", "agent", "attach", name] + (["--takeover"] if takeover else [])


def herdr_tested() -> dict:
    """The herdr version Sloop was last checked against, from herdr-tested.json ({} if it can't be read)."""
    try:
        d = json.loads(cfg.HERDR_TESTED_FILE.read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def herdr_status() -> dict:
    """`herdr status --json`: the installed herdr's version and protocol, and its running server's. {} if unreadable."""
    try:
        p = subprocess.run(["herdr", "status", "--json"], capture_output=True, text=True, timeout=10,
                           stdin=subprocess.DEVNULL)
        d = json.loads(p.stdout)
        return d if isinstance(d, dict) else {}
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}


def herdr_check(status: dict = None, tested: dict = None) -> str:
    """A plain warning when herdr isn't the version Sloop was tested with, or its server needs a restart; "" when
    all is well (or herdr isn't installed, which is reported elsewhere)."""
    if status is None and not shutil.which("herdr"):
        return ""
    st = herdr_status() if status is None else status
    t = herdr_tested() if tested is None else tested
    tv = t.get("version") or "?"
    how = "To check this version, run `python3 dev/test_herdr.py` in Sloop's folder."
    client, server = st.get("client") or {}, st.get("server") or {}
    if not client.get("version"):
        return (f"Couldn't read herdr's version (`herdr status --json` gave nothing usable). Sloop was tested with "
                f"herdr {tv}. {how}")
    msgs = []
    if client["version"] != tv or (t.get("protocol") and client.get("protocol") != t["protocol"]):
        msgs.append(f"Sloop was tested with herdr {tv}; you have {client['version']}. If agents don't start, or "
                    f"turns seem to end at the wrong time, this may be why. {how}")
    if server.get("running") and (server.get("restart_needed") or server.get("server_binary_stale")
                                  or server.get("compatible") is False):
        msgs.append(f"herdr's background server is running version {server.get('version') or '?'}, not the installed "
                    f"{client['version']}, and needs a restart. Restarting it ends the agents running in it, so do it "
                    "between runs.")
    return " ".join(msgs)


def run_headless_turn(kind: str, args: list, cwd: Path, prompt: str, timeout: int = 1800) -> tuple:
    """Run one non-interactive reviewer turn via the agent's CLI (`codex exec`, `claude -p`, `agy -p`).
    Returns (returncode, tail_output, elapsed_sec)."""
    t0 = time.time()
    exe = shutil.which(kind)
    if not exe:
        return 127, f"`{kind}` not found on PATH", time.time() - t0
    extra = [str(x) for x in (args or [])]
    if kind == "codex":
        # Strip interactive-only flags if present, pass through model/sandbox flags cleanly
        cmd = [exe, "exec", "--skip-git-repo-check", *extra, prompt]
    elif kind == "claude":
        cmd = [exe, "-p", *extra, prompt]
    elif kind == "agy":
        cmd = [exe, "-p", *extra, prompt]
    else:
        return 2, f"headless mode is not supported for agent kind '{kind}'", time.time() - t0
    try:
        proc = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True,
                              timeout=timeout, stdin=subprocess.DEVNULL)
        combined = strip_ansi((proc.stderr or "") + ("\n" if proc.stderr and proc.stdout else "") + (proc.stdout or ""))
        tail = "\n".join(combined.strip().splitlines()[-25:])
        return proc.returncode, tail, time.time() - t0
    except subprocess.TimeoutExpired as e:
        out = ""
        for part in (e.stderr, e.stdout):
            if isinstance(part, bytes):
                out += part.decode("utf-8", "replace")
            elif part:
                out += part
        return 124, (strip_ansi(out).strip()[-1000:] or f"headless {kind} timed out after {timeout}s"), time.time() - t0
    except OSError as e:
        return 1, str(e), time.time() - t0
