"""Checkpoint coordination, planning, record/skill application, rollback, and archive hygiene for Loop."""
from __future__ import annotations

import re
import shutil
import subprocess
import tarfile
import time
from pathlib import Path

from . import config as cfg
from . import guards, history, plan_critic, record_apply, rollback, skills, strategy, team_checkout
from .cleanup import (
    SIZES as CLEANUP_SIZES,
    cited_files,
    code_size,
    directive_lines as cleanup_directive,
    is_cleanup,
    plan_workstreams as cleanup_workstreams,
    suggestion as cleanup_suggestion,
)
from .gitops import dirty, fetch_team_branch, git, git_head, git_ok, is_git, is_worktree
from .herdr import HerdrError, StopLoop
from .prompts import NO_ASK, NoAskBlocked
from .record import directive_changes, directive_fields, parse_milestones, plan_milestone
from .storage import (
    check_volume_free,
    cleanup_retired_teams,
    compress_uncompressed_runs,
    fmt_bytes,
    prune_old_slide_versions,
    storage_scan,
)
from .swarm import parse_swarm_spec, queue_authorized_swarm
from .util import (
    Agent, clip_words, first_line_of, heading_body, jsonl_dicts, load_json, mtime, new_health, parse_plan,
    read_marker, read_text, rel, save_json, section, strip_markers, team_name,
)


def _reviewer_reset_due(ast: dict, boundary: bool) -> bool:
    """Keep the same reviewer through corrections, with a ceiling for long directives."""
    n = cfg.REVIEWER_RESET_TURNS
    age = int(ast.get("turns_since_reset", ast.get("turns", 0)) or 0)
    return bool(n and age >= (n if boundary else 2 * n))


def _under_replan_cap(team: dict) -> bool:
    limit = cfg.MAX_LOCAL_REPLANS_PER_TEAM
    return not limit or team.get("local_replans_since_cp", 0) < limit


def _independent_continuation(body: str) -> bool:
    return [line.strip() for line in body.splitlines()
            if line.strip().startswith("CONTINUATION:")] == ["CONTINUATION: INDEPENDENT"]




class CheckpointsMixin:
    # ── checkpoints (main thread, while every team is parked) ──
    def ask_cleanup(self, spec: dict) -> str:
        """Queue a code cleanup (the File Explorer's dialog, or `run --cleanup` resuming a stopped run), planned at a
        checkpoint now. A paused run resumes for it; with `after: pause`, the checkpoint that ends it pauses the run."""
        if self.st.get("phase") == "done":
            raise ValueError("this run is finished")
        if spec.get("size") == "thorough" and spec.get("others") != "keep" and any(
                self.team(tid).get("swarm") for tid in self.active_teams()):
            raise ValueError("finish the active swarm before requesting a thorough cleanup")
        repause = spec.get("after") == "pause"
        with self.lock:
            if self.st.get("code_cleanup"):
                raise ValueError("a code cleanup is already planned or running")
            was_paused = bool(self.st.get("paused"))
            self.st["code_cleanup"] = {
                "status": "queued", "size": spec.get("size") if spec.get("size") in CLEANUP_SIZES else "light",
                "others": "keep" if spec.get("others") == "keep" else "pause",
                "note": str(spec.get("note") or "").strip()[:2000], "asked": time.time(), "repause": repause}
            if self.st.get("waiting_checkin"):
                repause = True
                self.st["code_cleanup"].update(return_handoff=self.st.pop("waiting_checkin"),
                                               repause=True, others="pause")
            self.st["cleanup_suggest"] = None
            self.st["paused"] = False
            self.queue_refactor()
            self.request_checkpoint("you asked for a code cleanup")
        if was_paused:
            self.recheck.set()
            self.ev("resumed for the code cleanup")
        return ("A checkpoint after the teams' current steps plans the cleanup."
                + (" The run pauses again when the cleanup is done." if repause else ""))

    def cancel_cleanup(self) -> str:
        """Cancel a queued or running code cleanup / parallel refactor so the human can resume research or restart
        with different cleanup options."""
        with self.lock:
            cl = self.st.get("code_cleanup")
            if not cl:
                raise ValueError("no code cleanup or refactor is active")
            if cl.get("status") == "queued" or (cl.get("mode") == "refactor" and cl.get("stage") == "drain"):
                self.st["code_cleanup"] = None
                if cl.get("return_handoff"):
                    self.st.update(paused=True, waiting_checkin=cl["return_handoff"])
                cp = self.st.get("checkpoint")
                if (cp and cp.get("stage", "merge") == "merge" and not cp.get("announced")
                        and cp.get("reason") in ("you asked for a code cleanup", "finish the current step before refactoring")):
                    self.st["checkpoint"] = None
                self.save()
                self.ev("Cancelled the queued code cleanup.")
                return "Cancelled the queued code cleanup. You can start a new one any time."
            if cl.get("mode") == "refactor":
                if cl.get("stage") in ("publish", "complete"):
                    raise ValueError("the refactor is already finishing")
                cl["cancel_requested"] = True
                paused_now = bool(self.st.get("paused") or cl.get("error"))
                self.save()
            else:
                cl["cancelled"] = True
                cl["steps"] = 0
                self.save()
                paused_now = None
        if cl.get("mode") == "refactor":
            if paused_now:
                self.abort_refactor(cl)
                return "Refactor cancelled; your branch is untouched and research sessions are restored."
            self.ev("Cancel requested for refactor; aborting after active turns.")
            return "Cancelling the refactor. Your branch stays untouched and research sessions resume once active turns stop."
        self.request_checkpoint("code cleanup cancelled")
        self.ev("Code cleanup cancelled; ending after the current step.")
        return "Cancelling the code cleanup. Team 1 will wrap up its current step, then a checkpoint will end the cleanup so you can start a new one."

    def _queue_checkpoint(self, reason, **extra):
        """Caller holds the state lock and saves this together with the triggering transition."""
        self.st["deferred_checkpoint"] = None
        cp = self.st.get("checkpoint")
        if cp:
            if reason not in cp["reason"]:
                cp["reason"] += "; " + reason
            cp.update(extra)
        else:
            self.st["checkpoint"] = {"id": len(self.st["checkpoints"]), "reason": reason, "stage": "merge",
                                     "at": time.time(), **extra}
        return self.st["checkpoint"]

    def request_checkpoint(self, reason: str, **extra) -> None:
        with self.lock:
            self._queue_checkpoint(reason, **extra)
            self.save()
        self.ev(f"checkpoint requested: {reason}")

    def run_checkpoint(self) -> None:
        cp = self.st["checkpoint"]
        k = cp["id"]
        cp_t0 = time.time()
        try:
            self._run_checkpoint_stages(cp, k)
        finally:
            if hasattr(self, "record_interval"):
                self.record_interval("checkpoint", cp_t0, time.time(), checkpoint=k)

    def _run_checkpoint_stages(self, cp: dict, k: int) -> None:
        if cp.get("stage") == "merge" and not cp.get("announced"):
            self.ev(f"checkpoint c{k:02d}: {cp['reason']}")
            cp["announced"] = True
        self.queue_refactor()
        cl = self.st.get("code_cleanup") or {}
        refactor = cl.get("mode") == "refactor" and cl.get("stage") != "complete"
        order = ["rollback", "merge", *(["refactor"] if refactor else []), "reviews", "planner", "plan_critique", "finalize_plan", "apply"]
        stage = cp.get("stage", "merge")
        for s in order[order.index(stage):]:
            if self.stop_req.is_set():
                raise StopLoop("stop requested")
            if s == "rollback":
                self.do_rollback(cp)
            elif s == "merge":
                if refactor and not self.refactor_boundary():
                    return
                if k > 0:
                    self.merge_teams(cp)
                if refactor:
                    self.begin_refactor()
                    continue
            elif s == "refactor":
                self.run_refactor()
                return
            elif s == "reviews":
                self.cp_reviews(k)
            elif s == "planner":
                cp["plan_value"] = self.cp_planner(k)
            elif s == "plan_critique":
                plan_critic.critique(self, cp)
            elif s == "finalize_plan":
                if plan_critic.stale(self, cp):
                    return
                plan_critic.finalize(self, cp)
            elif s == "apply":
                self.cp_apply(k)
                return
            with self.lock:
                cp["stage"] = order[order.index(s) + 1]
                cp["stage_started"] = time.time()
                self.save()

    def merge_teams(self, cp: dict) -> None:
        # Guard errors must stop the checkpoint before any branch is merged or its work accepted.
        rules = guards.load(self.repo)
        if rules:
            for tid in self.active_teams():
                t, wd = self.team(tid), self.team_dir(tid)
                guards.check(self.repo, wd, rules, t.get("phase_head") if wd == self.repo else None)
                if wd != self.repo:
                    # A fallback clone may not know the main checkout's latest commits.
                    fetch_team_branch(self.repo, wd, t["branch"])
                    guards.check_branch(self.repo, t["branch"], rules, merging=True)
        notes = []
        if not self.can_parallel():
            cp["merge_notes"] = notes
            return
        for tid in sorted(self.active_teams()):
            if self.team(tid).get("workdir", ".") == "." or not (self.team_dir(tid) / ".git").exists():
                continue
            t, wd = self.team(tid), self.team_dir(tid)
            ws = t.get("workstream") or "?"
            try:
                if not rules:
                    fetch_team_branch(self.repo, wd, t["branch"])
                if git_ok(self.repo, "merge-base", "--is-ancestor", t["branch"], "HEAD"):
                    n = self.sync_clone(tid)
                    if n:
                        notes.append(n)
                    continue
                if dirty(self.repo, untracked=False):
                    notes.append(f"{team_name(tid)}'s work ({ws}) wasn't merged: the main checkout has uncommitted changes")
                    continue
                git(self.repo, "merge", "--no-ff", "--no-edit", "-m",
                    f"loop: merge {team_name(tid)} (workstream {ws})", t["branch"])
                notes.append(f"{team_name(tid)}'s work ({ws}) was merged into the main branch")
                n = self.sync_clone(tid)
                if n:
                    notes.append(n)
            except RuntimeError as e:
                if "untracked working tree files would be overwritten" in str(e):
                    notes.append(f"{team_name(tid)}'s work ({ws}) wasn't merged: it adds files that are already in the main "
                                 "checkout, untracked; move them aside and it merges at the next checkpoint")
                    continue
                subprocess.run(["git", "merge", "--abort"], cwd=self.repo, capture_output=True)
                notes.append(f"{team_name(tid)}'s work ({ws}) conflicts with the main branch; Team 1 will integrate it "
                             "in its next step")
                with self.lock:
                    lead = self.team(cfg.LEAD)
                    if tid not in lead["integrate"]:
                        lead["integrate"].append(tid)
                self.ev(f"merge of {tid} failed: " + " ".join(str(e).split())[:200])
        for n in notes:
            self.ev(n)
        cp["merge_notes"] = notes

    def cp_reviews(self, k: int) -> None:
        teams = [cfg.LEAD] if k == 0 else self.active_teams()
        if self.p.notebook.exists():
            self.p.cp(k).mkdir(parents=True, exist_ok=True)
            if not (self.p.cp(k) / "notebook-before.md").exists():
                shutil.copy2(self.p.notebook, self.p.cp(k) / "notebook-before.md")
        jobs, meta = [], []
        for tid in teams:
            for role in cfg.REVIEW_ROLES:
                a = self.agent_of(tid, role)
                d = self.cp_dir(tid, k)
                jobs.append((self.review_turn, a, d / f"review-{role}.task.md",
                             (lambda f, tid=tid, role=role: self.cp_review_card(tid, role, k, f)),
                             d / f"review-{role}.md", "ASSESSMENT", f"checkpoint c{k:02d} review",
                             "checkpoint", None, k))
                meta.append((tid, role, a, d))
        for (tid, role, a, d), (v, det, skipped) in zip(meta, self.parallel(jobs)):
            if not skipped:
                v, det = self.resolve_human(a, d / f"review-{role}.task.md", d / f"review-{role}.md", "ASSESSMENT", v,
                                            det, "ON_TRACK")
                self.scan_record(a, d / f"review-{role}.md", {"team": tid, "checkpoint": k})
            with self.lock:
                flags = self.team(tid).setdefault("assessment_flags", {})
                if v in ("STUCK", "DRIFTING"):
                    flags[role] = f"c{k:02d} {role}: {v} {det[:180]}".strip()
                else:
                    flags.pop(role, None)
                cp_cur = self.st.get("checkpoint")
                if isinstance(cp_cur, dict):
                    cp_cur.setdefault("assessments", {})[f"{tid}.{role}"] = v
            self.ev(f"c{k:02d}: {tid} {role} -> {v} {det}".rstrip())

    def cp_planner(self, k: int) -> str:
        a = self.agents["planner"]
        if k and not self.st["checkpoint"].get("planner_reset"):
            hard_n = int(cfg.PLANNER_RESET_CHECKPOINTS or 0)
            soft_n = int(cfg.PLANNER_COMPACT_CHECKPOINTS or 0)
            with self.lock:
                past = self.st["agents"]["planner"]
                # Older runs only counted turns. Estimate once, then count full checkpoints only.
                turns = int(past.get("turns_since_reset", past.get("turns", 0)) or 0)
                start = past.setdefault("reset_checkpoint", max(0, k - turns))
                age = k - start
                if hard_n and age >= 2 * hard_n:
                    past.update(fresh=True, compact=False)
                elif soft_n and age > 0 and age % soft_n == 0 and not past.get("fresh"):
                    past["compact"] = True
                self.st["checkpoint"]["planner_reset"] = True
                self.save()
        self.write_status_md()
        started = self.st["checkpoint"].get("stage_started") or time.time()
        card, out = self.p.cp(k) / "planner.task.md", self.p.cp(k) / "planner.md"
        # The planner edits PLAN.md in place. Keep the original even on a resumed planner turn.
        previous = card.parent / "plan-before.md"
        if not previous.exists():
            previous.parent.mkdir(parents=True, exist_ok=True)
            previous.write_text(read_text(self.p.plan))
        cp = self.st["checkpoint"]
        cp["planner_started"] = started
        cp.setdefault("goal_edits", self.goal_edit_ids())
        cp.setdefault("record_revision", strategy.record_revision(self.p))
        cp.setdefault("milestone_ids", sorted(m["id"] for m in self.milestones()))
        if cp.get("handoff") and "previous_plan_time" not in cp:
            cp["previous_plan_time"] = mtime(self.p.plan)
            self.save()
        v, det, bad = self.marker_turn(a, card, lambda f: self.planner_card(k, f), out, "PLAN", "CONTINUE",
                                     f"checkpoint c{k:02d} plan", fail_closed=True)
        if bad:
            self.p.plan.write_text(read_text(previous))
            raise NoAskBlocked("Invalid planner decision after retry. Resume to retry planning.")
        v, det = self.resolve_human(a, card, out, "PLAN", v, det, "CONTINUE")

        def validate_draft():
            cp["draft_edits"] = self.scan_record(a, out, {"checkpoint": k}, hold=False)
            cp["proposal_ready"] = bool(self.check_proposal(a, k, started, publish=False))

        validate_draft()
        cleanup = self.st.get("code_cleanup") or {}
        if cleanup.get("return_handoff") and cleanup.get("status") == "running" and cleanup.get("cp") != k:
            return "CHECK_IN"
        if v == "COMPLETE" and self.record_on():
            # A bounded answer can be negative or inconclusive. Preserve human
            # sign-off for objectives without gates and legacy single tasks.
            ms = self.milestones()
            if (not ms or (len(ms) == 1 and ms[0].get("kind", "").lower() == "open-ended")
                    or any(self.team(tid).get(name) for tid in self.active_teams()
                           for name in ("wait", "wait_result", "wait_review_wake"))):
                v = "CHECK_IN"
        if v == "CHECK_IN":
            if self.st.get("code_cleanup"):
                raise NoAskBlocked("Finish the cleanup before handing back control. Resume to retry planning.")
            if not strip_markers(section(read_text(out), "For the human")).strip():
                self.followup(a, "Write your answer and remaining limits in ## For the human. End with PLAN: CHECK_IN.")
                validate_draft()
                if not strip_markers(section(read_text(out), "For the human")).strip():
                    raise NoAskBlocked("Missing check-in answer. Resume to retry planning.")
            return v
        if v == "COMPLETE":
            open_ms = self.unfinished_milestones(cp["draft_edits"])
            if open_ms:
                desc = ", ".join(f"{m['id']} ({m.get('status') or 'planned'})" for m in open_ms)
                self.ev(f"c{k:02d}: planner returned PLAN: COMPLETE with unfinished milestone(s): {desc}; asking to clarify")
                self.followup(
                    a,
                    f"You ended `{self.R(a, out)}` with `PLAN: COMPLETE`, but these milestones are not done or dropped: "
                    f"{desc}. Either keep working (write plan P{k + 1:03d} to `{self.R(a, self.p.plan)}` and end "
                    f"`{self.R(a, out)}` with `PLAN: CONTINUE`), mark any already-satisfied milestone done in `## Record` "
                    "(once every \"Done when\" criterion is met/moot and supported claims back it). "
                    + ("Keep working within scope if milestones are still open." if self.p.no_ask else
                       "End with `PLAN: NEEDS_HUMAN: <reason>` if the human should decide to end early. Then stop.")
                )
                m = read_marker(out, "PLAN")
                if m:
                    v, det = m
                v, det = self.resolve_human(a, card, out, "PLAN", v, det, "CONTINUE")
                validate_draft()
                open_ms = self.unfinished_milestones(cp["draft_edits"])
                if v == "COMPLETE" and open_ms:
                    desc = ", ".join(f"{m['id']} ({m.get('status') or 'planned'})" for m in open_ms)
                    reply = self.wait_for_human(
                        a,
                        f"the planner wants to end the loop (PLAN: COMPLETE), but these milestones are still open: "
                        f"{desc}. Reply 'complete' to end the loop anyway, or give guidance to continue.",
                        out,
                        "PLAN",
                    )
                    if reply is NO_ASK:
                        self.ev(f"c{k:02d}: No-ask keeps the loop running with open milestones")
                        reply = None
                    if reply is not None and reply.strip().lower() in ("complete", "done", "ok", "yes", "approve"):
                        self.ev(f"c{k:02d}: human approved PLAN: COMPLETE despite open milestone(s): {desc}")
                        return "COMPLETE"
                    if reply:
                        self.followup(
                            a,
                            f"The human says: {reply} Continue working: write plan P{k + 1:03d} to "
                            f"`{self.R(a, self.p.plan)}` and end `{self.R(a, out)}` with `PLAN: CONTINUE`."
                        )
                    m = read_marker(out, "PLAN")
                    if m:
                        v, det = m
                    validate_draft()
                    if v == "COMPLETE" and self.unfinished_milestones(cp["draft_edits"]):
                        v = "CONTINUE"
            if v == "COMPLETE":
                return v

        def plan_problem():
            written = mtime(self.p.plan)
            if written < started - 1 or written == cp.get("previous_plan_time"):
                return f"you didn't write plan P{k + 1:03d} to `{self.R(a, self.p.plan)}`"
            return plan_critic.plan_problem(self, read_text(self.p.plan))

        asked = False
        while True:
            prob = plan_problem()
            if not prob:
                self.check_plan_milestones(a)
                prob = plan_problem()
                if not prob:
                    self.st["checkpoint"]["validated_plan"] = read_text(self.p.plan)
                    return v
            if not asked:
                asked = True
                self.followup(a, f"Problem with your plan: {prob}. Fix `{self.R(a, self.p.plan)}` (format in "
                                 "PROTOCOL.md), then stop.")
                continue
            if k or cp.get("handoff"):
                self.p.plan.write_text(read_text(previous))
                raise NoAskBlocked(f"No usable new plan ({prob}). Resume to retry without running old work.")
            reply = self.wait_for_human(a, f"the planner's plan is unusable: {prob}. Give it guidance, or fix "
                                           f"{rel(self.p.plan, self.repo)} yourself and answer 'done'", self.p.plan, None)
            if reply is NO_ASK:
                raise NoAskBlocked(f"No usable initial plan after correction ({prob}). Resume to retry planning.")
            if reply and reply.strip().lower() not in ("done", "ok", "fixed"):
                self.followup(a, f"The human says: {reply} Now write a valid plan to `{self.R(a, self.p.plan)}`.")
            started = 0.0

    def goal_edit_ids(self):
        return [c.get("eid") for c in self.pending_record()
                if c.get("do") in ("goals_replace", "milestones_replace", "capabilities_replace")]

    def plan_milestones_problem(self, plan=None, *, pending=True):
        # Check the planner's draft against the scope it was given. Team-local
        # replans and dispatch must use only the committed milestone structure.
        ms = self.milestones()
        if pending:
            for change in self.pending_record():
                if change.get("do") == "milestones_replace":
                    ms = parse_milestones(change["text"])
        known = {m["id"] for m in ms}
        cleaning = bool(self.st.get("code_cleanup"))  # the cleanup workstream advances no milestone
        bad = []
        for slug, name, body in parse_plan(read_text(self.p.plan) if plan is None else plan):
            if cleaning and is_cleanup(slug):
                continue
            invalid = plan_milestone(body) not in known if known else re.search(r"(?im)^#+\s*Milestone\b", body)
            if invalid:
                bad.append(name)
        if bad:
            if known:
                return (f"these workstreams don't name one of the milestones ({', '.join(sorted(known))}): "
                        + ", ".join(bad))
            return f"{', '.join(bad)}: omit ### Milestone because this project has no milestones"

    def check_plan_milestones(self, a: Agent) -> None:
        if not self.record_on():
            return
        prob = self.plan_milestones_problem()
        if prob:
            self.followup(a, f"In `{self.R(a, self.p.plan)}`, {prob}. Fix the workstreams, then stop.")
            prob = self.plan_milestones_problem()
            if prob:
                raise NoAskBlocked(f"Invalid milestone assignment ({prob}). Resume to retry planning.")

    def _pending_direction(self, tid, proposal):
        t = self.team(tid)
        if not proposal:
            return "Reconsider this team's assignment before continuing."
        slug, name, body = proposal
        if body is None:
            return ""
        original = read_text(self.p.directives / f"{t.get('directive')}-{tid}.md")
        try:
            changed = directive_changes(original or read_text(self.loop_dir(tid) / "DIRECTIVE.md"), body)
        except ValueError:
            changed = ["legacy instructions"]
        if slug != t["workstream"]:
            changed.insert(0, "workstream")
        if not changed:
            return ""
        objective = " ".join(heading_body(body, "Objective").replace("**", "").split())
        summary = " · ".join(x for x in (plan_milestone(body), objective or name) if x)
        return clip_words("Changed " + ", ".join(changed) + " · " + summary, 400)

    def _prepare_assignments(self, assigned):
        # Save the checkpoint under the same lock as cleanup's final check. Once saved, the
        # checkpoint itself reserves the folders through publication of the new active set.
        with self.lock, team_checkout.checkout_lock(self.repo):
            self.st["checkout_blocks"] = {}
            self.save()
        for tid in list(assigned):
            if tid not in self.st["teams"] or f"{tid}.coder" not in self.st["agents"]:
                self.add_team(tid)
            if not self.is_isolated(tid) or assigned[tid][2] is None:
                continue
            try:
                if not self.team(tid).get("active") and team_checkout.protected(dict(self.st, checkpoint=None), tid):
                    raise RuntimeError("This folder is reserved for unfinished work")
                self.ensure_clone(tid)
            except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
                if self.team(tid).get("active") or tid == cfg.LEAD:
                    raise  # preserve the checkpoint and any live owner for resume
                self.st["checkout_blocks"][tid] = str(exc)
                self.ev(f"{team_name(tid)} could not start. Kept its working copy. {exc}")
                del assigned[tid]

    def cp_apply(self, k: int) -> None:
        cp = self.st["checkpoint"]
        v = cp.get("plan_value", "CONTINUE")
        ws = []
        checking = v == "CHECK_IN"
        if not (self.p.cp(k) / "record-staged.json").exists() and plan_critic.stale(self, cp):
            return
        if v == "CONTINUE" and not cp.get("keep_assignments"):
            plan = read_text(self.p.plan)
            if cp.get("validated_plan", plan) != plan:
                raise RuntimeError("PLAN.md changed after validation. Restore the validated plan before applying it.")
            ws = parse_plan(plan)
            for _, _, body in ws:
                directive_fields(body)  # Validate even on resume directly into apply.
        self.done_now = []
        before_ids = cp.get("milestone_ids", sorted(m["id"] for m in self.milestones()))
        applied = self.apply_record(k)
        # A held edit can change the assignment rules at this barrier.
        after_ids = sorted(m["id"] for m in self.milestones())
        if (self.goal_edit_ids() or (v != "CHECK_IN" and bool(before_ids) != bool(after_ids))
                or (v == "COMPLETE" and before_ids != after_ids)
                or (ws and self.record_on() and self.plan_milestones_problem(plan, pending=False))):
            plan_critic.restart_planning(self, cp)
            return
        memory = skills.prepare(self, self.p.cp(k) / "skills-proposal.json", k)
        tag = None
        commit = None
        if is_git(self.repo) and git_head(self.repo):
            tag = f"hl-{self.st['run_id']}-c{k:02d}"
            try:
                git(self.repo, "tag", "-f", tag)
                commit = git_head(self.repo)
            except RuntimeError as e:
                self.ev(f"couldn't tag the checkpoint: {e}")
                tag = None
        # A cleanup the planner was asked to plan in this checkpoint starts now; one already running ends now.
        now, base = code_size(self.repo, top=8), self.code_base()
        cl = self.st.get("code_cleanup")
        ending = bool(cl and cl.get("status") == "running" and cl.get("cp") != k)
        waiting = {tid: self.team(tid) for tid in self.active_teams()
                   if any(self.team(tid).get(key) for key in ("wait", "wait_result", "wait_review_wake",
                                                            "pending_collection", "collection_issue"))}
        starting = bool(cl and cl.get("status") == "queued" and cl.get("planned_at") == k and v != "COMPLETE"
                        and not cp.get("keep_assignments") and cfg.LEAD not in waiting)
        assigned = {}
        if v == "CONTINUE":
            if starting:
                swarming = {t.get("workstream") for t in self.st["teams"].values() if t.get("active") and t.get("swarm")}
                ws, note = cleanup_workstreams(ws, cl.get("others"), swarming)
                if note:
                    self.ev(f"c{k:02d}: {note}")
            ws = ws[: self.max_teams()]
            if ws:
                assigned[cfg.LEAD] = ws[0]
                by_ws = {t.get("workstream"): tid for tid, t in self.st["teams"].items() if tid != cfg.LEAD}
                rest = []
                for w in ws[1:]:
                    if by_ws.get(w[0]):
                        assigned[by_ws[w[0]]] = w
                    else:
                        rest.append(w)
                for w in rest:
                    tid = next(f"t{i}" for i in range(2, cfg.MAX_TEAMS + 2) if f"t{i}" not in assigned)
                    assigned[tid] = w
            elif self.team(cfg.LEAD).get("workstream"):
                assigned = {tid: (self.team(tid)["workstream"], self.team(tid)["title"], None)
                            for tid in self.active_teams()}
            # Keep a job's original directive through collection and review. Do not give the
            # same workstream to a second team while its first owner still has a live job.
            for tid, t in waiting.items():
                proposed = assigned.get(tid)
                direction = self._pending_direction(tid, proposed)
                if direction:
                    t["replan_after_wait"] = direction
                    self.ev(f"{tid}: keeping the launch directive until the job result is reviewed")
                elif proposed and proposed[2] is not None:
                    # An explicit return to the launch plan cancels an earlier replacement.
                    # A failed plan or a checkpoint that simply kept assignments does not.
                    t.pop("replan_after_wait", None)
                assigned[tid] = (t["workstream"], t["title"], None)
            if any(w[0] == t["workstream"] and owner != tid
                   for tid, t in waiting.items() for owner, w in assigned.items()):
                self.ev("Deferring reassignment of a workstream with an outstanding job")
                assigned = {tid: (self.team(tid)["workstream"], self.team(tid)["title"], None)
                            for tid in self.active_teams()}
                starting = False
                for t in waiting.values():
                    t.setdefault("replan_after_wait", "Reassign work after the job finishes.")
        if waiting and v == "COMPLETE":
            v, checking = "CHECK_IN", True
        if checking:
            # Preserve job ownership, never fall through to "keep current assignments".
            assigned = {tid: (t["workstream"], t["title"], None) for tid, t in waiting.items()}
        self._prepare_assignments(assigned)
        digest = strip_markers(section(read_text(self.p.cp(k) / "planner.md"), "For the human")).strip()
        old_milestones = {self.team(tid).get("milestone") for tid in self.active_teams()}
        label = f"D{k + 1:03d}"
        # Retiring a directive invalidates its launch permission, never its candidate worktrees.
        retired_swarms = []
        with self.lock:
            for tid, t in self.st["teams"].items():
                if tid in assigned and (assigned[tid][2] is None or t.get("directive") == label):
                    continue
                t["pending_swarm"] = None
                sw = t.get("swarm")
                if sw:
                    dest = self.swarm_dir(sw["id"]) / "interrupted.json"
                    save_json(dest, sw)
                    retired_swarms.append((tid, sw))
                    t.update(swarm=None, phase="coder")
                    self.ev(f"{tid}: assignment changed. Kept swarm candidates and state at {dest}")
        summary = {tid: (w[0], first_line_of(w[2] or "", "Objective")) for tid, w in assigned.items()}
        for tid, (slug, name, body) in sorted(assigned.items()):
            t = self.team(tid)
            changed = t.get("workstream") != slug
            was_completed = bool(t.get("directive_completed"))
            assignment_boundary = changed or was_completed
            old_ms = t.get("milestone")
            new_ms = plan_milestone(body) if body is not None else old_ms
            ms_changed = bool(old_ms and new_ms and new_ms != old_ms)
            no_ms_switch = changed and not old_ms and not new_ms
            rot = bool(t.get("rot_flag"))
            if body is not None:
                mode, dkind, body = directive_fields(body)
                others = [f"- `{s}` ({team_name(o)}): {obj or 'see PLAN.md'}" for o, (s, obj) in sorted(summary.items())
                          if o != tid]
                text = (f"# Directive {label} · workstream `{slug}` ({team_name(tid)})\n"
                        f"_From the planner's plan P{k + 1:03d} at checkpoint c{k:02d}. The full plan is in "
                        f"`{cfg.LOOP}/PLAN.md`._\n\n{body}\n")
                if others:
                    text += ("\n## Other workstreams running in parallel\nStay out of their areas unless your directive "
                             "says otherwise.\n" + "\n".join(others) + "\n")
                if starting and tid == cfg.LEAD:
                    text += cleanup_directive(cl, now, base, self.rules.get("cleanup", ""), cited_files(self.repo))
                self.loop_dir(tid).mkdir(parents=True, exist_ok=True)
                (self.loop_dir(tid) / "DIRECTIVE.md").write_text(text)
                (self.p.directives / f"{label}-{tid}.md").write_text(text)
            with self.lock:
                if changed or t.get("prep_streak", 0) >= 4:
                    t.update(prep_streak=0, prep_reason="")
                t.update(active=True, workstream=slug, title=name, steps_since_cp=0, cp_steps=[], cp_modes={}, cp_kinds={},
                         directive_held_back=False, rot_flag=False, directive_completed=False,
                         local_replans_since_cp=0, health=new_health(), error=None)
                if changed and not t.get("wait"):
                    t["wait_review_wake"] = None
                if body is not None:
                    t.update(directive=label, new_directive=True, milestone=new_ms, mode=mode, directive_kind=dkind,
                             directive_registrations={}, origin_registrations={}, dispatch_registrations={},
                             independent_continuation=_independent_continuation(body))
                    queue_authorized_swarm(self, tid, name, body, cp=cp, label=f"checkpoint c{k:02d}")
                    skills.assign(t, memory)
                if ms_changed or no_ms_switch or (cfg.RESET_AT_CHECKPOINT and k > 0):
                    for role in cfg.TEAM_ROLES:
                        ast = self.st["agents"][f"{tid}.{role}"]
                        ast["fresh"] = True
                        ast["compact"] = False
                elif k > 0:
                    coder_ast = self.st["agents"][f"{tid}.coder"]
                    coder_a = self.agent_of(tid, "coder")
                    c_tsr = int(coder_ast.get("turns_since_reset", coder_ast.get("turns", 0)) or 0)
                    c_tsc = int(coder_ast.get("turns_since_compact", c_tsr) or 0)
                    healthy_compact = self._coder_compaction_healthy(coder_a, coder_ast)
                    coder_reset_due = bool(
                        cfg.CODER_RESET_TURNS and (
                            (c_tsr >= cfg.CODER_RESET_TURNS)
                            if (assignment_boundary or not healthy_compact)
                            else (c_tsr >= 2 * cfg.CODER_RESET_TURNS)
                        )
                    )
                    if rot or coder_reset_due:
                        coder_ast["fresh"] = True
                        coder_ast["compact"] = False
                    elif changed or (cfg.CODER_COMPACT_TURNS and c_tsc >= cfg.CODER_COMPACT_TURNS):
                        coder_ast["compact"] = True
                    for role in cfg.REVIEW_ROLES:
                        rast = self.st["agents"][f"{tid}.{role}"]
                        if rot or _reviewer_reset_due(rast, boundary=assignment_boundary):
                            rast["fresh"] = True
                            rast["compact"] = False
        with self.lock:
            self.st["swarm_auth"] = None
            for tid, t in self.st["teams"].items():
                if tid not in assigned and t.get("active"):
                    t["active"] = False
                    self.ev(f"{team_name(tid)} (workstream {t.get('workstream')}) finished")
            cp_entry = {"id": k, "reason": cp["reason"], "plan": v, "tag": tag, "at": time.time(),
                        "teams": {tid: w[0] for tid, w in assigned.items()}}
            if cp.get("plan_critique"):
                cp_entry["plan_critique"] = cp["plan_critique"]
            if commit:
                cp_entry["commit"] = commit
            if memory.get("error") or memory.get("publish_error"):
                cp_entry["skill_error"] = memory.get("error") or memory["publish_error"]
            elif memory:
                self.st["skill_version"] = memory["version"]
            skills.invalidate_catalogs(self.p)
            missed = skills.unmatched(memory, (w[0] for w in assigned.values())) if v == "CONTINUE" else {}
            if memory.get("skipped") or missed:
                cp_entry["skill_skipped"] = {**memory.get("skipped", {}), **missed}
            if cp.get("history_reconciliation"):
                self.st["history_reconciled"] = True
            # Reoffer historical drafts if every proposed change failed validation.
            if (cp.get("history_offered") and not cp_entry.get("skill_error")
                    and (not memory.get("skipped") or memory.get("published"))):
                self.st["history_seen"] = cp["history_offered"]
            cp_entry["skill_version"] = self.st.get("skill_version", "")
            if ending and cl.get("return_handoff"):
                self.st.update(paused=True, waiting_checkin=cl.pop("return_handoff"))
            elif checking or (k == 0 and self.p.kickoff.exists() and digest):
                msg = dict(t=time.time(), who="planner", text=digest, kind="checkin" if checking else "msg",
                           id=f"{self.st['run_id']}:c{k}")
                self.st["convo"] = (self.st["convo"] + [msg])[-60:]
                if checking:
                    self.st.update(paused=True, waiting_checkin=dict(msg, commit=commit))
            self.st["checkpoints"].append(cp_entry)
            self.st["plan_no"] = k + 1
            # The planner has just updated the notebook. Rotate only when the whole
            # research agenda moves on, never for a team rename, split or cleanup.
            new_milestones = {self.team(tid).get("milestone") for tid in assigned}
            planner = self.st["agents"]["planner"]
            n = cfg.PLANNER_RESET_CHECKPOINTS
            if (n and k - planner.get("reset_checkpoint", 0) >= n and not cl
                    and old_milestones and new_milestones and all(old_milestones | new_milestones)
                    and old_milestones.isdisjoint(new_milestones)):
                planner.update(fresh=True, compact=False)
            # A valid planner report clears its own streak. A checkpoint alone doesn't.
            health = self.st.get("planner_health", {})
            self.st["planner_health"] = dict(new_health(), malformed_streak=health.get("malformed_streak", {}))
            self.st["checkpoint"] = None
            self.st["deferred_checkpoint"] = None
            for ot in self.st["teams"].values():
                ot["local_replans_since_cp"] = 0
            if ending:
                if cl.get("repause"):  # asked for while the run was paused or stopped
                    self.st["paused"] = True
                    self.ev(f"c{k:02d}: pausing the run again now that the code cleanup is done, as you asked")
                self.st.setdefault("cleanups", []).append({**cl, "status": "cancelled" if cl.get("cancelled") else "done",
                                                           "cp_end": k, "ended": time.time(),
                                                           "lines_after": now.get("lines"),
                                                           "files_after": now.get("files")})
                self.st["code_cleanup"] = cl = None
                if now:
                    self.st["code_base"] = {"lines": now["lines"], "files": now["files"], "why": "cleanup",
                                            "at": time.time()}
                self.ev(f"c{k:02d}: the code cleanup ended")
            if starting:
                cl.update(status="running", cp=k, team=cfg.LEAD, steps=cfg.CLEANUP_STEPS.get(cl.get("size"), 2),
                          lines_before=now.get("lines"), files_before=now.get("files"), started=time.time())
            elif cl and v == "COMPLETE":
                self.st["code_cleanup"] = cl = None
                self.ev(f"c{k:02d}: the run is complete, so the code cleanup that was asked for won't run")
            if now:
                self.st["code_size"] = {**now, "at": time.time(), "cp": k}
            if not (cl or ending or v == "COMPLETE" or self.st.get("cleanup_suggest")):
                sug = cleanup_suggestion(now, base, self.done_now)
                if sug:
                    self.st["cleanup_suggest"] = sug
                    self.ev(f"c{k:02d}: suggesting a code cleanup ({sug['why']}: {base.get('lines')} -> "
                            f"{sug['lines']} lines)")
            if v == "COMPLETE":
                self.st["phase"] = "done"
            # Still inside the barrier. No team can enter another turn here.
            cp_entry["event_id"] = self.queue_publication({
                           "kind": "checkpoint", "id": k, "reason": cp["reason"], "plan": v, "tag": tag, "commit": commit,
                           "strategy_progress": strategy.progress_key(self.p),
                           "teams": {tid: {"workstream": w[0], "milestone": self.team(tid).get("milestone"),
                                           "mode": self.team(tid).get("mode", "exploration"),
                                           "directive": self.team(tid).get("directive"), "new_directive": w[2] is not None}
                                     for tid, w in sorted(assigned.items())},
                           "merge_notes": cp.get("merge_notes") or [],
                           **({"plan_critique": cp["plan_critique"]} if cp.get("plan_critique") else {}),
                           **({"assessments": cp.get("assessments")} if cp.get("assessments") else {}),
                           "digest": strip_markers(section(read_text(self.p.cp(k) / "planner.md"), "For the human")),
                           "outcomes": load_json(self.p.cp(k) / "record-applied.json", {}).get("outcomes", []),
                           "record": [c.get("line") or c["do"].replace("_", " ") for c in applied]})
            self.fire_event("next_checkpoint")
            if not cp.get("planner_only"):
                self.request_briefing(f"checkpoint c{k:02d}", slides=cfg.SLIDES_AFTER_CHECKPOINT and self.record_on())
            elif cp.get("applied_goals") or cp.get("handoff") or v == "CHECK_IN" or not cp.get("keep_assignments"):
                self.request_advice(f"plan changed c{k:02d}")
            self.save()
        for rtid, rsw in retired_swarms:
            self._close_swarm_agents(rtid, rsw)
        self.flush_steps(recover=True)
        for tid in self.active_teams():
            if self.stop_req.is_set() or self.st.get("paused"):
                break
            try:
                self.ensure_team_agents(tid)
            except (HerdrError, RuntimeError) as e:
                self.alert(f"couldn't start {team_name(tid)}: {e}")
        teams_txt = ", ".join(f"{tid}: {w[0]}" for tid, w in sorted(assigned.items())) or "no teams"
        self.ev(f"c{k:02d} done: planner -> {v}; {teams_txt}" + (f"; tagged {tag}" if tag else ""))
        self.archive_old()
        self.storage_hygiene(k)
        if v == "COMPLETE":
            self.alert(f"The planner marked the scientific objective met (COMPLETE) at checkpoint c{k:02d}.")
            unmerged = [self.team(t)["branch"] for t in self.team(cfg.LEAD).get("integrate") or []]
            if unmerged:
                self.alert("Some parallel work was never merged because of conflicts; it's on branch(es) "
                           + ", ".join(unmerged) + " in your repo. Merge them by hand if you want them.")
        cl = self.st.get("code_cleanup")
        if cl and cl.get("status") == "queued" and not self.st.get("checkpoint"):  # asked for after the planner's task
            self.request_checkpoint("you asked for a code cleanup")

    def code_base(self) -> dict:
        """What the code's size is compared with to suggest a cleanup: its size at the last cleanup (or when the human
        last put one off), else at the start of this run."""
        b = self.st.get("code_base")
        if not b:
            first = next((c for c in self.st["checkpoints"] if c.get("commit")), None)
            size = (code_size(self.repo, first["commit"]) if first else {}) or code_size(self.repo)
            b = {**size, "why": "run", "at": first["at"] if first else time.time()}
            if size:
                self.st["code_base"] = b
        return b

    def rollback_preview(self, k, *, parked=False):
        target = next((c for c in self.st["checkpoints"] if c["id"] == k), {})
        tag = target.get("tag")
        if not tag or not target.get("commit"):
            raise ValueError("No verified tagged checkpoint to restore.")
        history.Timeline(jsonl_dicts(self.p.feed)).target(self.st["run_id"], target)
        if self.st.get("unpublished_steps"):
            raise ValueError("Wait for pending Feed writes before rolling back.")
        if self.st.get("branch") and git(self.repo, "symbolic-ref", "--short", "HEAD") != self.st["branch"]:
            raise ValueError("The current checkout no longer belongs to this run.")
        try:
            sha = git(self.repo, "rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}")
        except RuntimeError as exc:
            raise ValueError("The checkpoint tag is missing.") from exc
        if target.get("commit") and sha != target["commit"]:
            raise ValueError("Checkpoint tag changed. Check the recorded commit.")
        work = {"main": self.repo}
        jobs = []
        for tid, team in self.st["teams"].items():
            wd = self.team_dir(tid)
            if team.get("pending_collection") or team.get("collection_issue"):
                raise ValueError("Finish collecting interrupted results before rolling back.")
            if self.is_isolated(tid) and team.get("active"):
                team_checkout.identity(self.repo, tid, self.st, time.monotonic() + 5)
                work[tid] = wd
            wait = team.get("wait") or team.get("wait_result") or (team.get("wait_review_wake") or {}).get("wait")
            if wait:
                jobs.append(dict(team=tid, directive=team.get("directive"), wait=wait))
            if team.get("swarm"):
                raise ValueError("Finish the active swarm before rolling back.")
        for name, wd in work.items():
            if (parked or self.all_parked()) and git(wd, "status", "--porcelain", "--", ".", f":(exclude){cfg.LOOP}"):
                raise ValueError(f"{name} has uncommitted changes. Save them before rolling back.")
        decisions = [d for d in jsonl_dicts(self.p.decisions) if d.get("t", 0) > target.get("at", 0)]
        decisions.extend(e for e in record_apply.pending(self.p) if e.get("by") == "human")
        return sha, work, jobs, decisions

    def do_rollback(self, cp: dict) -> None:
        k = cp["rollback_to"]
        try:
            sha, work, jobs, decisions = self.rollback_preview(k, parked=True)
        except (ValueError, RuntimeError) as exc:
            raise NoAskBlocked(f"Rollback did not run. {exc}") from exc
        target = next(c for c in self.st["checkpoints"] if c["id"] == k)
        if cp.get("rollback_sha", sha) != sha or cp.get("rollback_event", target.get("event_id")) != target.get("event_id"):
            raise NoAskBlocked("The checkpoint changed after the rollback preview.")
        recovery = self.p.cp(cp.get("id", len(self.st["checkpoints"]))) / "displaced.json"
        current = {key: git(wd, "rev-parse", "HEAD") for key, wd in work.items()}
        if cp.get("rollback_attempt"):
            saved = load_json(recovery, {})
            if (saved.get("tag") != cp["rollback_attempt"] or saved.get("target") != sha
                    or set(saved.get("heads", {})) != set(work)
                    or any(h not in (sha, saved["heads"][key]) for key, h in current.items())):
                raise NoAskBlocked("The interrupted rollback no longer matches the saved recovery information.")
            decisions, jobs = saved["decisions"], saved["jobs"]
        else:
            stamp = f"hl-{self.st['run_id']}-abandoned-{time.time_ns()}"
            for key, wd in work.items():
                name = stamp if key == "main" else f"{stamp}-{key}"
                if wd == self.repo or is_worktree(wd):
                    git(self.repo, "tag", name, current[key])
                else:
                    git(self.repo, "fetch", "--quiet", str(wd), f"HEAD:refs/tags/{name}")
                    git(wd, "fetch", "--quiet", str(self.repo), sha)
            saved = dict(decisions=decisions, jobs=jobs, heads=current, target=sha, tag=stamp,
                         held=record_apply.pending(self.p), retained=rollback.retain(self, target))
            recovery.parent.mkdir(parents=True, exist_ok=True)
            save_json(recovery, saved)
            cp["rollback_attempt"] = stamp
            self.save()
        stamp = saved["tag"]
        for key, head in saved["heads"].items():
            name = stamp if key == "main" else f"{stamp}-{key}"
            if git(self.repo, "rev-parse", "--verify", f"refs/tags/{name}") != head:
                raise NoAskBlocked("An abandoned-work recovery tag changed. No further files were moved.")
        if self.rollback_preview(k, parked=True)[0] != sha:
            raise NoAskBlocked("Rollback target changed before restoring files.")
        moved = []
        try:
            for key, wd in reversed(list(work.items())):
                if git_head(wd) != current[key]:
                    raise RuntimeError("A checkout changed while preparing rollback")
                if current[key] != sha:
                    git(wd, "reset", "--keep", sha)
                    moved.append(key)
        except RuntimeError:
            for key in reversed(moved):
                git(work[key], "reset", "--keep", current[key])
            raise
        with self.lock:
            timeline = history.Timeline(jsonl_dicts(self.p.feed))
            cutoff = timeline.target(self.st["run_id"], target)
            held = record_apply.pending(self.p)
            save_json(self.p.pending, {"events": [e for e in held if e not in saved["held"]]})
            self.st.setdefault("detached_jobs", []).extend(jobs)
            for prop in self.st.get("proposals", []):
                if prop.get("status") == "pending":
                    prop["status"] = "displaced"
            self.st["swarm_auth"] = None
            for a in self.st["agents"].values():
                a["fresh"] = True
                a["compact"] = False
                a["compact_status"] = None
                a["compact_cooldown"] = 0
                a.pop("compact_explicit", None)
            self.st["deferred_checkpoint"] = None
            skills.invalidate_catalogs(self.p)
            self.st["skill_version"] = next((c.get("skill_version", "") for c in self.st["checkpoints"]
                                              if c["id"] == k), "")
            latest = {e["team"]: e["step"] for n, e in timeline.current if n <= cutoff and e.get("kind") == "step"
                      and e.get("run") == self.st["run_id"] and e.get("team") and e.get("step")}
            for tid, t in self.st["teams"].items():
                t.pop("skill_selection", None)
                for key in ("step_mode", "step_directive_kind", "build_last_step", "build_last_directive",
                            "build_steps_in_directive", "build_directive_streak", "build_rechecks", "build_pending",
                            "step_directive", "launch_step", "assignment", "replan_after_wait", "step_results",
                            "directive_registrations", "origin_registrations", "dispatch_registrations",
                            "result_batch", "results_prefix",
                            "science_unresolved_directive", "science_unresolved_step"):
                    t.pop(key, None)
                t.update(assessment_flags={}, pending_swarm=None, swarm=None, phase="coder", mode="exploration", directive_kind="", wait=None, wait_result=None, wait_review_wake=None,
                         prep_streak=0, prep_reason="", review_wake_step=False, phase_head=None,
                         cp_steps=[], cp_modes={}, cp_kinds={}, integrate=[], local_replans_since_cp=0,
                         handoff_floor=max(int(t.get("handoff_floor") or 0), int(t.get("last_step") or 0)))
                t["last_step"] = latest.get(tid)
            self.queue_publication({"kind": "rollback", "to": k, "to_event": target.get("event_id"),
                           "retained": saved["retained"], "kept_under": stamp, "jobs": len(jobs),
                           "displaced": len(decisions), "recovery": rel(recovery, self.repo)})
            cp.update(stage="merge", stage_started=time.time())
            self.save()
        self.flush_steps(recover=True)
        self.alert(f"rolled back to c{k:02d}; the abandoned work is kept under tags {stamp}*. Re-planning.", False)

    def archive_old(self) -> None:
        def pack(items: list, dest: Path, base: Path) -> None:
            if dest.exists():
                suffix = "--" if "--" in dest.name else ".tar.gz"
                dest = dest.with_name(dest.name.replace(suffix, f"-{time.time_ns()}{suffix}", 1))
            dest.parent.mkdir(parents=True, exist_ok=True)
            with tarfile.open(dest, "w:gz") as tf:
                for it in items:
                    tf.add(it, arcname=rel(it, base))
            with tarfile.open(dest) as tf:
                if not tf.getmembers():
                    return
            for it in items:
                shutil.rmtree(it) if it.is_dir() else it.unlink()
            self.ev(f"archived {len(items)} item(s) into {rel(dest, self.repo)}")

        keep = max(cfg.KEEP_STEPS_LIVE, 2 * self.N)
        protected = set()
        for team in self.st["teams"].values():
            wake = (team.get("wait_review_wake") or {}).get("wait")
            for owner in (team, team.get("wait"), team.get("wait_result"), wake):
                if owner:
                    protected.add(owner.get("step"))
            if team.get("step"):
                protected.add(team.get("launch_step"))
        cutoff = time.time() - cfg.ARCHIVE_INBOX_AFTER_DAYS * 86400
        for ld in dict.fromkeys([self.p.root, *(self.loop_dir(tid) for tid in self.active_teams())]):
            if ld.is_symlink() or any((ld / name).is_symlink() for name in ("steps", "archive", "inbox")):
                continue
            try:
                steps = sorted(int(x.name) for x in (ld / "steps").iterdir()
                               if not x.is_symlink() and x.is_dir() and re.fullmatch(r"[0-9]{4,12}", x.name)
                               and x.name == f"{int(x.name):04d}") if (ld / "steps").exists() else []
                old = [n for n in steps[:-keep] if n not in protected]
                if old:
                    pack([ld / "steps" / f"{n:04d}" for n in old], ld / "archive" / f"steps-{old[0]:04d}-{old[-1]:04d}.tar.gz", ld)
                folder = ld / "checkpoints"
                if folder.is_dir() and not folder.is_symlink():
                    cps = sorted((x for x in folder.iterdir() if re.fullmatch(r"c[0-9]{1,12}", x.name)
                                  and not x.is_symlink() and x.is_dir()), key=lambda x: int(x.name[1:]))
                    current = (self.st.get("checkpoint") or {}).get("id")
                    last = (self.st.get("checkpoints") or [{}])[-1].get("id")
                    oldc = [x for x in cps[:-max(1, cfg.KEEP_CHECKPOINTS_LIVE)] if int(x.name[1:]) not in (current, last)]
                    if oldc:
                        run = self.st["run_id"]
                        if not re.fullmatch(r"[\w.-]+", run):
                            raise OSError("invalid run ID")
                        stem = f"checkpoints-{oldc[0].name}-{oldc[-1].name}--{run}.tar.gz"
                        pack(oldc, ld / "archive" / stem, ld)
                inbox = ld / "inbox"
                olda = [f for f in inbox.iterdir() if not f.is_symlink() and mtime(f) < cutoff] if inbox.exists() else []
                if olda:
                    pack(olda, ld / "archive" / f"inbox-{time.strftime('%Y%m%d')}.tar.gz", ld)
            except OSError as e:
                self.ev(f"archiving skipped for {ld}: {e}")

    def check_disk_guard(self) -> bool:
        """Auto-pause the loop if volume free space drops below cfg.DISK_PAUSE_FREE_GB. Returns True if paused."""
        if self.st.get("paused") or not getattr(cfg, "DISK_PAUSE_FREE_GB", 0):
            return False
        vol = check_volume_free(self.repo)
        if not vol.get("critical"):
            return False
        with self.lock:
            if self.st.get("paused"):
                return True
            self.st["paused"] = True
            self.save()
        self.alert(f"Auto-paused: free disk space dropped to {vol['free_gb']:.1f} GB "
                   f"(below {cfg.DISK_PAUSE_FREE_GB} GB limit). Free up space or open Storage before resuming.")
        return True

    def storage_hygiene(self, k: int) -> None:
        """Clean merged retired worktrees, trim old slide versions, compress archived runs, and record disk usage."""
        try:
            active = set(self.active_teams())
            lead = self.st["teams"].get(cfg.LEAD) or {}
            res = cleanup_retired_teams(
                self.repo, active_teams=active, main_branch=self.st.get("branch"),
                pending_integrate=set(lead.get("integrate") or []),
            )
            if res.get("removed"):
                self.ev(f"cleaned retired checkout(s): {', '.join(res['removed'])} ({fmt_bytes(res['freed_bytes'])} freed)")
            for sk in res.get("skipped") or []:
                if sk.get("bytes", 0) >= 50 * 1024 * 1024:
                    self.ev(f"kept retired checkout {sk['team']} ({fmt_bytes(sk['bytes'])}: {sk.get('reason')})")
            sv = prune_old_slide_versions(self.repo)
            if sv.get("removed"):
                self.ev(f"archived {sv['removed']} older slide version(s) ({fmt_bytes(sv['freed_bytes'])} saved)")
            cr = compress_uncompressed_runs(self.repo)
            if cr.get("compressed"):
                self.ev(f"compressed archived run(s): {', '.join(cr['compressed'])} ({fmt_bytes(cr['freed_bytes'])} saved)")
            scan = storage_scan(self.repo, force=True, active_teams=active, checkpoint=k, record_history=True)
            for al in scan.get("alerts") or []:
                if al["code"] == "low_disk_critical":
                    self.check_disk_guard()
                elif al["code"] in ("disk_spike", "over_budget"):
                    self.ev(f">>> Storage: {al['title']} — {al['detail']}")
        except Exception as e:
            self.ev(f"storage check skipped: {e}")

