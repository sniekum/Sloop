"""Advisory references to clean, committed helper files. Never execute a lesson's usage text."""
from __future__ import annotations

import re

from . import guards
from .gitops import git


def _line(value, limit):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= limit and value.isprintable()


def valid(tool):
    if not isinstance(tool, dict) or set(tool) != {"path", "usage"} or not _line(tool["usage"], 240):
        return False
    path = tool["path"]
    return (_line(path, 200) and "\\" not in path and not re.match(r"^[a-zA-Z]:", path)
            and all(part.casefold() not in ("", ".", "..", ".git", ".herdr-loop") for part in path.split("/")))


def committed(repo, wd, entries):
    """Batch exact path lookups. HEAD pins the version, diff rejects staged and working changes."""
    names = {e["tool"]["path"] for e in entries if isinstance(e, dict) and valid(e.get("tool"))}
    if not names:
        return {}
    try:
        rules = guards.load(repo)
        root = wd.resolve()
        paths = []
        for name in sorted(names):
            try:
                if (guards.share_allowed(repo, repo / name, rules) and (wd / name).resolve() == root / name
                        and (wd / name).is_file()):
                    paths.append(name)
            except (OSError, RuntimeError, ValueError):
                continue  # One dangling link or link loop must not invalidate other helpers.
        if not paths:
            return {}
        tree = git(wd, "--literal-pathspecs", "ls-tree", "-z", "HEAD", "--", *paths)
        dirty = set(git(wd, "--literal-pathspecs", "diff", "--no-ext-diff", "--no-textconv",
                        "--name-only", "-z", "HEAD", "--", *paths).split("\0"))
        blobs = {}
        for row in tree.split("\0"):
            if row:
                meta, name = row.split("\t", 1)
                mode, kind, blob = meta.split()
                if mode in ("100644", "100755") and kind == "blob" and name in paths and name not in dirty:
                    blobs[name] = blob
        return blobs
    except (OSError, RuntimeError, ValueError):
        # Non-Git projects and unreadable checkouts can still receive the text.
        return {}


def stale(repo, wd, entries):
    blobs = committed(repo, wd, entries.values())
    return {key for key, e in entries.items() if "tool" in e and
            (not valid(e["tool"]) or not e.get("tool_blob") or blobs.get(e["tool"]["path"]) != e["tool_blob"])}
