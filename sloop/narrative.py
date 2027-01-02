"""The Timeline is a reading view of published events. Its prose never certifies a result."""
from __future__ import annotations

import math
import re

from . import comparisons
from .evidence import EvidenceSnapshot
from .summary_util import stable_hash, summary_sentence
from .util import (assignment_source, clip_words, directive_plain_text, jsonl_dicts,
                   load_json, step_gist, read_text)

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


def _purposes(snapshot):
    """Resolve the public assignment once, never private instructions or a reused filename."""
    runs, cache, purposes = {}, {}, {}
    for e in snapshot.events:
        if e.get("kind") == "step":
            runs.setdefault((e.get("directive"), e.get("team")), set()).add(e.get("run"))
    for e in snapshot.events:
        d, team = e.get("directive"), e.get("team")
        name = f"{d}-{team}.md"
        if e["kind"] != "step" or not re.fullmatch(r"D\d+-t\d+\.md", name):
            continue
        pinned = e.get("assignment") or {}
        digest = pinned.get("sha256")
        if pinned.get("file", name) != name:
            continue
        if (name, digest) not in cache:
            path = snapshot.p.directives / name
            text = ""
            if digest:
                text = assignment_source(snapshot.p.repo, name, digest).get("text", "")
            elif len(runs[d, team]) == 1 and not path.is_symlink() and not path.parent.is_symlink():
                text = read_text(path)
            plain = directive_plain_text(text)
            if plain:
                summary = plain["summary"]
                if len(summary) > 385:
                    plain["summary"] = summary_sentence(summary, 385)
            cache[name, digest] = plain
        if cache[name, digest]:
            purposes[e["event_ref"]] = cache[name, digest]
    return purposes


def _work_key(e):
    stream = e.get("workstream") or e.get("directive")
    if e["kind"] == "step" and stream and e.get("team"):
        return e.get("run"), e["team"], stream


def _window(batch, previous, snapshot, purposes=None):
    rows, records = [], []
    seen, earlier = {}, {}
    for i, e in enumerate(batch, 1):
        row = _entry(e, snapshot)
        rows.append(row)
        record = {k: v for k, v in row.items() if k not in ("ref", "results", "run", "t", "headline", "replacements") and v is not None}
        record["position"] = i
        if thread := _work_key(e):
            if thread in earlier:
                record["follows_position"] = earlier[thread]
            earlier[thread] = i
        if purpose := (purposes or {}).get(row["ref"]):
            row["purpose"] = purpose
            key = (e.get("team"), e.get("directive"))
            if key in seen:
                record["purpose_at"] = seen[key]
            else:
                record["purpose"] = purpose
                seen[key] = i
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
    purposes = _purposes(snapshot)
    for e in snapshot.events:
        if batch and (e.get("run") != batch[-1].get("run") or len(batch) == WINDOW):
            rows, src = _window(batch, previous, snapshot, purposes)
            yield rows, src, previous
            previous = rows[-1] if rows[-1]["run"] == e.get("run") else None
            batch = []
        batch.append(e)
    if batch:
        rows, src = _window(batch, previous, snapshot, purposes)
        yield rows, src, previous


def _without_purpose(src):
    return dict(src, events=[{k: v for k, v in e.items() if k not in ("purpose", "purpose_at", "follows_position")}
                             for e in src["events"]])


def matches(src, digest):
    if not digest or stable_hash(src) == digest:
        return bool(digest)
    # Preserve prose approved before we supplied public assignment context.
    src = _without_purpose(src)
    if stable_hash(src) == digest:
        return True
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


def _norm_num(tok):
    """Canonicalize thousands commas, Unicode minus, and trailing .0 for numeric comparison."""
    s = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", str(tok or "")).replace("−", "-")
    pct = "%" if s.endswith("%") else ""
    body = s[:-1] if pct else s
    if "." in body:
        body = body.rstrip("0").rstrip(".")
    return body + pct


def _numbers(text):
    words = set(re.findall(r"\b[a-z]+\b", text.lower()))
    return {_norm_num(n) for n in _NUMBER.findall(text)} | {str(n) for n, word in enumerate(_SMALL) if word in words}


_RATIO_RE = re.compile(r"(?i)\b(\d+(?:\.\d+)?)\s*(?:of|out of|/)\s*(\d+(?:\.\d+)?)\b")


def _pct_forms(ratio):
    pct = ratio * 100.0
    out = {f"{round(pct)}%", f"{pct:.1f}%"}
    if pct.is_integer():
        out.add(f"{int(pct)}%")
    if f"{pct:.1f}".endswith(".0"):
        out.add(f"{int(round(pct))}%")
    return out


_EXACT_PCT_UNIT_RE = re.compile(r"(?i)(?:%|percent)")
_PROP_UNIT_RE = re.compile(r"(?i)(?:ratio|fraction|proportion|rate|share)")
_NON_PCT_UNIT_RE = re.compile(r"(?i)(?:^|[\s/_-])(?:s|sec|secs|second|seconds|ms|msec|min|minute|minutes|hr|hour|hours|usd|dollar|dollars|\$|byte|bytes|kb|mb|gb|token|tokens|step|steps|epoch|epochs|layer|layers|head|heads|param|params|logit|logits|nat|nats|bit|bits|deg)(?:$|[\s/_-])")
_NON_PCT_NAME_RE = re.compile(r"(?i)(?:^|_)(?:s|sec|secs|second|seconds|elapsed|wall|runtime|time|latency|duration|ms|msec|usd|cost|bytes|size|tokens|steps|epochs|seed|lr|loss|kl|mse|mae|rmse|norm|logit|logits|entropy|temp|temperature|layers|heads|params|dim|rank|memory|mem|calls|requests|forwards|queries|exit|returncode)(?:$|_)")
_PCT_NAME_RE = re.compile(r"(?i)(?:^|_)(?:acc|accuracy|rate|ratio|frac|fraction|prop|proportion|share|pct|percent|precision|recall|f1|auc|fidelity|agreement|coverage|prob|probability|pass|win|hit|match|success|error)(?:$|_)")
_COUNT_NAME_RE = re.compile(r"(?i)(?:^|_)(?:n|num|count|hits|hit|pass|passed|passes|correct|stays|stay|flips|flip|switches|switch|solved|wins|win|success|successes|matches|match|matched|recovered|found|valid|ok|true|total|kept|blocked|vetoes|admissions|errors|failures|fails|misses|score)(?:$|_)")


def _derived_percentages(fact_text, group):
    out = set()
    for event in group:
        for arm in event.get("measurements", []):
            denom = arm.get("denominator")
            denom_num = float(denom) if isinstance(denom, (int, float)) and not isinstance(denom, bool) and denom > 1 else None
            units_map = arm.get("units") if isinstance(arm.get("units"), dict) else {}
            prim = str(arm.get("primary_metric") or "").strip()
            prim_unit = str(arm.get("unit") or "")
            paired = set(arm.get("paired_metrics") or []) if isinstance(arm.get("paired_metrics"), list) else set()
            limits = set((arm.get("comparison_limits") or {}).keys()) if isinstance(arm.get("comparison_limits"), dict) else set()
            metrics = arm.get("metrics") or {}
            num_keys = [k for k, val in metrics.items() if not isinstance(val, bool) and isinstance(val, (int, float))]
            for mk, v in metrics.items():
                if isinstance(v, bool) or not isinstance(v, (int, float)):
                    continue
                mk_s = str(mk)
                m_unit = str(units_map.get(mk) or (prim_unit if mk == prim else "") or "").strip()
                # Case A: value is already reported on a percentage scale (e.g. unit="%")
                if _EXACT_PCT_UNIT_RE.search(m_unit):
                    if 0.0 <= float(v) <= 100.0:
                        out.update(_pct_forms(float(v) / 100.0))
                    continue
                # Never derive percentages from time, cost, bytes, losses, logits, counts of calls/steps, etc.
                if _NON_PCT_UNIT_RE.search(m_unit) or _NON_PCT_NAME_RE.search(mk_s):
                    continue
                # Case B: true [0, 1] proportion (checked BEFORE denominator so accuracy=0.75 yields 75%, never 0.8%)
                if 0.0 <= float(v) <= 1.0:
                    if _PROP_UNIT_RE.search(m_unit):
                        out.update(_pct_forms(float(v)))
                        continue
                    if isinstance(v, float) and 0.0 < v < 1.0 and _PCT_NAME_RE.search(mk_s):
                        out.update(_pct_forms(float(v)))
                        continue
                    if denom_num is None and isinstance(v, float) and _PCT_NAME_RE.search(mk_s):
                        out.update(_pct_forms(float(v)))
                        continue
                # Case C: integer count tied to this arm's denominator (> 1)
                if denom_num is not None and (isinstance(v, int) or (isinstance(v, float) and v.is_integer())):
                    if 0.0 <= float(v) <= denom_num:
                        tied = (mk_s == prim or mk_s in paired or mk_s in limits) if prim else (
                            bool(_COUNT_NAME_RE.search(mk_s)) or len(num_keys) == 1
                        )
                        if tied:
                            out.update(_pct_forms(float(v) / denom_num))
    for a_s, b_s in _RATIO_RE.findall(fact_text):
        try:
            a, b = float(a_s), float(b_s)
        except ValueError:
            continue
        if b > 0 and 0.0 <= a <= b:
            out.update(_pct_forms(a / b))
    return out


_MODEL_TAG_RE = re.compile(r"\b[A-Za-z][A-Za-z0-9]*-\d+(?:\.\d+)?\b")


def _unsupported(text, group, preceding):
    # Identifiers do not license using a step number or arm name (like C40) as a measured score.
    ids = {str(e[k]) for e in group for k in ("step", "checkpoint") if k in e}
    text = re.sub(r"(?i)\b(?:step|checkpoint)\s+(\d+)\b",
                  lambda m: "" if m[1] in ids else m[0], text)
    text = _MODEL_TAG_RE.sub("", text)
    facts = [preceding]
    for event in group:
        facts.extend(event.get(k, "") for k in ("summary", "review", "concern", "predicted_before_launch"))
        for arm in event.get("measurements", []):
            facts.extend(str(v) for v in arm["metrics"].values())
            facts.extend(str(arm[k]) for k in ("denominator", "budget", "comparison_limits") if k in arm)
    fact_text = " ".join(facts)
    allowed = _numbers(fact_text) | {_norm_num(p) for p in _derived_percentages(fact_text, group)}
    return sorted({n for n in _NUMBER.findall(text) if _norm_num(n) not in allowed})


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
        if not row["title"] and (row["arc"] or (not last and not src["preceding"])):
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
            raw_v = arm["metrics"][metric]
            c_val = citation["value"]
            c_unit = "" if citation["unit"] is None else citation["unit"]
            val_ok = (type(c_val) in (int, float) and type(raw_v) in (int, float)
                      and (c_val == raw_v or math.isclose(float(c_val), float(raw_v), rel_tol=1e-6, abs_tol=1e-9)))
            # When the record declares a unit, require an exact match. When the record omits a unit,
            # clear harmless descriptive labels rather than inventing a unit or failing the whole batch.
            bad_pct_label = (not unit and isinstance(c_unit, str)
                             and ("%" in c_unit or "percent" in c_unit.lower())
                             and type(raw_v) in (int, float) and float(raw_v) > 1.0)
            unit_ok = (c_unit == unit) if unit else (isinstance(c_unit, str) and not bad_pct_label)
            if not val_ok or not unit_ok:
                return reject(
                    f"Citation at position {citation['position']} ({citation['result']} · {metric}) "
                    f"must use exact value={raw_v!r} and unit={unit!r} (got value={c_val!r}, unit={c_unit!r})."
                )
            citation["value"] = raw_v
            citation["unit"] = unit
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
            titles = {x["purpose"]["title"] for x in group if x.get("purpose")}
            title = next(iter(titles)) if len(titles) == 1 else ""
            if len(title) > 98 or title.endswith(("…", "...")):
                title = ""
            if not title:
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
                legacy = pins(_without_purpose(prefix), plain)
                for saved, actual, old, (part, group) in zip(item["pins"], pins(prefix, plain), legacy, _ranges(parts, batch[:n])):
                    if saved in (actual, old):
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


def _human_pivots(snapshot, included, published_events=None):
    """Extract substantive human decisions (planner check-in answers, proposal decisions, goal edits)
    for chronological surfacing in Story. In offline snapshots (included is not None), read ONLY
    from already-filtered public events so pending/unapplied or private entries can never leak."""
    if included is not None:
        if not published_events:
            return []
        source_events = [e for e in published_events if e.get("event_ref") in included]
    else:
        source_events = jsonl_dicts(snapshot.p.feed)
    out = []
    for e in source_events:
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
            if included is not None and not any(
                    r.get("outcome") == "applied" for r in (e.get("receipts") or [])):
                continue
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


_MONTH_MAP = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
              "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12}


def _parse_era_date_bounds(text: str):
    """Best-effort calendar (start_ts, end_ts) from an era's date_range string like 'Dec 17 – Dec 20, 2026'."""
    import calendar
    from datetime import datetime, timezone
    s = str(text or "").strip()
    if not s:
        return None
    years = [int(y) for y in re.findall(r"\b(20\d{2})\b", s)]
    parts = re.split(r"\s*[–—-]\s*", s, maxsplit=1)
    def parse_side(part: str, default_year, is_end: bool):
        m = re.search(r"\b(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s*(\d{1,2})?(?:,?\s*(20\d{2}))?", part, re.I)
        if not m:
            return None
        mo = _MONTH_MAP[m.group(1).lower()[:3]]
        yr = int(m.group(3)) if m.group(3) else default_year
        if not yr:
            return None
        if m.group(2):
            day = min(int(m.group(2)), calendar.monthrange(yr, mo)[1])
            dt = datetime(yr, mo, day, 23 if is_end else 0, 59 if is_end else 0, 59 if is_end else 0, tzinfo=timezone.utc)
        else:
            day = calendar.monthrange(yr, mo)[1] if is_end else 1
            dt = datetime(yr, mo, day, 23 if is_end else 0, 59 if is_end else 0, 59 if is_end else 0, tzinfo=timezone.utc)
        return dt.timestamp()
    default_yr = years[-1] if years else None
    lo = parse_side(parts[0], years[0] if years else default_yr, False)
    hi = parse_side(parts[1], years[-1] if years else default_yr, True) if len(parts) > 1 else parse_side(parts[0], default_yr, True)
    if lo is None and hi is None:
        return None
    if lo is None:
        lo = hi - 86400 * 30
    if hi is None:
        hi = lo + 86400 * 30
    return (min(lo, hi), max(lo, hi))


def _bind_eras_to_chapters(eras: list, arcs: list, snapshot) -> list:
    """Connect each historical era to its actual chronological chapters (first_ref, last_ref, chapter_refs)."""
    if not eras:
        return []
    all_ch = [c for a in arcs for c in (a.get("chapters") or []) if c.get("events")]
    if not all_ch:
        return [dict(e, first_ref=e.get("first_ref") or "", last_ref=e.get("last_ref") or "",
                     chapter_refs=[], chapter_count=0, decision_count=0) for e in eras]

    ref_to_idx, res_to_idx, ms_to_idxs, ch_spans = {}, {}, {}, []
    for idx, ch in enumerate(all_ch):
        ref_to_idx[ch["ref"]] = idx
        ts = []
        for ev in ch.get("events") or []:
            ref_to_idx[ev["ref"]] = idx
            if isinstance(ev.get("t"), (int, float)):
                ts.append(float(ev["t"]))
            for rid in ev.get("results") or []:
                res_to_idx.setdefault(str(rid), idx)
                r = snapshot.results.get(str(rid)) or {}
                ms = str(r.get("milestone") or "").upper()
                if ms:
                    ms_to_idxs.setdefault(ms, []).append(idx)
        ch_spans.append((min(ts), max(ts)) if ts else None)

    claim_to_idxs = {}
    for c in snapshot.claims:
        cid = str(c.get("id") or "")
        if not cid:
            continue
        idxs = set()
        for ev in c.get("evidence") or []:
            if ev.get("kind") == "result" and str(ev.get("ref") or "") in res_to_idx:
                idxs.add(res_to_idx[str(ev["ref"])])
        if idxs:
            claim_to_idxs[cid] = idxs

    raw_spans = []
    for era in eras:
        hits = set()
        for rk in ("first_ref", "last_ref"):
            rv = str(era.get(rk) or "").strip()
            if rv in ref_to_idx:
                hits.add(ref_to_idx[rv])
        ev_refs = list(era.get("evidence") or [])
        for b in era.get("beats") or []:
            ev_refs.extend(b.get("evidence") or [])
        for ref in ev_refs:
            s = str(ref or "").strip()
            if s.startswith("result:") and s[7:] in res_to_idx:
                hits.add(res_to_idx[s[7:]])
            elif s.startswith("claim:") and s[6:] in claim_to_idxs:
                hits.update(claim_to_idxs[s[6:]])
            elif s.startswith("milestone:"):
                hits.update(ms_to_idxs.get(s[10:].upper(), ()))
        # Milestone tags like M1–M4 in title / date_range
        tag_text = f"{era.get('date_range') or ''} {era.get('title') or ''}"
        for m in re.finditer(r"\bM(\d+)\s*[–—-]\s*M(\d+)\b", tag_text, re.I):
            a_n, b_n = int(m.group(1)), int(m.group(2))
            for k_n in range(min(a_n, b_n), max(a_n, b_n) + 1):
                hits.update(ms_to_idxs.get(f"M{k_n}", ()))
        for m in re.finditer(r"\b(M\d+)\b", tag_text, re.I):
            hits.update(ms_to_idxs.get(m.group(1).upper(), ()))
        # Calendar date range fallback when evidence/milestones didn't pin it (or to extend coverage)
        bounds = _parse_era_date_bounds(era.get("date_range") or "")
        if bounds:
            b_lo, b_hi = bounds
            for idx, sp in enumerate(ch_spans):
                if sp and sp[1] >= b_lo - 43200 and sp[0] <= b_hi + 43200:
                    hits.add(idx)
        raw_spans.append((min(hits), max(hits)) if hits else None)

    # Enforce monotonic, non-overlapping chronological partitions across matched eras
    resolved = [list(sp) if sp else None for sp in raw_spans]
    n_ch = len(all_ch)
    matched_idxs = [i for i, sp in enumerate(resolved) if sp is not None]
    if matched_idxs:
        # Ensure starts are non-decreasing and resolve overlaps cleanly without unpacking discarded spans.
        last_active_i = matched_idxs[0]
        for pos in range(1, len(matched_idxs)):
            cur_i = matched_idxs[pos]
            p_lo, p_hi = resolved[last_active_i]
            c_lo, c_hi = resolved[cur_i]
            if c_lo <= p_hi:
                if c_hi <= p_lo:
                    resolved[cur_i] = None
                    continue
                cut = max(p_lo + 1, min(c_hi, (p_hi + c_lo) // 2 + 1)) if p_hi > p_lo else min(c_hi, p_hi + 1)
                if p_lo < cut <= c_hi:
                    resolved[last_active_i][1] = cut - 1
                    resolved[cur_i][0] = cut
                    last_active_i = cur_i
                else:
                    resolved[cur_i] = None
            else:
                last_active_i = cur_i
        # Close small gaps between consecutive matched eras so historical chapters stay inside the era hierarchy
        active_idxs = [i for i, sp in enumerate(resolved) if sp is not None]
        if active_idxs:
            if resolved[active_idxs[0]][0] > 0:
                resolved[active_idxs[0]][0] = 0
            for pos in range(len(active_idxs) - 1):
                a_i, b_i = active_idxs[pos], active_idxs[pos + 1]
                if resolved[a_i][1] + 1 < resolved[b_i][0]:
                    resolved[a_i][1] = resolved[b_i][0] - 1
            last_i = active_idxs[-1]
            if eras[last_i].get("status") == "active" and resolved[last_i][1] < n_ch - 1:
                resolved[last_i][1] = n_ch - 1

    out = []
    for era, sp in zip(eras, resolved):
        item = dict(era)
        if sp and 0 <= sp[0] <= sp[1] < n_ch:
            lo, hi = sp
            owned = all_ch[lo:hi + 1]
            item["first_ref"] = owned[0]["ref"]
            item["last_ref"] = owned[-1]["ref"]
            item["chapter_refs"] = [c["ref"] for c in owned]
            item["chapter_count"] = len(owned)
            item["decision_count"] = sum(len(c.get("decisions") or []) for c in owned)
        else:
            item["first_ref"] = str(item.get("first_ref") or "")
            item["last_ref"] = str(item.get("last_ref") or "")
            item["chapter_refs"] = []
            item["chapter_count"] = 0
            item["decision_count"] = 0
        out.append(item)
    return out


def experiment_index(timeline):
    """Navigation only. Use the exact current results of published events, never step numbers."""
    arcs, eras = timeline["arcs"], timeline.get("eras") or []
    chapters = {c["ref"]: c for arc in arcs for c in arc["chapters"]}
    sections, locations = [], {}

    def add(key, title, refs):
        entries = []
        for ref in refs:
            ch = chapters.pop(ref, None)
            if not ch:
                continue
            events = [e for e in ch["events"] if e.get("results")]
            if not events:
                continue
            entries.append(dict(key=ref, title=ch["title"], start=ch["events"][0].get("t"),
                                end=ch["events"][-1].get("t")))
            for event in events:
                for rid in event["results"]:
                    locations[rid] = dict(section=key, chapter=ref, ref=event["ref"], step=event.get("step"))
        if entries:
            sections.append(dict(key=key, title=title, chapters=entries))

    if eras:
        for era in reversed(eras):
            add("era:" + era["id"], era["title"], era["chapter_refs"])
        add("other", "Other chapters", list(chapters))
    else:
        for arc in reversed(arcs):
            add("arc:" + arc["ref"], arc["title"] or "Research progress", [c["ref"] for c in arc["chapters"]])
    return sections, locations


def view(repo, *, snapshot=None, included=None, published_events=None):
    """Exports only include passages whose entire input is in the public snapshot."""
    snapshot = snapshot or EvidenceSnapshot(repo)
    store = load_json(snapshot.p.root / "plain.json", {})
    items = store.get("items") or {}
    from .record import parse_capabilities
    caps = {c["id"]: c["name"] for c in parse_capabilities(read_text(snapshot.p.capabilities))
            if c["status"] != "dropped"}
    arcs, old, jobs, ranges, last_work = [], [], {}, [], {}
    streams = {e["event_ref"]: _work_key(e)
               for e in snapshot.events if e["kind"] == "step"}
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
                stream = streams.get(row["ref"])
                if stream:
                    prior = last_work.get(stream)
                    if prior:
                        row["prior_ref"] = prior
                    last_work[stream] = row["ref"]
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
    _attach_pivots(arcs, _human_pivots(snapshot, included, published_events=published_events))
    earlier = [size for size in reversed(old[:-2]) if size]
    from .slides_story import outline_state_file, storyline_eras
    storyline = load_json(snapshot.p.slides / "storyline.json", {})
    main_point = str(storyline.get("main_point") or "").strip() if isinstance(storyline, dict) else ""
    eras = _bind_eras_to_chapters(storyline_eras(storyline) if isinstance(storyline, dict) else [], arcs, snapshot)
    outline_st = load_json(outline_state_file(snapshot.p.repo), {}) or {}
    return dict(
        arcs=arcs, eras=eras, ranges=ranges,
        update=store.get("history_update") if included is None else None,
        capabilities=caps, main_point=main_point,
        outline_t=float(outline_st.get("t") or 0),
        backlog=len(earlier), batch_bytes=sum(earlier[:2]),
        warning=" ".join(snapshot.timeline.warnings.values()),
    )
