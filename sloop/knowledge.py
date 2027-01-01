"""Independent project-evidence topic syntheses grounded in Sloop's applied record.

Decoupled from Skill Bank (`sloop/skills.py`):
- Stored in `research/knowledge.jsonl` (Git-versioned with checkpoints, rollback-safe, snapshot-safe).
- Researcher-only suspensions live in `.herdr-loop/knowledge-state.json` (never dirties Git).
- Planner- and researcher-facing only: never injected privately into coder cards or reviewer prompts.
  When a topic distinction matters for an assignment, the planner cites claim IDs openly in DIRECTIVE.md.
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
from collections import Counter
from pathlib import Path

from .record import (
    RESEARCH_MODES,
    claims_provenance,
    finding_status,
    result_lineage_head,
)
from .util import Paths, clip_words, jsonl_dicts, load_json, read_text, save_json

_WRITE_LOCK = threading.Lock()
_ID_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,59}")
_MAX_ACTIVE = 48
_MAX_EDITS = 16
_MAX_VISIBLE_WORDS = 180
_MAX_CONTRASTS = 6
_INDEX_BYTES = 10000
_PROPOSAL_BYTES = 128000


def _sha(text: str) -> str:
    return hashlib.sha1(" ".join(str(text or "").split()).encode("utf-8")).hexdigest()[:12]


def _load_results_index(p: Paths, snapshot=None):
    from .evidence import EvidenceSnapshot
    view = snapshot or EvidenceSnapshot(p)
    return view.results, view.sup, view.duplicates


def load_entries(p: Paths) -> dict:
    if p.record.is_symlink() or p.knowledge.is_symlink():
        return {}
    out = {}
    for row in jsonl_dicts(p.knowledge):
        eid = str(row.get("id") or "").strip()
        if eid and _ID_RE.fullmatch(eid):
            out[eid] = row
    return out


def encode_entries(entries):
    return "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries.values())


def save_entries(p: Paths, entries: dict) -> None:
    p.record.mkdir(exist_ok=True)
    if p.record.is_symlink() or p.knowledge.is_symlink():
        raise ValueError("unexpected link at knowledge storage")
    tmp = p.knowledge.with_suffix(".tmp")
    if tmp.is_symlink():
        raise ValueError("unexpected link at knowledge staging file")
    tmp.write_text(encode_entries(entries))
    tmp.replace(p.knowledge)


def suspended_ids(p: Paths) -> set:
    if p.root.is_symlink() or p.knowledge_state.is_symlink():
        return set()
    data = load_json(p.knowledge_state, {})
    raw = data.get("suspended")
    return {str(x) for x in raw if isinstance(x, str)} if isinstance(raw, list) else set()


def configure(repo: Path, body: dict) -> dict:
    """Instant researcher-only suspension/restoration stored in .herdr-loop/knowledge-state.json."""
    p = Paths(Path(repo))
    op = str(body.get("op") or "").strip()
    eid = str(body.get("id") or "").strip()
    if op not in ("suspend", "restore") or not _ID_RE.fullmatch(eid):
        raise ValueError("Invalid knowledge action or topic ID.")
    with _WRITE_LOCK:
        if p.root.is_symlink() or p.knowledge_state.is_symlink():
            raise ValueError("Unexpected link in knowledge state.")
        p.root.mkdir(parents=True, exist_ok=True)
        state = load_json(p.knowledge_state, {})
        blocked = {str(x) for x in (state.get("suspended") or []) if isinstance(x, str)}
        (blocked.add if op == "suspend" else blocked.discard)(eid)
        state["suspended"] = sorted(blocked)
        save_json(p.knowledge_state, state)
    return {"ok": True, "suspended": state["suspended"]}


def _backing_claim_ids(entry: dict, findings: dict, claims: dict) -> list:
    ids = []
    for fid in entry.get("findings") or []:
        f = findings.get(fid)
        if f and not f.get("dropped"):
            for cid in f.get("claims") or []:
                if cid in claims and claims[cid].get("status") != "retracted" and cid not in ids:
                    ids.append(cid)
    for cid in entry.get("claims") or []:
        if cid in claims and claims[cid].get("status") != "retracted" and cid not in ids:
            ids.append(cid)
    return ids


def _evidence_refs(claim: dict) -> list:
    return sorted({f"{e.get('kind')}:{e.get('ref')}" for e in (claim.get("evidence") or []) if e.get("ref")})


def compute_pins(entry: dict, claims: dict, findings: dict, results: dict, sup: dict, dup_ids: set) -> dict:
    """Mechanically pin applied finding/claim statuses, evidence links, and result lineage heads."""
    pin_findings = {}
    pin_claims = {}
    pin_results = {}

    claim_ids = []
    for fid in entry.get("findings") or []:
        f = findings.get(fid)
        if not f:
            continue
        live = sorted(cid for cid in (f.get("claims") or []) if cid in claims and claims[cid].get("status") != "retracted")
        pin_findings[fid] = {
            "status": finding_status(f, claims),
            "dropped": bool(f.get("dropped")),
            "claims": live,
        }
        for cid in live:
            if cid not in claim_ids:
                claim_ids.append(cid)
    for cid in entry.get("claims") or []:
        if cid in claims and cid not in claim_ids:
            claim_ids.append(cid)

    for cid in claim_ids:
        c = claims[cid]
        pin_claims[cid] = {
            "status": str(c.get("status") or ""),
            "evidence": _evidence_refs(c),
            "statement_sha": _sha(c.get("statement") or ""),
        }
        for ev in c.get("evidence") or []:
            if ev.get("kind") == "result" and ev.get("ref"):
                rid = str(ev["ref"])
                if rid not in pin_results:
                    r = None if rid in dup_ids else results.get(rid)
                    mode = r.get("mode") if isinstance(r, dict) and r.get("mode") in RESEARCH_MODES else "unknown"
                    pin_results[rid] = {
                        "lineage_head": result_lineage_head(rid, sup),
                        "mode": mode,
                        **({"signature": sup["signature"](rid)} if "signature" in sup else {}),
                    }

    return {"findings": pin_findings, "claims": pin_claims, "results": pin_results}


def evaluate_entry(entry: dict, claims: dict, findings: dict, results: dict, sup: dict,
                   dup_ids: set, suspended: set) -> dict:
    """Evaluate staleness against live applied record and compute live provenance."""
    pins = entry.get("pins") if isinstance(entry.get("pins"), dict) else {}
    pin_findings = pins.get("findings") if isinstance(pins.get("findings"), dict) else {}
    pin_claims = pins.get("claims") if isinstance(pins.get("claims"), dict) else {}
    pin_results = pins.get("results") if isinstance(pins.get("results"), dict) else {}

    reasons = []
    additions = []
    wording_changed = []

    for fid in entry.get("findings") or []:
        f = findings.get(fid)
        pf = pin_findings.get(fid)
        if not f:
            reasons.append(f"Finding `{fid}` is missing from the record.")
            continue
        if f.get("dropped"):
            reasons.append(f"Finding `{fid}` was dropped.")
            continue
        live_st = finding_status(f, claims)
        live_cs = sorted(cid for cid in (f.get("claims") or []) if cid in claims and claims[cid].get("status") != "retracted")
        if pf:
            if live_st != pf.get("status"):
                reasons.append(f"Finding `{fid}` status changed ({pf.get('status')} → {live_st}).")
            elif live_cs != list(pf.get("claims") or []):
                reasons.append(f"Finding `{fid}` backing claims changed.")
        elif live_st != "established":
            reasons.append(f"Finding `{fid}` is currently {live_st.replace('_', ' ')}.")

    checked_claims = list(dict.fromkeys([*(entry.get("claims") or []), *pin_claims.keys()]))
    for cid in checked_claims:
        c = claims.get(cid)
        pc = pin_claims.get(cid)
        if not c:
            reasons.append(f"Claim `{cid}` is missing from the record.")
            continue
        live_st = str(c.get("status") or "")
        if live_st != "supported":
            reasons.append(f"Claim `{cid}` is now {live_st}.")
            continue
        if pc:
            if live_st != pc.get("status"):
                reasons.append(f"Claim `{cid}` status changed ({pc.get('status')} → {live_st}).")
            elif _evidence_refs(c) != list(pc.get("evidence") or []):
                before, after = set(pc.get("evidence") or []), set(_evidence_refs(c))
                if (before < after and (not pc.get("statement_sha") or pc["statement_sha"] == _sha(c.get("statement") or ""))
                        and all(sup["status"](ref[7:]) == "current" for ref in after - before if ref.startswith("result:"))):
                    additions.append(f"Claim `{cid}` has additional evidence.")
                else:
                    reasons.append(f"Claim `{cid}` evidence links changed.")
            elif pc.get("statement_sha") and _sha(c.get("statement") or "") != pc["statement_sha"]:
                wording_changed.append(cid)

    for rid, pr in pin_results.items():
        status = "ambiguous" if rid in dup_ids else sup["status"](rid)
        if status not in ("current", "corrected"):
            reasons.append(f"Result `{rid}` is {status}.")
        elif status == "current" and (results[rid].get("mode") or "unknown") != pr.get("mode", "unknown"):
            reasons.append(f"Result `{rid}` changed research mode.")
        elif pr.get("signature") and "signature" in sup and pr["signature"] != sup["signature"](rid):
            reasons.append(f"Result `{rid}` or its review changed.")
        live_head = result_lineage_head(rid, sup)
        pinned_head = str(pr.get("lineage_head") or rid)
        if live_head != pinned_head:
            reasons.append(f"Result `{rid}` has a newer correction (`{live_head}`).")

    for con in entry.get("contrasts_with") or []:
        if not isinstance(con, dict):
            continue
        xid = str(con.get("id") or "").strip()
        if xid and xid not in findings and xid not in claims:
            reasons.append(f"Contrasted item `{xid}` is missing from the record.")

    live_claims = [claims[cid] for cid in _backing_claim_ids(entry, findings, claims) if cid in claims]
    prov = claims_provenance(live_claims, results, sup, dup_ids)
    if not live_claims and not reasons:
        reasons.append("No live backing claims remain.")

    # Added links still need synthesis. Do not imply they strengthen or contradict the claim.
    refresh_only = bool(additions) and not reasons
    reasons.extend(additions)
    is_retired = bool(entry.get("retired"))
    is_susp = entry["id"] in suspended
    state = "retired" if is_retired else "suspended" if is_susp else "needs_review" if reasons else "current"

    sources_meta = {
        "findings": [{
            "id": fid,
            "milestone": findings[fid].get("milestone") if fid in findings else "",
            "status": finding_status(findings[fid], claims) if fid in findings else "missing",
            "statement": clip_words(findings[fid].get("statement") or "", 140) if fid in findings else "",
        } for fid in (entry.get("findings") or [])],
        "claims": [{
            "id": cid,
            "milestone": claims[cid].get("milestone") if cid in claims else "",
            "status": claims[cid].get("status") if cid in claims else "missing",
            "statement": clip_words(claims[cid].get("statement") or "", 140) if cid in claims else "",
        } for cid in (entry.get("claims") or [])],
        "contrasts": [{
            "id": str(c.get("id") or ""),
            "note": str(c.get("note") or ""),
            "kind": "finding" if str(c.get("id") or "") in findings else "claim" if str(c.get("id") or "") in claims else "missing",
            "milestone": (findings[c["id"]].get("milestone") if str(c.get("id") or "") in findings
                          else claims[c["id"]].get("milestone") if str(c.get("id") or "") in claims else ""),
        } for c in (entry.get("contrasts_with") or []) if isinstance(c, dict) and c.get("id")],
    }

    return {
        "id": entry["id"],
        "topic": str(entry.get("topic") or entry["id"]),
        "takeaway": str(entry.get("takeaway") or ""),
        "explanation": str(entry.get("explanation") or ""),
        "limits": str(entry.get("limits") or ""),
        "findings": list(entry.get("findings") or []),
        "claims": list(entry.get("claims") or []),
        "contrasts_with": list(entry.get("contrasts_with") or []),
        "revision": int(entry.get("revision") or 1),
        "checkpoint": entry.get("checkpoint"),
        "retrospective": bool(entry.get("retrospective")),
        "reason": str(entry.get("reason") or ""),
        "history": list(entry.get("history") or []),
        "state": state,
        "suspended": is_susp,
        "needs_review_reasons": reasons,
        "refresh_only": refresh_only,
        "wording_changed": wording_changed,
        "provenance": prov,
        "sources_meta": sources_meta,
        "pins_checked": [c["id"] for c in live_claims],
        "eligible_for_planner": state == "current",
    }


def knowledge_view(repo: Path, *, claims: dict = None, findings: dict = None,
                   results: dict = None, sup: dict = None, dup_ids: set = None, entries=None) -> list:
    """Evaluated active topic syntheses for Explorer, search, snapshots, and planner index."""
    p = Paths(Path(repo))
    entries = load_entries(p) if entries is None else entries
    if not entries:
        return []
    if claims is None:
        claims = {c["id"]: c for c in jsonl_dicts(p.claims) if c.get("id")}
    if findings is None:
        findings = {f["id"]: f for f in jsonl_dicts(p.findings) if f.get("id")}
    if results is None or sup is None or dup_ids is None:
        results, sup, dup_ids = _load_results_index(p)
    susp = suspended_ids(p)
    out = [
        evaluate_entry(e, claims, findings, results, sup, dup_ids, susp)
        for e in entries.values()
        if not e.get("retired") and not e.get("question")
    ]
    order = {"needs_review": 0, "current": 1, "suspended": 2}
    out.sort(key=lambda x: (order.get(x["state"], 9), x["topic"].lower(), x["id"]))
    return out


def _edit_problem(edit: dict, existing: dict, claims: dict, findings: dict) -> str:
    if not isinstance(edit, dict):
        return "edit must be a JSON object"
    eid = edit.get("id")
    if not isinstance(eid, str) or not _ID_RE.fullmatch(eid):
        return "invalid topic id (use lowercase slug)"
    if existing.get(eid, {}).get("question"):
        return "question IDs are reserved for the research outline"
    reason = edit.get("reason")
    if not isinstance(reason, str) or not reason.strip() or len(reason.strip()) > 400:
        return "missing or oversized revision reason"
    if edit.get("retire") is True:
        return "" if eid in existing and not existing[eid].get("retired") else "unknown active topic to retire"

    caps = (("topic", 100), ("takeaway", 260), ("explanation", 700), ("limits", 500))
    for field, cap in caps:
        val = edit.get(field)
        if not isinstance(val, str) or not val.strip() or len(val.strip()) > cap:
            return f"missing or oversized {field} (max {cap} chars)"
    words = len(" ".join(edit[f] for f in ("takeaway", "explanation", "limits")).split())
    if words > _MAX_VISIBLE_WORDS:
        return f"visible text too long ({words} words; max {_MAX_VISIBLE_WORDS})"

    fids = edit.get("findings") or []
    cids = edit.get("claims") or []
    if not isinstance(fids, list) or not isinstance(cids, list):
        return "findings and claims must be lists"
    fids = [str(x).strip() for x in fids if isinstance(x, str) and str(x).strip()]
    cids = [str(x).strip() for x in cids if isinstance(x, str) and str(x).strip()]
    if not fids and not cids:
        return "cite at least one applied finding or claim"
    for fid in fids:
        f = findings.get(fid)
        if not f or f.get("dropped"):
            return f"unknown or dropped finding `{fid}`"
        if finding_status(f, claims) != "established":
            return f"finding `{fid}` is currently {finding_status(f, claims).replace('_', ' ')}"
    for cid in cids:
        c = claims.get(cid)
        if not c:
            return f"unknown claim `{cid}`"
        if c.get("status") != "supported":
            return f"claim `{cid}` is {c.get('status')}"

    contrasts = edit.get("contrasts_with") or []
    if not isinstance(contrasts, list) or len(contrasts) > _MAX_CONTRASTS:
        return f"contrasts_with must be a list of at most {_MAX_CONTRASTS} items"
    for con in contrasts:
        if not isinstance(con, dict):
            return "each contrasts_with entry needs {id, note}"
        xid = str(con.get("id") or "").strip()
        note = str(con.get("note") or "").strip()
        if not xid or (xid not in findings and xid not in claims):
            return f"contrasts_with id `{xid}` not found in applied record"
        if not note or len(note) > 260:
            return f"contrasts_with `{xid}` needs a short note (max 260 chars)"
    return ""


def apply_proposal(loop, path: Path, k: int, *, publish=None) -> dict:
    """Validate and publish optional `knowledge-proposal.json` against the applied record at checkpoint `k`."""
    p = loop.p
    if not loop.record_on() or not path.is_file() or path.is_symlink():
        return {}
    try:
        card = path.with_name("planner.task.md")
        if card.exists() and path.stat().st_mtime_ns < card.stat().st_mtime_ns:
            raise ValueError("stale planner output")
        if path.stat().st_size > _PROPOSAL_BYTES:
            raise ValueError("oversized knowledge proposal")
        proposal = load_json(path, {})
        edits = proposal.get("changes", [])
        outline = proposal.get("questions", [])
        if not isinstance(edits, list) or len(edits) > _MAX_EDITS:
            raise ValueError("invalid changes list")
        if not edits and not outline:
            return {}

        claims = {c["id"]: c for c in jsonl_dicts(p.claims) if c.get("id")}
        findings = {f["id"]: f for f in jsonl_dicts(p.findings) if f.get("id")}
        results, sup, dup_ids = _load_results_index(p)
        entries = load_entries(p)

        keys = [e.get("id") if isinstance(e, dict) else None for e in edits]
        counts = Counter(x for x in keys if isinstance(x, str))
        applied, skipped = {}, {}

        for i, (key, edit) in enumerate(zip(keys, edits), 1):
            label = key if isinstance(key, str) and key else f"#{i}"
            problem = "repeated topic ID" if isinstance(key, str) and counts[key] > 1 else _edit_problem(edit, entries, claims, findings)
            if problem:
                skipped[label] = problem
                continue
            reason = " ".join(edit["reason"].split())
            if edit.get("retire") is True:
                prev = entries[key]
                hist = list(prev.get("history") or [])
                hist.append({
                    "revision": int(prev.get("revision") or 1),
                    "checkpoint": prev.get("checkpoint"),
                    "reason": prev.get("reason") or "",
                    "takeaway": prev.get("takeaway") or "",
                    "limits": prev.get("limits") or "",
                })
                entries[key] = dict(prev, retired=True, revision=int(prev.get("revision") or 1) + 1,
                                    checkpoint=k, reason=reason, history=hist[-10:])
                applied[key] = f"retired: {reason}"
                continue

            fids = list(dict.fromkeys(str(x).strip() for x in (edit.get("findings") or []) if isinstance(x, str) and str(x).strip()))
            cids = list(dict.fromkeys(str(x).strip() for x in (edit.get("claims") or []) if isinstance(x, str) and str(x).strip()))
            contrasts = [{"id": str(c["id"]).strip(), "note": " ".join(str(c["note"]).split())}
                         for c in (edit.get("contrasts_with") or [])]

            prev = entries.get(key)
            hist = list(prev.get("history") or []) if prev else []
            if prev:
                hist.append({
                    "revision": int(prev.get("revision") or 1),
                    "checkpoint": prev.get("checkpoint"),
                    "reason": prev.get("reason") or "",
                    "takeaway": prev.get("takeaway") or "",
                    "limits": prev.get("limits") or "",
                })
            rev = (int(prev.get("revision") or 0) + 1) if prev else 1
            item = {
                "id": key,
                "topic": " ".join(edit["topic"].split()),
                "takeaway": " ".join(edit["takeaway"].split()),
                "explanation": " ".join(edit["explanation"].split()),
                "limits": " ".join(edit["limits"].split()),
                "findings": fids,
                "claims": cids,
                "contrasts_with": contrasts,
                "revision": rev,
                "checkpoint": k,
                "reason": reason,
                "retired": False,
                "history": hist[-10:],
            }
            item["pins"] = compute_pins(item, claims, findings, results, sup, dup_ids)
            active_if_added = sum(1 for k2, v2 in entries.items() if not v2.get("retired") and not v2.get("question") and k2 != key) + 1
            if active_if_added > _MAX_ACTIVE:
                skipped[key] = f"topic synthesis cap ({_MAX_ACTIVE}) reached; retire or merge an older topic first"
                continue
            entries[key] = item
            applied[key] = reason

        if outline:
            from .questions import revise
            try:
                entries, changes = revise(p, entries, outline, k)
                applied.update(changes)
            except ValueError as exc:
                skipped["questions"] = str(exc)
        if applied or skipped:
            receipt = {"applied": applied, "skipped": skipped}
            if publish is not None:
                publish(entries if applied else None, receipt)
            else:
                if applied:
                    save_entries(p, entries)
                p.cp(k).mkdir(parents=True, exist_ok=True)
                save_json(p.cp(k) / "knowledge-applied.json", receipt)
        for key, reason in skipped.items():
            loop.ev(f"Skipped topic synthesis {key} ({reason})")
        return {"applied": applied, "skipped": skipped}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        loop.ev(f"Skipped knowledge proposal ({exc})")
        return {"error": str(exc)}


def supported_sources(p, *, snapshot=None):
    """Applied claims and a content stamp for local methods that depend on them."""
    from .record import unsettled_results
    from .summary_util import stable_hash
    from .evidence import EvidenceSnapshot
    snapshot = snapshot or EvidenceSnapshot(p)
    results, lineage, dup = _load_results_index(p, snapshot)
    challenged = {x.get("claim") for x in load_json(p.pending, {}).get("events", [])
                  if x.get("status") in ("contested", "retracted", "refuted")}
    out = {}
    claims = snapshot.claims
    counts = Counter(c.get("id") for c in claims)
    for c in claims:
        cid = c.get("id")
        if not cid or counts[cid] != 1 or cid in challenged or c.get("status") != "supported" or unsettled_results(c, lineage):
            continue
        refs = [x.get("ref") for x in c.get("evidence", []) if x.get("kind") == "result"]
        if any(i in dup or i not in results for i in refs) or not c.get("evidence"):
            continue
        data = [results[i] for i in refs if lineage["status"](i) == "current"]
        out[cid] = (c, data, stable_hash([c, data]))
    return out


def _question_evidence(loop, tid, supported):
    """Only explicit links. Keep each comparison's limits and counterevidence together."""
    from .questions import outline
    from .util import first_line_of
    p = loop.p
    assigned = set()
    for team, t in loop.st.get("teams", {}).items():
        if t.get("directive") and (tid == team or (not tid and t.get("active"))):
            body = read_text(p.directives / f"{t['directive']}-{team}.md")
            assigned.add(first_line_of(body, r"Question\s*$"))
    excluded = suspended_ids(p)
    qs = [q for q in outline(load_entries(p)).values() if q["id"] not in excluded]
    claims = {c["id"]: c for c in jsonl_dicts(p.claims) if c.get("id")}
    hypotheses = {h["id"]: h for h in jsonl_dicts(p.hypotheses) if h.get("id")}

    def priority(q):
        times = [h.get("t") or 0 for cid in q.get("claims", [])
                 for h in claims.get(cid, {}).get("history", []) if isinstance(h.get("t"), (float, int))]
        return q["id"] not in assigned, -max(times, default=0)
    used, rows, seen = 0, [], set()
    for q in sorted(qs, key=priority):
        ids = q.get("claims", [])
        caveats = [dict(id=i, status="needs review" if claims.get(i, {}).get("status") == "supported"
                        else claims.get(i, {}).get("status", "missing")) for i in ids if i not in supported]
        for other in caveats:
            c = claims.get(other["id"], {})
            if other["status"] in ("refuted", "contested"):
                other.update(claim_under_challenge=c.get("statement"), reason=(c.get("history") or [{}])[-1].get("why"))
        alternatives = [{k: hypotheses[h].get(k) for k in ("id", "status", "statement")}
                        for h in q.get("hypotheses", []) if h in hypotheses]
        for i in ids:
            if i in seen or i not in supported:
                continue
            c, data, _ = supported[i]
            row = dict(question=q["id"], claim=i, conclusion=c.get("statement"), scope=c.get("scope"),
                       review=(c.get("history") or [{}])[-1].get("why"),
                       results={r["id"]: r.get("mode") or "unknown" for r in data},
                       limits=[e["shows"] for e in c["evidence"] if e.get("shows")],
                       other_records_not_support=caveats, hypotheses_not_evidence=alternatives)
            enc = json.dumps(row, ensure_ascii=False)
            if used + len(enc.encode()) <= _INDEX_BYTES:
                used += len(enc.encode())
                rows.append(enc)
                seen.add(i)
    return rows, used


def planner_lines(loop, proposal: Path = None, *, local: bool = False, tid=None) -> list:
    """Compact read-only topic synthesis index for the planner (and optional curation at full checkpoints).

    Never injected into coder or reviewer prompts. Works independently of Skill Bank mode.
    """
    if not loop.record_on():
        return []
    p = loop.p
    nav = ["Use ### Capabilities with ONLY the 1–2 primary existing IDs (C1, C2) this workstream directly develops or tests (optional `Uses: C3` line for background dependencies). Omit for unrelated work."]
    items = knowledge_view(loop.repo)
    supported = supported_sources(p)
    rows, used = _question_evidence(loop, tid, supported)
    current = [x for x in items if x["state"] == "current" and not x["wording_changed"]
               and all(cid in supported for cid in x["pins_checked"])]
    review = [x for x in items if x["state"] == "needs_review"]
    if not rows and ((local and not current) or (not items and len(supported) < 2)):
        return nav

    lines = nav + ["", "## Project topic syntheses (`research/knowledge.jsonl`)"]
    lines.append(
        "Planner-curated cross-study syntheses with inspectable sources. They earn no verification badge "
        "and cannot satisfy confirmation gates. When a distinction matters for a team's assignment, cite the "
        "underlying claim IDs openly in `DIRECTIVE.md` (coders and reviewers do not receive hidden notes)."
    )

    if rows:
        lines += ["Evidence for research questions. Respect scope and objections. Treat hypotheses as open. "
                  "Cite the claim and its limits with the assignment.", *rows]
    if current or (review and not local):
        rows = []
        for x in current:
            row = {
                "id": x["id"], "topic": x["topic"], "takeaway": x["takeaway"], "limits": x["limits"],
                "mode": x["provenance"]["mode_summary"],
                "sources": [*x["findings"], *x["claims"]],
            }
            if x["contrasts_with"]:
                row["contrasts_with"] = x["contrasts_with"]
            if x["provenance"]["shared_results"]:
                row["shared_results"] = [s["id"] for s in x["provenance"]["shared_results"]]
            if x["provenance"]["superseded_results"]:
                row["superseded_results"] = x["provenance"]["superseded_results"]
            enc = json.dumps(row, ensure_ascii=False)
            if used + len(enc.encode("utf-8")) > _INDEX_BYTES:
                break
            rows.append(enc)
            used += len(enc.encode("utf-8"))
        if rows:
            lines.append("Current topic syntheses:")
            lines.extend(rows)
        if review and not local:
            lines.append("Needs review (withheld until reconciled or retired):")
            for x in review[:10]:
                lines.append(json.dumps({
                    "id": x["id"], "topic": x["topic"], "reasons": x["needs_review_reasons"][:4],
                }, ensure_ascii=False))

    if local or proposal is None or not items:
        return lines + [""]

    lines += [
        f"For existing syntheses only, update stale sources in the same optional JSON file at "
        f"`{loop.R(loop.agents['planner'], proposal)}` (omit to leave unchanged; doing nothing is normal):",
        json.dumps({"changes": [{
            "id": "topic-slug", "topic": "Short topic heading", "takeaway": "One-sentence takeaway.",
            "explanation": "What the comparisons establish together.", "limits": "Explicit scope & caveats.",
            "claims": ["claim-id"],
            "contrasts_with": [{"id": "other-id", "note": "Why distinct / not comparable."}],
            "reason": "Why added or revised.",
        }]}, ensure_ascii=False),
        "Or retire an obsolete topic with `{\"id\": \"topic-slug\", \"retire\": true, \"reason\": \"...\"}`. "
        "Cite only independently supported claims. Explain limits and contrary evidence. Count shared results once. Use hypotheses for open explanations. Cite applied claim IDs (validated after `## Record` applies). Leave prose summaries to the independent writer. Aim under ~120 words of plain everyday language (max 180 words).",
        "",
    ]
    return lines
