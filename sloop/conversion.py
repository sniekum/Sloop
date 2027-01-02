"""Reviewed conversion from staged research to objective-led planning. No model calls or Git commands."""
from __future__ import annotations

import json
import re
import time

from . import record_apply as files
from .record import parse_milestones, parse_capabilities
from .summary_util import stable_hash
from .util import Paths, jsonl_dicts, read_text, section, sock_path

VERSION = 1
JOURNAL = "objective-conversion.json"
RECONCILED = "objective-reconciliation.json"


def _paths(p):
    return dict(objective=p.objective, capabilities=p.capabilities, milestones=p.milestones,
                decisions=p.decisions, progress=p.progress, notebook=p.notebook, instructions=p.instructions,
                state=p.state, pending=p.pending, plan=p.plan, knowledge=p.knowledge, notes=p.notes)


def _inputs(p):
    return {k: None if (data := files._read(path)) is None else data.decode("utf8")
            for k, path in _paths(p).items()}


def _commitment(row):
    return dict(id=row["id"], title=row["title"], status=row["status"], objective=row["objective"],
                criteria=row["done_when"], dependencies=row["depends_on"], notes=row["notes"],
                source=row["source"], conclusion=row["stands"])


def preview(repo):
    p = Paths(repo)
    if not repo.is_dir() or p.record.is_symlink() or p.root.is_symlink():
        raise ValueError("Use a local project with unlinked controller and research folders.")
    data = _inputs(p)
    state = json.loads(data["state"] or "{}")
    pending = json.loads(data["pending"] or "{}").get("events", [])
    ms = parse_milestones(data["milestones"] or "")
    active = [m for m in ms if m["status"] not in ("done", "dropped")]
    caps = parse_capabilities(data["capabilities"] or "")
    orders = [o for o in state.get("orders", []) if o.get("active")]
    proposals = [a for a in state.get("proposals", []) if a.get("status") == "pending"]
    blockers = []
    if not ms:
        blockers.append("No historical milestones to convert.")
    elif len({m["id"] for m in ms}) != len(ms):
        blockers.append("Resolve duplicate milestone IDs before converting.")
    elif not required(p):
        blockers.append("This project's earlier commitments have already been converted.")
    if state.get("branch"):
        from .gitops import git
        if git(repo, "rev-parse", "--abbrev-ref", "HEAD") != state["branch"]:
            blockers.append(f"Switch to the run branch {state['branch']} first.")
    if state.get("checkpoint") or pending or state.get("code_cleanup"):
        blockers.append("Finish the checkpoint, queued record edits or maintenance first.")
    if state.get("pending") or state.get("review_errors"):
        blockers.append("Resolve pending questions and reviewer errors first.")
    for tid, team in state.get("teams", {}).items():
        if team.get("active") and any(team.get(k) for k in
                ("step", "wait", "wait_result", "wait_review_wake", "swarm", "pending_swarm")):
            blockers.append(f"Finish the active step or job for {tid} first.")
    if not (data["objective"] or "").strip():
        blockers.append("Set a scientific objective first.")
    links = {m["id"]: [c["id"] for c in caps if m["id"] in c["milestones"]] for m in ms}
    from .research_plan import _strip_instructions_header
    return dict(version=VERSION, project=str(repo), revision=stable_hash(data),
                history=[_commitment(m) for m in ms], proposals=proposals, pending=pending, orders=orders,
                links_for_review=links, legacy_notes=data["notes"], current_plan=data["plan"],
                objective=data["objective"], capabilities=data["capabilities"],
                human_instructions=(_strip_instructions_header(data["instructions"])
                                    if data.get("instructions") is not None
                                    else section(data["notebook"] or "", "Human constraints")),
                earlier_strategy=section(data["notebook"] or "", "Research plan"),
                progress=json.loads(data["progress"] or "{}"), blockers=blockers,
                review=dict(approved=False, strategy=" ".join(m["objective"] or m["title"] for m in active),
                    criteria={m["id"]: ["objective"] * len(m["done_when"]) for m in active},
                    instructions=[m["id"] + " depends on " + m["depends_on"] for m in active if m["depends_on"]],
                    replace_orders={o["id"]: "" for o in orders if o.get("event") == "milestone_done"},
                    resolve_proposals={a["id"]: "" for a in proposals}))


def _checked(p, draft):
    expected = preview(p.repo)
    review = draft["review"]
    if expected["blockers"]:
        raise ValueError(" ".join(expected["blockers"]))
    if {**draft, "review": expected["review"]} != expected:
        raise ValueError("Stale or changed inventory. Preview this project again.")
    if review.get("approved") is not True:
        raise ValueError("Review every commitment and approve the mapping before applying.")
    if set(review) != set(expected["review"]) or not isinstance(review.get("instructions"), list):
        raise ValueError("Use only the review fields in the preview.")
    for key in ("criteria", "replace_orders", "resolve_proposals"):
        if set(review[key]) != set(expected["review"][key]):
            raise ValueError(f"Missing or unknown {key}.")
    if not set(expected["review"]["instructions"]).issubset(
            t for t in review["instructions"] if isinstance(t, str)):
        raise ValueError("Account for each dependency in the binding instructions.")
    for text in [*review["replace_orders"].values(), *review["resolve_proposals"].values(),
                 *review["instructions"]]:
        if not isinstance(text, str) or not text.strip() or len(text.splitlines()) != 1:
            raise ValueError("Every outstanding order and proposal requires an explicit disposition.")
    if not isinstance(review["strategy"], str) or (review["criteria"] and not review["strategy"].strip()):
        raise ValueError("Provide a short research plan for outstanding work.")
    return review


def _criteria(data, draft):
    assignments = draft["review"]["criteria"]
    tests = []
    for m in draft["history"]:
        if m["id"] not in assignments:
            continue
        destinations = assignments[m["id"]]
        if not isinstance(destinations, list) or len(destinations) != len(m["criteria"]):
            raise ValueError("Account for every open criterion.")
        for value, dest in zip(m["criteria"], destinations):
            if dest not in ("objective", "objective:confirmation"):
                raise ValueError("Keep binding criteria under the objective. Capability links are context only.")
            # A reviewer can flag a locked test described only in legacy prose. Never infer
            # custody from a keyword or remove a pre-existing confirmation requirement.
            if dest == "objective:confirmation" and "[confirmation]" not in value.lower():
                value = "[confirmation] " + value
            tests.append(f"- {value} (from {m['id']})")
    if tests:
        obj = data["objective"].rstrip()
        header = re.search(r"(?im)^##[ \t]+Success criteria[ \t]*$", obj)
        if not header:
            obj += "\n\n## Success criteria"
            end = len(obj)
        else:
            next_section = re.search(r"(?m)^#{1,2} ", obj[header.end():])
            end = header.end() + next_section.start() if next_section else len(obj)
        tail = "\n" + obj[end:] if end < len(obj) else ""
        data["objective"] = obj[:end].rstrip() + "\n" + "\n".join(tests) + "\n" + tail


def _updated(data, draft):
    from .research_plan import _CONSTRAINTS, _PLAN, _format_instructions, _strip_instructions_header
    review, now = draft["review"], time.time()
    updated = dict(data)
    _criteria(updated, draft)
    text = " ".join(review["strategy"].split())
    notes = _PLAN.sub("", data["notebook"] or "")
    existing_inst = (_strip_instructions_header(data["instructions"])
                     if data.get("instructions") is not None
                     else section(notes, "Human constraints"))
    notes = _CONSTRAINTS.sub("", notes, count=1)
    notes = re.sub(r"\n{3,}", "\n\n", notes).strip()
    added_inst = "\n".join("- " + t for t in review["instructions"])
    combined_inst = "\n".join(x for x in (added_inst, existing_inst) if x.strip()).strip()
    if combined_inst or data.get("instructions") is not None:
        updated["instructions"] = _format_instructions(combined_inst)
    plan_block = f"## Research plan\n{text}" if text else ""
    parts = [x for x in (notes, plan_block) if x]
    updated["notebook"] = ("\n\n".join(parts) + "\n") if parts else ""
    if data["state"]:
        state = json.loads(data["state"])
        state["planning_basis"] = "objective"
        for order in state.get("orders", []):
            if order["id"] in review["replace_orders"]:
                replacement = review["replace_orders"][order["id"]]
                event = replacement if replacement in ("next_checkpoint", "directive_done", "step_done") else ""
                order.update(when="" if event else replacement, event=event, prior_event=order["event"])
        for proposal in state.get("proposals", []):
            if proposal["id"] in review["resolve_proposals"]:
                proposal.update(status="superseded", disposition=review["resolve_proposals"][proposal["id"]])
        for t in state.get("teams", {}).values():
            t.pop("milestone", None)
        for a in state.get("agents", {}).values():
            a["fresh"] = True
        if state.get("phase") != "done":
            state.update(paused=True, research_plan=dict(text=text, at=now, reason="Approved conversion"),
                         checkpoint=dict(id=len(state.get("checkpoints", [])), stage="merge",
                                         at=now, reason="Plan afresh after conversion"))
        updated["state"] = json.dumps(state, indent=2)
    receipt = dict(kind="objective_conversion", version=VERSION, by="human", t=now,
                   previous_revision=draft["revision"], criteria=review["criteria"],
                   original=stable_hash(data["milestones"]),
                   local_review_required=bool(review["instructions"] or draft["human_instructions"] or
                                              draft["orders"] or draft["proposals"] or draft.get("legacy_notes")))
    prior = data["decisions"] or ""
    updated["decisions"] = prior + ("\n" if prior and not prior.endswith("\n") else "") + json.dumps(receipt) + "\n"
    return updated


def required(p):
    path = p.root / JOURNAL
    journal = files._read(path)
    if journal and not json.loads(journal).get("finished"):
        return True
    if not p.milestones.exists() or not parse_milestones(read_text(p.milestones)):
        return False
    digest = stable_hash(files._read(p.milestones).decode("utf8"))
    return not any(d.get("kind") == "objective_conversion" and d.get("original") == digest
                   for d in jsonl_dicts(p.decisions))


def _receipt(p):
    return next((d for d in reversed(jsonl_dicts(p.decisions))
                 if d.get("kind") == "objective_conversion"), None)


def inventory(p):
    """Inspect a stopped copy locally. No private text goes into the tracked receipt."""
    from .standards import criteria
    receipt = _receipt(p)
    raw = files._read(p.root / JOURNAL)
    journal = json.loads(raw or "{}")
    original = journal.get("before") or {}
    mapped = journal.get("after") or {}
    verified = bool(receipt and journal.get("finished") and journal.get("direction") == "after"
                    and stable_hash(original) == receipt.get("previous_revision"))
    from . import research_plan
    current = research_plan.instructions(p)
    state = json.loads(read_text(p.state) or "{}")
    orders = {o["id"]: o for o in state.get("orders", [])}
    tests = criteria(read_text(p.objective), read_text(p.capabilities))
    issues, rows, changes = {}, [], {}
    if receipt and not verified and receipt.get("local_review_required", True):
        issues["local"] = "Local conversion record missing. Restore or review all restrictions, dependencies and stops."
    if verified:
        review = journal["review"]
        limits = (research_plan._strip_instructions_header(original["instructions"])
                  if original.get("instructions") is not None
                  else section(original.get("notebook") or "", "Human constraints"))
        for i, line in enumerate([*limits.splitlines(), *review["instructions"]]):
            if not line.strip():
                continue
            if line.strip() not in {s.strip() for s in current.splitlines()} and "- " + line.strip() not in current.splitlines():
                # An edited live notebook supersedes a historical snapshot. Only
                # loss of the local constraints altogether blocks a later start.
                (changes if current.strip() else issues)[f"instruction-{i}"] = line
        if original.get("notes") and original["notes"] != read_text(p.notes):
            issues["legacy"] = "Legacy project restrictions have changed."
        previous = json.loads(original.get("state") or "{}")
        for before in previous.get("orders", []):
            if not before.get("active"):
                continue
            oid = before["id"]
            order = orders.get(oid, {})
            replacement = review["replace_orders"].get(oid)
            if not order or order.get("then") != before.get("then"):
                issues["order-" + oid] = "Missing or changed action."
            elif order.get("active"):
                if replacement and (order.get("event") != replacement or order.get("when")):
                    issues["order-" + oid] = "Confirm the replacement condition and how it will be enforced."
                elif not replacement and any(order.get(k) != before.get(k) for k in ("event", "when")):
                    issues["order-" + oid] = "The scheduled condition has changed."
            rows.append(dict(original=before, replacement=replacement, current=order))
        saved = json.loads(mapped.get("state") or "{}")
        for key, why in review["resolve_proposals"].items():
            if not any(a["id"] == key and a.get("status") == "superseded" and a.get("disposition") == why
                       for a in saved.get("proposals", [])):
                issues["proposal-" + key] = "Proposal disposition missing."
    # An explicit local resolution is pinned to the receipt and to the reviewed
    # constraints and active orders. A branch change cannot reuse that decision.
    key = stable_hash([receipt, current, read_text(p.notes), issues, [v for v in orders.values() if v.get("active")]])
    approved = json.loads(files._read(p.root / RECONCILED) or "{}")
    if approved.get("revision") == key and all(approved.get("resolutions", {}).get(i) for i in issues):
        issues = {}
    return dict(changed_since_conversion=changes, converted=bool(receipt), local_copy=verified, instructions=current,
                approved_mapping=journal.get("review") if verified else None, orders=rows,
                standards=tests, blocking=issues, revision=key, resolutions={k:"" for k in issues})


def hold(p):
    receipt = _receipt(p)
    if receipt and receipt.get("local_review_required", True) and inventory(p)["blocking"]:
        return ("Review missing or changed local commitments before starting. "
                f"Use herdr_loop.py convert-record --inventory --repo {p.repo}")
    return ""


def reconcile(p, draft):
    from .team_checkout import checkout_lock
    with checkout_lock(p.repo):
        if sock_path(p.repo).exists():
            raise ValueError("Stop the controller before reviewing local commitments.")
        expected = inventory(p)
        replies = draft.get("resolutions") or {}
        if (not expected["blocking"] or dict(draft, resolutions=expected["resolutions"]) != expected
                or set(replies) != set(expected["blocking"])
                or not all(isinstance(r, str) and r.strip() for r in replies.values())):
            raise ValueError("Review the current inventory and document a resolution for every hold.")
        path = p.root / RECONCILED
        files._publish(path, files._digest(files._read(path)),
                       json.dumps(dict(revision=draft["revision"], resolutions=replies, t=time.time())))
    return "Recorded the local review. Existing research and schedules are unchanged."


def convert(repo, draft=None, *, restore=False):
    from .team_checkout import checkout_lock
    p = Paths(repo)
    if not repo.is_dir() or p.record.is_symlink() or p.root.is_symlink():
        raise ValueError("Conversion requires a local project with unlinked record and controller folders.")
    p.root.mkdir(exist_ok=True)
    with checkout_lock(repo):
        if sock_path(repo).exists():
            raise ValueError("Stop the Sloop controller before converting or restoring.")
        path = p.root / JOURNAL
        saved = files._read(path)
        if saved:
            journal = json.loads(saved)
            if journal["version"] != VERSION or journal["project"] != str(repo):
                raise ValueError("Conversion belongs to another project or version.")
            if not restore and journal["id"] != stable_hash(draft):
                raise ValueError("A different conversion already exists. Review the saved mapping.")
        elif restore:
            raise ValueError("No conversion to restore.")
        else:
            _checked(p, draft)
            before = _inputs(p)
            if draft["revision"] != stable_hash(before):
                raise ValueError("Project changed after preview.")
            journal = dict(version=VERSION, project=str(repo), id=stable_hash(draft), review=draft["review"],
                           before=before, after=_updated(before, draft), finished=False)
        a, b = ("after", "before") if restore else ("before", "after")
        if journal["finished"] and journal.get("direction") == b:
            return "Already applied." if not restore else "Already restored."
        paths = _paths(p)
        writes = []
        for key, old in journal[a].items():
            digest = files._digest(old.encode() if old is not None else None)
            args = paths[key], digest, journal[b][key]
            if files._check(*args):
                writes.append(args)
        journal.update(finished=False, direction=b)
        started = json.dumps(journal)
        files._publish(path, files._digest(saved), started)
        path.chmod(0o600)
        for args in writes:
            files._publish(*args)
        files._publish(path, files._digest(started.encode()), json.dumps(dict(journal, finished=True)))
    return "Restored previous files." if restore else "Converted. Review the research file changes before resuming."
