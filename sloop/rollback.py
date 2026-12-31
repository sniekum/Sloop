"""Preserve known defects and prior exposure in the existing, append-only Feed."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
from pathlib import Path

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


def destination(p, target, displaced):
    """A pre-conversion checkpoint supplies code and evidence, never the old planning contract.

    Prepare a child of the target privately before touching any checkout. Carry only approved
    specifications, the frozen legacy reference and the conversion receipt. Current claims,
    independent sign-offs, measurements and hypotheses must not travel back with them.
    """
    receipts = [d for d in displaced if d.get("kind") == "objective_conversion" and d.get("by") == "human"]
    if not receipts:
        return target
    from .gitops import git, git_ok
    decisions = str(p.decisions.relative_to(p.repo))
    prior = git(p.repo, "show", target + ":" + decisions) if git_ok(p.repo, "cat-file", "-e", target + ":" + decisions) else ""
    history = (prior + "\n" if prior else "") + json.dumps(receipts[-1]) + "\n"
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, GIT_INDEX_FILE=str(Path(tmp) / "index"))
        def prepare(*args, text=None):
            proc = subprocess.run(["git", *args], cwd=p.repo, input=text, text=True, env=env, capture_output=True)
            if proc.returncode:
                raise RuntimeError(proc.stderr.strip() or "Could not retain approved standards for rollback.")
            return proc.stdout.strip()
        prepare("read-tree", target)
        for path in (p.objective, p.capabilities, p.milestones):
            name = str(path.relative_to(p.repo))
            if path.is_symlink():
                raise RuntimeError(f"Cannot carry a linked specification through rollback: {name}")
            if path.is_file():
                if not git_ok(p.repo, "cat-file", "-e", "HEAD:" + name):
                    raise RuntimeError(f"Commit the approved specification before rollback: {name}")
                prepare("restore", "--source=HEAD", "--staged", "--", name)
            else:
                prepare("update-index", "--force-remove", "--", name)
        blob = prepare("hash-object", "-w", "--stdin", text=history)
        prepare("update-index", "--add", "--cacheinfo", "100644", blob, decisions)
        return prepare("commit-tree", prepare("write-tree"), "-p", target, "-m",
                       "Sloop: retain approved research standards across rollback")
