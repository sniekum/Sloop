"""Independent, revocable assessments of the human's exact research standards."""
from __future__ import annotations

import re

from .record import parse_capabilities
from .summary_util import stable_hash
from .util import read_text


def _governing_text(objective, scope):
    """Ignore only designated examples and unused glossary definitions.

    Unknown sections, limits and unstructured definitions remain binding. Retain
    referenced definitions transitively, including terms used in capability notes.
    """
    headings = re.split(r"(?m)(?=^#{1,2}[ \t]+)", objective)
    fixed, terms = [], []
    for block in headings:
        title, _, body = block.partition("\n")
        if title.strip().lower() in ("## running example", "## running examples"):
            continue
        if title.strip().lower() not in ("## glossary", "## terms"):
            fixed.append(block)
            continue
        for line in body.splitlines():
            term = re.fullmatch(r"\s*[-*] +(?:\*\*([^*]+)\*\*|([^:]+?))\s*[:—–-]\s*.+", line)
            if term:
                terms.append(((term[1] or term[2]).strip().casefold(), line))
            elif line.strip():
                fixed.append(line + "\n")
    text = "".join(fixed).rstrip()
    seen = set()
    while terms:
        source = (text + " " + str(scope)).casefold()
        relevant = [line for word, line in terms if line not in seen and word in source]
        if not relevant:
            break
        text += "\n" + "\n".join(relevant)
        seen.update(relevant)
    return text


def criteria(objective, capabilities, *, legacy=False):
    """A reference is disposable. Both the wording and the surrounding scope must still match."""
    rows = {}
    def add(owner, text, scope):
        text = text.strip()
        if text:
            governing = objective if legacy else _governing_text(objective, (scope, text))
            pin = stable_hash([owner, governing, scope, text])[:16]
            rows.setdefault(owner, {})[pin] = text

    section = re.search(r"(?im)^##[ \t]+Success criteria[ \t]*\n([\s\S]*?)(?=^#{1,2}\s|\Z)", objective)
    if section:
        for bullet in re.split(r"(?m)^[-*+][ \t]+", section[1]):
            add("objective", bullet, "")
    for cap in parse_capabilities(capabilities):
        if cap["status"] != "dropped":
            add(cap["id"], cap["success_bar"], [cap["name"], cap["idea"], cap.get("notes")])
    return rows


def instructions(p):
    rows = criteria(read_text(p.objective), read_text(p.capabilities))
    if not rows:
        return []
    return ["Only when a standard is fully met, independently assess the precise scope, thresholds, "
            "counterevidence and data custody. Cite a previously science-supported claim and its reviewed result.",
            "Optional record line: `STANDARD_MET: <owner>: <fingerprint>: <claim>: <result>: <why>`. "
            "A confirmation standard requires registered confirmation. Do not sign off exploratory progress."] + [
                f"- {owner} {key} · {value}" for owner, tests in rows.items() for key, value in tests.items()]


class Assessment:
    """Use the same check on proposed decisions, checkpoint writes and subsequent reads."""
    def __init__(self, snapshot, claims, objective, caps):
        self.snap = snapshot
        self.claims = claims
        self.criteria = criteria(objective, caps)
        self.decisions = {}
        prior = criteria(objective, caps, legacy=True)
        for d in snapshot.decisions:
            if d.get("kind") != "standard_met":
                continue
            owner, pin = d.get("owner"), d.get("criterion")
            # Only migrate exact old fingerprints. Never give a stale approval
            # the new, narrower scope solely because its text looks similar.
            if not d.get("scope_version"):
                wording = prior.get(owner, {}).get(pin)
                if not wording:
                    continue
                pin = next(k for k, text in self.criteria[owner].items() if text == wording)
                d = dict(d, criterion=pin)
            self.decisions[owner, pin] = d

    def issue(self, d):
        if not d:
            return "Awaiting independent science review."
        owner, key = d["owner"], d["criterion"]
        text = self.criteria.get(owner, {}).get(key)
        if not text or d.get("role") != "science" or not d.get("by"):
            return "The standard changed or has no independent assessment."
        if not d.get("claim") or not d.get("result") or (d.get("kind") == "standard_met" and not d.get("source")):
            return "The assessment is missing its evidence reference or saved revision."
        claim = self.claims.get(d["claim"], {})
        history = claim.get("history") or [{}]
        review = history[-1]
        if (claim.get("status") != "supported" or review.get("status") != "supported"
                or review.get("role") != "science" or not review.get("by") or not history[0].get("by")
                or history[0]["by"] in (review["by"], d["by"])
                or not 0 < review.get("t", 0) < d.get("t", 0)):
            return "The cited claim needs earlier independent support."
        rid = d["result"]
        row = self.snap.results.get(rid, {})
        if (rid in self.snap.duplicates or self.snap.status(rid) != "current"
                or self.snap.reviews.get(rid) != "reviewed" or row.get("collection_conflict")):
            return "The cited result needs a current review by both reviewers."
        if owner != "objective" and owner not in (self.snap.owners.get(rid) or {}).get("capabilities", []):
            return "The reviewed assignment did not address this capability."
        evidence = next((e for e in claim.get("evidence", []) if e.get("ref") == rid and e.get("kind") == "result"
                         and 0 < e.get("t", 0) <= review["t"]), None)
        if not evidence or row.get("mode") not in ("exploration", "confirmation"):
            return "The result must have known scope and be attached before support."
        if "[confirmation]" in text.lower() and (row.get("mode") != "confirmation"
                or evidence.get("mode") != "confirmation" or not self.snap.registered(rid)):
            return "A registered confirmation result is required."
        if d.get("source") and d["source"] != self.source(d):
            return "The cited evidence or independent review changed."
        return ""

    def source(self, d):
        claim = self.claims[d["claim"]]
        return stable_hash([self.snap.signature(d["result"]), claim.get("statement"), claim["history"][-1]])

    def accept(self, change):
        issue = self.issue(change)
        if issue:
            raise ValueError(issue)
        decision = dict(change, kind="standard_met", source=self.source(change), scope_version=2,
                        wording=self.criteria[change["owner"]][change["criterion"]])
        self.decisions[change["owner"], change["criterion"]] = decision
        return decision

    def details(self):
        """Show current requirements with their independent assessment and any later disqualification."""
        out = {}
        for owner, criteria in self.criteria.items():
            for pin, text in criteria.items():
                decision = self.decisions.get((owner, pin))
                row = dict(text=text, issue=self.issue(decision))
                if decision:
                    row.update({k: decision.get(k) for k in ("claim", "result", "why", "t")})
                out.setdefault(owner, []).append(row)
        return out

    def invalidated(self, objective, caps):
        """Preview sign-offs that would cease to match the proposed wording or its scope."""
        after = criteria(objective, caps)
        losses = []
        for (owner, pin), decision in self.decisions.items():
            text = self.criteria.get(owner, {}).get(pin)
            if text and pin not in after.get(owner, {}) and not self.issue(decision):
                why = ("Its governing scope or a referenced definition changed." if text in after.get(owner, {}).values()
                       else "The requirement changed or was removed.")
                losses.append(dict(owner=owner, text=text, reason=why, previous=decision.get("why"),
                                   date=decision.get("t"), before=pin, after=list(after.get(owner, {}))))
        return losses

    def outstanding(self, owner):
        if owner not in self.criteria:
            return "No approved success standard."
        for key in self.criteria[owner]:
            issue = self.issue(self.decisions.get((owner, key)))
            if issue:
                return issue
        return ""


def project(p, changes, claims):
    from .evidence import EvidenceSnapshot
    def final(action, path):
        return next((c["text"] for c in reversed(changes) if c["do"] == action), read_text(path))
    return Assessment(EvidenceSnapshot(p), claims, final("goals_replace", p.objective),
                      final("capabilities_replace", p.capabilities))
