"""Local loop client, live PTY terminal sessions and WebSocket framing for the Sloop app."""
from __future__ import annotations

import fcntl
import json
import os
import signal
import socket
import struct
import subprocess
import sys
import termios
from pathlib import Path

CTTY = ("import fcntl, os, sys, termios\n"  # make the pty the child's controlling terminal, then run the command
        "req = getattr(termios, 'TIOCSCTTY', 0x20007461 if sys.platform == 'darwin' else 0x540E)\n"
        "try:\n    fcntl.ioctl(0, req, 0)\nexcept OSError:\n"
        "    try:\n        os.close(os.open(os.ttyname(0), os.O_RDWR))\n    except OSError:\n        pass\n"
        "os.execvp(sys.argv[1], sys.argv[1:])")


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


def child_env() -> dict:
    env = dict(os.environ)
    env.pop("PYTHONHOME", None)
    env["PYTHONUNBUFFERED"] = "1"
    return env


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


