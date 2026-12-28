"""Independent project-evidence topic syntheses grounded in Sloop's applied record.

Decoupled from Skill Bank (`sloop/skills.py`):
- Stored in `research/knowledge.jsonl` (Git-versioned with checkpoints, rollback-safe, snapshot-safe).
- Researcher-only suspensions live in `.herdr-loop/knowledge-state.json` (never dirties Git).
- Planner- and researcher-facing only: never injected privately into coder cards or reviewer prompts.
  When a topic distinction matters for an assignment, the planner cites finding/claim IDs openly in DIRECTIVE.md.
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
    result_supersession,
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


def _load_results_index(p: Paths):
    rows = [r for r in jsonl_dicts(p.results) if r.get("id") is not None]
    counts = Counter(str(r["id"]) for r in rows)
    dup_ids = {rid for rid, n in counts.items() if n > 1}
    results = {str(r["id"]): r for r in rows}
    sup = result_supersession(rows)
    return results, sup, dup_ids


def load_entries(p: Paths) -> dict:
    if p.record.is_symlink() or p.knowledge.is_symlink():
        return {}
    out = {}
    for row in jsonl_dicts(p.knowledge):
        eid = str(row.get("id") or "").strip()
        if eid and _ID_RE.fullmatch(eid):
            out[eid] = row
    return out


def save_entries(p: Paths, entries: dict) -> None:
    p.record.mkdir(exist_ok=True)
    if p.record.is_symlink() or p.knowledge.is_symlink():
        raise ValueError("unexpected link at knowledge storage")
    tmp = p.knowledge.with_suffix(".tmp")
    if tmp.is_symlink():
        raise ValueError("unexpected link at knowledge staging file")
    tmp.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries.values()))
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
        elif live_st in ("in_question", "unsupported"):
            reasons.append(f"Finding `{fid}` is currently {live_st.replace('_', ' ')}.")

    checked_claims = list(dict.fromkeys([*(entry.get("claims") or []), *pin_claims.keys()]))
    for cid in checked_claims:
        c = claims.get(cid)
        pc = pin_claims.get(cid)
        if not c:
            reasons.append(f"Claim `{cid}` is missing from the record.")
            continue
        live_st = str(c.get("status") or "")
        if live_st in ("retracted", "contested", "refuted"):
            reasons.append(f"Claim `{cid}` is now {live_st}.")
            continue
        if pc:
            if live_st != pc.get("status"):
                reasons.append(f"Claim `{cid}` status changed ({pc.get('status')} → {live_st}).")
            elif _evidence_refs(c) != list(pc.get("evidence") or []):
                reasons.append(f"Claim `{cid}` evidence links changed.")
            elif pc.get("statement_sha") and _sha(c.get("statement") or "") != pc["statement_sha"]:
                wording_changed.append(cid)

    for rid, pr in pin_results.items():
        status = "ambiguous" if rid in dup_ids else sup["status"](rid)
        if status not in ("current", "corrected"):
            reasons.append(f"Result `{rid}` is {status}.")
        elif status == "current" and (results[rid].get("mode") or "unknown") != pr.get("mode", "unknown"):
            reasons.append(f"Result `{rid}` changed research mode.")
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
        "wording_changed": wording_changed,
        "provenance": prov,
        "sources_meta": sources_meta,
        "eligible_for_planner": state == "current",
    }


def knowledge_view(repo: Path, *, claims: dict = None, findings: dict = None,
                   results: dict = None, sup: dict = None, dup_ids: set = None) -> list:
    """Evaluated active topic syntheses for Explorer, search, snapshots, and planner index."""
    p = Paths(Path(repo))
    entries = load_entries(p)
    if not entries:
        return []
    if claims is None:
        claims = {c["id"]: c for c in jsonl_dicts(p.claims) if c.get("id") and c.get("milestone")}
    if findings is None:
        findings = {f["id"]: f for f in jsonl_dicts(p.findings) if f.get("id") and f.get("milestone")}
    if results is None or sup is None or dup_ids is None:
        results, sup, dup_ids = _load_results_index(p)
    susp = suspended_ids(p)
    out = [
        evaluate_entry(e, claims, findings, results, sup, dup_ids, susp)
        for e in entries.values()
        if not e.get("retired")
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
        if finding_status(f, claims) in ("in_question", "unsupported"):
            return f"finding `{fid}` is currently {finding_status(f, claims).replace('_', ' ')}"
    for cid in cids:
        c = claims.get(cid)
        if not c:
            return f"unknown claim `{cid}`"
        if c.get("status") in ("retracted", "contested", "refuted"):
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


def apply_proposal(loop, path: Path, k: int) -> dict:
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
        edits = proposal.get("changes")
        if not isinstance(edits, list) or len(edits) > _MAX_EDITS:
            raise ValueError("invalid changes list")
        if not edits:
            return {}

        claims = {c["id"]: c for c in jsonl_dicts(p.claims) if c.get("id") and c.get("milestone")}
        findings = {f["id"]: f for f in jsonl_dicts(p.findings) if f.get("id") and f.get("milestone")}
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
            active_if_added = sum(1 for k2, v2 in entries.items() if not v2.get("retired") and k2 != key) + 1
            if active_if_added > _MAX_ACTIVE:
                skipped[key] = f"topic synthesis cap ({_MAX_ACTIVE}) reached; retire or merge an older topic first"
                continue
            entries[key] = item
            applied[key] = reason

        if applied:
            save_entries(p, entries)
        if applied or skipped:
            p.cp(k).mkdir(parents=True, exist_ok=True)
            save_json(p.cp(k) / "knowledge-applied.json", {"applied": applied, "skipped": skipped})
        for key, reason in skipped.items():
            loop.ev(f"Skipped topic synthesis {key} ({reason})")
        return {"applied": applied, "skipped": skipped}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        loop.ev(f"Skipped knowledge proposal ({exc})")
        return {"error": str(exc)}


def planner_lines(loop, proposal: Path = None, *, local: bool = False) -> list:
    """Compact read-only topic synthesis index for the planner (and optional curation at full checkpoints).

    Never injected into coder or reviewer prompts. Works independently of Skill Bank mode.
    """
    if not loop.record_on():
        return []
    p = loop.p
    items = knowledge_view(loop.repo)
    live_findings = [f for f in jsonl_dicts(p.findings) if f.get("id") and not f.get("dropped")]
    live_claims = [c for c in jsonl_dicts(p.claims) if c.get("id") and c.get("status") != "retracted"]
    current = [x for x in items if x["state"] == "current"]
    review = [x for x in items if x["state"] == "needs_review"]

    if local:
        if not current:
            return []
    elif not items and len(live_findings) < 1 and len(live_claims) < 2:
        return []

    lines = ["", "## Project topic syntheses (`research/knowledge.jsonl`)"]
    lines.append(
        "Planner-curated cross-finding syntheses with inspectable sources. They earn no verification badge "
        "and cannot satisfy confirmation gates. When a distinction matters for a team's assignment, cite the "
        "underlying finding/claim IDs openly in `DIRECTIVE.md` (coders and reviewers do not receive hidden notes)."
    )

    if current or (review and not local):
        rows = []
        used = 0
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

    if local or proposal is None:
        return lines + [""]

    lines += [
        f"Optional: if cross-study findings changed in a way that affects future decisions, write one JSON file at "
        f"`{loop.R(loop.agents['planner'], proposal)}` (omit to leave unchanged; doing nothing is normal):",
        json.dumps({"changes": [{
            "id": "topic-slug", "topic": "Short topic heading", "takeaway": "One-sentence takeaway.",
            "explanation": "Concise synthesis across findings/claims.", "limits": "Explicit scope & caveats.",
            "findings": ["finding-id"], "claims": ["claim-id"],
            "contrasts_with": [{"id": "other-id", "note": "Why distinct / not comparable."}],
            "reason": "Why added or revised.",
        }]}, ensure_ascii=False),
        "Or retire an obsolete topic with `{\"id\": \"topic-slug\", \"retire\": true, \"reason\": \"...\"}`. "
        "Cite only applied finding/claim IDs (validated after `## Record` applies). Prefer updating an existing "
        "topic over adding near-duplicates. Aim under ~120 words of plain everyday language (max 180 words).",
        "",
    ]
    return lines
