"""Identity, ownership and file accounting for research team checkouts.

Inspection is read-only. An incomplete scan never authorizes deletion or a new assignment.
"""
from __future__ import annotations

import fcntl
import fnmatch
import hashlib
import json
import os
import re
import stat
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path

from . import config as cfg
from .gitops import is_worktree
from .util import Paths, load_json

LOCK = ".checkouts.lock"
RECORDS = ("steps", "checkpoints", "inbox", "DIRECTIVE.md", *cfg.SHARED_FILES)
_TEAM_REPORT = re.compile(
    r"(?:steps/\d+|checkpoints/c\d+)/(?:coder|review-bugs|review-science)(?:\.task)?\.md"
    r"|inbox/m\d+\.(?:task\.md|reply\.md|actions\.json)"
    r"|archive/[\w.-]+\.tar\.gz")
_ERRORS = (OSError, ValueError, RuntimeError, subprocess.SubprocessError)


@contextmanager
def checkout_lock(repo: Path):
    """Short project-wide barrier shared by the app and controller, including across run rotation."""
    path = Paths(repo).root / LOCK
    if path.is_symlink() or path.parent.is_symlink():
        raise RuntimeError("Unexpected link in checkout lock path")
    with path.open("a") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield handle


def checkout_path(repo, tid):
    wd = Paths(repo).root / "teams" / tid
    if not re.fullmatch(r"t[1-9]\d*", tid) or any(
            x.is_symlink() for x in (wd.parent.parent, wd.parent, wd, wd / ".git", wd / cfg.LOOP)):
        raise RuntimeError("Unexpected team folder or symbolic link")
    return wd


def _git(path, deadline, *args):
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError("Checkout inspection timed out")
    p = subprocess.run(["git", "--no-optional-locks", *args], cwd=path, capture_output=True, timeout=left)
    if p.returncode:
        raise RuntimeError(os.fsdecode(p.stderr).strip()[:160] or "Git could not verify this checkout")
    return os.fsdecode(p.stdout).rstrip("\n")


def _integrated(repo, head, base, deadline):
    if not base or base == "HEAD":
        raise RuntimeError("Unknown integration branch")
    try:
        _git(repo, deadline, "merge-base", "--is-ancestor", head, "refs/heads/" + base)
    except RuntimeError as exc:
        raise RuntimeError(f"Cannot verify that {head[:12]} was merged into {base}") from exc


def identity(repo, tid, st, deadline, *, create=False):
    """Only the expected slot and registered branch may be resumed. Never adopt a foreign directory."""
    t = st["teams"][tid]
    wd = checkout_path(repo, tid)
    branch = f"loop/{st.get('run_id')}-{tid}"
    if (not st.get("run_id") or branch != t.get("branch") or
            t.get("workdir") != str(wd.relative_to(repo))):
        raise RuntimeError("Team folder or branch does not match this run")
    if create and not wd.exists():
        if any(t.get(k) for k in ("wait", "wait_result", "step", "swarm", "collection_issue")):
            raise RuntimeError("The working copy for an unfinished assignment is missing")
        # worktree add -B resets an existing branch, even if the old folder disappeared.
        old = _git(repo, deadline, "for-each-ref", "--format=%(objectname)", "refs/heads/" + branch)
        if old:
            _integrated(repo, old, st.get("branch"), deadline)
        return False
    if not (wd / ".git").exists() or Path(_git(wd, deadline, "rev-parse", "--show-toplevel")).resolve() != wd.resolve():
        raise RuntimeError("Folder is not a registered team checkout")
    ref = _git(wd, deadline, "symbolic-ref", "--short", "HEAD")
    if ref != branch:
        raise RuntimeError(f"Folder belongs to {ref}, expected {branch}")
    if is_worktree(wd):
        def common(d):
            return (d / _git(d, deadline, "rev-parse", "--git-common-dir")).resolve()
        if common(repo) != common(wd):
            raise RuntimeError("Worktree belongs to a different project")
    elif (wd / _git(wd, deadline, "remote", "get-url", "origin")).resolve() != repo.resolve():
        raise RuntimeError("Clone belongs to a different project")
    return True


def _tracked(repo, wd, base, deadline):
    head = _git(wd, deadline, "rev-parse", "--verify", "HEAD")
    _integrated(repo, head, base, deadline)
    changes = _git(wd, deadline, "status", "--porcelain", "-uno", "--ignore-submodules=none")
    if changes:
        raise RuntimeError("Uncommitted changes in " + changes.splitlines()[0][3:130])
    if not is_worktree(wd):
        # A clone can contain private branches and stashes absent from the main repository.
        refs = _git(wd, deadline, "for-each-ref", "--format=%(objectname)", "refs/heads", "refs/stash", "refs/tags")
        for sha in set(refs.splitlines()) - {head}:
            _git(repo, deadline, "cat-file", "-e", sha)
    tracked = set()
    for entry in _git(wd, deadline, "ls-files", "-v", "--stage", "-z").split("\0"):
        if entry:
            meta, name = entry.split("\t", 1)
            if not meta.startswith(("H 100", "H 120")) or name.startswith(cfg.LOOP + "/"):
                raise RuntimeError(f"Cannot verify tracked file {name}")
            tracked.add(name)
    return head, tracked


def _registry_copied(repo, src):
    """Every local observation needs an identical copy. Never equate rows by ID alone."""
    def rows(file):
        with file.open("rb") as f:
            for line in f:
                if not line.strip():
                    continue
                row = json.loads(line)
                if not isinstance(row, dict) or not row.get("id"):
                    raise ValueError(f"Invalid result in {file.name}")
                yield json.dumps(row, sort_keys=True, allow_nan=False)
    if src.stat().st_size:
        missing = set(rows(src))
        if missing:
            missing.difference_update(rows(Paths(repo).results))
        if missing:
            raise RuntimeError(f"{len(missing)} row(s) in {src.name} have no verified central copy")


def _disposable(repo, wd, path, mode):
    name = path.name
    if stat.S_ISLNK(mode):
        return (len(path.parts) == 1 and any(fnmatch.fnmatchcase(name, pat) for pat in cfg.SHARE_INTO_TEAMS)
                and os.readlink(wd / path) == str(repo / name))
    if name == ".DS_Store" or (path.parent.name == "__pycache__" and path.suffix == ".pyc"):
        return True
    if ".pytest_cache" in path.parts:
        rel = "/".join(path.parts[path.parts.index(".pytest_cache") + 1:])
        return rel in (".gitignore", "CACHEDIR.TAG", "README.md", "v/cache/lastfailed", "v/cache/nodeids",
                       "v/cache/stepwise")
    return False


def _inventory(repo, wd, tracked, deadline):
    """Walk once with a wall-time and entry budget, including ignored files. Never descend into links."""
    stack, signature, blockers, extra, size = [wd], [], [], 0, 0
    while stack:
        with os.scandir(stack.pop()) as entries:
            for entry in entries:
                if len(signature) >= 50000 or time.monotonic() >= deadline:
                    raise TimeoutError(f"Scan limit reached at {Path(entry.path).relative_to(wd)}")
                path = Path(entry.path)
                rel = path.relative_to(wd)
                if str(rel) == ".git":
                    continue
                s = entry.stat(follow_symlinks=False)
                signature.append((str(rel), s.st_dev, s.st_ino, s.st_size, s.st_ctime_ns, s.st_mtime_ns))
                if stat.S_ISDIR(s.st_mode):
                    if entry.name == ".git" or os.path.ismount(path):
                        raise RuntimeError(f"Nested repository or mount at {rel}")
                    stack.append(path)
                    continue
                if not stat.S_ISREG(s.st_mode) and not stat.S_ISLNK(s.st_mode):
                    raise RuntimeError(f"Special file at {rel}")
                size += s.st_size
                if str(rel) in tracked:
                    continue
                if str(rel) == cfg.RESULTS_FILE:
                    if stat.S_ISLNK(s.st_mode):
                        raise RuntimeError("Registry is a link")
                    _registry_copied(repo, path)
                    continue
                if rel.parts[0] == cfg.LOOP and len(rel.parts) > 1 and rel.parts[1] in (*RECORDS, "archive"):
                    if stat.S_ISLNK(s.st_mode):
                        raise RuntimeError(f"Link in team records at {rel}")
                    record = rel.relative_to(cfg.LOOP).as_posix()
                    if record not in (*cfg.SHARED_FILES, "DIRECTIVE.md") and not _TEAM_REPORT.fullmatch(record):
                        raise RuntimeError(f"Unexpected file in team records at {rel}")
                    continue
                if _disposable(repo, wd, rel, s.st_mode):
                    continue
                blockers.append(str(rel))
                extra += s.st_size
    if time.monotonic() >= deadline:
        raise TimeoutError("Checkout inspection timed out")
    return sorted(signature), sorted(blockers), extra, size


def protected(st, tid):
    t = st.get("teams", {}).get(tid, {})
    return (st.get("checkpoint") or st.get("research_sessions") or
            tid in (st.get("teams", {}).get(cfg.LEAD, {}).get("integrate") or []) or
            any(job.get("team") == tid for job in st.get("detached_jobs", [])) or
            any(t.get(key) for key in ("active", "step", "wait", "wait_result", "wait_review_wake", "swarm",
                                       "integrate", "pending_collection", "collection_issue", "error")))


def inspect(repo, tid, st, deadline=None):
    """Check an inactive slot for new work or cleanup. Callers separately recheck live ownership."""
    deadline = deadline or (time.monotonic() + 3)
    item = dict(team=tid, path=f"{cfg.LOOP}/teams/{tid}", clean_safe=False, bytes=0, untracked_bytes=0,
                reason="", signature="", can_discard=False)
    try:
        if not (st.get("teams") or {}).get(tid):
            raise RuntimeError("No matching owner in the current run")
        wd = checkout_path(repo, tid)
        identity(repo, tid, st, deadline)
        head, tracked = _tracked(repo, wd, st.get("branch"), deadline)
        files, blockers, n, size = _inventory(repo, wd, tracked, deadline)
        identity_key = (st["run_id"], st["branch"], head, wd.stat().st_ino, files)
        sig = hashlib.sha256(repr(identity_key).encode()).hexdigest()
        reason = "Files unique to this folder include " + ", ".join(blockers[:4]) if blockers else ""
        item.update(clean_safe=not blockers, reason=reason, bytes=size, untracked_bytes=n,
                    can_discard=bool(blockers), signature=sig)
    except _ERRORS as exc:
        item["reason"] = str(exc)[:260]
    return item


def retired(repo, tid, active=(), pending=(), base=None, deadline=None):
    st = load_json(Paths(repo).state, {})
    if tid in active or st.get("teams", {}).get(tid, {}).get("active"):
        return None
    if tid in pending or protected(st, tid) or (base and base != st.get("branch")):
        return dict(team=tid, path=f"{cfg.LOOP}/teams/{tid}", clean_safe=False, reason="Reserved for unfinished work",
                    bytes=0, untracked_bytes=0, signature="", can_discard=False)
    return inspect(repo, tid, st, deadline)
