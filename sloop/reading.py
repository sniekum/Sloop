"""Preview and pin an explicit range of published work for the existing summary job."""
from __future__ import annotations

from collections import Counter
import json
import re

from . import narrative, record
from .evidence import EvidenceSnapshot
from .summary_util import stable_hash
from .util import load_json

REF = r"[a-f0-9]{24}(?:-[0-9]+)?"
SCOPE = re.compile(rf"history:({REF}):({REF}):(story|both):([a-f0-9]{{16}}):([a-f0-9]{{16}})")


def _range(snapshot, start, end):
    events = snapshot.events
    positions = {e["event_ref"]: n for n, e in enumerate(events)}
    a, b = positions.get(start), positions.get(end)
    if a is None or b is None or b < a:
        raise ValueError("That range is no longer available. Choose the first and last entry again.")
    if b - a >= 100:
        raise ValueError("Choose at most 100 events at a time, including checkpoints.")
    first = next((rows[0]["ref"] for rows, _, _ in narrative._windows(snapshot)
                  if any(r["ref"] == start for r in rows)), None)
    if start != first:
        raise ValueError("Start at the beginning of a story batch.")
    return events[a:b+1]


def select(snapshot, rv, sources, items, start, end, mode, context):
    """Only send whole comparisons, and never use future events to finish an open window."""
    if mode not in ("both", "story"):
        raise ValueError("Choose Story or Story and Experiments.")
    events = _range(snapshot, start, end)
    ids = {str(rid) for event in events for rid in event.get("results", [])}
    refs = {e["event_ref"]: i for i, e in enumerate(events)}
    groups = record.experiment_groups(rv.get("experiments", []))
    selected, counts, pinned = [], Counter(), []
    for key, kind, src, label in sources:
        item = items.get(key) or {}
        if kind == "story" and key[6:] in refs:
            remaining = len(events) - refs[key[6:]]
            if remaining < len(src["events"]):
                # Never overwrite a reviewed continuation with a shorter fragment.
                if item.get("event_count", 0) > remaining and (item.get("review") or {}).get("pass"):
                    counts["later"] += 1
                    continue
                src = dict(src, events=src["events"][:remaining])
        elif mode == "both" and key.startswith("expgrp:"):
            rows = groups[key[7:]]
            if not any(r["id"] in ids for r in rows):
                continue
            if not all(r["id"] in ids and (snapshot.owners.get(r["id"]) or {}).get("event_ref") in refs
                       for r in rows):
                counts["outside"] += 1
                continue
        else:
            continue
        digest = stable_hash(src)
        pinned.append((key, digest))
        same = item.get("src") == digest
        if same and item.get("plain") and (item.get("review") or {}).get("pass") is True:
            counts["current"] += 1
            continue
        failed = item.get("failed_src") == digest or (same and (item.get("review") or {}).get("pass") is False)
        counts["failed" if failed else "changed" if item else "missing"] += 1
        counts[kind] += 1
        selected.append((key, kind, src, label))
    counts["disputed"] = sum(snapshot.status(rid) == "disputed" for rid in ids)
    counts["unavailable"] = sum(snapshot.status(rid) not in ("current", "disputed") for rid in ids)
    counts["review_gaps"] = sum(1 for event in events if event["kind"] == "step"
                                for role, v in event.get("verdicts", {}).items()
                                if v == "CHANGES" and not (event.get("objections") or {}).get(role))
    digest = stable_hash([list(refs), pinned, context])
    pending = stable_hash([s[0] for s in selected])
    scope = f"history:{start}:{end}:{mode}:{digest}:{pending}"
    return selected, dict(scope=scope, events=len(events), counts=dict(counts),
                          size=len(json.dumps(selected, ensure_ascii=False, separators=(",", ":")).encode()))


def prepare(repo, start, end, mode="both"):
    from . import plain
    snap = EvidenceSnapshot(repo)
    rv = record.record_view(repo, snapshot=snap)
    items = load_json(plain.plain_file(repo), {}).get("items") or {}
    sources = plain.all_sources(rv) + narrative.sources(snap)
    writer, reviewer = plain.plain_models()
    if not writer or not reviewer:
        raise ValueError("Select an available writer and reviewer in Settings.")
    cold = bool(plain.cfg.PLAIN_COLD_READ)
    context = [writer["name"], reviewer["name"], cold, plain._context(repo, rv)]
    todo, preview = select(snap, rv, sources, items, start, end, mode, context)
    chunks = plain.summary_chunks(todo)
    return dict(preview, writer=writer["name"], reviewer=reviewer["name"],
                calls=len(chunks)*(2 + cold), max_calls=len(chunks)*(3 + cold + 2*plain.REWRITES))


def same_inputs(scope, other):
    """Publishing a batch changes pending work. Only the original evidence and range stay fixed."""
    return scope.rpartition(":")[0] == other.rpartition(":")[0]


def checked_todo(scope, snapshot, rv, sources, items, context, *, resume=False):
    match = SCOPE.fullmatch(scope)
    if not match:
        raise ValueError("Invalid history request.")
    todo, preview = select(snapshot, rv, sources, items, *match.groups()[:3], context)
    if not same_inputs(scope, preview["scope"]) or (not resume and preview["scope"] != scope):
        raise ValueError("History, evidence or settings changed. Preview the range again.")
    return todo
