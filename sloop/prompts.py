"""Rulebook loading, marker formatting, and PROTOCOL.md generation."""
from __future__ import annotations

import re
from pathlib import Path

from . import config as cfg
from .util import mtime, read_text


# Distinct from a human reply and from None (an agent resolved the question in its terminal).
NO_ASK = object()
_ORDER = "ORDER_MET: {oid}: YES: {evidence}"
ORDER_FORM = _ORDER.format(oid="O<n>", evidence="<one-line evidence>")
ORDER_PATTERN = re.compile(_ORDER.format(oid=r"(O\d+)", evidence=r"(\S.*)").replace(" ", r"\s*"))
NO_ASK_GUIDANCE = (
    "**No-ask mode is on.** Do not ask the human questions or wait for input, even for strategic choices. "
    "Use your best judgment, choose a defensible path and briefly report the decision and assumptions. "
    "Stay within existing permissions, project constraints and budget. Never infer approval. If an action "
    "requires permission or unavailable access, defer that action, explain the blocker and continue authorized "
    "work. If nothing is feasible, report that honestly. Never claim completion or pass a review without evidence."
)


_COMPARISON = """```jsonl
{"id":"example-order","team":"t1","step":17,"mode":"exploration","commit":"abc123","command":"python trial.py order","seed":7,"comparison_group":"order-test","arm":"order","is_baseline":true,"primary_metric":"accuracy","metric_direction":"max","dataset":"names","split":"dev","target":"choice","budget":"100 trials","unit":"fraction","denominator":100,"metrics":{"accuracy":0.60}}
{"id":"example-model","team":"t1","step":17,"mode":"exploration","commit":"abc123","command":"python trial.py model","seed":7,"comparison_group":"order-test","arm":"model","is_baseline":false,"primary_metric":"accuracy","metric_direction":"max","dataset":"names","split":"dev","target":"choice","budget":"100 trials","unit":"fraction","denominator":100,"metrics":{"accuracy":0.70}}
```"""


class NoAskBlocked(RuntimeError):
    """We cannot proceed safely without a valid agent report."""


def rules_dir() -> Path:
    return Path(cfg.RULES_DIR).expanduser() if cfg.RULES_DIR else cfg.BASE_DIR / "rules"


def rules_signature() -> tuple:
    d = rules_dir()
    return tuple(mtime(d / name) for name in cfg.RULE_FILES.values()) + (str(getattr(cfg, "AUTONOMY_MODE", "high")),)


def load_rules(no_ask: bool = False, autonomy: str = None) -> dict:
    """The editable parts of the agents' rulebook (rules/*.md). Notes in <!-- --> are for the human only."""
    auto = str(autonomy if autonomy is not None else getattr(cfg, "AUTONOMY_MODE", "high") or "high").strip().lower()
    out, missing = {}, []
    for key, name in cfg.RULE_FILES.items():
        text = read_text(rules_dir() / name)
        if not text:
            missing.append(name)
        if no_ask:
            text = re.sub(r"<!-- when-asking -->.*?<!-- /when-asking -->", "", text, flags=re.S)
        if auto != "high":
            text = re.sub(r"<!-- high-autonomy -->.*?<!-- /high-autonomy -->", "", text, flags=re.S)
        out[key] = re.sub(r"<!--.*?-->", "", text, flags=re.S).strip()
    m = re.match(r"((?:>[^\n]*(?:\n|$))+)", out["writing"])  # writing.md's leading quote: the per-task reminder
    if m:
        out["reminder"] = " ".join(x.lstrip(">").strip() for x in m.group(1).splitlines()).strip() or cfg.DEFAULT_REMINDER
        out["writing"] = out["writing"][m.end():].strip()
    else:
        out["reminder"] = cfg.DEFAULT_REMINDER
    out["missing"] = missing
    out["no_ask"] = no_ask
    out["autonomy"] = auto
    return out


def marker_lines(key: str, no_ask: bool = False) -> list:
    out = []
    for v in cfg.MARKERS[key]:
        if no_ask and v == "NEEDS_HUMAN":
            continue
        line = f"    {key}: {v}" + (": <one-line reason>" if v == "NEEDS_HUMAN" else "")
        if v in cfg.MARKER_HINTS:
            line += f"      ({cfg.MARKER_HINTS[v]})"
        out.append(line)
    return out


def marker_options(key: str, no_ask: bool = False) -> str:
    return " | ".join(f"{key}: {v}" + (": <reason>" if v == "NEEDS_HUMAN" else "")
                      for v in cfg.MARKERS[key] if not no_ask or v != "NEEDS_HUMAN")


def protocol_text(L, role: str = None) -> str:
    """Generate PROTOCOL.md (role=None) or concise role-specific protocol ('coder', 'reviewer', 'planner')."""
    goals = ", ".join(f"`{g}`" for g in L.st["goal_files"]) or "(none listed)"
    res = cfg.RESULTS_FILE
    wait_cmd = " (or `WAIT_FOR: cmd <shell command that exits 0 when done>`)" if cfg.ALLOW_WAIT_COMMANDS else ""
    k = cfg.TEAM_ROLES
    autonomy = str(getattr(cfg, "AUTONOMY_MODE", "high") or "high").strip().lower()
    r = L.rules
    no_ask = r.get("no_ask", False)
    if r.get("autonomy") != autonomy:
        r = load_rules(no_ask=no_ask, autonomy=autonomy)
    rec = L.record_on()
    has_ms = rec and bool(L.milestones())
    can = "; ".join(f"{key} {', '.join(cfg.ROLE_TITLE[x].lower() for x in who)}" for key, who in cfg.RECORD_CAN.items()
                    if not key.startswith("FINDING_"))
    can_st = "; ".join(f"{st}: {', '.join(cfg.ROLE_TITLE[x].lower() for x in who)}" for st, who in cfg.CLAIM_STATUS_CAN.items())
    record = f"""
## The project record (`{cfg.RECORD_DIR}/`, relative to the repository root)
The project's scientific objective, milestones and claims live in `{cfg.RECORD_DIR}/`, in the repository. Read them; **never edit or commit anything in `{cfg.RECORD_DIR}/`**. The loop updates it at every checkpoint from the record lines in your reports.
- `{cfg.OBJECTIVE_FILE}`: the scientific objective: the question, why it matters, what success looks like, how the work is tested, and the terms it uses.
- `{cfg.CAPABILITIES_FILE}` (when present): the project's 3–6 technical capabilities (`C1`, `C2`, …), separating each capability's stable **Idea** (what it must accomplish — owned by the human) from its evolvable **Approach** (current or planned method/algorithm) and **Status**.
- `MILESTONES.md` (optional): milestones `M1`, `M2`, …, each with a status, an objective and "done when" criteria.
- `CLAIMS.md`: project and milestone claims with their status and evidence, from `claims.jsonl`.
- `decisions.jsonl`: the human's answers to questions, and changes to the milestones, with reasons.

{r['claims']}

### Record lines
To change the record, put record lines in a `## Record` section of your report, one change per line, using only the kinds your role may write (or a fenced ```` ```record ```` / ```` ```json ```` JSON array of objects with `"do"` and the same fields):
    CLAIM_NEW: <project or milestone ID>: <claim-id>: <the claim, in one sentence>
    CLAIM_EVIDENCE: <claim-id>: <a result id from the experiment registry, a file path, or a commit>: <what it shows, in one plain sentence>
    CLAIM_STATUS: <claim-id>: <status>: <one-line reason>
    MILESTONE_STATUS: <milestone>: <status>: <one-line reason>
    MILESTONE_NOTE: <milestone>: <where it stands, in one to three plain sentences>
    MILESTONE_CHECK: <milestone>: <a "Done when" criterion's number, from 1>: <{' | '.join(cfg.CHECK_STATES)}>: <one plain sentence>
    CAPABILITY_STATUS: <capability, e.g. C1>: <{' | '.join(cfg.CAPABILITY_STATUSES)}>: <one-line plain reason>
    CAPABILITY_APPROACH: <capability, e.g. C1>: <current implemented or planned technical method/algorithm in 1–3 clear sentences>
    HYPOTHESIS_SET: <stable id, e.g. H1 or H-CA2n, preserve notebook spelling>: <scope, e.g. M1 or workstream>: <concise falsifiable claim (<=260 chars) — NOT a task or engineering recipe; optional '; Next test: ...'>
    HYPOTHESIS_STATUS: <id>: <{' | '.join(cfg.HYPOTHESIS_STATUSES)}>: <why belief changed (optional [evidence: exp-1, exp-2]); or use a fenced ```record JSON object with prediction, observation, interpretation, evidence_ids, next_test>
- A hypothesis `statement` must be **1–2 concise sentences (<=260 chars)** making a **falsifiable claim about the underlying mechanism, data, or failure cause**—never a next-turn to-do, an engineering/harness recipe (`Adding/Pairing/Replacing <implementation details> unlocks passing <gate>`), infrastructure parentheticals (Docker, sandboxing, turn counts, fallback authorizations), or an unfalsifiable hedge (`—or identifies the minimum…`). Put the concrete experiment or engineering change in `Next test` / `next_test`. Good: `The agent fails the benchmark because single-pair probing exhausts its turn budget before verification, not inability to separate causal directions.` Bad: `Adding 8-triple batched probing (charging per-triple cost) unlocks passing the 15/15 gate—or identifies the minimum turn limit.` Skip `HYPOTHESIS_SET` for routine setup, engineering, or open sweeps that aren't testing a falsifiable claim yet.
- A claim id is short, lowercase, with dashes (for example `heldout-acc-beats-baseline`). A new claim needs a new id; put its CLAIM_NEW line before any other line about it.
- The last part of a CLAIM_EVIDENCE line is for the human, who reads it under the claim with the source a click away: say what this source shows for the claim, in plain words and with the numbers that matter (for example: `Random directions of the same size changed the answer on only 4% of held-out inputs.`). Linking a source again replaces that sentence.
- Claim statuses: {', '.join(cfg.CLAIM_STATUSES)}. A new claim starts as proposed. Who may set each status: {can_st}. An agent cannot mark `supported` a claim it proposed itself; another agent must review and support it.
- In a fenced JSON supported CLAIM_STATUS, science alone may add `"replication_ids":["original","repeat"]` after checking a distinct, concordant repeat of this claim, or `"external_registration_ids":["result-id"]` after independently verifying a timestamped external registration predates observation. Attach the evidence first and explain verification in why. A baseline is no repeat.
- Who may write each kind: {can}; CLAIM_STATUS as above.
- Milestone statuses: {', '.join(cfg.MILESTONE_STATUSES)}. MILESTONE_NOTE replaces the milestone's "Where it stands" line; MILESTONE_CHECK marks how one of its "Done when" criteria is going (met, partly met, not yet, or no longer needed), with the reason. The human reads both at the top of the milestone's page. A milestone can only be marked `done` once every "Done when" criterion is `met` or `moot`, no claim on it is `contested`, and at least one claim on it is `supported`.
- Capability statuses (when `{cfg.CAPABILITIES_FILE}` exists): {', '.join(cfg.CAPABILITY_STATUSES)}. A capability's **Idea** belongs to the human; the planner updates its **Approach** (`CAPABILITY_APPROACH`) and **Status** (`CAPABILITY_STATUS`) as experiments validate, revise, or replace methods.

- Changes take effect at the next checkpoint. Until then, refer to the claims you created by their ids; the loop checks every line and asks you to fix any that are wrong.
""" if rec else ""
    record_coder = f"""
## The project record (`{cfg.RECORD_DIR}/`, read-only)
Read `{cfg.RECORD_DIR}/` (`{cfg.OBJECTIVE_FILE}`, `MILESTONES.md` if present, `CLAIMS.md`); **never edit or commit anything in `{cfg.RECORD_DIR}/`**.
Check `CLAIMS.md` first. Use CLAIM_EVIDENCE for the same scope. Routine runs need no claim.
To propose a claim or attach evidence, add a `## Record` section (full record rules in `PROTOCOL.md`):
    CLAIM_NEW: <project or milestone ID>: <claim-id>: <the claim, in one sentence>
    CLAIM_EVIDENCE: <claim-id>: <result id, file path, or commit>: <what it shows, in one plain sentence with key numbers>
- Claim ids are lowercase with dashes. Put `CLAIM_NEW` before `CLAIM_EVIDENCE` for a new claim. You may propose/retract claims, not mark your own claim `supported`.
""" if rec else ""
    record_reviewer = f"""
## The project record (`{cfg.RECORD_DIR}/`, read-only)
Read `{cfg.RECORD_DIR}/` (`{cfg.OBJECTIVE_FILE}`, `MILESTONES.md` if present, `CLAIMS.md`); **never edit or commit anything in `{cfg.RECORD_DIR}/`**.
Science reviewers should consolidate same-scope duplicates into the existing claim, preserving relevant evidence.
To update claims in a `## Record` section (full record rules in `PROTOCOL.md`):
    CLAIM_NEW: <project or milestone ID>: <claim-id>: <the claim, in one sentence>
    CLAIM_EVIDENCE: <claim-id>: <result id, file path, or commit>: <what it shows, in one plain sentence with key numbers>
    CLAIM_STATUS: <claim-id>: <{' | '.join(cfg.CLAIM_STATUSES)}>: <one-line reason>
- Who may set each status: {can_st}. An agent cannot mark `supported` a claim it proposed itself.
""" if rec else ""
    if rec and not has_ms:
        scope = ("This project has no milestones. Use `project` as the scope of CLAIM_NEW. "
                 "Omit milestone fields in results and plans. Do not emit MILESTONE_* lines.\n")
        record = "\n".join(line for line in record.splitlines()
                           if not line.startswith(("    MILESTONE_", "- Milestone statuses:"))) + "\n" + scope
        record_coder += scope
        record_reviewer += scope
    milestone_fmt = "### Milestone (the id of the milestone it advances, e.g. M2)\n" if has_ms else ""
    plain_fmt = ("### In plain words (for the human: a title of a few words on the first line, then one or two sentences "
                 "on what this work is for and what will come out of it; no codes, file names or thresholds)\n"
                 if rec else "")
    res_extra = ', "milestone": "M2", "claims": ["<claim-id>", "..."]' if rec else ""
    res_note = ("\n  `milestone` and `claims` tag the result with what it bears on; to link it to a claim as evidence, "
                "also write a CLAIM_EVIDENCE line in your report.") if rec else ""
    owns = ("owns the plan (`PLAN.md`) and `NOTEBOOK.md`, keeps the milestones' status up to date in the project "
            "record" + ("" if no_ask else ", and proposes changes to the milestones") if rec else
            "owns the objective, the milestones, `NOTEBOOK.md` and the plan (`PLAN.md`)")
    notebook = ("progress with evidence, decisions, open questions (the objective, milestones and claims are "
                f"in `{cfg.RECORD_DIR}/`)" if rec else
                "the objective, milestones and their status, findings with evidence, decisions, open questions")
    planner_rec = (f"\n{r['milestones']}\n- **Milestones:** tie each workstream to the milestone it advances (`### Milestone` "
                   "in PLAN.md). Set milestone statuses with MILESTONE_STATUS lines. " + ("Keep the current milestones." if no_ask else
                   "To change the milestones themselves, write a proposal (your checkpoint task card says where). "
                   "The human approves or rejects it.") + "\n\n### How to write the objective and milestones\n"
                   + r["goals_milestones"]) if rec else ""
    if rec and not has_ms:
        owns = "owns PLAN.md and NOTEBOOK.md under the human's objective"
        res_extra = ', "claims": ["<claim-id>", "..."]'
        res_note = "\n  Link a result to a claim as evidence with CLAIM_EVIDENCE in your report."
        planner_rec = ("\nOrganize workstreams by question or task. Use project claims for decision-relevant "
                       "results. At a limit or when the objective is answered, use PLAN: CHECK_IN. "
                       "Only the human can conclude a project without milestones.")
    lead_note = ("Team 1 (ID `t1`) works in its own git worktree on its own branch." if cfg.ISOLATE_LEAD_TEAM else
                 "Team 1 (ID `t1`) works in the main checkout.")
    autonomy_note = (
        "- **Autonomy mode: high (strategic check-ins only).** Coders and reviewers must not use `NEEDS_HUMAN` for "
        "scientific, experimental, or implementation judgment calls — or for disagreements with each other (use "
        "`CHANGES` / `OFF_TRACK` so the planner resolves them); escalate only for hard external access/credential "
        "blockers or truly destructive/irreversible actions. The planner acts on its own recommended option for all "
        "routine decisions within scope and checks in with the human only when a significant line of inquiry closes "
        "or deadlocks and broad strategic direction or re-scoping is needed."
        if autonomy == "high" else
        "- **Autonomy mode: standard.** Escalate via `NEEDS_HUMAN` when objectives or milestones are materially "
        "ambiguous, two agents disagree twice on the same point, a fork carries substantial trade-offs, or an action "
        "is destructive/expensive."
    )
    ask_option = "" if no_ask else " | NEEDS_HUMAN: <reason>"
    question_rules = "" if no_ask else """- When you use **NEEDS_HUMAN**, write a `## Question for the human` section (see below).
- For a question confined to one team, a coder or step reviewer may put `QUESTION_SCOPE: TEAM` immediately above the final `STATUS: NEEDS_HUMAN` or `VERDICT: NEEDS_HUMAN` line. This may let other teams keep working. Omit it for permissions, shared resources, budget, cross-team dependencies or any uncertainty.
"""
    intro_note = (
        f"_Generated by herdr_loop.py from its rules folder; don't edit. Durable human constraints live in `{cfg.LOOP}/NOTEBOOK.md` "
        f"(`## Human constraints`); legacy `{cfg.LOOP}/NOTES.md` is honored read-only if present._"
    )
    role_subtitle = f" ({role.upper()} reference · full protocol in `PROTOCOL.md`)" if role else ""
    head = f"""\
# Research loop protocol{role_subtitle}
{intro_note}
_Paths below are relative to your working directory._

## Who's who
- **PLANNER** ({cfg.PLANNER['kind']}): {owns}. Decides when work runs in parallel, and is the human's point of contact.
- Work happens in **teams**, one per workstream (up to {cfg.MAX_TEAMS} at once). Each team has:
  - a **CODER** ({k['coder']['kind']}): does the work one step per turn inside its team's directive, choosing its own steps;
  - a **BUG REVIEWER** ({k['bugs']['kind']}): checks that the code is correct and the results are reproducible;
  - a **SCIENCE REVIEWER** ({k['science']['kind']}): checks that the science is sound and that the work advances the scientific objective.
- {lead_note} Parallel teams work in their own git worktrees on their own branches; the script merges their work into the main branch at every checkpoint.
- **Optional Swarm Exploration (inside a team):** Only when requested or approved by the human, each explorer model independently proposes ideas for open slots. The Planner groups them by mechanism and assigns distinct approaches to up to {cfg.SWARM_MAX_EXPLORERS} **SWARM EXPLORERS** working in parallel in separate git worktrees. The team’s Bug and Science reviewers compare all candidates before the Planner decides.

A script runs the loop and hands out work as **task cards** (`*.task.md`): each says what to read and which file to write.
You never message the other agents; everything goes through files in `{cfg.LOOP}/`. Don't commit anything in `{cfg.LOOP}/`.

## Shared files (in `{cfg.LOOP}/`)
- Planning documents: {goals}; plus `KICKOFF.md`, the human's kickoff prompt, if present.
- `NOTEBOOK.md`: the planner's living summary ({notebook}) and `## Human constraints` (durable human preferences and guardrails). Only the planner edits it.
- `PLAN.md`: the planner's current plan, one section per workstream. `DIRECTIVE.md`: your team's part of it.
- `NOTES.md` (legacy, read-only if present): older standing instructions from the human. **They override this protocol where the two conflict.** New constraints live in `NOTEBOOK.md` (`## Human constraints`).
- `{res}` (relative to the repository root): the experiment registry, one JSON object per line.
- `steps/NNNN/`, `checkpoints/cNN/`, `inbox/` (messages with the human), `archive/` (older material, compressed).

## Rules for everyone
{r['everyone']}
{"- " + NO_ASK_GUIDANCE if no_ask else autonomy_note}
- The **last line** of the file you write must be exactly one of the marker lines your task card lists.
{question_rules}- **Standing orders.** If the evidence meets an active condition on the card, add `{ORDER_FORM}` immediately above your final marker. Use its exact ID. Omit the line if uncertain.
- The human may also message you directly. Handle it, and still finish your current task card.

## Writing for the human
{r['writing']}
"""
    coder_sec = f"""
## CODER
- **One coherent investigation per step.** Batch cheap related tests within the directive's scope. Both reviewers examine the cumulative diff, evidence and report at the step boundary.
{r['coder']}
- Commit your work with clear messages.
- **Experiments.** Append completed results only to the file named on your task card. Sloop collects them into `{res}`. Each needs a unique ID, team, step, research mode, commit, command, seed and key metrics. Only the coder appends rows after gathering results. Background workers write artifacts and logs. For exploration use one row per experiment or coherent sweep and link the complete trial table.
  `{{"id":"dev-17","team":"t1","step":17,"mode":"exploration","commit":"...","command":"...","seed":7,"metrics":{{"score":0.7,"baseline":0.6}},"artifacts":["runs/17/trials.json"],"hypothesis_ids":["H1","H2"],"notes":"Development only"{res_extra}}}`{res_note}
  For a reported comparison, give each arm its own row with the same group, metric, direction (`max` or `min`), units, denominator, dataset, split, target and budget. Mark the baseline. Example only, replace every value:
{_COMPARISON}
  Exploration may include informal `hypothesis` and `expected` alongside `metrics` and interpretation in `notes`. Never backfill a prediction after observing results. For confirmation only, use `"mode":"confirmation"` and one row per registered trial. Include `hypothesis`, `expected`, `thresholds`, `registration` (path or ID), `config`, `manifest`, exposure and evaluation references. Link the prediction and observation by ID. Keep immutable observations separate.
- **Long jobs** (more than a few minutes): start them in the background with output logged to a file, make them create a done-marker file when they finish (for example `... > runs/exp7/train.log 2>&1 && touch runs/exp7/DONE`), and end the step with `STATUS: WAITING` plus a `WAIT_FOR: file <path>` line{wait_cmd} (and optionally `WAIT_LOG: <log-path>` so the dashboard can show live progress). Don't sit in a turn waiting; the loop wakes you when the job finishes.
- Report: `## For the human` (see Writing for the human: Headline, then incremental bullets) · `## For the team` (Did · Commits · Ran · Results and evidence scope · Decisions · Next){"" if no_ask else ", and only if needed `## Question for the human`"}.
- Marker: `STATUS: STEP_DONE | DIRECTIVE_DONE | WAITING{ask_option}`. `DIRECTIVE_DONE` only takes effect when both reviewers pass the step (`VERDICT: OK`); if either returns `CHANGES`, you continue on the directive to handle the MUST FIX items.
"""
    reviewer_sec = f"""
## BUG REVIEWER, every step
{r['bugs']}

## SCIENCE REVIEWER, every step
{r['science']}
- The experiment registry is `{res}`.

## Both reviewers
- Review independently: don't read the other reviewer's review of the same step. Don't edit code or commit.
- In exploration, limit step review to the diff and targeted verification of the result or launch. No optional assignments, unrelated suites or broad audits. Write **MUST FIX** for blockers and up to three lines of notes. The science reviewer classifies progress as directed on the card. An operational test alone is preparation.
- In confirmation, use **MUST FIX** (blocking) · **SHOULD FIX** · **Notes** · optionally **Suggested next**. MUST FIX is for correctness and validity problems.
- Add a `## For the human` section only if something in your review changes the big picture for the human.
- Marker: `VERDICT: OK | CHANGES | OFF_TRACK{ask_option}`. OK = no MUST FIX; CHANGES = at least one MUST FIX; OFF_TRACK = the work is drifting from the directive or the objective, or going in circles (this calls an early checkpoint).
"""
    checkpoints_sec = f"""
## Checkpoints (every {L.N} steps per team, or earlier)
- Each active team's reviewers assess their workstream: the bug reviewer its engineering health, the science reviewer its scientific progress and direction. Marker: `ASSESSMENT: ON_TRACK | DRIFTING | STUCK{ask_option}`. The planner owns direction: give it your evidence and your honest read.
- The **PLANNER** then updates `NOTEBOOK.md`, writes `PLAN.md` only when continuing, and reports its decision. CHECK_IN returns an answer at a full checkpoint and pauses without a follow-up plan. Marker: `PLAN: CONTINUE | CHECK_IN | COMPLETE{ask_option}`. COMPLETE means the scientific objective is met and ends the loop{" (every non-dropped milestone must be `done`)." if has_ms else " (without milestones use CHECK_IN for human sign-off)." if rec else "."}
"""
    planner_sec = f"""
## PLANNER
{r['planner']}
- **Workstreams:** the first workstream always goes to Team 1. Keep a workstream's name to let its team continue; drop it to end it (its work is merged).
- **Messages from the human:** answer them plainly (see Writing for the human) and turn requests into the actions your task card lists.{planner_rec}

## Swarm Exploration (opt-in only)
{r.get('swarm', '')}
"""
    plan_fmt_sec = f"""
## PLAN.md format
Each workstream may include `### Mode`, followed by `exploration` (the default when omitted) or `confirmation`. Repeat confirmation explicitly on each new assignment that requires it. The same format applies to local replans. To connect a workstream to a research question, optionally put its exact ID on the line after `### Question`. Leave unrelated and engineering work unassigned. Name the activity in `### Kind` (scout, test, build). Confirmation requires test. For scout and test in exploration, aim for one question and an immediate measurement. Only when extra preparation is essential, include a standalone `PREP_EXCEPTION: <reason and next measurement>` line under Guidance. Sloop includes the resolved mode in DIRECTIVE.md.
```
# Plan P###
## Workstream: <short-name>
{milestone_fmt}### Mode
exploration
### Kind
test
{plain_fmt}### Objective (the scientific question and the decision it informs)
### Hypotheses & test (optional comparison, predictions and distinguishing observation)
### Why (the milestone or scientific goal it serves)
### Done when (concrete evidence: metrics, tests, figures)
### Out of scope (disallowed data, compute, scoring changes, or other teams' files)
### Guidance (permitted data/compute, frozen protocols, pitfalls, reviewer concerns worth addressing)
## Workstream: <another-short-name>
...
```
"""
    if role == "coder":
        return head + coder_sec + record_coder
    if role == "reviewer":
        return head + reviewer_sec + checkpoints_sec + record_reviewer
    if role == "planner":
        return head + checkpoints_sec + planner_sec + record + plan_fmt_sec
    return head + coder_sec + reviewer_sec + checkpoints_sec + planner_sec + record + plan_fmt_sec
