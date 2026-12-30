"""Shared utilities for plain-language summary pipelines (sloop/plain.py and sloop/memory_words.py).

Factors deterministic hashing, cross-process non-blocking file locking, and revision-feedback cache pruning
while preserving each pipeline's independent model overrides and domain-specific prompts.
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import re
from pathlib import Path


def summary_sentence(text, limit=280):
    """Find one intact sentence in a human report. Keep tool output and partial clauses in the original."""
    fenced = False
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if line.startswith(("```", "~~~")):
            fenced = not fenced
            continue
        if fenced or not line or line.startswith(("#", ">", "|", "@@", "diff ", "+", "---")):
            continue
        line = re.sub(r"^(?:[-*] |\d+[.] )", "", line).replace("**", "").strip()
        line = re.sub(r"^(?:Headline|What this step (?:is|was) for|Result|Outcome):\s*", "", line, flags=re.I)
        line = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", line)
        line = re.sub(r"\b(?:Team )?t(\d+)(?:-(?:coder|bugs|science))?\b", r"Team \1", line, flags=re.I)
        line = line.replace("`", "")
        match = re.match(r".+?[.?!](?:[”’'\"])?(?=\s|$)", line)
        if not match:
            continue
        sentence = match[0]
        if (len(sentence) <= limit and len(sentence.split()) >= 2
                and not re.search(r"[…|_{}]|\.\.\.|\S+/(?:[a-zA-Z]|\.)|^[-+@#]", sentence)):
            return sentence
    return ""


def stable_hash(obj) -> str:
    """Deterministic 16-hex-char digest of a JSON-serializable summary input (compatible with existing caches)."""
    return hashlib.sha1(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


@contextlib.contextmanager
def advisory_lock(cache_path: Path):
    """Non-blocking cross-process exclusive lock adjacent to `cache_path` (raises BlockingIOError if held)."""
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    with cache_path.with_suffix(".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield lock


def prune_revisions(saved: dict, current_hashes, cached: dict) -> dict:
    """Drop stale reviewer feedback once an item is accepted or its underlying source text changes."""
    if not isinstance(saved, dict):
        return {}
    return {h: saved[h] for h in current_hashes if h not in cached and isinstance(saved.get(h), dict)}
