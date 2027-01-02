"""One read-only evidence view per request. Never reuse it across writes or requests."""
from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from functools import cached_property
from pathlib import Path

from . import history, record, rollback
from .util import Paths, jsonl_dicts, load_json, read_text


def matches(row, event):
    """An ID alone cannot transfer a verdict across teams, runs, or a job's wake-up."""
    for key in ("run", "team"):
        if row.get(key) and row[key] != event.get(key):
            return False
    if row.get("swarm"):
        return (event.get("kind") == "swarm" and row["swarm"] == event.get("swarm_id")
                and row.get("swarm_round") == event.get("round", 1))
    return event.get("kind", "step") == "step" and (not row.get("step") or
              row["step"] in (event.get("step"), event.get("launch_step")))


def _review(event, row):
    if event["kind"] == "swarm":
        return "disputed" if row.get("swarm_slot") in (event.get("disqualified") or []) else "explorer"
    verdicts = event.get("verdicts") or {}
    corrected = event.get("corrections") or {}
    outcomes = [verdicts.get(k) if k not in corrected else "OK" for k in ("bugs", "science")]
    if "CHANGES" in outcomes or "OFF_TRACK" in outcomes:
        return "disputed"
    return "reviewed" if outcomes == ["OK", "OK"] else "awaiting"


class EvidenceSnapshot:
    """File reads are scoped to this instance. The stored verdict and current reliability are separate."""

    def __init__(self, p, *, feed=None, state=None, rows=None):
        self.p = p if isinstance(p, Paths) else Paths(Path(p))
        self.rows = rows if rows is not None else jsonl_dicts(self.p.results)
        self.feed = feed if feed is not None else jsonl_dicts(self.p.feed)
        self.state = state if state is not None else load_json(self.p.state, {})
        self.timeline = history.Timeline(self.feed)
        self.events, self.missing = history.reviewed_history(
            self.p, events=self.feed, timeline=self.timeline, state=self.state)
        self.results = {str(r["id"]): r for r in self.rows if r.get("id") is not None}
        counts = Counter(str(r["id"]) for r in self.rows if r.get("id") is not None)
        self.duplicates = {k for k, n in counts.items() if n > 1}
        self.original = record.result_supersession(self.rows)
        self.issues = rollback.exclusions(self.feed, self.rows, self.timeline)
        self.owners, self.reviews = {}, {}
        self._resolve_reviews()
        self.files, self.registrations = {}, {}
        self._registrations()
        self.sup = dict(self.original, status=self.status, signature=self.signature)

    @cached_property
    def claims(self):
        return jsonl_dicts(self.p.claims)

    @cached_property
    def hypotheses(self):
        return jsonl_dicts(self.p.hypotheses)

    @cached_property
    def entries(self):
        from .knowledge import load_entries
        return load_entries(self.p)

    @cached_property
    def decisions(self):
        return jsonl_dicts(self.p.decisions)

    @cached_property
    def notebook(self):
        return read_text(self.p.notebook)

    @cached_property
    def instructions(self):
        from . import research_plan
        return research_plan.instructions(self.p)

    @cached_property
    def progress(self):
        return load_json(self.p.progress, {})

    @cached_property
    def pending(self):
        return load_json(self.p.pending, {}).get("events", [])

    @cached_property
    def linked(self):
        refs = {r for h in self.hypotheses for t in h.get("transitions", []) for r in t.get("evidence_ids") or []}
        refs.update(e.get("ref") for c in self.claims for e in c.get("evidence", []) if e.get("kind") == "result")
        return {rid for rid in refs if rid}

    @cached_property
    def changes(self):
        return {rid for rid in self.results if self.status(rid) != "current" or rid in self.sup["corrects"]}

    def _resolve_reviews(self):
        refs = defaultdict(list)
        for event in self.events:
            if event["kind"] in ("step", "swarm"):
                for key in event.get("results") or []:
                    refs[str(key)].append(event)
        for rid, row in self.results.items():
            owners = [e for e in refs[rid] if matches(row, e)]
            if rid in self.duplicates or len(owners) > 1:
                self.issues.setdefault(rid, "ambiguous")
            elif len(owners) == 1:
                event = owners[0]
                self.owners[rid] = event
                self.reviews[rid] = _review(event, row)
                if self.reviews[rid] == "disputed":
                    self.issues.setdefault(rid, "disputed")
            elif refs[rid]:
                self.issues.setdefault(rid, "unverified_owner")

    def _registration_root(self, row):
        """Only rely on an isolated checkout for its own active, unmerged work."""
        tid = row.get("team")
        t = self.state.get("teams", {}).get(tid) or {}
        wd = t.get("workdir")
        stage = (self.state.get("checkpoint") or {}).get("stage")
        owner = self.owners.get(str(row["id"])) or {}
        in_turn = t.get("step") and row.get("step") in (t["step"], t.get("launch_step") or t["step"])
        # A result can predate the step that reviewed it when the team woke up from a long job.
        unmerged = stage in (None, "merge") and owner.get("step") in (t.get("cp_steps") or [])
        if (row.get("run") and row["run"] == self.state.get("run_id") and t.get("active")
                and wd and wd != "." and tid and (in_turn or unmerged)):
            path = self.p.root / "teams" / str(tid)
            if (path == self.p.repo / wd and path.resolve() == path.absolute()
                    and path.parent == self.p.root / "teams" and path.is_dir()):
                return path
        return self.p.repo

    def _registrations(self):
        # A path is suspect if any pin at that location changed. Do not let a later pin mask a rewrite.
        locations, changed = {}, set()
        for rid, r in self.results.items():
            reg = str(r.get("registration") or "").strip()
            if not reg or not record.is_registration_path(reg):
                self.registrations[rid] = "unverified" if reg else "none"
                continue
            key = self._registration_root(r), str(Path(reg.replace("\\", "/")))
            if key not in self.files:
                self.files[key] = record.registration_file_hash(*key)[1]
            locations[rid] = key
            pin = r.get("registration_sha256")
            if (pin and pin != self.files[key]) or r.get("registration_verified") == "post_launch_modified":
                changed.add(key)
        for rid, key in locations.items():
            r = self.results[rid]
            if not self.files[key]:
                value = "missing"
            elif key in changed:
                value = "changed"
            elif (r.get("mode") == "confirmation" and r.get("registration_sha256")
                  and record.registration_precedes_test(r)
                  and all(str(r.get(k) or "").strip() for k in ("hypothesis", "expected"))):
                value = "verified"
            else:
                value = "unverified"
            if r.get("mode") == "confirmation" and value in ("changed", "missing"):
                self.issues.setdefault(rid, "registration_" + value)
            self.registrations[rid] = value

    def registered(self, rid, external=()):
        r = self.results.get(str(rid), {})
        return self.status(rid) == "current" and (
            self.registrations.get(rid) == "verified" or
            (rid in external and not record.is_registration_path(r.get("registration"))
             and record._preregistered(r, external=True)))

    def status(self, rid):
        base = self.original["status"](rid)
        return self.issues.get(str(rid), base) if base == "current" else base

    def signature(self, rid):
        """Pin the measurement, provenance and review state, without copying the data into every consumer."""
        e = self.owners.get(rid) or {}
        fields = [self.results.get(rid), self.status(rid), self.registrations.get(rid),
                  self.reviews.get(rid), e.get("verdicts"), e.get("objections"), e.get("corrections")]
        return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()
