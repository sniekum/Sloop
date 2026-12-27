"""Git operations, worktree/clone management for teams, and batched commit metadata."""
from __future__ import annotations

import fnmatch
import os
import re
import subprocess
import threading
from pathlib import Path

from . import config as cfg, guards

_COMMIT_CACHE: dict = {}
_COMMIT_LOCK = threading.Lock()


def git(cwd: Path, *args: str) -> str:
    p = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)
    if p.returncode:
        raise RuntimeError(p.stderr.strip() or p.stdout.strip() or f"git {' '.join(args)} failed")
    return p.stdout.strip()


def git_ok(cwd: Path, *args: str) -> bool:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True).returncode == 0


def git_head(cwd: Path):
    try:
        return git(cwd, "rev-parse", "HEAD")
    except (RuntimeError, FileNotFoundError, NotADirectoryError):
        return None


def is_git(cwd: Path) -> bool:
    try:
        return git_ok(cwd, "rev-parse", "--git-dir")
    except (FileNotFoundError, NotADirectoryError):
        return False


def is_worktree(wd: Path) -> bool:
    """True when `wd` is a git worktree checkout (its `.git` is a file pointing to the shared `.git/worktrees/...`)."""
    g = wd / ".git"
    return g.is_file()


def dirty(cwd: Path, untracked: bool = True) -> bool:
    """Uncommitted changes outside the loop's folder. Untracked files count unless untracked=False (a merge leaves
    them alone, and git refuses one that would overwrite them; a rollback's reset would not)."""
    try:
        out = git(cwd, "status", "--porcelain", *(() if untracked else ("--untracked-files=no",)))
    except RuntimeError:
        return False
    return any(cfg.LOOP not in line for line in out.splitlines())


def add_git_exclude(cwd: Path, entries) -> None:
    try:
        rp = git(cwd, "rev-parse", "--git-path", "info/exclude")
    except RuntimeError:
        return
    excl = Path(rp) if Path(rp).is_absolute() else cwd / rp
    excl.parent.mkdir(parents=True, exist_ok=True)
    have = excl.read_text().splitlines() if excl.exists() else []
    new = [e for e in entries if e not in have]
    if new:
        with excl.open("a") as f:
            f.write("\n" + "\n".join(new) + "\n")


def commit_paths(repo: Path, paths: list, msg: str) -> None:
    """Commit these paths alone (new, changed or deleted), whatever else is staged or changed."""
    tracked = set(git(repo, "ls-files", "--", *paths).split("\n"))
    paths = [p for p in paths if (repo / p).exists() or p in tracked]
    if paths:
        git(repo, "add", "-A", "--", *paths)
        git(repo, "commit", "-q", "-m", msg, "--", *paths)


def find_repo(arg) -> Path:
    base = Path(arg).expanduser().resolve() if arg else Path.cwd()
    try:
        return Path(git(base, "rev-parse", "--show-toplevel")).resolve()
    except (RuntimeError, FileNotFoundError, NotADirectoryError):
        return base


def discover_goal_files(repo: Path) -> list:
    found = []
    for d in (repo, repo / "docs"):
        if d.is_dir():
            for f in sorted(d.iterdir()):
                if (f.is_file() and f.suffix.lower() in (".md", ".txt", ".rst", "")
                        and f.name.upper().startswith(cfg.GOAL_FILE_PREFIXES)):
                    found.append(str(f.relative_to(repo)))
    return found


def shared_entries(repo: Path, patterns=None) -> list:
    """Resolve `SHARE_INTO_TEAMS` (literal names or glob patterns like `.venv*`, `models`) to untracked top-level
    entries in `repo`."""
    pats = list(cfg.SHARE_INTO_TEAMS if patterns is None else patterns)
    if not pats or not repo.is_dir():
        return []
    out, seen = [], set()
    try:
        children = sorted(repo.iterdir(), key=lambda x: x.name)
    except OSError:
        return []
    rules = guards.load(repo)
    for child in children:
        name = child.name
        if name in (".git", cfg.LOOP) or name in seen:
            continue
        if not any(fnmatch.fnmatchcase(name, pat) for pat in pats):
            continue
        if not guards.share_allowed(repo, child, rules):
            continue
        if is_git(repo) and git_ok(repo, "ls-files", "--error-unmatch", name):
            continue
        seen.add(name)
        out.append(name)
    return out


def link_shared(repo: Path, wd: Path, patterns=None) -> list:
    """Symlink untracked shared folders/files (datasets, venvs, models) into `wd`."""
    linked = []
    for name in shared_entries(repo, patterns):
        src, dst = repo / name, wd / name
        if src.exists() and not dst.exists() and not dst.is_symlink():
            try:
                os.symlink(src, dst)
                linked.append(name)
            except OSError:
                continue
    return linked


def setup_team_checkout(repo: Path, wd: Path, base_branch: str, team_branch: str, patterns=None) -> tuple:
    """Create a team checkout at `wd` (preferring `git worktree`, falling back to `git clone` if needed).
    Returns (mode: 'worktree'|'clone', linked_entries: list)."""
    rules = guards.load(repo)
    if rules.get("sealed_paths"):
        guards.check(repo, repo, rules)
        guards.check_branch(repo, base_branch, rules)
    wd.parent.mkdir(parents=True, exist_ok=True)
    mode = "worktree"
    try:
        # Remove any stale worktree metadata pointing at `wd` before recreating
        subprocess.run(["git", "worktree", "prune"], cwd=repo, capture_output=True)
        git(repo, "worktree", "add", "--quiet", "-B", team_branch, str(wd), base_branch)
    except RuntimeError:
        mode = "clone"
        git(repo, "clone", "--quiet", str(repo), str(wd))
        git(wd, "checkout", "--quiet", "-B", team_branch, f"origin/{base_branch}")
        for key in ("user.name", "user.email"):
            try:
                git(wd, "config", key, git(repo, "config", key))
            except RuntimeError:
                pass
    linked = link_shared(repo, wd, patterns)
    add_git_exclude(wd, [f"{cfg.LOOP}/"] + linked)
    return mode, linked


def fetch_team_branch(repo: Path, wd: Path, team_branch: str) -> None:
    """Ensure `team_branch` in `repo` points to `wd`'s HEAD (no-op for worktrees on that branch, fetch for clones)."""
    if is_worktree(wd):
        # Worktrees share refs with `repo`; ensure branch ref tracks HEAD even if detached
        head = git_head(wd)
        if head:
            cur = ""
            try:
                cur = git(wd, "rev-parse", "--abbrev-ref", "HEAD")
            except RuntimeError:
                pass
            if cur != team_branch:
                git(repo, "branch", "-f", team_branch, head)
        return
    git(repo, "fetch", "--quiet", str(wd), f"+HEAD:refs/heads/{team_branch}")


def sync_team_checkout(repo: Path, wd: Path, base_branch: str) -> str:
    """Fast-forward a parked team checkout (worktree or clone) to `base_branch`. Returns error note or ''."""
    try:
        if dirty(wd):
            return "uncommitted changes"
        if is_worktree(wd):
            git(wd, "merge", "--ff-only", "--quiet", base_branch)
        else:
            git(wd, "fetch", "--quiet", "origin", base_branch)
            git(wd, "merge", "--ff-only", "--quiet", "FETCH_HEAD")
    except RuntimeError as e:
        return str(e)[:120]
    return ""


def batch_commit_subjects(repo: Path, shas: list) -> dict:
    """Resolve commit subjects for many SHAs in one batched git call, cached by (repo, shas)."""
    uniq = sorted({str(s).strip() for s in shas if s and re.fullmatch(r"[0-9a-fA-F]{7,40}", str(s).strip())})[:200]
    if not uniq or not is_git(repo):
        return {}
    head = git_head(repo) or ""
    cache_key = (str(repo.resolve()), head, tuple(uniq))
    with _COMMIT_LOCK:
        hit = _COMMIT_CACHE.get(cache_key)
        if hit is not None:
            return dict(hit)
    out = {s: None for s in uniq}
    # Use git cat-file / git log --no-walk in one batch; if any sha is invalid, fall back per valid sha
    p = subprocess.run(
        ["git", "log", "--no-walk=unsorted", "--format=%H%x00%s", *uniq],
        cwd=repo, capture_output=True, text=True,
    )
    if p.returncode == 0:
        by_full = {}
        for line in p.stdout.splitlines():
            if "\x00" in line:
                full, subj = line.split("\x00", 1)
                by_full[full] = subj
        for s in uniq:
            low = s.lower()
            if low in by_full:
                out[s] = by_full[low]
            else:
                match = next((subj for full, subj in by_full.items() if full.startswith(low)), None)
                out[s] = match
    else:
        # One invalid SHA causes `git log` to exit non-zero; resolve valid ones with one batch-check
        bc = subprocess.run(
            ["git", "cat-file", "--batch-check=%(objecttype) %(objectname)"],
            cwd=repo, input="\n".join(uniq) + "\n", capture_output=True, text=True,
        )
        valid = []
        if bc.returncode == 0:
            for orig, line in zip(uniq, bc.stdout.splitlines()):
                if line.startswith("commit "):
                    valid.append((orig, line.split()[1]))
        if valid:
            p2 = subprocess.run(
                ["git", "log", "--no-walk=unsorted", "--format=%H%x00%s", *[full for _, full in valid]],
                cwd=repo, capture_output=True, text=True,
            )
            if p2.returncode == 0:
                by_full = dict(line.split("\x00", 1) for line in p2.stdout.splitlines() if "\x00" in line)
                for orig, full in valid:
                    out[orig] = by_full.get(full)
    with _COMMIT_LOCK:
        if len(_COMMIT_CACHE) > 64:
            _COMMIT_CACHE.clear()
        _COMMIT_CACHE[cache_key] = dict(out)
    return out


def commit_diff(repo: Path, ref: str, max_chars: int = 40_000) -> dict:
    """Read-only commit summary and diff for the Explorer preview modal."""
    ref = str(ref or "").strip()
    if not re.fullmatch(r"[0-9a-fA-F]{6,40}", ref):
        raise ValueError("not a commit hash")
    if not is_git(repo) or not git_ok(repo, "cat-file", "-e", ref + "^{commit}"):
        raise FileNotFoundError(ref)
    meta = git(repo, "show", "-s", "--format=%H%n%h%n%an%n%ad%n%s", "--date=short", ref).splitlines()
    stat = git(repo, "show", "--stat", "--format=", ref)
    patch = git(repo, "show", "--format=", "--patch", "--no-color", ref)
    truncated = len(patch) > max_chars
    return {
        "kind": "commit",
        "sha": meta[0] if len(meta) > 0 else ref,
        "short": meta[1] if len(meta) > 1 else ref[:7],
        "author": meta[2] if len(meta) > 2 else "",
        "date": meta[3] if len(meta) > 3 else "",
        "subject": meta[4] if len(meta) > 4 else "",
        "stat": stat,
        "patch": patch[:max_chars],
        "truncated": truncated,
    }


def commit_summaries(repo: Path, refs) -> dict:
    """commit_diff without the diff, for many commits in two git calls: {ref: summary} for the refs that are commits."""
    refs = sorted({str(r).strip() for r in refs if re.fullmatch(r"[0-9a-fA-F]{6,40}", str(r).strip())})
    if not refs or not is_git(repo):
        return {}
    p = subprocess.run(["git", "cat-file", "--batch-check=%(objectname)"], cwd=repo, capture_output=True, text=True,
                       input="".join(r + "^{commit}\n" for r in refs))
    full = {r: x for r, x in zip(refs, p.stdout.splitlines()) if re.fullmatch(r"[0-9a-f]{40}", x)} if not p.returncode else {}
    if not full:
        return {}
    p = subprocess.run(["git", "log", "--no-walk=unsorted", "--stdin", "--stat", "-m", "--first-parent", "--date=short",
                        "--format=%x1e%H%n%h%n%an%n%ad%n%s"], cwd=repo, capture_output=True, text=True,
                       input="".join(x + "\n" for x in sorted(set(full.values()))))
    by_sha = {}
    for chunk in p.stdout.split("\x1e")[1:] if not p.returncode else []:
        lines = chunk.split("\n")
        if len(lines) >= 5:
            by_sha[lines[0]] = {"kind": "commit", "sha": lines[0], "short": lines[1], "author": lines[2], "date": lines[3],
                                "subject": lines[4], "stat": "\n".join(lines[5:]).strip(), "patch": "", "truncated": False}
    return {r: dict(by_sha[x]) for r, x in full.items() if x in by_sha}
