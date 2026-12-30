"""Resolve exact completed checkpoint reports, without extracting files or exposing task drafts."""
from __future__ import annotations

import gzip
import re
import tarfile
import zlib

from . import config as cfg, history
from .util import clip_words, jsonl_dicts, section, strip_markers

_RANGE = re.compile(r"checkpoints-c(\d+)-c(\d+)(?:-\d+)?(?:--([\w.-]+?))?\.tar\.gz")
REVIEWS = ("review-bugs", "review-science")


def members(path, wanted, limit):
    """Read only exact regular members. A duplicate, truncated or unsafe match is unusable."""
    found = {}
    if not history._stamp(path.parent, path) or path.stat().st_size > history._MAX_BYTES:
        raise ValueError("unreadable archive")
    with gzip.open(path, "rb") as stream:
        budget = history._Budget(stream)
        with tarfile.open(fileobj=budget, mode="r|") as tf:
            for i, m in enumerate(tf):
                if i >= 3000:
                    raise ValueError("too many archive members")
                if m.name not in wanted:
                    continue
                if m.name in found or not m.isfile() or m.issparse() or not 0 < m.size <= limit:
                    found[m.name] = b""
                    continue
                with tf.extractfile(m) as f:
                    data = f.read(limit + 1)
                    found[m.name] = data if len(data) == m.size else b""
        while budget.read(65536):
            pass  # also verify the gzip trailer and bound skipped data
    return found


def _ranges(folder, k, run, legacy):
    if folder.is_symlink():
        return
    for f in folder.glob("checkpoints-*.tar.gz"):
        m = _RANGE.fullmatch(f.name)
        if m and int(m[1]) <= k <= int(m[2]) and (m[3] == run or (legacy and not m[3])):
            yield f, ""


def _archives(p, root, tid, run, k):
    # Top-level archives before run scoping can only be matched if cNN is unique across runs.
    legacy = root != p.root or not any(
        e.get("kind") == "checkpoint" and e.get("id") == k and e.get("run") != run for e in jsonl_dicts(p.feed))
    yield from _ranges(root / "archive", k, run, legacy)
    if root == p.root or p.archive.is_symlink():
        return
    for item in p.archive.glob(f"team-{tid}-*"):
        m = re.fullmatch(r"team-(t\d+)-\d+(?:-\d+)?--([\w.-]+?)(?:\.tar\.gz)?", item.name)
        if not m or m[2] != run or item.is_symlink():
            continue
        if item.is_dir():
            yield from _ranges(item, k, run, True)
        elif item.name.endswith(".tar.gz"):
            yield item, tid + "/"


def _excerpt(raw, role):
    text = raw.decode("utf-8", "replace")
    body = section(text, "For the human")
    if not body and role in REVIEWS:
        body = re.split(r"(?im)^##\s+(?:Record|Skill|Private|Lesson|Handoff)", text, 1)[0]
    return clip_words(strip_markers(body), 1200 if role == "planner" else 650)


def reports(p, state, tid=None):
    """Planner when tid is omitted. Otherwise return both public review roles of exactly this team."""
    last = (state.get("checkpoints") or [{}])[-1]
    k, run = last.get("id"), state.get("run_id")
    if type(k) is not int or not run:
        return {}
    roles = REVIEWS if tid else ("planner",)
    wd = (state.get("teams", {}).get(tid) or {}).get("workdir", ".") if tid else "."
    if tid and (not re.fullmatch(r"t\d+", tid) or wd not in (f"{cfg.LOOP}/teams/{tid}", ".")
                or (wd == "." and tid != cfg.LEAD)):
        return {}
    root = p.repo / wd / cfg.LOOP
    result, wanted = {}, {}
    for role in roles:
        result[role] = {"unavailable": True}
        name = f"checkpoints/c{k:02d}/{role}.md"
        path = root / name
        try:
            if path.resolve() != p.repo.resolve() / path.relative_to(p.repo):
                continue
            if path.is_file():
                with path.open("rb") as f:
                    raw = f.read(history._MAX_REPORT)
                result[role] = dict(path=str(path.relative_to(p.repo)), excerpt=_excerpt(raw, role))
            else:
                wanted[name] = role
        except (OSError, RuntimeError):
            continue
    if not wanted:
        return result
    found = {}
    try:
        for i, (path, prefix) in enumerate(_archives(p, root, tid, run, k)):
            if i >= 12:
                raise ValueError("too many candidate archives")
            names = {prefix + name: role for name, role in wanted.items()}
            for member, raw in members(path, names, history._MAX_REPORT).items():
                role = names[member]
                found[role] = b"" if role in found else raw
    except (OSError, EOFError, ValueError, tarfile.TarError, zlib.error):
        return result
    for role, raw in found.items():
        excerpt = _excerpt(raw, role)
        if excerpt:
            result[role] = dict(archived=True, excerpt=excerpt)
    return result


def archived_context(p, state):
    """Include a bounded excerpt or an explicit gap, never a fabricated path into a tarball."""
    last = (state.get("checkpoints") or [{}])[-1]
    if type(last.get("id")) is not int:
        return []
    lines = []
    teams = state.get("teams", {})
    for tid in [None, *teams]:
        if tid and not (teams[tid].get("active") or tid in (last.get("teams") or {})):
            continue
        for role, item in reports(p, state, tid).items():
            if not item.get("path"):
                detail = "archived excerpt — " + item["excerpt"] if item.get("archived") else "report unavailable"
                lines.append(f"c{last['id']:02d} {tid or ''} {role} · {detail}")
    return lines
