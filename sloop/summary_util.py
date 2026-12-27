"""Shared utilities for plain-language summary pipelines (sloop/plain.py and sloop/memory_words.py).

Factors deterministic hashing, cross-process non-blocking file locking, and revision-feedback cache pruning
while preserving each pipeline's independent model overrides and domain-specific prompts.
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
from pathlib import Path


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
