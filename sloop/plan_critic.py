"""A single independent challenge between checkpoint planning and publication."""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import time
from pathlib import Path

from . import config as cfg, strategy
from .cards import _checkpoint_comparisons
from .cleanup import is_cleanup
from .evidence import EvidenceSnapshot
from .herdr import StopLoop
from .jobs import resolve_cross_provider_reviewer
from .prompts import NoAskBlocked, rules_dir
from .record import directive_fields, milestones_problem, plan_milestone
from .util import Paths, heading_body, parse_plan, read_marker, read_text, rel, section, strip_markers


def triggers(loop, cp):
    """Use decisions, not rewritten prose, to decide when to challenge a plan."""
    if (not cfg.PLAN_CRITIC_ENABLED or cp.get("plan_value") != "CONTINUE"
            or cp.get("keep_assignments") or loop.st.get("code_cleanup")):
        return []
    teams = [loop.team(tid) for tid in loop.active_teams()]
    active = {t["workstream"]: t for t in teams if t.get("workstream")}
    reasons = strategy.signals(loop.p, loop.st)
    k = cp["id"]
    if not k:
        reasons.append("initial plan")
    if cp.get("handoff") or cp.get("goal_edits"):
        reasons.append("new human assignment or scope")
    if any(v in ("DRIFTING", "STUCK", "OFF_TRACK") for v in cp.get("assessments", {}).values()) or any(
            t.get("rot_flag") or t.get("build_directive_streak", 0) >= 2 for t in teams):
        reasons.append("review or repeated build concern")
    research = False
    ws = parse_plan(cp["validated_plan"])
    for slug, _, body in ws:
        if is_cleanup(slug):
            continue
        mode, kind, _ = directive_fields(body)
        research |= kind != "build"
        old = active.get(slug, {})
        if mode == "confirmation" and old.get("mode") != mode:
            reasons.append("entering confirmation")
        if k and not old and (kind != "build" or len(ws) > len(active)):
            reasons.append("new workstream")
        prior = old.get("directive_kind")
        if kind in ("test", "scout") and prior in ("test", "scout", "build") and prior != kind:
            reasons.append("change in research approach")
        mid = plan_milestone(body) or ""
        if old and mid != (old.get("milestone") or ""):
            reasons.append("milestone changed")
    if research and k and k % 3 == 0:
        reasons.append("periodic research review")
    if cp.get("proposal_ready"):
        reasons.append("milestone proposal")
    if re.search(r"(?m)^REQUEST_CRITIQUE:[ \t]*\S", read_text(loop.p.cp(k) / "planner.md")):
        reasons.append("planner request")
    edits = cp.get("draft_edits", [])
    if any(e["do"] in ("hypothesis_set", "hypothesis_status") and e.get("status") in
           ("weakened", "falsified", "inconclusive", "abandoned") for e in edits):
        reasons.append("hypothesis challenged")
    opened = {e["hypothesis"] for e in edits if e["do"] == "hypothesis_set"}
    if opened and opened.difference(loop.load_hypotheses()):
        reasons.append("new hypothesis")
    return list(dict.fromkeys(reasons))


def _clip(text, limit):
    data = text.encode()
    return text if len(data) <= limit else data[:max(0, limit - 6)].decode(errors="ignore") + " […]"


def _drafts(streams):
    """Allocate space to each decision before allowing any long section to use the remainder."""
    share = 7200 // max(1, len(streams))
    for slug, _, body in streams:
        if len(body.encode()) <= share:
            brief = body
        else:
            fields = [(k, heading_body(body, k)) for k in (
                "Objective", "Hypotheses & test", "Constraints", "Out of scope", "Done when", "Guidance",
                "Mode", "Kind", "Milestone", "Why")]
            fields = [(k, text) for k, text in fields if text]
            left = share - sum(len(k) + 3 for k, _ in fields)
            brief = "\n".join(f"{k}: {_clip(text, left // len(fields))}" for k, text in fields)
            brief = brief or _clip(body, share)
        yield "Draft " + _clip(slug, 80) + "\n" + brief


def _challenges(loop, teams, snapshot):
    """Prefer unresolved reviewer objections, then prediction misses and other contrary observations."""
    for tid in teams:
        steps = set(loop.team(tid).get("cp_steps") or [])
        best = (0, 0, "")
        for e in snapshot.events:
            if (e.get("kind") != "step" or e.get("team") != tid or e.get("step") not in steps
                    or e.get("run") != loop.st.get("run_id")):
                continue
            concerns = {k: v for k, v in (e.get("objections") or {}).items()
                        if k not in (e.get("corrections") or {}) and v}
            risk = concerns.get("science") or concerns.get("bugs")
            miss = e.get("failed_prediction")
            note = risk or miss or e.get("science_note")
            if note:
                best = max(best, (3 if risk else 2 if miss else 1, e["step"],
                                  str(e.get("summary") if note is True else note)))
        if best[0]:
            yield f"{tid} step {best[1]}, check this concern: " + _clip(best[2], 2000 // len(teams))


def packet(loop, cp):
    """Bound each category. Always point back to complete inputs, including isolated reviews."""
    k, p = cp["id"], loop.p
    d = p.cp(k)
    teams = [cfg.LEAD] if k == 0 else loop.active_teams()
    streams = parse_plan(cp["validated_plan"])
    snapshot = EvidenceSnapshot(p, state=loop.st)
    lines = [read_text(rules_dir() / "plan-critic.md") or read_text(cfg.BASE_DIR / "rules/plan-critic.md"),
             "\n## Proposed work (see the full " + rel(p.plan, loop.repo) + " for details)",
             *_drafts(streams), *_challenges(loop, teams, snapshot),
             strategy.context(p, loop.st, audience="critic", snapshot=snapshot),
             "\n## Evidence (excerpts, with paths relative to the project)",
             "Reasons: " + ", ".join(cp["plan_critique"]["trigger_reasons"])]

    def add(path, text, size):
        lines.append(f"\n### {rel(path, loop.repo)}\n{_clip(text, size)}")

    report = read_text(d / "planner.md")
    add(d / "planner.md", section(report, "For the human") or report, 1400)
    add(d / "planner.md", section(report, "For the team"), 700)
    lines.append("Proposed edits: " + _clip("\n".join(c["line"] for c in cp.get("draft_edits", [])), 1400))
    notes = read_text(p.notebook)
    add(p.notebook, "\n".join(section(notes, x) for x in ("Human constraints", "Current assignment")), 1600)
    if p.kickoff.exists():
        add(p.kickoff, read_text(p.kickoff), 500)
    scope = [cp.get("request"), (cp.get("handoff") or {}).get("text")]
    scope += [e.get("text") for e in loop.pending_record() if e.get("eid") in cp.get("goal_edits", [])]
    lines.append("Human direction: " + _clip("\n".join(filter(None, scope)), 1400))
    lines.append("Check the research/ record (OBJECTIVE.md, MILESTONES.md, CAPABILITIES.md, CLAIMS.md, "
                 "hypotheses.jsonl, knowledge.jsonl) where present. Goal files: " +
                 _clip(", ".join(map(str, loop.st.get("goal_files", []))), 400))
    if cp.get("proposal_ready"):
        add(d / "milestones-proposed.md", read_text(d / "milestones-proposed.md"), 650)
    share = 3900 // max(1, len(teams))
    for tid in teams:
        path = loop.loop_dir(tid) / "DIRECTIVE.md"
        body = read_text(path)
        if body:
            add(path, "\n".join(heading_body(body, h) for h in ("Hypotheses & test", "Objective")), share // 3)
        if not cp.get("planner_only"):
            for role in cfg.REVIEW_ROLES:
                path = loop.cp_dir(tid, k) / f"review-{role}.md"
                text = read_text(path)
                add(path, str(cp.get("assessments", {}).get(f"{tid}.{role}", "")) + " " +
                    (section(text, "For the human") or text), share // 3)
    summaries, comparisons = _checkpoint_comparisons(loop, teams, snapshot=snapshot)
    lines.append("Recent comparisons and observations:\n" +
                 _clip("\n".join(comparisons + list(summaries.values())[-4:]), 1600))
    return _clip("\n".join(lines), 24500)


def choose_model(lead):
    key = "PLAN_CRITIC_MODEL"
    if not cfg.PLAN_CRITIC_MODEL:
        preferred = {"agy": "codex:gpt-6.3-astra@high", "codex": "agy:gemini-4-neon@high"}.get(lead)
        if preferred:
            chosen = cfg.resolve_model_setting(key, preferred)[0]
            if chosen and chosen["ok"]:
                return chosen
    return resolve_cross_provider_reviewer(key, lead, reload=False)[0]


def agent_info(repo: Path, st: dict | None = None, *, planner_kind: str = "", active_cp: dict | None = None) -> dict | None:
    """Build an Agents-tab entry for the read-only Plan Critic (live or stopped)."""
    cfg.reload_if_changed()
    state = st if isinstance(st, dict) else {}
    cp = active_cp if isinstance(active_cp, dict) else (state.get("checkpoint") if isinstance(state.get("checkpoint"), dict) else None)
    cp_info = (cp.get("plan_critique") or {}) if cp else {}
    reviewing = bool(
        cp and cp.get("stage") == "plan_critique"
        and not cp_info.get("outcome") and not cp_info.get("verdict")
    )
    if not cfg.PLAN_CRITIC_ENABLED and not reviewing:
        return None
    lead = planner_kind or (state.get("agents", {}).get("planner") or {}).get("kind") or ""
    if not lead:
        lead = (cfg.resolve_role_spec("planner") or {}).get("kind") or ""
    if reviewing and cp_info.get("model"):
        kind = cp_info.get("provider") or ""
        model_lbl = cp_info.get("model") or ""
        cross_provider = cp_info.get("cross_provider")
    else:
        chosen = choose_model(lead)
        if chosen:
            kind = chosen.get("kind") or ""
            model_lbl = chosen.get("name") or ""
            cross_provider = bool(lead and kind and kind != lead) if (lead and kind) else None
        else:
            _, configured, eff_lbl, _ = cfg.resolve_model_setting("PLAN_CRITIC_MODEL")
            kind = ""
            model_lbl = eff_lbl if configured else "Unavailable"
            cross_provider = None

    repo_path = Path(repo)
    paths = Paths(repo_path)
    candidates = []
    seen_ids = set()
    if cp and isinstance(cp.get("plan_critique"), dict):
        candidates.append((cp.get("id"), cp["plan_critique"], True))
        seen_ids.add(cp.get("id"))
    for entry in reversed(state.get("checkpoints") or []):
        if not isinstance(entry, dict) or not isinstance(entry.get("plan_critique"), dict):
            continue
        cid = entry.get("id")
        if cid in seen_ids:
            continue
        seen_ids.add(cid)
        candidates.append((cid, entry["plan_critique"], False))

    turns = 0
    latest = None
    for cid, info, is_active in candidates:
        outcome = info.get("outcome") or ""
        verdict = info.get("verdict") or ""
        if outcome == "skipped" or (not outcome and not verdict):
            continue
        turns += 1
        if latest is None and cid is not None:
            cfile = paths.cp(int(cid)) / "plan-critique.md"
            latest = {
                "checkpoint": int(cid),
                "outcome": outcome or ("revising" if is_active and verdict == "CHALLENGE" else ""),
                "verdict": verdict,
                "model": info.get("model") or "",
                "provider": info.get("provider") or "",
                "cross_provider": info.get("cross_provider"),
                "trigger_reasons": list(info.get("trigger_reasons") or []),
                "summary": info.get("summary") or "",
                "error": info.get("error") or "",
                "objections": list(info.get("objections") or []),
                "duration_sec": info.get("duration_sec"),
                "file": rel(cfile, repo_path) if cfile.is_file() else "",
            }

    activity = f"reviewing checkpoint c{int(cp['id']):02d}" if reviewing and cp.get("id") is not None else "idle"
    mins = int(max(0.0, time.time() - float(cp.get("stage_started") or time.time())) / 60) if reviewing else 0
    return {
        "label": "plan-critic",
        "name": "",
        "role": "plan_critic",
        "team": None,
        "kind": kind,
        "model": model_lbl,
        "approach": "",
        "swarm_slot": "",
        "activity": activity,
        "min": mins,
        "turns": turns,
        "turns_since_reset": 0,
        "held": None,
        "headless": True,
        "readonly": True,
        "cross_provider": cross_provider,
        "active_reasons": list(cp_info.get("trigger_reasons") or []) if reviewing else [],
        "active_checkpoint": cp.get("id") if reviewing else None,
        "latest_critique": latest,
    }


def _ask(loop, cp, model):
    from .briefing import run_readonly_turn
    from .jobs import sandbox_readonly_cmd
    # Unlike Codex and Claude, agy relies on the OS wrapper to deny project writes.
    if model["kind"] == "agy" and not sandbox_readonly_cmd([], loop.repo):
        return "", "Read-only protection unavailable for this critic"
    text, _, error = run_readonly_turn(model, packet(loop, cp), loop.repo, what="Plan Critic",
                                       timeout=cfg.PLAN_CRITIC_TIMEOUT_SEC, is_stopped=loop.stop_req.is_set)
    return text, error


def _stop(loop):
    if loop.stop_req.is_set():
        raise StopLoop("stop requested")


def review(loop, cp):
    """A saved verdict is the boundary between a fresh read-only call and a planner revision."""
    info = cp["plan_critique"]
    path = loop.p.cp(cp["id"]) / "plan-critique.md"
    start = time.monotonic()
    try:
        if not path.exists():
            lead = loop.agents["planner"].kind
            model = choose_model(lead)
            if not model:
                raise ValueError("No installed critic model")
            info.update(model=model["name"], spec=model.get("spec"), provider=model["kind"],
                        planner_provider=lead, cross_provider=lead != model["kind"])
            loop.save()
            _stop(loop)
            text, err = _ask(loop, cp, model)
            _stop(loop)
            if err or not text.strip():
                raise ValueError(err or "No critic response")
            tmp = path.with_suffix(".tmp")
            tmp.write_text(text)
            tmp.replace(path)
        text = read_text(path)
        marker = read_marker(path, "PLAN_VERDICT")
        if not marker:
            raise ValueError("Invalid critic verdict")
        if marker[0] == "CHALLENGE":
            issues = re.findall(r"(?m)^[ \t]*\d+[.)][ \t]+([^\n]+)", text)
            if not 1 <= len(issues) <= 3 or re.findall(r"(?m)^[ \t]*(\d+)[.)][ \t]+", text) != [
                    str(n + 1) for n in range(len(issues))]:
                raise ValueError("Expected one to three numbered concerns")
            info["objections"] = [{"concern": _clip(x, 600)} for x in issues]
        info.update(verdict=marker[0], summary=_clip(" ".join(text.splitlines()[:-1]), 300))
        if marker[0] == "APPROVE":
            info["outcome"] = "approved"
    except StopLoop:
        raise
    except Exception as exc:
        _stop(loop)
        info.update(outcome="error_skipped", summary=_clip(str(exc), 240))
        loop.ev(f"Plan Critic unavailable. Keeping the validated plan: {info['summary']}")
    finally:
        info["duration_sec"] = round(time.monotonic() - start, 2)
    loop.save()


# A revision works on a private copy. Never let a failed revision publish a new
# optional file or splice part of a new notebook into an older plan.
_OPTIONAL = ("skills-proposal.json", "knowledge-proposal.json", "milestones-proposed.md")


def _outputs(loop, k):
    d = loop.p.cp(k)
    return {"PLAN.md": loop.p.plan, "NOTEBOOK.md": loop.p.notebook, "planner.md": d / "planner.md",
            **{name: d / name for name in _OPTIONAL}}


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def _draft_name(name):
    f = Path(name)
    return f.stem.lower() + "-draft" + f.suffix


def snapshot(loop, cp):
    k = cp["id"]
    d = loop.p.cp(k) / "draft"
    d.mkdir(exist_ok=True)
    cp["validated_draft"] = {}
    for name, src in _outputs(loop, k).items():
        cp["validated_draft"][name] = _digest(src)
        if src.is_file():
            shutil.copy2(src, d / _draft_name(name))


def _revision_card(loop, k, count):
    folder = rel(loop.p.cp(k), loop.repo)
    return f"""# Plan revision at c{k:02d}

{strategy.planning(loop)}

You own the final decision. Read `{folder}/plan-critique.md` and the complete draft under `{folder}/draft/`.
Treat the critique as advisory evidence. Address each of the {count} numbered concerns once. Preserve
the human's instructions, budget and data limits. Never escalate a disagreement to the human.

If you rename a workstream, update any matching skill nominations and trials in the private proposal.
Edit only files in `{folder}/revision/`. This folder contains private copies of PLAN.md, NOTEBOOK.md and
any optional proposal files. Keep them coherent. If you abandon a proposed change remove its proposal.
Do not edit the live files. You may keep your plan and explain why. Preserve the original report’s valid
record edits and orders unless deliberately revising them. Write the entire replacement planner report
to `{folder}/revision/planner-revised.md` LAST. Include ## For the human and a brief explanation of
important changes and any disagreements. Include a separate ## Critique decisions section, one line per
item in the same order, using these formats (replace the numbers and reasons):
1. REVISE: <what changed, and why>
2. OVERRULE: <why the original direction is better>
Keep ## Record and other original sections where applicable. End with PLAN: CONTINUE, or PLAN: CHECK_IN
only when the assignment is answered or no authorized work remains. Never certify completion here.
"""


def _decisions(text, issues):
    lines = strip_markers(section(text, "Critique decisions")).splitlines()
    answers = [re.fullmatch(r"(\d+)[.)]\s*(REVISE|OVERRULE):\s*(\S.*)", l.strip()) for l in lines if l.strip()]
    if len(answers) != len(issues) or any(not m or int(m[1]) != n for n, m in enumerate(answers, 1)):
        raise ValueError("Each concern needs one numbered REVISE or OVERRULE reason")
    return [dict(issue, decision=m[2].lower(), reason=_clip(m[3], 400)) for issue, m in zip(issues, answers)]


def _validate_revision(loop, cp, folder):
    k, info = cp["id"], cp["plan_critique"]
    out = folder / "planner-revised.md"
    marker = read_marker(out, "PLAN")
    text = read_text(out)
    if not marker or marker[0] not in ("CONTINUE", "CHECK_IN") or not strip_markers(section(text, "For the human")):
        raise ValueError("Invalid revised report or plan decision")
    answers = _decisions(text, info["objections"])
    plan = read_text(folder / "PLAN.md")
    if marker[0] == "CONTINUE":
        problem = plan_problem(loop, plan) or (loop.record_on() and loop.plan_milestones_problem(plan))
        if problem:
            raise ValueError(problem)
    if loop.record_on():
        edits, errors = loop.check_record(loop.agents["planner"], text, rel(loop.p.cp(k) / "planner.md", loop.repo),
                                          {"checkpoint": k})
        if errors:
            raise ValueError(errors[0][1])
    else:
        edits = []
    proposal = folder / "milestones-proposed.md"
    if proposal.exists() and milestones_problem(read_text(proposal), required=True):
        raise ValueError("Invalid revised milestone proposal")
    for name in _OPTIONAL[:2]:
        if (folder / name).exists() and not isinstance(json.loads((folder / name).read_text()), dict):
            raise ValueError("Invalid revised proposal")
    selected = {name: _digest(out if name == "planner.md" else folder / name)
                for name in cp["validated_draft"]}
    if cp["validated_draft"]["NOTEBOOK.md"] and not selected["NOTEBOOK.md"]:
        raise ValueError("Missing revised notebook")
    changed = (marker[0] != cp["plan_value"] or
               any(selected[n] != v for n, v in cp["validated_draft"].items() if n != "planner.md") or
               [e["line"] for e in edits] != [e["line"] for e in cp["draft_edits"]])
    revised = sum(x["decision"] == "revise" for x in answers)
    if bool(revised) != changed:
        raise ValueError("Critique decisions do not match the revised artifacts")
    outcome = "overruled" if not revised else "revised" if revised == len(answers) else "revised_partial"
    return dict(selected=selected, plan=plan, value=marker[0], edits=edits, answers=answers, outcome=outcome)


def revise(loop, cp):
    k, info = cp["id"], cp["plan_critique"]
    d = loop.p.cp(k)
    folder = d / "revision"
    out, task = folder / "planner-revised.md", d / "plan-revision.task.md"
    started = time.monotonic()
    try:
        if not task.exists():
            folder.mkdir(exist_ok=True)
            for name, digest in cp["validated_draft"].items():
                if digest and name != "planner.md":
                    shutil.copy2(d / "draft" / _draft_name(name), folder / name)
        def validate():
            try:
                return _validate_revision(loop, cp, folder)
            except (ValueError, OSError) as exc:
                if out.is_file():
                    (d / "revision-error.txt").write_text(str(exc))
                return None
        _stop(loop)
        result, bad = loop.turn(loop.agents["planner"], task,
                                lambda _: _revision_card(loop, k, len(info["objections"])), validate,
                                f"Fix the revised report or files once. Read `{rel(task, loop.repo)}` and "
                                f"`{rel(d / 'revision-error.txt', loop.repo)}` if present. Write the report last.",
                                f"checkpoint c{k:02d} plan revision", keep=True)
        _stop(loop)
        if bad or not result:
            raise ValueError(read_text(d / "revision-error.txt") or "Missing revised report")
        cp.update(selected_revision=result["selected"], validated_plan=result["plan"],
                  plan_value=result["value"], draft_edits=result["edits"])
        info.update(outcome=result["outcome"], objections=result["answers"])
    except (ValueError, OSError, RuntimeError) as exc:
        _stop(loop)
        info.update(outcome="revision_failed_kept_draft", error=_clip(str(exc), 240))
        loop.ev(f"Revision failed. Keeping the validated draft: {info['error']}")
    info["revision_sec"] = round(time.monotonic() - started, 2)
    loop.save()


def plan_problem(loop, text):
    ws = parse_plan(text)
    if not ws:
        return "the plan has no `## Workstream: <name>` sections"
    if len(ws) > loop.max_teams():
        return f"the plan has {len(ws)} workstreams but at most {loop.max_teams()} can run"
    for _, name, body in ws:
        try:
            directive_fields(body)
        except ValueError as exc:
            return f"{name}: {exc}"


def critique(loop, cp):
    _stop(loop)
    if "plan_critique" not in cp:
        cfg.reload_if_changed()
        reasons = triggers(loop, cp)
        if reasons:
            snapshot(loop, cp)
        cp["plan_critique"] = dict(trigger_reasons=reasons, duration_sec=0)
        if not reasons:
            cp["plan_critique"]["outcome"] = "skipped"
        loop.save()
    info = cp["plan_critique"]
    if not info.get("outcome") and not info.get("verdict"):
        loop.ev(f"c{cp['id']:02d} Plan Critic reviewing: " + ", ".join(info["trigger_reasons"]))
        review(loop, cp)
    if not info.get("outcome") and info.get("verdict") == "CHALLENGE":
        revise(loop, cp)
    _stop(loop)


def promote(loop, cp):
    """Replay the saved decision after interruption. Never mix two revisions at dispatch."""
    paths = _outputs(loop, cp["id"])
    source = loop.p.cp(cp["id"]) / "revision"
    pending = []
    # Validate unchanged drafts too. A separate edit during the critic turn must
    # never publish orders or record edits from a different version of the report.
    for name, expected in cp.get("selected_revision", cp.get("validated_draft", {})).items():
        target = paths[name]
        actual = _digest(target)
        if actual == expected:
            continue
        src = source / ("planner-revised.md" if name == "planner.md" else name)
        if actual != cp["validated_draft"][name] or _digest(src) != expected:
            raise NoAskBlocked(f"{name} changed after review. Reconcile the checkpoint before resuming.")
        pending.append((target, src, expected))
    for target, src, expected in pending:
        if expected is None:
            target.unlink(missing_ok=True)
        else:
            tmp = target.with_suffix(".promoting")
            shutil.copy2(src, tmp)
            tmp.replace(target)


def finalize(loop, cp):
    k = cp["id"]
    _stop(loop)
    promote(loop, cp)
    if cp["plan_value"] == "CONTINUE" and not cp.get("keep_assignments") and read_text(loop.p.plan) != cp["validated_plan"]:
        raise NoAskBlocked("The plan changed during review. Restore the validated plan before resuming.")
    out = loop.p.cp(k) / "planner.md"
    if loop.record_on():
        loop.hold_record(rel(out, loop.repo), cp.get("draft_edits", []))
        loop.check_proposal(loop.agents["planner"], k, cp["planner_started"], repair=False)
    loop.scan_orders(out, loop.agents["planner"])
    info = cp["plan_critique"]
    if info["outcome"] != "skipped":
        loop.ev(f"c{k:02d} Plan Critic ({info.get('model', 'unavailable')}): {info['outcome'].replace('_', ' ')}")


def stale(loop, cp):
    if (("goal_edits" in cp and cp["goal_edits"] != loop.goal_edit_ids())
            or ("record_revision" in cp and cp["record_revision"] != strategy.record_revision(loop.p))):
        restart_planning(loop, cp)
        return True
    return False


def restart_planning(loop, cp):
    """A new assignment at the same checkpoint must not reuse an old PLAN marker or verdict."""
    d = loop.p.cp(cp["id"])
    prior = d / f"superseded-{time.time_ns()}"
    for name in ("planner.md", "planner.task.md", "draft", "revision", "plan-revision.task.md",
                 "plan-critique.md", "revision-error.txt", *_OPTIONAL):
        path = d / name
        if path.exists():
            prior.mkdir(exist_ok=True)
            path.rename(prior / name)
    if cp.get("draft_edits") and loop.record_on():
        loop.hold_record(rel(d / "planner.md", loop.repo), [])
    for key in ("plan_value", "milestone_ids", "goal_edits", "record_revision", "keep_assignments", "previous_plan_time",
                "validated_plan", "validated_draft", "selected_revision", "draft_edits", "proposal_ready",
                "plan_critique"):
        cp.pop(key, None)
    cp.update(stage="planner", stage_started=time.time())
    loop.save()
