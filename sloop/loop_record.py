"""Project record (research/) scanning, proposals, approvals, and step feed writing for Loop."""
from __future__ import annotations

import json
import os
import re
import secrets
import time
from pathlib import Path

from . import config as cfg, record_apply, strategy
from .evidence import EvidenceSnapshot
from .gitops import commit_paths, git, git_ok, is_git
from .history import corrected_steps, review_excerpts
from .record import (
    RESEARCH_MODES,
    hypothesis_aliases,
    has_record,
    milestone_edit_problem,
    removed_milestones,
    capabilities_diff,
    capabilities_problem,
    milestones_diff,
    milestones_problem,
    parse_capabilities,
    parse_milestones,
    parse_record_lines,
    step_directive_kind, reviewed_ids, result_supersession, unsettled_results,
    rename_objective,
    render_claims_md,
    set_capability_field,
    set_capability_status,
    set_milestone_field,
    set_milestone_status,
)
from .slides_story import record_story_file, story_file
from .util import Agent, jsonl_dicts, load_json, mtime, read_text, rel, save_json, section, strip_markers


def _result_modes(path):
    """Duplicate IDs cannot identify evidence unambiguously."""
    modes = {}
    for r in jsonl_dicts(path):
        ref = str(r.get("id") or "")
        mode = r.get("mode")
        modes[ref] = mode if mode in RESEARCH_MODES and ref not in modes else "unknown"
    return modes


def _result_confirmations(path, repo=None, external=(), *, snapshot=None):
    """Only current, unambiguous, correctly registered confirmation can support closure."""
    snapshot = snapshot or EvidenceSnapshot(repo or Path(path).parent.parent, rows=jsonl_dicts(path))
    return {rid for rid in snapshot.results if snapshot.registered(rid, external)}


def _confirmation_required(m):
    return any(text.lstrip().lower().startswith("[confirmation]")
               for text in [m.get("title", ""), *m.get("done_when", [])])


def _confirmed(claim, modes, valid_confirmations=None):
    history = claim.get("history") or []
    if claim.get("status") != "supported" or not history:
        return False
    review = history[-1]
    if (review.get("status") != "supported" or review.get("role") != "science"
            or not review.get("by") or review["by"] == history[0].get("by")):
        return False
    return any(e.get("kind") == "result" and e.get("mode") == "confirmation"
               and modes.get(e.get("ref")) == "confirmation"
               and (valid_confirmations is None or e.get("ref") in valid_confirmations)
               and e.get("t", float("inf")) <= review.get("t", 0)
               for e in claim.get("evidence", []))


class RecordMixin:
    # ── the project record (research/): only the loop writes it, at checkpoints, while every team is parked ──
    def migrate_objective(self) -> None:
        moved = rename_objective(self.p.record)
        if not moved:
            return
        note = ""
        if is_git(self.repo):
            try:
                commit_paths(self.repo, moved, "loop: rename research/GOALS.md to OBJECTIVE.md (the scientific objective)")
                note = " and committed"
            except RuntimeError as e:
                note = ", not committed: " + " ".join(str(e).split())[:200]
        self.ev(f">>> {cfg.RECORD_DIR}/{cfg.OLD_OBJECTIVE_FILE} renamed to {cfg.OBJECTIVE_FILE}{note}")

    def record_on(self) -> bool:
        return has_record(self.p.repo)

    def milestones(self) -> list:
        return parse_milestones(read_text(self.p.milestones))

    def capabilities(self) -> list:
        return parse_capabilities(read_text(self.p.capabilities)) if self.p.capabilities.exists() else []

    def load_claims(self) -> dict:
        out = {}
        for line in read_text(self.p.claims).splitlines():
            try:
                c = json.loads(line)
                out[c["id"]] = c
            except (json.JSONDecodeError, KeyError, TypeError):
                continue
        return out

    def load_findings(self) -> dict:
        return {f["id"]: f for f in jsonl_dicts(self.p.findings) if f.get("id")}

    def load_hypotheses(self) -> dict:
        return {h["id"]: h for h in jsonl_dicts(self.p.hypotheses) if h.get("id")}

    def pending_record(self) -> list:
        try:
            return json.loads(self.p.pending.read_text()).get("events", [])
        except (OSError, json.JSONDecodeError, AttributeError):
            return []

    def hold_record(self, src: str, changes: list) -> None:
        with self.lock:
            kept = [e for e in record_apply.pending(self.p) if not (src and e.get("src") == src)]
            save_json(self.p.pending, {"events": kept + changes})

    def evidence_kind(self, ref: str, cwd: Path):
        for f in {self.p.results, cwd / cfg.RESULTS_FILE}:
            for line in read_text(f).splitlines():
                try:
                    if str(json.loads(line).get("id")) == ref:
                        return "result"
                except (json.JSONDecodeError, AttributeError):
                    continue
        p = (cwd / ref).resolve()
        if str(p).startswith(str(cwd.resolve()) + os.sep) and p.exists():
            return "file"
        if re.fullmatch(r"[0-9a-f]{7,40}", ref) and is_git(cwd) and git_ok(cwd, "cat-file", "-e", ref + "^{commit}"):
            return "commit"
        return None

    def record_problem(self, a: Agent, c: dict, milestones: set, claims: set, findings: set = frozenset(),
                       proposers: dict = None, capabilities: set = frozenset(), hypotheses: set = frozenset()):
        key = c["key"]
        if key == "CLAIM_STATUS":
            who = cfg.CLAIM_STATUS_CAN.get(c["status"], ())
            if a.role not in who:
                return (f"only the {' or the '.join(cfg.ROLE_TITLE[x].lower() for x in who)} can mark a claim "
                        f"{c['status']}")
            # Guard against same-agent self-certification
            if c["status"] == "supported" and proposers:
                prop = str(proposers.get(c["claim"]) or "").strip().lower()
                me = str(getattr(a, "label", "") or "").strip().lower()
                if prop and me and prop == me:
                    return ("you proposed this claim yourself; another agent must review and mark it supported "
                            "(leave it proposed for an independent check)")
        elif a.role not in cfg.RECORD_CAN[key]:
            return f"the {cfg.ROLE_TITLE[a.role].lower()} can't write {key} lines"
        if c.get("milestone") and c["milestone"] not in milestones:
            if not milestones:
                return "this project has no milestones. Use project for claims and omit MILESTONE_* lines"
            return f"there's no milestone {c['milestone']} in {cfg.RECORD_DIR}/MILESTONES.md"
        if "capability" in c and c["capability"] not in capabilities:
            return f"there's no capability {c['capability']} in {cfg.RECORD_DIR}/{cfg.CAPABILITIES_FILE}"
        if key == "MILESTONE_CHECK":
            m = next((x for x in self.milestones() if x["id"] == c["milestone"]), {"done_when": []})
            if not 1 <= int(c["n"]) <= len(m["done_when"]):
                return f"{c['milestone']} has {len(m['done_when'])} \"Done when\" criteria, numbered from 1"
        if key == "CLAIM_NEW" and c["claim"] in claims:
            return (f"a claim {c['claim']} already exists: give the new one its own id, or use CLAIM_EVIDENCE or "
                    "CLAIM_STATUS for the existing one")
        if key in ("CLAIM_EVIDENCE", "CLAIM_STATUS") and c["claim"] not in claims:
            return f"there's no claim {c['claim']} (a new claim needs a CLAIM_NEW line first)"
        if key in ("FINDING_WHY", "FINDING_CLAIMS", "FINDING_DROP") and c["finding"] not in findings:
            return f"there's no finding {c['finding']} (a new finding needs a FINDING_SET line first)"
        if key == "HYPOTHESIS_STATUS" and c["hypothesis"] not in hypotheses:
            return f"there's no hypothesis {c['hypothesis']} (open it with HYPOTHESIS_SET first)"
        if key == "FINDING_CLAIMS":
            unknown = [x for x in c["claims"] if x not in claims]
            if unknown:
                return f"there's no claim {', '.join(unknown)}"
        if key == "CLAIM_EVIDENCE":
            c["kind"] = self.evidence_kind(c["ref"], a.cwd)
            if not c["kind"]:
                return "evidence must be a result id from the experiment registry, a file path, or a commit"
            if c["kind"] == "result":
                state = result_supersession(jsonl_dicts(self.p.results))["status"](c["ref"])
                if state in ("ambiguous", "missing"):
                    return "use a unique result ID verified in the project registry"
                modes = _result_modes(self.p.results)
                c["mode"] = modes.get(c["ref"], "unknown")
        return None

    def projected_record_state(self, held: list, extra: list = ()):
        """Projected (milestones, checks_by_mid, claims_by_id) after applying `held` and `extra` record changes."""
        ms_text = read_text(self.p.milestones)
        progress = load_json(self.p.progress, {})
        checks = {
            mid: {k: v.get("state", "open") for k, v in (info.get("checks") or {}).items() if isinstance(v, dict)}
            for mid, info in progress.items() if isinstance(info, dict)
        }
        claims = self.load_claims()
        for c in sorted(held, key=lambda x: x.get("t", 0)) + list(extra):
            do = c.get("do")
            if do == "milestones_replace":
                txt = c.get("text", "")
                if "text" in c and not milestones_problem(txt):
                    new_txt, prop = txt, {m["id"]: m for m in parse_milestones(txt)}
                    base = {m["id"]: m for m in parse_milestones(c.get("base", ""))}
                    for m in parse_milestones(ms_text):
                        b, p = base.get(m["id"]), prop.get(m["id"])
                        if b and p and m["status"] != b["status"] and p["status"] == b["status"]:
                            new_txt = set_milestone_status(new_txt, m["id"], m["status"])
                    ms_text = new_txt
            elif do == "milestone_status":
                try:
                    ms_text = set_milestone_status(ms_text, c["milestone"], c["status"])
                except ValueError:
                    pass
            elif do == "milestone_check":
                m = next((x for x in parse_milestones(ms_text) if x["id"] == c["milestone"]), None)
                try:
                    n = int(c["n"])
                except (TypeError, ValueError):
                    n = 0
                if m and 1 <= n <= len(m["done_when"]):
                    checks.setdefault(c["milestone"], {})[m["done_when"][n - 1]] = c["state"]
            elif do in ("claim_new", "claim_evidence", "claim_status"):
                # Use the same evidence order, attribution and status history as checkpoint application.
                try:
                    RecordMixin.apply_change(self, c, claims, ms_text, [], {})
                except (ValueError, KeyError):
                    continue
        return parse_milestones(ms_text), checks, claims

    def milestone_done_problem(self, mid: str, ms_list: list, checks: dict, claims: dict):
        """Deterministic readiness guard before an agent may mark milestone `mid` done."""
        m = next((x for x in ms_list if x["id"] == mid), None)
        if not m:
            return None
        blockers = []
        m_checks = checks.get(mid) or {}
        unmet = [
            f"#{idx} ({m_checks.get(text, 'open')})"
            for idx, text in enumerate(m.get("done_when") or [], 1)
            if m_checks.get(text, "open") not in ("met", "moot")
        ]
        if unmet:
            blockers.append(
                f"Done when criteria not met/moot: {', '.join(unmet)} — mark them with MILESTONE_CHECK first"
            )
        m_claims = [(cid, cl) for cid, cl in claims.items() if cl.get("milestone") == mid]
        contested = sorted(cid for cid, cl in m_claims if cl.get("status") == "contested")
        if contested:
            blockers.append(f"contested claim(s) on {mid}: {', '.join(contested)}")
        snapshot = EvidenceSnapshot(self.p)
        sup = snapshot.sup
        supported = [cl for _, cl in m_claims if cl.get("status") == "supported"]
        settled = [cl for cl in supported if not unsettled_results(cl, sup)]
        if supported and not settled:
            blockers.append("support needs science review after a result changed or became unavailable")
        if not supported:
            blockers.append(
                f"no supported claim on {mid} — the science reviewer must mark supporting claims supported first, "
                f"or mark {mid} dropped if no longer pursued"
            )
        if _confirmation_required(m):
            modes = {rid: r.get("mode") for rid, r in snapshot.results.items()}
            external = {rid for _, cl in m_claims for rid in reviewed_ids(cl, "external_registration_ids")}
            valid_confs = _result_confirmations(self.p.results, self.repo, external, snapshot=snapshot)
            if not any(_confirmed(cl, modes, valid_confs) for cl in settled):
                blockers.append("confirmation requires a supported claim with valid registered confirmation evidence "
                                "attached before independent science review")
        if not blockers:
            return None
        return f"cannot mark {mid} done yet: " + "; ".join(blockers)

    def unfinished_milestones(self, extra=()) -> list:
        """Milestones whose projected status (including pending changes) is not done or dropped."""
        if not self.record_on():
            return []
        proj_ms, _, _ = self.projected_record_state(self.pending_record(), extra)
        return [m for m in proj_ms if (m.get("status") or "planned") not in ("done", "dropped")]

    def check_record(self, a: Agent, text: str, src: str, where: dict):
        """The record lines in a report -> (changes ready to hold, [(line, problem)])."""
        changes, problems = parse_record_lines(text)
        milestones = {m["id"] for m in self.milestones()}
        held = [e for e in self.pending_record() if e.get("src") != src]
        capabilities = {cap["id"] for cap in (self.capabilities() if hasattr(self, "capabilities") else [])}
        for e in held:
            if e.get("do") == "capabilities_replace":
                capabilities = {cap["id"] for cap in parse_capabilities(e.get("text", ""))}
        existing_claims = self.load_claims()
        claims = set(existing_claims) | {e["claim"] for e in held if e.get("do") == "claim_new"}
        proposers = {
            cid: (cl.get("history") or [{}])[0].get("by", "")
            for cid, cl in existing_claims.items()
        }
        for e in held:
            if e.get("do") == "claim_new" and e.get("claim"):
                proposers[e["claim"]] = e.get("by", "")
        findings = set(self.load_findings()) | {e["finding"] for e in held if e.get("do") == "finding_set"}
        ledger = self.load_hypotheses() if hasattr(self, "load_hypotheses") else {}
        aliases = hypothesis_aliases(ledger)
        hypotheses = set(ledger) | {e["hypothesis"] for e in held if e.get("do") == "hypothesis_set"}
        ok, now = [], time.time()
        for c in changes:
            if c.get("hypothesis") in aliases:
                c["hypothesis"] = aliases[c["hypothesis"]]
            why = self.record_problem(a, c, milestones, claims, findings, proposers, capabilities, hypotheses)
            if why:
                problems.append((c["line"], why))
                continue
            if c["do"] == "claim_new":
                claims.add(c["claim"])
                proposers[c["claim"]] = a.label
            elif c["do"] == "finding_set":
                findings.add(c["finding"])
            elif c["do"] == "hypothesis_set":
                hypotheses.add(c["hypothesis"])
            ok.append(dict(c, by=a.label, role=a.role, src=src, t=now, eid=secrets.token_hex(6), **where))
        if any(c.get("key") == "MILESTONE_STATUS" and c.get("status") == "done" for c in ok):
            proj_ms, proj_checks, proj_claims = self.projected_record_state(held, ok)
            kept = []
            for c in ok:
                if c.get("key") == "MILESTONE_STATUS" and c.get("status") == "done":
                    why = self.milestone_done_problem(c["milestone"], proj_ms, proj_checks, proj_claims)
                    if why:
                        problems.append((c["line"], why))
                        continue
                kept.append(c)
            ok = kept
        return ok, problems

    def scan_record(self, a: Agent, out: Path, where: dict, *, hold=True) -> list:
        if not self.record_on():
            return []
        src = rel(out, self.repo)
        changes, problems = self.check_record(a, read_text(out), src, where)
        if problems:
            self.ev(f"{a.label}: {len(problems)} record line(s) with problems; asking it to fix them")
            card = out.with_suffix(".task.md")
            prompt = ((f"Read `{self.R(a, card)}` and your report. " if card.is_file() else "")
                      + f"Some record lines in `{self.R(a, out)}` have problems: "
                      + "; ".join(f"`{line}` ({why})" for line, why in problems)
                      + ". Fix or remove those lines (formats under \"The project record\" in PROTOCOL.md). Keep "
                        "the rest of the file as it is, including its last line. Then stop.")
            if a.role in cfg.REVIEW_ROLES:
                self._report_followup(a, out, prompt)
            else:
                self.followup(a, prompt)
            changes, problems = self.check_record(a, read_text(out), src, where)
            for line, why in problems:
                self.ev(f"{a.label}: dropped a record line ({why}): {line[:160]}")
        if hold:
            self.hold_record(src, changes)
            if changes:
                self.ev(f"{a.label}: {len(changes)} record change(s) held for the next checkpoint")
        return changes

    def apply_change(self, c: dict, claims: dict, ms_text: str, decisions: list, progress: dict,
                     findings: dict = None, hypotheses: dict = None) -> str:
        findings = {} if findings is None else findings
        hypotheses = {} if hypotheses is None else hypotheses
        do = c["do"]
        stamp = {"by": c.get("by", "human"), "t": c.get("t", time.time())}
        stamp.update({k: c[k] for k in ("team", "step", "checkpoint", "role") if c.get(k) is not None})
        if c.get("eid"):
            stamp["eid"] = c["eid"]
        if do in ("hypothesis_set", "hypothesis_status"):
            hid = hypothesis_aliases(hypotheses).get(c["hypothesis"], c["hypothesis"])
            old = hypotheses.get(hid, {})
            if c.get("eid") and any(x.get("eid") == c["eid"] for x in old.get("transitions", [])):
                return ms_text
            stamp.update(run=c.get("run") or self.st.get("run_id"), previous_status=old.get("status"),
                         previous_statement=old.get("statement"), previous_test=old.get("next_test"))
        if do == "claim_new":
            if c["claim"] in claims:
                raise ValueError(f"claim {c['claim']} already exists")
            claims[c["claim"]] = {"id": c["claim"], "milestone": c["milestone"], "statement": c["text"],
                                  "status": "proposed", "evidence": [], "history": [dict(stamp, status="proposed",
                                                                                         why="")]}
        elif do in ("claim_evidence", "claim_status"):
            cl = claims.get(c["claim"])
            if not cl:
                raise ValueError(f"there's no claim {c['claim']}")
            if do == "claim_evidence":
                old = next((e for e in cl["evidence"] if e["ref"] == c["ref"]), None)
                if not old:
                    cl["evidence"].append(dict(stamp, kind=c["kind"], ref=c["ref"],
                                               **({"mode": c.get("mode", "unknown")} if c["kind"] == "result" else {}),
                                               **({"shows": c["shows"]} if c.get("shows") else {})))
                elif c.get("shows"):
                    old["shows"] = c["shows"]
            else:
                cl["status"] = c["status"]
                if c.get("role") == "science":
                    stamp.update({k: c[k] for k in ("replication_ids", "external_registration_ids") if k in c})
                cl["history"].append(dict(stamp, status=c["status"], why=c["why"]))
        elif do == "finding_set":
            f = findings.get(c["finding"])
            if not f:
                f = findings[c["finding"]] = {"id": c["finding"], "milestone": c["milestone"], "statement": "", "why": "",
                                              "claims": [], "history": []}
            f.update(milestone=c["milestone"], statement=c["text"], dropped=False)
            f["history"].append(dict(stamp, what="set", text=c["text"]))
        elif do in ("finding_why", "finding_claims", "finding_drop"):
            f = findings.get(c["finding"])
            if not f:
                raise ValueError(f"there's no finding {c['finding']}")
            if do == "finding_why":
                f["why"] = c["text"]
            elif do == "finding_claims":
                unknown = [x for x in c["claims"] if x not in claims]
                if unknown:
                    raise ValueError(f"there's no claim {', '.join(unknown)}")
                f["claims"] = list(c["claims"])
                f["history"].append(dict(stamp, what="claims", claims=list(c["claims"])))
            else:
                f.update(dropped=True, drop_why=c["why"])
                f["history"].append(dict(stamp, what="dropped", why=c["why"]))
        elif do == "milestone_note":
            ms_text = set_milestone_field(ms_text, c["milestone"], "Where it stands", c["text"])
            progress.setdefault(c["milestone"], {})["stands"] = stamp
        elif do == "milestone_check":
            m = next((x for x in parse_milestones(ms_text) if x["id"] == c["milestone"]), None)
            n = int(c["n"])
            if not m or not 1 <= n <= len(m["done_when"]):
                raise ValueError(f"{c['milestone']} has no \"Done when\" criterion {n}")
            checks = progress.setdefault(c["milestone"], {}).setdefault("checks", {})
            checks[m["done_when"][n - 1]] = dict(stamp, state=c["state"], why=c["why"])
        elif do == "milestone_status":
            ms_text = set_milestone_status(ms_text, c["milestone"], c["status"])
            decisions.append(dict(stamp, kind="milestone_status", milestone=c["milestone"], status=c["status"],
                                  why=c["why"]))
        elif do == "milestones_replace":
            prob = milestone_edit_problem(self.p, ms_text, c["text"], required=bool(c.get("proposal")))
            if prob:
                raise ValueError(f"the approved milestones can't be used: {prob}")
            new, prop = c["text"], {m["id"]: m for m in parse_milestones(c["text"])}
            base = {m["id"]: m for m in parse_milestones(c.get("base", ""))}
            for m in parse_milestones(ms_text):
                b, p = base.get(m["id"]), prop.get(m["id"])
                if not (b and p):
                    continue
                if m["status"] != b["status"] and p["status"] == b["status"]:
                    new = set_milestone_status(new, m["id"], m["status"])
                if m["stands"] and m["stands"] != b["stands"] and p["stands"] == b["stands"]:
                    new = set_milestone_field(new, m["id"], "Where it stands", m["stands"])
            decisions.append(dict(stamp, kind="milestones_changed", proposal=c.get("proposal", ""),
                                  removed=removed_milestones(ms_text, new), why=c.get("why", "")))
            ms_text = new
        elif do == "hypothesis_set":
            h = hypotheses.get(hid)
            if not h:
                st = c.get("status") or "active"
                h = hypotheses[hid] = {
                    "id": hid, "statement": c["statement"], "scope": c.get("scope") or "project",
                    "status": st, "next_test": c.get("next_test") or "",
                    "transitions": [dict(stamp, status=st, prediction="", observation="",
                                         interpretation="Opened hypothesis", evidence_ids=[])],
                }
            else:
                h["statement"] = c["statement"]
                if c.get("scope"):
                    h["scope"] = c["scope"]
                if c.get("next_test"):
                    h["next_test"] = c["next_test"]
                if c.get("status"):
                    h["status"] = c["status"]
                if (stamp["previous_status"] != h["status"] or stamp["previous_statement"] != h["statement"]
                        or stamp["previous_test"] != h.get("next_test")):
                    h.setdefault("transitions", []).append(
                        dict(stamp, status=h["status"], prediction="", observation="",
                             interpretation=c["statement"], evidence_ids=[])
                    )
        elif do == "hypothesis_status":
            h = hypotheses.get(hid)
            if not h:
                raise ValueError(f"there's no hypothesis {hid}")
            h["status"] = c["status"]
            if c.get("next_test"):
                h["next_test"] = c["next_test"]
            h.setdefault("transitions", []).append(dict(
                stamp, status=c["status"],
                prediction=c.get("prediction") or "",
                observation=c.get("observation") or "",
                interpretation=c.get("interpretation") or c.get("why") or "",
                evidence_ids=list(c.get("evidence_ids") or []),
            ))
        elif do == "decision":
            decisions.append(dict(stamp, **{k: c[k] for k in ("kind", "qid", "agent", "question", "answer",
                                                               "milestone", "proposal", "why") if k in c}))
        else:
            raise ValueError(f"unknown change '{do}'")
        if do in ("hypothesis_set", "hypothesis_status") and h.get("transitions"):
            last = h["transitions"][-1]
            if last.get("t") == stamp["t"] and last.get("eid") == stamp.get("eid"):
                last.update(statement=h["statement"], next_test=h.get("next_test", ""))
        return ms_text

    def check_closures(self, c, projected=None):
        if c["do"] == "milestones_replace":
            old = {m["id"]: m for m in self.milestones()}
            targets = [m["id"] for m in parse_milestones(c["text"])
                       if m["status"] == "done" and old.get(m["id"]) != m]
        elif c["do"] == "milestone_status" and c["status"] == "done":
            targets = [c["milestone"]]
        else:
            return
        for mid in targets:
            problem = self.milestone_done_problem(mid, *(projected or self.projected_record_state(self.pending_record(), [c])))
            if problem:
                raise ValueError(problem)

    def _record_targets(self, k, changes, previous):
        """Evaluate the batch once without publishing any partial verdicts."""
        outcomes = {x["eid"]: x for x in previous.get("outcomes", []) if x.get("eid")}
        claims = record_apply.read_ledger(self.p.claims)
        ms_old, goals_old = read_text(self.p.milestones), read_text(self.p.objective)
        caps_old = read_text(self.p.capabilities)
        ms_text, goals, caps_text, decisions, skipped = ms_old, goals_old, caps_old, [], []
        progress = record_apply.read_dict(self.p.progress, {})
        progress_old = json.dumps(progress, sort_keys=True)
        findings = record_apply.read_ledger(self.p.findings)
        findings_old = json.dumps(findings, sort_keys=True)
        hypotheses = record_apply.read_ledger(self.p.hypotheses)
        hypotheses_old = json.dumps(hypotheses, sort_keys=True)
        projected = self.projected_record_state(changes) if any(
            c["do"] in ("milestone_status", "milestones_replace") for c in changes) else None
        for c in changes:
            result = dict(eid=c["eid"], line=c.get("line") or c["do"].replace("_", " "), outcome="applied",
                          checkpoint=k, by=c.get("by"))
            outcomes[c["eid"]] = result
            try:
                RecordMixin.check_closures(self, c, projected)
                if c.get("do") == "goals_replace":
                    decisions.append({"by": c.get("by", "human"), "t": c.get("t", time.time()), "eid": c["eid"],
                                      "kind": "goals_changed", "previous": goals, "why": c.get("why", "")})
                    goals = c["text"]
                    continue
                if c.get("do") == "capabilities_replace":
                    cprob = capabilities_problem(c.get("text", ""))
                    if cprob:
                        raise ValueError(f"the capabilities can't be used: {cprob}")
                    caps_text = c.get("text", "")
                    decisions.append({"by": c.get("by", "human"), "t": c.get("t", time.time()), "eid": c["eid"],
                                      "kind": "capabilities_changed", "why": c.get("why", "")})
                    continue
                if c.get("do") == "capability_status":
                    caps_text = set_capability_status(caps_text, c["capability"], c["status"])
                    stamp = {"by": c.get("by", "planner"), "t": c.get("t", time.time()), "eid": c["eid"]}
                    stamp.update({k: c[k] for k in ("team", "step", "checkpoint") if c.get(k) is not None})
                    decisions.append(dict(stamp, kind="capability_status", capability=c["capability"],
                                          status=c["status"], why=c.get("why", "")))
                    continue
                if c.get("do") == "capability_approach":
                    updated = set_capability_field(caps_text, c["capability"], "Approach", c["text"])
                    if updated != caps_text:
                        decisions.append(dict(kind="capability_approach", eid=c["eid"], capability=c["capability"], text=c["text"],
                                              t=c.get("t", time.time()), checkpoint=k, by=c.get("by", "planner")))
                    caps_text = updated
                    continue
                c.setdefault("checkpoint", k)
                ms_text = self.apply_change(c, claims, ms_text, decisions, progress, findings, hypotheses)
            except (ValueError, KeyError) as e:
                result.update(outcome="skipped", reason=str(e))
                skipped.append(f"{c.get('line') or c.get('do')}: {e}")
        def lines(rows):
            return "".join(json.dumps(item) + "\n" for item in rows)
        p, targets = self.p, {}
        if changes:
            targets[p.claims] = lines(claims.values())
        if ms_text != ms_old:
            targets[p.milestones] = ms_text if parse_milestones(ms_text) else None
        if goals != goals_old:
            targets[p.objective] = goals
        if caps_text != caps_old:
            targets[p.capabilities] = caps_text.strip() + "\n" if caps_text.strip() else None
        if json.dumps(progress, sort_keys=True) != progress_old:
            targets[p.progress] = json.dumps(progress, indent=2)
        if json.dumps(findings, sort_keys=True) != findings_old:
            targets[p.findings] = lines(findings.values())
        if json.dumps(hypotheses, sort_keys=True) != hypotheses_old:
            targets[p.hypotheses] = lines(hypotheses.values())
        if decisions:
            old = p.decisions.read_text() if p.decisions.exists() else ""
            targets[p.decisions] = old + ("\n" if old and not old.endswith("\n") else "") + lines(decisions)
        deck = read_text(p.deck)
        if deck.strip() and read_text(p.record_deck) != deck:
            targets[p.record_deck] = deck
            targets[p.record_deck.with_name("deck.md")] = None
        story = read_text(story_file(self.repo))
        if story.strip() and read_text(record_story_file(self.repo)) != story:
            targets[record_story_file(self.repo)] = story
        md = render_claims_md(list(claims.values()), parse_milestones(ms_text), list(findings.values()))
        if read_text(p.claims_md) != md:
            targets[p.claims_md] = md
        was = {m["id"]: m.get("status") for m in parse_milestones(ms_old)}
        done = [m["id"] for m in parse_milestones(ms_text) if m.get("status") == "done" and was.get(m["id"]) != "done"]
        applied = previous.get("changes", []) + [c for c in changes if outcomes[c["eid"]]["outcome"] == "applied"]
        return targets, dict(run=self.st.get("run_id"), changes=applied, outcomes=list(outcomes.values()),
                             done=done, skipped=previous.get("skipped", []) + skipped)

    def apply_record(self, k: int) -> list:
        with self.lock:
            batch = record_apply.WriteSet(self.p, k, self.st.get("run_id"))
            held = record_apply.pending(self.p, prepare=True)
            previous = record_apply.read_dict(batch.receipt, {})
            if previous and previous.get("run") != self.st.get("run_id"):
                raise RuntimeError("The record receipt belongs to another run.")
            seen = {x.get("eid") for x in previous.get("outcomes", [])}
            changes = sorted((c for c in held if c["eid"] not in seen), key=lambda c: c.get("t", 0))
            if batch.data is None:
                if not self.record_on() and not any(c.get("do") in ("goals_replace", "milestones_replace") for c in changes):
                    return []
                if previous and not changes:
                    self.done_now = previous.get("done", [])
                    return previous.get("changes", [])
                targets, outcome = self._record_targets(k, [dict(c) for c in changes], previous)
                batch.prepare(changes, targets, outcome)
            result = batch.publish(self, held)
            save_json(batch.receipt, result)
            handled = {x["eid"] for x in result["outcomes"]}
            save_json(self.p.pending, {"events": [c for c in record_apply.pending(self.p) if c["eid"] not in handled]})
            self.done_now = newly_done = result["done"]
            applied = result["changes"]
        for reason in result["skipped"][len(previous.get("skipped", [])):]:
            self.ev(f"record: skipped a change ({reason})")
        if self.commit_record(f"loop: update the project record at checkpoint c{k:02d}"):
            self.ev(f"c{k:02d}: the project record was updated ({len(changes)} change(s)) and committed")
            for tid in self.active_teams():
                if self.is_isolated(tid) and (self.team_dir(tid) / ".git").exists():
                    note = self.sync_clone(tid)
                    if note:
                        self.ev(note)
        for mid in newly_done:
            for o in list(self.st["orders"]):
                if o["active"] and o.get("event") == "milestone_done" and o.get("milestone") == mid:
                    self.fire_order(o["id"], f"{mid} was marked done at checkpoint c{k:02d}")
        with self.lock:
            cp = self.st.get("checkpoint") or {}
            if cp.get("id") == k:
                # A resumed application sees the output revision, rather than mistaking our own
                # published decisions for external changes to the planner's input.
                cp["record_revision"] = strategy.record_revision(self.p)
                if "goal_edits" in cp:
                    cp["applied_goals"] = cp.pop("goal_edits")
                self.save()
            batch.stage.unlink(missing_ok=True)
        return applied

    def commit_record(self, msg: str) -> bool:
        if not (is_git(self.repo) and self.p.record.exists()):
            return False
        try:
            if not git(self.repo, "status", "--porcelain", "--", cfg.RECORD_DIR):
                return False
            git(self.repo, "add", "--", cfg.RECORD_DIR)
            git(self.repo, "commit", "-q", "-m", msg, "--", cfg.RECORD_DIR)
            return True
        except RuntimeError as e:
            raise RuntimeError(f"Could not commit the project record. The checkpoint is saved for retry. "
                               f"{' '.join(str(e).split())[:200]}") from e

    def check_proposal(self, a: Agent, k: int, since: float, *, publish=True, repair=True) -> bool:
        f = self.p.cp(k) / "milestones-proposed.md"
        if self.p.no_ask or not self.record_on() or not f.exists() or mtime(f) < since - 1:
            return False
        if any(p.get("checkpoint") == k for p in self.st.get("proposals", [])):
            return False
        prob = milestone_edit_problem(self.p, read_text(self.p.milestones), read_text(f), required=True)
        if prob and not repair:
            return False
        if prob:
            self.followup(a, f"Your proposed milestones in `{self.R(a, f)}` can't be used: {prob}. Fix the file (the "
                             "format of MILESTONES.md: `## M<n>: <title>` sections with Status, Objective and Done when "
                             "lines), then stop.")
            prob = milestone_edit_problem(self.p, read_text(self.p.milestones), read_text(f), required=True)
            if prob:
                self.ev(f"the planner's milestone proposal was dropped ({prob})")
                return False
        if not publish:
            return True
        why = strip_markers(section(read_text(self.p.cp(k) / "planner.md"), "Milestone proposal"))
        why_txt = why or "(no reasons given)"
        with self.lock:
            if self.p.no_ask:
                return False
            self.st["proposal_seq"] = self.st.get("proposal_seq", 0) + 1
            pid = f"mp{self.st['proposal_seq']}"
            prop = {"id": pid, "checkpoint": k, "status": "pending",
                    "t": time.time(), "why": why_txt,
                    "text": read_text(f), "base": read_text(self.p.milestones)}
            self.st.setdefault("proposals", []).append(prop)
            self.save()
        self.feed_add({"kind": "proposal", "id": pid, "checkpoint": k, "why": why[:3000]})
        first = (why.splitlines() or [""])[0].strip(" -#")
        self.alert(f"The planner proposes a change to the milestones ({pid})" + (f": {first[:160]}" if first else "")
                   + f". Approve it with /approve {pid}, or reject it with /reject {pid} <why>.")

        if why.strip():
            self.rewrite_pending(prop, "proposal", why_txt)
        return True

    def decide_proposal(self, pid: str, approve: bool, why: str = "") -> str:
        with self.lock:
            p = next((x for x in self.st.get("proposals", []) if x["id"] == pid.lower().strip("#")), None)
            if not p or p["status"] != "pending":
                open_ = [x["id"] for x in self.st.get("proposals", []) if x["status"] == "pending"]
                raise ValueError(f"no open milestone proposal {pid}" + (f" (open: {', '.join(open_)})" if open_ else ""))
            if approve:
                self.check_closures(dict(do="milestones_replace", text=p["text"], base=p.get("base", "")))
            p.update(status="approved" if approve else "rejected", decided=time.time(), decision_why=why)
            self.st["tells"].setdefault("planner", []).append(
                f"The human {'approved' if approve else 'rejected'} your milestone proposal {p['id']}"
                + (f": {why}" if why else "") + (". The checkpoint will recheck and apply eligible edits."
                                                  if approve else "."))
            self.save()
        change = {"by": "human", "t": time.time(), "eid": secrets.token_hex(6), "proposal": p["id"]}
        if approve:
            change.update(do="milestones_replace", text=p["text"], base=p.get("base", ""), why=why or p["why"])
        else:
            change.update(do="decision", kind="proposal_rejected", why=why)
        self.hold_record("", [change])
        self.feed_add({"kind": "proposal_decided", "eid": change["eid"], "id": p["id"], "approved": approve, "why": why})
        self.request_advice("milestone proposal resolved")
        return (f"{'Approved' if approve else 'Rejected'} {p['id']}."
                + (" The checkpoint will recheck and apply eligible edits." if approve else ""))

    def human_change(self, ch: dict) -> str:
        if not self.record_on():
            raise ValueError("this project has no project record")
        do, why = ch.get("do"), " ".join(str(ch.get("why") or "").split())
        if not why:
            raise ValueError("say why, in a few words")
        if do == "claim_status":
            cid, status = str(ch.get("claim", "")), str(ch.get("status", ""))
            known = set(self.load_claims()) | {e["claim"] for e in self.pending_record() if e.get("do") == "claim_new"}
            if cid not in known:
                raise ValueError(f"there's no claim {cid}")
            if status not in cfg.CLAIM_STATUSES:
                raise ValueError(f"a claim's status is one of {', '.join(cfg.CLAIM_STATUSES)}")
            c = {"do": do, "claim": cid, "status": status, "why": why, "line": f"CLAIM_STATUS: {cid}: {status}: {why}"}
            tell = (f"The human challenged claim {cid}: {why}. Treat it as contested: plan what would settle it."
                    if status == "contested" else f"The human marked claim {cid} {status}: {why}.")
        elif do == "milestone_status":
            mid, status = str(ch.get("milestone", "")).upper(), str(ch.get("status", ""))
            if mid not in {m["id"] for m in self.milestones()}:
                raise ValueError(f"there's no milestone {mid}")
            if status not in cfg.MILESTONE_STATUSES:
                raise ValueError(f"a milestone's status is one of {', '.join(cfg.MILESTONE_STATUSES)}")
            c = {"do": do, "milestone": mid, "status": status, "why": why,
                 "line": f"MILESTONE_STATUS: {mid}: {status}: {why}"}
            tell = f"The human set milestone {mid} to {status}: {why}."
        else:
            raise ValueError(f"unknown change '{do}'")
        c.update(by="human", t=time.time(), eid=secrets.token_hex(6))
        self.check_closures(c)
        self.hold_record("", [c])
        with self.lock:
            self.st["tells"].setdefault("planner", []).append(tell + " It takes effect in the record at the next "
                                                                     "checkpoint.")
            self.save()
        self.feed_add({"kind": "human_change", "line": c["line"], "eid": c["eid"]})
        self.ev(f"the human: {c['line']}")
        self.request_advice("human review of the record")
        return "Noted. It goes into the record at the next checkpoint, and the planner has been told."

    def record_edit(self, ch: dict) -> str:
        why = " ".join(str(ch.get("why") or "").split())
        changes, what = [], []
        if ch.get("milestones") is not None:
            ms, base = str(ch["milestones"]).strip() + "\n", read_text(self.p.milestones)
            prob = milestone_edit_problem(self.p, base, ms)
            if prob:
                raise ValueError(f"the milestones can't be used: {prob}")
            if ms.strip() != base.strip():
                diff = milestones_diff(base, ms)
                summary = "; ".join(f"{d['id']} {d['change']}" for d in diff) if base else "set up for the first time"
                changes.append({"do": "milestones_replace", "text": ms, "base": base, "why": why,
                                "line": f"The human edited the milestones ({summary})"})
                what.append(f"the milestones ({summary})")
        if ch.get("goals") is not None and not str(ch["goals"]).strip():
            raise ValueError("Enter a scientific objective.")
        if not self.record_on() and not ch.get("goals"):
            raise ValueError("Start the project record with a scientific objective.")
        if ch.get("goals") is not None and str(ch["goals"]).strip() != read_text(self.p.objective).strip():
            changes.append({"do": "goals_replace", "text": str(ch["goals"]).strip() + "\n", "why": why,
                            "line": "The human edited the scientific objective"})
            what.append("the scientific objective")
        if ch.get("capabilities") is not None:
            raw_caps = str(ch["capabilities"]).strip()
            caps = (raw_caps + "\n") if raw_caps else ""
            base_caps = read_text(self.p.capabilities)
            cprob = capabilities_problem(caps)
            if cprob:
                raise ValueError(f"the capabilities can't be used: {cprob}")
            if caps.strip() != base_caps.strip():
                cdiff = capabilities_diff(base_caps, caps)
                csum = "; ".join(f"{d['id']} {d['change']}" for d in cdiff) if base_caps.strip() else "set up for the first time"
                changes.append({"do": "capabilities_replace", "text": caps, "base": base_caps, "why": why,
                                "line": f"The human edited the technical capabilities ({csum})"})
                what.append(f"the technical capabilities ({csum})")
        if not changes:
            return "Nothing changed."
        for c in changes:
            self.check_closures(c)
            c.update(by="human", t=time.time(), eid=secrets.token_hex(6))
        self.hold_record("", changes)
        with self.lock:
            self.st["tells"].setdefault("planner", []).append(
                f"The human edited {' and '.join(what)}" + (f": {why}" if why else "")
                + f". The new version takes effect at the next checkpoint (read {cfg.RECORD_DIR}/ then).")
            self.save()
        for c in changes:
            self.feed_add({"kind": "human_change", "line": c["line"], "eid": c["eid"]})
            self.ev(f"the human: {c['line']}")
        return "Saved. It goes into the record at the next checkpoint, and the planner has been told."

    def feed_add(self, entry: dict) -> None:
        try:
            with self.lock, self.p.feed.open("a") as f:
                f.write(json.dumps(dict(entry, t=time.time(), run=self.st.get("run_id"))) + "\n")
        except OSError as e:
            cfg.log.error("couldn't write to the feed: %s", e)

    def results_since(self, tid: str, mark: int) -> list:
        """Only results with a verified central copy may reach independent review and the Feed."""
        from .collection import reviewed_ids
        with self.lock:
            return reviewed_ids(self, tid)

    def queue_publication(self, event):
        """Queue a checkpoint or rollback under the same lock as its state transition."""
        row = dict(event, run=self.st["run_id"], event_id=secrets.token_hex(12), t=time.time())
        self.st.setdefault("unpublished_steps", []).append(row)
        return row["event_id"]

    def flush_steps(self, recover=False) -> None:
        """Recover step, checkpoint and rollback publication from one durable queue."""
        def identity(row):
            if row.get("event_id"):
                return row.get("run"), row["event_id"]
            return row.get("run"), row.get("team"), row.get("step")
        with self.lock:
            pending = self.st.get("unpublished_steps", [])
            if not pending:
                return
            seen = set()
            try:
                with self.p.feed.open("a+b") as f:
                    if recover:
                        f.seek(0)
                        for line in f:
                            try:
                                e = json.loads(line)
                            except (ValueError, UnicodeError):
                                continue
                            if isinstance(e, dict) and (e.get("event_id") or
                                                        (e.get("kind") == "step" and e.get("finalized"))):
                                seen.add(identity(e))
                    if f.tell():
                        f.seek(-1, os.SEEK_END)
                        if f.read(1) != b"\n":
                            f.write(b"\n")
                    for row in pending:
                        if identity(row) not in seen:
                            f.write((json.dumps(row) + "\n").encode())
                            seen.add(identity(row))
                    f.flush()
                    os.fsync(f.fileno())
            except OSError as exc:
                cfg.log.warning("Keeping unpublished events for feed retry: %s", exc)
                return
            self.st.pop("unpublished_steps", None)
            self.save()
            if not self.st.get("code_cleanup") and any(e.get("kind") == "step" and strategy.material(e) for e in pending):
                self.request_advice("new review evidence")

    def step_feed(self, tid: str, n: int, verdicts: dict, directive_held_back: bool = False) -> dict:
        t, wd, d = self.team(tid), self.team_dir(tid), self.step_dir(tid, n)
        commits = []
        if t.get("phase_head") and is_git(wd):
            try:
                commits = git(wd, "log", "--format=%h %s", "-n", "30", f"{t['phase_head']}..HEAD").splitlines()
            except RuntimeError:
                pass
        src = rel(d, self.repo) + os.sep
        single_rev = any(v in ("SKIPPED", "MISSING", "UNAVAILABLE") for v in verdicts.values())
        objections = {r: review_excerpts(read_text(d / f"review-{r}.md"))
                      for r, v in verdicts.items() if v == "CHANGES"}
        fixed = {r: corrected_steps(read_text(d / f"review-{r}.md"))
                 for r, v in verdicts.items() if v == "OK"}
        note = ""
        if (verdicts.get("science") in ("OK", "CHANGES", "OFF_TRACK") and not self.st.get("code_cleanup")
                and t.get("coder_status") != "WAITING" and not t.get("review_wake_step")):
            note = strip_markers(section(read_text(d / "review-science.md"), "For the human"))[:850]
        held = [c for c in self.pending_record() if str(c.get("src", "")).startswith(src)]
        return {"kind": "step", "team": tid, "step": n, "workstream": t.get("workstream"),
                "finalized": True, "run": self.st.get("run_id"), "t": time.time(),
                "objections": objections, "corrected": fixed, "coder_seconds": t.get("coder_seconds"),
                "milestone": t.get("milestone"), "directive": t.get("step_directive", t.get("directive")),
                "directive_kind": step_directive_kind(t),
                "mode": t.get("step_mode", t.get("mode", "exploration")),
                "assignment": t.get("assignment"),
                **({"launch_step": t["launch_step"]} if t.get("launch_step") else {}),
                "status": t.get("coder_status"), "verdicts": verdicts,
                "single_reviewed": single_rev,
                **({"science_note": note} if note else {}),
                **({"invalidates_evidence": True} if any(c.get("do") == "claim_status" and
                    c.get("status") in ("refuted", "retracted", "contested") for c in held) else {}),
                **({"directive_held_back": True} if directive_held_back else {}),
                "summary": strip_markers(section(read_text(d / "coder.md"), "For the human")),
                "commits": commits, "results": self.results_since(tid, t.get("results_mark") or 0),
                **({"result_conflicts": t["result_batch"]["conflicts"]} if (t.get("result_batch") or {}).get("conflicts") else {}),
                "record": [c["line"] for c in held], "record_ids": [c.get("eid") for c in held]}

