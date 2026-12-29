"""Disk space monitoring, adaptive spike detection, automatic Sloop hygiene, and safe cleanup actions."""
from __future__ import annotations

import filecmp
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import threading
import time
from pathlib import Path

from . import config as cfg
from .gitops import dirty, git, git_head, git_ok, is_git, is_worktree
from .util import Paths, load_json, loop_key, rel, save_json, state_dir

_SCAN_LOCK = threading.Lock()
_SCAN_CACHE: dict = {}  # resolved repo path -> {"t": float, "data": dict}
_CACHE_TTL_SEC = 120.0
_CLEAN_UNTRACKED_LIMIT = 50 * 1024 * 1024  # 50 MB: auto-clean retired worktree only if untracked outputs <= this
_GB = 1024 ** 3
_MB = 1024 ** 2


def fmt_bytes(n: int) -> str:
    n = max(0, int(n or 0))
    if n >= _GB:
        return f"{n / _GB:.1f} GB"
    if n >= _MB:
        return f"{n / _MB:.1f} MB"
    if n >= 1024:
        return f"{round(n / 1024)} KB"
    return f"{n} B"


def rotate_file_if_large(path: Path, max_bytes: int = 2_000_000) -> None:
    """Rotate a single append-only log file to `<name>.1` when it exceeds `max_bytes`."""
    try:
        if path.exists() and path.stat().st_size > max_bytes:
            backup = path.with_name(path.name + ".1")
            path.replace(backup)
    except OSError:
        pass


def storage_config_file(repo: Path) -> Path:
    return Paths(repo).root / "storage-config.json"


def storage_cache_file(repo: Path) -> Path:
    return Paths(repo).root / "storage.json"


def load_storage_config(repo: Path) -> dict:
    d = load_json(storage_config_file(repo), {})
    if not isinstance(d, dict):
        d = {}
    try:
        budget = max(0.0, float(d.get("disk_budget_gb") or 0))
    except (TypeError, ValueError):
        budget = 0.0
    return {"disk_budget_gb": budget}


def set_project_budget(repo: Path, budget_gb: float) -> dict:
    try:
        val = round(max(0.0, float(budget_gb or 0)), 2)
    except (TypeError, ValueError):
        raise ValueError("budget must be a non-negative number of GB")
    if val > 100_000:
        raise ValueError("budget is unreasonably large")
    Paths(repo).root.mkdir(parents=True, exist_ok=True)
    save_json(storage_config_file(repo), {"disk_budget_gb": val, "updated": time.time()})
    with _SCAN_LOCK:
        _SCAN_CACHE.pop(str(repo.resolve()), None)
    return {"disk_budget_gb": val}


def check_volume_free(repo: Path) -> dict:
    """Instant filesystem free-space check via shutil.disk_usage."""
    target = repo if repo.exists() else Path.home()
    try:
        u = shutil.disk_usage(target)
    except OSError:
        return {"free_bytes": 0, "total_bytes": 0, "used_bytes": 0, "free_gb": 0.0, "free_pct": 100.0,
                "warn": False, "critical": False}
    free_gb = u.free / _GB
    free_pct = (100.0 * u.free / u.total) if u.total else 100.0
    warn_gb = float(getattr(cfg, "DISK_WARN_FREE_GB", 20) or 0)
    pause_gb = float(getattr(cfg, "DISK_PAUSE_FREE_GB", 5) or 0)
    return {
        "free_bytes": u.free,
        "total_bytes": u.total,
        "used_bytes": u.used,
        "free_gb": round(free_gb, 2),
        "free_pct": round(free_pct, 1),
        "warn": bool(warn_gb > 0 and free_gb < warn_gb),
        "critical": bool(pause_gb > 0 and free_gb < pause_gb),
    }


def _scan_tree_bytes(path: Path, seen_inodes: set, deadline: float, skip_names: set = frozenset()) -> tuple:
    """Return (bytes, truncated) without ever following symlinks."""
    total = 0
    truncated = False
    try:
        st = os.lstat(path)
    except OSError:
        return 0, False
    if os.path.islink(path):
        return 0, False
    if not os.path.isdir(path):
        key = (st.st_dev, st.st_ino)
        if key in seen_inodes:
            return 0, False
        seen_inodes.add(key)
        return st.st_size, False
    stack = [str(path)]
    while stack:
        if time.monotonic() > deadline:
            truncated = True
            break
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    if entry.name in skip_names and cur == str(path):
                        continue
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                        else:
                            est = entry.stat(follow_symlinks=False)
                            key = (est.st_dev, est.st_ino)
                            if key not in seen_inodes:
                                seen_inodes.add(key)
                                total += est.st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total, truncated


def find_large_tracked_files(repo: Path, min_mb: int = None) -> list:
    """List git-tracked files exceeding `min_mb` (default cfg.LARGE_FILE_WARN_MB)."""
    thresh_mb = int(cfg.LARGE_FILE_WARN_MB if min_mb is None else min_mb)
    if thresh_mb <= 0 or not is_git(repo):
        return []
    thresh = thresh_mb * _MB
    try:
        p = subprocess.run(["git", "ls-files", "-z"], cwd=repo, capture_output=True, timeout=5)
        if p.returncode != 0:
            return []
    except (OSError, subprocess.SubprocessError):
        return []
    out = []
    for raw in p.stdout.split(b"\x00"):
        if not raw:
            continue
        relp = raw.decode("utf-8", "replace")
        try:
            st = os.lstat(repo / relp)
            if not os.path.islink(repo / relp) and st.st_size >= thresh:
                out.append({"path": relp, "bytes": st.st_size})
        except OSError:
            continue
    out.sort(key=lambda x: x["bytes"], reverse=True)
    return out[:20]


def large_commit_files(repo: Path, base_ref: str, head_ref: str = "HEAD", min_mb: int = None) -> list:
    """Return tracked files added/modified between `base_ref` and `head_ref` exceeding `min_mb`."""
    thresh_mb = int(cfg.LARGE_FILE_WARN_MB if min_mb is None else min_mb)
    if thresh_mb <= 0 or not base_ref or not is_git(repo):
        return []
    thresh = thresh_mb * _MB
    try:
        out_txt = git(repo, "diff-tree", "-r", "--no-commit-id", "--name-only", base_ref, head_ref)
    except RuntimeError:
        return []
    big = []
    for relp in out_txt.splitlines():
        relp = relp.strip()
        if not relp:
            continue
        try:
            sz_txt = git(repo, "cat-file", "-s", f"{head_ref}:{relp}")
            sz = int(sz_txt)
            if sz >= thresh:
                big.append({"path": relp, "bytes": sz})
        except (RuntimeError, ValueError):
            continue
    big.sort(key=lambda x: x["bytes"], reverse=True)
    return big[:10]


def _abandoned_rollback_tags(repo: Path) -> list:
    if not is_git(repo):
        return []
    try:
        txt = git(repo, "tag", "-l", "hl-*-abandoned-*")
    except RuntimeError:
        return []
    return [t.strip() for t in txt.splitlines() if t.strip()]


def _team_untracked_bytes(wd: Path, deadline: float) -> int:
    """Measure untracked non-symlink working files in `wd` (excluding `.herdr-loop/`)."""
    if not is_git(wd):
        return 0
    try:
        p = subprocess.run(
            ["git", "status", "--porcelain", "-z", "-uall"],
            cwd=wd, capture_output=True, timeout=5,
        )
        if p.returncode != 0:
            return 0
    except (OSError, subprocess.SubprocessError):
        return 0
    total = 0
    seen: set = set()
    for entry in p.stdout.split(b"\x00"):
        if not entry.startswith(b"?? "):
            continue
        relp = entry[3:].decode("utf-8", "replace")
        if not relp or relp == cfg.LOOP or relp.startswith(cfg.LOOP + "/"):
            continue
        fp = wd / relp
        if fp.is_symlink():
            continue
        sz, _ = _scan_tree_bytes(fp, seen, deadline)
        total += sz
    return total


def inspect_retired_teams(repo: Path, active_teams: set = None, main_branch: str = None,
                          pending_integrate: set = None, deadline: float = None) -> list:
    """Inspect `.herdr-loop/teams/<tid>` directories for inactive teams and check whether each is safe to remove."""
    teams_dir = Paths(repo).root / "teams"
    if not teams_dir.is_dir():
        return []
    st = load_json(Paths(repo).state, {})
    if st.get("research_sessions"):
        return []  # all research worktrees are parked for a refactor
    if active_teams is None:
        active_teams = {tid for tid, v in (st.get("teams") or {}).items() if isinstance(v, dict) and v.get("active")}
        if main_branch is None:
            main_branch = st.get("branch")
        if pending_integrate is None:
            lead = (st.get("teams") or {}).get(cfg.LEAD) or {}
            pending_integrate = set(lead.get("integrate") or [])
    pending_integrate = set(pending_integrate or ())
    dl = deadline or (time.monotonic() + 3.0)
    out = []
    for wd in sorted(teams_dir.iterdir()):
        if not wd.is_dir():
            continue
        tid = wd.name
        if tid in active_teams:
            continue
        seen: set = set()
        sz, _ = _scan_tree_bytes(wd, seen, dl)
        untracked_b = _team_untracked_bytes(wd, dl)
        reasons = []
        if tid in pending_integrate:
            reasons.append("has unmerged conflict pending integration")
        elif is_git(wd) and dirty(wd, untracked=False):
            reasons.append("has uncommitted edits to tracked files")
        if is_git(repo) and is_git(wd) and main_branch and main_branch != "HEAD":
            head = git_head(wd)
            if head:
                try:
                    ahead = int(git(repo, "rev-list", "--count", f"{main_branch}..{head}") or "0")
                    if ahead > 0:
                        reasons.append(f"{ahead} unmerged commit(s)")
                except (RuntimeError, ValueError):
                    pass
        if untracked_b > _CLEAN_UNTRACKED_LIMIT:
            reasons.append(f"{fmt_bytes(untracked_b)} of untracked files")
        out.append({
            "team": tid,
            "path": rel(wd, repo),
            "bytes": sz,
            "untracked_bytes": untracked_b,
            "clean_safe": not reasons,
            "reason": "; ".join(reasons),
        })
    return out


def _archive_team_metadata(repo: Path, tid: str, wd: Path) -> None:
    """Keep prior archives alongside the live bundle. Any failure vetoes removal."""
    p, root = Paths(repo), wd / cfg.LOOP
    if wd.is_symlink() or root.is_symlink() or (root / "archive").is_symlink():
        raise OSError("unexpected link in team archive path")
    if not root.exists():
        return
    items = [root / n for n in ("steps", "checkpoints", "inbox", "DIRECTIVE.md") if (root / n).exists()]
    prior = root / "archive"
    if not items and not prior.exists():
        return
    run = str(load_json(p.state, {}).get("run_id") or "unknown")
    if not re.fullmatch(r"[\w.-]+", run):
        raise OSError("invalid run ID")
    p.archive.mkdir(parents=True, exist_ok=True)
    stem = f"team-{tid}-{time.time_ns()}--{run}"
    with tempfile.TemporaryDirectory(dir=p.archive, prefix=".preserve-") as tmp:
        stage = Path(tmp)
        if prior.exists():
            copied = stage / stem
            copied.mkdir()
            for old in prior.iterdir():
                if not old.is_file() or old.is_symlink():
                    raise OSError(f"unexpected archive member {old.name}")
                new = copied / old.name
                shutil.copyfile(old, new)
                if not filecmp.cmp(old, new, shallow=False):
                    raise OSError(f"could not verify {old.name}")
        if items:
            bundle = stage / (stem + ".tar.gz")
            with tarfile.open(bundle, "w:gz") as tf:
                for item in items:
                    tf.add(item, arcname=f"{tid}/{item.name}")
            with tarfile.open(bundle, "r:gz") as tf:
                for member in tf:
                    if member.isfile():
                        with tf.extractfile(member) as src:
                            while src.read(1024 * 1024):
                                pass  # force decompression and detect truncated data
        for saved in list(stage.iterdir()):
            saved.replace(p.archive / saved.name)


def _remove_checkout(repo: Path, wd: Path) -> None:
    if is_git(repo) and is_worktree(wd):
        try:
            git(repo, "worktree", "remove", "--force", str(wd))
        except RuntimeError:
            shutil.rmtree(wd, ignore_errors=True)
        try:
            subprocess.run(["git", "worktree", "prune"], cwd=repo, capture_output=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            pass
    else:
        shutil.rmtree(wd, ignore_errors=True)


def cleanup_retired_teams(repo: Path, active_teams: set = None, main_branch: str = None,
                          pending_integrate: set = None, force_dirty: bool = False) -> dict:
    """Remove retired team worktrees (safe merged ones by default; all retired if `force_dirty=True`)."""
    retired = inspect_retired_teams(repo, active_teams=active_teams, main_branch=main_branch,
                                    pending_integrate=pending_integrate)
    removed, skipped, freed = [], [], 0
    for item in retired:
        if not item["clean_safe"] and not force_dirty:
            skipped.append(item)
            continue
        wd = repo / item["path"]
        try:
            _archive_team_metadata(repo, item["team"], wd)
        except (OSError, tarfile.TarError, EOFError) as exc:
            reason = f"could not preserve team history: {exc}"
            cfg.log.warning("Keeping %s: %s", wd, reason)
            skipped.append(dict(item, reason=reason))
            continue
        _remove_checkout(repo, wd)
        if not wd.exists():
            removed.append(item["team"])
            freed += item["bytes"]
        else:
            skipped.append(dict(item, reason="couldn't remove folder"))
    with _SCAN_LOCK:
        _SCAN_CACHE.pop(str(repo.resolve()), None)
    return {"removed": removed, "skipped": skipped, "freed_bytes": freed}


def compress_uncompressed_runs(repo: Path) -> dict:
    """Compress bulky subdirectories inside `.herdr-loop/archive/run-*` while keeping `NOTEBOOK.md` directly readable."""
    arch = Paths(repo).archive
    if not arch.is_dir():
        return {"compressed": [], "freed_bytes": 0}
    compressed, freed = [], 0
    dl = time.monotonic() + 8.0
    for d in sorted(arch.glob("run-*")):
        if not d.is_dir():
            continue
        extras = [x for x in sorted(d.iterdir()) if x.name not in ("NOTEBOOK.md", "files.tar.gz") and not x.name.endswith(".tar.gz")]
        if not extras:
            continue
        before = sum(_scan_tree_bytes(x, set(), dl)[0] for x in extras)
        dest = d / "files.tar.gz"
        if dest.exists():
            dest = d / f"files-{int(time.time())}.tar.gz"
        try:
            with tarfile.open(dest, "w:gz") as tf:
                for x in extras:
                    tf.add(x, arcname=x.name)
            with tarfile.open(dest) as tf:
                if not tf.getmembers():
                    dest.unlink(missing_ok=True)
                    continue
            after = dest.stat().st_size
            for x in extras:
                shutil.rmtree(x) if x.is_dir() else x.unlink(missing_ok=True)
            compressed.append(d.name)
            freed += max(0, before - after)
        except OSError:
            dest.unlink(missing_ok=True)
    return {"compressed": compressed, "freed_bytes": freed}


def prune_old_slide_versions(repo: Path, keep: int = None, archive_removed: bool = True) -> dict:
    """Keep the newest `keep` slide HTML versions in `.herdr-loop/slides/versions/`."""
    k = int(cfg.KEEP_SLIDE_VERSIONS if keep is None else keep)
    vdir = Paths(repo).slides / "versions"
    if not vdir.is_dir() or k < 1:
        return {"removed": 0, "freed_bytes": 0}
    files = sorted(vdir.glob("v*.html"))
    old = files[:-k] if len(files) > k else []
    if not old:
        return {"removed": 0, "freed_bytes": 0}
    before = sum(f.stat().st_size for f in old if f.exists())
    if archive_removed:
        arch = Paths(repo).archive
        arch.mkdir(parents=True, exist_ok=True)
        dest = arch / f"slides-{old[0].stem}-{old[-1].stem}.tar.gz"
        if dest.exists():
            dest = arch / f"slides-{old[0].stem}-{old[-1].stem}-{int(time.time())}.tar.gz"
        try:
            with tarfile.open(dest, "w:gz") as tf:
                for f in old:
                    tf.add(f, arcname=f.name)
            after = dest.stat().st_size
        except OSError:
            dest.unlink(missing_ok=True)
            return {"removed": 0, "freed_bytes": 0}
    else:
        after = 0
    for f in old:
        f.unlink(missing_ok=True)
    return {"removed": len(old), "freed_bytes": max(0, before - after)}


def _viz_old_versions_info(repo: Path) -> tuple:
    """Return (count, bytes) of non-latest Visualization versions for this repo."""
    vroot = state_dir() / "viz" / loop_key(repo)
    idx = load_json(vroot / "index.json", None)
    if not isinstance(idx, dict):
        return 0, 0
    count, total = 0, 0
    dl = time.monotonic() + 2.0
    for it in idx.get("items") or []:
        vid = str(it.get("id") or "")
        cur = int(it.get("current_version") or 0)
        if not vid or not cur:
            continue
        idir = vroot / vid
        if not idir.is_dir():
            continue
        for vd in idir.iterdir():
            if vd.is_dir() and re.fullmatch(r"v\d+", vd.name) and int(vd.name[1:]) != cur:
                sz, _ = _scan_tree_bytes(vd, set(), dl)
                count += 1
                total += sz
    return count, total


def _prune_old_viz_versions(repo: Path) -> dict:
    vroot = state_dir() / "viz" / loop_key(repo)
    idx_f = vroot / "index.json"
    idx = load_json(idx_f, None)
    if not isinstance(idx, dict):
        return {"removed": 0, "freed_bytes": 0}
    removed, freed = 0, 0
    dl = time.monotonic() + 4.0
    changed = False
    for it in idx.get("items") or []:
        vid = str(it.get("id") or "")
        cur = int(it.get("current_version") or 0)
        if not vid or not cur:
            continue
        idir = vroot / vid
        if not idir.is_dir():
            continue
        for vd in list(idir.iterdir()):
            if vd.is_dir() and re.fullmatch(r"v\d+", vd.name) and int(vd.name[1:]) != cur:
                sz, _ = _scan_tree_bytes(vd, set(), dl)
                shutil.rmtree(vd, ignore_errors=True)
                removed += 1
                freed += sz
                changed = True
        if isinstance(it.get("versions"), list):
            kept = [v for v in it["versions"] if int(v.get("v") or 0) == cur]
            if len(kept) != len(it["versions"]):
                it["versions"] = kept
                changed = True
    if changed:
        save_json(idx_f, idx)
    return {"removed": removed, "freed_bytes": freed}


def _old_logs_info(repo: Path) -> tuple:
    """Return (paths, total_bytes) of rotated log backups for this project."""
    paths = []
    logs_dir = Paths(repo).logs
    if logs_dir.is_dir():
        for f in logs_dir.iterdir():
            if f.is_file() and re.search(r"\.\d+$", f.name):
                paths.append(f)
    runs_dir = state_dir() / "runs"
    key = loop_key(repo)
    if runs_dir.is_dir():
        for f in runs_dir.glob(f"{key}.out.*"):
            if f.is_file():
                paths.append(f)
    total = 0
    for f in paths:
        try:
            total += f.stat().st_size
        except OSError:
            pass
    return paths, total


def _sloop_state_bytes(repo: Path, deadline: float) -> dict:
    """Measure this project's files inside ~/.local/state/herdr-loop/."""
    sd = state_dir()
    key = loop_key(repo)
    seen: set = set()
    viz_b, _ = _scan_tree_bytes(sd / "viz" / key, seen, deadline)
    chat_b, _ = _scan_tree_bytes(sd / "chat" / f"{key}.json", seen, deadline)
    runs_b = 0
    runs_dir = sd / "runs"
    if runs_dir.is_dir():
        for f in runs_dir.glob(f"{key}.out*"):
            sz, _ = _scan_tree_bytes(f, seen, deadline)
            runs_b += sz
    return {"viz": viz_b, "chat": chat_b, "runs": runs_b, "total": viz_b + chat_b + runs_b}


def _build_alerts(volume: dict, buckets: dict, retired: list, large_tracked: list,
                  budget_gb: float, last_delta: dict) -> list:
    alerts = []
    warn_gb = float(getattr(cfg, "DISK_WARN_FREE_GB", 20) or 0)
    pause_gb = float(getattr(cfg, "DISK_PAUSE_FREE_GB", 5) or 0)
    spike_gb = float(getattr(cfg, "DISK_SPIKE_GB", 5) or 0)
    if volume.get("critical"):
        alerts.append({
            "code": "low_disk_critical",
            "level": "bad",
            "title": f"Critical disk space: {volume['free_gb']:.1f} GB free",
            "detail": f"Free space is below the {pause_gb:g} GB auto-pause threshold. Free up space before continuing.",
        })
    elif volume.get("warn"):
        alerts.append({
            "code": "low_disk",
            "level": "warn",
            "title": f"Low disk space: {volume['free_gb']:.1f} GB free",
            "detail": f"Volume free space dropped below {warn_gb:g} GB ({volume['free_pct']}% remaining).",
        })
    if budget_gb > 0 and buckets["total_bytes"] > budget_gb * _GB:
        alerts.append({
            "code": "over_budget",
            "level": "warn",
            "title": f"Over budget: {fmt_bytes(buckets['total_bytes'])} / {budget_gb:g} GB",
            "detail": "This project exceeded the soft disk budget you set in Storage.",
        })
    delta_b = int((last_delta or {}).get("delta_bytes") or 0)
    if spike_gb > 0 and delta_b >= spike_gb * _GB:
        top_g = (last_delta or {}).get("top_grower") or ""
        alerts.append({
            "code": "disk_spike",
            "level": "warn",
            "title": f"Grew +{fmt_bytes(delta_b)}" + (f" ({top_g})" if top_g else ""),
            "detail": f"Project grew by {fmt_bytes(delta_b)} since the previous checkpoint (spike alert >= {spike_gb:g} GB).",
        })
    stale_b = sum(r["bytes"] for r in retired)
    if stale_b >= 100 * _MB:
        alerts.append({
            "code": "stale_worktrees",
            "level": "warn",
            "title": f"Retired team checkout(s): {fmt_bytes(stale_b)}",
            "detail": f"{len(retired)} inactive team folder(s) under .herdr-loop/teams/ can be inspected or removed.",
        })
    sloop_total = buckets["sloop_repo_bytes"] + buckets["sloop_state_bytes"]
    if sloop_total >= 500 * _MB and stale_b < sloop_total * 0.6:
        alerts.append({
            "code": "sloop_overhead",
            "level": "warn",
            "title": f"Sloop metadata: {fmt_bytes(sloop_total)}",
            "detail": "Sloop's own archives, slide versions, or cached visualizations are using noticeable disk space.",
        })
    if large_tracked:
        top_f = large_tracked[0]
        alerts.append({
            "code": "large_tracked_files",
            "level": "warn",
            "title": f"Large tracked git file: {top_f['path']} ({fmt_bytes(top_f['bytes'])})",
            "detail": f"{len(large_tracked)} git-tracked file(s) exceed {cfg.LARGE_FILE_WARN_MB} MB, which bloats .git history.",
        })
    return alerts


def storage_scan(repo: Path, force: bool = False, active_teams: set = None,
                 checkpoint: int = None, record_history: bool = False) -> dict:
    """Compute (or return cached) 3-bucket storage breakdown, top folders, cleanables, and adaptive alerts."""
    rkey = str(repo.resolve())
    now = time.time()
    if not force and not record_history:
        with _SCAN_LOCK:
            hit = _SCAN_CACHE.get(rkey)
            if hit and (now - hit["t"]) < _CACHE_TTL_SEC:
                # Always refresh instant volume free space & alerts so free space is never stale
                data = dict(hit["data"])
                data["volume"] = check_volume_free(repo)
                data["budget_gb"] = load_storage_config(repo)["disk_budget_gb"]
                data["alerts"] = _build_alerts(
                    data["volume"], data["buckets"], data["retired_teams"],
                    data["large_tracked"], data["budget_gb"], data.get("last_delta"),
                )
                return data

    deadline = time.monotonic() + 6.0
    p = Paths(repo)
    volume = check_volume_free(repo)
    sconf = load_storage_config(repo)
    budget_gb = sconf["disk_budget_gb"]

    # 1. Working tree top-level entries (excluding .git and .herdr-loop)
    project_bytes = 0
    truncated = False
    top_map: dict = {}
    top_entries = []
    if repo.is_dir():
        try:
            children = sorted(repo.iterdir(), key=lambda x: x.name)
        except OSError:
            children = []
        for child in children:
            if child.name in (".git", cfg.LOOP) or child.is_symlink():
                continue
            seen: set = set()
            sz, tr = _scan_tree_bytes(child, seen, deadline)
            truncated = truncated or tr
            project_bytes += sz
            top_map[child.name] = sz
            if child.is_dir() and sz >= 10 * _MB and time.monotonic() < deadline:
                # Drill 1 level into large dirs so `runs/exp12` surfaces directly when it dominates
                sub_items = []
                try:
                    for sub in child.iterdir():
                        if sub.is_symlink():
                            continue
                        ssz, strc = _scan_tree_bytes(sub, set(), deadline)
                        truncated = truncated or strc
                        if ssz >= 5 * _MB:
                            sub_items.append((f"{child.name}/{sub.name}", ssz, sub.is_dir()))
                except OSError:
                    pass
                if sub_items and max(x[1] for x in sub_items) >= sz * 0.4:
                    for spath, ssz, sisdir in sorted(sub_items, key=lambda x: x[1], reverse=True)[:3]:
                        top_entries.append({"path": spath, "bytes": ssz, "is_dir": sisdir})
                    rest_b = sz - sum(x[1] for x in sorted(sub_items, key=lambda x: x[1], reverse=True)[:3])
                    if rest_b >= 5 * _MB:
                        top_entries.append({"path": f"{child.name}/ (other)", "bytes": rest_b, "is_dir": True,
                                            "reveal": child.name})
                else:
                    top_entries.append({"path": child.name, "bytes": sz, "is_dir": True})
            elif sz > 0:
                top_entries.append({"path": child.name, "bytes": sz, "is_dir": child.is_dir()})
    top_entries.sort(key=lambda x: x["bytes"], reverse=True)
    top_entries = top_entries[:8]

    # 2. .git size
    git_bytes, tr_g = _scan_tree_bytes(repo / ".git", set(), deadline) if (repo / ".git").exists() else (0, False)
    truncated = truncated or tr_g

    # 3. .herdr-loop breakdown
    sloop_bd = {"teams": 0, "archive": 0, "slides": 0, "logs": 0, "other": 0}
    if p.root.is_dir():
        try:
            for child in p.root.iterdir():
                if child.is_symlink():
                    continue
                sz, tr_s = _scan_tree_bytes(child, set(), deadline)
                truncated = truncated or tr_s
                if child.name in ("teams", "archive", "slides", "logs"):
                    sloop_bd[child.name] += sz
                else:
                    sloop_bd["other"] += sz
        except OSError:
            pass
    sloop_repo_bytes = sum(sloop_bd.values())
    state_bd = _sloop_state_bytes(repo, deadline)
    sloop_state_bytes = state_bd["total"]
    buckets = {
        "project_bytes": project_bytes,
        "git_bytes": git_bytes,
        "sloop_repo_bytes": sloop_repo_bytes,
        "sloop_state_bytes": sloop_state_bytes,
        "sloop_total_bytes": sloop_repo_bytes + sloop_state_bytes,
        "total_bytes": project_bytes + git_bytes + sloop_repo_bytes + sloop_state_bytes,
        "sloop_breakdown": {**sloop_bd, "viz": state_bd["viz"], "chat": state_bd["chat"], "runs_log": state_bd["runs"]},
    }

    # 4. Retired teams, abandoned tags, large tracked files, and safe cleanables
    retired = inspect_retired_teams(repo, active_teams=active_teams, deadline=deadline)
    abandoned_tags = _abandoned_rollback_tags(repo)
    large_tracked = find_large_tracked_files(repo)

    # Compute exact reclaimable bytes per safe Sloop cleanup action
    safe_retired_b = sum(r["bytes"] for r in retired if r["clean_safe"])
    all_retired_b = sum(r["bytes"] for r in retired)
    dirty_retired = [r for r in retired if not r["clean_safe"]]

    arch_files = sorted(p.archive.iterdir(), key=lambda x: x.stat().st_mtime if x.exists() else 0) if p.archive.is_dir() else []
    old_arch_items = arch_files[:-5] if len(arch_files) > 5 else []
    uncomp_runs = [
        d for d in arch_files
        if d.is_dir() and d.name.startswith("run-")
        and any(x.name not in ("NOTEBOOK.md", "files.tar.gz") and not x.name.endswith(".tar.gz") for x in d.iterdir())
    ]
    arch_sizes = [{"bytes": _scan_tree_bytes(x, set(), deadline)[0]} for x in arch_files]
    for it, x in zip(arch_sizes, arch_files):
        it["compress"] = it["bytes"] // 2 if x in uncomp_runs else 0  # a kept run that's compressed shrinks about half
    old_arch_b = sum(it["bytes"] for it in arch_sizes[:-5]) + sum(it["compress"] for it in arch_sizes[-5:])

    sv_dir = p.slides / "versions"
    sv_files = sorted(sv_dir.glob("v*.html")) if sv_dir.is_dir() else []
    old_sv = sv_files[:-5] if len(sv_files) > 5 else []
    old_sv_b = sum(f.stat().st_size for f in old_sv if f.exists())

    old_viz_n, old_viz_b = _viz_old_versions_info(repo)
    old_log_paths, old_logs_b = _old_logs_info(repo)

    cleanables = [
        {
            "action": "retired_teams",
            "label": "Finished teams' working copies",
            "detail": f"{sum(1 for r in retired if r['clean_safe'])} merged, inactive worktree(s) under .herdr-loop/teams/",
            "bytes": safe_retired_b,
            "count": sum(1 for r in retired if r["clean_safe"]),
        },
        {
            "action": "old_archives",
            "label": "Old run and step archives",
            "detail": f"Reports, reviews and task cards from earlier runs and old steps ({len(arch_files)} archive(s)); "
                      "the ones kept are compressed",
            "bytes": old_arch_b,
            "count": len(old_arch_items) + len(uncomp_runs),
            "items": arch_sizes, "keep": 5, "keep_min": 0, "keep_noun": "archives",
        },
        {
            "action": "old_slide_versions",
            "label": "Old slide deck versions",
            "detail": f"Earlier versions of the Overview Slides deck ({len(sv_files)} in all)",
            "bytes": old_sv_b,
            "count": len(old_sv),
            "items": [{"bytes": f.stat().st_size} for f in sv_files if f.exists()], "keep": 5, "keep_min": 2,
            "keep_noun": "versions",
        },
        {
            "action": "old_viz_versions",
            "label": "Older versions of visualizations",
            "detail": f"Earlier versions of each chart; its latest stays ({old_viz_n} older)",
            "bytes": old_viz_b,
            "count": old_viz_n,
        },
        {
            "action": "old_logs",
            "label": "Old log files",
            "detail": f"{len(old_log_paths)} rotated log backup(s); the current logs stay",
            "bytes": old_logs_b,
            "count": len(old_log_paths),
        },
    ]
    if is_git(repo):
        cleanables.append({
            "action": "git_gc",
            "label": "Compact git's history" + (f" and drop {len(abandoned_tags)} rollback tag(s)" if abandoned_tags else ""),
            "detail": "Runs `git gc`, which packs git's files" + (
                ". Without those tags, git deletes the steps a rollback undid, at once or within about a month"
                if abandoned_tags else ""),
            "bytes": 0,
            "count": len(abandoned_tags) + (1 if git_bytes >= 20 * _MB else 0),
            "opt_in": True,  # the storage dialog leaves it unticked: once its tags go, what a rollback undid can't come back
        })
    if dirty_retired:
        cleanables.insert(1, {
            "action": "retired_teams_all",
            "label": "Finished teams' working copies that hold files of their own",
            "detail": "; ".join(f"{r['team']} ({r['reason']})" for r in dirty_retired),
            "bytes": all_retired_b - safe_retired_b,
            "count": len(dirty_retired),
            "danger": True,
        })

    # 5. History & checkpoint delta / spike detection
    prev_disk = load_json(storage_cache_file(repo), {})
    history = list(prev_disk.get("history") or []) if isinstance(prev_disk, dict) else []
    last_delta = prev_disk.get("last_delta") if isinstance(prev_disk, dict) else None
    if record_history:
        snap = {
            "t": now,
            "checkpoint": checkpoint,
            "project_bytes": project_bytes,
            "git_bytes": git_bytes,
            "sloop_bytes": sloop_repo_bytes + sloop_state_bytes,
            "total_bytes": buckets["total_bytes"],
            "free_bytes": volume["free_bytes"],
            "top_dirs": dict(sorted(top_map.items(), key=lambda kv: kv[1], reverse=True)[:10]),
        }
        if history:
            prev_s = history[-1]
            delta_b = snap["total_bytes"] - int(prev_s.get("total_bytes") or 0)
            prev_dirs = prev_s.get("top_dirs") or {}
            grower, grower_b = "", 0
            for dname, dsz in snap["top_dirs"].items():
                diff = dsz - int(prev_dirs.get(dname) or 0)
                if diff > grower_b:
                    grower, grower_b = dname, diff
            last_delta = {
                "checkpoint": checkpoint,
                "from_checkpoint": prev_s.get("checkpoint"),
                "delta_bytes": delta_b,
                "top_grower": grower if grower_b >= _MB else "",
                "top_grower_bytes": grower_b,
                "t": now,
            }
        history.append(snap)
        history = history[-30:]

    alerts = _build_alerts(volume, buckets, retired, large_tracked, budget_gb, last_delta)
    result = {
        "ok": True,
        "scanned_at": now,
        "truncated": truncated,
        "volume": volume,
        "buckets": buckets,
        "top_entries": top_entries,
        "retired_teams": retired,
        "abandoned_tags": len(abandoned_tags),
        "large_tracked": large_tracked,
        "cleanables": cleanables,
        "budget_gb": budget_gb,
        "last_delta": last_delta,
        "history": history,
        "alerts": alerts,
        "thresholds": {
            "warn_free_gb": float(getattr(cfg, "DISK_WARN_FREE_GB", 20) or 0),
            "pause_free_gb": float(getattr(cfg, "DISK_PAUSE_FREE_GB", 5) or 0),
            "spike_gb": float(getattr(cfg, "DISK_SPIKE_GB", 5) or 0),
            "large_file_mb": int(getattr(cfg, "LARGE_FILE_WARN_MB", 25) or 0),
        },
    }
    if record_history or p.root.exists():
        try:
            p.root.mkdir(parents=True, exist_ok=True)
            save_json(storage_cache_file(repo), {
                "scanned_at": now,
                "buckets": buckets,
                "retired_teams": retired,
                "large_tracked": large_tracked,
                "last_delta": last_delta,
                "history": history,
                "alerts": alerts,
            })
        except OSError:
            pass
    with _SCAN_LOCK:
        _SCAN_CACHE[rkey] = {"t": now, "data": result}
    return result


def storage_alerts_fast(repo: Path) -> list:
    """Sub-millisecond alert check combining instant `disk_usage` with persisted scan data."""
    volume = check_volume_free(repo)
    cached = load_json(storage_cache_file(repo), None)
    budget_gb = load_storage_config(repo)["disk_budget_gb"]
    if isinstance(cached, dict) and isinstance(cached.get("buckets"), dict):
        return _build_alerts(
            volume, cached["buckets"], cached.get("retired_teams") or [],
            cached.get("large_tracked") or [], budget_gb, cached.get("last_delta"),
        )
    # No scan cached yet: still report universal free-disk alerts immediately
    empty_b = {"project_bytes": 0, "git_bytes": 0, "sloop_repo_bytes": 0, "sloop_state_bytes": 0,
               "sloop_total_bytes": 0, "total_bytes": 0}
    return _build_alerts(volume, empty_b, [], [], budget_gb, None)


def disk_notice_for_agent(repo: Path) -> str:
    """One-line notice injected into agent task cards ONLY when disk space is tight or over budget."""
    alerts = storage_alerts_fast(repo)
    if not alerts:
        return ""
    msgs = []
    for a in alerts:
        if a["code"] in ("low_disk_critical", "low_disk", "over_budget", "disk_spike"):
            msgs.append(a["title"])
    if not msgs:
        return ""
    return ("**Disk space notice:** " + "; ".join(msgs)
            + ". Avoid saving large intermediate checkpoints/caches, delete temporary scratch outputs once evaluated, "
              "and never commit large binaries to git.")


def storage_clean(repo: Path, action: str, active_teams: set = None,
                  main_branch: str = None, pending_integrate: set = None, keep: int = None) -> dict:
    """Run one safe Sloop-only cleanup action and return updated storage scan."""
    freed, msg = _clean_action(repo, action, active_teams, main_branch, pending_integrate, keep)
    with _SCAN_LOCK:
        _SCAN_CACHE.pop(str(repo.resolve()), None)
    return {"ok": True, "freed_bytes": freed, "msg": msg, "storage": storage_scan(repo, force=True, active_teams=active_teams)}


def storage_clean_many(repo: Path, picks: list, active_teams: set = None,
                       main_branch: str = None, pending_integrate: set = None) -> dict:
    """Run several cleanup actions ([{action, keep}], in order), then scan once."""
    freed, msgs, errors = 0, [], []
    for pk in picks:
        try:
            f, m = _clean_action(repo, str(pk.get("action") or ""), active_teams, main_branch, pending_integrate,
                                 pk.get("keep"))
        except ValueError as e:
            errors.append(str(e))
            continue
        freed += f
        msgs.append(m)
    with _SCAN_LOCK:
        _SCAN_CACHE.pop(str(repo.resolve()), None)
    return {"ok": True, "freed_bytes": freed, "msg": " ".join(msgs) or "Nothing was selected.", "errors": errors,
            "storage": storage_scan(repo, force=True, active_teams=active_teams)}


def _clean_action(repo: Path, action: str, active_teams, main_branch, pending_integrate, keep) -> tuple:
    """(bytes freed, message) for one cleanup action. `keep`: how many of the newest archives or slide versions stay."""
    p = Paths(repo)
    freed = 0
    msg = ""
    if action in ("retired_teams", "retired_teams_all"):
        res = cleanup_retired_teams(
            repo, active_teams=active_teams, main_branch=main_branch,
            pending_integrate=pending_integrate, force_dirty=(action == "retired_teams_all"),
        )
        freed = res["freed_bytes"]
        if res["removed"]:
            msg = f"Removed retired checkout(s): {', '.join(res['removed'])} ({fmt_bytes(freed)} freed)."
        if res["skipped"]:
            msg = (msg + " Kept " + ", ".join(f"{i['team']} ({i.get('reason') or 'pending work'})"
                                              for i in res["skipped"]) + ".").strip()
        elif not res["removed"]:
            msg = "No retired team checkouts to remove."
    elif action == "old_archives":
        c = compress_uncompressed_runs(repo)
        freed += c["freed_bytes"]
        removed = 0
        if p.archive.is_dir():
            items = sorted(p.archive.iterdir(), key=lambda x: x.stat().st_mtime if x.exists() else 0)
            k = 5 if keep is None else max(0, int(keep))
            for old in items[:max(0, len(items) - k)]:
                sz, _ = _scan_tree_bytes(old, set(), time.monotonic() + 3.0)
                if old.is_dir():
                    shutil.rmtree(old, ignore_errors=True)
                else:
                    old.unlink(missing_ok=True)
                freed += sz
                removed += 1
        msg = f"Compressed {len(c['compressed'])} run(s) and removed {removed} older archive(s) ({fmt_bytes(freed)} freed)."
    elif action == "old_slide_versions":
        res = prune_old_slide_versions(repo, keep=5 if keep is None else max(2, int(keep)), archive_removed=False)
        freed = res["freed_bytes"]
        msg = f"Removed {res['removed']} older slide version(s) ({fmt_bytes(freed)} freed)."
    elif action == "old_viz_versions":
        res = _prune_old_viz_versions(repo)
        freed = res["freed_bytes"]
        msg = f"Removed {res['removed']} older visualization version(s) ({fmt_bytes(freed)} freed)."
    elif action == "old_logs":
        paths, _ = _old_logs_info(repo)
        removed = 0
        for f in paths:
            try:
                sz = f.stat().st_size
                f.unlink()
                freed += sz
                removed += 1
            except OSError:
                pass
        msg = f"Deleted {removed} rotated log file(s) ({fmt_bytes(freed)} freed)."
    elif action == "git_gc":
        if not is_git(repo):
            raise ValueError("not a git repository")
        before, _ = _scan_tree_bytes(repo / ".git", set(), time.monotonic() + 3.0)
        tags = _abandoned_rollback_tags(repo)
        for tag in tags:
            try:
                git(repo, "tag", "-d", tag)
            except RuntimeError:
                pass
        try:
            # No --prune=now: git keeps unreferenced objects for two weeks, so a commit an agent is making stays whole.
            subprocess.run(["git", "gc", "--quiet"], cwd=repo, capture_output=True, timeout=60)
        except subprocess.TimeoutExpired:
            raise ValueError("Compacting git's history took over a minute and was stopped. Nothing was lost; "
                             "you can try again.")
        except (OSError, subprocess.SubprocessError) as e:
            raise ValueError(f"Couldn't compact git's history: {e}")
        after, _ = _scan_tree_bytes(repo / ".git", set(), time.monotonic() + 3.0)
        freed = max(0, before - after)
        msg = (f"Compacted .git" + (f" and dropped {len(tags)} abandoned rollback tag(s)" if tags else "")
               + f" ({fmt_bytes(freed)} freed).")
    else:
        raise ValueError(f"unknown cleanup action: {action}")
    return freed, msg


def repo_prior_work(repo: Path) -> dict:
    """Fast summary of whether `repo` already contains prior work (commits, code/results, agent docs) to backfill."""
    p = Paths(repo)
    commits = 0
    if is_git(repo) and git_head(repo):
        try:
            # Exclude Sloop's own record-setup commits in research/ so saving Objective & Milestones on a brand-new
            # repo doesn't look like pre-existing project work.
            commits = int(git(repo, "rev-list", "--count", "HEAD", "--", ".", f":!{cfg.RECORD_DIR}") or "0")
        except (RuntimeError, ValueError):
            try:
                commits = int(git(repo, "rev-list", "--count", "HEAD") or "0")
            except (RuntimeError, ValueError):
                commits = 0
    agent_docs = [name for name in ("CLAUDE.md", "AGENTS.md", "CLAUDE.local.md") if (repo / name).is_file()]
    result_dirs = [name for name in ("results", "runs", "outputs", "experiments", "artifacts", "logs")
                   if (repo / name).is_dir() and any((repo / name).iterdir())]
    code_files = 0
    if repo.is_dir():
        try:
            for root_s, dirs, files in os.walk(repo):
                dirs[:] = [d for d in dirs if d not in (".git", cfg.LOOP, "node_modules", "__pycache__", ".venv", "venv")
                           and not d.startswith(".venv")]
                for fn in files:
                    if Path(fn).suffix.lower() in (".py", ".ipynb", ".rs", ".ts", ".js", ".cpp", ".c", ".jl", ".r", ".sh"):
                        code_files += 1
                        if code_files >= 5:
                            break
                if code_files >= 5:
                    break
        except OSError:
            pass
    has_claims = p.claims.is_file() and bool(p.claims.read_text(errors="replace").strip())
    has_results = p.results.is_file() and bool(p.results.read_text(errors="replace").strip())
    has_prior = commits >= 2 or code_files >= 3 or bool(result_dirs) or bool(agent_docs)
    return {
        "has_prior_work": has_prior,
        "commits": commits,
        "code_files": code_files,
        "agent_docs": agent_docs,
        "result_dirs": result_dirs,
        "has_claims": has_claims,
        "has_results": has_results,
        "needs_backfill": bool(has_prior and (not has_claims or not has_results)),
    }
