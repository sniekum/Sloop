"""Exploration progress is a science-review judgment, independent of registry volume."""
from __future__ import annotations

import re

from . import config as cfg
from .cleanup import is_cleanup

GUIDANCE = (
    "**Exploration:** Ask one focused question. What is the cheapest authorized observation that "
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
