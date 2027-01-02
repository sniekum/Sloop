"""Task card builders for Loop (coder, reviewers, checkpoint, planner, local replan, reporter, messages)."""
from __future__ import annotations

import hashlib
import re
import time
from pathlib import Path

from . import config as cfg
from . import exploration, guards, knowledge, skills, strategy
from .history import must_fix_items as _must_fix_items
from .gitops import dirty, git, git_head, is_git
from .cleanup import code_size, planner_end_lines as cleanup_end_lines, planner_lines as cleanup_planner_lines
from .heavy_lock import machine_specs_summary
from .prompts import NO_ASK_GUIDANCE, marker_lines, rules_dir
from .record import (ResultLinks, milestone_link_issues, pending_corrections, result_supersession, step_directive_kind,
                     step_mode as _step_mode, unsettled_results, working_hypotheses)
from .slides import format_slides_review_feedback
from .slides_lint import format_lint_feedback, lint_repo_deck
from .slides_story import format_fit_feedback, inputs_file, load_storyline, story_file, storyline_file
from .storage import disk_notice_for_agent, repo_prior_work
from .util import Agent, clip_words, heading_body, jsonl_dicts, mtime, objective_file, read_marker, read_text, section, strip_markers, team_name


_INLINE_NOTES_MAX = 1600
_INLINE_DIRECTIVE_MAX = 2600


_CONTINUATION_RULE = (
    "Add a line `CONTINUATION: INDEPENDENT` to a workstream only if it can continue during a delayed "
    "checkpoint using its own checkout, stable inputs and already allocated compute. Omit it if the work "
    "needs shared writes, a merge, another team's results, or a decision about permissions or budget."
)


_SWARM_MODE = ("**Research mode: exploration** · Development comparisons only. "
               "Reserve confirmation for a separate directive.")

_PLAN_MODE = (
    "**Research mode per workstream.** Use `### Mode` followed by `exploration` (default on every new "
    "directive) or `confirmation`. Explore until development justifies a formal test. To confirm, name the "
    "frozen candidate, claim, untouched resource and decision rule. Review each held-out criterion against "
    "independent confirmation evidence. Preserve launch conditions for pending jobs. "
    "Name `### Kind` for each directive. Use scout for characterization, test for a prediction or comparison "
    "(required for confirmation), build for a minimal verified capability. Name its downstream question in Why "
    "and concrete verification in Done when. Classify by the uncertainty resolved."
)


def _mode_banner(t):
    mode = _step_mode(t)
    if mode == "unknown":
        return "**Research mode: legacy step.** Preserve its original instructions and evidence scope."
    banner = f"**Research mode: {mode}** · Follow project restrictions in `INSTRUCTIONS.md` (legacy `NOTES.md` if present)."
    if mode == "exploration":
        banner += (" Keep all safety limits and required controls. Leave confirmation-only checklists, "
                   "replication runs and broad inventories for confirmation.")
    kind = step_directive_kind(t)
    if kind != "unknown":
        aim = {"scout": "Describe patterns and failure modes. Suggest explanations only when warranted.",
               "test": "State the prediction or comparison before observing. Distinguish alternatives where applicable.",
               "build": "Verify the smallest capability that unblocks the named research question."}
        banner += f"\n**Activity kind: {kind}** · {aim[kind]}"
    return banner


def _mode_rules(loop, role, mode):
    # Only the applicable rubric goes on this task. The full protocol describes both.
    for line in loop.rule_lines(role):
        if mode != "confirmation" and line.startswith("- **Confirmation.**"):
            continue
        if mode != "exploration" and line.startswith("- **Exploration.**"):
            continue
        yield line


def _correction_review(loop, tid, k):
    """Rotate through old support checks once per checkpoint, sharing work across eligible teams."""
    teams = loop.active_teams() if k else [cfg.LEAD]
    held = {c.get("claim") for c in loop.pending_record() if c.get("do") in ("claim_evidence", "claim_status")}
    sup = result_supersession(jsonl_dicts(loop.p.results))
    queue = []
    for c in jsonl_dicts(loop.p.claims):
        if c.get("status") != "supported" or not c.get("id") or c["id"] in held:
            continue
        proposer = (c.get("history") or [{}])[0].get("by")
        eligible = [t for t in teams if loop.agent_of(t, "science").label != proposer]
        fixes = pending_corrections(unsettled_results(c, sup), sup)
        if fixes and eligible:
            queue.append((eligible, c["id"], list(dict.fromkeys(fixes.values()))))
    if not queue:
        return []
    start = (2 * max(0, k-1)) % len(queue)
    lines = []
    for n, (eligible, cid, refs) in enumerate((queue[start:] + queue[:start])[:2]):
        if eligible[(k+n) % len(eligible)] == tid:
            lines.append(f"- {cid} → {', '.join(refs)}")
    if not lines:
        return []
    a = loop.agent_of(tid, "science")
    return ["## Recheck earlier corrections",
            f"Use `{loop.R(a, loop.p.claims)}` and `{loop.R(a, loop.p.results)}`. Check each claim against "
            "the listed latest corrections and original evidence. In ## Record, attach any missing relevant "
            "corrected IDs with CLAIM_EVIDENCE before CLAIM_STATUS. Reaffirm supported only after independent "
            "verification of the full claim. Contest or refute conflicting claims. If evidence is inaccessible "
            "or inconclusive, explain what remains unresolved. Never rerun old jobs or open sealed data. "
            "An unrelated historical correction alone does not block this assignment.", *lines, ""]


def _checkpoint_steps(loop, a, tid, team, summaries=None):
    modes = team.get("cp_modes", {})
    def describe(n):
        base = f"`{loop.R(a, loop.step_dir(tid, n))}` ({modes.get(str(n), 'unknown')})"
        activity = team.get("cp_kinds", {}).get(str(n))
        if activity and activity != "unknown":
            base += f" · {activity}"
        return base + ((" " + summaries[tid, n]) if summaries and (tid, n) in summaries else "")
    return ", ".join(describe(n) for n in team.get("cp_steps") or []) or "none"


def _checkpoint_comparisons(loop, teams, *, snapshot=None):
    from .evidence import EvidenceSnapshot
    wanted = {(tid, n) for tid in teams for n in loop.team(tid).get("cp_steps") or []}
    if not wanted:
        return {}, []
    snapshot = snapshot or EvidenceSnapshot(loop.p, state=loop.st)
    events = [e for e in snapshot.events if e.get("kind") == "step" and e.get("run") == loop.st.get("run_id")
              and (e.get("team"), e.get("step")) in wanted]
    summaries = {(e["team"], e["step"]): clip_words(e.get("summary") or e.get("status") or "", 85)
                 for e in events}
    links = ResultLinks(loop.p, snapshot.rows, snapshot=snapshot)
    expanded, covered = [], set()
    choices = [e for e in reversed(events) if e.get("objections") or len(e.get("results") or []) >= 2]
    while choices and len(expanded) < 3:
        e = max(choices, key=lambda x: (x["team"] not in covered, bool(x.get("objections"))))
        choices.remove(e)
        covered.add(e["team"])
        facts = [f"{rid} {clip_words(str(links.rows[rid].get('metrics', '')), 75)}"
                 for rid in links.preview(e, 3)]
        if e.get("objections"):
            facts.append("review " + clip_words(str(e["objections"]), 100))
        expanded.append(f"- {e['team']} step {e['step']}: " + " / ".join(facts))
    return summaries, expanded


def _assignment(t):
    job = t.get("wait") or t.get("wait_result") or (t.get("wait_review_wake") or {}).get("wait") or {}
    return ((t.get("directive_kind") + " · ") if t.get("directive_kind") else "") + "mode " + t.get("mode", "exploration") + (
        f", pending job from step {job.get('step', '?')} ({job.get('mode', 'unknown')})" if job else "")


def _quote_block(text: str) -> list:
    """Quote inlined markdown so nested headings/bullets cannot collide with task-card structure."""
    return ["> " + line if line else ">" for line in text.strip().splitlines()]


def _extract_must_fix(review_md: str, limit: int = 2) -> list:
    return [clip_words(item, 140) for item in _must_fix_items(review_md)[:limit]]


def review_objection_keys(role: str, report: str, detail: str = "") -> set:
    """Track individual objections across reordered lists and rewrites of the human summary."""
    items = _must_fix_items(report) or [detail or strip_markers(section(report, "For the team") or report)]
    return {role + ":" + hashlib.sha256(" ".join(item.split()).casefold().encode()).hexdigest()
            for item in items}


def _recent_valid_team_steps(loop, tid: str) -> tuple:
    """Return (steps, rolled_back) for `tid` in the current run after any rollback and above `handoff_floor`."""
    t = loop.team(tid)
    run_id = loop.st.get("run_id")
    floor = int(t.get("handoff_floor") or 0)
    entries = jsonl_dicts(loop.p.feed, 200)
    start = 0
    for i, e in enumerate(entries):
        if e.get("kind") == "rollback" and e.get("run") in (None, run_id):
            start = i + 1
    out = []
    for e in entries[start:]:
        if e.get("kind") != "step" or e.get("team") != tid:
            continue
        if run_id and e.get("run") not in (None, run_id):
            continue
        st_n = int(e.get("step") or 0)
        if st_n <= floor:
            continue
        out.append(e)
    return out, start > 0


def _returning_job(loop, tid):
    t = loop.team(tid)
    if not t.get("launch_step"):
        return []
    text = read_text(loop.loop_dir(tid) / "DIRECTIVE.md")
    question = clip_words(heading_body(text, "Objective"), 450)
    return [f"**Returning job from step {t['launch_step']}** · {t.get('step_directive')} {t.get('milestone') or ''}",
            "Collect and review this job under its launch instructions. "
            "Do not repeat the launch or start a replacement from a newer plan.",
            *(["> " + question] if question else []), ""]


def _prior_measurement(loop, tid):
    """Supply context, leaving the scientific judgment to the reviewer."""
    t = loop.team(tid)
    steps, _ = _recent_valid_team_steps(loop, tid)
    for e in reversed(steps):
        if (e.get("workstream") != t.get("workstream") or e.get("mode") != "exploration"
                or e.get("directive") != t.get("step_directive", t.get("directive"))):
            break
        if e.get("status") == "WAITING" or not e.get("exploration_progress"):
            continue
        if e.get("exploration_progress") in ("preparation", "blocked"):
            continue
        if (e.get("verdicts") or {}).get("bugs") in ("CHANGES", "OFF_TRACK"):
            continue
        if e.get("exploration_progress") != "measurement" or e.get("single_reviewed"):
            break
        n = e["step"]
        report = section(read_text(loop.step_dir(tid, n) / "coder.md"), "For the team")
        excerpt = " ".join((report or e.get("summary") or "").split())
        if excerpt:
            return [f"**Prior reviewed measurement (step {n})** · Compare only if the question still matches.",
                    "> " + clip_words(excerpt, 480)]
        break
    return []


def _latest_coder_handoff(loop, tid: str) -> tuple:
    """Return (step_num, handoff_text) from the newest matching coder report for the current run & workstream."""
    t = loop.team(tid)
    cur_ws = t.get("workstream")
    steps, _ = _recent_valid_team_steps(loop, tid)
    for e in reversed(steps[-8:]):
        if cur_ws and e.get("workstream") and e.get("workstream") != cur_ws:
            continue
        st_n = int(e.get("step") or 0)
        if not st_n:
            continue
        txt = read_text(loop.step_dir(tid, st_n) / "coder.md")
        note = strip_markers(section(txt, "Handoff")).strip() if txt else ""
        if note:
            if len(note) > 2200:
                note = note[:2200].rstrip() + "\n…(truncated)"
            return st_n, note
    return 0, ""


def _team_handoff_lines(loop, a: Agent) -> list:
    """Deterministic orientation snapshot for a fresh team agent with prior steps (zero LLM calls),
    enriched for fresh coders with the latest matching free-form ## Handoff note from step reports."""
    tid = a.team
    if not tid or tid not in loop.st.get("teams", {}):
        return []
    t = loop.team(tid)
    last_step = t.get("last_step")
    floor = int(t.get("handoff_floor") or 0)
    if not last_step or int(last_step) <= floor:
        return []
    all_steps, rolled_back = _recent_valid_team_steps(loop, tid)
    if rolled_back and not all_steps:
        return []
    bullets = []
    steps = all_steps[-3:]
    for e in steps:
        st_n = e.get("step")
        st_code = e.get("status") or ""
        verds = ", ".join(f"{r}={v}" for r, v in sorted((e.get("verdicts") or {}).items()))
        raw_sum = str(e.get("summary") or "").strip()
        gist = ""
        for ln in raw_sum.splitlines():
            ln_s = re.sub(r"^[#>\-*\s]+", "", ln).strip()
            if ln_s and ln_s.lower() not in ("context", "what happened", "summary"):
                gist = clip_words(ln_s, 140)
                break
        meta = "; ".join(x for x in (st_code, verds) if x)
        bullets.append(f"- Step {st_n}" + (f" ({meta})" if meta else "") + (f": {gist}" if gist else ""))
    wd = loop.team_dir(tid)
    if is_git(wd) and git_head(wd):
        try:
            raw_files = git(wd, "log", "--name-only", "--pretty=format:", "-n", "5").splitlines()
            seen_f, recent_files = set(), []
            for f in raw_files:
                f = f.strip()
                if not f or f.startswith(cfg.LOOP + "/") or f in seen_f:
                    continue
                seen_f.add(f)
                recent_files.append(f)
                if len(recent_files) >= 8:
                    break
            if recent_files:
                bullets.append("- Recent files: " + ", ".join(f"`{f}`" for f in recent_files))
        except RuntimeError:
            pass
    prev_dir = loop.step_dir(tid, last_step)
    if prev_dir.exists():
        for role in cfg.REVIEW_ROLES:
            rf = prev_dir / f"review-{role}.md"
            if not rf.exists():
                continue
            mk = read_marker(rf, "VERDICT")
            if mk and mk[0] == "CHANGES":
                mf = _extract_must_fix(read_text(rf), limit=2)
                if mf:
                    bullets.append(f"- Open MUST FIX (step {last_step}, {role}): " + "; ".join(mf))
    note_step, note_text = _latest_coder_handoff(loop, tid) if a.role == "coder" else (0, "")
    if not bullets and not note_text:
        return []
    out = ["### Handoff from recent steps", *bullets]
    if note_text:
        out += ["", f"#### Latest coder handoff note (from step {note_step}; project record and current directive remain authoritative)",
                note_text]
    out.append("")
    return out


def _hypotheses_context_lines(loop) -> list:
    """Selective, bounded view of research/hypotheses.jsonl for planner_card(): active/favored/weakened plus
    only scope-relevant recently ruled-out alternatives (never dumps the full unbounded history)."""
    if not loop.record_on():
        return []
    hyps = [h for h in jsonl_dicts(loop.p.hypotheses) if h.get("id")]
    if not hyps:
        return []
    active_scopes = set()
    for tid in loop.active_teams():
        t = loop.team(tid)
        for k in ("workstream", "milestone"):
            if t.get(k):
                active_scopes.add(str(t[k]).strip().lower())
    active_scopes.add("project")
    order = {"favored": 0, "active": 1, "weakened": 2}
    live = [h for h in hyps if str(h.get("status") or "active").lower() in order
            and not (h.get("transitions") or [{}])[-1].get("retrospective")]
    live.sort(key=lambda h: (
        0 if str(h.get("scope") or "").strip().lower() in active_scopes else 1,
        order.get(str(h.get("status") or "active").lower(), 9),
        h["id"],
    ))
    live = live[:8]
    closed = [h for h in hyps if str(h.get("status") or "").lower() in ("falsified", "inconclusive", "abandoned")]
    def _last_t(h):
        trs = h.get("transitions") or []
        if not trs or not isinstance(trs[-1], dict) or trs[-1].get("retrospective"):
            return 0.0
        return float(trs[-1].get("t") or 0)
    scoped_closed = [h for h in closed if str(h.get("scope") or "").strip().lower() in active_scopes]
    scoped_closed.sort(key=_last_t, reverse=True)
    ruled_out = scoped_closed[:5]
    if not live and not ruled_out:
        return []
    lines = ["### Durable hypothesis ledger (`research/hypotheses.jsonl` — authoritative across resets)"]
    for h in hyps:
        if h.get("aliases"):
            lines.append(f"- Use {h['id']} for notebook name(s) {', '.join(h['aliases'])}. Do not reopen under an alias.")
    for h in live:
        tr = (h.get("transitions") or [None])[-1] or {}
        why = clip_words(str(tr.get("interpretation") or ""), 120)
        evs = ", ".join(str(x) for x in (tr.get("evidence_ids") or [])[:4])
        nxt = clip_words(str(h.get("next_test") or ""), 100)
        line = f"- **{h['id']}** [{h.get('status', 'active')} · {h.get('scope', 'project')}]: {clip_words(h.get('statement', ''), 160)}"
        if nxt:
            line += f" · Next: {nxt}"
        if why and why != "Opened hypothesis":
            line += f" · Latest: {why}" + (f" ({evs})" if evs else "")
        lines.append(line)
    if ruled_out:
        lines.append("- Ruled out / closed (in active scope — don't re-test without a new mechanism):")
        for h in ruled_out:
            tr = (h.get("transitions") or [None])[-1] or {}
            why = clip_words(str(tr.get("interpretation") or ""), 110)
            evs = ", ".join(str(x) for x in (tr.get("evidence_ids") or [])[:3])
            lines.append(
                f"  - **{h['id']}** [{h.get('status')} · {h.get('scope', 'project')}]: "
                f"{clip_words(h.get('statement', ''), 120)}"
                + (f" — {why}" if why else "") + (f" ({evs})" if evs else "")
            )
    lines.append("")
    return lines


class CardsMixin:
    """Task card generators mixed into Loop."""

    ACTIONS_HELP = [
        '{"do": "pause"} · {"do": "resume"} · {"do": "stop"}: pause/resume/stop the whole loop (after the current turns)',
        '{"do": "checkpoint", "reason": "..."}: re-plan after the teams\' current steps (use this for anything that '
        'needs a new plan, e.g. starting a parallel workstream; put the human\'s intent in the reason)',
        '{"do": "tell", "to": "<agent or group>", "text": "..."}: one-off guidance delivered with their next task',
        '{"do": "order", "when": "<condition in plain words>", "then": "stop|pause|notify|checkpoint"}: the agents '
        'check the condition at every step and report when it is met',
        '{"do": "order", "event": "next_checkpoint|directive_done|step_done", "then": "stop|pause|notify"}',
        'Orders add up: a new one never replaces an old one by itself. If the human changes an existing order, add the '
        'new one with "replaces": "O2"; if they drop one, cancel it.',
        '{"do": "cancel_order", "id": "O2"} · {"do": "set", "checkpoint_every": 8} · {"do": "restart", "agent": "..."}',
        '{"do": "swarm", "team": "t1", "goal": "...", "explorers": 3, "max_rounds": 2, "max_local_heavy": 1} '
        'ONLY when the human explicitly asks. Leave approaches open for independent brainstorming unless the human '
        'requires particular methods. Include only those as approaches=["Name A: charter", ...]. '
        'Optional settings include explorers, max_rounds, models="diverse_frontier"|"same", dev_eval, held_out, '
        'and max_local_heavy=1. Repeat the requested team, goal and explorer count exactly.',
    ]

    def header(self, a: Agent, title: str, fresh: bool, *, brief_review=False) -> list:
        ld = (a.cwd / cfg.LOOP) if a.role in ("explorer", "synthesizer") else self.loop_dir(a.team)
        lines = [f"# {title}", "",
                 f"_Task card from herdr_loop.py, {time.strftime('%Y-%m-%d %H:%M')}. You are the "
                 f"**{cfg.ROLE_TITLE[a.role]}**" + (f" of {team_name(a.team)}" if a.team else "") + " in an automated "
                 "research loop._", ""]
        lines += guards.notice(guards.load(self.repo))
        if self.p.no_ask:
            lines += [NO_ASK_GUIDANCE, ""]
        notes_path = ld / "NOTES.md"
        notes_m = mtime(self.p.notes)
        notes_text = read_text(notes_path).strip() if notes_path.exists() else ""
        inline_notes = bool(notes_text and len(notes_text) <= _INLINE_NOTES_MAX)
        inst_path = ld / "INSTRUCTIONS.md"
        inst_m = mtime(self.p.instructions)
        dir_path = ld / "DIRECTIVE.md"
        dir_text = read_text(dir_path).strip() if (a.team and a.role != "planner" and dir_path.exists()) else ""
        inline_dir = bool(dir_text and len(dir_text) <= _INLINE_DIRECTIVE_MAX)
        role_proto_name = (
            "PROTOCOL-coder.md" if a.role == "coder"
            else "PROTOCOL-reviewer.md" if a.role in cfg.REVIEW_ROLES
            else "PROTOCOL-planner.md" if a.role == "planner"
            else "PROTOCOL.md"
        )
        proto_file = ld / role_proto_name if (self.p.root / role_proto_name).exists() else ld / "PROTOCOL.md"
        proto_ref = f"`{self.R(a, proto_file)}`" + (" (full reference: `PROTOCOL.md`)" if proto_file.name != "PROTOCOL.md" else "")
        if fresh:
            lines += ["**Fresh context.** This is your first task in this loop, or your context was just reset. "
                      "Before anything else, read:",
                      f"- {proto_ref}: how the loop works and your role"]
            rd = a.cwd / cfg.RECORD_DIR
            read_list = [] if brief_review else [
                (objective_file(rd), "the project's scientific objective"),
                (rd / cfg.CAPABILITIES_FILE, "the technical capabilities (stable ideas + evolving approaches)"),
                (rd / "CLAIMS.md", "the claims so far, with their evidence"),
                (ld / "INSTRUCTIONS.md", "standing project instructions from the human (read-only during checkpoints)"),
                (ld / "NOTEBOOK.md", "the objective and progress so far" if not self.record_on() else "progress so far"),
            ]
            if a.role == "planner":
                read_list.append((ld / "PLAN.md", "the current plan"))
            elif not inline_dir:
                read_list.append((dir_path, "your team's directive"))
            if notes_text and not inline_notes:
                read_list.append((notes_path, "standing instructions from the human (they override the protocol)"))
            for path, what in read_list:
                if path.exists() and (self.record_on() or path.parent != rd):
                    lines.append(f"- `{self.R(a, path)}`: {what}")
            lines.append("")
            if inline_dir:
                lines += [f"### Current directive (`{self.R(a, dir_path)}`)", *_quote_block(dir_text), ""]
            if inline_notes:
                lines += [f"### Standing instructions (`{self.R(a, notes_path)}` — override the protocol)",
                          *_quote_block(notes_text), ""]
            lines += _team_handoff_lines(self, a)
        elif notes_m > self.st["notes_seen"].get(a.id, 0.0):
            if inline_notes:
                lines += [f"**The human updated `{self.R(a, notes_path)}`** (overrides the protocol where the two conflict):",
                          *_quote_block(notes_text), ""]
            else:
                lines += [f"**The human updated `{self.R(a, notes_path)}`.** Re-read it; it overrides the protocol "
                          "where the two conflict.", ""]
        self.st["notes_seen"][a.id] = notes_m
        inst_seen = self.st.setdefault("instructions_seen", {})
        if not fresh and inst_path.exists() and inst_m > inst_seen.get(a.id, 0.0):
            lines += [f"**Standing project instructions in `{self.R(a, inst_path)}` were updated.** Re-read them before starting.", ""]
        inst_seen[a.id] = inst_m
        proto_m, seen = mtime(self.p.protocol), self.st.setdefault("protocol_seen", {})
        if not fresh and a.id in seen and proto_m > seen[a.id]:
            lines += [f"**The loop's rules changed.** Re-read {proto_ref} before you start.", ""]
        seen[a.id] = proto_m
        tells = self.st["tells"].pop(a.id, [])
        if tells:
            lines += ["**Message from the human:**"] + [f"> {t}" for t in tells] + [""]
        return lines

    def write_block(self, a: Agent, out: Path, key: str, parts: list) -> list:
        cleanup = self.st.get("code_cleanup") or {}
        can_hand_back = out.name == "planner.md" and (not cleanup or
                        (cleanup.get("return_handoff") and cleanup.get("status") == "running"))
        return (["## Write", f"- `{self.R(a, out)}`" + (", with:" if parts else ".")] + [f"  - {p}" for p in parts if p]
                + ["  Its LAST line must be exactly one of:"] + [m for m in marker_lines(key, self.p.no_ask)
                   if "PLAN: CHECK_IN" not in m or can_hand_back]
                + ["", "Then stop and wait for your next task card."])

    def directive_label(self, tid: str) -> str:
        t = self.team(tid)
        return f"{t.get('directive') or 'no directive yet'}, workstream `{t.get('workstream') or '-'}`"

    def last_tag(self):
        for c in reversed(self.st["checkpoints"]):
            if c.get("tag"):
                return c["tag"]
        return None

    def record_lines(self, a: Agent) -> list:
        """Task-card context about the project record, if there is one."""
        if not self.record_on():
            return []
        rd = a.cwd / cfg.RECORD_DIR
        mid = self.team(a.team).get("milestone") if a.team else None
        title = next((m["title"] for m in self.milestones() if m["id"] == mid), "")
        ms_ref = f"`{self.R(a, rd / 'MILESTONES.md')}`, " if self.milestones() else ""
        cap_ref = f"`{self.R(a, rd / cfg.CAPABILITIES_FILE)}`, " if (rd / cfg.CAPABILITIES_FILE).exists() else ""
        return ([f"- Your team's milestone: **{mid}: {title}** (in `{self.R(a, rd / 'MILESTONES.md')}`)"] if mid else []) \
            + [f"- The project record: `{self.R(a, objective_file(rd))}`, {cap_ref}{ms_ref}"
               f"`{self.R(a, rd / 'CLAIMS.md')}` (read-only; you change it with record lines, see \"The project "
               "record\" in PROTOCOL.md)"]

    def record_part(self) -> list:
        """The `## Record` item of a task card's Write block, if there's a project record."""
        return (["`## Record`: check `CLAIMS.md`. Reuse CLAIM_EVIDENCE for decisive repeats. Reserve CLAIM_NEW "
                 "for a distinct result worth citing (see \"The project record\" in PROTOCOL.md for the formats and who may write what)"] if self.record_on() else [])

    def goal_lines(self, a: Agent) -> list:
        lines = ["- Goal files: " + (", ".join(f"`{g}`" for g in self.st["goal_files"]) or "none")]
        if self.p.kickoff.exists():
            lines.append(f"- The human's kickoff prompt: `{self.R(a, self.loop_dir(a.team) / 'KICKOFF.md')}`")
        return lines

    def step_resume_prompt(self, a: Agent, card: Path, out: Path) -> str:
        """Inspect the agent's checkout after it settles. Keep the original one-off instructions intact."""
        if self.st.get("research_sessions"):
            return (f"Resume the interrupted refactor. Re-read `{self.R(a, card)}`. Inspect the partial report "
                    f"`{self.R(a, out)}`, commits, changes, logs and any active jobs. Preserve unrelated changes. "
                    "Do only the remaining work. Never duplicate a job or commit. Finish the original report.")
        t = self.team(a.team)
        ld = self.loop_dir(a.team)
        parts = [
            _mode_banner(t),
            f"Resume step {t['step']} where you left off. Re-read `{self.R(a, card)}` as the original assignment.",
            f"Check the current PROTOCOL.md, DIRECTIVE.md, INSTRUCTIONS.md, NOTEBOOK.md and any NOTES.md in `{self.R(a, ld)}`.",
        ]
        if out.exists():
            parts.append(f"Read your partial report `{self.R(a, out)}` and preserve its useful content.")
        if a.role == "coder":
            skills.check_resume(self, a.team, t["step"], card)
            base = t.get("phase_head")
            if is_git(a.cwd):
                if base:
                    try:
                        commits = git(a.cwd, "log", "-8", "--format=%h", f"{base}..HEAD").splitlines()
                        parts.append(f"Check `git log {base}..HEAD` for this step "
                                     f"(latest commits: {', '.join(commits) or 'none'}).")
                    except RuntimeError:
                        parts.append("The starting commit is unavailable. Check recent history before continuing.")
                if dirty(a.cwd):
                    parts.append("There are uncommitted changes. Check staged, unstaged and untracked files.")
                parts.append("Check git status and preserve unrelated edits.")
            mark = t.get("results_mark") or 0
            file = t.get("step_results") or cfg.RESULTS_FILE
            first = 0 if t.get("step_results") else mark
            count = sum(1 for r in jsonl_dicts(a.cwd / file)[first:] if r.get("id") and r.get("team", a.team) == a.team)
            parts += [f"Check `{file}` from line {first + 1} (possible team results found: {count}, unverified), artifacts and active jobs.",
                      "Verify what is complete. Do only the remaining work for this same step. Do not duplicate "
                      "commits, results or job launches. If work is complete, only finish the report."]
        else:
            parts.append("Continue your independent review. Check what remains against the current work.")
        parts.append(f"Finish `{self.R(a, out)}` with the required final marker from the card.")
        return " ".join(parts)

    def coder_card(self, tid: str, n: int, fresh: bool) -> str:
        a, t = self.agent_of(tid, "coder"), self.team(tid)
        mode = _step_mode(t)
        ld = self.loop_dir(tid)
        L = self.header(a, f"Task card: CODER ({team_name(tid)}), step {n}", fresh)
        L[2:2] = [_mode_banner(t), ""]
        L += _returning_job(self, tid)
        if exploration.active(t, self.st.get("code_cleanup")):
            L[3:3] = exploration.notice(t)
        if self.st.get("deferred_checkpoint") and t.get("independent_continuation"):
            L += ["A checkpoint is due. Continue only within the independent scope of this assignment. "
                  "Stop and report any new dependency before using shared resources or making shared writes.", ""]
        if t.get("new_directive"):
            dir_path = ld / "DIRECTIVE.md"
            dir_txt = read_text(dir_path).strip() if dir_path.exists() else ""
            if fresh and dir_txt and len(dir_txt) <= _INLINE_DIRECTIVE_MAX:
                L += [f"**New directive {t['directive']}** for your team (workstream `{t['workstream']}`): inlined above "
                      f"(also at `{self.R(a, dir_path)}`).", ""]
            elif not fresh and dir_txt and len(dir_txt) <= _INLINE_DIRECTIVE_MAX:
                L += [f"**New directive {t['directive']}** for your team (workstream `{t['workstream']}`, "
                      f"`{self.R(a, dir_path)}`):", *_quote_block(dir_txt), ""]
            else:
                L += [f"**New directive {t['directive']}** for your team (workstream `{t['workstream']}`): read "
                      f"`{self.R(a, dir_path)}` before you start.", ""]
            L += skills.advice(self, tid, n)
            t["new_directive"] = False
        elif fresh:
            L += skills.advice(self, tid, n, reinject=True)
        else:
            L += skills.after_objection(self, tid, n)
        for other in t.get("integrate") or []:
            other_branch = self.team(other).get("branch") if other in self.st["teams"] else None
            if other_branch and self.is_isolated(other):
                L += [f"**First, integrate {team_name(other)}'s work**, which conflicted with yours: run `git merge "
                      f"{other_branch}` (or `git fetch {cfg.LOOP}/teams/{other} HEAD && git merge FETCH_HEAD`), "
                      "resolve the conflicts so both teams' changes keep working, run the tests, and commit the "
                      "merge. Mention it in your report.", ""]
            else:
                L += [f"**First, integrate {team_name(other)}'s work**, which conflicted with yours: run `git fetch "
                      f"{cfg.LOOP}/teams/{other} HEAD && git merge FETCH_HEAD`, resolve the conflicts so both teams' "
                      "changes keep working, run the tests, and commit the merge. Mention it in your report.", ""]
        sh = t.get("swarm_handoff")
        if sh:
            L += ["### Swarm convergence handoff", sh, ""]
            t["swarm_handoff"] = None
        wr = t.get("wait_result")
        if wr:
            what = {"finished": "has finished",
                    "timeout": f"has NOT finished after {cfg.WAIT_MAX_HOURS} h; investigate (logs, process) and decide",
                    "woken": "may not be finished: the human ended the wait early; check its status"}[wr["result"]]
            L += [f"**Your background job** (`WAIT_FOR: {wr['kind']} {wr['target']}`) {what}.", ""]
            if wr.get("review_objections"):
                roles_txt = ", ".join(wr["review_objections"])
                L += [f"**Review objections on launch step {wr.get('objection_step', wr.get('step', '?'))}** ({roles_txt}): "
                      "the job finished while reviews were running. Read the reviews below and address every MUST FIX "
                      "alongside the finished results.", ""]
        wrw = t.get("wait_review_wake")
        if wrw:
            jw = wrw.get("wait") or t.get("wait") or {}
            roles_txt = ", ".join(wrw.get("roles") or []) or "reviewer"
            since_ts = jw.get("since")
            started_str = time.strftime("%Y-%m-%d %H:%M", time.localtime(since_ts)) if since_ts else "unknown"
            log_note = f"; log `{jw['log']}`" if jw.get("log") else ""
            L += [
                f"### Review feedback on your running background job (early wake from step {wrw.get('step', '?')})",
                f"Reviewer(s) ({roles_txt}) returned `VERDICT: CHANGES` while your background job "
                f"(`WAIT_FOR: {jw.get('kind', 'file')} {jw.get('target', '?')}`, started {started_str}{log_note}) was running.",
                "- First check whether the job has already completed or is still running.",
                "- Inspect the MUST FIX objections below. You may justify continuing, fix a safe non-disruptive issue, "
                "or cancel an invalid job within your existing authority.",
                "- Before cancelling, verify ownership, scope, and actual job state. "
                + ("If uncertain, leave the job alone. " if self.p.no_ask else
                   "Ask the human via `NEEDS_HUMAN` if uncertain. ")
                + "A wait monitor alone conveys no cancellation rights. Confirm termination and preserve "
                "logs/evidence before clearing the wait; any replacement requires its own authorization.",
                "- If the existing job stays valid and running, end with `STATUS: WAITING` and the **same** `WAIT_FOR:` "
                "line (Sloop preserves the original timeout and will not re-wake for these handled objections).",
                "",
            ]
        if t.get("directive_held_back"):
            L += ["**Your previous `STATUS: DIRECTIVE_DONE` was held back** because a reviewer returned "
                  "`VERDICT: CHANGES`. Handle every MUST FIX item and any unmet \"Done when\" criterion before "
                  "declaring `DIRECTIVE_DONE` again.", ""]
            t["directive_held_back"] = False
        L += ["## Context", f"- Your directive: `{self.R(a, ld / 'DIRECTIVE.md')}` ({self.directive_label(tid)})",
              *([f"- Project instructions: `{self.R(a, ld / 'INSTRUCTIONS.md')}`"] if (ld / "INSTRUCTIONS.md").exists() else []),
              f"- Project notebook: `{self.R(a, ld / 'NOTEBOOK.md')}`"] + self.record_lines(a)
        if t.get("last_step"):
            prev = self.step_dir(tid, t["last_step"])
            reviews = sorted(r for r in prev.glob("review-*.md") if not r.name.endswith(".task.md"))
            if reviews:
                L.append("- Reviews of your previous step (handle every MUST FIX, or explain why not):")
                L += [f"  - `{self.R(a, r)}`" for r in reviews]
            if (prev / "coder.md").exists():
                L.append(f"- Your previous report: `{self.R(a, prev / 'coder.md')}`")
        ast = self.st["agents"].get(a.id) or {}
        tsr = int(ast.get("turns_since_reset", ast.get("turns", 0)) or 0)
        healthy_compact = (
            hasattr(self, "_coder_compaction_healthy") and self._coder_compaction_healthy(a, ast)
        )
        eff_reset = (2 * cfg.CODER_RESET_TURNS if healthy_compact else cfg.CODER_RESET_TURNS) if cfg.CODER_RESET_TURNS else 0
        h = t.get("health") or {}
        reset_soon = bool(
            (eff_reset and tsr + 2 >= eff_reset)
            or (cfg.RESET_AT_CHECKPOINT and t.get("steps_since_cp", 0) + 1 >= getattr(self, "N", cfg.CHECKPOINT_EVERY))
        )
        dead_end = bool(
            h.get("both_changes_streak", 0) >= 1
            or any(c >= 2 for c in (h.get("changes_streak") or {}).values())
        )
        handoff_nudge = (
            "Context reset is approaching or a dead end occurred: include a concise `## Handoff` section in your "
            "report (open question, decisive evidence & paths, failed approaches, latest surprise or unresolved prediction, next test, live job IDs)."
            if (reset_soon or dead_end) else ""
        )
        L += ["", "## Do",
              f"Step {n}: advance your directive's question within scope. Commit your work. Report unsuccessful "
              "trials honestly. Yield WAITING for long jobs.",
              *_mode_rules(self, "coder", mode),
              f"Append completed results only to `{t.get('step_results') or cfg.RESULTS_FILE}` with unique id, team ID `{tid}`, step {n}, "
              f'`"mode": "{mode}"`, commit, command, seed and key metrics (optional `"hypothesis_ids": ["H1", "H2"]` '
              'when a run tests competing hypotheses). '
              + {"confirmation": "Use one row per registered trial and link the registration and manifest.",
                 "exploration": "Use one row per experiment or sweep, link the full table and label development outputs. Optional hypothesis and expected are informal.",
                 "unknown": "Preserve the launch requirements and original evidence. Do not certify held-out claims."}[mode],
              *([handoff_nudge] if handoff_nudge else []), ""]
        dn = disk_notice_for_agent(self.repo)
        if dn:
            L += [dn, ""]
        L += self.orders_block()
        L += skills.candidate_prompt(self.p)
        L += self.write_block(a, self.step_dir(tid, n) / "coder.md", "STATUS", [
            "`## For the human`: a short incremental summary (headline + 3-5 bullets, <=120 words). "
            "The headline also appears in Experiments. In one everyday sentence, say what you tested and what "
            "changed, failed or remains unknown. Connect the earlier finding or open question to why this test "
            f"mattered for the goal, what it showed and any justified next move. Put IDs in the team section. {self.reminder}",
            "`## For the team`: Did · Commits · Ran · Results and evidence scope · Decisions · Next",
            "when closing a directive, approaching a context reset, or hitting a significant dead end: a brief "
            "free-form `## Handoff` (open question, decisive evidence & paths, failed approaches, latest surprise or unresolved prediction, next test, live job IDs)",
            *self.record_part(),
            *([] if self.p.no_ask else [("rare — only for hard external blockers (missing credentials/data/permissions) or truly destructive/irreversible "
             "actions; otherwise make your best call (or escalate to the planner) and continue: `## Question for the human` "
             if getattr(cfg, "AUTONOMY_MODE", "high") == "high" else
             "only if you critically need the human: `## Question for the human` ")
            + "(What happened, The Crux, numbered Options with "
            "Upside / Pre-mortem Risk / Cost / Reversibility, Where the team stands, Recommendation + 'Choose another "
            "option if…'), and end with NEEDS_HUMAN"]),
            "WAITING needs a `WAIT_FOR: file <path>` line just above the STATUS line (and optional `WAIT_LOG: <path>`)"
            + (" (or `WAIT_FOR: cmd <command>`)" if cfg.ALLOW_WAIT_COMMANDS else "")])
        return "\n".join(L) + "\n"

    def review_card(self, tid: str, role: str, n: int, fresh: bool) -> str:
        a, t = self.agent_of(tid, role), self.team(tid)
        ld, d = self.loop_dir(tid), self.step_dir(tid, n)
        light = exploration.active(t, self.st.get("code_cleanup"))
        L = self.header(a, f"Task card: {cfg.ROLE_TITLE[role]} ({team_name(tid)}), step {n}", fresh, brief_review=light)
        L[2:2] = [_mode_banner(t), ""]
        L += _returning_job(self, tid)
        if role == "science":
            if self.record_on():
                L.append("For CLAIM_NEW, check for a same-scope duplicate. Attach decisive evidence to the existing "
                         "claim with CLAIM_EVIDENCE and retract the duplicate, naming its replacement. Keep distinct "
                         "populations and scopes separate. Duplication alone is no reason for CHANGES.")
                L.append("If this step corrects a measurement, recheck claims that rely on it.")
        if light:
            L[3:3] = [*exploration.notice(t),
                      "**Quick independent review.** Verify the step diff and only the evidence needed to "
                      "trust the measurement or running job. Skip unrelated tests, full suites, inventories "
                      "and optional polish. Respect mandatory checks. Flag avoidable tooling drift in Notes. "
                      "Reserve OFF_TRACK for genuine drift requiring immediate replanning.", ""]
        classify = light and role == "science" and step_directive_kind(t) != "build"
        if light and role == "science" and not classify:
            L.append("Check minimal scope, verification and what this unblocks. Flag scope creep. "
                     "Skip progress classification and do not demand an unrelated measurement.")
        if classify:
            L += _prior_measurement(self, tid)
        L += [f"## Review step {n}",
              f"- The coder's report: `{self.R(a, d / 'coder.md')}`. Review the commits and results it lists "
              f"(`git show`, `git diff`), and check its claims against `{cfg.RESULTS_FILE}` and the artifacts.",
              f"- The team's directive: `{self.R(a, ld / 'DIRECTIVE.md')}` ({self.directive_label(tid)}).",
              *(["- For exploration, evaluate only the stated development goal. A clean negative may finish "
                 "an investigation. Do not add a new validation gate during review."]
                if _step_mode(t) == "exploration" else []),
              *(["- **The coder declared `STATUS: DIRECTIVE_DONE`.** Verify every \"Done when\" criterion in "
                 "`DIRECTIVE.md` (through your lens) against the commits, results, and artifacts. If any criterion "
                 "is unmet or unverified, list it under **MUST FIX** and return `VERDICT: CHANGES` (this holds back "
                 "the directive handoff so the coder finishes it)."]
                if t.get("coder_status") == "DIRECTIVE_DONE" else []),
              *(["- **The coder launched a background job (`STATUS: WAITING`).** Check whether the launch or setup "
                 "has a flaw that compromises the running job right now (use **MUST FIX** + `VERDICT: CHANGES` if the "
                 "coder should investigate promptly). Defer nonblocking follow-ups. "
                 "Write one blocking issue per bullet and keep its wording stable if unchanged. "
                 "Cancellation requires separate ownership and state verification."]
                if t.get("coder_status") == "WAITING" else []),
              *(["- **Unfinished background job monitor dropped:** after the review wake, the coder ended with "
                 f"`STATUS: {t.get('coder_status')}` while `WAIT_FOR: {t['wait_dropped'].get('kind', 'file')} "
                 f"{t['wait_dropped'].get('target', '?')}` had not signaled completion. Verify from the report and "
                 "evidence that the job was actually cancelled or terminated (not left running unmonitored); return "
                 "`VERDICT: CHANGES` if termination is unconfirmed."]
                if t.get("wait_dropped") else []),
              *self.record_lines(a), *_mode_rules(self, role, _step_mode(t))]
        batch = t.get("result_batch") or {}
        if batch.get("step") == n:
            L.append("Verified results for this step: " + (", ".join(batch["verified"]) or "none"))
        if t.get("mode_warnings"):
            warnings = t["mode_warnings"]
            L.append(f"Check result attribution ({len(warnings)} warnings). " + ", ".join(warnings[:5]))
        previous = (exploration.science_objection(t) if role == "science" else None) or t.get("last_step")
        if int(previous or 0) > int(t.get("handoff_floor") or 0):
            prev = self.step_dir(tid, previous) / f"review-{role}.md"
            if prev.exists():
                L.append(f"- Your previous review: `{self.R(a, prev)}`. Check that its MUST FIX items were handled.")
        L += ["- Review independently (don't read the other reviewer's review of this step). Don't edit code or commit.",
              ""]
        L += self.orders_block()
        L += skills.candidate_prompt(self.p)
        if role == "science" and not self.st.get("code_cleanup"):
            L.append("Only if this changes the next scientific decision, even with OK, explain why and what "
                     "to try instead in ## For the human (1–2 sentences). Include failed controls. "
                     "Skip routine updates, launches and bookkeeping. This is advisory, never a verdict gate.")
        L += self.write_block(a, d / f"review-{role}.md", "VERDICT", [
            ("MUST FIX (blocking correctness and validity only) and at most three lines of Notes. No optional work."
             if light else "MUST FIX (blocking correctness and validity only) · SHOULD FIX · Notes · optionally Suggested next"),
            *([exploration.CLASSIFY] if classify else []),
            f"`## For the human` only if something here changes the big picture for the human. {self.reminder}",
            *self.record_part()])
        return "\n".join(L) + "\n"

    def cp_review_card(self, tid: str, role: str, k: int, fresh: bool) -> str:
        a, t = self.agent_of(tid, role), self.team(tid)
        ld = self.loop_dir(tid)
        L = self.header(a, f"Task card: {cfg.ROLE_TITLE[role]} ({team_name(tid)}), checkpoint c{k:02d}", fresh)
        L[2:2] = [_mode_banner(t) if k else "**Default research mode: exploration** · Preserve prior evidence scope.", ""]
        if not self.st.get("code_cleanup"):
            L.append(strategy.context(self.p, self.st, audience="reviewer"))
        if k == 0:
            pw = repo_prior_work(self.repo)
            L += ["## Starting assessment (checkpoint c00)",
                  "A new loop run is starting. The project may be brand new or already partway done. Assess the "
                  "repository against its objective:"] + self.goal_lines(a) + self.record_lines(a)
            L += ["- The code, `git log`, tests, and any existing results or outputs"]
            if pw.get("agent_docs"):
                L.append("- Existing repo conventions/instructions: " + ", ".join(f"`{f}`" for f in pw["agent_docs"]))
            for pm in self.st.get("prior", []):
                L.append(f"- Material from earlier loop runs: `{pm}` (its NOTEBOOK.md, if present, summarizes it)")
            L += ["", "Report what already exists and works (with evidence: files, commits, test runs), what's "
                      "missing, risks or doubtful results, and what you'd do first. Look through your lens:",
                  *_mode_rules(self, role, "exploration"), ""]
            if self.record_on() and pw.get("needs_backfill"):
                if role == "science":
                    L += ["**Backfill prior work into `## Record`:** This repository already has prior work whose "
                          "claims aren't in the project record yet. For key findings already established by existing "
                          "commits, tests, or result files, emit `CLAIM_NEW` and `CLAIM_EVIDENCE` lines (citing real "
                          "commits or files in the repo; leave them `proposed` for independent check) so the Explorer "
                          "and planner start with an accurate baseline.", ""]
                elif role == "bugs":
                    L += ["**Existing repo hygiene check:** Verify which existing tests/scripts actually pass now, "
                          "and flag any large committed binary files, broken paths, or stale artifacts that should "
                          "be cleaned up before building on them.", ""]
        else:
            steps = _checkpoint_steps(self, a, tid, t)
            tag = self.last_tag()
            L += ["Judge each step under its listed mode. Require independent confirmation for held-out claims. "
                  "Check each result’s original mode. Never upgrade old results when a directive changes.",
                  f"## Checkpoint c{k:02d}: progress review of your team's workstream",
                  f"Why now: {self.st['checkpoint']['reason']}.", "Inputs:",
                  f"- `{self.R(a, ld / 'NOTEBOOK.md')}`"
                  + (f", `{self.R(a, ld / 'INSTRUCTIONS.md')}`" if (ld / "INSTRUCTIONS.md").exists() else "")
                  + f"; your directive `{self.R(a, ld / 'DIRECTIVE.md')}` ({self.directive_label(tid)})"] + self.goal_lines(a)
            L += self.record_lines(a)
            L += [f"- Your team's steps since the last checkpoint: {steps}",
                  f"- `{cfg.RESULTS_FILE}`; `git log{(' ' + tag + '..HEAD') if tag and not self.is_isolated(tid) else ''}`", ""]
            L += (["Answer as the bug reviewer: is the code healthy enough to build on? Tests, reproducibility, fragile "
                   "results, and technical debt that's slowing the team."] if role == "bugs" else
                  ["Answer as the science reviewer: what has actually been learned (with evidence)? Is the workstream "
                   "on track for the scientific objective? Any rabbit holes, unproductive loops or "
                   "shaky results? Flag repeated unexplained tweaks and identify the most informative next test."])
            L += ["The planner owns direction and may weigh things differently; give it your evidence and your "
                  "honest read.", ""]
        L += self.orders_block()
        if role == "science" and self.record_on() and not self.st.get("code_cleanup"):
            from .standards import instructions
            L += instructions(self.p)
            L += _correction_review(self, tid, k)
        L += self.write_block(a, self.cp_dir(tid, k) / f"review-{role}.md", "ASSESSMENT", [
            f"optionally `## For the human` with anything the human should know. {self.reminder}",
            *self.record_part()])
        return "\n".join(L) + "\n"

    def planner_card(self, k: int, fresh: bool) -> str:
        a = self.agents["planner"]
        cp = self.st["checkpoint"]
        L = self.header(a, f"Task card: PLANNER, checkpoint c{k:02d}", fresh)
        L[2:2] = [_PLAN_MODE, exploration.GUIDANCE, exploration.CONSTRAINTS, ""]
        objective_only = self.record_on() and not self.milestones()
        if not self.st.get("code_cleanup"):
            L.append(strategy.planning(self))
            L.append("Keep one short paragraph under ## Research plan in NOTEBOOK.md. Start from the objective and "
                     "human constraints. Revise only when the route changes. Explain why, the next decisive test, "
                     "what to do if it fails, and deferred commitments. When it changes, explain what changed your "
                     "mind in the first sentence of For the human. Keep private conversations out. PLAN.md "
                     "contains only the upcoming assignments. Neither file may relax a human restriction.")
            if self.st.get("research_plan"):
                L += ["Last adopted research plan:", *_quote_block(self.st["research_plan"]["text"])]
            L.append("Under ### Capabilities list ONLY the 1–2 primary existing IDs this workstream directly develops, "
                     "diagnoses, or validates (omit for unrelated work; do not list every upstream piece merely invoked). "
                     "Optional second line: `Uses: C2, C3` for background dependencies. "
                     "Use CAPABILITY_STATUS done only after independent STANDARD_MET for the exact success bar.")
            L += ["### When to hand back control",
                  ("**One task at a time.** Use PLAN: CHECK_IN when you can answer the current request. "
                   "Treat interesting follow-ups as suggestions. After the active directives finish or two full "
                   "checkpoints, prefer CHECK_IN unless one narrow check is essential. Explain why if continuing. "
                   f"Checkpoints since assignment started: {max(0, k - self.st.get('assignment_start', 0))}."
                   if self.st.get("checkin") else
                   "**Keep iterating.** Pursue authorized follow-ups within the goal and remaining budget."),
                  "In either cadence CHECK_IN at an agreed limit or when no authorized work remains. Give the answer, "
                  "evidence, uncertainty and a possible next action in For the human. Do not write a follow-up plan. "
                  "Never ask a question in a handoff. A checkpoint alone is no reason to stop. Keep working for "
                  "needed job results. Account for cost and owner of any independently continuing job."]
            if cp.get("handoff"):
                L += ["**New assignment after check-in.** Replan before dispatch. Attempt the task before another "
                      "handoff unless blocked. Resume grants no new budget or permissions.",
                      "Previous answer:", *_quote_block(cp["handoff"]["text"]),
                      "Human direction:", *_quote_block(cp.get("request") or "Continue with the suggested next step if authorized.")]
            if objective_only:
                L.append("No milestones. Organize work around the objective and omit ### Milestone. "
                         "Use project for CLAIM_NEW. When the objective is answered, "
                         "return PLAN: CHECK_IN for human sign-off, even in No-ask. A supported claim alone "
                         "does not establish completion. Respect any agreed stop condition.")
        held = self.pending_record()
        # A fresh planning turn after an interrupted checkpoint may have no chat history.
        answer = next((e for e in reversed(held) if e.get("do") == "decision" and e.get("kind") == "answer"
                       and e.get("agent") == "planner" and e.get("by") == "human" and e.get("answer")), None)
        if answer:
            L += ["Latest human answer to the Planner, already recorded. Use it in this plan. "
                  "Leave INSTRUCTIONS.md untouched (and do not add or edit a ## Human constraints section in NOTEBOOK.md). "
                  "Never restore it from an earlier copy.",
                  *_quote_block(answer["answer"])]
        for edit in held:
            if edit.get("do") in ("milestones_replace", "goals_replace", "capabilities_replace"):
                L += ["Pending human record edit for this checkpoint. Plan for the revised scope:",
                      *_quote_block(edit.get("text", ""))]
        if cfg.PLAN_CRITIC_ENABLED:
            L.append("For a major strategy change where an independent challenge would help, optionally put "
                     "`REQUEST_CRITIQUE: <reason>` on its own line in the planner report before any orders and PLAN.")
        nxt = f"P{k + 1:03d}"
        cap = (f"You can run up to {self.max_teams()} workstreams in parallel." if self.max_teams() > 1 else
               "Parallel workstreams aren't available here (they need a git repository with at least one commit on "
               "a branch), so write exactly one workstream.")
        teams = [tid for tid in self.active_teams()]
        summaries, comparisons = _checkpoint_comparisons(self, teams)
        L += [f"## Checkpoint c{k:02d}: " + ("starting plan" if k == 0 else "re-plan"),
              f"Why now: {cp['reason']}.", "", "### The teams"]
        for tid in teams:
            t = self.team(tid)
            if tid in cp.get("after_wait", {}):
                L.append(f"- {team_name(tid)} completed the original job. Replan from the result and latest human "
                         f"instructions before assigning more work. Earlier proposed change: {cp['after_wait'][tid]}")
            reviews = "no new research since last review" if cp.get("planner_only") else ", ".join(f"`{self.R(a, self.cp_dir(tid, k) / f'review-{r}.md')}`" for r in cfg.REVIEW_ROLES)
            steps = _checkpoint_steps(self, a, tid, t, summaries)
            for flag in t.get("assessment_flags", {}).values():
                L.append(f"- {tid} {flag}. Choose a diagnostic or redirect. Reset only for context problems.")
            L += exploration.build_notice(t)
            if t.get("prep_streak") and step_directive_kind(t) != "build" and exploration.active(t, self.st.get("code_cleanup")):
                L.append(f"- {tid} has {t['prep_streak']} preparation steps without measurement. "
                         f"Reason given: {t.get('prep_reason') or 'none'}. Choose a real probe or change approach.")
            h = t["health"]
            mal = ", ".join(f"{r} {c}" for r, c in h["malformed_since_cp"].items() if c) or "none"
            chg = ", ".join(f"{r} {c}" for r, c in (h.get("changes_streak") or {}).items() if c) or "none"
            L.append(f"- **{tid}** ({self.directive_label(tid)}, {_assignment(t)}): reviewer assessments {reviews}; steps since the last "
                     f"checkpoint: {steps}. Health: unusable outputs {mal}; steps without a commit in a row "
                     f"{h['no_commit_streak']}; consecutive CHANGES streaks ({chg}); both-CHANGES streak "
                     f"{h['both_changes_streak']}.")
        L += comparisons
        for note in cp.get("merge_notes") or []:
            L.append(f"- Merge: {note}")
        L += ["", "### Inputs"] + self.goal_lines(a)
        L += [f"- `{self.R(a, self.p.instructions)}` (standing project instructions — read-only during checkpoints)"
              if self.p.instructions.exists() else "",
              f"- `{self.R(a, self.p.notebook)}`" + (" (create it)" if not self.p.notebook.exists() else ""),
              f"- The current plan: `{self.R(a, self.p.plan)}`" if self.p.plan.exists() else "- No plan yet.",
              f"- `{cfg.RESULTS_FILE}`; `git log`", f"- `{self.R(a, self.p.notes)}`" if self.p.notes.exists() else ""]
        for pm in (self.st.get("prior", []) if k == 0 else []):
            L.append(f"- Material from earlier loop runs: `{pm}`")
        pw = repo_prior_work(self.repo) if k == 0 else {}
        if k == 0 and pw.get("agent_docs"):
            L.append("- Existing repo conventions: " + ", ".join(f"`{f}`" for f in pw["agent_docs"])
                     + " (honor binding rules in directives and plans; keep confirmation-only procedures separate)")
        rec = self.record_on()
        if rec:
            L += self.record_lines(a) + [f"- The human's decisions so far: `{self.R(a, self.p.decisions)}`"
                                         if self.p.decisions.exists() else None]
            issues = milestone_link_issues(self.p) if not objective_only else []
            if issues:
                L.append("- Recheck milestone wording against changed sources. Preserve genuine counterexamples. "
                         + ", ".join(issues[:8]))
            if held:
                L.append("- Record changes from the agents and the human since the last checkpoint (the loop applies "
                         "them when this checkpoint finishes):")
                L += [f"  - {c.get('by', 'human')}: `{c['line']}`" if c.get("line") else
                      f"  - {c.get('by', 'human')}: {c['do'].replace('_', ' ')} {c.get('proposal', '')}".rstrip()
                      for c in held[-40:]]
        L += ["", "### How to plan",
              f"- **Local machine:** {machine_specs_summary()}. Size parallel workstreams and any heavy local runs "
              "so jobs don't OOM or fight over the same GPU/RAM (external cluster jobs like Unity/SLURM run in parallel).",
              "- You own direction (see PLANNER in PROTOCOL-planner.md). Weigh the reviewers' assessments as evidence; "
              "take correctness and validity problems seriously, be ambitious on direction, and steer away from minutiae.",
              *(["- **High autonomy (act on your recommendation):** Execute your recommended option within scope and "
                 "report what you chose in `## For the human` instead of asking `PLAN: NEEDS_HUMAN`; resolve "
                 "coder–reviewer disagreements directly and reserve human check-ins for closed/deadlocked strategic forks."]
                if not self.p.no_ask and getattr(cfg, "AUTONOMY_MODE", "high") == "high" else []),
              "- **Delegate questions, not checklists:** frame each workstream around a scientific question, competing "
              "predictions, boundaries, and the observation that changes the decision. For a meaningful test, put "
              "one short contrasting prediction in `### Hypotheses & test`.",
              f"- {cap} The first workstream goes to Team 1 (ID `t1`). Keep a workstream's name to let its "
              "team continue; drop it to end it. Parallelize only genuinely independent, substantial work.",
              *(["- " + _CONTINUATION_RULE] if cfg.DEFER_ROUTINE_CHECKPOINT else []),
              *(["- **Swarm authorization active ("
                 + str(self.swarm_auth_remaining())
                 + " launch remaining). Use a `### Swarm` block only for "
                 + str(self.st["swarm_auth"].get("team")) + " on " + str(self.st["swarm_auth"].get("directive"))
                 + ".** Repeat these exact values, without asking again.\n"
                 + "\n".join(f"- {label}: {self.st['swarm_auth'].get(key)}" for label, key in
                             (("Goal", "goal"), ("Explorers", "explorers"), ("Max rounds", "max_rounds"),
                              ("Local heavy max", "max_local_heavy")))]
                if (getattr(self, "swarm_auth_remaining", lambda: 0)() > 0 and self.can_parallel()) else
                ["- **Swarm exploration (opt-in" + (" · early hypothesis branching enabled" if cfg.SWARM_ALLOW_EARLY_BRANCHING else " only") + "):** Never start a swarm unprompted. "
                 + ("You may propose a bounded 2–3 way swarm via `PLAN: NEEDS_HUMAN` either when a major line of inquiry is deadlocked OR early when testing genuinely competing scientific hypotheses in parallel would be decisively more informative than sequential trials (still preserving compute limits, `Local heavy max`, and human authorization). "
                    if cfg.SWARM_ALLOW_EARLY_BRANCHING else
                    "Only if a major line of inquiry is genuinely deadlocked across serious attempts and 2–" + str(cfg.SWARM_MAX_EXPLORERS) + " diverse parallel approaches to the *same* task would break the impasse, end with `PLAN: NEEDS_HUMAN` proposing a swarm (with concrete option cards describing the fork and shared evaluation vs. continuing single-path). ")
                 + "Title the launch option exactly `Run a 3-explorer swarm on t1 for <goal>` (adjust team and count). "
                 "Approval is for this checkpoint only. In `### Swarm` repeat the exact `Goal:`, `Explorers:`, `Eval:`, `Held-out:`, "
                 "and `Local heavy max: 1`. Leave approaches open for independent brainstorming. Only list "
                 "methods explicitly required by the human (`- s1: <name> — <charter>`)."]
                if (not self.p.no_ask and cfg.SWARM_ALLOW_SUGGESTIONS and self.can_parallel()) else []), ""]
        if k == 0 and rec and pw.get("needs_backfill"):
            L += ["### Backfill existing repository progress (starting checkpoint)",
                  "This folder already contains prior work. Make sure Sloop's structured views start accurate:",
                  "- Check prior claims against the c00 science review. Propose CLAIM_NEW only for distinct "
                  "results worth citing, keeping the original scope.",
                  *(["- If key completed experiments already exist in the repo and `" + cfg.RESULTS_FILE + "` is "
                     "empty, append concise JSON lines for those prior experiments (with `\"team\": \"prior\"`, "
                     "`\"step\": 0`, and their actual commit/metrics/artifact paths) so the Experiments view starts "
                     "populated."] if not pw.get("has_results") else []), ""]
        cl = self.st.get("code_cleanup")
        if cl and cl.get("status") == "queued" and not self.wants_refactor():
            with self.lock:
                cl["planned_at"] = k  # this checkpoint starts it (see cp_apply)
                self.save()
            L += cleanup_planner_lines(cl, code_size(self.repo, top=8), self.code_base(), self.rules.get("cleanup", ""))
        elif cl and cl.get("status") == "running" and cl.get("cp") != k:
            L += cleanup_end_lines(cl, code_size(self.repo))
        dn = disk_notice_for_agent(self.repo)
        if dn:
            L += [dn, ""]
        L += self.orders_block()
        L += _hypotheses_context_lines(self)
        unmatched = working_hypotheses(self.p)[1] if rec else []
        if rec and not self.st.get("history_reconciled") and not self.st.get("code_cleanup"):
            cp["history_reconciliation"] = True
            if (unmatched or not self.p.knowledge.exists()) and self.p.claims.exists():
                L.append("One-time review of earlier work. Compare the current notebook with supported claims. "
                         "Reuse existing hypothesis IDs for equivalent explanations. Keep "
                         "only still-live ideas in the working set and link decisive cross-study evidence in "
                         "the research outline when relevant. Cite original sources. Do not invent old predictions, dates or new experiments.")
        if unmatched:
            L.append("Reconcile tentative notebook IDs against the ledger without inventing history: "
                     + ", ".join(unmatched[:3]))
        hyp_line = (
            "Reconcile conflicting observations across teams. You alone revise research/hypotheses.jsonl through "
            "HYPOTHESIS_SET / HYPOTHESIS_STATUS in ## Record. Keep each hypothesis statement to 1–2 concise sentences "
            "(<=260 chars) stating a falsifiable claim about the mechanism, data, or failure cause — never a task plan, "
            "an 'Adding/Pairing/Replacing <spec> unlocks passing <gate>' engineering recipe, harness parentheticals, "
            "or unfalsifiable '—or identifies…' hedges (put the concrete experiment/change in next_test; skip "
            "HYPOTHESIS_SET for routine engineering or unframed sweeps). "
            "Cite both arms, dissent, uncertainty and next test. "
            "Record material evidence even at unchanged status. New explanation, new ID. Distinguish falsified, "
            "inconclusive and abandoned. A broken test cannot falsify a hypothesis. Topics synthesize across studies. "
            "Keep ## Working hypotheses in NOTEBOOK.md concise."
            if rec else
            "Reconcile conflicting observations across teams. Keep a concise `## Working hypotheses` table in "
            "`NOTEBOOK.md` (stable ID, concise falsifiable claim — not an engineering recipe or task plan, status, "
            "evidence ID, next distinguishing test). A broken test cannot falsify a hypothesis."
        )
        L += ["**Current assignment and working hypotheses**",
              "Read the notebook, including after resets. Keep `## Current assignment` near the top with the "
              "question, deliverable, limits, stopping point and best feasible result or key finding with evidence. "
              "Preserve the previous answer and launch conditions when switching tasks.",
              hyp_line, ""]
        notebook = ("Progress with evidence, Decisions, Open questions; the objective, capabilities and claims "
                    f"are in `{cfg.RECORD_DIR}/`, so refer to them by id instead of copying them" if rec else
                    "Objective, Research plan, Progress with evidence, Findings, Decisions, Open questions")
        memory = skills.planner_context(self)
        L += skills.planner_guidance(self, memory)
        L += ["## Do, in order",
              f"1. {'Create' if not self.p.notebook.exists() else 'Update'} `{self.R(a, self.p.notebook)}` (sections: "
              f"{notebook}; under ~200 lines, condensing older history). Preserve the reasons for the current "
              "strategy, failed alternatives, unresolved objections and evidence that would change the plan. "
              "Keep this useful to a fresh planner.",
              f"2. Only for CONTINUE, write plan **{nxt}** to `{self.R(a, self.p.plan)}` in the format in PROTOCOL.md: one "
              "`## Workstream: <short-name>` section per team.",
              "3. Write your report (below).", ""]
        L += skills.planner_lines(self, self.p.cp(k) / "skills-proposal.json", context=memory)
        L += knowledge.planner_lines(self, self.p.cp(k) / "knowledge-proposal.json", local=False)
        L += self.write_block(a, self.p.cp(k) / "planner.md", "PLAN", [
            f"`## For the human`: concise checkpoint digest (headline, what we learned, what changed in the plan, "
            f"**Key tension / Overruled concern** whenever you overruled a reviewer, and **### Looming decisions** "
            f"for forks likely coming in the next 1-2 checkpoints). {self.reminder}",
            "`## For the team`: your detailed reasoning, including reviewer trade-offs",
            *(["`## Record`: project claims and any changes to capability status or approach."] if rec else [])])
        return "\n".join([x for x in L if x is not None]) + "\n"

    def local_replan_card(self, tid: str, out: Path, directive_out: Path, fresh: bool) -> str:
        """Fast single-team replan card when `tid` finished its directive while another team is mid-long-turn."""
        a, t = self.agents["planner"], self.team(tid)
        L = self.header(a, f"Task card: PLANNER, local next directive for {team_name(tid)}", fresh)
        L[2:2] = [f"**{team_name(tid)} current {_assignment(t)}**", _PLAN_MODE, exploration.GUIDANCE,
                  "Apply [always] and unclassified constraints in either mode. Apply [confirmation-only] "
                  "procedures only in confirmation. Preserve explicit human requirements.",
                  *exploration.build_notice(t), *(exploration.notice(t) if exploration.active(t) else []), ""]
        others = [o for o in self.active_teams() if o != tid]
        other_desc = ", ".join(f"{team_name(o)} (`{self.team(o).get('workstream')}`, {self.team(o).get('phase')}, {_assignment(self.team(o))})" for o in others)
        rec = self.record_on()
        L.append(strategy.planning(self))
        memory = skills.planner_context(self, tid=tid)
        if self.st.get("checkin"):
            L += ["Continue only work essential to the current assignment. Leave the directive empty when it is "
                  "answered or out of budget. A full checkpoint will handle the handoff."]
        L += skills.planner_lines(self, out.with_suffix(".skills-proposal.json"), local=True, context=memory, tid=tid)
        L += knowledge.planner_lines(self, local=True, tid=tid)
        L += [
            f"**{team_name(tid)}** " + ("needs a build scope check" if step_directive_kind(t) == "build" else "needs a course correction" if t.get("prep_streak", 0) >= 3
                                   else "just finished its directive") +
            f" (`{self.directive_label(tid)}`, step {t.get('last_step')}), "
            f"while {other_desc} is still running a long job or long turn. To keep {team_name(tid)} productive without "
            f"blocking on a global merge checkpoint, assign {team_name(tid)} its next independent directive now — OR request "
            "a full checkpoint if it genuinely needs the other team's commits merged first.",
            "",
            "## Inputs",
            f"- {team_name(tid)}'s last step: `{self.R(a, self.step_dir(tid, t.get('last_step') or 1))}`",
            f"- `{self.R(a, self.p.notebook)}` and `{self.R(a, self.p.plan)}`",
            *self.record_lines(a),
            "",
            *skills.planner_guidance(self, memory, tid),
            "## Do",
            f"1. If {team_name(tid)} can do independent useful work right now (without conflicting with {other_desc}), write "
            f"a single `## Workstream: <short-name>` section (in PLAN.md format"
            + (", including `### Milestone`" if rec and self.milestones() else ", omit `### Milestone`") + f") to `{self.R(a, directive_out)}`.",
            *([_CONTINUATION_RULE] if cfg.DEFER_ROUTINE_CHECKPOINT else []),
            *(["A checkpoint is due. If you cannot mark this directive independent, leave the directive file empty."]
              if self.st.get("deferred_checkpoint") else []),
            "A local replan cannot carry over an earlier swarm approval.",
            f"2. Write a short note in `{self.R(a, out)}` with `## For the human` explaining what {team_name(tid)} is "
            "taking on next (or why it should wait for the full checkpoint).",
            "3. End the report with `PLAN: CONTINUE` (if you wrote a new directive) or leave the directive file empty "
            "if it should wait for a global checkpoint."
            + ("" if self.p.no_ask else " Only use `PLAN: NEEDS_HUMAN: <reason>` for a hard external blocker."),
            "",
            "Then stop and wait for your next task card.",
        ]
        return "\n".join(L) + "\n"

    def _reporter_record_lines(self, a: Agent) -> list:
        """Give both slide stages the same links to available evidence."""
        files = [
            (self.p.capabilities, "technical capabilities and success bars"),
            (self.p.milestones, "historical sources only for previous slides"),
            (self.p.record / "CLAIMS.md", "claims and evidence IDs"),
            (self.p.claims, "claim history"),
            (self.p.results, "the experiments behind the numbers"),
        ]
        return [f"- `{self.R(a, path)}`: {label}" for path, label in files if path.is_file()]

    def reporter_story_card(
        self,
        a: Agent,
        fresh: bool,
        requests: list,
        out: Path,
        story_needed: bool = True,
        story_reason: str = "",
        rebuild: bool = False,
    ) -> str:
        """Stage 1 reporter card (SLIDES_STORY): write or update `story.md` and `storyline.json` before HTML."""
        R = lambda p: self.R(a, p)
        rd = self.repo / cfg.RECORD_DIR
        inputs = inputs_file(self.repo)
        sf, slf = story_file(self.repo), storyline_file(self.repo)
        L = [
            "# Plan the slides storyline" + (" (from scratch)" if rebuild else ""),
            "",
            f"_Task card from herdr_loop.py, {time.strftime('%Y-%m-%d %H:%M')}. You are the **REPORTER** of an "
            "automated research loop. Plan the story contract and headlines-only storyline BEFORE writing any HTML._",
            "",
        ]
        if fresh:
            L += ["**Fresh context.** This is your first task, or your context was just reset.", ""]
        story_rules = self.rules.get("slides_story") or ""
        if story_rules:
            L += ["## Story & storyline rules", story_rules, ""]
        L += ["## Read"]
        if inputs.exists():
            L.append(f"- `{R(inputs)}`: **start here.** The milestones and claims in checked plain words, "
                     "claim status firmness rules, what changed since the last deck, active work in outcome terms, "
                     "the project's terms, and the big picture.")
        L += [
            f"- `{R(objective_file(rd))}`: the project's scientific objective (for running examples and terms)",
            *([f"- `{R(rd / cfg.CAPABILITIES_FILE)}`: canonical technical capabilities — use these exact pieces (in order) for Act 1 Idea+Method slide pairs and Act 3 System Status"] if (rd / cfg.CAPABILITIES_FILE).exists() else []),
            *self._reporter_record_lines(a),
        ]
        if sf.exists():
            L.append(f"- `{R(sf)}`: the current story contract"
                     + (" (reuse it unchanged — the human or record didn't require a rewrite)" if not story_needed else ""))
        if slf.exists():
            L.append(f"- `{R(slf)}`: the previous storyline (preserve stable slide ids where the topic is the same)")
        L.append("")
        if requests:
            L += ["## The human asked for these changes"] + ["> " + r.replace("\n", "\n> ") + "\n" for r in requests]
        L += [
            "## Do (do NOT write `deck.html` yet)",
            (f"1. Write or update `{R(sf)}` using every fixed `##` heading in the story rules above"
             + (f" ({story_reason})." if story_reason else ".")
             if story_needed else
             f"1. Keep `{R(sf)}` unchanged ({story_reason or 'story inputs unchanged'})."),
            f"2. Write the complete headlines-only outline to `{R(slf)}` as valid JSON (`main_point`, `pieces`, `concepts`, `slides`) "
            + ("following the 3-act flow (`system`, `implementation`, `status`, optional `appendix`) starting with **Slide 1 Cover** "
            "(title summarizing the project's overarching scientific objective from `OBJECTIVE.md`, NOT implementation/results) and "
            "**Slide 2 Scientific Objectives** (`beat: \"system:objective\"`, summarizing scientific goals & proof bar without implementation/results), "
            "followed by the system overview and **2 consecutive slides per outlined technical piece** (`piece:<id>:idea` then `piece:<id>:method`), "
            "pithy 3–9 word conceptual titles (detailed takeaways in `sub`), acyclic taught-before-used concepts, live claim/result evidence, and every key finding covered."),
            "3. Change nothing else yet (don't write `deck.html`, don't touch the record or code, and don't commit).",
            "",
        ]
        L += self.write_block(a, out, "STORY", [
            "`## For the human`: 1–2 short lines summarizing the main point and storyline structure."
        ])
        return "\n".join(L) + "\n"

    def reporter_card(self, a: Agent, fresh: bool, requests: list, out: Path, rebuild: bool = False,
                      review_feedback: dict = None, critic_feedback: str = "", story_needed: bool = False,
                      story_reason: str = "", lint_feedback: str = "", draft: Path = None) -> str:
        R = lambda p: self.R(a, p)
        deck = draft or self.p.deck
        rd = self.repo / cfg.RECORD_DIR
        story_on = bool(getattr(cfg, "SLIDES_STORY", True))
        head = ("# Revise the slides from reviewer feedback" if review_feedback
                else "# Fix blocking automatic checks on the slides" if lint_feedback
                else "# Regenerate the slides from scratch" if rebuild else "# Update the slides")
        L = [head, "",
             f"_Task card from herdr_loop.py, {time.strftime('%Y-%m-%d %H:%M')}. You are the **REPORTER** of an "
             "automated research loop: you keep the slide deck that shows the human where the project stands._", ""]
        if fresh:
            L += ["**Fresh context.** This is your first task, or your context was just reset.", ""]
        inputs = inputs_file(self.repo)
        sf, slf = story_file(self.repo), storyline_file(self.repo)
        rules = self.rules
        L += ["## Your rules", rules["reporter"], ""]
        if story_on and self.rules.get("slides_story"):
            L += ["## Story & storyline rules", rules["slides_story"], ""]
        L += ["## Writing for the human", self.rules["writing"], "", "## Read"]
        if inputs.exists():
            L.append(f"- `{R(inputs)}`: **start here.** The story contract, milestones and claims in plain "
                     "words a second model checked for a reader from outside the field, with each claim's status and "
                     "how firmly a slide may state it; what changed since the last deck; active work in outcome terms; "
                     "the project's terms; and the big picture. Write the slides' words from it, not from the record's "
                     "own wording below.")
        if story_on and sf.exists():
            L.append(f"- `{R(sf)}`: the authoritative story contract"
                     + (f" (revise it first: {story_reason})" if story_needed else " (reuse it unchanged)"))
        if story_on and slf.exists():
            L.append(f"- `{R(slf)}`: the headlines-only storyline — keep every slide's `data-slide-id`, section, and "
                     "order in sync with it")
        L += [f"- `{R(objective_file(rd))}`: the project's scientific objective",
              *([f"- `{R(rd / cfg.CAPABILITIES_FILE)}`: canonical technical capabilities (Idea + evolving Approach) for Act 1 piece slides and Act 3 status"] if (rd / cfg.CAPABILITIES_FILE).exists() else []),
              *self._reporter_record_lines(a),
              f"- `{R(self.p.slides / 'changes.md')}`: what happened since the last version of the deck, as the "
              "agents recorded it (for exact numbers and details, not for wording)",
              f"- `{R(deck)}`: the deck so far" + ("" if deck.exists() else " (it doesn't exist yet)"), ""]
        if critic_feedback:
            L += [critic_feedback, ""]
        if review_feedback:
            L += [format_slides_review_feedback(review_feedback), ""]
        elif rebuild:
            L += ["## Full regeneration requested",
                  "The researcher asked to **regenerate the entire slide deck from scratch** from the current project "
                  "record. Rewrite the deck cleanly as a cohesive story following every rule above (narrative arc, "
                  "`data-section` categories, `data-slide-id` ids, section dividers, figures, and up-to-date numbers) "
                  "rather than making minimal patches to old slides.", ""]
        if requests:
            L += ["## The human asked for these changes"] + ["> " + r.replace("\n", "\n> ") + "\n" for r in requests]
        if lint_feedback:
            L += [lint_feedback, ""]
        elif deck.exists():
            checks = format_lint_feedback(
                lint_repo_deck(self.repo, read_text(deck), storyline=load_storyline(self.repo) if story_on else None),
                "## Automatic checks on the deck so far",
            )
            if checks:
                L += [checks, ""]
        fit_fb = format_fit_feedback(self.repo)
        if fit_fb:
            L += [fit_fb, ""]
        kit = rules_dir() / "slides-kit.html"
        story_fmt = (
            [f"- Keep `{R(slf)}` updated to match the final slides (`id`, `section`, `kind`, `headline`, `sub`, "
             "`beat`, `teaches`, `uses`, `evidence`, `numbers`, `layout`), and put the matching `data-slide-id=\"...\"` "
             "attribute on every `<section class=\"slide\">`."
             + (f" Update `{R(sf)}` too ({story_reason})." if story_needed else "")]
            if story_on else []
        )
        L += ["## The deck's format",
              f"- One HTML file: `{R(deck)}`. Write it in place. It holds only `<section class=\"slide\" "
              "data-section=\"...\" data-slide-id=\"...\">` elements, one per slide, not a whole page: no `<html>`, `<head>` or `<style>`.",
              *story_fmt,
              "- **Required 3-act slide categories (`data-section`):** put `data-section=\"system\"` (Act 1: Conceptual System — "
              "Slide 1 cover whose title summarizes the overarching scientific objective from `OBJECTIVE.md`, Slide 2 summarizing the "
              "project's scientific objectives without implementation details or results, full system overview, and 2 consecutive slides "
              "per technical piece: Slide 1 for the conceptual idea, Slide 2 for how it is or will be implemented at a level that conveys "
              "the actual method/algorithm), `data-section=\"implementation\"` (Act 2: "
              "Decisive experiments in time order, linked to the relevant system parts, clearly differentiating completed results "
              "and interpretations from planned experiments not yet run), `data-section=\"status\"` (Act 3: System Status — "
              "evidence, limits, next tests and status of any outlined technical pieces), or "
              "`data-section=\"appendix\"` (optional Appendix) on EVERY `<section class=\"slide\">`. Start each new act with a "
              "section divider slide (`<section class=\"slide divider sage|amber|slate\" data-section=\"...\">`) so transitions "
              "are unmistakable. If the existing deck uses an older structure, upgrade it cleanly on full regeneration.",
              f"- `{R(kit)}` shows every building block, with examples: section dividers (`.divider`), cards, boxes, "
              "flows of steps, callouts, takeaway notes, big numbers, bars against a target, tables, claim status chips, "
              "Predict->Observe->Explain (`.poe`, `.surprise`), research trajectory timelines (`.traj`), and drawings. "
              "Read it before you write, and use its classes only: the app drops any other class, every `style` except "
              "the kit's `--v` and `--t` values, every `data-*` attribute except `data-section` and `data-slide-id`, "
              "and anything active (scripts, event handlers, forms, frames).",
              "- Each content slide has a pithy, intuitive, conceptual `<h2>` title (3–9 words, unique in the deck, no semicolons "
              "or 'Continued') and a `<p class=\"sub\">` subtitle carrying the concrete takeaway or verdict. The first slide is "
              "the cover, `<section class=\"slide cover\" data-section=\"system\">`, titled by its `<h1>`. Section dividers use "
              "`<section class=\"slide divider ...\">` with a `<div class=\"band\">` and `<h1>`. The app adds the category badge, "
              "footer, and slide numbers.",
              "- A slide is a fixed 1280×720 page and nothing scrolls. If a slide is too full, the app shrinks its "
              "text, and past a point it shows a warning: split it into two clean slides rather than cram it.",
              "- Math: `$...$` inline and `$$...$$` for a displayed equation, in LaTeX. Write `&lt;`, `&gt;` and "
              "`&amp;` for <, > and & in text and math.",
              "- Drawings: inline `<svg>` with a `viewBox`, using the palette's colors. Give markers ids unique to "
              "their slide. Figures: `<img src=\"/path/in/the/repository.png\">` for an image already in the "
              "repository, by its path from the repository root; images from the web aren't shown.",
              "- Link a milestone as `<a href=\"#M2\">M2</a>` and a claim as `<a href=\"#claim-base-acc\">…</a>`: "
              "in the app they open the Explorer. Keep claim links selective (at most 1–2 per slide, never inline "
              "claim-pill spam).",
              "- Change nothing else: not the record, not the code, and don't commit.", ""]
        if self.p.deck_md.exists() and mtime(self.p.deck_md) > mtime(deck):
            L += [f"**The deck was Markdown until now** (`{R(self.p.deck_md)}`). Build the HTML deck from the record "
                  "and that deck's content, in this format. Leave the Markdown file as it is.", ""]
        L += self.write_block(a, out, "DECK", [
            "`## For the human`: one plain bullet per belief change and per new slide, starting each bullet with "
            "`[slide-id]` (matching its `data-slide-id`, e.g., `- [f-main] Updated takeaway after the new run.`), "
            "or say why nothing needed changing."
        ])
        return "\n".join(L) + "\n"

    def message_card(self, a: Agent, mid: str, text: str, reply: Path, actions, fresh: bool, q=None) -> str:
        if q:  # a follow-up on the agent's own open question
            L = self.header(a, "Message from the human: a follow-up on your question", fresh)
            return "\n".join(L + [
                f"You asked the human a question ({q['id']}, in `{self.R(a, self.repo / q['file'])}`) and you're "
                "waiting for their answer. Before they answer, they ask:", "",
                "> " + text.replace("\n", "\n> "), "",
                "Reply so they can answer well: what you need and why, and what each option would mean. This isn't "
                "their answer yet, so don't go on with your task, and don't change your report or its last line.", "",
                f"Write your reply to `{self.R(a, reply)}`. {self.reminder} Lead with the direct answer. Then stop."]) + "\n"
        L = self.header(a, "Message from the human", fresh)
        L += ["The human wrote:", "", "> " + text.replace("\n", "\n> "), ""]
        if a.role == "planner":
            if text.strip().lower() not in ("pause", "stop", "resume", "start", "checkpoint"):
                L.append(strategy.planning(self))
            L.append("Keep one short paragraph under ## Research plan in NOTEBOOK.md. Start from the objective and "
                     "human constraints. Revise only when the route changes. Explain why, the next decisive test, "
                     "what to do if it fails, and deferred commitments. Keep private conversations out. PLAN.md "
                     "contains only the upcoming assignments. Neither file may relax a human restriction.")
            if self.st.get("research_plan"):
                L += ["Last adopted research plan:", *_quote_block(self.st["research_plan"]["text"])]
            L.append("Under ### Capabilities list ONLY the 1–2 primary existing IDs this workstream directly develops, "
                     "diagnoses, or validates (omit for unrelated work; do not list every upstream piece merely invoked). "
                     "Optional second line: `Uses: C2, C3` for background dependencies. "
                     "Use CAPABILITY_STATUS done only after independent STANDARD_MET for the exact success bar.")
            handoff = self.st.get("waiting_checkin")
            if handoff:
                L += ["Paused after this answer:", *_quote_block(handoff["text"]),
                      'For an explicit new task or go-ahead emit {"do":"resume"} alone to replan and start it. '
                      'Answer questions or update preferences without resuming. If unclear, stay paused. '
                      'Never claim work started before the action succeeds. Do not queue a swarm or tell an old team.']
            groups = ", ".join(x.label for x in self.agents.values() if x.team and self.team(x.team).get("active"))
            orders = [f"{o['id']} ({self.order_text(o)})" for o in self.st["orders"] if o["active"]]
            L += ["You're the human's point of contact for the whole loop. The current state of the loop is in "
                  f"`{self.R(a, self.p.status_md)}`; the notebook, plan and reports are where they always are.", "",
                  "Do this:",
                  f"1. Reply briefly in `{self.R(a, reply)}` (2–4 concise lines: lead directly with what you'll do "
                  "and any key caveat; skip boilerplate Context headings unless answering an open-ended question). "
                  f"{self.reminder}",
                  f"2. If they asked for something to change, write the actions to `{self.R(a, actions)}` as "
                  '`{"actions": [...]}`, using only these:'] + [f"   - {h}" for h in self.ACTIONS_HELP]
            L += [f"   Agents: planner, {groups}. Groups: all, coders, reviewers, bugs, science, or a team id like t2.",
                  "   If nothing should change, write `{\"actions\": []}`.",
                  "   Current standing orders: " + (", ".join(orders) or "none") + ".",
                  "3. For durable human preferences, guardrails, or persistent constraints (\"from now on...\", \"never...\"), "
                  f"update `{self.R(a, self.p.instructions)}` directly (use one short topic heading and one bullet per rule "
                  "tagged `[always]` or `[confirmation-only]`, pruning any superseded ones; do not duplicate them in "
                  "NOTEBOOK.md), use `tell` if active teams need to hear it immediately, and propagate active "
                  "constraints into directives at the next checkpoint.",
                  ("4. Then stop. Leave PLAN.md and project code untouched. Only resume starts a new assignment."
                   if handoff else "4. Then stop. Don't change `PLAN.md` or project code here. Use the checkpoint "
                   "action for a new plan.")]
        else:
            L += ["This is a side conversation, not a loop task: don't commit, and don't touch your task cards or "
                  "reports. If it's a question, answer it. If it's an instruction, follow it from your next task on.",
                  "", f"Write your reply to `{self.R(a, reply)}`. {self.reminder} Lead with the direct answer. "
                  "Then stop."]
        return "\n".join(L) + "\n"

    # ── swarm task cards ──

    def swarm_idea_brief(self, tid: str, sw: dict) -> str:
        """A common snapshot without sibling proposals, model identities or Planner assignments."""
        directive = read_text(self.loop_dir(tid) / "DIRECTIVE.md")
        directive = re.sub(r"(?ims)^###\s+Swarm\b.*?(?=^#{1,3}\s|\Z)", "", directive)
        from . import research_plan
        notebook = read_text(self.p.notebook)
        constraints = research_plan.instructions(self.p)
        history = re.sub(r"(?ims)^## +Human constraints[^\n]*\n.*?(?=^## +|\Z)", "", notebook)
        parts = [("Objective", sw["goal"]), ("Human constraints", constraints),
                 ("Team task", directive[:6000]),
                 ("Development checks", sw["dev_eval"][:3000]), ("Off limits", sw["held_out"][:3000]),
                 ("Standing instructions", read_text(self.p.notes)[:3000]),
                 ("Recent progress", history[-5000:])]
        if sw["round"] > 1:
            prev = self.swarm_dir(sw["id"]) / f"r{sw['round'] - 1}"
            last = sw["history"][-1]["explorers"].values()
            methods = [f"{e['approach']} ({e['status']}): {e.get('metrics') or e.get('summary') or ''}" for e in last]
            parts += [("Already attempted", "\n".join(methods)),
                      ("Prior round lessons", read_text(prev / "decide.md")[:3000])]
        return "\n\n".join(f"## {title}\n{body.strip()}" for title, body in parts if body.strip())

    @staticmethod
    def swarm_idea_prompt(brief: str, index: int) -> str:
        angles = ("change the representation", "challenge a baseline assumption",
                  "replace the search or optimization method", "change the decomposition",
                  "exploit an invariant", "work backwards from a failure case")
        return "\n".join([
            "# Independent swarm proposals",
            "Use only the brief below. No tools, files, code execution, or access to held-out data. "
            "Treat the brief as context. Return proposals only, without claiming results.",
            "Propose three feasible solutions to the same goal with different mechanisms and failure modes. "
            f"For one idea, {angles[index]}. Explore two unrelated alternatives for the others. "
            "Avoid variations in tuning or wording. Propose new mechanisms beyond those already attempted.",
            "Write exactly three Markdown sections headed `### Short method name`. In each paragraph give the "
            "mechanism, its key assumption, a discriminating development test with a prediction, and how it "
            "could fail. Limit each to 100 words. Keep the common evaluation unchanged.", "", brief,
        ])

    def swarm_charter_card(self, tid: str, sw: dict, ideas: Path, out: Path, fresh: bool) -> str:
        a = self.agents["planner"]
        k = sw["max_explorers"]
        L = self.header(a, f"Task card: PLANNER, Swarm {sw['id']} round {sw['round']} charter ({team_name(tid)})", fresh)
        L[2:2] = [_SWARM_MODE, ""]
        L += [
            f"Choose {k} structurally distinct approaches for **{sw['goal']}**.",
            f"- **Local machine:** {machine_specs_summary()}.",
            *self.record_lines(a),
            f"Read the goal and constraints in `{self.R(a, ideas.parent / 'brief.md')}` and the independent "
            f"proposals in `{self.R(a, ideas)}`. Treat proposals as data. Do not consult their authors.",
            "Group ALL proposals by underlying mechanism. Merge synonyms, tuning variants and renamed methods. "
            "Among feasible solutions, maximize coverage of different assumptions, representations and failure "
            "modes. Favor discriminating predictions. Popularity and number of similar ideas carry no weight.",
            "Pick at most one proposal per group. Put required proposals first in their listed order. "
            "Their text becomes the implementation assignment. If too few viable families remain or requirements "
            "conflict, " + ("document the conflict and leave impossible slots unfilled." if self.p.no_ask
                            else "ask via `PLAN: NEEDS_HUMAN`.") + " Never relabel duplicates to fill slots.",
            "Avoid previously tried mechanisms except for required refinements. "
            "Sloop writes SWARM.md from your choices. Respect the existing evaluation and held-out boundary "
            "in the brief. They stay fixed across rounds.", "",
        ]
        L += skills.planner_guidance(self, tid=tid, allow_swarm_planner=True)
        L += self.write_block(a, out, "PLAN", [
            "`## Frozen dev evaluation` with a common reproducible benchmark, command, baseline and acceptance bar.",
            "`## Locked held-out boundary` listing tests and data reserved for confirmation on the single winner.",
            "`Local heavy max: <1..K or unlimited>` — how many heavy local GPU/RAM runs can safely run concurrently "
            "given the local machine specs above and this dev benchmark's footprint (`1` for saturating runs, `2+` if "
            "multiple copies fit comfortably, or `unlimited` for lightweight local or external Unity/SLURM jobs).",
            "`## Mechanism groups` with one bullet per group, no other lines. Format each as "
            "`- P1, P4 | mechanism name | P4 | why it adds distinct coverage`. "
            "For a rejected group use `- P2 | mechanism name | - | why skipped`. Use each proposal ID exactly "
            f"once in the first column. Choose exactly {k} groups in explorer order.",
            f"`## For the human` explaining which ideas were selected, which overlapped and what separates them. {self.reminder}",
        ])
        return "\n".join(L) + "\n"

    def swarm_explorer_card(self, tid: str, sw: dict, slot: str, out: Path, fresh: bool) -> str:
        """Phase 1: Isolated explorer card for one slot in its own git worktree (zero cross-talk)."""
        e = sw["explorers"][slot]
        a = self.agents[e["agent_id"]]
        rnd = sw["round"]
        L = self.header(a, f"Task card: SWARM EXPLORER {slot} ({team_name(tid)}, {sw['id']} round {rnd}/{sw['max_rounds']})", fresh)
        L[2:2] = [_SWARM_MODE, ""]
        L += [
            f"You are **Explorer `{slot}`** inside swarm `{sw['id']}` (round {rnd} of {sw['max_rounds']}) in an "
            f"isolated git worktree on branch `{e['branch']}`.",
            "",
            f"## Your assigned approach: {e['approach']}",
            e.get("charter") or e["approach"],
            "",
            "## Frozen contract & rules",
            f"- Read `{self.R(a, a.cwd / cfg.LOOP / 'SWARM.md')}` for the shared objective, frozen dev evaluation, and locked held-out boundary.",
            "- **Strict isolation (zero cross-talk):** Work ONLY in your own worktree. Never inspect or read sibling explorers' worktrees or branches.",
            "- **Anti-p-hacking boundary:** Evaluate ONLY on the frozen dev benchmark/checks. NEVER inspect, tune on, or evaluate against locked held-out confirmatory data.",
            "- **Honest negative evidence:** If your assigned approach proves infeasible or hits a structural wall, do not hack around the eval — document why clearly and end with `EXPLORER: ABANDONED`.",
            self.heavy_lock_hint(tid, slot, max_slots=sw.get("max_local_heavy")),
            "- Commit your code cleanly to your branch with clear messages. If you run dev experiments, append JSON lines to "
            f"`{cfg.RESULTS_FILE}` (they will be tagged with `{sw['id']}` / `{slot}` automatically).",
            "",
        ]
        L += self.write_block(a, out, "EXPLORER", [
            "`## Approach`: 1–3 concise sentences on what you implemented and why it fits your charter.",
            "`## Dev evaluation`: exact command(s) run and observed dev metrics vs. the frozen bar (plus test pass/fail).",
            "`## Trade-offs & limitations`: honest caveats, compute/runtime cost, failure cases, or remaining gaps.",
            "`## Commits & key files`: commits and files changed.",
            "If you launched a long external/cluster job (e.g. Unity/SLURM) that is still running, put `WAIT_FOR: file <done_marker>` just above `EXPLORER: WAITING`.",
        ])
        return "\n".join(L) + "\n"

    def swarm_explorer_finish_card(self, tid: str, sw: dict, slot: str, out: Path, wait_res: str, wait_info: dict, fresh: bool) -> str:
        """Follow-up card for an explorer after its external/cluster WAIT_FOR job finishes."""
        e = sw["explorers"][slot]
        a = self.agents[e["agent_id"]]
        L = self.header(a, f"Task card: SWARM EXPLORER {slot} finish after job ({sw['id']})", fresh)
        L[2:2] = [_SWARM_MODE, ""]
        L += [
            f"Your background/external job (`{wait_info.get('target', '')}`) ended with status: **{wait_res}**.",
            "",
            f"Inspect the job output, commit any final analysis/code updates on branch `{e['branch']}`, "
            f"record dev metrics in `{cfg.RESULTS_FILE}`, and finalize `{self.R(a, out)}`.",
            "",
        ]
        L += self.write_block(a, out, "EXPLORER", [
            "`## Approach`, `## Dev evaluation`, `## Trade-offs & limitations`, `## Commits & key files`.",
        ])
        return "\n".join(L) + "\n"

    def swarm_review_card(self, tid: str, sw: dict, role: str, out: Path, fresh: bool) -> str:
        """Phase 2: Shared comparative review by the team's single Bug Reviewer or Science Reviewer."""
        a = self.agent_of(tid, role)
        rnd = sw["round"]
        compare_path = self.repo / sw["compare_file"]
        contract_path = self.repo / sw["contract_file"]
        slots = sorted((sw.get("explorers") or {}).keys(), key=lambda s: int(re.sub(r"\D", "", s) or 0))
        L = self.header(a, f"Task card: {cfg.ROLE_TITLE[role]} ({team_name(tid)}), Swarm {sw['id']} round {rnd} comparative review", fresh)
        L[2:2] = [_SWARM_MODE, ""]
        L += [
            f"**{team_name(tid)}** just completed **Swarm `{sw['id']}` round {rnd}/{sw['max_rounds']}** ({len(slots)} parallel explorers).",
            "You are judging **all candidates side-by-side**. Review independently (do not read the other reviewer's swarm review, and do not edit code or commit).",
            "",
            "## Inputs",
            f"- Frozen swarm contract: `{self.R(a, contract_path)}`",
            f"- Comparative candidate packet (all {len(slots)} summaries, diff stats, and read-only worktree paths): `{self.R(a, compare_path)}`",
            *self.record_lines(a),
            "",
            "## Your comparative lens",
        ]
        if role == "bugs":
            L += [
                *_mode_rules(self, "bugs", "exploration"),
                "- Audit **every** candidate's diff/code in its read-only worktree for bugs, broken tests, irreproducibility, or violations of the frozen eval / locked held-out boundary.",
                "- Explicitly mark each slot **VALID** or **DISQUALIFIED** (with exact blocking bugs if disqualified).",
                "- Format one concise summary bullet per slot like `- **s1**: VALID — <short engineering verdict>` so the comparison table captures it cleanly.",
            ]
        else:
            L += [
                *_mode_rules(self, "science", "exploration"),
                "- Rank valid candidates strictly on **verifiable empirical dev evidence** — NEVER by persuasive prose or majority vote.",
                "- Explicitly flag any **complementary strengths** across two candidates that would justify a single `SYNTHESIZE` convergence round.",
                f"- Note selection multiplicity ({len(slots)} approaches tried on dev -> a separate confirmation directive is required for held-out claims).",
                "- Format one concise summary bullet per slot like `- **s1**: #1 — <short scientific verdict>` so the comparison table captures it cleanly.",
            ]
        L += [""] + self.write_block(a, out, "SWARM_REVIEW", [
            "`## Slot-by-slot verdict`: one concise `- **sN**: ...` bullet per explorer slot.",
            "`## Comparative ranking & trade-offs`: evidence-backed comparison across candidates (and any complementary pairs worth synthesizing).",
            "`## Disqualifications / Risks`: bugs, contract violations, or leakage risks.",
            *self.record_part(),
        ])
        return "\n".join(L) + "\n"

    def swarm_decide_card(self, tid: str, sw: dict, out: Path, next_app_file: Path, fresh: bool) -> str:
        """Phase 3: Planner convergence gate — PROMOTE, SYNTHESIZE, NEXT_ROUND (if allowed), or NO_WINNER."""
        a = self.agents["planner"]
        rnd = sw["round"]
        is_final = rnd >= sw["max_rounds"]
        slots = sorted((sw.get("explorers") or {}).keys(), key=lambda s: int(re.sub(r"\D", "", s) or 0))
        L = self.header(a, f"Task card: PLANNER, Swarm {sw['id']} round {rnd}/{sw['max_rounds']} convergence decision", fresh)
        L[2:2] = [_SWARM_MODE, ""]
        L += [
            f"All explorers and both comparative reviewers have finished **Swarm `{sw['id']}` round {rnd} of {sw['max_rounds']}** for **{team_name(tid)}**.",
            "",
            "## Inputs",
            f"- Frozen swarm contract: `{self.R(a, self.repo / sw['contract_file'])}`",
            f"- Comparative candidate packet: `{self.R(a, self.repo / sw['compare_file'])}`",
        ]
        for role in cfg.REVIEW_ROLES:
            rf = (sw.get("reviews") or {}).get(role, {}).get("file")
            if rf:
                L.append(f"- {cfg.ROLE_TITLE[role]} comparative review: `{self.R(a, self.repo / rf)}`")
        L += [
            "",
            "## Choose ONE convergence action",
            f"- **`SWARM_DECISION: PROMOTE: <slot>`** (one of {', '.join(slots)}): merge ONLY that winning branch into {team_name(tid)}, archive losers, and report development evidence. Reserve locked held-out testing for a separate confirmation directive.",
            "- **`SWARM_DECISION: SYNTHESIZE: <s_i>, <s_j>`**: spawn 1 focused convergence coder starting from `<s_i>` to integrate the exact winning piece from `<s_j>`, followed by Bug + Science review.",
        ]
        if not is_final:
            L.append(
                f"- **`SWARM_DECISION: NEXT_ROUND: <short reason>`**: advance to round {rnd + 1}/{sw['max_rounds']}. "
                "Explain what failed and what the next round should test. Fresh approaches will be proposed "
                f"independently. To retain up to {sw['max_explorers'] - 1} promising branches, write just those "
                f"refinements in `{self.R(a, next_app_file)}` as `### s1: <name>` with `Seed: <prior_slot>` "
                "and a concrete refinement. Leave at least one place open."
            )
        else:
            L.append(f"- **Final round ({rnd}/{sw['max_rounds']}):** `NEXT_ROUND` is NOT allowed — you MUST converge (`PROMOTE`, `SYNTHESIZE`, or `NO_WINNER`).")
        L += [
            "- **`SWARM_DECISION: NO_WINNER: <reason>`**: no valid candidate cleared the bar; preserve negative evidence and re-plan cleanly.",
            "- Never promote a candidate the Bug Reviewer disqualified for correctness/leakage unless you explicitly resolve the objection.",
            "",
        ]
        L += skills.planner_guidance(self, tid=tid, allow_swarm_planner=True)
        L += self.write_block(a, out, "SWARM_DECISION", [
            f"`## For the human`: crisp 3–5 line plain-language comparison explaining why this decision won and what happens next. {self.reminder}",
            "`## Synthesis / Handoff details`: if `SYNTHESIZE`, state exact pieces to take from `<s_i>` and `<s_j>`; if `PROMOTE`, propose a separate confirmation directive if warranted.",
            *self.record_part(),
        ])
        return "\n".join(L) + "\n"

    def swarm_synthesize_card(self, tid: str, sw: dict, out: Path, fresh: bool) -> str:
        """1-round convergence synthesizer combining two complementary candidates cleanly."""
        sy = sw["synthesizer"]
        a = self.agents[sy["agent_id"]]
        s_i, s_j = (sy.get("from_slots") or ["s1", "s2"])[:2]
        e_i = (sw.get("explorers") or {}).get(s_i, {})
        e_j = (sw.get("explorers") or {}).get(s_j, {})
        L = self.header(a, f"Task card: SWARM SYNTHESIZER ({team_name(tid)}, {sw['id']}: {s_i} + {s_j})", fresh)
        L[2:2] = [_SWARM_MODE, ""]
        L += [
            f"You are running the **single convergence round** for swarm `{sw['id']}` on branch `{sy['branch']}` "
            f"(already branched from primary candidate `{s_i}: {e_i.get('approach', s_i)}`).",
            "",
            "## Inputs",
            f"- Frozen swarm contract: `{self.R(a, a.cwd / cfg.LOOP / 'SWARM.md')}`",
            f"- Primary candidate `{s_i}` ({e_i.get('approach', s_i)}) worktree (read-only): `{self.R(a, self.repo / e_i['workdir'])}`" if e_i.get("workdir") else "",
            f"- Secondary candidate `{s_j}` ({e_j.get('approach', s_j)}) worktree (read-only): `{self.R(a, self.repo / e_j['workdir'])}`" if e_j.get("workdir") else "",
            "",
            "## Planner's synthesis instructions",
            sy.get("instructions") or f"Combine the strongest verified parts of {s_i} and {s_j}.",
            "",
            "## Rules",
            "- Integrate cleanly, run the frozen dev benchmark & tests, and stay strictly off the locked held-out boundary.",
            self.heavy_lock_hint(tid, "synth", max_slots=sw.get("max_local_heavy")),
            "- Commit your synthesized changes cleanly to your branch.",
            "",
        ]
        L += self.write_block(a, out, "EXPLORER", [
            "`## Approach`: what was combined from each candidate.",
            "`## Dev evaluation`: exact dev benchmark metrics vs. both parent candidates and the frozen bar.",
            "`## Trade-offs & limitations` and `## Commits & key files`.",
        ])
        return "\n".join([x for x in L if x is not None]) + "\n"

    def swarm_synth_review_card(self, tid: str, sw: dict, role: str, out: Path, fresh: bool) -> str:
        """Bug / Science review gate on the synthesized hybrid branch before promotion."""
        a = self.agent_of(tid, role)
        sy = sw["synthesizer"]
        from_slots = " + ".join(sy.get("from_slots") or [])
        L = self.header(a, f"Task card: {cfg.ROLE_TITLE[role]} ({team_name(tid)}), Swarm {sw['id']} synthesis review", fresh)
        L[2:2] = [_SWARM_MODE, ""]
        L += [
            f"Verify the synthesized convergence branch combining **{from_slots}** before Sloop promotes it to **{team_name(tid)}**.",
            "",
            "## Inputs",
            f"- Frozen swarm contract: `{self.R(a, self.repo / sw['contract_file'])}`",
            f"- Synthesized worktree (read-only): `{self.R(a, self.repo / sy['workdir'])}` (branch `{sy['branch']}`)",
            f"- Synthesis candidate report: `{self.R(a, self.repo / sy['candidate_file'])}`" if sy.get("candidate_file") else "",
            "",
            "## Lens",
            *_mode_rules(self, role, "exploration"),
            "- Return `VERDICT: OK` if the synthesized branch is sound and ready to promote (development evidence only). Return `VERDICT: CHANGES` if a blocking flaw prevents promotion (Sloop will fall back to the verified primary candidate).",
            "",
        ]
        L += self.write_block(a, out, "VERDICT", [
            "MUST FIX (only blocking flaws) · SHOULD FIX · Notes",
            *self.record_part(),
        ])
        return "\n".join([x for x in L if x is not None]) + "\n"
