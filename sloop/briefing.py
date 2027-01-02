"""Independent read-only Project Brief synthesis (auto-refreshed at checkpoints + on-demand)."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

from . import config as cfg, strategy
from .evidence import EvidenceSnapshot
from .feed import briefing_since
from .glossary import extract_briefing_terms, merge_glossary_terms
from .jobs import (
    SANDBOX_EXEC,
    active_busy_marker,
    pid_alive as _pid_alive,
    read_live_config_values,
    sandbox_readonly_cmd as _guarded,
)
from .prompts import load_rules
from .record import parse_capabilities, parse_milestones
from .summary_util import summary_sentence
from .util import Paths, clip_words, communicate_generation, directive_plain, heading_body, jsonl_dicts, load_json, read_text, save_json, section, team_name

BRIEFING_PROMPT = """# Project Brief (read-only synthesis)

You are writing the concise **Project Brief** for the researcher overseeing this project in Sloop.
**You can read this folder, but NEVER create, modify, or delete any file.**

Read the project's current state from disk:
- `research/OBJECTIVE.md` (or `research/GOALS.md`), `research/CAPABILITIES.md` (when present), `research/MILESTONES.md` (when present), `research/CLAIMS.md`, and `.herdr-loop/slides/story.md` (when present)
- Use the applied assignment and constraints supplied below. Skip private notes, steering, skills and draft plans.
- Use finalized reports and both independent reviews for the supplied events. Skip in-flight work and pending edits.

Synthesize what actually happened recently (roughly the last 24 hours or last 2–3 checkpoints) into a candid,
executive-grade briefing the researcher can take in within a minute. **Say each thing once:** the lead is the only
summary, and each section adds what the others don't. Start your reply with the lead itself: no notes about what you
read or couldn't read, and no horizontal rules. Use this exact structure:

1. **Lead takeaway (first paragraph, NO heading):** 1 plain sentence, at most 40 words: the headline takeaway
   for the brief (live in-flight activity is shown separately under Currently running; leave supporting results to
   Recent progress). Avoid recapping project history.
2. `### Recent progress` — up to 3 bullets, each at most 50 words and with no nested bullets, on what was actually
   done, tested, or learned over the last 1–2 checkpoints. Give the concrete results and comparisons behind the lead
   rather than repeating it, and state key caveats honestly inline.
3. `### Sticking points & tensions` — up to 3 bullets, each at most 50 words and with no nested bullets, on what is
   holding back a decisive test or slowing progress: unresolved scientific gates, **any overruled reviewer concerns or planner–reviewer
   disagreements** you find in recent reviews, and multi-round engineering/audit churn.
4. `### Coming next` — Sloop shows this as the Planner’s recommendation. In one or two sentences, name the
   next action the Planner favors and why. Distinguish assigned work from a proposal awaiting a decision.
   If the Planner has no preference, say so and name the open choice. Requests already lists the options.
   Never invent a plan, ask for approval or put your own advice here.
5. `### Strategic assessment` — form your own judgment from the evidence before comparing it with the
   Planner’s recommendation. The researcher will read the two together. Follow the decision guidance below.
6. Optionally, if the brief or recent project work uses domain-specific technical terms or jargon that aren't everyday
   English (skip ordinary words), append a compact fenced ```` ```glossary ```` JSON array at the very end (stripped
   before display and merged into Sloop's hover glossary):
   ```glossary
   [{"term": "MLP freezing", "definition": "Holding later feed-forward layers fixed during a swap to measure how much effect flows through them."}]
   ```

Select zero to three material points per section. Omit empty optional sections. Use the checkpoint window, never
"since your last visit". Pair conclusions with any material contrary evidence, including older negative controls.
Link short descriptive phrases using the exact ref anchors in Evidence candidates. Cite specific experiments,
hypothesis revisions and research questions when relevant. Link changes and next steps to supplied #q- anchors
where helpful. Never infer confidence from a question title. A step batch may contain unrelated probes. Use only current
evidence for support. Treat corrections and withdrawals as changes, never support. Avoid links in the lead.

Write in plain, conceptual language: avoid jargon whenever an everyday phrase is just as accurate, and skip raw file
paths, commit hashes, or dumps of run IDs. When a technical term is genuinely needed for precision, define it briefly
in plain words."""


def briefing_file(repo: Path) -> Path:
    return Paths(repo).root / "briefing.json"


def briefing_busy_file(repo: Path) -> Path:
    return Paths(repo).root / "briefing.busy"


def is_briefing_busy(repo: Path) -> dict:
    """Return busy metadata dict if a briefing generation is currently running, else {}."""
    return active_busy_marker(briefing_busy_file(repo), max(cfg.CHAT_TIMEOUT_SEC + 30, 960))


def read_live_briefing_settings() -> tuple:
    """Read current (BRIEFING_AFTER_CHECKPOINT, BRIEFING_MODEL) from herdr_loop_config.py if present, else cfg."""
    live = read_live_config_values({
        "BRIEFING_AFTER_CHECKPOINT": cfg.BRIEFING_AFTER_CHECKPOINT,
        "BRIEFING_MODEL": cfg.BRIEFING_MODEL,
    })
    return bool(live["BRIEFING_AFTER_CHECKPOINT"]), str(live["BRIEFING_MODEL"] or "")


def available_models() -> list:
    return cfg.available_chat_models()


def resolve_briefing_model(override: str = "") -> tuple:
    """Return (model_dict_or_None, configured_name, effective_name, models_list)."""
    default = cfg.resolve_model_setting("BRIEFING_MODEL", override)
    if not override and not default[1]:
        advisor, configured, name, models = cfg.resolve_model_setting("ADVISOR_MODEL")
        if configured and advisor and advisor.get("ok"):
            return advisor, "", name, models
    return default


def _cli_command(
    kind: str,
    args: list,
    prompt: str,
    repo: Path,
    session: str = "",
    no_tools: bool = False,
    images=(),
) -> list:
    args = [str(a) for a in args]
    if images and not no_tools and kind != "codex":
        args += ["--add-dir", str(images[0].parent)]
    if kind == "claude":
        tool_flags = ["--tools", ""] if no_tools else ["--allowedTools", "Read,Grep,Glob"]
        return (
            ["claude", "-p", prompt, "--output-format", "json"]
            + (["--resume", session] if session else [])
            + args
            + ["--permission-mode", "dontAsk"]
            + tool_flags
        )
    if kind == "codex":
        if not no_tools:
            for path in images:
                args += ["--image", str(path)]
        if session:
            return (
                ["codex", "exec", "resume", "--json", "--skip-git-repo-check"]
                + args
                + ["-c", 'sandbox_mode="read-only"', session, prompt]
            )
        return ["codex", "exec", "--json", "--skip-git-repo-check", "-C", str(repo)] + args + [
            "-s", "read-only", prompt]
    has_mode = any(a == "--mode" or a.startswith("--mode=") for a in args)
    extra = ["--mode=auto"] if (not has_mode and sys.platform == "darwin" and os.path.exists(SANDBOX_EXEC)) else []
    return ["agy", "-p", prompt, "--output-format", "json"] + (["--conversation", session] if session else []) + extra + args


def _parse_cli_output_session(kind: str, out: str) -> tuple:
    """(reply_text, session_id, error) from claude/codex/agy JSON output."""
    if kind == "codex":
        sid, texts, err = "", [], ""
        for line in out.splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            item = e.get("item") or {}
            if e.get("type") == "thread.started":
                sid = str(e.get("thread_id") or "")
            elif e.get("type") == "item.completed" and item.get("type") == "agent_message":
                texts.append((item.get("phase") == "final_answer", str(item.get("text") or "")))
            elif e.get("type") in ("error", "turn.failed"):
                err = str(e.get("message") or (e.get("error") or {}).get("message") or "turn failed")
        final = [t for f, t in texts if f] or [t for _, t in texts]
        return (final[-1] if final else ""), sid, err
    d: dict = {}
    for cand in (out, *reversed(out.strip().splitlines())):
        try:
            d = json.loads(cand)
            break
        except ValueError:
            continue
    if not isinstance(d, dict):
        d = {}
    if kind == "claude":
        sid = str(d.get("session_id") or "")
        res = str(d.get("result") or "")
        return ("", sid, res or "failed") if d.get("is_error") else (res, sid, "")
    sid = str(d.get("conversation_id") or "")
    ok = d.get("status") in (None, "SUCCESS")
    return (str(d.get("response") or "") if ok else ""), sid, ("" if ok else str(d.get("error") or d.get("status")))


def _parse_cli_output(kind: str, out: str) -> tuple:
    """(reply_text, error) from claude/codex/agy JSON output."""
    text, _, err = _parse_cli_output_session(kind, out)
    return text, err


def _strip_preamble(text: str) -> str:
    """Drop notes a model wrote before its lead and set off with a horizontal rule ("I couldn't read X ... ---")."""
    s = (text or "").strip()
    head = re.search(r"^#{1,6}\s", s, re.M)
    top = s[:head.start()] if head else s
    rules = list(re.finditer(r"^\s*(?:-{3,}|\*{3,}|_{3,})\s*$", top, re.M))
    if not rules:
        return s
    rest = s[rules[-1].end():].strip()
    return rest if rest else s


def _extract_headline(text: str) -> str:
    """Pull the first non-heading prose paragraph as the 1-2 sentence lead takeaway."""
    paras = [p.strip() for p in re.split(r"\n\s*\n", (text or "").strip()) if p.strip()]
    for p in paras:
        if not p.startswith(("#", "-", "*", "```")):
            clean = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", p)
            clean = re.sub(r"[*_`]+", "", clean).strip()
            return clip_words(" ".join(clean.split()), 240)
    return clip_words(" ".join((text or "").split()), 200)


def _kill_group(p, sig) -> None:
    try:
        os.killpg(p.pid, sig)
    except OSError:
        pass


def run_readonly_session(
    chosen: dict,
    cmd: list,
    repo: Path,
    env: dict = None,
    on_proc=None,
    is_stopped=None,
    what: str = "The model",
    *,
    timeout: int = None,
) -> tuple:
    """Run a headless model command in the project, read-only: (reply_text, session_id, error)."""
    limit = cfg.CHAT_TIMEOUT_SEC if timeout is None else timeout
    if is_stopped and is_stopped():
        return "", "", "Stopped."
    text, sid, err = "", "", ""
    proc = subprocess.Popen(
        cmd, cwd=str(repo), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env=env if env is not None else os.environ.copy(), start_new_session=True,
    )
    if on_proc:
        on_proc(proc)
    try:
        out, err_out = communicate_generation(proc, limit, is_stopped)
    except subprocess.TimeoutExpired:
        _kill_group(proc, signal.SIGKILL)
        proc.communicate()
        duration = (f"{limit // 3600} hours" if limit >= 7200 and not limit % 3600 else
                    f"{limit // 60} minutes" if not limit % 60 else f"{limit} seconds")
        err = f"{what} timed out after {duration}."
    else:
        if is_stopped and is_stopped():
            err = "Stopped."
        else:
            text, sid, err = _parse_cli_output_session(chosen["kind"], out.decode(errors="replace"))
            if not text and not err:
                lines = err_out.decode(errors="replace").strip().splitlines()
                err = lines[-1][:300] if lines else f"Exited without a reply (code {proc.returncode})."
    return text, sid, err


def run_readonly(chosen: dict, cmd: list, repo: Path, env: dict = None, on_proc=None, is_stopped=None,
                 what: str = "The model", *, timeout: int = None) -> tuple:
    """Run a headless model command in the project, read-only: (reply_text, error)."""
    text, _, err = run_readonly_session(chosen, cmd, repo, env, on_proc, is_stopped, what, timeout=timeout)
    return text, err


def run_readonly_turn(
    chosen: dict,
    prompt: str,
    repo: Path,
    *,
    session: str = "",
    fresh_prompt: str = "",
    images=(),
    no_tools: bool = False,
    env: dict = None,
    on_proc=None,
    is_stopped=None,
    what: str = "The model",
    timeout: int = None,
) -> tuple:
    """Run a read-only turn, resuming `session` when given and automatically falling back to a fresh turn
    with `fresh_prompt or prompt` if resume fails. Returns (reply_text, session_id, error)."""
    cmd = _guarded(
        _cli_command(chosen["kind"], chosen.get("args") or [], prompt, repo, session=session, no_tools=no_tools, images=images),
        repo,
    )
    text, sid, err = run_readonly_session(chosen, cmd, repo, env, on_proc, is_stopped, what, timeout=timeout)
    if session and (err or not text) and not (is_stopped and is_stopped()):
        fallback = fresh_prompt or prompt
        cmd2 = _guarded(
            _cli_command(chosen["kind"], chosen.get("args") or [], fallback, repo, session="", no_tools=no_tools, images=images),
            repo,
        )
        text, sid, err = run_readonly_session(chosen, cmd2, repo, env, on_proc, is_stopped, what, timeout=timeout)
    return text, (sid or session), err


STATUS_PROMPT = """# Currently running (read-only)

Describe what the teams are actively running RIGHT NOW for the researcher — NOT a recap of the last completed
step or checkpoint. Use the live run state and active assignments supplied below (and inspect .herdr-loop/STATUS.md
or active directive files if needed).

Rules:
- Lead with what is actively happening right now: which team is building, testing, reviewing, waiting on a job,
  or planning what, and what specific question or check that work targets.
- If multiple teams are active, cover each concisely (write Team 1 for t1, Team 2 for t2, and so on).
- Clearly distinguish unreviewed in-flight work or active reviews from verified results.
- If the run is paused, waiting for check-in, or stopped, say so plainly and note what is paused or waiting.
- Never change files, run experiments, or take actions.
- Return one short paragraph of 1–3 plain sentences, at most 60 words. No heading, bullets, preamble, glossary,
  or other sections. Use everyday plain language (skip raw file paths, commit hashes, or run IDs)."""


def _controller_pid(repo):
    from .util import loop_key, state_dir
    info = load_json(state_dir() / f"{loop_key(repo)}.json", {})
    pid = info.get("pid") if isinstance(info, dict) else None
    return pid if isinstance(pid, int) and _pid_alive(pid) else None


# Bump when the full Brief's inputs or encoding change. Keep readers for the prior inputs below.
_EVIDENCE_VERSION = 3


def _digest(parts):
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()


def _disputes(view):
    return [(x.get("claim"), x.get("status")) for x in view.pending
            if x.get("status") in ("contested", "retracted", "refuted")]


def _evidence_digest(view, facts, *, background=False):
    checkpoint = (view.state.get("checkpoints") or [{}])[-1].get("id")
    return _digest([view.state.get("run_id"), None if background else checkpoint, *facts])


def _revision(repo, *, full=False, background=False, snapshot=None):
    """Pin material facts once per read. An unrelated new step alone does not expire the full Brief."""
    view = snapshot or EvidenceSnapshot(repo)
    p, state, feed = view.p, view.state, view.feed
    refs = view.linked | view.changes
    if full:
        refs.update(rid for q in view.entries.values() for rid in q.get("experiments", []))
    rollback = [e for e in feed if e.get("kind") == "rollback"]
    parts = [rollback, view.hypotheses, view.claims, {rid: view.signature(rid) for rid in refs},
             read_text(p.objective), _disputes(view)]
    if full:
        parts.append(view.entries)
        parts.extend(read_text(path) for path in (p.knowledge_state, p.findings, p.milestones))
        parts.append([[c[k] for k in ("id", "name", "status", "idea", "success_bar", "milestones")]
                      for c in parse_capabilities(read_text(p.capabilities))])
    else:
        latest = next((e for e in reversed(feed) if e.get("kind") in ("step", "checkpoint", "proposal_decided")), {})
        parts.extend([_controller_pid(repo), state.get("phase"), state.get("paused"), state.get("waiting_checkin"),
                      [(x.get("id"), x.get("status"), x.get("decided")) for x in state.get("proposals", [])],
                      latest, [x for x in view.decisions if strategy.substantive(x)],
                      section(view.notebook, "Current assignment"), view.instructions])
    return _evidence_digest(view, parts, background=background)


def _legacy_brief_parts(saved, view):
    """Reproduce the old writer's ordered rows and raw file text from the same evidence snapshot."""
    p, lineage = view.p, view.original
    material = [r for r in view.rows if r.get("id") in view.linked or r.get("id") in lineage["corrects"]
                or lineage["status"](r.get("id")) != "current"]
    parts = [[e.get("t") for e in view.feed if e.get("kind") == "rollback"],
             read_text(p.hypotheses), read_text(p.claims), material]
    # The later v1 writer introduced separate live status and included question-linked results.
    if "status_revision" in saved or saved.get("evidence_version") == 2:
        parts.extend([read_text(p.objective), _disputes(view)])
        ids = {rid for q in jsonl_dicts(p.knowledge) for rid in q.get("experiments", [])}
        if ids:
            parts.append([r for r in view.rows if r.get("id") in ids])
    if saved.get("evidence_version"):
        parts.extend(read_text(path) for path in (p.knowledge, p.knowledge_state, p.findings, p.capabilities, p.milestones))
    return parts


def _brief_freshness(saved, view, revision):
    """Validate the narrative without rewriting it. Recommendations always require the current checks."""
    previous = saved.get("revision")
    version = saved.get("evidence_version")
    if not previous:
        return "invalid" if version else "current"
    if previous == revision:
        return "current"
    background = saved.get("background_revision")
    if background and background == _revision(view.p.repo, full=True, background=True, snapshot=view):
        return "dated"
    # v0.9.1 changed the digest without changing v2. Try the old format only on a mismatch.
    if version not in (None, 1, 2):
        return "invalid"
    # A pending challenge was invisible to the earliest writers. Never reinstate it by upgrading.
    if version != 2 and "status_revision" not in saved and _disputes(view):
        return "invalid"
    parts = _legacy_brief_parts(saved, view)
    if previous == _evidence_digest(view, parts):
        return "current"
    if background and background == _evidence_digest(view, parts, background=True):
        return "dated"
    return "invalid"


def _grounding(repo, *, snapshot=None):
    from .advisor_context import public_reviews
    from .record import ResultLinks
    snapshot = snapshot or EvidenceSnapshot(repo)
    p, events = snapshot.p, snapshot.events
    reviews = public_reviews(p, snapshot.state, events)
    links = ResultLinks(p, snapshot.rows, snapshot=snapshot)
    updates = [dict(tr, hypothesis=h.get("id")) for h in snapshot.hypotheses
               for tr in h.get("transitions", []) if not tr.get("retrospective")]
    updates.sort(key=lambda tr: tr.get("t") or 0, reverse=True)
    comparisons, observations = [], None
    seen = set()
    for tr in updates:
        if tr["hypothesis"] in seen or not (tr.get("evidence_ids") or tr.get("observation") or tr.get("status") != "active"):
            continue
        if len(seen) == 3:
            break
        seen.add(tr["hypothesis"])
        arms = []
        ids = tr.get("evidence_ids") or []
        if len(ids) > 5:
            from .comparisons import select
            from .record import experiments_view
            if observations is None:
                observations = {r["id"]: r for r in experiments_view(repo, snapshot=snapshot)}
            ids = [r["id"] for r in select([observations.get(i, {"id": i}) for i in ids], 5)]
        for rid in ids:
            r = links.rows.get(rid, {})
            current = links.status(rid)
            arm = dict(id=rid, state=current, review=snapshot.reviews.get(rid, "awaiting"))
            if current == "current":
                arm.update(name=clip_words(str(r.get("arm") or r.get("method") or rid), 80), value=clip_words(str(r.get("metrics")), 160),
                           unit=r.get("units") or r.get("unit"), mode=r.get("mode"), split=r.get("split"))
            arms.append(arm)
        comparisons.append(dict(hypothesis=tr["hypothesis"], status=tr.get("status"), arms=arms,
                                why=clip_words(tr.get("interpretation"), 240), next=clip_words(tr.get("next_test"), 180)))
    context = ("\nApplied revisions and public reviews (evidence only). Check named arms, direction, units and scope. "
               "Treat corrected or unavailable evidence as needing reassessment. Lead with the change or blocker. "
               "In a full brief explain the comparison, strongest contrary evidence and what could reverse the decision.\n"
               + json.dumps(comparisons, ensure_ascii=False) + "\nReviews: " + ", ".join(reviews))
    # Never use an arbitrary matching value from an in-flight or rolled-back experiment.
    cited = {rid for e in events if e.get("kind") == "step" for rid in e.get("results") or []}
    cited.update(links.citations)
    cited.update(links.support)
    sources = [r.get("metrics") for k, r in links.rows.items() if k in cited
               and links.status(k) in ("current", "disputed") and k in snapshot.owners]
    sources += [e.get("summary") or e.get("digest") for e in events[-20:]
                if e.get("kind") in ("step", "checkpoint") and all(links.status(k) == "current" for k in e.get("results") or [])]
    sources += [read_text(repo / f)[:4000] if f.startswith(cfg.LOOP + "/") else f for f in reviews]
    return context, json.dumps(sources, ensure_ascii=False)


def _check_status(text, sources):
    from .slides_lint import find_numbers
    from .slides_story import _parse_numeric_tokens, _num_matches
    pool = _parse_numeric_tokens(sources)
    for figure in find_numbers(text):
        tokens = _parse_numeric_tokens(figure)
        if tokens and not _num_matches(*tokens[0], pool):
            raise ValueError("A figure in the status could not be traced to current evidence.")


def live_running_state(repo: Path, *, snapshot=None) -> dict:
    """Deterministic snapshot of what is actively running right now, plus prompt context and change signature."""
    p = snapshot.p if snapshot else Paths(repo)
    state = (snapshot.state if snapshot else load_json(p.state, {})) or {}
    pid_alive = bool(_controller_pid(repo))
    if not pid_alive:
        controller = "stopped"
    elif state.get("waiting_checkin"):
        controller = "checkin"
    elif state.get("paused"):
        controller = "paused"
    else:
        controller = "running"
    running = controller == "running"

    cp = state.get("checkpoint") if isinstance(state.get("checkpoint"), dict) else None
    cl = state.get("code_cleanup") if isinstance(state.get("code_cleanup"), dict) else None
    if cl and cl.get("stage") == "complete":
        cl = None
    active_teams = [
        (tid, t) for tid, t in sorted((state.get("teams") or {}).items())
        if isinstance(t, dict) and t.get("active")
    ]
    pending = [q for q in (state.get("pending") or []) if isinstance(q, dict) and not q.get("answered")]

    teams_sig = []
    times = []
    summary_parts = []
    ctx_lines = [f"\n## Live run state right now\nController: {controller}"]

    if cp:
        cp_id = cp.get("id")
        stage = str(cp.get("stage") or "checkpoint")
        crit_v = (cp.get("plan_critique") or {}).get("verdict")
        if cp.get("started"):
            times.append(float(cp["started"]))
        stage_lbl = {
            "review": "running checkpoint reviews",
            "planner": "planner drafting the next plan",
            "critic": "Plan Critic reviewing the proposed plan",
            "revise": "planner revising the plan after critique",
        }.get(stage, stage)
        if running:
            label = f"c{int(cp_id):02d}" if isinstance(cp_id, int) else str(cp_id or "")
            summary_parts.append(f"Checkpoint {label} is in progress ({stage_lbl}).".replace("  ", " "))
        ctx_lines.append(f"Active checkpoint: id={cp_id}, stage={stage}, reason={cp.get('reason') or ''}, critic={crit_v or 'none'}")

    if cl:
        mode_lbl = "refactor" if cl.get("mode") == "refactor" else "code cleanup"
        stage = str(cl.get("stage") or "working")
        if cl.get("started"):
            times.append(float(cl["started"]))
        if running:
            summary_parts.append(f"Code {mode_lbl} is running ({stage}).")
        ctx_lines.append(f"Active cleanup: mode={mode_lbl}, stage={stage}, team={cl.get('team') or ''}, error={cl.get('error') or ''}")

    for tid, t in active_teams:
        w = t.get("wait") if isinstance(t.get("wait"), dict) else None
        sw = t.get("swarm") if isinstance(t.get("swarm"), dict) else None
        wait_desc = str((w or {}).get("desc") or (w or {}).get("job") or (w or {}).get("target") or (w or {}).get("command") or "").strip()
        wait_key = (bool(w), wait_desc[:120])
        swarm_key = (sw.get("round"), sw.get("phase"), sw.get("active")) if sw else None
        step_no = t.get("step")
        phase = str(t.get("phase") or "coder")
        mode = str(t.get("step_mode") or t.get("mode") or "exploration")
        teams_sig.append((
            tid, t.get("directive"), t.get("workstream"), phase, step_no, mode,
            wait_key, swarm_key, bool(t.get("error")),
        ))
        for tk in (t.get("phase_started"), (w or {}).get("since")):
            if isinstance(tk, (int, float)) and tk > 0:
                times.append(float(tk))
        plain = directive_plain(p.root, t.get("directive"), tid)
        title = (plain.get("title") or t.get("title") or t.get("workstream") or "").strip()
        purpose = (plain.get("summary") or "").strip()
        if t.get("error"):
            phase_s = "stopped on an error"
        elif sw:
            phase_s = f"swarm round {sw.get('round') or 1} ({sw.get('phase') or 'exploring'})"
        elif w:
            phase_s = f"waiting on background job ({clip_words(wait_desc, 50)})" if wait_desc else "waiting on a background job"
        elif phase == "review":
            phase_s = "in bug and science review"
        else:
            phase_s = "working"
        if running:
            who = team_name(tid)
            tag = f"Step {step_no}, {phase_s}" if step_no else phase_s
            line = f"{who} ({tag}): {title}" if title else f"{who} ({tag})"
            if not line.endswith((".", "!", "?")):
                line += "."
            summary_parts.append(line)
        ctx_lines.append(
            f"- {team_name(tid)} ({tid}): step={step_no}, phase={phase_s}, mode={mode}, "
            f"directive={t.get('directive') or ''}, workstream={t.get('workstream') or ''}, title={title}"
        )
        if purpose:
            ctx_lines.append(f"  Plain summary: {clip_words(purpose, 180)}")
        body = strategy.applied_directive(p, tid, t)
        if body:
            obj_s = section(body, "Objective") or section(body, "In plain words") or body
            ctx_lines.append(f"  Active assignment excerpt: {clip_words(' '.join(obj_s.split()), 240)}")
        if w and wait_desc:
            ctx_lines.append(f"  Active background job: {clip_words(wait_desc, 160)}")
        if phase == "review" and isinstance(step_no, int):
            wd = p.repo if t.get("workdir", ".") == "." else p.repo / str(t["workdir"])
            rep = read_text(wd / cfg.LOOP / "steps" / f"{step_no:04d}" / "coder.md")
            if rep:
                snip = section(rep, "For the human") or section(rep, "Summary") or rep
                ctx_lines.append(f"  UNREVIEWED in-flight step report under review: {clip_words(' '.join(snip.split()), 180)}")

    if pending:
        q_desc = ", ".join(f"{q.get('id')} ({clip_words(str(q.get('question') or q.get('reason') or ''), 80)})" for q in pending[:3])
        ctx_lines.append(f"Open human requests: {q_desc}")
        if running:
            summary_parts.append(f"Waiting on {len(pending)} open request{'s' if len(pending) != 1 else ''}.")

    if controller == "running":
        summary = " ".join(summary_parts) if summary_parts else "Agents are starting up."
    elif controller == "checkin":
        summary = "Nothing is running right now — waiting for your next task."
    elif controller == "paused":
        reason = str(state.get("pause_reason") or "").strip()
        summary = (f"Nothing is running right now — paused ({clip_words(reason, 100)})."
                   if reason else "Nothing is running right now — the run is paused.")
    else:
        summary = "Nothing is running right now — the run is stopped."

    sig = _digest([
        state.get("run_id"),
        controller,
        state.get("phase"),
        (cp.get("id"), cp.get("stage"), (cp.get("plan_critique") or {}).get("verdict")) if cp else None,
        (cl.get("mode"), cl.get("stage"), cl.get("team"), bool(cl.get("error"))) if cl else None,
        teams_sig,
        [q.get("id") for q in pending],
    ])
    return {
        "controller": controller,
        "running": running,
        "running_sig": sig,
        "summary": summary,
        "context": "\n".join(ctx_lines),
        "t": max(times) if times else 0.0,
    }


def running_signature(repo: Path, *, snapshot=None) -> str:
    return live_running_state(repo, snapshot=snapshot)["running_sig"]


def status_busy(repo: Path) -> bool:
    return bool(active_busy_marker(Paths(repo).root / "briefing-status.busy", max(cfg.CHAT_TIMEOUT_SEC + 30, 960)))


def status_due(repo: Path, started: float) -> bool:
    """Refresh whenever something new starts running, plus periodically on long turns (0 = manual only)."""
    key = "BRIEFING_STATUS_MIN"
    minutes = int(read_live_config_values({key: cfg.BRIEFING_STATUS_MIN})[key])
    if minutes <= 0:
        return False
    live = live_running_state(repo)
    if not live["running"]:
        return False
    status = load_json(Paths(repo).root / "briefing-status.json", {})
    sig = live["running_sig"]
    if sig != status.get("running_sig") and sig != status.get("attempted_running_sig"):
        # Brief coalesce so multi-team dispatches a couple seconds apart combine into one call.
        if live["t"] and (time.time() - live["t"]) < 3.0:
            return False
        return True
    last = status.get("attempted", 0) or started
    return time.time() - last >= minutes * 60


def generate_status(repo: Path, trigger: str = "manual", model_override: str = "",
                    env: dict = None, on_proc=None, is_stopped=None, *, loop_started=None) -> dict:
    """Refresh only Currently running, completely independent of the full Project Brief."""
    root = Paths(repo).root
    root.mkdir(parents=True, exist_ok=True)
    dest = root / "briefing-status.json"
    busy = root / "briefing-status.busy"
    with (root / "briefing-status.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {}
        if loop_started is not None and not status_due(repo, loop_started):
            return {}
        started = time.time()
        save_json(busy, {"pid": os.getpid(), "t": started, "trigger": trigger})
        live_sig = ""
        try:
            try:
                chosen, _, name, _ = resolve_briefing_model(model_override)
                if not chosen or not chosen.get("ok"):
                    raise ValueError(f"Project Brief model '{name}' is unavailable.")
                view = EvidenceSnapshot(repo)
                revision = _revision(repo, snapshot=view)
                live = live_running_state(repo, snapshot=view)
                live_sig = live["running_sig"]
                context, sources = _grounding(repo, snapshot=view)
                text, _, err = run_readonly_turn(
                    chosen, STATUS_PROMPT + live["context"] + context, repo, env=env, on_proc=on_proc,
                    is_stopped=is_stopped, what="Currently running",
                )
                if is_stopped and is_stopped():
                    return {}
                text = _strip_preamble(text)
                if err or not text or re.search(r"(?m)^\s*(?:#|```|[-*] )", text) or len(text.split()) > 90:
                    raise ValueError(err or "Expected a short status paragraph.")
                _check_status(text, sources + "\n" + live["context"])
                if revision != _revision(repo):
                    raise ValueError("Evidence changed during the refresh.")
                if live_sig != running_signature(repo):
                    raise ValueError("Running activity changed during the refresh.")
                data = {
                    "revision": revision,
                    "running_sig": live_sig,
                    "attempted_running_sig": live_sig,
                    "controller": live["controller"],
                    "text": " ".join(text.split()),
                    "model": chosen["name"],
                    "started": started,
                    "t": time.time(),
                    "trigger": trigger,
                }
            except (OSError, ValueError) as e:
                data = load_json(dest, {})
                data.update(error=str(e)[:300], error_t=started)
                if live_sig:
                    data["attempted_running_sig"] = live_sig
            data["attempted"] = time.time()
            save_json(dest, data)
            return data
        finally:
            busy.unlink(missing_ok=True)


def _reviewed_fallback(repo, *, snapshot=None):
    view = snapshot or EvidenceSnapshot(repo)
    run, status = view.state.get("run_id"), view.status
    for event in reversed(view.events):
        if event.get("kind") != "step" or event.get("run") != run:
            continue
        if (event.get("summary") and event.get("results") and all(status(r) == "current" for r in event["results"])
                and all(event.get("verdicts", {}).get(role) == "OK" for role in cfg.REVIEW_ROLES)):
            sentence = summary_sentence(event["summary"]) or "The latest measurements passed both step reviews."
            return {"text": "Last reviewed step · " + sentence, "t": event.get("t"),
                    "ref": event.get("event_ref"), "step": event["step"]}
    return {"text": "No current reviewed result is available."}


def _current_status(repo: Path, brief: dict, fallback=None, *, snapshot=None) -> dict:
    """Return what is actively running right now, decoupled from the full Project Brief's timestamp."""
    status = load_json(Paths(repo).root / "briefing-status.json", {})
    rev = _revision(repo, snapshot=snapshot)
    live = live_running_state(repo, snapshot=snapshot)
    sig = live["running_sig"]
    rev_ok = (not status.get("revision")) or status["revision"] == rev
    sig_ok = status.get("running_sig") == sig
    if status.get("text") and rev_ok and sig_ok:
        current = {k: status.get(k) for k in ("text", "model", "t")}
        current.update(controller=live["controller"], running=live["running"], running_sig=sig,
                       headline=_extract_headline(status["text"]))
    else:
        current = {
            "text": live["summary"],
            "t": live["t"] or None,
            "controller": live["controller"],
            "running": live["running"],
            "running_sig": sig,
            "deterministic": True,
        }
    if status.get("error_t", 0) > (current.get("t") or 0):
        current["error"] = status.get("error")
    return current


def generate_briefing(repo: Path, trigger: str = "manual", model_override: str = "",
                      env: dict = None, on_proc=None, is_stopped=None, *, focused=False) -> dict:
    """Serialize app and loop writers without holding any research loop lock."""
    root = Paths(repo).root
    root.mkdir(parents=True, exist_ok=True)
    with (root / "briefing.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"deferred": True}
        try:
            return _write_brief(repo, trigger, model_override, env, on_proc, is_stopped, focused)
        finally:
            briefing_busy_file(repo).unlink(missing_ok=True)


def _write_brief(repo, trigger, model_override, env, on_proc, is_stopped, focused):
    """Run a read-only headless model synthesis and save .herdr-loop/briefing.json."""
    chosen, _, eff_name, _ = resolve_briefing_model(model_override)
    if not chosen or not chosen.get("ok"):
        data = load_json(briefing_file(repo), {}) or {}
        data["advice_error"] = f"Briefing model '{eff_name}' isn't installed or available on PATH."
        save_json(briefing_file(repo), data)
        return data

    p = Paths(repo)
    p.root.mkdir(parents=True, exist_ok=True)
    bf = briefing_file(repo)
    busy_f = briefing_busy_file(repo)
    prev = load_json(bf, {}) or {}

    snapshot = EvidenceSnapshot(p)
    events = snapshot.events
    steps = [e for e in events if e.get("kind") == "step"]
    cps = [e for e in events if e.get("kind") == "checkpoint"]
    latest_cp = f"c{int(cps[-1]['id']):02d}" if cps else None
    rules = load_rules()
    revision = _revision(repo, full=True, snapshot=snapshot)
    status_revision = _revision(repo, snapshot=snapshot)
    background_revision = _revision(repo, full=True, background=True, snapshot=snapshot)
    context, sources = _grounding(repo, snapshot=snapshot)
    from .brief_evidence import checked_text, shortlist
    candidates, anchors, allow_table = shortlist(repo, snapshot=snapshot)
    selected = [a[5:] for a in anchors if a.startswith("#exp-")]
    decision, coverage, _, requests = strategy.decision(p, snapshot=snapshot, selected=selected)
    task = ("# Project Brief (read-only decision update)\nRead the scientific record and finalized reviews. "
            "Never change files or take action. Return only the following two sections in plain language.\n"
            "### Coming next\nName the Planner’s preferred action and why, or identify the open choice. "
            "Distinguish assignments from proposals. Do not put your own recommendation here.\n"
            "### Strategic assessment\nGive your independent assessment as specified below."
            if focused else BRIEFING_PROMPT)
    prompt = (task + "\n" + strategy.ASSESS + strategy.instruction(p, requests, snapshot=snapshot) + context + candidates
              + "\n\n## How to write for the researcher\n\n" + rules.get("writing", ""))
    cmd = _guarded(_cli_command(chosen["kind"], chosen.get("args") or [], prompt, repo), repo)
    save_json(busy_f, {"pid": os.getpid(), "t": time.time(), "model": chosen["name"], "trigger": trigger,
                       "focused": focused})
    text, err = run_readonly(chosen, cmd, repo, env, on_proc, is_stopped, "Briefing")
    if is_stopped and is_stopped():
        return {}
    current = EvidenceSnapshot(repo)
    if (revision != _revision(repo, full=True, snapshot=current)
            or decision != strategy.decision(p, snapshot=current, selected=selected)[0]):
        return {"superseded": True}

    if text:
        real = os.path.realpath(str(repo))
        for base in {str(repo), real}:
            text = text.replace(f"file://{base}/", "")
        text, new_terms = extract_briefing_terms(_strip_preamble(text))
        text = checked_text(text, anchors, allow_table)
        text, assessment, issue = strategy.parse(text, sources, coverage=coverage)
        if assessment:
            if focused and (plan := heading_body(text, "Coming next")):
                assessment["plan"] = plan
            assessment.update(revision=revision, decision=decision, coverage=coverage,
                              t=time.time(), model=chosen["name"])
            assessment["token"] = _digest(assessment)
        if not assessment and issue:
            old = prev.get("assessment") or {}
            if old.get("decision") == decision and old.get("revision") == revision:
                assessment = old
        if focused:
            # A failed retry must not erase the last comparison. Reads always recheck its scope.
            data = dict(prev, assessment=assessment or prev.get("assessment") or {}, advice_error=issue)
            save_json(bf, data)
            return data
        try:
            _check_status(text.split("\n\n", 1)[0], sources)
        except ValueError:
            text = "The latest comparison needs verification.\n\n" + text.partition("\n\n")[2]
        if new_terms:
            try:
                merge_glossary_terms(repo, new_terms, source="brief")
            except OSError:
                pass
        data = {
            "text": text,
            "headline": _extract_headline(text),
            "revision": revision, "evidence_version": _EVIDENCE_VERSION, "status_revision": status_revision,
            "background_revision": background_revision,
            "assessment": assessment, "advice_error": issue,
            "model": chosen["name"],
            "kind": chosen["kind"],
            "t": time.time(),
            "checkpoint": latest_cp,
            "step_count": len(steps),
            "trigger": trigger,
            "error": "",
        }
        save_json(bf, data)
        return data

    if focused:
        data = dict(prev, advice_error=err or "Could not refresh advice.")
        save_json(bf, data)
        return data
    # Preserve an existing good brief if a refresh failed or was stopped
    if prev.get("text") or prev.get("assessment"):
        prev["last_error"] = err
        prev["last_error_t"] = time.time()
        save_json(bf, prev)
        return prev
    data = {
        "text": "",
        "headline": "",
        "model": chosen["name"],
        "kind": chosen["kind"],
        "t": time.time(),
        "checkpoint": latest_cp,
        "step_count": len(steps),
        "trigger": trigger,
        "error": err or "Couldn't generate briefing.",
    }
    save_json(bf, data)
    return data


def _briefing_context(repo: Path) -> dict:
    """Lightweight deterministic big-picture context from OBJECTIVE.md, MILESTONES.md, progress.json, and state.json."""
    p = Paths(repo)
    obj_text = read_text(p.objective)
    question = ""
    if obj_text:
        q = section(obj_text, "Question") or section(obj_text, "The question")
        if not q:
            body = re.sub(r"^\s*#\s+[^\n]*\n+", "", obj_text)
            q = re.split(r"\n\s*\n|\n#", body, maxsplit=1)[0]
        question = " ".join(q.split())
        if len(question) > 380:
            question = summary_sentence(q, limit=380) or "Open the scientific objective in the Research Record."
    ms_list = parse_milestones(read_text(p.milestones)) if p.milestones.exists() else []
    prog = load_json(p.progress, {}) or {}
    st = load_json(p.state, {}) or {}
    if st.get("planning_basis") == "objective":
        ms_list = []
    active = {m["id"] for m in ms_list if m.get("status") == "active"}
    assigned = active.intersection(t.get("milestone") for t in (st.get("teams") or {}).values() if t.get("active"))
    idle = bool(st.get("waiting_checkin") and not assigned)
    shown = set() if idle else assigned or active
    milestones = []
    for m in [x for x in ms_list if x["id"] in shown]:
        crit = m.get("done_when") or []
        checks = (prog.get(m["id"]) or {}).get("checks") or {}
        met = sum(1 for c in crit if (checks.get(c) or {}).get("state") == "met")
        milestones.append({
            "id": m["id"],
            "n": ms_list.index(m) + 1,  # where it falls in the project's plan
            "title": m.get("title", ""),
            "objective": (m.get("objective") or "") if len(m.get("objective") or "") <= 210 else
                         summary_sentence(m["objective"], 210),
            "stands": clip_words(m.get("stands") or "", 180),
            "met": met,
            "total": len(crit),
        })
    return {"question": question, "waiting_checkin": idle, "assigned": sorted(assigned),
            "focus": ("Waiting for your next task." if idle else
                      summary_sentence(section(read_text(p.notebook), "Current assignment"), 300)),
            "milestones": milestones, "total": len(ms_list),
            "done": [m["id"] for m in ms_list if m.get("status") == "done"]}


def validated(repo, feed=None, *, snapshot=None):
    """Single freshness check for the UI, snapshots and reporter. Never return a stale draft."""
    p = Paths(repo)
    saved = load_json(briefing_file(repo), {}) or {}
    snapshot = snapshot or EvidenceSnapshot(p, feed=feed)
    revision = _revision(repo, full=True, snapshot=snapshot)
    freshness = _brief_freshness(saved, snapshot, revision)
    advice = saved.pop("assessment", None) or {}
    issue = saved.pop("advice_error", "")
    feed = snapshot.feed
    selected = (advice.get("coverage") or {}).get("selected", [])
    stamp, current, recent, _ = strategy.decision(p, snapshot=snapshot, selected=selected)
    advice_stale = bool(advice and (advice.get("decision") != stamp or advice.get("revision") != revision))
    previous = None
    if advice_stale:
        if (freshness == "current" and advice.get("revision") == revision
                and strategy.newer_reviews_only(snapshot, advice, current, recent)):
            # Local display only. No action, draft, token, request links or snapshot export.
            previous = {key: advice.get(key) for key in ("text", "model", "t")}
            previous["plan"] = advice.get("plan") or heading_body(saved.get("text", ""), "Coming next")
        advice = {}
    if not advice and not issue:
        issue = saved.get("last_error") or saved.get("error")
    note = None
    if recent and not advice:
        e = recent[-1]
        issues = [item for review in (e.get("objections") or {}).values() for item in review]
        note = {"step": e["step"], "team": e.get("team"), "text": e.get("science_note")
                or (clip_words(" ".join(issues), 300) if issues else "New review evidence may change the next decision.")}
        if previous:
            note["previous"] = previous
    brief = None if freshness == "invalid" else saved
    # A legacy brief may embed a request which has already been resolved.
    if isinstance(brief, dict) and brief.get("text"):
        newer = {e.get("kind") for e in feed if (e.get("t") or 0) >= brief.get("t", 0)}
        if "rollback" in newer and not brief.get("revision"):
            return None, {}, note, True, issue
        if "proposal_decided" in newer or advice_stale:
            # The earlier goals and results still stand. Remove obsolete requests and decision prose.
            text = re.split(r"(?im)^#{1,4} +(?:next steps|coming next|requests|decisions)\b", brief["text"])[0]
            text = "\n".join(line for line in text.splitlines()
                             if not re.search(r"\b(?:approval|approve|awaiting your|pending proposal)\b", line, re.I))
            brief = dict(brief, text=text, headline=_extract_headline(text), status_revision="decision")
    return brief, advice, note, freshness != "current" or advice_stale, issue


def require_current_draft(repo, token):
    """A draft can sit in the composer for hours. Check it again at the point of dispatch."""
    saved = (load_json(briefing_file(repo), {}) or {}).get("assessment") or {}
    if not token or saved.get("token") != token or not saved.get("draft"):
        raise ValueError("The recommendation was replaced. Your edited draft is still here.")
    snapshot = EvidenceSnapshot(repo)
    previous = saved.get("coverage") or {}
    decision, now, _, _ = strategy.decision(snapshot.p, snapshot=snapshot, selected=previous.get("selected", []))
    if (saved.get("decision") != decision or
            saved.get("revision") != _revision(repo, full=True, snapshot=snapshot)):
        changed = [k for k, v in now["inputs"].items() if previous.get("inputs", {}).get(k) != v]
        reason = ", ".join(changed) or "research record"
        raise ValueError(f"The recommendation needs review because of changes to the {reason}. "
                         "Your edited draft is still here.")


def briefing_view(repo: Path, since: float = 0.0, *, snapshot=None) -> dict:
    """Full Project Brief payload for Overview: cached synthesis + live staleness + model info + delta fallback."""
    snapshot = snapshot or EvidenceSnapshot(repo)
    delta = briefing_since(repo, since, snapshot=snapshot)
    p, feed = snapshot.p, snapshot.events
    steps = [e for e in feed if e.get("kind") == "step"]
    cps = [e for e in feed if e.get("kind") == "checkpoint"]
    latest_cp = f"c{int(cps[-1]['id']):02d}" if cps else None

    auto_refresh, configured = read_live_briefing_settings()
    chosen, _, eff_name, models = resolve_briefing_model()
    brief, assessment, note, stale, advice_error = validated(repo, snapshot=snapshot)
    if not isinstance(brief, dict) or not brief.get("text"):
        brief = None
    elif brief.get("text"):  # a brief saved before notes ahead of its lead were dropped
        clean = _strip_preamble(brief["text"])
        if clean != brief["text"].strip():
            brief.update(text=clean, headline=_extract_headline(clean))
    busy = is_briefing_busy(repo)

    steps_since = len(steps)
    cps_since = len(cps)
    if brief and brief.get("t") and brief.get("text"):
        bt = float(brief["t"])
        steps_since = sum(1 for e in steps if (e.get("t") or 0) > bt)
        cps_since = sum(1 for e in cps if (e.get("t") or 0) > bt)

    out = dict(delta)
    if brief and not brief.get("status_revision") and steps and (steps[-1].get("t") or 0) > brief.get("t", 0):
        brief = dict(brief, status_revision="legacy")
    fallback = _reviewed_fallback(repo, snapshot=snapshot) if steps or stale else {}
    out.update({
        "brief": brief,
        "assessment": assessment,
        "advice_error": advice_error,
        "review_note": note,
        "reassessing": bool(busy.get("focused")),
        "dated": bool(stale and brief),
        "reviewed_update": fallback.get("text", ""),
        "reviewed_t": fallback.get("t"),
        "reviewed_ref": fallback.get("ref"),
        "reviewed_step": fallback.get("step"),
        "status": _current_status(repo, brief, fallback, snapshot=snapshot),
        "status_busy": status_busy(repo),
        "busy": bool(busy),
        "busy_model": busy.get("model", "") if busy else "",
        "has_activity": bool(steps or cps),
        "steps_since": steps_since,
        "cps_since": cps_since,
        "total_steps": len(steps),
        "latest_cp": latest_cp,
        "auto_refresh": auto_refresh,
        "model_configured": configured,
        "model_effective": eff_name,
        "model_ok": bool(chosen and chosen.get("ok")),
        "models": [{"name": m["name"], "kind": m["kind"], "ok": m["ok"]} for m in models],
        "context": _briefing_context(repo),
    })
    return out
