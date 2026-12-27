"""Opt-in accidental-change checks. These are not filesystem access controls."""
from __future__ import annotations

import json
from pathlib import Path

from . import config as cfg


def load(repo):
    path = repo / cfg.LOOP / "guards.json"
    try:
        rules = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"Cannot read {path}: {exc}") from exc
    if not isinstance(rules, dict) or rules.keys() - {"frozen_paths", "sealed_paths"}:
        raise RuntimeError(f"Expected frozen_paths or sealed_paths in {path}")
    for name, entries in rules.items():
        if not isinstance(entries, list):
            raise RuntimeError(f"{name} must be a list of project-relative paths in {path}")
        for item in entries:
            if (not isinstance(item, str) or not item.strip() or Path(item).is_absolute()
                    or any(s in item for s in ("\x00", "\n", "\r"))
                    or not Path(item).parts or any(p in ("..", ".git") for p in Path(item).parts)):
                raise RuntimeError(f"Invalid {name} entry in {path}: {item!r}")
        rules[name] = [str(Path(x)) for x in entries]
    return rules


def _validate_entries(name: str, entries) -> list:
    if isinstance(entries, str):
        entries = [x.strip() for x in entries.replace("\n", ",").split(",") if x.strip()]
    if not isinstance(entries, list):
        raise ValueError(f"{name} must be a list of project-relative paths")
    out = []
    for item in entries:
        if not isinstance(item, str):
            raise ValueError(f"Invalid {name} entry: {item!r}")
        s = item.strip()
        if not s:
            continue
        p = Path(s)
        if p.is_absolute() or any(ch in s for ch in ("\x00", "\n", "\r")) or not p.parts or any(part in ("..", ".git") for part in p.parts):
            raise ValueError(f"Invalid {name} path (must be project-relative without '..' or '.git'): {s!r}")
        norm = str(p)
        if norm not in out:
            out.append(norm)
    return out


def view(repo: Path, isolate_lead=None) -> dict:
    """Safe read-only view of guards.json for Project Settings, including lead-isolation warning."""
    iso = cfg.ISOLATE_LEAD_TEAM if isolate_lead is None else bool(isolate_lead)
    try:
        rules = load(repo)
        err = ""
    except RuntimeError as exc:
        rules, err = {}, str(exc)
    frozen = list(rules.get("frozen_paths") or [])
    sealed = list(rules.get("sealed_paths") or [])
    warning = (
        "Sealed paths are configured while 'Isolate Team 1 in worktree' (ISOLATE_LEAD_TEAM) is off. "
        "Team 1 runs in the main checkout where sealed files remain on disk; enable Team 1 isolation for new runs."
        if sealed and not iso else ""
    )
    return {"repo": str(repo), "frozen_paths": frozen, "sealed_paths": sealed, "warning": warning, "error": err}


def save(repo: Path, frozen_paths=None, sealed_paths=None) -> dict:
    """Validate and save `.herdr-loop/guards.json` for `repo`."""
    frozen = _validate_entries("frozen_paths", [] if frozen_paths is None else frozen_paths)
    sealed = _validate_entries("sealed_paths", [] if sealed_paths is None else sealed_paths)
    path = Path(repo) / cfg.LOOP / "guards.json"
    if not frozen and not sealed:
        if path.exists():
            path.unlink()
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = {}
        if frozen:
            payload["frozen_paths"] = frozen
        if sealed:
            payload["sealed_paths"] = sealed
        path.write_text(json.dumps(payload, indent=2) + "\n")
    return view(Path(repo))


def notice(rules):
    lines = []
    if rules.get("frozen_paths"):
        lines.append("Frozen paths. Do not change " + ", ".join(rules["frozen_paths"]) + ".")
    if rules.get("sealed_paths"):
        lines.append("Sealed paths. Never inspect, copy or modify " + ", ".join(rules["sealed_paths"]) + ".")
    return lines


def share_allowed(repo, child, rules):
    # Skip the whole shared parent, including an alias pointing into a sealed subtree.
    for entry in rules.get("sealed_paths", []):
        sealed = repo / entry
        if child == sealed or child in sealed.parents:
            return False
        a, b = child.resolve(), sealed.resolve()
        if a == b or a in b.parents or b in a.parents:
            return False
    return True


def check_branch(wd, ref, rules, merging=False):
    """Reject a protected tree before checking it out or merging a team or swarm branch."""
    from .gitops import git

    sealed = rules.get("sealed_paths", [])
    if sealed and git(wd, "--literal-pathspecs", "ls-tree", "-r", "--name-only", ref, "--", *sealed):
        raise RuntimeError(f"Cannot use {ref} because it contains a tracked sealed path.")
    frozen = rules.get("frozen_paths", [])
    if merging and frozen and git(wd, "--literal-pathspecs", "diff", "--name-only", f"HEAD...{ref}", "--", *frozen):
        raise RuntimeError(f"Cannot merge {ref} because it changes a frozen path.")


def check(repo, wd, rules, base=None):
    """Check before dispatch, after the coder, and before accepting a team branch."""
    if not rules:
        return
    from .gitops import git, git_head

    if rules != load(repo):
        raise RuntimeError("guards.json changed during a step. Restore the original rules before resuming.")
    sealed = rules.get("sealed_paths", [])
    if sealed and git_head(wd) and git(wd, "--literal-pathspecs", "ls-files", "--", *sealed):
        raise RuntimeError("A sealed path is tracked in Git. Keep sealed data out of the checkout before resuming.")
    if wd != repo:
        for name in sealed:
            if (wd / name).exists() or (wd / name).is_symlink():
                raise RuntimeError(f"Sealed path {name} is present in {wd}. Isolate it before resuming.")
    for name in rules.get("frozen_paths", []):
        if not git(wd, "--literal-pathspecs", "ls-files", "--", name):
            raise RuntimeError(f"Frozen path {name} must exist and be tracked in Git.")
        dirty = git(wd, "--literal-pathspecs", "status", "--porcelain", "--untracked-files=all", "--", name)
        if dirty or (base and git(wd, "--literal-pathspecs", "diff", "--name-only", base, "HEAD", "--", name)):
            raise RuntimeError(f"Frozen path {name} changed in {wd}. Inspect and restore it before resuming.")
