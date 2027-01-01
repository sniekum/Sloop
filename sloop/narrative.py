"""The Timeline is a reading view of published events. Its prose never certifies a result."""
from __future__ import annotations

import re

from . import comparisons
from .evidence import EvidenceSnapshot
from .summary_util import stable_hash, summary_sentence
from .util import clip_words, load_json, step_gist, read_text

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
               "metric_direction", "unit", "denominator", "eligible", "metrics", "comparison_role",
               "paired_metrics", "comparison_limits", "budget") if k in values}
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
        if any(not (e.get("objections") or {}).get(role) for role in row["objections"]):
            row["missing_reason"] = True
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


_SMALL = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split()


def _numbers(text):
    words = set(re.findall(r"\b[a-z]+\b", text.lower()))
    return set(_NUMBER.findall(text)) | {str(n) for n, word in enumerate(_SMALL) if word in words}


def _unsupported(text, group, preceding):
    # Identifiers do not license using a step number as a measured score.
    ids = {str(e[k]) for e in group for k in ("step", "checkpoint") if k in e}
    text = re.sub(r"(?i)\b(?:step|checkpoint)\s+(\d+)\b",
                  lambda m: "" if m[1] in ids else m[0], text)
    facts = [preceding]
    for event in group:
        facts.extend(event.get(k, "") for k in ("summary", "review", "concern"))
        for arm in event.get("measurements", []):
            facts.extend(str(v) for v in arm["metrics"].values())
            facts.extend(str(arm[k]) for k in ("denominator", "budget", "comparison_limits") if k in arm)
    return sorted(set(_NUMBER.findall(text)) - _numbers(" ".join(facts)))


def clean(src, raw, errors=None):
    """Require a complete ordered partition. Report the first actionable failure."""
    def reject(reason):
        if errors is not None:
            errors.append(reason)
        return None

    parts = raw.get("chapters") if isinstance(raw, dict) else None
    if not isinstance(parts, list) or not parts:
        return reject("Return a nonempty chapters array.")
    last, out = 0, []
    for part in parts:
        if not isinstance(part, dict):
            return reject("Each chapter must be an object.")
        n = part.get("start")
        if type(n) is not int or not last < n <= len(src["events"]) or (not last and n != 1):
            return reject("Start with event position 1 and increase positions in order within this batch.")
        if any(not isinstance(part.get(k, ""), str) for k in TEXT):
            return reject("Use plain strings for title, story, arc and overview.")
        row = {k: " ".join(part.get(k, "").split()) for k in TEXT}
        if any(re.search(r"(?:…|\.{3})$", row[k]) for k in ("title", "arc")):
            return reject(f"Finish the title at event {n} without an ellipsis.")
        if not row["story"] or bool(row["arc"]) != bool(row["overview"]):
            return reject(f"Supply a story at event {n}. A new arc needs both title and overview.")
        if not row["title"] and (last or row["arc"] or not src["preceding"]):
            return reject(f"Supply a chapter title at event {n}.")
        if part.get("uses_preceding") is True:
            if last or not src.get("preceding"):
                return reject("Only the first passage may cite a supplied preceding report.")
            row["uses_preceding"] = True
        out.append(dict(row, start=n))
        last = n
    for part, group in _ranges(out, src["events"]):
        text = " ".join(part[k] for k in TEXT)
        missing = _unsupported(text, group, src["preceding"] if part.get("uses_preceding") else "")
        if missing:
            return reject(f"Passage starting at {part['start']} uses unsupported numbers: {', '.join(missing)[:90]}. "
                          "Use the measures and denominators supplied for these events.")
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


def continuity(sources, items, wanted):
    """A prior reviewed paragraph helps with transitions. It cannot license a number
    or change a later source hash. Never read beyond the selected history range.
    """
    notes = {}
    for previous, current in zip(sources, sources[1:]):
        if current[0] not in wanted or not current[2]["preceding"]:
            continue
        key, _, src, _ = previous
        item = items.get(key) or {}
        if (item.get("review") or {}).get("pass") is not True or item.get("src") != stable_hash(src):
            continue
        checked = clean(src, item.get("plain"))
        if checked:
            part = checked["chapters"][-1]
            notes[current[0]] = clip_words(" ".join(part[k] for k in ("arc", "title", "story") if part[k]), 500)
    return notes


def prior_chapters(src, item):
    """Allow only the last chapter to change when new reports extend an approved window."""
    n = item.get("event_count")
    if type(n) is not int or not 0 < n < len(src["events"]) or (item.get("review") or {}).get("pass") is not True:
        return []
    prefix = dict(src, events=src["events"][:n])
    if stable_hash(prefix) != item.get("src"):
        return []
    return (clean(prefix, item.get("plain")) or {}).get("chapters", [])


def revise(src, raw, prior, errors=None):
    proposal = clean(src, raw, errors)
    if proposal and len(prior) > 1:
        # Keep the start of the open chapter too, otherwise the last closed range would move.
        parts = proposal["chapters"]
        if len(parts) < len(prior) or parts[len(prior)-1]["start"] != prior[-1]["start"]:
            if errors is not None:
                errors.append("Keep the start positions of earlier chapters, including the last open chapter.")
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
    from .record import parse_capabilities
    caps = {c["id"]: c["name"] for c in parse_capabilities(read_text(snapshot.p.capabilities))
            if c["status"] != "dropped"}
    arcs, old, jobs, ranges = [], [], {}, []
    for batch, src, previous in _windows(snapshot):
        item = items.get("story:" + batch[0]["ref"]) or {}
        if included is None:
            digest = stable_hash(src)
            current = (item.get("review") or {}).get("pass") and item.get("src") == digest
            old.append(0 if current else len(str(src).encode("utf8")))
            # A manual pass can deliberately end inside this window. A later
            # arrival must not hide its failure or silently enlarge a retry.
            failed = item.get("failed_src")
            n = next((i for i in range(len(batch), 0, -1) if failed == stable_hash(
                dict(src, events=src["events"][:i]))), 0) if failed and not current else 0
            partial = not current and bool(prior_chapters(src, item))
            ranges.append(dict(first=batch[0]["ref"], last=batch[-1]["ref"], count=len(batch),
                               state="current" if current else "failed" if n else "partial" if partial else
                                     "changed" if item else "missing",
                               retry_end=batch[n-1]["ref"] if n else "",
                               reason=(item.get("failure") or "No reason was saved. Retry this batch.") if n else ""))
        if included is not None:
            visible = [e for e in batch if e["ref"] in included]
            if len(visible) != len(batch) or (previous and previous["ref"] not in included):
                item = {}
            batch = visible
        for row in batch:
            if row["kind"] == "step":
                # A single explicit comparison is a better destination than the
                # first result (which might just record costs). Never guess among groups.
                groups = {}
                for rid in row["results"]:
                    r = snapshot.results[rid]
                    if r.get("comparison_group"):
                        groups.setdefault(stable_hash(comparisons.basis(r)), []).append(rid)
                row["comparisons"] = [ids[0] for ids in groups.values() if len(ids) > 1]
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
                chapter.setdefault("sources", []).append([r["ref"] for r in rows])
    earlier = [size for size in reversed(old[:-2]) if size]
    return dict(arcs=arcs, ranges=ranges, capabilities=caps, backlog=len(earlier), batch_bytes=sum(earlier[:2]), warning=" ".join(snapshot.timeline.warnings.values()))
