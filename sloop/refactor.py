"""Thorough cleanups run inside a checkpoint. Keep the research sessions parked until promotion.

All participants work on disposable branches. Only a fast-forward to the tested and reviewed
commit can publish the combined result. The checkpoint phase, wave and task reports survive Stop.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import time
from pathlib import PurePosixPath

from . import config as cfg
from .cleanup import cited_files, code_size
from .gitops import git, git_ok, link_shared
from .herdr import HerdrError, StopLoop, herdr
from .prompts import NO_ASK_GUIDANCE
from .util import Paths, new_health, parse_wait_for, read_text, rel, strip_markers, tail_file, team_name

TITLES = {"planner": "Lead architect", "coder": "Refactoring engineer",
          "bugs": "Correctness reviewer", "science": "Architecture reviewer"}


class RefactorCancelled(Exception):
    """Raised when the human cancels an active parallel refactor."""


def refactor_agent_name(prefix, token, aid):
    """Build a unique herdr-valid agent name (^[a-z][a-z0-9_-]{0,31}$)."""
    suffix = re.sub(r"[^a-z0-9_-]+", "-", str(aid or "agent").lower().replace(".", "-")).strip("-_")[:10] or "agent"
    m = re.match(r"^(rf\d+)", str(token or "").lower())
    rf_part = (m.group(1) if m else "rf")[:6]
    digest = hashlib.sha1(f"{prefix}:{token}".encode("utf-8")).hexdigest()[:4]
    short_tok = f"{rf_part}{digest}"
    clean_pfx = re.sub(r"[^a-z0-9_-]+", "-", str(prefix or "").lower()).strip("-_")
    if not clean_pfx or not ("a" <= clean_pfx[0] <= "z"):
        clean_pfx = "p" + clean_pfx
    budget = 32 - len(short_tok) - len(suffix) - 2
    pfx = clean_pfx[:max(1, budget)].rstrip("-_") or "p"
    return f"{pfx}-{short_tok}-{suffix}"[:32]


def _require(ok, why):
    if not ok:
        raise ValueError(why)


def _overlap(left, right):
    return left == right or left.startswith(right + "/") or right.startswith(left + "/")


def parse_waves(report, teams, limit, protected):
    """A path can change owners between waves, never within one. Literal Git paths only."""
    m = re.search(r"^```json\s*\n(.*?)^```\s*$", report, re.M | re.S)
    _require(m, "missing JSON plan")
    plan = json.loads(m.group(1))
    _require(isinstance(plan, dict) and isinstance(plan.get("waves"), list), "expected a waves list")
    waves = plan["waves"]
    _require(len(waves) <= limit, "too many waves")
    for wave in waves:
        _require(isinstance(wave, dict) and wave and set(wave) <= set(teams), "invalid team assignment")
        owners = {}
        for tid, job in wave.items():
            _require(isinstance(job, dict) and isinstance(job.get("task"), str) and job["task"].strip()
                     and isinstance(job.get("paths"), list) and job["paths"], f"{team_name(tid)} needs a task and paths")
            for path in job["paths"]:
                _require(isinstance(path, str) and path.strip() and path != "." and not path.startswith("/")
                         and str(PurePosixPath(path)) == path and ".." not in PurePosixPath(path).parts
                         and not re.search(r"[\\*?\[\]\x00-\x1f]", path), f"invalid path {path!r}")
                _require(not any(_overlap(path.casefold(), p.casefold()) for p in protected),
                         f"{path} overlaps a protected path")
                for other, owner in owners.items():
                    _require(owner == tid or not _overlap(path.casefold(), other.casefold()),
                             f"{path} overlaps {owner}'s {other}")
                owners[path] = tid
    return waves


def checked_head(wd, branch):
    _require((wd / ".git").exists() and git(wd, "branch", "--show-current") == branch,
             f"check the branch in {wd}, expected {branch}")
    _require(not git(wd, "status", "--porcelain", "--untracked-files=normal")
             and not git_ok(wd, "rev-parse", "--verify", "MERGE_HEAD"), f"preserve and resolve pending edits in {wd}")
    return git(wd, "rev-parse", "HEAD")


def check_scope(wd, base, head, paths):
    _require(git_ok(wd, "merge-base", "--is-ancestor", base, head), "branch lost its starting commit")
    changes = subprocess.check_output(["git", "diff", "--name-only", "-z", "--no-renames", base, head], cwd=wd)
    for name in changes.decode("utf-8").split("\0"):
        if name:
            _require(any(name == p or name.startswith(p + "/") for p in paths),
                     f"{name} changed outside the assignment in {wd}")


def _link_report(repo, directory):
    """Use only the sibling report for this job and only summarize a recognized check."""
    source = repo / directory / "links.log"
    try:
        if source.resolve() != source or repo.resolve() not in source.parents or not source.is_file():
            return None
        summary = re.search(r"^\d+ files?, \d+ links?: (\d+) broken\b", tail_file(source), re.M)
        if summary and int(summary[1]):
            return {"broken": int(summary[1]), "path": rel(source, repo)}
    except (OSError, RuntimeError, ValueError):
        pass
    return None


# What makes a test log worth opening: a failure, an error or a traceback, not only its progress lines.
LOG_NEWS = re.compile(r"^(?:FAILED|ERROR)\b|Traceback \(most recent call last\)|^E\s|\b\d+ (?:failed|errors?)\b", re.M)
PROGRESS_LINE = re.compile(r"^(?:\S+\s+)?([.sxXFE]+)\s+\[\s*\d+%\]\s*$", re.M)   # pytest's dots; F and E are failures


def test_progress(repo, log):
    """Report failed checks and the active suite. A percentage never signals job completion."""
    text = log.get("tail") or ""
    path = PurePosixPath(log.get("path") or "")
    failures = re.findall(r"^([\w.-]+) exit (-?[1-9]\d*)\s*$", text, re.M)
    info = {"failures": [f"{name} (exit {code})" for name, code in failures]} if failures else {}
    if any(name == "links" for name, _ in failures):
        report = _link_report(repo, path.parent)
        if report:
            info["link_report"] = report
    # A check runner can log the invocation in progress.log while pytest writes under --record.
    runs = re.findall(r"""^([\w.-]+)\s+\[.*?['"]--record['"],\s*['"]([^'"\n]+)['"]""", text, re.M)
    if runs:
        name, folder = runs[-1]
        if re.search(rf"^{re.escape(name)} exit -?\d+\s*$", text, re.M):
            return info
        # Resolve only a direct child of the declared log's directory, never a path supplied by log text.
        child = PurePosixPath(folder).name
        if child in ("", ".", ".."):
            return info
        source = repo / path.parent / child / "pytest.log"
        try:
            if (not source.is_file() or source.resolve() != source or repo.resolve() not in source.parents
                    or (source.parent / "outcome.json").exists()):
                return info
            text = tail_file(source)
            whole = source.read_text(errors="replace") if source.stat().st_size <= 2_000_000 else text
            info.update(suite=name, path=rel(source, repo), age_sec=max(0, int(time.time() - source.stat().st_mtime)))
        except (OSError, RuntimeError):
            return info
    elif path.name == "pytest.log" or re.search(r"^[.FsxXE]{3,}\s+\[\s*\d+%\]", text, re.M):
        info.update(suite="pytest", path=str(path), age_sec=log.get("age_sec"))
        whole = text
    else:
        return info
    marks = re.findall(r"\[\s*(100|\d{1,2})%\]\s*$", text, re.M)
    if marks:
        info["percent"] = int(marks[-1])
    failed = sum(len(re.findall(r"[FE]", dots)) for dots in PROGRESS_LINE.findall(whole))
    if failed:
        info["failed_so_far"] = failed
    info["log_useful"] = bool(failed or LOG_NEWS.search(text))
    return info


BASELINE_ERROR = "baseline tests are unverified. Check the lead inspection report before retrying"


def baseline_budget_guidance(max_min=None, no_ask=False):
    """Prompt guidance keeping pre-refactor baselines focused on fast behavioral equivalence checks."""
    budget = cfg.CLEANUP_BASELINE_MAX_MIN if max_min is None else max_min
    budget = max(0, int(budget or 0))
    base = (
        " Establish a bounded behavioral verification baseline before any edits: run fast unit/integration tests, "
        "import/CLI entry-point checks, and small deterministic golden checks (parallelizing workers where safe, "
        "e.g. pytest -n auto if installed). Honor any baseline command specified in .herdr-loop/NOTES.md or the "
        "human's request. Do not blindly run multi-hour full-model training, heavy GPU/experiment sweeps, or slow "
        "integration suites unless explicitly requested."
    )
    if budget:
        base += (
            f" Target at most ~{budget} minutes total for the baseline suite; exclude heavier suites and list them "
            f"with reasons, or if a suite expected to exceed ~{budget} minutes is essential and not already "
            "authorized, " + ("defer it and explain the resulting limits on verification." if no_ask else
                              "ask via NEEDS_HUMAN with fast vs. full options and rough runtimes before launching it.")
        )
    base += (
        " Record exact commands, counts, excluded heavy suites (and why), and log paths so post-refactor "
        "validation re-runs the exact same suite. Add a separate line TESTS: PASS <full Git HEAD> if all baseline "
        "checks pass. If the suite ran substantially and established a reliable regression baseline with only "
        "documented pre-existing failures (e.g. stale assertions, sandbox-blocked tests, or pre-existing link "
        "errors), list every pre-existing failure clearly and emit TESTS: BASELINE_WITH_FAILURES <full Git HEAD> "
        "so refactoring can proceed while validation enforces zero new failures. Omit the TESTS: line completely "
        "if the test environment is broken, collection crashed, or too little ran to establish a usable baseline. "
        "Replace the placeholder with the actual commit hash."
    )
    return base


def enrich_refactor_progress(repo, state):
    """Load display details in the app, including for loops already running before an upgrade."""
    cl = (state.get("cleanup") or {}).get("now") or {}
    if cl.get("mode") != "refactor":
        return
    for team in state.get("teams", []):
        if team.get("wait") and team.get("wait_log"):
            team["test_progress"] = test_progress(repo, team["wait_log"])
    if (cl.get("error") != BASELINE_ERROR and not cl.get("baseline_accepted")) or not state.get("checkpoint"):
        return
    # On BASELINE_ERROR, baseline_retry was already incremented; on accepted baselines it may or may not have been.
    raw = int(cl.get("baseline_retry") or 0)
    attempts = [max(0, raw - 1)] if cl.get("error") == BASELINE_ERROR else list(dict.fromkeys([raw, max(0, raw - 1)]))
    folder = Paths(repo).cp(state["checkpoint"]["id"]) / "refactor"
    for attempt in attempts:
        name = f"inspect-{cfg.LEAD}" + (f"-retry{attempt}" if attempt else "")
        for suffix in ("-result.md", ".md"):
            report = folder / (name + suffix)
            if report.is_file() and report.resolve() == report:
                cl["baseline_report"] = rel(report, repo)
                return


class RefactorMixin:
    def cleanup_view(self):
        cl = self.st.get("code_cleanup")
        hide = ("inspections", "pending_inspections", "plan", "feedback", "protected")
        return {k: v for k, v in cl.items() if k not in hide} if cl else None

    def wants_refactor(self):
        cl = self.st.get("code_cleanup") or {}
        return cl.get("size") == "thorough" and cl.get("others") == "pause" and self.can_parallel()

    def queue_refactor(self):
        """Adopt a pre-upgrade cleanup on normal resume. Drain assigned steps via the usual team loop.
        Never rewind an ending checkpoint or reinterpret an already issued planner task."""
        cl = self.st.get("code_cleanup") or {}
        cp = self.st.get("checkpoint") or {}
        if (cl.get("mode") or not self.wants_refactor() or cp.get("stage", "merge") != "merge"
                or cp.get("rollback_to") is not None or cl.get("planned_at") == cp.get("id", -1)):
            return
        with self.lock:
            cl.update(mode="refactor", stage="drain", upgrading=cl.get("status") == "running")
            self.request_checkpoint("finish the current step before refactoring")

    def refactor_boundary(self):
        """The normal checkpoint parks waits. Here a background job must finish before we take a baseline."""
        cl = self.st["code_cleanup"]
        for tid in self.active_teams():
            t = self.team(tid)
            _require(not t.get("swarm"), f"{team_name(tid)} still has a swarm in progress")
            w = t.get("wait") or t.get("wait_result")
            if w and w.get("result") != "finished":
                _require(w["kind"] == "file" or cfg.ALLOW_WAIT_COMMANDS, "command waits are disabled")
                if not self.wait_met(w, tid):
                    _require(time.time() < w["since"] + cfg.WAIT_MAX_HOURS * 3600,
                             f"{team_name(tid)}'s job hasn't signaled completion. Check {w['target']} before resuming")
                    time.sleep(1)
                    return False
            if cl.get("upgrading") and tid == cfg.LEAD:
                step = t.get("last_step")
                if step:
                    cl["prior_step"] = step
                if w:
                    cl["prior_job"] = w
                    self.set_team_phase(tid, "coder", wait=None, wait_result=None)
        # Stop now can leave a live process even after its report appeared.
        for a in list(self.agents.values()):
            if a.role in TITLES and (not a.team or a.team in self.active_teams()) and self.agent_alive(a):
                self.settle(a)
                self.wait_hold(a)
        checked_head(self.repo, self.st["branch"])
        return True

    def previous_cleanup(self, cl):
        """Freeze the old assignment before reserving fresh sessions, including work beyond the latest step."""
        t = self.team(cfg.LEAD)
        ld = self.loop_dir(cfg.LEAD)
        directive = read_text(ld / "DIRECTIVE.md").split("## How to do this cleanup")[0]
        lines = ["# Existing cleanup", "Preserve this scope, dependencies, restrictions and outstanding work. "
                 "Use the new task cards for roles and reporting. Verify prior work before doing anything again.",
                 directive]
        for step in t.get("cp_steps") or ([cl["prior_step"]] if cl.get("prior_step") else []):
            lines.append(f"## Step {step}")
            for name in ("coder.md", "review-bugs.md", "review-science.md"):
                path = self.step_dir(cfg.LEAD, step) / name
                if path.is_file():
                    lines.extend([str(path), read_text(path)])
        if cl.get("prior_job"):
            lines.append(f"Job completion signal received in {self.team_dir(cfg.LEAD)}: {cl['prior_job']}. "
                         "Inspect its exit status, receipts and logs. Reuse a full passing baseline on the same commit.")
        folder = self.refactor_dir()
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "handoff.md").write_text("\n\n".join(lines))

    def begin_refactor(self):
        cl = self.st["code_cleanup"]
        cp = self.st["checkpoint"]
        base = checked_head(self.repo, self.st["branch"])
        for tid in self.active_teams():
            t = self.team(tid)
            _require(not t.get("integrate"), "resolve pending team merges before refactoring")
            if self.is_isolated(tid):
                head = checked_head(self.team_dir(tid), t["branch"])
                _require(git_ok(self.repo, "merge-base", "--is-ancestor", head, base),
                         f"{team_name(tid)} still has unmerged commits")
        _require(bool(self.rules.get("cleanup")), "restore rules/cleanup.md and resume")
        if cl.get("upgrading"):
            self.previous_cleanup(cl)
        now = code_size(self.repo)
        protected = [".git", cfg.LOOP, cfg.RECORD_DIR, *cited_files(self.repo)]
        count = max(1, self.max_teams())
        token = f"rf{cp['id']}-{self.st['run_id']}"
        teams, agents = {}, {}
        for i in range(1, count + 1):
            tid = f"t{i}"
            team = self.new_team_state(tid)
            team.update(active=True, workstream="refactor", workdir=f"{cfg.LOOP}/refactors/{token}/{tid}",
                        branch=f"loop/{token}-{tid}")
            teams[tid] = team
            for role in (("planner",) if i == 1 else ()) + tuple(cfg.TEAM_ROLES):
                aid = "planner" if role == "planner" else f"{tid}.{role}"
                agents[aid] = dict(name=refactor_agent_name(self.st["prefix"], token, aid),
                                   role=role, team=None if role == "planner" else tid, workdir=team["workdir"],
                                   kind=self.role_spec(role)["kind"], fresh=True, turns=0, pane=None)
        with self.lock:
            self.st["research_sessions"] = {k: self.st[k] for k in ("teams", "agents", "planner_health")}
            self.st.update(teams=teams, agents=agents, planner_health=new_health())
            cl.setdefault("started", time.time())
            cl.setdefault("lines_before", now.get("lines"))
            cl.setdefault("files_before", now.get("files"))
            cl.update(status="running", stage="inspect", base=base, tip=base, token=token,
                      teams=list(teams), wave=0, attempt=1, limit=max(1, cfg.CLEANUP_STEPS.get("thorough", 4)),
                      protected=protected)
            cp["stage"] = "refactor"
            self.swap_sessions()
            self.save()
        self.ev("Refactoring in isolated worktrees. Research sessions are parked.")

    def swap_sessions(self):
        # Keep the independent slide worker alive across both transitions.
        reporter = self.agents.get("reporter")
        if reporter and self.st.get("research_sessions"):
            self.st["agents"]["reporter"] = self.st["research_sessions"]["agents"]["reporter"]
        self.agents = {"reporter": reporter} if reporter else {}
        self.rebuild_agents()

    def prepare_refactor_agents(self):
        cl = self.st["code_cleanup"]
        # Heal any unstarted refactor agent names created before the 32-char herdr name limit fix.
        fixed_names = False
        with self.lock:
            for aid, ast in self.st.get("agents", {}).items():
                if ast.get("role") in TITLES and not ast.get("pane") and len(str(ast.get("name") or "")) > 32:
                    ast["name"] = refactor_agent_name(self.st["prefix"], cl.get("token", ""), aid)
                    if aid in self.agents:
                        self.agents[aid].name = ast["name"]
                    fixed_names = True
            if fixed_names:
                self.save()
        for tid in cl["teams"]:
            wd, branch = self.team_dir(tid), self.team(tid)["branch"]
            if not (wd / ".git").exists():
                _require(cl["stage"] == "inspect" and not wd.exists(), f"missing refactor checkout {wd}")
                git(self.repo, "worktree", "add", "--quiet", "-b", branch, str(wd), cl["base"])
                link_shared(self.repo, wd)
            _require(git(wd, "branch", "--show-current") == branch, f"unexpected branch in {wd}")
            self.mirror_shared(tid)
            if cl.get("upgrading"):
                folder = wd / cfg.LOOP / "refactor"
                folder.mkdir(exist_ok=True)
                shutil.copy2(self.refactor_dir() / "handoff.md", folder / "handoff.md")
        self.ensure_group([self.agents["planner"]], f"{cl['token']}:architect", self.team_dir(cfg.LEAD))
        for tid in cl["teams"]:
            self.ensure_group([self.agent_of(tid, "coder")], f"{cl['token']}:{tid}", self.team_dir(tid))

    def refactor_dir(self):
        return self.p.cp(self.st["checkpoint"]["id"]) / "refactor"

    def refactor_task(self, aid, name, task, key="STATUS"):
        """One durable task. A saved card without a report is an interrupted turn, never a new assignment."""
        a = self.agents[aid]
        cl = self.st["code_cleanup"]
        local = a.cwd / cfg.LOOP / "refactor"
        local.mkdir(parents=True, exist_ok=True)
        out, card = local / f"{name}.md", local / f"{name}.task.md"
        folder = self.refactor_dir()
        folder.mkdir(parents=True, exist_ok=True)
        if self.stop_req.is_set():
            raise StopLoop("stop requested")
        if cl.get("cancel_requested"):
            raise RefactorCancelled("cancelled by human")
        if key == "VERDICT" and not cfg.HEADLESS_REVIEWERS:
            self.ensure_group([a], f"{cl['token']}:{aid}", a.cwd)
        if card.exists() and not (key == "VERDICT" and cfg.HEADLESS_REVIEWERS):
            self.settle(a)
            self.wait_hold(a)
        if self.stop_req.is_set():
            raise StopLoop("stop requested")
        if cl.get("cancel_requested"):
            raise RefactorCancelled("cancelled by human")

        def make_card(fresh):
            return self.refactor_card(a, task, out, key)
        if key == "VERDICT":
            value, detail, _ = self.review_turn(a, card, make_card, out, key, name, "refactor",
                                                checkpoint=self.st["checkpoint"]["id"])
        else:
            value, detail, bad = self.marker_turn(a, card, make_card, out, key, "", name, fail_closed=True,
                                                  resume=card.is_file())
            _require(not bad, f"missing valid report at {out}")
        value, detail = self.resolve_human(a, card, out, key, value, detail, "")
        if value == "WAITING":
            shutil.copy2(out, folder / out.name)
            shutil.copy2(card, folder / card.name)
            _require(not name.endswith("-result"), "check the previous job before reporting its outcome")
            w = parse_wait_for(read_text(out))
            _require(w and w["kind"] == "file", f"{out} needs WAIT_FOR: file <path>")
            self.refactor_waits[a.team] = dict(w, since=out.stat().st_mtime)
            a.set("background job running")
            try:
                while not (a.cwd / w["target"]).exists():
                    if self.stop_req.wait(1):
                        raise StopLoop("stop requested")
                    if cl.get("cancel_requested"):
                        raise RefactorCancelled("cancelled by human")
                    _require(time.time() < out.stat().st_mtime + cfg.WAIT_MAX_HOURS * 3600,
                             f"check the unfinished job for {out} before resuming")
            finally:
                self.refactor_waits.pop(a.team, None)
                a.set("idle")
            return self.refactor_task(aid, name + "-result", task + "\nYour job signaled completion. "
                                      f"Read `{self.R(a, out)}` and its logs. Report the result without relaunching it.",
                                      key)
        text = read_text(out)
        _require(value and text.strip() and text.strip().splitlines()[-1].strip() == f"{key}: {value}",
                 f"check the final marker in {out}")
        shutil.copy2(out, folder / out.name)
        shutil.copy2(card, folder / card.name)
        return value, text

    def refactor_card(self, a, task, out, key):
        cl = self.st["code_cleanup"]
        common = [f"# Refactor · {TITLES[a.role]}", "",
                  *([NO_ASK_GUIDANCE, ""] if self.p.no_ask else []),
                  *(["First read `.herdr-loop/refactor/handoff.md`. Continue that exact cleanup, including all "
                     "its evidence preservation and ordering constraints. Don't repeat completed work."]
                    if cl.get("upgrading") else []),
                  f"The original research checkout is `{self.repo}`. Read any required existing evidence there. "
                  "Keep all writes and test outputs inside your own worktree. Shared data and environment "
                  "symlinks are read-only. Report missing prerequisites or incompatible instructions.",
                  "Use this cleanup assignment in place of the regular research role. Read .herdr-loop/NOTES.md "
                  "and NOTEBOOK.md if present. Follow the repository's instructions. Never edit research records, "
                  "run new experiments, change branches, merge, push or touch another checkout.",
                  "After interruption inspect git status, commits, previous reports and active jobs first. "
                  "Finish only missing work. Never duplicate a job or commit. Preserve unrelated edits.",
                  self.rules["cleanup"], f"Protected paths: {json.dumps(cl['protected'])}",
                  f"Human's request: {cl.get('note') or 'Thorough cleanup'}", "", task, ""]
        return "\n".join(common + self.write_block(a, out, key, [
            "Give concrete evidence, commands, results, remaining risks and the relevant commit IDs.",
            ("" if self.p.no_ask else "Use NEEDS_HUMAN with a question if blocked. ")
            + "For a running job give WAIT_LOG: <path to live output>, "
            "then WAIT_FOR: file <path> then "
            "STATUS: WAITING." if key == "STATUS" else "Do not approve missing or incomplete evidence."]))

    def refactor_advance(self, stage, **updates):
        with self.lock:
            self.st["code_cleanup"].update(stage=stage, **updates)
            self.save()
        self.ev(f"Refactor · {stage}")

    def refactor_inspect(self, cl):
        fields = [
            "unused code, finished-milestone studies (with their study-only tests/scripts), callers and reproduction paths",
            "module boundaries, divergent or duplicated implementations, oversized monoliths (1,000+ lines), and shared APIs worth unifying",
            "extensibility friction for upcoming capabilities and milestones (read research/CAPABILITIES.md and research/MILESTONES.md if present), tight coupling, test coverage, and obsolete notes",
        ]
        jobs = []
        for i, tid in enumerate(cl["teams"]):
            task = (f"Read-only inspection of {cl['base']}.\n"
                    f"Focus on {fields[i % len(fields)]}. Inspect slice {i + 1} of {len(cl['teams'])} "
                    "of sorted tracked source files and trace their callers. Propose specific changes, owned paths, "
                    "dependencies, risks and tests. Do not edit any project file. End with STATUS: STEP_DONE.")
            if tid == cfg.LEAD:
                task += baseline_budget_guidance(no_ask=self.p.no_ask)
            suffix = f"-retry{cl['baseline_retry']}" if tid == cfg.LEAD and cl.get("baseline_retry") else ""
            if suffix:
                task += " On this retry inspect the existing baseline reports and logs first. Never repeat a live job."
            jobs.append((self.refactor_task, f"{tid}.coder", f"inspect-{tid}{suffix}", task))
        reports = self.parallel(jobs)
        for tid, (v, _) in zip(cl["teams"], reports):
            _require(v == "STEP_DONE" and checked_head(self.team_dir(tid), self.team(tid)["branch"]) == cl["base"],
                     f"check {team_name(tid)}'s read-only inspection")
        verdict = tests_verdict(reports[0][1], cl["base"])
        if verdict not in ("PASS", "BASELINE_WITH_FAILURES"):
            with self.lock:
                cl["baseline_retry"] = cl.get("baseline_retry", 0) + 1
                cl["pending_inspections"] = [r for _, r in reports]
                self.save()
            raise ValueError(BASELINE_ERROR)
        known_failures = verdict == "BASELINE_WITH_FAILURES"
        with self.lock:
            cl.pop("pending_inspections", None)
        if known_failures:
            self.ev("Baseline recorded with documented pre-existing failures; moving to planning (validation will enforce zero new failures).")
        self.refactor_advance("plan", inspections=[r for _, r in reports], baseline_accepted=known_failures)

    def load_inspect_reports(self, cl):
        """Return all teams' completed read-only inspection reports from memory or saved files."""
        teams = list(cl.get("teams") or [])
        _require(bool(teams), "no refactor teams recorded")
        pending = cl.get("pending_inspections")
        if isinstance(pending, list) and len(pending) == len(teams) and all(isinstance(x, str) and x.strip() for x in pending):
            return pending
        folder = self.refactor_dir()
        attempt = max(0, int(cl.get("baseline_retry") or 1) - 1)
        out = []
        for tid in teams:
            names = []
            if tid == cfg.LEAD and attempt:
                names.extend([f"inspect-{tid}-retry{attempt}-result.md", f"inspect-{tid}-retry{attempt}.md"])
            names.extend([f"inspect-{tid}-result.md", f"inspect-{tid}.md"])
            found = None
            for base_dir in (folder, self.team_dir(tid) / cfg.LOOP / "refactor"):
                for nm in names:
                    p = base_dir / nm
                    if p.is_file():
                        txt = read_text(p)
                        lines = [ln.strip() for ln in txt.splitlines() if ln.strip()]
                        if lines and lines[-1] == "STATUS: STEP_DONE":
                            found = txt
                            break
                if found is not None:
                    break
            _require(found is not None, f"missing completed inspection report for {team_name(tid)}")
            out.append(found)
        return out

    def accept_refactor_baseline(self):
        """Accept a baseline with documented pre-existing failures and advance straight to planning."""
        cl = self.st.get("code_cleanup") or {}
        _require(cl.get("mode") == "refactor" and cl.get("stage") == "inspect" and cl.get("error") == BASELINE_ERROR,
                 "no unverified refactor baseline is waiting for approval")
        for tid in cl.get("teams") or []:
            _require(checked_head(self.team_dir(tid), self.team(tid)["branch"]) == cl["base"],
                     f"check {team_name(tid)}'s read-only worktree before accepting the baseline")
        reports = self.load_inspect_reports(cl)
        with self.lock:
            cl.pop("error", None)
            cl.pop("pending_inspections", None)
            self.st["paused"] = False
            self.st["code_cleanup"].update(stage="plan", inspections=reports, baseline_accepted=True)
            self.save()
        self.recheck.set()
        self.ev("Human accepted baseline with known pre-existing failures; moving to refactor planning.")
        return "Accepted baseline with known pre-existing failures; moving to refactor planning."

    def refactor_plan(self, cl):
        task = (f"Read-only. Read the research notebook, current plan, and (if present) research/OBJECTIVE.md, "
                f"research/CAPABILITIES.md, and research/MILESTONES.md, then use these independent inspections "
                f"to plan only the remaining work.\n{chr(10).join(cl['inspections'])}\n"
                "Prioritize meaningful architectural simplification alongside pruning rather than spending every wave "
                "on leaf notes and docstrings: (1) unify divergent copies of shared concepts (runners, loaders, "
                "metrics, evaluation harnesses) into canonical tested interfaces, (2) split oversized/tangled "
                "monoliths (1,000+ lines) along clear domain seams that make active and upcoming milestones easier "
                "to extend, and (3) retire finished-milestone experiment/study code together with its own study-only "
                "tests and scripts (do not treat a finished study's own tests or historical doc links as active "
                "callers unless protected or explicitly frozen by the human). Avoid speculative over-abstraction "
                "with only one caller. "
                "Specify shared interfaces and order dependent changes in successive waves. Use as many teams as "
                "independent work warrants. Each team owns every file it changes, including tests and callers. "
                "Assign a shared file to one owner per wave. Use literal repository-relative files or directories "
                "without trailing slashes or globs. Never include protected paths or their parents. "
                f"Teams: {', '.join(cl['teams'])}. At most {cl['limit']} waves. Include exactly one fenced "
                "json block of this shape (waves may be empty if nothing safe remains):\n"
                '```json\n{"waves":[{"t1":{"paths":["src/a.py"],"task":"What to do and how to test it"}}]}\n```\n'
                "End with PLAN: CONTINUE. Leave PLAN.md and NOTEBOOK.md unchanged.")
        for i in range(1, 4):
            v, report = self.refactor_task("planner", f"plan-{i}", task, "PLAN")
            try:
                _require(v == "CONTINUE", "expected PLAN: CONTINUE")
                waves = parse_waves(report, cl["teams"], cl["limit"], cl["protected"])
                break
            except ValueError as e:
                if i == 3:
                    raise
                task += f"\nCorrect the previous plan: {e}"
        _require(checked_head(self.team_dir(cfg.LEAD), self.team(cfg.LEAD)["branch"]) == cl["base"],
                 "the plan changed the baseline")
        self.refactor_advance("prepare" if waves else "validate", waves=waves, plan=report)

    def refactor_prepare(self, cl):
        wave = cl["waves"][cl["wave"]]
        for tid in wave:
            wd = self.team_dir(tid)
            head = checked_head(wd, self.team(tid)["branch"])
            _require(git_ok(wd, "merge-base", "--is-ancestor", head, cl["tip"]), f"unmerged work in {wd}")
            if head != cl["tip"]:
                git(wd, "merge", "--ff-only", "--no-overwrite-ignore", cl["tip"])
        self.refactor_advance("implement", pending=list(wave), accepted={}, feedback={}, attempt=1)

    def refactor_reviews(self, cl, tid, label, base, head, report):
        # Pin both reviewers to the same diff even if a coordinator restart splits their turns.
        with self.lock:
            target = cl.setdefault("reviewed_heads", {}).setdefault(label, head)
            _require(target == head, f"{label} changed during review. Check the branch against {target}")
            self.save()
        task = (f"Independent read-only review of the exact diff {base}..{head}. "
                f"Inspect the actual code and tests.\nPlan:\n{cl['plan']}\nReport:\n{report}\n"
                "List blocking issues under MUST FIX. End with VERDICT: OK only if this assignment is complete "
                "and safe, otherwise VERDICT: CHANGES. ")
        jobs = []
        for role in cfg.REVIEW_ROLES:
            known_note = (
                " The pre-refactor baseline recorded documented pre-existing failures; verify zero new "
                "failures or regressions against the lead inspection report (do not reject solely for those "
                "documented pre-existing failures)."
                if cl.get("baseline_accepted") else ""
            )
            focus = ("Check behavior, callers, reproduction commands, test results against the agreed baseline "
                     "(do not reject for documented exclusions of multi-hour experiment suites), and unchanged evidence."
                     + known_note
                     if role == "bugs" else
                     "Judge cohesion, eliminated duplication, clean domain interfaces, extensibility for upcoming "
                     "milestones, and whether the design genuinely improved without adding speculative over-abstraction.")
            jobs.append((self.refactor_task, f"{tid}.{role}", f"{label}-{role}", task + focus, "VERDICT"))
        reviews = self.parallel(jobs)
        _require(checked_head(self.team_dir(tid), self.team(tid)["branch"]) == head, "reviewed commit changed")
        _require(all(v in ("OK", "CHANGES") for v, _ in reviews), f"{label} requires both independent reviews")
        return "\n".join(text for v, text in reviews if v != "OK")

    def refactor_assignment(self, cl, tid):
        job = cl["waves"][cl["wave"]][tid]
        label = f"wave-{cl['wave'] + 1}-{tid}-{cl['attempt']}"
        task = (f"Plan:\n{cl['plan']}\nImplement ONLY wave {cl['wave'] + 1}, assignment {tid}: {job}. "
                f"Base {cl['tip']}. Prior feedback: {cl['feedback'].get(tid, '')}\n"
                "Commit only within your owned paths, run tests and document the results. "
                "End with STATUS: DIRECTIVE_DONE when the assignment is complete.")
        status, report = self.refactor_task(f"{tid}.coder", label, task)
        wd = self.team_dir(tid)
        head = checked_head(wd, self.team(tid)["branch"])
        check_scope(wd, cl["tip"], head, job["paths"])
        feedback = self.refactor_reviews(cl, tid, label, cl["tip"], head, report)
        if status != "DIRECTIVE_DONE":
            feedback += "\nFinish the remaining work and report DIRECTIVE_DONE."
        return head, feedback

    def refactor_implement(self, cl):
        # At most eight teams in the 16-worker pool, so nested reviews can always run.
        results = self.parallel([(self.refactor_assignment, cl, t) for t in cl["pending"]])
        accepted, feedback = dict(cl["accepted"]), {}
        for tid, (head, issues) in zip(cl["pending"], results):
            if issues:
                feedback[tid] = issues
            else:
                accepted[tid] = head
        self.refactor_advance("implement" if feedback else "integrate", pending=list(feedback),
                              accepted=accepted, feedback=feedback, attempt=cl["attempt"] + 1)
        _require(not feedback or cl["attempt"] <= cl["limit"], "repeated changes requested. Review before resuming")

    def refactor_integrate(self, cl):
        wd, branch = self.team_dir(cfg.LEAD), self.team(cfg.LEAD)["branch"]
        # Parents on the lead are either its approved head or merges already made in this wave.
        start = cl["accepted"].get(cfg.LEAD, cl["tip"])
        head = checked_head(wd, branch)
        _require(git_ok(wd, "merge-base", "--is-ancestor", start, head), "check lead integration history")
        for tid, commit in cl["accepted"].items():
            if not git_ok(wd, "merge-base", "--is-ancestor", commit, head):
                git(wd, "merge", "--no-ff", "--no-edit", "--no-overwrite-ignore", commit)
                head = checked_head(wd, branch)
        paths = [p for job in cl["waves"][cl["wave"]].values() for p in job["paths"]]
        check_scope(wd, cl["tip"], head, paths)
        wave = cl["wave"] + 1
        self.refactor_advance("prepare" if wave < len(cl["waves"]) else "validate",
                              wave=wave, tip=head, attempt=1, feedback={})

    def refactor_validate(self, cl):
        label = f"integrated-{cl['attempt']}"
        correction = (f"Address this feedback only within the plan's owned paths, then commit: {cl['feedback']}"
                      if cl.get("feedback") else "No more edits. Check the integrated result.")
        allow_baseline = bool(cl.get("baseline_accepted"))
        verdict_rule = (
            "The pre-refactor baseline recorded documented pre-existing failures. Compare every "
            "failure and broken link against the lead inspection report: include a separate line "
            "TESTS: NO_NEW_FAILURES <full Git HEAD> (or TESTS: PASS <full Git HEAD> if all pass) ONLY if there are "
            "zero new failures and every remaining failure matches a documented pre-existing baseline failure."
            if allow_baseline else
            "Include a separate line TESTS: PASS <full Git HEAD> only if all required checks pass."
        )
        task = (f"{correction}\nPlan:\n{cl['plan']}\nVerified baseline:\n{cl['inspections'][0]}\n"
                "Re-run the exact verification baseline suite recorded in the lead inspection report on the "
                "integrated commit (do not add heavy/slow experiment suites that were documented as excluded). "
                "Include exact commands, counts and logs. "
                f"Trace callers and evidence, report remaining risks and skipped work. {verdict_rule} "
                "Replace the placeholder with the actual commit hash. End with STATUS: DIRECTIVE_DONE on success.")
        status, report = self.refactor_task("t1.coder", label, task)
        wd = self.team_dir(cfg.LEAD)
        head = checked_head(wd, self.team(cfg.LEAD)["branch"])
        paths = [p for wave in cl["waves"] for job in wave.values() for p in job["paths"]]
        check_scope(wd, cl["tip"], head, paths if cl.get("feedback") else [])
        check_scope(wd, cl["base"], head, paths)
        feedback = self.refactor_reviews(cl, cfg.LEAD, label, cl["base"], head,
                                         "Check the whole integrated result against the original goals.\n"
                                         + cl["inspections"][0] + "\n" + report)
        if status != "DIRECTIVE_DONE" or not tests_passed(report, head, allow_baseline=allow_baseline):
            feedback += (
                "\nResolve any new regressions and verify zero new failures against the accepted baseline."
                if allow_baseline else "\nResolve test failures and verify the full suite."
            )
        if feedback:
            self.refactor_advance("validate", tip=head, feedback=feedback, attempt=cl["attempt"] + 1)
            _require(cl["attempt"] <= cl["limit"], "integrated checks still fail. Review before resuming")
        else:
            self.refactor_advance("publish", tip=head, summary=strip_markers(report)[:4000])

    def refactor_publish(self, cl):
        head = checked_head(self.repo, self.st["branch"])
        _require(head in (cl["base"], cl["tip"]), "research branch moved. Review the divergence before resuming")
        _require(checked_head(self.team_dir(cfg.LEAD), self.team(cfg.LEAD)["branch"]) == cl["tip"],
                 "the integrated result changed after review")
        if head != cl["tip"]:
            git(self.repo, "merge", "--ff-only", "--no-overwrite-ignore", cl["tip"])
        _require(checked_head(self.repo, self.st["branch"]) == cl["tip"], "check the published commit")
        for a in list(self.agents.values()):
            pane = self.st["agents"][a.id].get("pane")
            if a.role in TITLES and pane and self.agent_alive(a) and self.agent_idle(a):
                try:
                    herdr("pane", "close", str(pane))
                except HerdrError:
                    pass
        worktrees = [(self.team_dir(tid), self.team(tid)["branch"]) for tid in cl["teams"]]
        with self.lock:
            sessions = self.st.pop("research_sessions")
            if "reporter" in self.st["agents"]:
                sessions["agents"]["reporter"] = self.st["agents"]["reporter"]
            self.st.update(sessions)
            self.swap_sessions()
            cl.update(stage="complete", reports=rel(self.refactor_dir(), self.repo))
            for key in ("waves", "plan", "inspections", "pending_inspections", "baseline_accepted", "feedback", "protected", "reviewed_heads"):
                cl.pop(key, None)
            self.st["checkpoint"].update(stage="reviews", stage_started=time.time())
            self.save()
        for wd, branch in worktrees:
            try:
                if not retire_worktree(self.repo, wd, branch, cl["tip"], self.refactor_dir()):
                    self.ev(f"Retained {wd} with additional files or commits")
            except (RuntimeError, OSError, subprocess.SubprocessError) as e:
                self.ev(f"Could not retire {wd}: {e}")
        self.ev(f"Refactor published {cl['tip'][:12]}. Resuming research sessions.")
        for tid in self.active_teams():
            if self.is_isolated(tid):
                note = self.sync_clone(tid)
                if note:
                    self.alert(note)
        self.ensure_all_agents()

    def abort_refactor(self, cl):
        """Cancel an in-progress parallel refactor cleanly: discard disposable worktrees, leave the research branch
        untouched, and restore the parked research sessions."""
        for a in list(self.agents.values()):
            pane = self.st["agents"].get(a.id, {}).get("pane")
            if a.role in TITLES and pane and self.agent_alive(a):
                try:
                    herdr("pane", "close", str(pane))
                except HerdrError:
                    pass
        worktrees = [(self.team_dir(tid), self.team(tid)["branch"]) for tid in cl.get("teams") or []
                     if tid in self.st.get("teams", {})]
        with self.lock:
            sessions = self.st.pop("research_sessions", None)
            if sessions:
                if "reporter" in self.st["agents"]:
                    sessions["agents"]["reporter"] = self.st["agents"]["reporter"]
                self.st.update(sessions)
                self.swap_sessions()
            rec = {k: v for k, v in cl.items()
                   if k not in ("waves", "plan", "inspections", "pending_inspections", "feedback", "protected", "reviewed_heads")}
            rec.update(status="cancelled", stage="cancelled", ended=time.time())
            self.st.setdefault("cleanups", []).append(rec)
            self.st["code_cleanup"] = None
            if (self.st.get("checkpoint") or {}).get("stage") == "refactor":
                self.st["checkpoint"] = None
            self.st["paused"] = bool(cl.get("return_handoff"))
            if cl.get("return_handoff"):
                self.st["waiting_checkin"] = cl.pop("return_handoff")
            self.save()
        for wd, branch in worktrees:
            try:
                if wd.exists():
                    git(self.repo, "worktree", "remove", "--force", str(wd))
                if branch and git_ok(self.repo, "show-ref", "--verify", "--quiet", f"refs/heads/{branch}"):
                    git(self.repo, "branch", "-D", branch)
                cfg.untrust_folder(wd)
            except (RuntimeError, OSError, subprocess.SubprocessError) as e:
                self.ev(f"Could not remove cancelled refactor worktree {wd}: {e}")
        self.ev("Refactor cancelled; research branch untouched. Resuming research sessions.")
        self.recheck.set()
        try:
            self.ensure_all_agents()
        except Exception as e:
            self.ev(f"Couldn't immediately restart all research agents after cancel: {e}")

    def run_refactor(self):
        cl = self.st["code_cleanup"]
        if cl.get("cancel_requested"):
            self.abort_refactor(cl)
            return
        if self.check_disk_guard():
            return
        if cl["stage"] != "publish":
            self.prepare_refactor_agents()
        try:
            while not self.st.get("paused") and not self.stop_req.is_set():
                if cl.get("cancel_requested"):
                    self.abort_refactor(cl)
                    return
                if self.check_disk_guard():
                    return
                _require(cl["stage"] in ("inspect", "plan", "prepare", "implement", "integrate", "validate", "publish"),
                         "unknown refactoring stage")
                getattr(self, "refactor_" + cl["stage"])(cl)
                if cl["stage"] == "complete":
                    return
        except RefactorCancelled:
            self.abort_refactor(cl)


def retire_worktree(repo, wd, branch, tip, reports):
    """Remove only clean, merged worktrees with no local data, even in ignored directories."""
    head = checked_head(wd, branch)
    if not git_ok(repo, "merge-base", "--is-ancestor", head, tip):
        return False
    other = subprocess.check_output(["git", "ls-files", "--others", "-z"], cwd=wd)
    for item in other.decode().split("\0"):
        if not item:
            continue
        p = PurePosixPath(item)
        if p.parent == PurePosixPath(cfg.LOOP) and p.name in cfg.SHARED_FILES:
            if (wd / item).read_bytes() == (repo / item).read_bytes():
                continue
        if p.parent == PurePosixPath(cfg.LOOP) / "refactor" and (reports / p.name).is_file():
            if (wd / item).read_bytes() == (reports / p.name).read_bytes():
                continue
        if (wd / item).is_symlink() and len(p.parts) == 1 and (wd / item).resolve() == (repo / item).resolve():
            continue
        return False
    git(repo, "worktree", "remove", str(wd))
    git(repo, "branch", "-d", branch)
    cfg.untrust_folder(wd)
    return True


def tests_verdict(report, head):
    lines = [line.strip() for line in report.splitlines() if line.startswith("TESTS:")]
    if len(lines) != 1:
        return ""
    for kind in ("PASS", "BASELINE_WITH_FAILURES", "NO_NEW_FAILURES"):
        if lines[0] == f"TESTS: {kind} {head}":
            return kind
    return ""


def tests_passed(report, head, allow_baseline=False):
    v = tests_verdict(report, head)
    return v == "PASS" or (allow_baseline and v == "NO_NEW_FAILURES")
