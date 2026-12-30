"""Shared helpers for background LLM jobs, stale-marker cleanup, live config reads, and read-only sandboxing."""
from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path

from . import config as cfg
from .util import load_json

SANDBOX_EXEC = "/usr/bin/sandbox-exec"


def pid_alive(pid: int) -> bool:
    """Return True if a local process with `pid` currently exists."""
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except PermissionError:
        # A sandbox may forbid probing a running worker. Keep its progress and avoid a duplicate resume.
        return True
    except OSError:
        return False


def active_busy_marker(path: Path, max_age_sec: float) -> dict:
    """Return busy metadata dict if `path` reflects an active job; delete stale/dead markers and return {}."""
    d = load_json(path, None)
    if not isinstance(d, dict):
        return {}
    age = time.time() - float(d.get("t") or 0)
    if age > max_age_sec or (d.get("pid") and not pid_alive(int(d["pid"]))):
        try:
            path.unlink()
        except OSError:
            pass
        return {}
    return d


def resumable_job_state(
    job_file: Path,
    *,
    max_age_sec: float,
    max_auto_resumes: int,
    is_busy,
    clear_fn,
    require_key: str = "",
) -> dict:
    """Return an interrupted job checkpoint ready for auto-resume, or {} if absent/expired/active."""
    d = load_json(job_file, None)
    if not isinstance(d, dict):
        return {}
    age = time.time() - float(d.get("updated_at") or d.get("started_at") or 0)
    missing_req = bool(require_key and not (d.get(require_key) or []))
    if missing_req or age > max_age_sec or int(d.get("auto_resumes") or 0) >= max_auto_resumes:
        clear_fn()
        return {}
    pid = int(d.get("pid") or 0)
    if (pid and pid_alive(pid)) or is_busy():
        return {}
    return d


def read_live_config_values(defaults: dict) -> dict:
    """Read live setting values from `herdr_loop_config.py` if present, falling back to `defaults`."""
    out = dict(defaults)
    cf = cfg.config_file()
    if cf.exists():
        try:
            ns: dict = {}
            exec(compile(cf.read_text(), str(cf), "exec"), ns)
            for key in defaults:
                if key in ns:
                    out[key] = ns[key]
        except Exception:
            pass
    return out


def resolve_cross_provider_reviewer(setting_key: str, writer_kind: str = "", *, reload: bool = True) -> tuple:
    """Resolve a reviewer model setting, preferring a DIFFERENT installed CLI kind than `writer_kind`
    unless explicitly pinned by the user. Returns (reviewer_or_None, configured_spec, effective_label)."""
    if reload:
        cfg.reload_if_changed()
    reviewer, configured, eff_lbl, models = cfg.resolve_model_setting(setting_key)
    explicit = cfg.is_model_setting_explicit(setting_key)
    need_other = (not configured) or (not explicit and writer_kind and reviewer and reviewer.get("kind") == writer_kind)
    if need_other:
        other = next((m for m in models if m["ok"] and (not writer_kind or m["kind"] != writer_kind)), None)
        if other:
            reviewer = dict(other, spec=other["name"], model_id="", cli_name=other["name"])
            eff_lbl = reviewer["name"]
        elif writer_kind:
            same = next((m for m in models if m["ok"] and m["kind"] == writer_kind), None)
            if same:
                reviewer = dict(same, spec=same["name"], model_id="", cli_name=same["name"])
                eff_lbl = reviewer["name"]
    return (reviewer if reviewer and reviewer.get("ok") else None), configured, eff_lbl


def extract_json_block(text: str) -> dict:
    """Extract the last valid JSON object from fenced markdown blocks or raw text."""
    for cand in [*reversed(re.findall(r"```(?:json)?\s*\n(.*?)\n\s*```", text or "", re.S)), text or ""]:
        try:
            d = json.loads(cand)
        except ValueError:
            continue
        if isinstance(d, dict):
            return d
    return {}


def sandbox_readonly_cmd(cmd: list, repo: Path, *, deny_network: bool = False) -> list:
    """Wrap `cmd` in macOS `sandbox-exec` denying writes under `repo` (and optionally all network access)."""
    if sys.platform != "darwin" or not os.path.exists(SANDBOX_EXEC):
        return cmd
    real = os.path.realpath(str(repo)).replace("\\", "\\\\").replace('"', '\\"')
    net = "(deny network*)" if deny_network else ""
    return [SANDBOX_EXEC, "-p", f'(version 1)(allow default){net}(deny file-write* (subpath "{real}"))'] + cmd
