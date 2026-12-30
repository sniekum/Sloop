"""Preserve known defects and prior exposure in the existing, append-only Feed."""
from __future__ import annotations

import hashlib
import json

from .history import Timeline, event_key, result_ids
from .util import jsonl_dicts


def exposure_keys(row):
    """Only explicit identities count. A missing identity cannot establish independence."""
    refs = row.get("exposure_ids") or row.get("exposure_id") or row.get("exposure")
    values = refs if isinstance(refs, list) else [refs] if refs else []
    if row.get("dataset") and row.get("split"):
        values = [*values, [row["dataset"], row["split"]]]
    if not values and row.get("mode") == "confirmation" and row.get("registration_sha256"):
        values = [*values, {"registration": row["registration_sha256"]}]
    return {hashlib.sha256(json.dumps(v, sort_keys=True).encode()).hexdigest() for v in values if v}


def retain(loop, target):
    """Called before moving Git heads. Results and the Feed survive a git rollback."""
    from .record import result_supersession
    run = loop.st["run_id"]
    timeline = Timeline(jsonl_dicts(loop.p.feed))
    cut = timeline.target(run, target)
    events = [e for n, e in timeline.current if n > cut and e.get("run") == run]
    steps = {event_key(e) for e in events if e.get("kind") == "step"}
    observed = {rid for e in events for rid in result_ids(e)}
    rows = jsonl_dicts(loop.p.results)
    lineage = result_supersession(rows)
    exposures, defects = set(), set()
    for r in rows:
        rid = str(r.get("id") or "")
        if rid and (rid in observed or event_key(r) in steps):
            observed.add(rid)
            exposures.update(exposure_keys(r))
            if rid in lineage["corrects"]:
                defects.add(lineage["corrects"][rid])
    for claim in loop.load_claims().values():
        if (claim.get("status") in ("refuted", "contested", "retracted") and
                (claim.get("history") or [{}])[-1].get("t", 0) > target.get("at", 0)):
            defects.update(e["ref"] for e in claim.get("evidence", []) if e.get("kind") == "result" and e.get("ref"))
    return dict(observations=sorted(observed), challenged=sorted(defects), exposures=sorted(exposures),
                registry_size=len(rows))


def exclusions(events, rows, timeline=None):
    """A displaced correction cannot restore its predecessor. A reused split is no longer fresh."""
    timeline = timeline or Timeline(events)
    issues, limits = {}, {}
    for i in timeline.displaced:
        for rid in result_ids(events[i]):
            issues[rid] = "rolled_back"
    for e in events:
        if e.get("kind") != "rollback":
            continue
        retained = e.get("retained") or {}
        for rid in retained.get("observations", []):
            issues[rid] = "rolled_back"
        for rid in retained.get("challenged", []):
            issues.setdefault(rid, "challenged")
        for key in retained.get("exposures", []):
            limits.setdefault(key, retained["registry_size"])
    for i, row in enumerate(rows):
        rid = str(row.get("id") or "")
        if row.get("run") in timeline.warnings:
            issues.setdefault(rid, "uncertain_history")
        if limits and row.get("mode") == "confirmation" and any(
                key in limits and i >= limits[key] for key in exposure_keys(row)):
            issues.setdefault(rid, "previously_exposed")
    return issues
