"""Exploration progress is a science-review judgment, independent of registry volume."""
from __future__ import annotations

import re

from . import config as cfg
from .cleanup import is_cleanup
from .record import parse_record_lines, step_directive_kind

GUIDANCE = (
    "**Exploration (scout or test):** Ask one focused question. What is the cheapest authorized observation that "
    "could change the decision? Run it in step one if feasible. Allow one preparation step by default. "
    "Only for a concrete blocker or a genuinely new component, explain extra preparation on a line "
    "`PREP_EXCEPTION: <reason and next measurement>`. Never add confirmation chores by habit. "
    "For explanations, include competing predictions, comparator and next decision under "
    "`### Hypotheses & test` or Objective. Initial observations and bounded searches are welcome. "
    "Cut unnecessary work when replanning."
)

CONSTRAINTS = (
    "In `## Human constraints` in NOTEBOOK.md, distinguish `[always]` from `[confirmation-only]`. "
    "Revisit existing entries against their sources, including on the first checkpoint after an upgrade. "
    "Keep unclassified constraints binding. Never weaken human instructions, required repository rules, "
    "data custody, spend, compute, access, frozen evidence or method requirements. "
    "Carry relevant always-binding constraints into every directive. Carry confirmation-only procedures "
    "only into confirmation. A prior planner's checklist is not a human instruction."
)

CLASSIFY = (
    "Before VERDICT write exactly one line `PROGRESS: MEASUREMENT`, `PROGRESS: LAUNCH`, "
    "`PROGRESS: PREPARATION` or `PROGRESS: BLOCKED`. Judge the evidence, regardless of logged row counts. "
    "MEASUREMENT means an observation that tests the scientific question, including a negative or useful "
    "diagnosis. LAUNCH requires a real experiment started and monitored under WAITING. Rehearsals, "
    "infrastructure, tests of tooling and repeat checks are PREPARATION even if they produce metrics or "
    "run in the background. BLOCKED means an external dependency prevented progress. "
    "Don't give measurement credit to invalid evidence."
)


def active(t, cleanup=None):
    mode = t.get("step_mode", "unknown") if t.get("step") else t.get("mode", "exploration")
    return (mode == "exploration" and not is_cleanup(t.get("workstream"))
            and not (cleanup and cleanup.get("status") == "running" and cleanup.get("team") == t.get("id")))


def classify(report, waiting):
    text = report.replace("**", "").replace("`", "")
    marks = re.findall(
        r"^[ \t]*(?:[-*][ \t]+)?PROGRESS:[ \t]*(MEASUREMENT|LAUNCH|PREPARATION|BLOCKED)(?:[ \t]*[.:—–-][^\n]*)?[ \t]*$",
        text, re.M,
    )
    if len(marks) != 1 or (marks[0] == "LAUNCH" and not waiting):
        return "unclassified"
    return marks[0].lower()


def notice(t):
    if step_directive_kind(t) == "build":
        return []
    n = t.get("prep_streak", 0)
    if not n:
        return []
    lead = "Reminder" if n == 1 else "EXPLORATION STALLED"
    return [f"**{lead} · {n} preparation step{'s' if n > 1 else ''} without a scientific measurement.** "
            "Prioritize the smallest real test now. If blocked, name the blocker and what could resolve it. "
            "Drop optional process work. Never bypass safety or invent a result.", ""]


def record(t, progress, directive):
    """Advance exactly once, in the same phase save as the reviewed step. Return the escalation level."""
    if progress in ("measurement", "launch"):
        t["prep_streak"] = 0
        t.pop("prep_reason", None)
    if progress != "preparation":
        return 0  # External blockers and missing classifications don't clear a streak.
    n = t["prep_streak"] = t.get("prep_streak", 0) + 1
    clean_dir = directive.replace("**", "").replace("`", "")
    exception = re.search(r"^[ \t]*(?:[-*][ \t]+)?PREP_EXCEPTION:[ \t]*(\S[^\n]*)", clean_dir, re.M)
    reason = exception[1].strip() if exception else ""
    t["prep_reason"] = "" if reason.startswith("<") else reason[:300]
    if n == 3 and not t["prep_reason"]:
        return 3
    if n >= 4:
        return 4
    return 0


def build_notice(t):
    n = t.get("build_directive_streak", 0)
    if n < 2:
        return []
    return [f"**{t.get('id')} has worked on {n} builds without a reviewed measurement.** "
            "Verify that another build is essential. Prefer the smallest test of the question it unblocks."]


def science_objection(t):
    """A job keeps its original directive until collection and review."""
    if t.get("science_unresolved_directive") == (t.get("step_directive") or t.get("directive")):
        return t.get("science_unresolved_step")


def build_exempt_eligible(t, row, report, every, cleanup=None):
    """Passive counterfactual only. Evaluate against pre-review counters, including deferred checks."""
    if (not active(t, cleanup) or step_directive_kind(t) != "build"
            or t.get("coder_status") != "STEP_DONE" or row.get("results")
            or t.get("mode_warnings") or t.get("wait_dropped") or t.get("review_wake_step")
            or t.get("wait") or t.get("build_pending") or science_objection(t)
            or t.get("steps_since_cp", 0) + 1 >= every):
        return False
    new = t.get("build_last_directive") != (t.get("step_directive") or t.get("directive"))
    count = 0 if new else t.get("build_steps_in_directive", 0)
    if (count + 1) % 3 == 0 or t.get("build_directive_streak", 0) + int(new) >= 2:
        return False
    edits, errors = parse_record_lines(report)
    return not errors and not any(e["do"].startswith("claim_") for e in edits)


def build_review(t, progress, verdicts, confirmation_evidence=False):
    """Called once at review commit. Return local or global reassessment, preserving waits."""
    if t.get("review_wake_step") or t.get("build_last_step") == t["step"]:
        return ""
    build = step_directive_kind(t) == "build"
    accepted = all(verdicts.get(role) == "OK" for role in ("bugs", "science"))
    if not build:
        if accepted and (progress == "measurement" or confirmation_evidence):
            t.update(build_directive_streak=0, build_rechecks=0, build_last_directive=None,
                     build_steps_in_directive=0, build_pending="")
        return ""
    t["build_last_step"] = t["step"]
    directive = t.get("step_directive") or t.get("directive")
    if not t.get("build_last_directive") or t["build_last_directive"] != directive:
        t["build_last_directive"] = directive
        t["build_steps_in_directive"] = 0
        t["build_directive_streak"] = t.get("build_directive_streak", 0) + 1
        if t["build_directive_streak"] % 3 == 0:
            t["build_pending"] = "global"
    t["build_steps_in_directive"] += 1
    if t["build_steps_in_directive"] % 3 == 0:
        t["build_rechecks"] = t.get("build_rechecks", 0) + 1
        if t["build_rechecks"] >= 2:
            t["build_pending"] = "global"
        elif not t.get("build_pending"):
            t["build_pending"] = "local"
    if t.get("wait"):
        return ""
    due = t.pop("build_pending", "")
    if due == "global":
        t["build_rechecks"] = 0
    return due


def review_args(kind, args):
    """Cap explicit effort without changing the model, CLI, permissions or an already lower setting."""
    mid, effort = cfg._parse_args_model_effort(args)
    if kind == "agy":
        suffix = cfg._EFFORT_SUFFIX_RE.search(mid)
        if not suffix or suffix[1] in ("low", "medium"):
            return args
        variants = cfg.model_catalog().get("agy_variants", {}).get(mid[:suffix.start()], {}).get("variants", {})
        target = variants.get("medium") or variants.get("low")
        if not target:
            return args
        return [target if a == mid else "--model=" + target if a == "--model=" + mid else a for a in args]
    if kind not in ("claude", "codex") or effort not in cfg.EFFORT_ORDER[:cfg.EFFORT_ORDER.index("medium")]:
        return args
    out = list(args)
    for i, arg in enumerate(args):
        if kind == "claude" and arg == "--effort" and i + 1 < len(out):
            out[i + 1] = "medium"
        elif kind == "claude" and arg.startswith("--effort="):
            out[i] = "--effort=medium"
        elif kind == "codex" and i and args[i-1] in ("-c", "--config") and arg.startswith("model_reasoning_effort="):
            out[i] = 'model_reasoning_effort="medium"'
    return out


def summary(recent, run):
    rows = []
    for e in reversed(recent):
        if e.get("run") != run:
            continue
        if e.get("kind") == "rollback":
            break
        if e.get("kind") == "step" and e.get("exploration_progress"):
            rows.append(e)
            if len(rows) == 10:
                break
    if not rows:
        return None
    times = [e["review_seconds"] for e in rows if e.get("review_seconds") is not None]
    return {"total": len(rows), "reviews": round(sum(times) / len(times)) if times else None,
            **{key: sum(e["exploration_progress"] == key for e in rows)
               for key in ("measurement", "launch", "preparation", "blocked", "unclassified")}}
