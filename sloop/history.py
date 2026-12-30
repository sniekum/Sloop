"""Published research history shared by human search and opt-in planner memory."""
from __future__ import annotations

import gzip
import hashlib
import json
import re
import tarfile
import threading
from collections import Counter
from pathlib import Path

from . import config as cfg
from .util import Paths, clip_words, jsonl_dicts, load_json, save_json, strip_markers


def must_fix_items(report: str) -> list:
    """Keep a wrapped objection together, including indented supporting evidence."""
    items, current = [], []
    active = False
    for line in report.splitlines():
        raw = line.strip()
        plain = raw.replace("**", "")
        if not active:
            header = re.match(r"^(?:#{1,4}\s*)?MUST\s+FIX\b\s*:?\s*", plain, re.I)
            if not header:
                continue
            active = True
            raw = plain[header.end():].strip()
        elif re.match(r"^(?:#{1,6}\s|(?:SHOULD\s+FIX|NOTES?|SUGGESTED\s+NEXT|FOR\s+THE\s+HUMAN|"
                      r"RECORD|VERDICT|STATUS|ASSESSMENT|LESSON_CANDIDATE)\s*(?::|$)|[~\x60]{3})", plain, re.I):
            break
        if not raw or not strip_markers(raw) or re.match(r"^\W*(?:CLAIM|FINDING|CAPABILITY|MILESTONE)_", raw):
            continue
        # "None. All checks passed" can be followed by a numbered explanation.
        if not items and not current and re.match(r"^(?:[-*+] )?(?:none\b|n/a\b|resolved\b)", raw.replace("**", ""), re.I):
            return []
        bullet = re.match(r"^(?:[-*+]|\d+[.)])\s+", raw)
        if bullet:
            if current:
                items.append(" ".join(current))
            current = []
            raw = raw[bullet.end():]
        current.append(raw)
    if current:
        items.append(" ".join(current))
    return [x for x in items if not re.match(r"^(?:none\b|n/a\b|resolved\b|[-–—]$)", x.strip("* "), re.I)]


def review_excerpts(report: str) -> list:
    return [clip_words(x, 800) for x in must_fix_items(report)[:6]]


def corrected_steps(report: str) -> list:
    """An OK is insufficient. Require an explicit reference to the earlier objection."""
    return [int(n) for n in re.findall(
        r"(?im)^(?:#+\s*)?(?:\*\*)?step[ -]+(\d{1,8})\s+must\s+fix(?:\*\*)?\s*[:—-]\s*"
        r"(?:handled|resolved|addressed|fixed)\b", report)[:8]]


def event_key(e):
    if e.get("kind") == "swarm":
        return (e.get("run"), e.get("team"), f"{e.get('swarm_id')}-r{e.get('round', 1)}")
    return (e.get("run"), e.get("team"), e.get("step"))


def result_ids(event):
    """Older Feed entries embedded run previews. Use their IDs for joins, never their copied values."""
    for item in event.get("results") or []:
        key = item.get("id") if isinstance(item, dict) else item
        if key:
            yield str(key)


class Timeline:
    """Resolve recorded rollbacks once. A broken marker cannot authorize erasing any history."""

    def __init__(self, rows):
        self.current, self.displaced, self.warnings = [], set(), {}
        self.refs, seen = [], Counter()
        for i, e in enumerate(rows):
            kind, run = e.get("kind"), e.get("run")
            # Old feeds predate publication IDs. Distinguish repeated step numbers after a rollback
            # and keep the same anchors when later events arrive or unrelated history is imported.
            identity = e.get("event_id") or [e.get(k) for k in (
                "t", "team", "step", "id", "swarm_id", "round", "agent", "eid", "to")]
            key = hashlib.sha256(json.dumps([run, kind, identity]).encode()).hexdigest()[:24]
            seen[key] += 1
            self.refs.append(key if seen[key] == 1 else f"{key}-{seen[key]}")
            if kind in ("step", "checkpoint", "swarm"):
                self.current.append((i, e))
            elif kind == "rollback":
                target = e.get("to")
                matches = [j for j, c in self.current if c.get("kind") == "checkpoint" and
                           c.get("run") == run and c.get("id") == target and
                           (not e.get("to_event") or e["to_event"] == c.get("event_id"))]
                if len(matches) != 1:
                    self.warnings[run] = (f"Rollback marker for checkpoint {target} is missing or ambiguous. "
                                          "History is preserved. Check the feed before relying on this run.")
                    continue
                cut = {n for n, row in self.current if row.get("run") == run and n > matches[0]}
                self.displaced.update(cut)
                self.current = [(n, row) for n, row in self.current if n not in cut]

    def target(self, run, entry):
        if run in self.warnings:
            raise ValueError(self.warnings[run])
        matches = [(n, e) for n, e in self.current if e.get("run") == run and
                   e.get("kind") == "checkpoint" and e.get("id") == entry.get("id")]
        if len(matches) != 1:
            raise ValueError("Checkpoint is missing, ambiguous or displaced by a rollback.")
        n, event = matches[0]
        # Older checkpoints predate event IDs. They still require a unique marker in this run.
        if (not run or entry.get("event_id") != event.get("event_id")
                or (event.get("tag") or entry.get("event_id")) and entry.get("tag") != event.get("tag")
                or event.get("commit") and entry.get("commit") != event["commit"]):
            raise ValueError("The checkpoint event does not match the saved run, tag or commit.")
        return n


def published(p: Paths, events=None, *, timeline=None, state=None) -> list:
    """Chronological eligible events (steps, checkpoints, and finalized swarms). Keep feed ordinal for navigation."""
    if timeline is None:
        timeline = Timeline(jsonl_dicts(p.feed) if events is None else events)
    state = load_json(p.state, {}) if state is None else state
    covered, seen = set(), set()
    out = []
    for i, row in reversed(timeline.current):
        e = dict(row)
        if e.get("run") in timeline.warnings:
            e["timeline_warning"] = timeline.warnings[e.get("run")]
        run, team, n = event_key(e)
        if e["kind"] == "checkpoint":
            covered.add(run)
        elif e["kind"] == "swarm":
            if not (e.get("swarm_id") and e.get("decision")):
                continue
            key = event_key(e)
            if key in seen:
                continue
            seen.add(key)
        else:
            verdicts = e.get("verdicts") or {}
            if not any(v in ("OK", "CHANGES", "OFF_TRACK") for v in verdicts.values()):
                continue
            last = state.get("teams", {}).get(team, {}).get("last_step")
            if not (e.get("finalized") or (run and run in covered) or
                    (run and state.get("run_id") == run and n and last and last >= n)):
                continue
            if event_key(e) in seen:
                continue
            seen.add(event_key(e))
        e.pop("record", None)
        if "results" in e:
            e["results"] = list(result_ids(row))
        e["n"], e["event_ref"] = i, timeline.refs[i]
        out.append(e)
    return out[::-1]


def _stamp(root, path):
    try:
        if path.resolve() != root.resolve() / path.relative_to(root) or not path.is_file():
            return None
        stat = path.stat()
        return [stat.st_size, stat.st_mtime_ns]
    except (OSError, ValueError, RuntimeError):
        return None


def _sources(p, current):
    """Yield only known layouts. Old archives lack run IDs, so require unique slots."""
    def steps(root, run, team):
        for f in root.glob("steps/*/review-*.md"):
            if _REPORT.fullmatch(str(f.relative_to(root))):
                yield f, run, team
    yield from steps(p.root, current, cfg.LEAD)
    for root in (p.root / "teams").glob("t[0-9]*"):
        if re.fullmatch(r"t\d+", root.name):
            yield from steps(root / cfg.LOOP, current, root.name)
            for f in (root / cfg.LOOP / "archive").glob("steps-*.tar.gz"):
                yield f, current, root.name
    for f in p.archive.glob("steps-*.tar.gz"):
        yield f, None, cfg.LEAD
    for f in p.archive.glob("team-t*"):
        match = re.fullmatch(r"team-(t\d+)-\d+(?:-\d+)?(?:--([\w.-]+?))?(?:\.tar\.gz)?", f.name)
        if match:
            team, run = match.groups()
            if f.name.endswith(".tar.gz"):
                yield f, run, team
            elif run:
                for sub in f.glob("steps-*.tar.gz"):
                    yield sub, run, team
    for root in p.archive.glob("run-*"):
        run = root.name[4:]
        yield from steps(root, run, cfg.LEAD)
        for f in root.glob("files*.tar.gz"):
            yield f, run, cfg.LEAD


_REPORT = re.compile(r"(?:(t\d+)/)?steps/(\d+)/review-(bugs|science)\.md")
_MAX_REPORT = 512 * 1024
_MAX_BYTES = 32 * 1024 * 1024
_IMPORT_LOCK = threading.Lock()


class _Budget:
    """Bound decompression too, including skipped entries and extended headers."""
    def __init__(self, src):
        self.src = src
        self.left = _MAX_BYTES

    def read(self, n):
        data = self.src.read(min(n, self.left + 1))
        self.left -= len(data)
        if self.left < 0:
            raise ValueError("archive too large")
        return data


def _reports(path, team):
    if path.suffix == ".md":
        if path.stat().st_size <= _MAX_REPORT:
            yield "steps/" + path.parent.name + "/" + path.name, path.read_bytes()
        return
    with gzip.open(path, "rb") as stream, tarfile.open(fileobj=_Budget(stream), mode="r|") as tf:
        for i, member in enumerate(tf):
            if i >= 3000:
                raise ValueError("too many archive members")
            match = _REPORT.fullmatch(member.name)
            if (match and match[1] in (None, team) and member.isfile() and not member.issparse()
                    and 0 < member.size <= _MAX_REPORT):
                with tf.extractfile(member) as f:
                    yield member.name, f.read(_MAX_REPORT + 1)


def _cache(p):
    return p.root / "recall" / "reviews.json"


def import_reviews(repo: Path) -> dict:
    """Process a bounded batch per request. A changed or moved file gets a fresh pass."""
    p = Paths(repo)
    with _IMPORT_LOCK:
        if any(path.is_symlink() for path in
               (p.root, _cache(p).parent, _cache(p), _cache(p).with_suffix(".tmp"))):
            raise ValueError("Unexpected link in review storage")
        cache = load_json(_cache(p), {})
        updated, skipped, processed, more = {}, 0, 0, False
        current = load_json(p.state, {}).get("run_id")
        wanted = {(e["run"], e["team"], e["step"], r): v for e in published(p)
                  if e.get("kind") == "step" and e.get("run") and not e.get("finalized")
                  for r, v in e.get("verdicts", {}).items() if v in ("CHANGES", "OK")}
        slots = _unique_slots(p)
        for path, run, team in _sources(p, current):
            key = str(path.relative_to(p.root))
            stamp = _stamp(p.root, path)
            if not stamp:
                continue
            if cache.get(key, {}).get("stamp") == stamp and cache[key].get("run") == run:
                updated[key] = cache[key]
                continue
            if processed >= 24:
                more = True
                continue
            processed += 1
            found, fixes = [], []
            try:
                for name, data in _reports(path, team):
                    _, num, role = _REPORT.fullmatch(name).groups()
                    n = int(num)
                    identity = run or slots.get((team, n))
                    expected = wanted.get((identity, team, n, role))
                    if not expected or len(data) > _MAX_REPORT:
                        continue
                    body = data.decode(errors="replace")
                    verdict = re.findall(r"(?im)^\W*VERDICT:\s*(\w+)", body)
                    if not verdict or verdict[-1] != expected:
                        continue
                    if expected == "CHANGES":
                        items = review_excerpts(body)
                        if items:
                            found.append([identity, n, role, items, name])
                    elif corrected_steps(body):
                        fixes.append([identity, n, role, corrected_steps(body)])
            except (OSError, EOFError, ValueError, tarfile.TarError):
                skipped += 1
                found, fixes = [], []
            updated[key] = {"stamp": stamp, "run": run, "team": team, "found": found, "fixes": fixes}
        _cache(p).parent.mkdir(parents=True, exist_ok=True)
        save_json(_cache(p), updated)
        return {"ok": True, "processed": processed, "skipped": skipped, "more": more}


def _unique_slots(p, events=None):
    slots = {}
    for e in (jsonl_dicts(p.feed) if events is None else events):
        if e.get("kind") == "step":
            k = (e.get("team"), e.get("step"))
            slots[k] = e.get("run") if k not in slots else None
    return slots


def reviewed_history(p: Paths, *, events=None, timeline=None, state=None) -> tuple:
    """Join excerpts only to finalized slots. Never infer a run from recency."""
    rows = [e for e in published(p, events, timeline=timeline, state=state) if not e.get("timeline_warning")]
    steps = {event_key(e): e for e in rows if e["kind"] == "step" and e.get("run")}
    candidates, fixes = {}, {}
    cache = load_json(_cache(p), {})
    slots = _unique_slots(p, events) if cache else {}
    for rel, source in cache.items():
        if not isinstance(source, dict) or not source.get("stamp"):
            continue
        if _stamp(p.root, p.root / rel) != source["stamp"]:
            continue
        team = source["team"]
        for run, n, role, items, member in source["found"]:
            if source.get("run") or slots.get((team, n)) == run:
                candidates.setdefault((run, team, n, role), []).append((items, rel + " / " + member))
        for run, n, role, earlier in source["fixes"]:
            if source.get("run") or slots.get((team, n)) == run:
                fixes.setdefault((run, team, n, role), []).append(earlier)
    for (run, team, n), e in steps.items():
        for role, verdict in e["verdicts"].items():
            key = run, team, n, role
            matches = candidates.get(key, [])
            if not e.get("finalized") and verdict == "CHANGES" and len(matches) == 1:
                e.setdefault("objections", {})[role], e.setdefault("review_sources", {})[role] = matches[0]
            earlier = (e.get("corrected") or {}).get(role, [])
            if not e.get("finalized") and len(fixes.get(key, [])) == 1:
                earlier = fixes[key][0]
            for old in earlier:
                prev = steps.get((run, team, old))
                if (verdict == "OK" and prev and prev["n"] < e["n"]
                        and prev["verdicts"].get(role) == "CHANGES"):
                    prev.setdefault("corrections", {})[role] = n
    missing = Counter(e.get("team") for e in rows if e["kind"] == "step"
                      for role, v in e["verdicts"].items() if v == "CHANGES"
                      and not (e.get("objections") or {}).get(role))
    return rows, dict(missing)


def extract_trials(p, rows: dict) -> dict:
    """Shared results.jsonl trial extractor for learning.py and skills._facts().
    Matches unambiguous reviewed result IDs, preserving hypothesis, expected, metrics, notes,
    and corrects_id / superseded_by lineage."""
    from .record import result_supersession
    from .util import clip_words

    linked = {key for e in rows.values() for key in e.get("results") or []}
    try:
        regular = p.results.resolve() == p.repo.resolve() / p.results.relative_to(p.repo)
    except (OSError, ValueError):
        regular = False
    snapshot = getattr(rows, "snapshot", None) if regular else None
    registry = snapshot.rows if snapshot else jsonl_dicts(p.results) if regular else []
    sup = snapshot.sup if snapshot else result_supersession(registry)
    results = {r["id"]: r for r in registry if isinstance(r.get("id"), str) and r["id"] in linked}
    trials = {}
    for key in linked:
        state = sup["status"](key)
        r = (results.get(key) or {}) if state in ("current", "corrected", "disputed") else {}
        trial = {
            k: clip_words(r[k] if isinstance(r[k], str) else json.dumps(r[k], ensure_ascii=False, separators=(",", ":")), 260)
            for k in ("hypothesis", "expected", "metrics", "notes", "corrects_id", "step") if k in r
        }
        if not r:
            trial["unavailable"] = True
        if state == "disputed":
            trial["disputed"] = True
        if state == "corrected":
            successor = sup["superseded_by"][key]
            trial["superseded_by"] = successor if successor in linked else "unreviewed correction"
        trials[key] = dict(trial, id=key)
    return trials
