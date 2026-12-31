"""The Timeline is a reading view of published events. Its prose never certifies a result."""
from __future__ import annotations

import re

from . import comparisons
from .evidence import EvidenceSnapshot
from .summary_util import stable_hash, summary_sentence
from .util import clip_words, load_json, step_gist

# Bound editorial inputs, not the length of a chapter. A chapter can span windows.
WINDOW = 10
TEXT = ("title", "story", "arc", "overview")


def _entry(e, snapshot):
    ref = e["event_ref"]
    summary = str(e.get("summary") or e.get("digest") or e.get("goal") or e.get("decision") or "").strip()
    verdicts = e.get("verdicts") or {}
    outstanding = [role for role, v in verdicts.items()
                   if v in ("CHANGES", "OFF_TRACK") and role not in (e.get("corrections") or {})]
    results = [rid for rid in e.get("results") or () if snapshot.status(rid) == "current"
               and snapshot.owners.get(rid, {}).get("event_ref") == ref]
    return dict(ref=ref, run=e.get("run"), t=e.get("t"), kind=e["kind"], team=e.get("team"),
                step=e.get("step"), checkpoint=e.get("id"), mode=e.get("mode"), status=e.get("status"),
                capabilities=e.get("capabilities") or [], launch_step=e.get("launch_step"),
                headline=_headline(summary),
                summary=summary if len(summary) <= 2400 else summary[:2400].rsplit(" ", 1)[0] + "…",
                objections=outstanding, partial=e["kind"] == "step" and not all(
                    verdicts.get(r) in ("OK", "CHANGES", "OFF_TRACK") for r in ("bugs", "science")),
                changed=len(results) != len(e.get("results") or []), results=results)


def _measurements(row, snapshot):
    # Never borrow a later baseline or imply that a reviewer signed off on a different step.
    candidate = [dict(snapshot.results[rid], id=rid, evidence_status="current", review_status="reviewed")
                 for rid in row["results"] if snapshot.reviews[rid] == "reviewed"]
    picked = comparisons.select(candidate, 3, (r["id"] for r in candidate if r["id"] in snapshot.linked))
    arms = []
    for r in picked:
        values = comparisons.compact_arm(r)
        if not values.get("metrics"):
            continue
        arm = {k: values[k] for k in ("arm", "is_baseline", "split", "mode", "primary_metric",
               "metric_direction", "unit", "denominator", "eligible", "metrics") if k in values}
        # A shared step alone says nothing about whether two arms may be compared.
        if r.get("comparison_group") and r.get("primary_metric"):
            arm["basis"] = stable_hash(comparisons.basis(r))
        arms.append(arm)
    return arms


def _window(batch, previous, snapshot):
    rows, records = [], []
    for i, e in enumerate(batch, 1):
        row = _entry(e, snapshot)
        rows.append(row)
        record = {k: v for k, v in row.items() if k not in ("ref", "results", "run", "t", "headline") and v is not None}
        record["position"] = i
        record["summary"] = clip_words(row["summary"], 850)
        record["source"] = stable_hash([row["ref"], row["summary"],
                                        [snapshot.signature(r) for r in e.get("results") or []]])
        if row["results"]:
            record["measurements"] = _measurements(row, snapshot)
        if row["objections"]:
            excerpts = e.get("objections") or {}
            record["concern"] = clip_words(" ".join(
                note for role in row["objections"] for note in excerpts.get(role, []) if isinstance(note, str)), 400)
        if e.get("science_note"):
            record["review"] = clip_words(e["science_note"], 300)
        records.append(record)
    return rows, {"events": records, "preceding": clip_words(previous["summary"], 300) if previous else ""}


def _windows(snapshot):
    batch, previous = [], None
    for e in snapshot.events:
        if batch and (e.get("run") != batch[-1].get("run") or len(batch) == WINDOW):
            rows, src = _window(batch, previous, snapshot)
            yield rows, src, previous
            previous = rows[-1] if rows[-1]["run"] == e.get("run") else None
            batch = []
        batch.append(e)
    if batch:
        rows, src = _window(batch, previous, snapshot)
        yield rows, src, previous


def sources(snapshot):
    return [("story:" + rows[0]["ref"], "story", src, "Timeline in time order. Use preceding context only for continuity.")
            for rows, src, _ in _windows(snapshot) if any(r["summary"] for r in rows)]


_NUMBER = re.compile(r"(?<!\w)[-−+]?\d+(?:[,.]\d+)*%?")


def clean(src, raw):
    """Require a complete ordered partition. Check numbers against each passage's own material."""
    parts = raw.get("chapters") if isinstance(raw, dict) else None
    if not isinstance(parts, list) or not parts:
        return None
    last, out = 0, []
    for part in parts:
        if not isinstance(part, dict):
            return None
        n = part.get("start")
        if type(n) is not int or not last < n <= len(src["events"]) or (not last and n != 1):
            return None
        if any(not isinstance(part.get(k, ""), str) for k in TEXT):
            return None
        row = {k: " ".join(part.get(k, "").split()) for k in TEXT}
        if any(re.search(r"(?:…|\.{3})$", row[k]) for k in ("title", "arc")):
            return None
        if not row["story"] or bool(row["arc"]) != bool(row["overview"]):
            return None
        if not row["title"] and (last or row["arc"] or not src["preceding"]):
            return None
        out.append(dict(row, start=n))
        last = n
    for part, group in _ranges(out, src["events"]):
        facts = " ".join(e.get(k, "") for e in group for k in ("summary", "review", "concern"))
        values = (v for e in group for arm in e.get("measurements", [])
                  for v in arm["metrics"].values())
        facts += " " + " ".join(map(str, values))
        text = " ".join(part[k] for k in TEXT)
        if set(_NUMBER.findall(text)) - set(_NUMBER.findall(facts)):
            return None
    return {"chapters": out}


def _ranges(parts, events):
    for i, part in enumerate(parts):
        end = parts[i+1]["start"]-1 if i+1 < len(parts) else len(events)
        yield part, events[part["start"]-1:end]


def _headline(text):
    # The outline can clamp visually. The reading pane needs the whole sentence.
    line = step_gist(text)
    title = summary_sentence(line, len(line)) or line
    return "" if re.search(r"(?:…|\.{3})$", title) else title


def _reports(batch):
    # A checkpoint closes a provisional group. Never invent an interpretation of the reports.
    group = []
    for i, e in enumerate(batch, 1):
        group.append(e)
        if e["kind"] == "checkpoint" or i == len(batch):
            title = next((x["headline"] for x in reversed(group) if x["headline"]), "")
            yield dict(title=title or "Research activity", story="", arc="", overview=""), group
            group = []


def prior_chapters(src, item):
    """Allow only the last chapter to change when new reports extend an approved window."""
    n = item.get("event_count")
    if type(n) is not int or not 0 < n < len(src["events"]) or (item.get("review") or {}).get("pass") is not True:
        return []
    prefix = dict(src, events=src["events"][:n])
    if stable_hash(prefix) != item.get("src"):
        return []
    return (clean(prefix, item.get("plain")) or {}).get("chapters", [])


def revise(src, raw, prior):
    proposal = clean(src, raw)
    if proposal and len(prior) > 1:
        # Keep the start of the open chapter too, otherwise the last closed range would move.
        parts = proposal["chapters"]
        if len(parts) < len(prior) or parts[len(prior)-1]["start"] != prior[-1]["start"]:
            return None
        parts[:len(prior)-1] = prior[:-1]
    return proposal


def _passages(batch, src, item):
    # A new arrival does not hide the approved prefix. Edits, displaced events and changed
    # measurements invalidate it even if step numbers and the text of the reports match.
    n = item.get("event_count", len(batch))
    if (item.get("review") or {}).get("pass") is True and type(n) is int and 0 < n <= len(batch):
        prefix = dict(src, events=src["events"][:n])
        approved = clean(prefix, item.get("plain")) if item.get("src") == stable_hash(prefix) else None
        if approved:
            yield from _ranges(approved["chapters"], batch[:n])
            batch = batch[n:]
    yield from _reports(batch)


def view(repo, *, snapshot=None, included=None):
    """Exports only include passages whose entire input is in the public snapshot."""
    snapshot = snapshot or EvidenceSnapshot(repo)
    items = load_json(snapshot.p.root / "plain.json", {}).get("items") or {}
    arcs, old, jobs = [], [], {}
    for batch, src, previous in _windows(snapshot):
        item = items.get("story:" + batch[0]["ref"]) or {}
        if included is None:
            old.append(0 if (item.get("review") or {}).get("pass") and item.get("src") == stable_hash(src)
                       else len(str(src).encode("utf8")))
        if included is not None:
            visible = [e for e in batch if e["ref"] in included]
            if len(visible) != len(batch) or (previous and previous["ref"] not in included):
                item = {}
            batch = visible
        for row in batch:
            if row["kind"] == "step":
                key = row["run"], row["team"]
                launch = jobs.get((*key, row.get("launch_step")))
                if launch:
                    row["launch_ref"] = launch["ref"]
                    launch["result_ref"] = row["ref"]
                jobs[(*key, row["step"])] = row
        for part, rows in _passages(batch, src, item):
            if not arcs or part["arc"] or rows[0]["run"] != arcs[-1]["run"]:
                arcs.append(dict(title=part["arc"], overview=part["overview"], ref=rows[0]["ref"],
                                 run=rows[0]["run"], chapters=[]))
            chapters = arcs[-1]["chapters"]
            if part["title"] or not chapters or not chapters[-1]["paragraphs"]:
                chapters.append(dict(title=part["title"] or rows[0]["headline"] or "Research activity",
                                     ref=rows[0]["ref"], events=[], paragraphs=[]))
            chapter = chapters[-1]
            chapter["events"].extend(rows)
            if part["story"]:
                chapter["paragraphs"].append(part["story"])
    earlier = [size for size in reversed(old[:-2]) if size]
    return dict(arcs=arcs, backlog=len(earlier), batch_bytes=sum(earlier[:2]), warning=" ".join(snapshot.timeline.warnings.values()))
