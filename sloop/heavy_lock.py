#!/usr/bin/env python3
"""OS-managed execution queue/lock for heavy local compute runs during Swarm exploration.

Explorers code, run lightweight local checks, and submit/poll external cluster jobs (e.g., Unity/SLURM)
fully in parallel. Heavy local GPU/RAM runs wrap their command with this helper:

    python3 /path/to/sloop/heavy_lock.py --repo /path/to/project --slot t1-s1 --max 1 -- python train.py

Because locking uses POSIX `fcntl.flock`, the OS releases the slot immediately if a process crashes
or is killed — preventing stale lock deadlocks. Status metadata under `.herdr-loop/locks/status/`
lets Sloop's Command Center show which explorers are queued vs. holding a heavy local slot.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

LOCK_SUBDIR = Path(".herdr-loop") / "locks"
_SPECS_CACHE: dict = {}


def _detect_ram_gb() -> int:
    """Return total physical RAM in whole GB (0 if unavailable), stdlib-only."""
    sysname = platform.system()
    if sysname == "Darwin":
        try:
            out = subprocess.check_output(["sysctl", "-n", "hw.memsize"], text=True, timeout=2, stderr=subprocess.DEVNULL)
            val = int(out.strip())
            if val > 0:
                return max(1, int(round(val / (1024 ** 3))))
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    if Path("/proc/meminfo").exists():
        try:
            for line in Path("/proc/meminfo").read_text(encoding="utf-8", errors="ignore").splitlines():
                if line.startswith("MemTotal:"):
                    kb = int(re.findall(r"\d+", line)[0])
                    return max(1, int(round(kb / (1024 ** 2))))
        except (OSError, ValueError, IndexError):
            pass
    try:
        pages = os.sysconf("SC_PHYS_PAGES")
        psize = os.sysconf("SC_PAGE_SIZE")
        if pages > 0 and psize > 0:
            return max(1, int(round((pages * psize) / (1024 ** 3))))
    except (AttributeError, ValueError, OSError):
        pass
    return 0


def _detect_gpus() -> list:
    """Return list of (gpu_name, vram_gb) via `nvidia-smi` when present, else []."""
    if not shutil.which("nvidia-smi"):
        return []
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader,nounits"],
            text=True, timeout=2, stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    gpus = []
    for line in out.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if not parts or not parts[0]:
            continue
        vram = 0
        if len(parts) > 1:
            m = re.search(r"\d+", parts[1])
            if m:
                vram = max(1, int(round(int(m.group(0)) / 1024.0)))
        gpus.append((parts[0], vram))
    return gpus


def machine_specs_summary(refresh: bool = False) -> str:
    """Concise one-line summary of local CPU, RAM, and GPU specs so the Planner can size concurrent local jobs."""
    if not refresh and _SPECS_CACHE.get("summary"):
        return _SPECS_CACHE["summary"]
    sysname = platform.system()
    arch = platform.machine() or ""
    os_lbl = "macOS" if sysname == "Darwin" else (sysname or "Unknown OS")
    cores = os.cpu_count() or 0
    ram_gb = _detect_ram_gb()
    chip = ""
    if sysname == "Darwin":
        try:
            chip = subprocess.check_output(
                ["sysctl", "-n", "machdep.cpu.brand_string"], text=True, timeout=2, stderr=subprocess.DEVNULL,
            ).strip()
        except (OSError, subprocess.SubprocessError):
            chip = ""
    gpus = _detect_gpus()
    bits = []
    if chip:
        bits.append(f"{chip} ({os_lbl} {arch}".strip() + ")")
    else:
        bits.append(f"{os_lbl} {arch}".strip())
    if cores:
        bits.append(f"{cores} CPU cores")
    if ram_gb:
        if sysname == "Darwin" and arch.lower() in ("arm64", "aarch64"):
            bits.append(f"{ram_gb} GB unified RAM (shared CPU + GPU)")
        else:
            bits.append(f"{ram_gb} GB RAM")
    if gpus:
        counts: dict = {}
        for gname, gvram in gpus:
            key = (gname, gvram)
            counts[key] = counts.get(key, 0) + 1
        g_parts = [
            f"{cnt}× {gname}" + (f" ({gvram} GB VRAM{' each' if cnt > 1 else ''})" if gvram else "")
            for (gname, gvram), cnt in counts.items()
        ]
        bits.append("GPU: " + ", ".join(g_parts))
    elif not (sysname == "Darwin" and arch.lower() in ("arm64", "aarch64")):
        bits.append("no local NVIDIA GPU detected")
    summary = ", ".join(b for b in bits if b)
    _SPECS_CACHE["summary"] = summary
    return summary


def _safe_id(raw: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", str(raw or "worker")).strip("_")[:64] or "worker"


def _pid_alive(pid: int) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        return True
    except OSError:
        return False


def _status_dir(repo: Path) -> Path:
    return Path(repo) / LOCK_SUBDIR / "status"


def _write_status(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    try:
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass


def read_heavy_lock_state(repo: Path) -> dict:
    """Inspect active heavy-local lock holders and waiters (auto-pruning dead PIDs).
    Returns {"running": [...], "waiting": [...], "by_holder": {holder: "running"|"waiting"}}."""
    sdir = _status_dir(repo)
    running, waiting, by_holder = [], [], {}
    if not sdir.is_dir():
        return {"running": running, "waiting": waiting, "by_holder": by_holder}
    for fp in sorted(sdir.glob("*.json")):
        try:
            data = json.loads(fp.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        pid = int(data.get("pid") or 0)
        if not _pid_alive(pid):
            try:
                fp.unlink(missing_ok=True)
            except OSError:
                pass
            continue
        holder = str(data.get("holder") or fp.stem)
        state = str(data.get("state") or "")
        entry = {
            "holder": holder,
            "state": state,
            "slot": data.get("slot"),
            "pid": pid,
            "cmd": str(data.get("cmd") or "")[:160],
            "since": float(data.get("since") or 0.0),
        }
        if state == "running":
            running.append(entry)
            by_holder[holder] = "running"
        elif state == "waiting":
            waiting.append(entry)
            by_holder.setdefault(holder, "waiting")
    return {"running": running, "waiting": waiting, "by_holder": by_holder}


@contextmanager
def acquire_heavy_slot(
    repo: Path,
    holder: str,
    max_slots: int = 1,
    cmd_desc: str = "",
    poll_sec: float = 0.25,
) -> Iterator[int]:
    """Acquire one of `max_slots` OS-enforced heavy local compute slots (yields slot index, or -1 if unlimited)."""
    max_slots = int(max_slots or 0)
    if max_slots <= 0:
        yield -1
        return
    repo = Path(repo)
    ldir = repo / LOCK_SUBDIR
    ldir.mkdir(parents=True, exist_ok=True)
    safe = _safe_id(holder)
    pid = os.getpid()
    st_file = _status_dir(repo) / f"{safe}-{pid}.json"
    _write_status(st_file, {
        "holder": holder, "state": "waiting", "slot": None, "pid": pid,
        "cmd": cmd_desc[:160], "since": time.time(),
    })
    fh = None
    slot_idx = -1
    try:
        if max_slots == 1:
            lf = ldir / "local-heavy-0.lock"
            fh = open(lf, "a+", encoding="utf-8")
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            slot_idx = 0
        else:
            while fh is None:
                for i in range(max_slots):
                    lf = ldir / f"local-heavy-{i}.lock"
                    cand = open(lf, "a+", encoding="utf-8")
                    try:
                        fcntl.flock(cand.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        fh = cand
                        slot_idx = i
                        break
                    except BlockingIOError:
                        cand.close()
                if fh is None:
                    time.sleep(poll_sec)
        _write_status(st_file, {
            "holder": holder, "state": "running", "slot": slot_idx, "pid": pid,
            "cmd": cmd_desc[:160], "since": time.time(),
        })
        yield slot_idx
    finally:
        try:
            st_file.unlink(missing_ok=True)
        except OSError:
            pass
        if fh is not None:
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                fh.close()
            except OSError:
                pass


def heavy_lock_command(repo: Path, holder: str, max_slots: int = 1) -> str:
    """Exact shell prefix an explorer can prepend to a heavy local command."""
    script = Path(__file__).resolve()
    return (
        f"python3 {shlex.quote(str(script))} "
        f"--repo {shlex.quote(str(Path(repo).resolve()))} "
        f"--slot {shlex.quote(str(holder))} "
        f"--max {max(1, int(max_slots or 1))} --"
    )


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Queue heavy local compute runs across swarm explorers.")
    ap.add_argument("--repo", required=True, help="Repository root containing .herdr-loop/")
    ap.add_argument("--slot", default="explorer", help="Holder label (e.g. t1-s1)")
    ap.add_argument("--max", dest="max_slots", type=int, default=1, help="Max concurrent heavy local runs (0=unlimited)")
    ap.add_argument("cmd", nargs=argparse.REMAINDER, help="Command to execute after --")
    args = ap.parse_args(argv)
    cmd = list(args.cmd)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        ap.error("Provide a command to run after `--`")
    desc = " ".join(cmd)[:160]
    with acquire_heavy_slot(Path(args.repo), args.slot, max_slots=args.max_slots, cmd_desc=desc):
        p = subprocess.run(cmd)
        return int(p.returncode)


if __name__ == "__main__":
    sys.exit(main())
