"""Preview and pin an explicit range of published work for the existing summary job."""
from __future__ import annotations

from collections import Counter
import json
import re

from . import narrative, record
from .evidence import EvidenceSnapshot
from .summary_util import stable_hash
from .util import load_json, sock_path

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


def failure_reason(item):
    review = item.get("review") or {}
    text = " ".join(str(item.get("failure") or review.get("notes") or "").split()).lower()
    for category, pattern in (
        ("Missing source", r"missing (source|report|input)|unavailable evidence"),
        ("Length", r"too long|\d+ words|word (?:limit|count|cap)|length|over the limit"),
        ("Language", r"jargon|acronym|hyphen|unexplained|clarity|shorthand"),
        ("Format", r"field|format|array|chapter title|return ordered|event position"),
        ("Evidence", r"unsupported number|inaccurate|contradict|exposure|scope|citation"),
    ):
        if re.search(pattern, text):
            return category
    return "Evidence" if review.get("accurate") is False else "Other review issue"


def live_due(paths):
    job = load_json(paths.state, {}).get("report_pending") or {}
    return bool(job.get("plain") and job.get("stage") == "plain" and not job.get("canceled")
                and sock_path(paths.repo).exists())


def select(snapshot, rv, sources, items, start, end, mode, context):
    """Only send whole comparisons, and never use future events to finish an open window."""
    if mode not in ("both", "story"):
        raise ValueError("Choose Story or Story and Experiments.")
    events = _range(snapshot, start, end)
    ids = {str(rid) for event in events for rid in event.get("results", [])}
    refs = {e["event_ref"]: i for i, e in enumerate(events)}
    groups = record.experiment_groups(rv.get("experiments", []))
    selected, counts, pinned, reasons = [], Counter(), [], Counter()
    coverage = Counter()
    for key, kind, src, _ in sources:
        if kind == "research":
            prior = items.get(key) or {}
            current = prior.get("src") == stable_hash(src) and (prior.get("review") or {}).get("pass")
            coverage["current" if current else "changed" if prior else "missing"] += 1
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
        same = narrative.matches(src, item.get("src")) if kind == "story" else item.get("src") == digest
        if same and item.get("plain") and (item.get("review") or {}).get("pass") is True:
            counts["current"] += 1
            continue
        failed = (kind == "story" and narrative.matches(src, item.get("failed_src"))) or item.get("failed_src") == digest or (same and (item.get("review") or {}).get("pass") is False)
        if failed:
            reasons[failure_reason(item)] += 1
        elif kind == "story" and narrative.prior_chapters(src, item):
            counts["partial"] += 1
        counts["failed" if failed else "changed" if item else "missing"] += 1
        counts[kind] += 1
        selected.append((key, kind, src, label))
    counts["disputed"] = sum(snapshot.status(rid) == "disputed" for rid in ids)
    counts["unavailable"] = sum(snapshot.status(rid) not in ("current", "disputed") for rid in ids)
    counts["missing_reviews"] = sum(
        e["kind"] == "step" and any((e.get("verdicts") or {}).get(role) not in ("OK", "CHANGES", "OFF_TRACK")
                                   for role in ("bugs", "science")) for e in events)
    counts["review_gaps"] = sum(1 for event in events if event["kind"] == "step"
                                for role, v in event.get("verdicts", {}).items()
                                if v == "CHANGES" and not (event.get("objections") or {}).get(role))
    digest = stable_hash([list(refs), pinned, context])
    pending = stable_hash([s[0] for s in selected])
    scope = f"history:{start}:{end}:{mode}:{digest}:{pending}"
    selected.sort(key=lambda s: s[1] == "story")
    return selected, dict(scope=scope, failure_reasons=dict(reasons), research=dict(coverage), events=len(events), counts=dict(counts),
                          size=len(json.dumps(selected, ensure_ascii=False, separators=(",", ":")).encode()))


def review_context(repo, rv, writer, reviewer):
    from . import plain
    return [writer["name"], reviewer["name"], bool(plain.cfg.PLAIN_COLD_READ),
            plain._context(repo, rv), plain.REWRITES, stable_hash(plain._plain_rules())]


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
    context = review_context(repo, rv, writer, reviewer)
    todo, preview = select(snap, rv, sources, items, start, end, mode, context)
    chunks = plain.summary_chunks(todo, ordered=True)
    return dict(preview, writer=writer["name"], reviewer=reviewer["name"],
                calls=len(chunks)*(2 + cold), max_calls=len(chunks)*(3 + cold + 3*plain.REWRITES))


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


def _link_candidates(rv, groups, slides):
    """Suggest where to read a test. Neither a slide nor a legacy stage certifies it."""
    caps = {c["id"]: c for c in rv.get("capabilities", []) if c["status"] != "dropped"}
    questions = {q["id"]: q for q in rv.get("questions", []) if not q.get("suspended")}
    by_ref = {}
    for slide, targets in (slides.get("links") or {}).items():
        for target in targets:
            for cid in caps:
                if "part:" + cid in targets:
                    by_ref.setdefault(target, {})[cid] = f"Slide {slide} in version {slides.get('v', 0)}"
    for group, rows in groups.items():
        if not rows or not all(r.get("review_status") == "reviewed" and r.get("evidence_status") == "current"
                               for r in rows):
            continue
        linked = {cid for r in rows for cid in r.get("capabilities", [])}
        reasons = {}
        for r in rows:
            for cid, c in caps.items():
                if r.get("milestone") in (c.get("milestones") or []):
                    reasons.setdefault(cid, "Historical association with " + r["milestone"])
            for qid in r.get("questions", []):
                q = questions.get(qid, {})
                for cid in q.get("capabilities", []):
                    reasons[cid] = "Related question · " + q.get("question", qid)
                reasons.update(by_ref.get("q:" + qid, {}))
            for claim in r.get("claims", []):
                if claim["status"] == "supported":
                    reasons.update(by_ref.get("claim:" + claim["id"], {}))
            reasons.update(by_ref.get("result:" + r["id"], {}))
        for cid, why in reasons.items():
            if cid not in caps or cid in linked:
                continue
            cap = caps[cid]
            pin = stable_hash([cid, cap["name"], cap.get("idea"), group, why,
                               sorted((r["id"], r.get("metrics")) for r in rows)])
            yield dict(pin=pin, group=group, part=cid, name=cap["name"], why=why,
                       result=rows[0]["id"], step=rows[0].get("step"),
                       test=(rv.get("experiment_reports", {}).get(group) or {}).get("headline")
                            or rows[0].get("hypothesis") or rows[0]["id"])


def attach_links(rv, cache):
    """Private presentation overlay. Deliberately absent from controller and agent inputs."""
    pins = set(cache.get("reading_links") or ())
    if pins:
        choices = _link_candidates(rv, record.experiment_groups(rv["experiments"]), rv.get("slide_nav", {}))
        rv["reading_links"] = [c for c in choices if c["pin"] in pins]


def review_links(repo, start, end, choices=None):
    from . import plain, slides
    from .summary_util import advisory_lock
    from .util import save_json
    cache = plain.plain_file(repo)
    with advisory_lock(cache):
        snap = EvidenceSnapshot(repo)
        refs = {e["event_ref"] for e in _range(snap, start, end)}
        rv = record.record_view(repo, snapshot=snap)
        groups = {k: rows for k, rows in record.experiment_groups(rv.get("experiments", [])).items()
                  if all((snap.owners.get(r["id"]) or {}).get("event_ref") in refs for r in rows)}
        candidates = list(_link_candidates(rv, groups, slides.latest_navigation(repo)))
        store = load_json(cache, {})
        saved = set(store.get("reading_links", []))
        if choices is None:
            return dict(links=[dict(c, selected=c["pin"] in saved) for c in candidates])
        valid = {c["pin"] for c in candidates}
        if not isinstance(choices, dict) or set(choices) != valid or any(type(b) is not bool for b in choices.values()):
            raise ValueError("These associations changed. Preview the range again.")
        selected = {k for k, value in choices.items() if value}
        store["reading_links"] = sorted((saved - valid) | selected)
        save_json(cache, store)
        return dict(saved=len(selected))


def story_events(snapshot, key, length):
    first = next(i for i, e in enumerate(snapshot.events) if "story:" + e["event_ref"] == key)
    return snapshot.events[first:first+length]


def version(item):
    return {k: item[k] for k in ("plain", "review", "t", "model", "reviewer", "src", "pins", "event_count", "refs")
            if k in item}


def previous_version(repo, key, restore=None):
    """One generation of private undo. Never restore an invalidated summary."""
    from . import plain
    from .summary_util import advisory_lock
    from .util import save_json
    cache = plain.plain_file(repo)
    with advisory_lock(cache):
        store = load_json(cache, {})
        current = (store.get("items") or {}).get(key) or {}
        old = current.get("previous") or {}
        if not old.get("plain") or (old.get("review") or {}).get("pass") is not True:
            raise ValueError("No earlier reviewed version is available.")
        snap = EvidenceSnapshot(repo)
        story = key.startswith("story:")
        sources = narrative.sources(snap) if story else plain.all_sources(record.record_view(repo, snapshot=snap), [key])
        src = next((s for k, kind, s, _ in sources if k == key and kind in ("story", "experiment")), None)
        if not src:
            raise ValueError("The original sources have moved or been removed.")
        if story:
            refs = old.get("refs", [])
            if refs and refs != [e["event_ref"] for e in story_events(snap, key, len(refs))]:
                raise ValueError("The original sequence of events changed.")
        valid = bool(narrative.matches(src, old["src"]) and narrative.clean(src, old["plain"])) if story else (
            old["src"] == stable_hash(src))
        token = stable_hash([key, current, src]) if valid else ""
        if restore is None:
            plain_text = ([c["story"] for c in old["plain"]["chapters"]] if story else
                          [old["plain"][k] for k in plain.FIELDS["experiment"]])
            return dict(text=plain_text, date=old.get("t"), token=token)
        if not token or restore != token:
            raise ValueError("Sources or wording changed. Preview the earlier version again.")
        store["items"][key] = dict(old, previous=version(current))
        save_json(cache, store)
        return dict(restored=True)
