"""Durable scheduling for checkpoint summaries and their dependent slide requests.

The controller serializes these transitions with the same lock and state save as a
checkpoint. A revision is complete only when that revision's summary pass returns.
"""
from __future__ import annotations

import time


def queue(state, reason, *, plain, slides, write=True):
    revision = state.get("report_revision", 0) + 1
    state["report_revision"] = revision
    state.pop("advice_pending", None)
    if write:
        state["report_pending"] = dict(revision=revision, reason=reason, t=time.time(), stage="brief", plain=plain)
    else:
        state.pop("report_pending", None)
    # A newer checkpoint supersedes an automatic update. Never discard a manual request.
    deck = state["deck_requests"] = [r for r in state.get("deck_requests", []) if not r.get("automatic")]
    if slides:
        deck.append(dict(reason=reason, request="", t=time.time(), automatic=True, wait_brief=revision if plain else 0))


def restore(state):
    # Time spent with the loop switched off isn't time waiting for a running writer.
    for name in ("report_pending", "advice_pending"):
        if state.get(name):
            state[name]["t"] = time.time()
    for req in state.pop("deck_in_progress", []):
        queued = state.setdefault("deck_requests", [])
        if not req.get("automatic") or not any(r.get("automatic") for r in queued):
            queued.append(req)
    legacy = [r for r in state.get("deck_requests", []) if r.get("wait_brief") and "pid" in r]
    if legacy:
        # The old process didn't persist its counters. Check for any remaining work once.
        last = legacy[-1]
        for r in legacy:
            r["automatic"] = True
        queue(state, last.get("reason") or "resumed checkpoint", plain=True, slides=True)
        state["report_pending"]["stage"] = "plain"


def pending(state):
    return bool(state.get("report_pending") or state.get("advice_pending") or state.get("deck_requests")
                or state.get("deck_in_progress"))


def finish(state, job, *, fallback=""):
    """Don't release a replacement request when a slow older pass returns."""
    if state.get("report_pending") is not job:
        return False
    if fallback:
        state["plain_fallback"] = dict(revision=job["revision"], reason=fallback, t=time.time())
    elif job.get("plain"):
        state["plain_completed"] = job["revision"]
        state.pop("plain_fallback", None)
    state.pop("report_pending")
    return True
