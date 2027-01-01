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
    cache = load_json(plain.plain_file(repo), {}) or {}
    rv = with_links(repo, rv, cache)
    items = cache.get("items") or {}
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


def _storyline_piece_evidence(repo, rv):
    """Map capability IDs to result/claim/finding refs explicitly cited on their storyline piece slides."""
    from . import slides_story
    sl = slides_story.load_storyline(repo) if repo else {}
    if not isinstance(sl, dict):
        return {}
    piece_to_cap = {}
    for pc in sl.get("pieces") or []:
        if isinstance(pc, dict) and pc.get("id") and pc.get("capability"):
            piece_to_cap[str(pc["id"]).strip()] = str(pc["capability"]).strip()
    if not piece_to_cap:
        return {}
    findings = rv.get("findings") or {}
    claims = rv.get("claims") or {}
    cap_refs = {}
    for s in sl.get("slides") or []:
        if not isinstance(s, dict):
            continue
        beat = str(s.get("beat") or "")
        m = re.match(r"^piece:([^:]+):", beat)
        cid = piece_to_cap.get(m.group(1)) if m else None
        if not cid:
            continue
        label = f"Outline slide · {str(s.get('headline') or s.get('id') or cid)[:80]}"
        for ref in s.get("evidence") or []:
            rs = str(ref or "").strip()
            if rs.startswith("result:"):
                cap_refs.setdefault(cid, {}).setdefault(rs[7:].strip(), label)
            elif rs.startswith("claim:"):
                cl = claims.get(rs[6:].strip()) or {}
                if cl.get("status") != "retracted":
                    for ev in cl.get("evidence") or []:
                        if ev.get("kind") == "result" and ev.get("ref"):
                            cap_refs.setdefault(cid, {}).setdefault(str(ev["ref"]), label)
            elif rs.startswith("finding:"):
                fd = findings.get(rs[8:].strip()) or {}
                for cl_id in fd.get("claims") or []:
                    cl = claims.get(cl_id) or {}
                    if cl.get("status") != "retracted":
                        for ev in cl.get("evidence") or []:
                            if ev.get("kind") == "result" and ev.get("ref"):
                                cap_refs.setdefault(cid, {}).setdefault(str(ev["ref"]), label)
    return cap_refs


def _cap_keywords(cap):
    stop = {"that", "this", "with", "from", "into", "each", "their", "them", "when", "they", "have", "been",
            "more", "than", "also", "such", "only", "both", "some", "does", "make", "every", "using", "across",
            "parts", "system", "model", "models", "method", "methods", "task", "tasks", "test", "tests"}
    text = f"{cap.get('name') or ''} {cap.get('idea') or ''}".lower()
    return {w for w in re.findall(r"[a-z]{4,}", text) if w not in stop}


def _link_candidates(rv, groups, slides, *, repo=None, per_cap_limit=0):
    """Suggest where to read a test. Neither a slide nor a legacy stage certifies it."""
    caps = {c["id"]: c for c in rv.get("capabilities", []) if c["status"] != "dropped"}
    questions = {q["id"]: q for q in rv.get("questions", []) if not q.get("suspended")}
    story_ev = _storyline_piece_evidence(repo, rv) if repo else {}
    cap_kw = {cid: _cap_keywords(c) for cid, c in caps.items()}
    by_ref = {}
    for slide, targets in (slides.get("links") or {}).items():
        for target in targets:
            for cid in caps:
                if "part:" + cid in targets:
                    by_ref.setdefault(target, {})[cid] = f"Slide {slide} in version {slides.get('v', 0)}"
    per_cap = {cid: [] for cid in caps}
    for group, rows in groups.items():
        if not rows or not all(r.get("review_status") == "reviewed" and r.get("evidence_status") == "current"
                               for r in rows):
            continue
        linked = {cid for r in rows for cid in r.get("capabilities", [])}
        is_narrow = len(linked) <= 2
        reasons = {}
        priority = {}
        for r in rows:
            rid = r["id"]
            # Storyline piece-slide explicit citation (highest precision)
            for cid, rmap in story_ev.items():
                if rid in rmap:
                    reasons[cid] = rmap[rid]
                    priority[cid] = max(priority.get(cid, 0), 4)
            # Related question or slide link
            for qid in r.get("questions", []):
                q = questions.get(qid, {})
                for cid in q.get("capabilities", []):
                    reasons.setdefault(cid, "Related question · " + q.get("question", qid))
                    priority[cid] = max(priority.get(cid, 0), 3)
                for cid, lbl in by_ref.get("q:" + qid, {}).items():
                    reasons.setdefault(cid, lbl)
                    priority[cid] = max(priority.get(cid, 0), 3)
            for claim in r.get("claims", []):
                if claim["status"] in ("supported", "refuted", "contested"):
                    for cid, lbl in by_ref.get("claim:" + claim["id"], {}).items():
                        reasons.setdefault(cid, lbl)
                        priority[cid] = max(priority.get(cid, 0), 3)
                    # Claim wording overlap with a capability in the same milestone (bounded heuristic for project-wide curation)
                    if per_cap_limit:
                        stmt_words = set(re.findall(r"[a-z]{4,}", str(claim.get("statement") or "").lower()))
                        hits = []
                        for cid, c in caps.items():
                            if (r.get("milestone") in (c.get("milestones") or []) or cid in linked):
                                overlap = len(stmt_words & cap_kw[cid])
                                if overlap >= 2:
                                    hits.append((overlap, cid))
                        if len(hits) == 1 or (len(hits) >= 2 and sorted(hits, reverse=True)[0][0] >= sorted(hits, reverse=True)[1][0] + 2):
                            best_cid = max(hits)[1]
                            role = "Refuted/contested test" if claim["status"] in ("refuted", "contested") else "Claim match"
                            reasons.setdefault(best_cid, f"{role} · {str(claim.get('statement') or claim['id'])[:90]}")
                            priority[best_cid] = max(priority.get(best_cid, 0), 2)
            for cid, lbl in by_ref.get("result:" + rid, {}).items():
                reasons.setdefault(cid, lbl)
                priority[cid] = max(priority.get(cid, 0), 3)
            if not per_cap_limit:
                for cid, c in caps.items():
                    if r.get("milestone") in (c.get("milestones") or []):
                        reasons.setdefault(cid, "Historical association with " + r["milestone"])
                        priority[cid] = max(priority.get(cid, 0), 1)
        has_contrary = any(c.get("status") in ("refuted", "contested") for r in rows for c in (r.get("claims") or []))
        has_win = any(r.get("best_feasible") for r in rows)
        is_cmp = str(group).startswith("cg:")
        step_t = max((float(r.get("t") or 0) for r in rows), default=0.0)
        for cid, why in reasons.items():
            if cid not in caps or (is_narrow and cid in linked):
                continue
            cap = caps[cid]
            if cid in linked and not (len(linked) >= 3 and priority.get(cid, 0) >= 2):
                continue
            pin = stable_hash([cid, cap["name"], cap.get("idea"), group, why,
                               sorted((r["id"], r.get("metrics")) for r in rows)])
            cand = dict(pin=pin, group=group, part=cid, name=cap["name"], why=why,
                        result=rows[0]["id"], step=rows[0].get("step"),
                        outcome="counterexample" if has_contrary else ("win" if has_win else "evidence"),
                        test=(rv.get("experiment_reports", {}).get(group) or {}).get("headline")
                             or rows[0].get("hypothesis") or rows[0]["id"])
            if per_cap_limit:
                per_cap[cid].append(((priority.get(cid, 0), int(is_cmp), int(has_contrary or has_win), step_t), cand))
            else:
                yield cand
    if per_cap_limit:
        for cid in caps:
            ranked = sorted(per_cap[cid], key=lambda item: item[0], reverse=True)
            # Keep a diverse, bounded set (storyline-cited, wins, counterexamples, distinct steps)
            chosen, seen_steps = [], set()
            for _, cand in ranked:
                st_key = cand.get("step") if cand.get("step") is not None else cand.get("group")
                if st_key in seen_steps:
                    continue
                seen_steps.add(st_key)
                chosen.append(cand)
                if len(chosen) >= per_cap_limit:
                    break
            for cand in chosen:
                yield cand


CURATED_ROLES = ("win", "limit", "turning_point", "evidence")


def save_curated_links(repo, entries):
    """Validate and save explicit curated capability reading links to plain.json (never mutates research/)."""
    from . import plain
    from .summary_util import advisory_lock
    from .util import save_json
    if not isinstance(entries, list):
        raise ValueError("Expected a list of curated capability links.")
    cache = plain.plain_file(repo)
    with advisory_lock(cache):
        rv = record.record_view(repo)
        caps = {c["id"]: c for c in rv.get("capabilities", []) if c.get("status") != "dropped"}
        exps = {e["id"]: e for e in rv.get("experiments", [])}
        claims = rv.get("claims") or {}
        cleaned, seen = [], set()
        for idx, raw in enumerate(entries):
            if not isinstance(raw, dict):
                raise ValueError(f"Curated entry {idx + 1} must be an object.")
            cid = str(raw.get("part") or "").strip()
            rid = str(raw.get("result") or "").strip()
            test = " ".join(str(raw.get("test") or "").split()).strip()[:240]
            why = " ".join(str(raw.get("why") or "").split()).strip()[:360]
            role = str(raw.get("role") or "evidence").strip().lower()
            if cid not in caps:
                raise ValueError(f"Unknown or dropped capability: {cid!r}")
            if rid not in exps:
                raise ValueError(f"Unknown experiment result: {rid!r}")
            if not test or not why:
                raise ValueError(f"Curated link for {cid}/{rid} requires non-empty test and why.")
            if role not in CURATED_ROLES:
                role = "evidence"
            key = (cid, rid)
            if key in seen:
                continue
            seen.add(key)
            item = {"part": cid, "result": rid, "role": role, "test": test, "why": why}
            cl_id = str(raw.get("claim") or "").strip()
            if cl_id and cl_id in claims:
                item["claim"] = cl_id
            cleaned.append(item)
        store = load_json(cache, {})
        store["curated_links"] = cleaned
        save_json(cache, store)
        return {"saved": len(cleaned), "by_part": dict(Counter(x["part"] for x in cleaned))}


def with_links(repo, rv, cache):
    """Use the same chapter inputs for writing, freshness checks and Slides without changing the record."""
    if "reading_links" in rv or not (cache.get("curated_links") or cache.get("reading_links")):
        return rv
    view = dict(rv)
    attach_links(view, cache, repo=repo)
    return view


def _selected_links(rv, cache, repo):
    # Prefer explicitly authored interpretations. A checkbox selects relevant evidence,
    # never a verdict about which method won.
    yield from cache.get("curated_links") or ()
    pins = set(cache.get("reading_links") or ())
    if not pins:
        return
    nav = rv.get("slide_nav")
    if nav is None and repo:
        from .slides import latest_navigation
        nav = latest_navigation(repo)
    groups = record.experiment_groups(rv["experiments"])
    # A range review and a project-wide review use different candidate lists.
    limits = (0, 8) if repo else (0,)
    for limit in limits:
        for candidate in _link_candidates(rv, groups, nav or {}, repo=repo, per_cap_limit=limit):
            if candidate["pin"] in pins:
                pins.remove(candidate["pin"])
                yield candidate
        if not pins:
            break


def attach_links(rv, cache, *, repo=None):
    """Private presentation overlay. Deliberately absent from controller and agent inputs."""
    caps = {c["id"]: c for c in rv.get("capabilities", []) if c.get("status") != "dropped"}
    exps = {e["id"]: e for e in rv.get("experiments", [])}
    claims = rv.get("claims") or {}
    out, seen = [], set()
    for raw in _selected_links(rv, cache, repo):
        if not isinstance(raw, dict):
            continue
        cid = str(raw.get("part") or "").strip()
        rid = str(raw.get("result") or "").strip()
        e = exps.get(rid)
        if cid not in caps or not e or (cid, rid) in seen:
            continue
        seen.add((cid, rid))
        cl_id = str(raw.get("claim") or "").strip()
        claim_status, claim_issue, claim_caution, claim_stmt = "", "", "", ""
        if cl_id:
            cl = claims.get(cl_id)
            if not isinstance(cl, dict):
                claim_status = "missing"
                claim_issue = "Backing claim is no longer present."
            else:
                claim_status = str(cl.get("status") or "")
                claim_stmt = str(cl.get("statement") or "")
                pend_bad = [x for x in (cl.get("pending") or []) if x.get("status") in ("contested", "refuted", "retracted")]
                ev_probs = set(cl.get("evidence_problems") or ()) | set((cl.get("corrections") or {}).keys())
                if claim_status in ("retracted", "refuted", "contested"):
                    claim_issue = f"Backing claim was {claim_status}."
                elif pend_bad:
                    claim_issue = f"Backing claim has a pending {pend_bad[0]['status']} challenge."
                elif rid in ev_probs:
                    claim_issue = "Cited measurement on the backing claim changed and needs review."
                elif cl.get("needs_review") or cl.get("corrections"):
                    claim_caution = "Backing claim also references earlier or unsettled measurements."
        else:
            linked_cls = [claims.get(x["id"]) for x in (e.get("claims") or []) if isinstance(x, dict) and x.get("id") in claims]
            linked_cls = [x for x in linked_cls if isinstance(x, dict)]
            if linked_cls and all(x.get("status") == "retracted" for x in linked_cls):
                claim_status = "retracted"
                claim_issue = "All backing claims for this experiment were retracted."
        ev_status = e.get("evidence_status") or "current"
        rev_status = e.get("review_status") or "awaiting"
        stale = bool(claim_issue or ev_status != "current" or rev_status != "reviewed")
        out.append({
            "curated": True,
            "part": cid,
            "name": caps[cid]["name"],
            "result": rid,
            "group": e.get("group_key") or ("exp:" + rid),
            "step": e.get("review_step") or e.get("step"),
            "progress_t": e.get("progress_t"),
            "milestone": e.get("milestone") or "",
            "role": str(raw.get("role") or "evidence"),
            "test": str(raw.get("test") or ""),
            "why": str(raw.get("why") or ""),
            "claim": cl_id,
            "claim_status": claim_status,
            "claim_issue": claim_issue,
            "claim_caution": claim_caution,
            "claim_statement": claim_stmt,
            "evidence_status": ev_status,
            "review_status": rev_status,
            "interpretation_stale": stale,
        })
    if out:
        rv["reading_links"] = out


def review_links(repo, start="", end="", choices=None):
    from . import plain, slides
    from .summary_util import advisory_lock
    from .util import save_json
    cache = plain.plain_file(repo)
    with advisory_lock(cache):
        snap = EvidenceSnapshot(repo)
        rv = record.record_view(repo, snapshot=snap)
        all_groups = record.experiment_groups(rv.get("experiments", []))
        if start or end:
            refs = {e["event_ref"] for e in _range(snap, start, end)}
            groups = {k: rows for k, rows in all_groups.items()
                      if all((snap.owners.get(r["id"]) or {}).get("event_ref") in refs for r in rows)}
            candidates = list(_link_candidates(rv, groups, slides.latest_navigation(repo), repo=repo))
        else:
            candidates = list(_link_candidates(rv, all_groups, slides.latest_navigation(repo), repo=repo, per_cap_limit=8))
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
