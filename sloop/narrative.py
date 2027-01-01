"""The Timeline is a reading view of published events. Its prose never certifies a result."""
from __future__ import annotations

import re

from . import comparisons
from .evidence import EvidenceSnapshot
from .summary_util import stable_hash, summary_sentence
from .util import clip_words, jsonl_dicts, load_json, step_gist, read_text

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
    from .record import result_lineage_head
    replacements = [result_lineage_head(r, snapshot.sup) for r in e.get("results") or []
                    if snapshot.status(r) == "corrected"]
    return dict(ref=ref, replacements=[k for k in replacements if snapshot.status(k) == "current"], run=e.get("run"), t=e.get("t"), kind=e["kind"], team=e.get("team"),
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
    # Keep the old three-item prefix readable, then supply the same contrasting
    # examples the table shows. Group within this step only, never across dates.
    if len(candidate) > len(picked):
        groups = {}
        for r in candidate:
            if r.get("comparison_group") and r.get("primary_metric"):
                groups.setdefault(stable_hash(comparisons.basis(r)), []).append(r)
        seen = {r["id"] for r in picked}
        for group in sorted(groups.values(), key=len, reverse=True):
            if len(group) < 2:
                continue
            for r in group:
                r.setdefault("run", "")
                r.setdefault("is_baseline", False)
                r["key_evidence"] = r["id"] in snapshot.linked
                r["_comparison"] = True
            comparisons._mark_best_feasible(group)
            for r in comparisons.table_sample(group):
                if r["id"] not in seen and len(picked) < 9:
                    picked.append(r)
                    seen.add(r["id"])
    arms = []
    for r in picked:
        values = comparisons.compact_arm(r)
        if not values.get("metrics"):
            continue
        arm = {k: values[k] for k in ("arm", "is_baseline", "split", "mode", "primary_metric",
               "metric_direction", "unit", "denominator", "eligible", "metrics", "comparison_role",
               "paired_metrics", "comparison_limits", "budget", "ranking_unknown") if k in values}
        arm["result"] = r["id"]
        if r.get("units"):
            arm["units"] = r["units"]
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
        record = {k: v for k, v in row.items() if k not in ("ref", "results", "run", "t", "headline", "replacements") and v is not None}
        record["position"] = i
        record["summary"] = clip_words(row["summary"], 850)
        record["source"] = stable_hash([row["ref"], row["summary"],
                                        [snapshot.signature(r) for r in e.get("results") or []]])
        if row["results"]:
            record["measurements"] = _measurements(row, snapshot)
            omitted = len(row["results"]) - len(record["measurements"])
            if omitted:
                record["results_not_shown"] = omitted
        assignment = e.get("assignment") or {}
        if assignment.get("kind") == "expected" and assignment.get("excerpt"):
            record["predicted_before_launch"] = clip_words(str(assignment["excerpt"]), 400)
        if e["kind"] == "checkpoint":
            if e.get("strategy_changed"):
                record["strategy_changed"] = True  # The public digest carries the reason. Never copy notebook text.
            verdict = (e.get("plan_critique") or {}).get("outcome")
            if verdict in ("accepted", "revised", "revised_partial", "overruled", "skipped", "unchanged", "approved"):
                record["critic_outcome"] = verdict
            if e.get("plan") in ("CONTINUE", "CHECK_IN", "COMPLETE"):
                record["adopted"] = e["plan"]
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


def matches(src, digest):
    if not digest or stable_hash(src) == digest:
        return bool(digest)
    # Read pre-citation summaries while the original event and measurement
    # signatures still match. Never grant new citations to old prose.
    events = []
    for row in src["events"]:
        event = {k: v for k, v in row.items() if k not in ("predicted_before_launch", "critic_outcome", "adopted", "results_not_shown")}
        if "measurements" in row:
            event["measurements"] = [{k: v for k, v in m.items() if k not in ("result", "units", "ranking_unknown")}
                                     for m in row["measurements"][:3]]
        events.append(event)
    return stable_hash(dict(src, events=events)) == digest


def sources(snapshot):
    return [("story:" + rows[0]["ref"], "story", src, "Timeline in time order. Use preceding context only for continuity.")
            for rows, src, _ in _windows(snapshot) if any(r["summary"] for r in rows)]


_NUMBER = re.compile(r"(?<!\w)[-−+]?\d+(?:[,.]\d+)*%?")


_SMALL = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split()


def _numbers(text):
    words = set(re.findall(r"\b[a-z]+\b", text.lower()))
    return set(_NUMBER.findall(text)) | {str(n) for n, word in enumerate(_SMALL) if word in words}


_RATIO_RE = re.compile(r"(?i)\b(\d+(?:\.\d+)?)\s*(?:of|out of|/)\s*(\d+(?:\.\d+)?)\b")


def _pct_forms(ratio):
    pct = ratio * 100.0
    out = {f"{round(pct)}%", f"{pct:.1f}%"}
    if pct.is_integer():
        out.add(f"{int(pct)}%")
    if f"{pct:.1f}".endswith(".0"):
        out.add(f"{int(round(pct))}%")
    return out


def _derived_percentages(fact_text, group):
    out = set()
    for event in group:
        for arm in event.get("measurements", []):
            denom = arm.get("denominator")
            denom_num = float(denom) if isinstance(denom, (int, float)) and denom > 0 else None
            for v in (arm.get("metrics") or {}).values():
                if isinstance(v, bool) or not isinstance(v, (int, float)):
                    continue
                if 0.0 <= v <= 1.0:
                    out.update(_pct_forms(float(v)))
                if denom_num and 0.0 <= v <= denom_num:
                    out.update(_pct_forms(float(v) / denom_num))
    for a_s, b_s in _RATIO_RE.findall(fact_text):
        try:
            a, b = float(a_s), float(b_s)
        except ValueError:
            continue
        if b > 0 and 0.0 <= a <= b:
            out.update(_pct_forms(a / b))
    return out


def _unsupported(text, group, preceding):
    # Identifiers do not license using a step number as a measured score.
    ids = {str(e[k]) for e in group for k in ("step", "checkpoint") if k in e}
    text = re.sub(r"(?i)\b(?:step|checkpoint)\s+(\d+)\b",
                  lambda m: "" if m[1] in ids else m[0], text)
    facts = [preceding]
    for event in group:
        facts.extend(event.get(k, "") for k in ("summary", "review", "concern", "predicted_before_launch"))
        for arm in event.get("measurements", []):
            facts.extend(str(v) for v in arm["metrics"].values())
            facts.extend(str(arm[k]) for k in ("denominator", "budget", "comparison_limits") if k in arm)
    fact_text = " ".join(facts)
    allowed = _numbers(fact_text) | _derived_percentages(fact_text, group)
    return sorted(set(_NUMBER.findall(text)) - allowed)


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
        citations = part.get("citations", [])
        if not isinstance(citations, list) or len(citations) > 12:
            return reject("Supply at most twelve result citations per passage.")
        if citations:
            row["citations"] = citations
        if part.get("continue_run") is True and not last and not row["arc"]:
            row["continue_run"] = True
        out.append(dict(row, start=n))
        last = n
    for part, group in _ranges(out, src["events"]):
        for citation in part.get("citations", []):
            if not isinstance(citation, dict) or set(citation) != {"position", "result", "metric", "value", "unit"}:
                return reject("Each citation needs position, result, metric, value and unit.")
            metric = citation["metric"]
            arm = next((r for e in group if type(citation["position"]) is int and e.get("position") == citation["position"]
                        for r in e.get("measurements", []) if r.get("result") and r["result"] == citation["result"]), None)
            if not arm or not isinstance(metric, str) or metric not in arm["metrics"]:
                return reject("Cite a supplied result and metric within this passage.")
            units = arm.get("units")
            unit = (units.get(metric) if isinstance(units, dict) else "") or (
                arm.get("unit") if arm.get("primary_metric") == metric else "") or ""
            if type(citation["value"]) not in (int, float) or citation["value"] != arm["metrics"][metric] or citation["unit"] != unit:
                return reject("Copy the exact measurement and unit for each citation.")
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
        if current[0] not in wanted:
            continue
        key, _, src, _ = previous
        item = items.get(key) or {}
        if (item.get("review") or {}).get("pass") is not True or not matches(src, item.get("src")):
            continue
        checked = clean(src, item.get("plain"))
        if checked:
            part = checked["chapters"][-1]
            overview = next((p["overview"] for p in reversed(checked["chapters"]) if p["overview"]), "")
            boundary = "New run. " if not current[2]["preceding"] else ""
            notes[current[0]] = boundary + clip_words(" ".join((overview, part["title"], part["story"])), 650)
    return notes


def prior_chapters(src, item):
    """Allow only the last chapter to change when new reports extend an approved window."""
    n = item.get("event_count")
    if type(n) is not int or not 0 < n < len(src["events"]) or (item.get("review") or {}).get("pass") is not True:
        return []
    prefix = dict(src, events=src["events"][:n])
    if not matches(prefix, item.get("src")):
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


def pins(src, plain):
    """A change in one closed passage need not erase its unaffected neighbors."""
    return [stable_hash([part, rows, src["preceding"] if part.get("uses_preceding") else ""])
            for part, rows in _ranges(plain["chapters"], src["events"])]


def _passages(batch, src, item):
    # A new arrival does not hide the approved prefix. Edits, displaced events and changed
    # measurements invalidate it even if step numbers and the text of the reports match.
    n = item.get("event_count", len(batch))
    if (item.get("review") or {}).get("pass") is True and type(n) is int and 0 < n <= len(batch):
        prefix = dict(src, events=src["events"][:n])
        approved = clean(prefix, item.get("plain")) if matches(prefix, item.get("src")) else None
        if approved:
            yield from _ranges(approved["chapters"], batch[:n])
            batch = batch[n:]
        elif item.get("pins") and item.get("refs") == [e["ref"] for e in batch[:n]]:
            plain = item.get("plain") or {}
            parts = plain.get("chapters") or []
            if parts and len(parts) == len(item["pins"]):
                for saved, actual, (part, group) in zip(item["pins"], pins(prefix, plain), _ranges(parts, batch[:n])):
                    if saved == actual:
                        yield part, group
                    else:
                        group[0]["changed"] = True
                        group[0]["earlier"] = dict(date=item.get("t"), account=part["story"])
                        yield from _reports(group)
                batch = batch[n:]
    yield from _reports(batch)


def _comparison_label(r: dict, step) -> str:
    """Short, readable label for one comparison group inside a multi-comparison step."""
    parts = []
    for raw in (r.get("comparison_group"), r.get("target"), r.get("split")):
        s = re.sub(r"^(?:d\d+[-_]|m\d+[-_]|t\d+[-_]|s\d+[-_])+", "", str(raw or ""), flags=re.I)
        if step:
            s = re.sub(rf"^(?:step[-_]?)?{re.escape(str(step))}[-_]?", "", s, flags=re.I)
        s = re.sub(r"[_-]+", " ", s).strip()
        if s and not any(s.lower() in p.lower() for p in parts):
            parts.append(s[0].upper() + s[1:])
    return " · ".join(parts[:2])


def _human_pivots(snapshot, included):
    """Extract substantive human decisions (planner check-in answers, proposal decisions, goal edits)
    for chronological surfacing in Story. Never export private answers into offline snapshots."""
    out = []
    for e in jsonl_dicts(snapshot.p.feed):
        kind = e.get("kind")
        t = e.get("t")
        if not isinstance(t, (int, float)):
            continue
        if kind == "answer":
            if included is not None or e.get("agent") != "planner":
                continue
            ans = " ".join(str(e.get("answer") or "").split()).strip()
            if not ans or re.match(r"^(?:ok|yes|no|continue|proceed)\.?$", ans, re.I):
                continue
            qid = str(e.get("id") or "").strip()
            out.append({
                "kind": "answer", "id": qid, "t": float(t),
                "label": f"Check-in decision ({qid})" if qid else "Check-in decision",
                "summary": clip_words(ans, 260),
            })
        elif kind == "proposal_decided":
            pid = str(e.get("id") or "").strip()
            verdict = "approved" if e.get("approved") else "rejected"
            why = " ".join(str(e.get("why") or "").split()).strip()
            out.append({
                "kind": "proposal_decided", "id": pid, "t": float(t),
                "label": f"Proposal {pid} {verdict}" if pid else f"Proposal {verdict}",
                "summary": clip_words(why, 220) if why else f"Human {verdict} proposed record changes.",
            })
        elif kind == "human_change":
            if included is not None:
                continue
            what = " ".join(str(e.get("summary") or e.get("why") or "").split()).strip()
            if what:
                out.append({
                    "kind": "human_change", "id": str(e.get("eid") or ""), "t": float(t),
                    "label": "Project direction updated",
                    "summary": clip_words(what, 240),
                })
    out.sort(key=lambda x: x["t"])
    return out


def _attach_pivots(arcs, pivots):
    if not pivots:
        return
    all_chapters = [c for a in arcs for c in a["chapters"] if c.get("events")]
    if not all_chapters:
        return
    spans = []
    for c in all_chapters:
        ts = [float(e["t"]) for e in c["events"] if isinstance(e.get("t"), (int, float))]
        if ts:
            spans.append((min(ts), max(ts), c))
    if not spans:
        return
    for piv in pivots:
        pt = piv["t"]
        target = None
        for lo, hi, c in spans:
            if lo <= pt <= hi:
                target = c
                break
        if target is None:
            for lo, hi, c in spans:
                if pt < lo:
                    target = c
                    break
        if target is None and pt >= spans[-1][1]:
            target = spans[-1][2]
        if target is not None:
            target.setdefault("decisions", []).append(piv)


def view(repo, *, snapshot=None, included=None):
    """Exports only include passages whose entire input is in the public snapshot."""
    snapshot = snapshot or EvidenceSnapshot(repo)
    store = load_json(snapshot.p.root / "plain.json", {})
    items = store.get("items") or {}
    from .record import parse_capabilities
    caps = {c["id"]: c["name"] for c in parse_capabilities(read_text(snapshot.p.capabilities))
            if c["status"] != "dropped"}
    arcs, old, jobs, ranges = [], [], {}, []
    for batch, src, previous in _windows(snapshot):
        item = items.get("story:" + batch[0]["ref"]) or {}
        if included is None:
            if item.get("previous"):
                batch[0]["previous_key"] = "story:" + batch[0]["ref"]
            current = (item.get("review") or {}).get("pass") and matches(src, item.get("src"))
            old.append(0 if current else len(str(src).encode("utf8")))
            # A manual pass can deliberately end inside this window. A later
            # arrival must not hide its failure or silently enlarge a retry.
            failed = item.get("failed_src")
            n = next((i for i in range(len(batch), 0, -1) if matches(
                dict(src, events=src["events"][:i]), failed)), 0) if failed and not current else 0
            partial = not current and bool(prior_chapters(src, item))
            ranges.append(dict(first=batch[0]["ref"], last=batch[-1]["ref"], count=len(batch),
                               state="current" if current else "failed" if n else "partial" if partial else
                                     "changed" if item else "missing",
                               retry_end=batch[n-1]["ref"] if n else "",
                               reason=(item.get("failure") or "No reason was saved. Retry this batch.") if n else ""))
        if included is not None:
            visible = [e for e in batch if e["ref"] in included]
            for row in visible:
                row["replacements"] = [r for r in row["replacements"]
                                       if (snapshot.owners.get(r) or {}).get("event_ref") in included]
            if len(visible) != len(batch) or (previous and previous["ref"] not in included):
                item = {}
            item = {k: v for k, v in item.items() if k != "pins"}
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
                multi = [ids for ids in groups.values() if len(ids) > 1]
                row["comparisons"] = [ids[0] for ids in multi]
                if len(multi) > 1:
                    labels = {}
                    for ids in multi:
                        lbl = _comparison_label(snapshot.results[ids[0]], row.get("step"))
                        if lbl:
                            labels[ids[0]] = lbl
                    if labels:
                        row["comparison_labels"] = labels
                key = row["run"], row["team"]
                launch = jobs.get((*key, row.get("launch_step")))
                if launch:
                    row["launch_ref"] = launch["ref"]
                    launch["result_ref"] = row["ref"]
                jobs[(*key, row["step"])] = row
        for part, rows in _passages(batch, src, item):
            if not arcs or part["arc"] or (rows[0]["run"] != arcs[-1]["run"] and
                    not (part.get("continue_run") and arcs[-1]["chapters"][-1]["paragraphs"])):

                arcs.append(dict(title=part["arc"], overview=part["overview"], ref=rows[0]["ref"],
                                 run=rows[0]["run"], chapters=[]))
            if rows[0]["run"] != arcs[-1]["run"]:
                rows[0]["restart"] = True
                arcs[-1]["run"] = rows[0]["run"]
            chapters = arcs[-1]["chapters"]
            if part["title"] or not chapters or not chapters[-1]["paragraphs"]:
                chapters.append(dict(title=part["title"] or rows[0]["headline"] or "Research activity",
                                     ref=rows[0]["ref"], events=[], paragraphs=[]))
            chapter = chapters[-1]
            chapter["events"].extend(rows)
            if part["story"]:
                chapter["paragraphs"].append(part["story"])
                chapter.setdefault("citations", []).append(part.get("citations", []))
                chapter.setdefault("sources", []).append([r["ref"] for r in rows])
    _attach_pivots(arcs, _human_pivots(snapshot, included))
    earlier = [size for size in reversed(old[:-2]) if size]
    from .slides_story import outline_state_file, storyline_eras
    storyline = load_json(snapshot.p.slides / "storyline.json", {})
    main_point = str(storyline.get("main_point") or "").strip() if isinstance(storyline, dict) else ""
    eras = storyline_eras(storyline) if isinstance(storyline, dict) else []
    outline_st = load_json(outline_state_file(snapshot.p.repo), {}) or {}
    return dict(
        arcs=arcs, eras=eras, ranges=ranges,
        update=store.get("history_update") if included is None else None,
        capabilities=caps, main_point=main_point,
        outline_t=float(outline_st.get("t") or 0),
        backlog=len(earlier), batch_bytes=sum(earlier[:2]),
        warning=" ".join(snapshot.timeline.warnings.values()),
    )
