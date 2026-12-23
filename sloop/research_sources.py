"""Bounded source selection for projects without reviewed Sloop steps."""
from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path

from . import config as cfg
from .gitops import git
from .util import clip_words

_DOCS = {"docs", "reports", "research", "papers", "notes"}
_RUNS = {"results", "experiments", "runs", "logs", "outputs", "artifacts"}
_PRIVATE = re.compile(r"sealed|held[-_ ]?out|holdout|private|secret|credential|password|token|"
                      r"transcript|terminal|chat|inbox|prompt|session|sandbox|auth|\.env", re.I)
_REPORT = re.compile(r"report|result|experiment|lessons?|findings?|analysis|review|postmortem|"
                     r"ablation|evaluation|benchmark|metrics|outcomes?|summary|status", re.I)


def _documents(repo):
    """Discover names locally, without opening document contents or following links."""
    found, remaining = [], 4000
    for folder in ["", *sorted(_DOCS), *sorted(_RUNS)]:
        top = repo / folder
        if not top.is_dir() or top.is_symlink():
            continue
        for base, dirs, files in os.walk(top):
            depth = len(Path(base).relative_to(repo).parts)
            dirs[:] = sorted(d for d in dirs if folder and depth < 3 and not d.startswith(".")
                             and not _PRIVATE.search(d) and not (Path(base) / d).is_symlink())
            remaining -= len(files) + len(dirs) + 1
            for name in sorted(files):
                f = Path(base) / name
                if name.startswith(".") or _PRIVATE.search(name) or f.is_symlink():
                    continue
                report = bool(_REPORT.search(f.stem))
                if f.suffix.lower() in (".md", ".rst", ".txt"):
                    if not (report or folder in _DOCS or f.stem.lower() == "readme"):
                        continue
                elif not (report and f.suffix.lower() in (".jsonl", ".json", ".csv", ".log")):
                    continue
                try:
                    if f.is_file() and f.stat().st_size:
                        found.append(f.relative_to(repo).as_posix())
                        if len(found) >= 48:
                            return found
                except OSError:
                    continue
            if remaining <= 0:
                return found
    return found


def _commits(repo, subjects=False):
    if not (repo / ".git").exists():
        return {}
    try:
        log = git(repo, "log", "-40", "--no-notes", "--no-show-signature",
                  "--format=%H%x09%s" if subjects else "--format=%H", "--", ".", f":!{cfg.RECORD_DIR}")
    except (OSError, RuntimeError, UnicodeError):
        return {}
    return {line[:40]: clip_words(line.partition("\t")[2], 240) for line in log.splitlines()
            if re.fullmatch(r"[0-9a-f]{40,64}", line.partition("\t")[0])}


def _digest(files, commits):
    return hashlib.sha256(repr((files, list(commits))).encode()).hexdigest()


def catalog(repo):
    files, commits = _documents(repo), _commits(repo)
    # A skeleton README, objective and initial commit are common even in an empty project.
    if len(commits) < 2 and not any(_REPORT.search(Path(s).stem) or s.startswith(("docs/", "reports/"))
                                    for s in files):
        return {}
    return dict(files=files, commits=len(commits), digest=_digest(files, commits))


def excerpts(repo, catalog_data):
    """Use only server-discovered sources. Keep a short excerpt from each end of long reports."""
    rows = {}
    if not catalog_data:
        return rows
    for name in catalog_data["files"]:
        path = repo / name
        if path.resolve() != repo.resolve() / name or not path.is_file():
            continue
        with path.open("rb") as f:
            raw = f.read(12000)
            if f.seek(0, os.SEEK_END) > len(raw):
                f.seek(-4000, os.SEEK_END)
                raw = raw[:8000] + b"\n...\n" + f.read(4000)
        if b"\0" not in raw and raw.strip():
            rows["file:" + name] = raw.decode(errors="replace")
    commits = _commits(repo, subjects=True)
    if _digest(catalog_data["files"], commits) != catalog_data["digest"]:
        raise ValueError("Git history changed. Reopen Project memory to review the new sources.")
    for sha, subject in commits.items():
        if subject:
            rows["git:" + sha[:12]] = subject
    return {key: dict(source=key, excerpt=value) for key, value in rows.items()}


def stamp(row):
    return hashlib.sha256(row["excerpt"].encode()).hexdigest()
