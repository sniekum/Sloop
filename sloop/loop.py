"""Core Loop state machine: teams, fail-closed reviews, record updates, checkpoints, slides, and commands."""
from __future__ import annotations

import concurrent.futures as cf
import json
import logging
import os
import queue
import re
import secrets
import shutil
import signal
import socketserver
import subprocess
import sys
import tarfile
import threading
import time
import traceback
from collections import deque
from pathlib import Path

from . import config as cfg
from . import skills
from .briefing import generate_briefing, is_briefing_busy, read_live_briefing_settings
from .plain import generate_plain, is_plain_busy, read_live_plain_settings, rewrite_request_plain
from .cards import CardsMixin, review_objection_keys
from .history import corrected_steps, review_excerpts
from .refactor import RefactorMixin
from .phone import agent_name
from .swarm import SwarmMixin, parse_swarm_spec
from .cleanup import (SIZES as CLEANUP_SIZES, cited_files, code_size, directive_lines as cleanup_directive,
                      is_cleanup, plan_workstreams as cleanup_workstreams, suggestion as cleanup_suggestion)
from .gitops import (
    add_git_exclude,
    commit_paths,
    dirty,
    fetch_team_branch,
    git,
    git_head,
    git_ok,
    is_git,
    is_worktree,
    setup_team_checkout,
    sync_team_checkout,
)
from .herdr import (
    AgentGone,
    HerdrError,
    StopLoop,
    _find,
    agent_read_tail,
    agent_status,
    herdr,
    herdr_check,
    run_headless_turn,
)
from .prompts import load_rules, marker_options, protocol_text, rules_dir, rules_signature
from .record import (
    capabilities_diff,
    capabilities_problem,
    milestones_diff,
    milestones_problem,
    parse_capabilities,
    parse_milestones,
    parse_record_lines,
    plan_milestone,
    rename_objective,
    render_claims_md,
    set_capability_field,
    set_capability_status,
    set_milestone_field,
    set_milestone_status,
)
from .slides_lint import lint_summary
from .slides_story import record_story_file, story_file, story_problems, write_story
from .slides_feed import (
    checkpoint_list_view,
    question_for_display,
    run_slides_pipeline,
    slides_reviewer_model,
)
from .storage import (
    check_volume_free,
    cleanup_retired_teams,
    compress_uncompressed_runs,
    fmt_bytes,
    large_commit_files,
    prune_old_slide_versions,
    storage_alerts_fast,
    storage_scan,
)
from .util import (
    Agent,
    Paths,
    clip_words,
    directive_plain,
    first_line_of,
    format_note_block,
    heading_body,
    jsonl_dicts,
    load_json,
    loop_key,
    mtime,
    new_health,
    notify_os,
    parse_notes_blocks,
    parse_notes_items,
    parse_plan,
    parse_terminal_prompt,
    parse_wait_for,
    prompt_kind,
    read_marker,
    read_text,
    rel,
    save_json,
    section,
    sock_path,
    split_note_input,
    state_dir,
    strip_markers,
    tail_file,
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


class _DeckCanceled(Exception):
    """Leave a canceled reporter turn without retrying a missing marker."""


class Loop(CardsMixin, SwarmMixin, RefactorMixin):
    def __init__(self, paths: Paths, st: dict, args):
        self.p, self.repo, self.st, self.args = paths, paths.repo, st, args
        self.wait_poll = int(getattr(args, "wait_poll_sec", None) or cfg.WAIT_POLL_SEC)
        self.lock = threading.RLock()
        self.events: deque = deque(maxlen=300)
        self.stop_req, self.exiting, self.recheck = threading.Event(), threading.Event(), threading.Event()
        self.wakes: dict = {}
        self.refactor_waits: dict = {}  # display only, reconstructed from durable reports on resume
        self.replies: dict = {}
        self.review_resolutions: dict = {}  # review_error id -> Queue({"action": "retry"|"respawn"|"skip"})
        self.blocked: set = set()           # agents waiting on an approval in their terminal
        self.blocked_prev: dict = {}        # their status before, put back when they're unblocked
        self.trust_lock = threading.Lock()  # answer_trust: one answer per question (trust_answered: when)
        self.trust_answered: dict = {}
        self.blocked_info: dict = {}        # label -> what its terminal asks (read_prompt), for the app
        self.deck_wake, self.deck_busy = threading.Event(), False
        self.deck_cancel = threading.Event()
        self.deck_thread, self.deck_target = None, None
        self.plain_cancel = threading.Event()
        self.deck_stage, self.deck_reviewer = "", ""
        self.deck_progress: dict = {}
        self.parked: dict = {}
        self.threads: dict = {}
        self.pool = cf.ThreadPoolExecutor(max_workers=16)
        self.agents: dict = {}
        self.server = None
        self.holds: dict = {}               # agent id -> hold expiry (0 = until released): the human is typing to it
        self.rules, self.rules_sig = load_rules(), (rules_signature(), self.record_on())
        self.sock_ino = None
        self.starting = False
        self.st.setdefault("review_errors", [])
        self.st.setdefault("review_error_seq", 0)
        self.done_now: list = []           # milestones the current checkpoint marked done (a cleanup's cue)
        self.brief_wake = threading.Event()
        self.brief_trigger = ""
        self.brief_proc = None
        self.idea_procs = set()
        self.brief_req_n = self.brief_done_n = 0   # briefing rounds asked for / finished (checkpoint slides wait on them)
        self._last_disk_check = 0.0
        self.rebuild_agents()

    # ── basics ──
    @property
    def N(self) -> int:
        return int(self.st.get("checkpoint_every") or cfg.CHECKPOINT_EVERY)

    def save(self) -> None:
        with self.lock:
            save_json(self.p.state, self.st)

    def ev(self, msg: str) -> None:
        with self.lock:
            self.events.append((time.time(), msg))
        cfg.log.info(msg)

    def alert(self, msg: str, notify: bool = True) -> None:
        """Log it prominently; a system notification only when it needs the human (notify=False otherwise)."""
        self.ev(">>> " + msg)
        if notify:
            notify_os(msg)

    def say_convo(self, who: str, text: str, **extra) -> None:
        with self.lock:
            self.st["convo"].append(dict({"t": time.time(), "who": who, "text": text[:4000]}, **extra))
            self.st["convo"] = self.st["convo"][-60:]
            self.save()

    def team(self, tid: str) -> dict:
        return self.st["teams"][tid]

    def active_teams(self) -> list:
        return sorted(t for t, v in self.st["teams"].items() if v.get("active"))

    def is_isolated(self, tid) -> bool:
        if not tid or tid not in self.st["teams"]:
            return False
        return self.team(tid).get("workdir", ".") != "."

    def team_dir(self, tid: str) -> Path:
        wd = self.team(tid)["workdir"]
        return self.repo if wd == "." else self.repo / wd

    def loop_dir(self, tid) -> Path:
        if tid is None or not self.is_isolated(tid):
            return self.p.root
        return self.team_dir(tid) / cfg.LOOP

    def step_dir(self, tid: str, n: int) -> Path:
        return self.loop_dir(tid) / "steps" / f"{n:04d}"

    def cp_dir(self, tid, k: int) -> Path:
        return self.loop_dir(tid) / "checkpoints" / f"c{k:02d}"

    def R(self, a: Agent, path: Path) -> str:
        return rel(path, a.cwd)

    def can_parallel(self) -> bool:
        b = self.st.get("branch")
        return bool(is_git(self.repo) and git_head(self.repo) and b and b != "HEAD")

    def max_teams(self) -> int:
        return cfg.MAX_TEAMS if self.can_parallel() else 1

    def rebuild_agents(self) -> None:
        for aid, info in self.st["agents"].items():
            if aid in self.agents:
                continue
            team = info.get("team")
            if info.get("workdir"):
                cwd = self.repo / info["workdir"]
            else:
                cwd = self.repo if team is None else self.team_dir(team)
            self.agents[aid] = Agent(aid, info["kind"], info["role"], team, info["name"], cwd)

    def agent_of(self, tid: str, role: str) -> Agent:
        return self.agents[f"{tid}.{role}"]

    def find_agents(self, spec: str) -> list:
        """Resolve an agent or a group: planner, t2-coder, coder (= t1), all, coders, reviewers, bugs, science, t2."""
        s = str(spec).strip().lower().lstrip("@").replace(".", "-").replace(" ", "-")
        live = [a for a in self.agents.values() if a.team is None or self.team(a.team).get("active")]
        if s in ("all", "everyone"):
            return live
        if s in ("coders", "reviewers", "bugs", "science"):
            roles = {"coders": ("coder",), "reviewers": cfg.REVIEW_ROLES}.get(s, (s,))
            return [a for a in live if a.role in roles]
        if s in self.st["teams"]:
            return [a for a in self.agents.values() if a.team == s]
        alias = {"coder": "coder", "bug": "bugs", "bug-reviewer": "bugs", "bugs-reviewer": "bugs",
                 "science-reviewer": "science", "scientist": "science"}
        if s in alias:
            s = f"{cfg.LEAD}-{alias[s]}"
        for a in self.agents.values():
            if s in (a.id.replace(".", "-"), a.label, a.name.lower()):
                return [a]
        raise ValueError(f"unknown agent '{spec}' (try: planner, " + ", ".join(
            a.label for a in live if a.team) + ", all, coders, reviewers)")

    def find_agent(self, spec: str) -> Agent:
        found = self.find_agents(spec)
        if len(found) != 1:
            raise ValueError(f"'{spec}' isn't a single agent")
        return found[0]

    # ── team state ──
    def new_team_state(self, tid: str) -> dict:
        lead = tid == cfg.LEAD
        isolate = (not lead) or (cfg.ISOLATE_LEAD_TEAM and self.can_parallel())
        return {"id": tid, "active": False, "workstream": None, "title": "", "directive": None,
                "workdir": f"{cfg.LOOP}/teams/{tid}" if isolate else ".",
                "branch": f"loop/{self.st['run_id']}-{tid}" if isolate else self.st.get("branch"),
                "phase": "coder", "phase_started": time.time(), "phase_head": None, "step": None,
                "last_step": None, "steps_since_cp": 0, "cp_steps": [], "health": new_health(),
                "wait": None, "wait_result": None, "coder_status": None, "new_directive": False,
                "directive_held_back": False, "integrate": [], "results_offset": 0, "error": None,
                "swarm": None, "pending_swarm": None, "swarm_handoff": None}

    def add_team(self, tid: str) -> None:
        with self.lock:
            if tid not in self.st["teams"]:
                self.st["teams"][tid] = self.new_team_state(tid)
            for role in cfg.TEAM_ROLES:
                aid = f"{tid}.{role}"
                if aid not in self.st["agents"]:
                    spec = self.role_spec(role)
                    self.st["agents"][aid] = {"name": f"{self.st['prefix']}-{tid}-{role}", "kind": spec["kind"],
                                              "role": role, "team": tid, "fresh": True, "compact": False,
                                              "turns": 0, "turns_since_reset": 0, "turns_since_compact": 0,
                                              "pane": None}
            self.save()
        self.rebuild_agents()

    def set_team_phase(self, tid: str, phase: str, **updates) -> None:
        with self.lock:
            t = self.team(tid)
            t.update(updates)
            t["phase"] = phase
            t["phase_started"] = time.time()
            self.save()

    # ── files, worktrees/clones, workspaces ──
    def prepare_files(self) -> None:
        for d in (self.p.root, self.p.cps, self.p.directives, self.p.archive, self.p.logs, self.p.root / "inbox",
                  self.p.root / "steps"):
            d.mkdir(parents=True, exist_ok=True)
        self.p.results.parent.mkdir(parents=True, exist_ok=True)
        if self.rules["missing"]:
            self.ev(f">>> rules missing from {rules_dir()}: {', '.join(self.rules['missing'])} "
                    "(those parts of the agents' rules are left out)")
        self.migrate_objective()
        self.write_protocol()
        if is_git(self.repo):
            add_git_exclude(self.repo, [f"{cfg.LOOP}/"])

    def write_protocol(self) -> bool:
        text = protocol_text(self)
        if read_text(self.p.protocol) == text:
            return False
        self.p.protocol.write_text(text)
        return True

    def refresh_rules(self) -> None:
        """Pick up edits to rules/*.md, or a project record appearing: rewrite PROTOCOL.md; header() tells each agent to
        re-read it."""
        sig = (rules_signature(), self.record_on())
        if sig == self.rules_sig:
            return
        with self.lock:
            if sig == self.rules_sig:
                return
            self.rules, self.rules_sig = load_rules(), sig
            if self.write_protocol():
                self.ev("the agents' rules changed; each agent re-reads them with its next task")

    @property
    def reminder(self) -> str:
        return self.rules["reminder"]

    def rule_lines(self, key: str) -> list:
        return [x for x in self.rules[key].splitlines() if x.strip()]

    def mirror_shared(self, tid: str) -> None:
        if not self.is_isolated(tid):
            return
        dst = self.loop_dir(tid)
        dst.mkdir(parents=True, exist_ok=True)
        for name in cfg.SHARED_FILES:
            s, d = self.p.root / name, dst / name
            if s.exists() and mtime(s) > mtime(d):
                shutil.copy2(s, d)

    def ensure_clone(self, tid: str) -> None:
        """Create an isolated team's checkout (git worktree, falling back to clone) if it doesn't exist yet."""
        if not self.is_isolated(tid):
            return
        wd, t, lb = self.team_dir(tid), self.team(tid), self.st["branch"]
        if not (wd / ".git").exists():
            mode, linked = setup_team_checkout(self.repo, wd, lb, t["branch"])
            self.ev(f"{tid}: created its {mode} of the repo" + (f" (linked {', '.join(linked)})" if linked else ""))
        (wd / cfg.LOOP).mkdir(exist_ok=True)
        self.mirror_shared(tid)

    def sync_clone(self, tid: str):
        """Fast-forward a (parked) worktree or clone to the main branch. Returns a note if it couldn't."""
        if self.team(tid).get("workdir", ".") == ".":
            return None
        wd = self.team_dir(tid)
        err = sync_team_checkout(self.repo, wd, self.st["branch"])
        if not err:
            return None
        if err == "uncommitted changes":
            return f"team {tid}'s checkout has uncommitted changes, so it wasn't updated"
        return f"team {tid}'s checkout couldn't be updated to the main branch ({err})"

    def agent_alive(self, a: Agent) -> bool:
        try:
            herdr("agent", "read", a.name, "--source", "detection", "--lines", "1")
            return True
        except HerdrError:
            return False

    def role_spec(self, role: str) -> dict:
        return cfg.resolve_role_spec(role)

    def role_args(self, role: str) -> list:
        return list(self.role_spec(role).get("args") or [])

    def start_agent(self, a: Agent, pane: str) -> None:
        ast = self.st["agents"].get(a.id, {})
        args = list(ast["args"]) if ast.get("args") is not None else self.role_args(a.role)
        extra = cfg.unattended_args(a.kind)  # e.g. no update prompt; not part of started_args (settings_changed)
        launch = args + (extra if extra and extra[-1] not in args else [])
        if self.in_project(a.cwd):  # the project or a worktree Sloop made in it: don't stop to ask whether to trust it
            cfg.trust_folder(a.kind, a.cwd)
            if a.kind == "codex":  # and let Codex commit and use the run queue from its sandbox
                launch = cfg.codex_sandbox_args(launch, a.cwd, self.repo)
        cmd = ["agent", "start", a.name, "--kind", a.kind, "--pane", pane, "--timeout", "120000"]
        if launch:
            cmd += ["--", *launch]
        try:
            herdr(*cmd)
        except HerdrError:
            if not self.agent_alive(a):
                raise
        with self.lock:
            self.st["agents"][a.id].update(pane=pane, fresh=True, compact=False, turns=0,
                                           turns_since_reset=0, turns_since_compact=0,
                                           compact_status=None, compact_cooldown=0, compact_kind=a.kind,
                                           started_args=list(args))
            self.st["agents"][a.id].pop("compact_explicit", None)
            self.save()
        self.ev(f"started {a.label} ({a.kind}) as '{a.name}'")

    def settings_changed(self, a: Agent) -> str:
        """What Settings now give this agent's role that it wasn't started with (another CLI, or another model or
        effort), or ''. Planner and team roles only; the reporter has its own check (ensure_reporter)."""
        if a.role != "planner" and a.role not in cfg.TEAM_ROLES:
            return ""
        ast = self.st["agents"].get(a.id) or {}
        if ast.get("args") is not None:  # flags pinned for this agent, not taken from Settings
            return ""
        spec = self.role_spec(a.role)
        if not spec.get("installed"):
            return ""
        if spec["kind"] != a.kind:
            return f"now {spec['kind']} instead of {a.kind}"
        started = ast.get("started_args")  # unknown for agents started before Sloop recorded it
        if started is not None and list(started) != list(spec.get("args") or []):
            return "new model settings"
        return ""

    def running_args(self, a: Agent) -> list:
        """The flags this agent runs with: pinned ones, else those it was started with, else the current Settings'."""
        ast = self.st["agents"].get(a.id) or {}
        for key in ("args", "started_args"):
            if ast.get(key) is not None:
                return list(ast[key])
        return self.role_args(a.role)

    def agent_idle(self, a: Agent) -> bool:
        try:
            return (agent_status(herdr("agent", "wait", a.name, "--timeout", "1000")) or "idle") in ("idle", "done")
        except HerdrError:
            return False

    def respawn_agent(self, a: Agent) -> str:
        """Hard-restart an agent's process in herdr (closing its stale pane if possible and starting fresh).
        Reloads herdr_loop_config.py so any updated role model/harness in Settings takes effect immediately."""
        if a.role not in ("explorer", "synthesizer"):
            try:
                cfg.reload_if_changed()
                spec = self.role_spec(a.role)
                if spec.get("kind") and spec["kind"] != a.kind:
                    a.kind = spec["kind"]
                    with self.lock:
                        if a.id in self.st["agents"]:
                            self.st["agents"][a.id]["kind"] = a.kind
                            self.save()
            except Exception:
                pass
        old_pane = self.st["agents"].get(a.id, {}).get("pane")
        if old_pane:
            try:
                herdr("pane", "close", str(old_pane))
            except HerdrError:
                pass
        label = f"loop:{self.st['prefix']}:{a.team or a.role}:{a.role}"
        pane = self.new_workspace(label, a.cwd)
        time.sleep(1.5)
        self.start_agent(a, pane)
        self.ev(f"restarted {a.label}'s process in a fresh pane")
        return f"Restarted {a.label} in a fresh herdr pane."

    @staticmethod
    def pane_id(x) -> str:
        pid = x if isinstance(x, str) else (_find(x, "pane_id") or _find(x, "id"))
        if not pid:
            raise HerdrError(("pane id",), {"message": f"no pane id in {x}"}, 0)
        return pid

    def split(self, pane: str, direction: str) -> str:
        try:
            r = herdr("pane", "split", pane, "--direction", direction, "--no-focus")
        except HerdrError:
            r = herdr("pane", "split", pane, "--direction", "right", "--no-focus")
        return self.pane_id((r.get("result") or {}).get("pane") or r)

    def new_workspace(self, label: str, cwd: Path) -> str:
        r = herdr("workspace", "create", "--cwd", str(cwd), "--label", label, "--no-focus")
        return self.pane_id((r.get("result") or {}).get("root_pane") or r)

    def ensure_group(self, agents: list, label: str, cwd: Path) -> None:
        """Start whichever of these agents aren't running; a brand-new group gets its own workspace.
        An idle agent whose role has another CLI or model in Settings is closed first, so it starts again with
        them (a busy one switches before its next task, in turn())."""
        for a in agents:
            why = self.settings_changed(a)
            if why and self.agent_alive(a) and self.agent_idle(a):
                self.ev(f"{a.label}: {why}; restarting it")
                old_pane = self.st["agents"][a.id].get("pane")
                with self.lock:
                    a.kind = self.role_spec(a.role)["kind"]
                    self.st["agents"][a.id].update(kind=a.kind, pane=None)
                    self.save()
                if old_pane:
                    try:
                        herdr("pane", "close", str(old_pane))
                    except HerdrError:
                        pass
        missing = [a for a in agents if not self.agent_alive(a)]
        if not missing:
            return
        if len(missing) == len(agents):
            panes = [self.new_workspace(label, cwd)]
            if len(agents) > 1:
                panes.append(self.split(panes[0], "right"))
            for _ in agents[2:]:
                panes.append(self.split(panes[-1], "down"))
            time.sleep(2)
            for a, pane in zip(agents, panes):
                self.start_agent(a, pane)
            return
        for a in missing:
            old = self.st["agents"][a.id].get("pane")
            try:
                if not old:
                    raise HerdrError(("no pane",), {}, 0)
                self.start_agent(a, old)
            except HerdrError:
                pane = self.new_workspace(f"{label}:{a.role}", cwd)
                time.sleep(2)
                self.start_agent(a, pane)

    def ensure_planner(self) -> None:
        self.ensure_group([self.agents["planner"]], f"loop:{self.st['prefix']}:planner", self.repo)

    def ensure_team_agents(self, tid: str) -> None:
        if self.is_isolated(tid):
            self.ensure_clone(tid)
        roles = [r for r in cfg.TEAM_ROLES if not (cfg.HEADLESS_REVIEWERS and r in cfg.REVIEW_ROLES)]
        self.ensure_group([self.agent_of(tid, r) for r in roles], f"loop:{self.st['prefix']}:{tid}",
                          self.team_dir(tid))

    def ensure_all_agents(self) -> None:
        if self.st.get("research_sessions"):
            return  # run_refactor reconnects the correct sessions in their own worktrees
        self.ensure_planner()
        for tid in self.active_teams():
            self.ensure_team_agents(tid)

    # ── talking to agents ──
    def _check_deck_cancel(self) -> None:
        if threading.current_thread() is self.deck_thread and self.deck_cancel.is_set():
            raise _DeckCanceled()

    def settle(self, a: Agent) -> None:
        """Return once the agent is idle/done. Notifies (once) if it's blocked or taking very long.
        While it's blocked (an approval, a question or an update prompt in its terminal), it's listed as waiting
        (mark_blocked), unless it's Antigravity's folder-trust question for a folder in the project, which is answered."""
        started = time.time()
        next_notify = started + cfg.TURN_NOTIFY_MIN * 60
        errors, st = 0, ""
        try:
            while True:
                self._check_deck_cancel()
                try:
                    st = agent_status(herdr("agent", "wait", a.name, "--timeout", str(cfg.CHUNK_MS))) or "idle"
                    errors = 0
                except HerdrError as e:
                    if e.elapsed >= cfg.CHUNK_MS / 1000 * 0.9 or "timeout" in (e.code or ""):
                        st = "working"
                    else:
                        errors += 1
                        if errors >= 3:
                            st = ""
                            raise AgentGone(f"{a.label} ({a.name}): {e}")
                        time.sleep(5)
                        continue
                if st in ("idle", "done"):
                    return
                if st == "blocked":
                    if not self.answer_trust(a):
                        self.mark_blocked(a, True)
                        try:
                            herdr("agent", "wait", a.name, "--until", "working", "--until", "idle", "--until", "done",
                                  "--timeout", str(cfg.CHUNK_MS))
                        except HerdrError:
                            pass
                    continue
                self.mark_blocked(a, False)
                if time.time() > next_notify:
                    self.alert(f"{a.label} has been on one turn for {int((time.time() - started) / 60)} min.", False)
                    next_notify += cfg.TURN_NOTIFY_MIN * 60
        finally:
            if st != "blocked":  # still blocked (say, the slides were canceled): blocked_watch takes it off later
                self.mark_blocked(a, False)

    BLOCKED_WAITING = "waiting for you in its terminal"

    def mark_blocked(self, a: Agent, on: bool) -> None:
        """List `a` as waiting in its terminal (its status says so, the app shows a request with what it asks, one
        notification), or take it off the list and put its status back. Idempotent, so settle() and blocked_watch()
        can both call it; while it stays listed, what it asks is read again now and then (it may ask something else)."""
        with self.lock:
            listed = a.label in self.blocked
            info = self.blocked_info.get(a.label) or {}
        if on and listed and time.time() - info.get("read", 0) < self.PROMPT_REREAD_SEC:
            return
        if not on and not listed:
            return
        info = self.read_prompt(a) if on else {}
        new = False
        with self.lock:
            if on:
                if a.label in self.blocked:
                    self.blocked_info[a.label] = info
                elif not listed:  # (a refresh that finds it came off the list meanwhile leaves it off)
                    self.blocked_prev[a.id] = (a.activity, a.since)
                    a.set(self.BLOCKED_WAITING)
                    self.blocked.add(a.label)
                    self.blocked_info[a.label] = info
                    new = True
            else:
                prev = self.blocked_prev.pop(a.id, None)
                if prev and a.activity == self.BLOCKED_WAITING:
                    a.activity, a.since = prev
                self.blocked.discard(a.label)
                self.blocked_info.pop(a.label, None)
        if new:
            who = agent_name(a.label)
            self.alert(f"{who[:1].upper() + who[1:]} is waiting in its terminal: {info['short']}.")

    PROMPT_REREAD_SEC = 5

    def read_prompt(self, a: Agent) -> dict:
        """What `a`'s terminal is asking: a plain sentence (plain, short), the question as shown, the menu's options
        with the highlighted one (cursor) and their fingerprint (sig, which term_pick checks), and the screen."""
        try:
            screen = agent_read_tail(a.name, 40)
        except Exception as e:  # reading a screen must never stop a turn or the watch
            cfg.log.warning("read_prompt %s: %s", a.label, e)
            screen = ""
        info = parse_terminal_prompt(screen)
        kind = prompt_kind(info["question"], info["options"])
        tool = cfg._CLI_NAMES.get(a.kind, a.kind)
        who = agent_name(a.label)
        who = who[:1].upper() + who[1:]
        plain, short = {
            "trust": (f"{tool} asks whether to trust the folder it works in before it reads, edits or runs anything "
                      "there." + ("" if self.in_project(a.cwd) else " That folder is outside the project."),
                      f"{tool} asks whether to trust its folder"),
            "update": (f"{tool} found a newer version of itself and asks whether to install it now. Skipping is safe: "
                       "the agent carries on with the version it has.", f"{tool} asks whether to install an update"),
            "approval": (f"{who} wants your OK before it goes on. Its terminal asks:", "it wants your OK to go on"),
            "question": (f"{who} is asking something in its terminal:", "it's asking a question"),
            "unknown": (f"{who} has stopped at something in its terminal that Sloop can't read as a question. Here is "
                        "what its terminal shows; open it to answer.", "it may need an approval or an answer"),
        }[kind]
        lines = [ln for ln in screen.splitlines() if ln.strip()]
        return dict(info, kind=kind, tool=tool, plain=plain, short=short, screen="\n".join(lines[-20:]),
                    read=time.time())

    def term_pick(self, label: str, idx: int, sig: str) -> str:
        """Choose option `idx` of the menu in an agent's terminal, as Command Center showed it (`sig`): move the
        highlight there with the arrow keys, check it got there, then press Enter. Refuses if the menu changed."""
        a = self.find_agent(label)
        if a.label not in self.blocked:
            raise ValueError(f"{agent_name(a.label)} isn't waiting in its terminal any more.")
        info = self.read_prompt(a)
        with self.lock:
            self.blocked_info[a.label] = info
        if not info["options"] or info["sig"] != sig:
            raise ValueError("What its terminal asks has changed. The request now shows what it asks.")
        if not 0 <= idx < len(info["options"]):
            raise ValueError("No such option.")
        step = "down" if idx > info["cursor"] else "up"
        for _ in range(abs(idx - info["cursor"])):
            herdr("agent", "send-keys", a.name, step)
            time.sleep(0.15)
        if idx != info["cursor"]:
            time.sleep(0.5)
            now = parse_terminal_prompt(agent_read_tail(a.name, 40))
            if now["options"] != info["options"] or now["cursor"] != idx:
                raise ValueError("Its terminal didn't move to that option, so nothing was chosen. Open its terminal "
                                 "to answer there.")
        herdr("agent", "send-keys", a.name, "enter")
        choice = info["options"][idx]
        self.ev(f"you chose “{choice}” in {a.label}'s terminal")
        time.sleep(1.5)
        try:
            still = agent_status(herdr("agent", "get", a.name)) == "blocked"
        except HerdrError:
            still = False
        if still:
            with self.lock:
                self.blocked_info[a.label] = dict(self.blocked_info.get(a.label) or {}, read=0)  # read it again soon
            self.mark_blocked(a, True)
        else:
            self.mark_blocked(a, False)
        return f"Chose “{choice}”."

    TRUST_QUESTION = "Do you trust the contents of this project?"

    def answer_trust(self, a: Agent) -> bool:
        """Say yes when an Antigravity agent asks whether to trust the folder it started in, if that folder is inside
        the project (Sloop made it, or it's the project) and you aren't typing to it. True if it was answered."""
        if a.kind != "agy" or not self.in_project(a.cwd) or self.held(a):
            return False
        with self.trust_lock:  # settle() and blocked_watch() may both see the question: answer it once
            if time.time() - self.trust_answered.get(a.id, 0) < 10:  # the other one just did
                return True
            text = agent_read_tail(a.name, 40)
            flat = re.sub(r"\s", "", text)  # a long path may wrap on screen
            if (self.TRUST_QUESTION not in text
                    or not any(re.sub(r"\s", "", f) in flat for f in cfg.folder_forms(a.cwd))
                    or not re.search(r"(?m)^\s*>\s*Yes, I trust this folder", text)):
                return False
            cfg.trust_folder("agy", a.cwd)
            try:
                herdr("agent", "send-keys", a.name, "enter")
            except HerdrError as e:
                self.ev(f"{a.label}: couldn't answer Antigravity's folder-trust question ({e.code or e})")
                return False
            self.ev(f"{a.label}: told Antigravity to trust {rel(a.cwd, self.repo)}, the folder it works in")
            self.trust_answered[a.id] = time.time()
            time.sleep(2)  # its screen moves on before anyone reads it again
        return True

    def in_project(self, folder) -> bool:
        """True for the project's folder or one inside it (a team's or a swarm explorer's worktree)."""
        try:
            Path(folder).resolve().relative_to(self.repo.resolve())
            return True
        except (OSError, ValueError):
            return False

    BLOCKED_POLL_SEC = 20

    def blocked_watch(self) -> None:
        """Every BLOCKED_POLL_SEC, ask herdr which of this loop's agents are blocked, including ones the loop isn't
        waiting on right now (a swarm explorer left at a question while its team is at a checkpoint, say), so each
        shows as a request and notifies once, and comes off the list when it's cleared."""
        while not self.exiting.wait(self.BLOCKED_POLL_SEC):
            try:
                found = ((herdr("agent", "list").get("result") or {}).get("agents")) or []
            except HerdrError:
                continue
            status = {x.get("name"): x.get("agent_status") for x in found if isinstance(x, dict) and x.get("name")}
            for a in list(self.agents.values()):
                try:
                    if status.get(a.name) == "blocked":
                        if not self.answer_trust(a):
                            self.mark_blocked(a, True)
                    else:
                        self.mark_blocked(a, False)
                except Exception as e:  # one agent's trouble mustn't stop the watch
                    cfg.log.warning("blocked_watch %s: %s", a.label, e)

    # ── the human typing in an agent's terminal (the app sends holds) ──
    def held(self, a: Agent) -> bool:
        with self.lock:
            until = self.holds.get(a.id)
            if until is None:
                return False
            if until and time.time() > until:
                self.holds.pop(a.id, None)
                return False
            return True

    def hold_left(self, a: Agent):
        """None (not held), 'pinned' (until released), or seconds left."""
        if not self.held(a):
            return None
        until = self.holds.get(a.id)
        return "pinned" if not until else max(0, int(until - time.time()))

    def wait_hold(self, a: Agent) -> None:
        """Don't type a loop task into an agent while the human is typing to it."""
        if not self.held(a):
            return
        prev = a.activity
        a.set("held while you type to it")
        self.ev(f"{a.label}: holding its next task while you type in its terminal")
        while self.held(a) and not self.exiting.is_set():
            self._check_deck_cancel()
            time.sleep(0.5)
        self.ev(f"{a.label}: back with the loop")
        a.set(prev)
        self.settle(a)  # it may still be answering what the human typed

    def prompt_and_wait(self, a: Agent, text: str) -> None:
        self.wait_hold(a)
        reporting = threading.current_thread() is self.deck_thread
        if reporting:
            with self.lock:
                self._check_deck_cancel()
                self.deck_target = a
        try:
            self._send_prompt(a, text)
        finally:
            if reporting:
                with self.lock:
                    self.deck_target = None
                self._check_deck_cancel()

    def _send_prompt(self, a: Agent, text: str) -> None:
        for _ in range(20):
            self._check_deck_cancel()
            try:
                resp = herdr("agent", "prompt", a.name, text, "--wait", "--timeout", str(cfg.CHUNK_MS))
                if agent_status(resp) in ("idle", "done"):
                    return
                break
            except HerdrError as e:
                if e.code == "agent_blocked":  # not sent: the human clears it, then we resend
                    self.settle(a)
                    continue
                break  # still working (timeout) or stalled: wait it out, then check the output
        self.settle(a)

    def clear_context(self, a: Agent) -> bool:
        cmd = (cfg.CLEAR_COMMAND.get(a.kind) or "").strip()
        if not cmd:
            return False
        self.wait_hold(a)
        try:
            herdr("agent", "prompt", a.name, cmd)
            time.sleep(cfg.CLEAR_WAIT_SEC)
            self.ev(f"reset {a.label}'s context")
            return True
        except HerdrError as e:
            self.ev(f"couldn't reset {a.label}'s context ({e.code or e})")
            return False

    def compact_supported(self, kind: str) -> bool:
        return bool((cfg.COMPACT_COMMAND.get(kind) or "").strip())

    def _coder_compaction_healthy(self, a: Agent, ast: dict) -> bool:
        """True when automatic coder compaction is enabled, supported by the provider, and not currently failing."""
        return bool(
            cfg.CODER_COMPACT_TURNS
            and self.compact_supported(a.kind)
            and ast.get("compact_status") != "failed"
        )

    def compact_context(self, a: Agent) -> bool:
        cmd = (cfg.COMPACT_COMMAND.get(a.kind) or "").strip()
        if not cmd:
            self.ev(f"compaction unsupported for {a.label} ({a.kind})")
            return False
        self.wait_hold(a)
        try:
            resp = herdr("agent", "prompt", a.name, cmd, "--wait", "--timeout", str(cfg.CHUNK_MS))
            st = agent_status(resp)
            if st and st not in ("idle", "done"):
                self.settle(a)
            elif not st and cfg.COMPACT_WAIT_SEC > 0:
                time.sleep(cfg.COMPACT_WAIT_SEC)
            self.ev(f"compacted {a.label}'s context")
            return True
        except HerdrError as e:
            self.ev(f"couldn't compact {a.label}'s context ({e.code or e})")
            return False

    def turn(self, a: Agent, card: Path, make_card, check, fix_msg: str, label: str, default=None, keep=False,
             headless: bool = False, resume_out: Path = None):
        """Run one task card. `check()` returns the result or None. Returns (result, malformed).
        Sets `self._last_turn_meta[a.id]` with elapsed seconds and diagnostic tail when a turn fails."""
        r = check()
        if r is not None:
            return r, False
        t0 = time.time()
        diag_tail = ""
        with a.lock:
            if resume_out is not None and not headless:
                a.set(f"reconnecting for {label}")
                try:
                    self.settle(a)
                    self.wait_hold(a)
                finally:
                    a.set("idle")
            elif not headless:
                self.settle(a)  # never type into a busy agent
            r = check()
            if r is not None:  # it was still finishing this when we (re)started
                return r, False
            try:
                cfg.reload_if_changed()
            except Exception:
                pass
            why = "" if headless or keep else self.settings_changed(a)  # keep: a follow-up needs this context
            if why:
                self.ev(f"{a.label}: {why}; restarting it before {label}")
                self.respawn_agent(a)
            ast = self.st["agents"][a.id]
            # Clear stale compaction failure state if the provider changed.
            if ast.get("compact_kind") and ast.get("compact_kind") != a.kind:
                with self.lock:
                    ast["compact_status"] = None
                    ast["compact_cooldown"] = 0
                    ast["compact_kind"] = a.kind
                    self.save()
            # The interrupted step already went through context rotation. Defer new resets to the next task.
            if resume_out is not None:
                keep = True
            prev_turns = int(ast.get("turns", 0) or 0)
            tsr = int(ast.get("turns_since_reset", prev_turns) or 0)
            tsc = int(ast.get("turns_since_compact", tsr) or 0)
            fresh = (ast.get("fresh", True) and not keep) or headless
            one_shot_compact = bool(ast.get("compact"))
            explicit_compact = bool(ast.get("compact_explicit"))
            do_compact = False
            compact_unsupported_now = False
            compact_cooled_now = False
            if not headless and not keep and prev_turns > 0:
                if not fresh:
                    if a.role == "coder" and cfg.CODER_RESET_TURNS:
                        # Defer routine mid-directive hard resets when compaction is healthy, up to 2x ceiling.
                        hard_limit = (2 * cfg.CODER_RESET_TURNS
                                      if self._coder_compaction_healthy(a, ast)
                                      else cfg.CODER_RESET_TURNS)
                        if tsr >= hard_limit:
                            fresh = True
                    elif a.role in cfg.REVIEW_ROLES and _reviewer_reset_due(ast, boundary=False):
                        fresh = True
                if not fresh:
                    threshold_compact = bool(
                        a.role == "coder" and cfg.CODER_COMPACT_TURNS and tsc >= cfg.CODER_COMPACT_TURNS
                    )
                    if one_shot_compact or explicit_compact or threshold_compact:
                        if not self.compact_supported(a.kind):
                            compact_unsupported_now = True
                        elif int(ast.get("compact_cooldown", 0) or 0) > 0 and not explicit_compact:
                            compact_cooled_now = True
                        else:
                            do_compact = True
            cleared = False
            compacted = False
            compact_failed_now = False
            if not headless and prev_turns > 0:
                if fresh:
                    cleared = self.clear_context(a)
                elif compact_unsupported_now:
                    if ast.get("compact_status") != "unsupported" or one_shot_compact or explicit_compact:
                        self.ev(f"compaction unsupported for {a.label} ({a.kind}); keeping normal hard resets")
                elif do_compact:
                    compacted = self.compact_context(a)
                    if not compacted:
                        compact_failed_now = True
                        self.ev(f"{a.label}: compaction failed; skipping automatic retries for 2 turns")
            self.refresh_rules()
            if a.team:
                if a.role in ("explorer", "synthesizer"):
                    dst = a.cwd / cfg.LOOP
                    dst.mkdir(parents=True, exist_ok=True)
                    for name in cfg.SHARED_FILES:
                        s, d = self.p.root / name, dst / name
                        if s.exists() and mtime(s) > mtime(d):
                            shutil.copy2(s, d)
                else:
                    self.mirror_shared(a.team)
            if resume_out is not None:
                label = f"resuming {label}"
                prompt = self.step_resume_prompt(a, card, resume_out)
                r = check()  # a late report can arrive during the checkout scan
                if r is not None:
                    return r, False
            else:
                card.parent.mkdir(parents=True, exist_ok=True)
                with self.lock:
                    if cleared or (fresh and prev_turns == 0):
                        ast["turns_since_reset"] = 0
                        if a.role == "planner":
                            # Only an actual reset starts a new interval. Local replans don't advance it.
                            cp = self.st.get("checkpoint") or {}
                            ast["reset_checkpoint"] = cp.get("id", max(0, len(self.st["checkpoints"]) - 1))
                            self.st["planner_health"]["malformed_streak"].pop("planner", None)
                        ast["turns_since_compact"] = 0
                        ast["compact"] = False
                        ast["compact_status"] = None
                        ast["compact_cooldown"] = 0
                        ast["compact_kind"] = a.kind
                        ast.pop("compact_explicit", None)
                    elif compacted:
                        ast["turns_since_compact"] = 0
                        ast["compact"] = False
                        ast["compact_status"] = "ok"
                        ast["compact_cooldown"] = 0
                        ast["compact_kind"] = a.kind
                        ast.pop("compact_explicit", None)
                    elif compact_failed_now:
                        ast["compact"] = False
                        ast["compact_status"] = "failed"
                        ast["compact_cooldown"] = 2
                        ast["compact_kind"] = a.kind
                        ast.pop("compact_explicit", None)
                    elif compact_unsupported_now:
                        ast["compact"] = False
                        ast["compact_status"] = "unsupported"
                        ast["compact_cooldown"] = 0
                        ast["compact_kind"] = a.kind
                        ast.pop("compact_explicit", None)
                    elif compact_cooled_now:
                        ast["compact"] = False
                        ast.pop("compact_explicit", None)
                    card.write_text(make_card(fresh))
                    skills.card_written(self, a)
                    self.save()
                prompt = f"New task: read `{self.R(a, card)}` and do exactly what it says."
            a.set(label + (" (headless)" if headless else ""))
            self.ev(f"{a.label}: {label}" + (" [headless]" if headless else ""))
            try:
                if headless:
                    hspec = self.role_spec(a.role)
                    hkind = hspec.get("kind") or a.kind
                    hargs = list(hspec.get("args") or [])
                    if hkind != a.kind:
                        a.kind = hkind
                        with self.lock:
                            ast["kind"] = hkind
                            self.save()
                    rc, diag_tail, _ = run_headless_turn(hkind, hargs, a.cwd, prompt)
                    r = check()
                    if r is None and fix_msg and rc == 0:
                        self.ev(f"{a.label}: output missing or malformed; asking it to fix it")
                        rc, diag_tail, _ = run_headless_turn(hkind, hargs, a.cwd, fix_msg)
                        r = check()
                else:
                    self.prompt_and_wait(a, prompt)
                    r = check()
                    if r is None and fix_msg:
                        self.ev(f"{a.label}: output missing or malformed; asking it to fix it")
                        self.prompt_and_wait(a, fix_msg)
                        r = check()
            finally:
                a.set("idle")
            elapsed = time.time() - t0
            with self.lock:
                p_turns = int(ast.get("turns", 0) or 0)
                p_tsr = int(ast.get("turns_since_reset", p_turns) or 0)
                p_tsc = int(ast.get("turns_since_compact", p_tsr) or 0)
                if not keep:
                    ast["fresh"] = False
                ast["turns"] = p_turns + 1
                ast["turns_since_reset"] = p_tsr + 1
                ast["turns_since_compact"] = p_tsc + 1
                if r is not None and not compact_failed_now:
                    cd = int(ast.get("compact_cooldown", 0) or 0)
                    if cd > 0:
                        ast["compact_cooldown"] = cd - 1
                self.save()
        if r is None:
            if not headless and not diag_tail:
                diag_tail = agent_read_tail(a.name, 25)
            setattr(self, "_last_turn_meta", getattr(self, "_last_turn_meta", {}))
            self._last_turn_meta[a.id] = {
                "elapsed": elapsed,
                "fast_crash": elapsed < cfg.FAST_CRASH_SEC,
                "tail": diag_tail,
                "headless": headless,
            }
            return default, True
        return r, False

    def marker_turn(self, a: Agent, card: Path, make_card, out: Path, key: str, default: str, label: str,
                    fail_closed: bool = False, headless: bool = False, resume: bool = False):
        fix = (f"Your file `{self.R(a, out)}` is missing, or its last line isn't a valid marker. Write or fix it as "
               f"your task card `{self.R(a, card)}` says. Its last line must be exactly one of: {marker_options(key)}")
        (v, det), bad = self.turn(a, card, make_card, lambda: read_marker(out, key), fix, label,
                                  (default, ""), headless=headless, resume_out=out if resume else None)
        if bad:
            if fail_closed:
                self.ev(f"{a.label}: no valid {key} marker — fail-closed (awaiting human decision)")
            else:
                self.ev(f"{a.label}: still no valid marker; continuing as {key}: {default}")
        else:
            self.scan_orders(out, a)
        self.note_malformed(a, bad)
        return v, det, bad

    def review_turn(self, a: Agent, card: Path, make_card, out: Path, key: str, label: str, scope: str,
                    step=None, checkpoint=None):
        """Fail-closed review turn. Never defaults a missing/crashed review to OK/ON_TRACK:
        pauses this review, captures terminal/CLI diagnostics, notifies the human, and waits for
        Retry, Restart agent, or explicit Proceed single-reviewed once (or direct fix of `out`)."""
        headless = bool(cfg.HEADLESS_REVIEWERS and a.role in cfg.REVIEW_ROLES)
        missing_val = "SKIPPED" if key == "VERDICT" else "UNAVAILABLE"
        resume = scope in ("step", "refactor") and card.is_file()
        while True:
            v, det, bad = self.marker_turn(a, card, make_card, out, key, missing_val, label,
                                           fail_closed=True, headless=headless, resume=resume)
            resume = False  # an explicit retry requests a fresh review
            if not bad:
                return v, det, False
            meta = getattr(self, "_last_turn_meta", {}).get(a.id, {})
            elapsed = round(float(meta.get("elapsed") or 0.0), 1)
            fast_crash = bool(meta.get("fast_crash"))
            tail = str(meta.get("tail") or "").strip()[:3000]
            with self.lock:
                self.st["review_error_seq"] = self.st.get("review_error_seq", 0) + 1
                eid = f"re{self.st['review_error_seq']}"
                err = {
                    "id": eid,
                    "agent": a.label,
                    "agent_name": a.name,
                    "kind": a.kind,
                    "role": a.role,
                    "team": a.team,
                    "scope": scope,
                    "step": step,
                    "checkpoint": checkpoint,
                    "file": rel(out, self.repo),
                    "key": key,
                    "elapsed": elapsed,
                    "fast_crash": fast_crash,
                    "headless": headless,
                    "tail": tail,
                    "since": time.time(),
                }
                self.st.setdefault("review_errors", []).append(err)
                self.review_resolutions[eid] = queue.Queue()
                self.save()
            flagged = time.time()
            crash_hint = f" (exited in {elapsed}s — possible CLI/auth/quota outage)" if fast_crash else ""
            self.alert(f"{a.label} failed to produce a valid {scope} review ({eid}){crash_hint}. "
                       f"Open {cfg.APP_TITLE} to Retry, Restart agent, or Proceed single-reviewed once.")
            a.set("review failed — waiting for you")
            action = None
            try:
                while True:
                    try:
                        action = self.review_resolutions[eid].get(timeout=1)
                        break
                    except queue.Empty:
                        pass
                    if self.stop_req.is_set():
                        raise StopLoop("stop requested while review outage awaits you")
                    # Also allow direct resolution in the agent's terminal
                    m = read_marker(out, key, since=flagged)
                    if m and mtime(out) > flagged + 1:
                        self.ev(f"{eid}: {a.label} review resolved directly in terminal")
                        return m[0], m[1], False
            finally:
                a.set("idle")
                with self.lock:
                    self.st["review_errors"] = [x for x in self.st.get("review_errors", []) if x["id"] != eid]
                    self.review_resolutions.pop(eid, None)
                    self.save()
            act = (action or {}).get("action", "retry")
            if act == "skip":
                self.ev(f"{eid}: human chose to proceed single-reviewed ({a.label} -> {missing_val})")
                return missing_val, "human skipped failed review", True
            if act == "respawn" and not headless:
                try:
                    self.respawn_agent(a)
                except (HerdrError, RuntimeError) as e:
                    self.ev(f"{eid}: respawn of {a.label} failed ({e}); retrying anyway")
            else:
                with self.lock:
                    self.st["agents"][a.id]["fresh"] = True
                    self.save()
                self.ev(f"{eid}: retrying {a.label} review with fresh context")

    def resolve_review_error(self, eid: str, action: str) -> str:
        """Handle human decision for a fail-closed review outage: retry | respawn | skip."""
        with self.lock:
            errs = self.st.get("review_errors", [])
            if not errs:
                raise ValueError("no failed review is waiting for you")
            e = next((x for x in errs if x["id"].lower() == eid.lower()), None) if eid else errs[0]
            if e and e["scope"] == "refactor" and action == "skip":
                raise ValueError("a refactor requires both reviews")
            if not e:
                raise ValueError(f"no open review error {eid} (open: {', '.join(x['id'] for x in errs)})")
            q = self.review_resolutions.get(e["id"])
            if not q:
                raise ValueError(f"review error {e['id']} is no longer waiting")
            q.put({"action": action})
        labels = {"retry": f"Retrying {e['agent']}'s review ({e['id']}).",
                  "respawn": f"Restarting {e['agent']} and retrying its review ({e['id']}).",
                  "skip": f"Proceeding single-reviewed once (skipping {e['agent']} on {e['id']})."}
        return labels.get(action, "OK.")

    def followup(self, a: Agent, text: str) -> None:
        with a.lock:
            self.settle(a)
            a.set("following up")
            try:
                self.prompt_and_wait(a, text)
            finally:
                a.set("idle")

    def note_malformed(self, a: Agent, bad: bool) -> None:
        with self.lock:
            h = self.team(a.team)["health"] if a.team else self.st["planner_health"]
            if bad:
                h["malformed_streak"][a.role] = h["malformed_streak"].get(a.role, 0) + 1
                h["malformed_since_cp"][a.role] = h["malformed_since_cp"].get(a.role, 0) + 1
            else:
                h["malformed_streak"][a.role] = 0
            if (a.role == "planner" and bad and cfg.TRIGGER_MALFORMED_STREAK
                    and h["malformed_streak"][a.role] >= cfg.TRIGGER_MALFORMED_STREAK):
                self.st["agents"][a.id].update(fresh=True, compact=False)
                self.ev("Planner produced repeated unusable reports. Starting fresh on its next task.")
                self.save()

    # ── the human: questions ──
    def wait_for_human(self, a: Agent, reason: str, out: Path, key):
        """Show a question to the human and wait. Returns the reply text, or None if the agent's file was
        resolved directly (the human talked to the agent in its pane)."""
        report = read_text(out).strip()
        question = (strip_markers(section(report, "Question for the human")) or reason)[:8000]
        rw = rewrite_request_plain(
            self.repo, question, kind="question", about=self.request_about(a, out),
            is_stopped=lambda: self.stop_req.is_set() or self.exiting.is_set(),
        )
        plain_q = rw["text"][:8000] if rw.get("rewritten") else ""
        with self.lock:
            self.st["q_seq"] += 1
            qid = f"q{self.st['q_seq']}"
            entry = {"id": qid, "agent": a.label, "reason": reason, "question": question,
                     "file": rel(out, self.repo), "since": time.time(), "thread": []}
            if a.team and key in ("STATUS", "VERDICT") and re.search(
                    rf"(?m)^QUESTION_SCOPE: TEAM[ \t]*\n{key}: NEEDS_HUMAN(?::[^\n]*)?\Z", report):
                entry["scope"] = "team"
            if plain_q:
                entry["plain_question"] = plain_q
            self.st["pending"].append(entry)
            self.replies[qid] = queue.Queue()
            self.save()
        flagged = time.time()
        self.feed_add({"kind": "question", "id": qid, "agent": a.label, "team": a.team, "reason": reason,
                       "question": question[:8000], "workstream": self.team(a.team).get("workstream") if a.team else None,
                       "milestone": self.team(a.team).get("milestone") if a.team else None})
        end = "" if reason.rstrip().endswith((".", "?", "!")) else "."
        self.alert(f"{a.label} needs you ({qid}): {reason.rstrip()}{end} Answer it in the {cfg.APP_TITLE} app, or talk "
                   f"to '{a.name}' directly.")
        self.say_convo(a.label, f"Question {qid}:\n\n{question}", kind="question", qid=qid)
        a.set("waiting for you")
        try:
            while True:
                try:
                    return self.replies[qid].get(timeout=1)
                except queue.Empty:
                    pass
                if self.stop_req.is_set():
                    raise StopLoop("stop requested while waiting for you")
                if key:
                    m = read_marker(out, key, since=flagged)
                    if m and m[0] != "NEEDS_HUMAN" and mtime(out) > flagged + 1:
                        self.ev(f"{qid} resolved directly with {a.label}")
                        return None
        finally:
            a.set("idle")
            with self.lock:
                self.st["pending"] = [q for q in self.st["pending"] if q["id"] != qid]
                self.replies.pop(qid, None)
                self.save()

    def request_about(self, a: Agent, out: Path) -> str:
        """For a team's question: who asks, what the team is working on, its report for this step, and the human's
        last answers to it, so the plain rewrite can say what happened. Empty for the planner."""
        if not a.team or a.team not in self.st["teams"]:
            return ""
        t = self.team(a.team)
        L = [f"Asked by {agent_name(a.label)}."]
        pl = directive_plain(self.p.root, t.get("directive"), a.team)
        if pl:
            L.append(f"The team's current work, in the planner's plain words: {pl['title']}. {pl.get('summary', '')}".strip())
        elif t.get("workstream"):
            L.append(f"The team's current workstream: {t['workstream']}.")
        ms = next((m for m in self.milestones() if m["id"] == t.get("milestone")), None) if self.record_on() else None
        if ms:
            L.append(f"It works toward milestone {ms['id']}: {ms['title']}.")
        rep = strip_markers(section(read_text(out), "For the human")).strip()
        if rep:
            L += ["", "Its report for this step, for the human:", rep[:2500]]
        asked, answers = {}, []
        for e in jsonl_dicts(self.p.feed):
            if e.get("agent") == a.label and e.get("kind") == "question":
                asked[e.get("id")] = e
            elif e.get("agent") == a.label and e.get("kind") == "answer" and e.get("id") in asked:
                answers.append((asked[e["id"]], e))
        if answers:
            L += ["", "Its last questions to the human, and the human's answers (the newest last):"]
            for q, ans in answers[-2:]:
                L.append(f"- It asked: {clip_words(q.get('reason') or q.get('question') or '', 400)}\n"
                         f"  The human answered: {clip_words(ans.get('answer') or '', 600)}")
        return "\n".join(L)

    def answer(self, qid, text: str) -> str:
        with self.lock:
            pend = self.st["pending"]
            if not pend:
                raise ValueError("no one is waiting for an answer")
            q = next((x for x in pend if x["id"] == qid), None) if qid else pend[0]
            if not q:
                raise ValueError(f"no open question {qid} (open: {', '.join(x['id'] for x in pend)})")
            self.replies[q["id"]].put(text)
        self.say_convo("you", f"Answer to {q['id']}: {text}", kind="answer", qid=q["id"])
        self.feed_add({"kind": "answer", "id": q["id"], "agent": q["agent"], "answer": text,
                       "thread": q.get("thread", [])})
        if self.record_on():  # the human's answers become decisions in the record (never truncated)
            team = q["agent"].split("-")[0] if q["agent"] != "planner" else None
            self.hold_record("", [{"do": "decision", "kind": "answer", "qid": q["id"], "agent": q["agent"],
                                   "question": q.get("question", ""), "answer": text,
                                   "milestone": self.team(team).get("milestone") if team in self.st["teams"] else None,
                                   "by": "human", "t": time.time(), "eid": secrets.token_hex(6)}])
        return f"Sent to {q['agent']} ({q['id']})."

    def resolve_human(self, a: Agent, card: Path, out: Path, key: str, value: str, detail: str, default: str):
        while value == "NEEDS_HUMAN":
            reply = self.wait_for_human(a, detail or f"see {rel(out, self.repo)}", out, key)
            if reply is None:
                m = read_marker(out, key)
                return m if m else (default, "")
            sent = time.time()
            self.followup(a, f"The human answered your question: {reply} Continue the task in `{self.R(a, card)}`, "
                             f"then rewrite `{self.R(a, out)}`. Its last line must be one of: {marker_options(key)}")
            m = read_marker(out, key, since=sent)
            if not m:
                # Fail-closed: prompt once more before re-opening the question instead of silently defaulting
                self.ev(f"{a.label}: no valid marker after your answer; prompting it once more")
                sent2 = time.time()
                self.followup(a, f"`{self.R(a, out)}` still has no valid final marker line after the human's answer. "
                                 f"Finish updating `{self.R(a, out)}` and end its LAST line with exactly one of: "
                                 f"{marker_options(key)}")
                m = read_marker(out, key, since=sent2)
            if not m:
                self.ev(f"{a.label}: still no valid marker after your answer; re-opening for you instead of guessing")
                detail = (f"{a.label} didn't update `{rel(out, self.repo)}` with a valid {key} line after your "
                          f"previous answer. Clarify your instruction, or resolve it in its terminal.")
                value = "NEEDS_HUMAN"
                continue
            value, detail = m
            self.scan_orders(out, a)
        return value, detail

    # ── standing orders ──
    def add_order(self, when=None, event=None, then="notify", label="", milestone=None, by="you", replaces=None) -> str:
        if then not in cfg.ORDER_ACTIONS:
            raise ValueError(f"'then' must be one of {', '.join(cfg.ORDER_ACTIONS)}")
        if event and event not in cfg.ORDER_EVENTS:
            raise ValueError(f"'event' must be one of {', '.join(cfg.ORDER_EVENTS)}")
        if not (when or event):
            raise ValueError("an order needs a 'when' condition or an 'event'")
        if event == "milestone_done":
            milestone = str(milestone or "").strip().upper()
            if not any(m["id"] == milestone for m in self.milestones()):
                raise ValueError(f"no milestone {milestone or '(none given)'} in the project record")
        with self.lock:
            old = None
            if replaces:
                old = next((x for x in self.st["orders"] if x["id"].lower() == str(replaces).lower() and x["active"]),
                           None)
                if not old:
                    raise ValueError(f"no active order {replaces} to replace")
            self.st["order_seq"] += 1
            oid = f"O{self.st['order_seq']}"
            o = {"id": oid, "when": when, "event": event, "then": then, "label": label, "active": True,
                 "created": time.time(), "by": by}
            if event == "milestone_done":
                o["milestone"] = milestone
            if old:
                old["active"], old["replaced_by"], o["replaces"] = False, oid, old["id"]
                old["cancelled"] = {"t": time.time(), "by": by}
            self.st["orders"].append(o)
            self.save()
        self.ev(f"standing order {oid}: {self.order_text(o)}" + (f" (replaces {old['id']})" if old else ""))
        return oid

    def order_text(self, o: dict) -> str:
        head = f"when {o['when']}" if o.get("when") else \
            cfg.EVENT_TEXT.get(o["event"], "at the " + o["event"].replace("_", " ")).format(m=o.get("milestone", "?"))
        return head + f" → {o['then']}"

    def orders_block(self) -> list:
        conds = [o for o in self.st["orders"] if o["active"] and o.get("when")]
        if not conds:
            return []
        return (["## Standing orders from the human",
                 "If your evidence shows one of these conditions is now met, add a line "
                 "`ORDER_MET: <id>: <one-line evidence>` just above your marker line. Only when you're confident."]
                + [f"- **{o['id']}**: {self.order_text(o)}" for o in conds] + [""])

    def scan_orders(self, path: Path, a: Agent) -> None:
        for oid, why in re.findall(r"ORDER_MET\s*:\s*(O\d+)\s*:?\s*(.*)", read_text(path).replace("`", "")):
            self.fire_order(oid, f"{a.label}: {why.strip()}")

    def fire_event(self, event: str, why: str = "") -> None:
        for o in list(self.st["orders"]):
            if o["active"] and o.get("event") == event:
                self.fire_order(o["id"], why or {"step_done": "a step finished", "next_checkpoint": "a checkpoint ran",
                                                 "directive_done": "a team finished its directive"}.get(event, event))

    def fire_order(self, oid: str, why: str) -> None:
        with self.lock:
            o = next((x for x in self.st["orders"] if x["id"] == oid and x["active"]), None)
            if not o:
                return
            o["active"] = False
            o["fired"] = {"t": time.time(), "why": why}
            self.save()
        self.alert(f"standing order {oid} ({self.order_text(o)}) fired: {why}")
        self.say_convo("loop", f"Standing order {oid} fired ({self.order_text(o)}): {why}", kind="order")
        self.feed_add({"kind": "order_fired", "id": oid, "text": self.order_text(o), "why": why})
        self.do_action(o["then"], f"standing order {oid}")

    def do_action(self, what: str, why: str) -> str:
        if what == "stop":
            self.stop_req.set()
            return "stopping after the current turns"
        if what == "pause":
            with self.lock:
                self.st["paused"] = True
                self.save()
            return "pausing after the current turns"
        if what == "checkpoint":
            self.request_checkpoint(why)
            return "a checkpoint will run after the teams' current steps"
        return "noted"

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
        return self.p.milestones.exists()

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
        return {f["id"]: f for f in jsonl_dicts(self.p.findings) if f.get("id") and f.get("milestone")}

    def pending_record(self) -> list:
        try:
            return json.loads(self.p.pending.read_text()).get("events", [])
        except (OSError, json.JSONDecodeError, AttributeError):
            return []

    def hold_record(self, src: str, changes: list) -> None:
        with self.lock:
            kept = [e for e in self.pending_record() if not (src and e.get("src") == src)]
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
                       proposers: dict = None, capabilities: set = frozenset()):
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
        if "milestone" in c and c["milestone"] not in milestones:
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
        if key == "FINDING_CLAIMS":
            unknown = [x for x in c["claims"] if x not in claims]
            if unknown:
                return f"there's no claim {', '.join(unknown)}"
        if key == "CLAIM_EVIDENCE":
            c["kind"] = self.evidence_kind(c["ref"], a.cwd)
            if not c["kind"]:
                return "evidence must be a result id from the experiment registry, a file path, or a commit"
        return None

    def projected_record_state(self, held: list, extra: list = ()):
        """Projected (milestones, checks_by_mid, claims_by_id) after applying `held` and `extra` record changes."""
        ms_text = read_text(self.p.milestones)
        progress = load_json(self.p.progress, {})
        checks = {
            mid: {k: v.get("state", "open") for k, v in (info.get("checks") or {}).items() if isinstance(v, dict)}
            for mid, info in progress.items() if isinstance(info, dict)
        }
        claims = {
            cid: {"milestone": cl.get("milestone", ""), "status": cl.get("status", "proposed")}
            for cid, cl in self.load_claims().items()
        }
        for c in sorted(held, key=lambda x: x.get("t", 0)) + list(extra):
            do = c.get("do")
            if do == "milestones_replace":
                txt = c.get("text", "")
                if txt and not milestones_problem(txt):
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
            elif do == "claim_new":
                claims[c["claim"]] = {"milestone": c["milestone"], "status": "proposed"}
            elif do == "claim_status":
                if c["claim"] in claims:
                    claims[c["claim"]]["status"] = c["status"]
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
        if not any(cl.get("status") == "supported" for _, cl in m_claims):
            blockers.append(
                f"no supported claim on {mid} — the science reviewer must mark supporting claims supported first, "
                f"or mark {mid} dropped if no longer pursued"
            )
        if not blockers:
            return None
        return f"cannot mark {mid} done yet: " + "; ".join(blockers)

    def unfinished_milestones(self) -> list:
        """Milestones whose projected status (including pending changes) is not done or dropped."""
        if not self.record_on():
            return []
        proj_ms, _, _ = self.projected_record_state(self.pending_record())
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
        ok = []
        for c in changes:
            why = self.record_problem(a, c, milestones, claims, findings, proposers, capabilities)
            if why:
                problems.append((c["line"], why))
                continue
            if c["do"] == "claim_new":
                claims.add(c["claim"])
                proposers[c["claim"]] = a.label
            elif c["do"] == "finding_set":
                findings.add(c["finding"])
            ok.append(dict(c, by=a.label, role=a.role, src=src, t=time.time(), eid=secrets.token_hex(6), **where))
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

    def scan_record(self, a: Agent, out: Path, where: dict) -> None:
        if not self.record_on():
            return
        src = rel(out, self.repo)
        changes, problems = self.check_record(a, read_text(out), src, where)
        if problems:
            self.ev(f"{a.label}: {len(problems)} record line(s) with problems; asking it to fix them")
            if not (cfg.HEADLESS_REVIEWERS and a.role in cfg.REVIEW_ROLES):
                self.followup(a, f"Some record lines in `{self.R(a, out)}` have problems: "
                              + "; ".join(f"`{line}` ({why})" for line, why in problems)
                              + ". Fix or remove those lines (formats under \"The project record\" in PROTOCOL.md). Keep "
                                "the rest of the file as it is, including its last line. Then stop.")
                changes, problems = self.check_record(a, read_text(out), src, where)
            for line, why in problems:
                self.ev(f"{a.label}: dropped a record line ({why}): {line[:160]}")
        self.hold_record(src, changes)
        if changes:
            self.ev(f"{a.label}: {len(changes)} record change(s) held for the next checkpoint")

    def apply_change(self, c: dict, claims: dict, ms_text: str, decisions: list, progress: dict,
                     findings: dict = None) -> str:
        findings = {} if findings is None else findings
        do = c["do"]
        stamp = {"by": c.get("by", "human"), "t": c.get("t", time.time())}
        stamp.update({k: c[k] for k in ("team", "step", "checkpoint") if c.get(k) is not None})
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
                                               **({"shows": c["shows"]} if c.get("shows") else {})))
                elif c.get("shows"):
                    old["shows"] = c["shows"]
            else:
                cl["status"] = c["status"]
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
            prob = milestones_problem(c["text"])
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
            ms_text = new
            decisions.append(dict(stamp, kind="milestones_changed", proposal=c.get("proposal", ""), why=c.get("why", "")))
        elif do == "decision":
            decisions.append(dict(stamp, **{k: c[k] for k in ("kind", "qid", "agent", "question", "answer",
                                                               "milestone", "proposal", "why") if k in c}))
        else:
            raise ValueError(f"unknown change '{do}'")
        return ms_text

    def apply_record(self, k: int) -> list:
        with self.lock:
            changes = sorted(self.pending_record(), key=lambda c: c.get("t", 0))
        if not self.record_on() and not any(c.get("do") == "milestones_replace" for c in changes):
            return []
        claims, ms_old, goals_old = self.load_claims(), read_text(self.p.milestones), read_text(self.p.objective)
        caps_old = read_text(self.p.capabilities)
        ms_text, goals, caps_text, decisions, skipped = ms_old, goals_old, caps_old, [], []
        progress = load_json(self.p.progress, {})
        progress_old = json.dumps(progress, sort_keys=True)
        findings = self.load_findings()
        findings_old = json.dumps(findings, sort_keys=True)
        for c in changes:
            try:
                if c.get("do") == "goals_replace":
                    goals = c["text"]
                    decisions.append({"by": c.get("by", "human"), "t": c.get("t", time.time()), "kind": "goals_changed",
                                      "why": c.get("why", "")})
                    continue
                if c.get("do") == "capabilities_replace":
                    cprob = capabilities_problem(c.get("text", ""))
                    if cprob:
                        raise ValueError(f"the capabilities can't be used: {cprob}")
                    caps_text = c.get("text", "")
                    decisions.append({"by": c.get("by", "human"), "t": c.get("t", time.time()),
                                      "kind": "capabilities_changed", "why": c.get("why", "")})
                    continue
                if c.get("do") == "capability_status":
                    caps_text = set_capability_status(caps_text, c["capability"], c["status"])
                    stamp = {"by": c.get("by", "planner"), "t": c.get("t", time.time())}
                    stamp.update({k: c[k] for k in ("team", "step", "checkpoint") if c.get(k) is not None})
                    decisions.append(dict(stamp, kind="capability_status", capability=c["capability"],
                                          status=c["status"], why=c.get("why", "")))
                    continue
                if c.get("do") == "capability_approach":
                    caps_text = set_capability_field(caps_text, c["capability"], "Approach", c["text"])
                    continue
                ms_text = self.apply_change(c, claims, ms_text, decisions, progress, findings)
            except (ValueError, KeyError) as e:
                skipped.append(f"{c.get('line') or c.get('do')}: {e}")
        self.p.record.mkdir(exist_ok=True)
        if changes:
            self.p.claims.write_text("".join(json.dumps(c) + "\n" for c in claims.values()))
        if ms_text != ms_old:
            self.p.milestones.write_text(ms_text)
        if goals != goals_old:
            self.p.objective.write_text(goals)
        if caps_text != caps_old:
            if caps_text.strip():
                self.p.capabilities.write_text(caps_text.strip() + "\n")
            elif self.p.capabilities.exists():
                self.p.capabilities.unlink()
        if json.dumps(progress, sort_keys=True) != progress_old:
            save_json(self.p.progress, progress)
        if json.dumps(findings, sort_keys=True) != findings_old:
            self.p.findings.write_text("".join(json.dumps(f) + "\n" for f in findings.values()))
        was = {m["id"]: m.get("status") for m in parse_milestones(ms_old)}
        newly_done = [m["id"] for m in parse_milestones(ms_text) if m.get("status") == "done" and was.get(m["id"]) != "done"]
        self.done_now = newly_done
        if decisions:
            with self.p.decisions.open("a") as f:
                f.writelines(json.dumps(d) + "\n" for d in decisions)
        deck = read_text(self.p.deck)
        if deck.strip() and read_text(self.p.record_deck) != deck:
            self.p.record_deck.parent.mkdir(parents=True, exist_ok=True)
            self.p.record_deck.write_text(deck)
            md_deck = self.p.record_deck.with_name("deck.md")
            if md_deck.exists():
                md_deck.unlink()
        story_txt = read_text(story_file(self.repo))
        rec_story = record_story_file(self.repo)
        if story_txt.strip() and read_text(rec_story) != story_txt:
            rec_story.parent.mkdir(parents=True, exist_ok=True)
            rec_story.write_text(story_txt)
        md = render_claims_md(list(claims.values()), parse_milestones(ms_text), list(findings.values()))
        if read_text(self.p.claims_md) != md:
            self.p.claims_md.write_text(md)
        with self.lock:
            done = {c.get("eid") for c in changes}
            save_json(self.p.pending, {"events": [c for c in self.pending_record() if c.get("eid") not in done]})
        self.p.cp(k).mkdir(parents=True, exist_ok=True)
        save_json(self.p.cp(k) / "record-applied.json", {"changes": changes, "skipped": skipped})
        for s in skipped:
            self.ev(f"record: skipped a change ({s})")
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
        return changes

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
            self.ev(f"couldn't commit the project record: {' '.join(str(e).split())[:200]}")
            return False

    def check_proposal(self, a: Agent, k: int, since: float) -> None:
        f = self.p.cp(k) / "milestones-proposed.md"
        if not self.record_on() or not f.exists() or mtime(f) < since - 1:
            return
        if any(p.get("checkpoint") == k for p in self.st.get("proposals", [])):
            return
        prob = milestones_problem(read_text(f))
        if prob:
            self.followup(a, f"Your proposed milestones in `{self.R(a, f)}` can't be used: {prob}. Fix the file (the "
                             "format of MILESTONES.md: `## M<n>: <title>` sections with Status, Objective and Done when "
                             "lines), then stop.")
            prob = milestones_problem(read_text(f))
            if prob:
                self.ev(f"the planner's milestone proposal was dropped ({prob})")
                return
        why = strip_markers(section(read_text(self.p.cp(k) / "planner.md"), "Milestone proposal"))
        why_txt = why[:3000] or "(no reasons given)"
        rw = rewrite_request_plain(
            self.repo, why_txt, kind="proposal",
            is_stopped=lambda: self.stop_req.is_set() or self.exiting.is_set(),
        ) if why.strip() else {}
        plain_why = rw["text"][:3000] if rw.get("rewritten") else ""
        with self.lock:
            self.st["proposal_seq"] = self.st.get("proposal_seq", 0) + 1
            pid = f"mp{self.st['proposal_seq']}"
            prop = {"id": pid, "checkpoint": k, "status": "pending",
                    "t": time.time(), "why": why_txt,
                    "text": read_text(f), "base": read_text(self.p.milestones)}
            if plain_why:
                prop["plain_why"] = plain_why
            self.st.setdefault("proposals", []).append(prop)
            self.save()
        self.feed_add({"kind": "proposal", "id": pid, "checkpoint": k, "why": why[:3000]})
        first = (why.splitlines() or [""])[0].strip(" -#")
        self.alert(f"The planner proposes a change to the milestones ({pid})" + (f": {first[:160]}" if first else "")
                   + f". Approve it with /approve {pid}, or reject it with /reject {pid} <why>.")

    def decide_proposal(self, pid: str, approve: bool, why: str = "") -> str:
        with self.lock:
            p = next((x for x in self.st.get("proposals", []) if x["id"] == pid.lower().strip("#")), None)
            if not p or p["status"] != "pending":
                open_ = [x["id"] for x in self.st.get("proposals", []) if x["status"] == "pending"]
                raise ValueError(f"no open milestone proposal {pid}" + (f" (open: {', '.join(open_)})" if open_ else ""))
            p.update(status="approved" if approve else "rejected", decided=time.time(), decision_why=why)
            self.st["tells"].setdefault("planner", []).append(
                f"The human {'approved' if approve else 'rejected'} your milestone proposal {p['id']}"
                + (f": {why}" if why else "") + (". The new milestones take effect at the next checkpoint."
                                                  if approve else "."))
            self.save()
        change = {"by": "human", "t": time.time(), "eid": secrets.token_hex(6), "proposal": p["id"]}
        if approve:
            change.update(do="milestones_replace", text=p["text"], base=p.get("base", ""), why=why or p["why"][:500])
        else:
            change.update(do="decision", kind="proposal_rejected", why=why)
        self.hold_record("", [change])
        self.feed_add({"kind": "proposal_decided", "id": p["id"], "approved": approve, "why": why})
        return (f"{'Approved' if approve else 'Rejected'} {p['id']}."
                + (" The new milestones take effect at the next checkpoint." if approve else ""))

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
        self.hold_record("", [c])
        with self.lock:
            self.st["tells"].setdefault("planner", []).append(tell + " It takes effect in the record at the next "
                                                                     "checkpoint.")
            self.save()
        self.feed_add({"kind": "human_change", "line": c["line"]})
        self.ev(f"the human: {c['line']}")
        return "Noted. It goes into the record at the next checkpoint, and the planner has been told."

    def record_edit(self, ch: dict) -> str:
        why = " ".join(str(ch.get("why") or "").split())
        changes, what = [], []
        if ch.get("milestones") is not None:
            ms, base = str(ch["milestones"]).strip() + "\n", read_text(self.p.milestones)
            prob = milestones_problem(ms)
            if prob:
                raise ValueError(f"the milestones can't be used: {prob}")
            if ms.strip() != base.strip():
                diff = milestones_diff(base, ms)
                summary = "; ".join(f"{d['id']} {d['change']}" for d in diff) if base else "set up for the first time"
                changes.append({"do": "milestones_replace", "text": ms, "base": base, "why": why,
                                "line": f"The human edited the milestones ({summary})"})
                what.append(f"the milestones ({summary})")
        if ch.get("goals") is not None and str(ch["goals"]).strip() != read_text(self.p.objective).strip():
            if not self.record_on() and not changes:
                raise ValueError("a project record needs milestones; add at least one")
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
                if not self.record_on() and not changes:
                    raise ValueError("a project record needs milestones; add at least one")
                cdiff = capabilities_diff(base_caps, caps)
                csum = "; ".join(f"{d['id']} {d['change']}" for d in cdiff) if base_caps.strip() else "set up for the first time"
                changes.append({"do": "capabilities_replace", "text": caps, "base": base_caps, "why": why,
                                "line": f"The human edited the technical capabilities ({csum})"})
                what.append(f"the technical capabilities ({csum})")
        if not changes:
            return "Nothing changed."
        for c in changes:
            c.update(by="human", t=time.time(), eid=secrets.token_hex(6))
        self.hold_record("", changes)
        with self.lock:
            self.st["tells"].setdefault("planner", []).append(
                f"The human edited {' and '.join(what)}" + (f": {why}" if why else "")
                + f". The new version takes effect at the next checkpoint (read {cfg.RECORD_DIR}/ then).")
            self.save()
        for c in changes:
            self.feed_add({"kind": "human_change", "line": c["line"]})
            self.ev(f"the human: {c['line']}")
        return "Saved. It goes into the record at the next checkpoint, and the planner has been told."

    def feed_add(self, entry: dict) -> None:
        try:
            with self.lock, self.p.feed.open("a") as f:
                f.write(json.dumps(dict(entry, t=time.time(), run=self.st.get("run_id"))) + "\n")
        except OSError as e:
            cfg.log.error("couldn't write to the feed: %s", e)

    def results_since(self, tid: str, mark: int) -> list:
        out = []
        for line in read_text(self.team_dir(tid) / cfg.RESULTS_FILE).splitlines()[mark:]:
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(r, dict) and r.get("team", tid) == tid and r.get("id"):
                out.append(str(r["id"]))
        return out

    def flush_steps(self, recover=False) -> None:
        """The phase save is the commit point. A restart can replay an interrupted append."""
        with self.lock:
            pending = self.st.get("unpublished_steps", [])
            if not pending:
                return
            seen = set()
            if recover:
                seen = {(e.get("run"), e.get("team"), e.get("step")) for e in jsonl_dicts(self.p.feed)
                        if e.get("kind") == "step" and e.get("finalized")}
            try:
                with self.p.feed.open("a+b") as f:
                    if f.tell():
                        f.seek(-1, os.SEEK_END)
                        if f.read(1) != b"\n":
                            f.write(b"\n")
                    for row in pending:
                        if (row["run"], row["team"], row["step"]) not in seen:
                            f.write((json.dumps(row) + "\n").encode())
                    f.flush()
            except OSError as exc:
                cfg.log.warning("Keeping step for feed retry: %s", exc)
                return
            self.st.pop("unpublished_steps", None)
            self.save()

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
        return {"kind": "step", "team": tid, "step": n, "workstream": t.get("workstream"),
                "finalized": True, "run": self.st.get("run_id"), "t": time.time(),
                "objections": objections, "corrected": fixed, "coder_seconds": t.get("coder_seconds"),
                "milestone": t.get("milestone"), "directive": t.get("directive"),
                "status": t.get("coder_status"), "verdicts": verdicts,
                "single_reviewed": single_rev,
                **({"directive_held_back": True} if directive_held_back else {}),
                "summary": strip_markers(section(read_text(d / "coder.md"), "For the human")),
                "commits": commits, "results": self.results_since(tid, t.get("results_mark") or 0),
                "record": [c["line"] for c in self.pending_record() if str(c.get("src", "")).startswith(src)]}

    # ── slides ──
    def ensure_reporter(self) -> Agent:
        cfg.reload_if_changed()
        spec = cfg.resolve_role_spec("reporter")
        want_kind = spec["kind"]
        want_args = list(spec.get("args") or [])
        old_pane = None
        old_kind_changed = False
        with self.lock:
            old = self.st["agents"].get("reporter")
            kind_changed = bool(old) and old.get("kind") != want_kind
            args_changed = bool(old) and not kind_changed and (
                (old.get("args") is not None and list(old.get("args") or []) != want_args)
                or (old.get("args") is None and bool(getattr(cfg, "REPORTER_MODEL", "")))
            )
            if kind_changed or args_changed:
                old_pane = old.get("pane")
                old_kind_changed = kind_changed
                del self.st["agents"]["reporter"]
                self.agents.pop("reporter", None)
                if kind_changed:
                    self.ev(f"the reporter is now {want_kind} instead of {old.get('kind')}; closing old pane "
                            f"'{old.get('name')}' and restarting")
                else:
                    self.ev(f"restarting reporter ({want_kind}) with updated model settings")
            if "reporter" not in self.st["agents"]:
                name = f"{self.st['prefix']}-reporter" + (f"-{want_kind}" if old_kind_changed else "")
                self.st["agents"]["reporter"] = {"name": name, "kind": want_kind, "args": want_args,
                                                 "role": "reporter", "team": None, "fresh": True, "compact": False,
                                                 "turns": 0, "turns_since_reset": 0, "turns_since_compact": 0,
                                                 "pane": None}
                self.save()
            self.rebuild_agents()
        if old_pane:
            try:
                herdr("pane", "close", str(old_pane))
            except HerdrError:
                pass
        a = self.agents["reporter"]
        self.ensure_group([a], f"loop:{self.st['prefix']}:reporter", self.repo)
        return a

    def request_slides(self, reason: str, request: str = "", fresh: bool = False, human: bool = False,
                       after_plain: bool = False) -> None:
        """Queue a slides update. `after_plain` (a checkpoint's update): wait until the briefing round that this
        checkpoint starts has rewritten the plain words, which the reporter writes from (at most
        SLIDES_PLAIN_WAIT_SEC). Call it just before request_briefing()."""
        with self.lock:
            r = {"t": time.time(), "reason": reason, "request": request.strip()[:4000], "fresh": bool(fresh),
                 "human": bool(human)}
            if after_plain and read_live_plain_settings() and self.p.milestones.exists():
                r.update(wait_brief=self.brief_req_n + 1, pid=os.getpid())
            self.st.setdefault("deck_requests", []).append(r)
            self.save()
        self.deck_wake.set()

    def deck_ready(self, r: dict) -> bool:
        """Whether a queued slides update can start: it isn't waiting for plain words, or they're done, or it has
        waited SLIDES_PLAIN_WAIT_SEC, or it was queued by an earlier loop process."""
        w = r.get("wait_brief")
        return (not w or r.get("pid") != os.getpid() or self.brief_done_n >= w
                or time.time() - float(r.get("t") or 0) >= float(getattr(cfg, "SLIDES_PLAIN_WAIT_SEC", 900)))

    def cancel_generation(self, kind: str) -> str:
        if kind == "plain":
            self.plain_cancel.set()
            return "Canceling milestone summaries."
        if kind != "slides":
            raise ValueError("Unknown generation type.")
        with self.lock:
            self.st["deck_requests"] = []
            target = None
            if self.deck_busy:
                self.deck_cancel.set()
                target = self.deck_target
            self.save()
        if target and not self.held(target):
            # Only the reporter prompt for this update, never another agent or a held terminal.
            herdr("agent", "send-keys", target.name, "esc")
        return "Canceling slide generation."

    def deck_worker(self) -> None:
        while not self.exiting.is_set():
            self.deck_wake.wait(5)
            self.deck_wake.clear()
            reqs_q = self.st.get("deck_requests") or []
            has_human = any(r.get("human") for r in reqs_q)
            if self.stop_req.is_set() or not reqs_q or not self.record_on() or (self.st.get("paused") and not has_human):
                continue
            if not any(self.deck_ready(r) for r in reqs_q):   # a checkpoint's update waits for the plain words
                continue
            with self.lock:
                if not self.st.get("deck_requests"):
                    continue  # canceled while checking readiness
                reqs, self.st["deck_requests"] = self.st["deck_requests"], []
                self.deck_cancel.clear()
                self.deck_thread = threading.current_thread()
                self.deck_busy = True
                self.deck_stage = "writing"
                self.deck_reviewer = ""
                self.deck_progress = {}
                self.save()
            try:
                self.update_slides(reqs)
            except _DeckCanceled:
                self.ev("Slide generation canceled.")
            except Exception as e:
                cfg.log.error("slides:\n%s", traceback.format_exc())
                self.alert(f"the reporter couldn't update the slides: {e}", notify=False)
            finally:
                with self.lock:
                    self.deck_busy = False
                    self.deck_thread = self.deck_target = None
                    self.deck_stage = ""
                    self.deck_reviewer = ""
                    self.deck_progress = {}
                    self.save()

    def deck_changes(self, since: float) -> str:
        if not since:
            return "# What changed\n\nThis is the first version of the deck: build it from the project record.\n"
        L, steps = ["# What changed since the last version of the deck", ""], {}
        for e in jsonl_dicts(self.p.feed):
            if e.get("t", 0) <= since:
                continue
            k = e.get("kind")
            if k == "step":
                steps.setdefault(e.get("milestone") or "no milestone", []).append(e)
            elif k == "checkpoint":
                L += [f"## Checkpoint c{e['id']:02d}", strip_markers(e.get("digest") or "").strip() or "(no summary)"]
                if e.get("record"):
                    L += ["", "Changes to the record:"] + [f"- {x}" for x in e["record"]]
                L.append("")
            elif k == "answer":
                L += [f"- The human answered {e.get('agent')}'s question {e.get('id')}: {e.get('answer', '')[:500]}"]
            elif k in ("proposal_decided", "human_change"):
                L += [f"- The human {'approved' if e.get('approved') else 'rejected'} milestone proposal {e.get('id')}"
                      if k == "proposal_decided" else f"- The human changed the record: {e.get('line')}"]
        if steps:
            L += ["", "## Steps since then, by milestone"]
            for m, es in sorted(steps.items()):
                L.append(f"- {m}: {len(es)} step(s), by team(s) " + ", ".join(sorted({x.get('team', '?') for x in es})))
        return "\n".join(L) + "\n"

    def request_briefing(self, reason: str) -> None:
        auto, _ = read_live_briefing_settings()
        if not auto and not read_live_plain_settings():
            return
        with self.lock:
            self.brief_trigger = reason
            self.brief_req_n += 1
        self.brief_wake.set()

    def plain_round_done(self, n: int) -> None:
        """A briefing round (brief, then plain words) finished or was skipped: release the slides that waited on it."""
        with self.lock:
            self.brief_done_n = max(self.brief_done_n, n)
        self.deck_wake.set()

    def briefing_worker(self) -> None:
        """Background daemon thread: after checkpoints, refreshes the read-only Project Brief, then the Explorer's
        plain words (sloop/plain.py) for the parts of the record that changed."""
        while not self.exiting.is_set():
            if not self.brief_wake.wait(1.0):
                continue
            self.brief_wake.clear()
            if self.exiting.is_set():
                return
            with self.lock:
                trigger = self.brief_trigger or "checkpoint"
                self.brief_trigger = ""
                n = self.brief_req_n
            try:
                self.briefing_round(trigger)
            finally:
                self.plain_round_done(n)

    def briefing_round(self, trigger: str) -> None:
        """One round of briefing_worker(): the Project Brief, then the plain words."""
        auto, _ = read_live_briefing_settings()
        if auto and not is_briefing_busy(self.repo):
            try:
                res = generate_briefing(
                    self.repo, trigger=trigger,
                    on_proc=lambda p: setattr(self, "brief_proc", p),
                    is_stopped=lambda: self.exiting.is_set(),
                )
                if res.get("text"):
                    self.ev(f"Project Brief updated ({res.get('model')}, {trigger})")
                elif res.get("error"):
                    self.ev(f"Project Brief skipped ({res.get('error')[:120]})")
            except Exception as e:
                self.ev(f"Project Brief skipped ({e})")
            finally:
                self.brief_proc = None
        if self.exiting.is_set() or not read_live_plain_settings() or is_plain_busy(self.repo) \
                or not self.p.milestones.exists():
            return
        self.plain_cancel.clear()
        try:
            res = generate_plain(self.repo, trigger=trigger,
                                 is_stopped=lambda: self.exiting.is_set() or self.plain_cancel.is_set())
            if res.get("written") or res.get("error"):
                self.ev(f"Plain words for Milestones: {res.get('written', 0)} rewritten"
                        + (f", {res['sent_back']} sent back by the reviewer" if res.get("sent_back") else "")
                        + (f" ({res['error'][:120]})" if res.get("error") else ""))
        except Exception as e:
            self.ev(f"Plain words skipped ({e})")

    def update_slides(self, reqs: list) -> None:
        self._check_deck_cancel()
        a = self.ensure_reporter()
        self._check_deck_cancel()
        vs = jsonl_dicts(self.p.deck_versions)
        changes_text = self.deck_changes(vs[-1]["t"] if vs else 0)
        with self.lock:
            self.st["deck_seq"] = self.st.get("deck_seq", 0) + 1
            n = self.st["deck_seq"]
            self.save()
        requests = [r["request"] for r in reqs if r.get("request")]
        reasons = [r["reason"] for r in reqs]
        rebuild = any(r.get("fresh") for r in reqs)
        if rebuild:
            with self.lock:
                if "reporter" in self.st["agents"]:
                    self.st["agents"]["reporter"]["fresh"] = True
                    self.save()
        reviewer, _, _ = slides_reviewer_model(a.kind)

        def on_stage(stage_name: str, rev_name: str, rnd: int, info: dict = None) -> None:
            with self.lock:
                self.deck_stage = stage_name
                if rev_name:
                    self.deck_reviewer = rev_name
                if isinstance(info, dict):
                    self.deck_progress = dict(info)
                self.save()

        def story_step(ctx: dict) -> None:
            scard = self.p.slides / f"u{n:03d}-story.task.md"
            sout = self.p.slides / f"u{n:03d}-story.report.md"
            self.marker_turn(
                a, scard,
                lambda f: self.reporter_story_card(
                    a, f, requests, sout,
                    story_needed=ctx["story_needed"], story_reason=ctx["story_reason"], rebuild=ctx["rebuild"],
                ),
                sout, "STORY", "UNCHANGED", "planning the slides storyline",
            )

        def html_step(ctx: dict) -> tuple:
            draft = ctx["draft_file"]
            draft.write_text(ctx["draft"] or ctx["before"])
            rnd = ctx["round"]
            if ctx.get("lint_fix"):
                card, out = self.p.slides / f"u{n:03d}-lint.task.md", self.p.slides / f"u{n:03d}-lint.report.md"
                lbl = "fixing automatic slide checks"
            elif rnd == 0:
                card, out = self.p.slides / f"u{n:03d}.task.md", self.p.slides / f"u{n:03d}.report.md"
                lbl = "regenerating the slides" if ctx["rebuild"] else "updating the slides"
            else:
                card, out = self.p.slides / f"u{n:03d}-r{rnd}.task.md", self.p.slides / f"u{n:03d}-r{rnd}.report.md"
                lbl = "revising the slides"
            self.marker_turn(
                a, card,
                lambda f: self.reporter_card(
                    a, f, requests, out, rebuild=ctx["rebuild"],
                    review_feedback=ctx["review"], critic_feedback=ctx["critic_feedback"],
                    story_needed=ctx["story_needed"], story_reason=ctx["story_reason"],
                    lint_feedback=ctx.get("lint_feedback", ""), draft=draft,
                ),
                out, "DECK", "UNCHANGED", lbl,
            )
            after = read_text(draft)
            note = strip_markers(section(read_text(out), "For the human"))[:3000]
            return after, note, ""

        res = run_slides_pipeline(
            self.repo,
            rebuild=rebuild,
            requests=requests,
            reasons=reasons,
            writer_name="",
            reviewer=reviewer,
            story_step=story_step if getattr(cfg, "SLIDES_STORY", True) else None,
            html_step=html_step,
            on_stage=on_stage,
            on_feed=self.feed_add,
            is_stopped=lambda: self.exiting.is_set() or self.stop_req.is_set() or self.deck_cancel.is_set(),
            changes_text=changes_text,
            write_draft_for_review=True,
            draft_path=self.p.slides / f"u{n:03d}.draft.html",
        )
        if not res.get("ok"):
            if res.get("unchanged"):
                self.ev("the reporter left the slides as they were")
            return
        entry = res["entry"]
        ver = res["v"]
        review = res.get("review")
        sent_back = res.get("sent_back", 0)
        rev_msg = (f"; reviewed by {review['reviewer']}"
                   + (f" ({sent_back} revision{'s' if sent_back != 1 else ''})" if sent_back else "")
                   + ("" if review.get("pass") else ", flagged")) if review else ""
        checks = lint_summary(res["lint"])
        self.ev(f"the reporter updated the slides (version {ver}: {len(entry['changed'])} changed, "
                f"{len(entry['added'])} new, {len(entry['removed'])} removed{rev_msg})"
                + (f"; checks: {checks}" if checks else ""))

    def record_summary(self) -> dict:
        if not self.record_on():
            return {"on": False}
        counts: dict = {}
        for c in self.load_claims().values():
            counts[c.get("status", "?")] = counts.get(c.get("status", "?"), 0) + 1
        return {"on": True, "milestones": [{k: m[k] for k in ("id", "title", "status")} for m in self.milestones()],
                "claims": counts, "pending": len(self.pending_record()),
                "proposals": [dict({k: p[k] for k in ("id", "checkpoint", "why", "plain_why") if k in p},
                                   changes=milestones_diff(p.get("base", ""), p.get("text", "")))
                              for p in self.st.get("proposals", [])
                              if p["status"] == "pending"]}

    # ── team phases (each team runs in its own thread) ──
    def phase_coder(self, tid: str) -> None:
        if self.check_disk_guard():
            return
        t, a = self.team(tid), self.agent_of(tid, "coder")
        with self.lock:
            assigned = bool(t.get("step"))
            if not assigned:
                # A peer can finish, or a global request arrive, after team_loop checked.
                if self.hold_needed(tid) or t.get("directive_completed"):
                    return
                t["step"] = self.st["next_step"]
                self.st["next_step"] += 1
                t["phase_started"] = time.time()
                t["phase_head"] = git_head(self.team_dir(tid))
                t["results_mark"] = len(read_text(self.team_dir(tid) / cfg.RESULTS_FILE).splitlines())
                dc = self.st.get("deferred_checkpoint")
                if isinstance(dc, dict) and dc.get("stalled"):
                    ex = dc.setdefault("extra_steps", {})
                    ex[tid] = int(ex.get(tid, 0) or 0) + 1
                self.save()
        n = t["step"]
        d = self.step_dir(tid, n)
        card, out = d / "coder.task.md", d / "coder.md"
        resume = assigned and card.is_file()
        prev_wait = t.get("wait") or (t.get("wait_review_wake") or {}).get("wait")
        was_wait_wake = bool(prev_wait)
        began = time.monotonic()
        v, det, bad = self.marker_turn(a, card, lambda f: self.coder_card(tid, n, f), out, "STATUS", "STEP_DONE",
                                       f"step {n}", resume=resume, fail_closed=resume or was_wait_wake)
        t["coder_seconds"] = None if resume else round(time.monotonic() - began, 1)
        if bad and self.stop_req.is_set():
            raise StopLoop("stopped before the coder finished its report")
        if (resume or was_wait_wake) and bad:
            raise RuntimeError(f"Step {n} still needs a valid coder report. Check the coder's terminal and resume.")
        v, det = self.resolve_human(a, card, out, "STATUS", v, det, "WAITING" if prev_wait else "STEP_DONE")
        self.scan_record(a, out, {"team": tid, "step": n})
        w = None
        if v == "WAITING":
            for attempt in range(2):
                w = parse_wait_for(read_text(out))
                if w and w["kind"] == "cmd" and not cfg.ALLOW_WAIT_COMMANDS:
                    w = None
                if w or attempt:
                    break
                self.followup(a, f"You ended with STATUS: WAITING but `{self.R(a, out)}` has no valid `WAIT_FOR: file "
                                 "<path>` line just above it. Add one: the path (relative to your working directory) of "
                                 "a file your job creates when it finishes.")
            if not w and prev_wait:
                if prev_wait["kind"] == "cmd" and not cfg.ALLOW_WAIT_COMMANDS:
                    raise RuntimeError(f"Step {n} needs a file monitor. The original command wait is disabled.")
                self.ev(f"{tid}: invalid WAIT_FOR after review feedback. Keeping the original job monitor.")
                w = dict(prev_wait)
            elif w and prev_wait and (w["kind"], w["target"]) == (prev_wait["kind"], prev_wait["target"]):
                # Only update fields supplied by the coder. Keep launch identity, clock and objections.
                w = {**prev_wait, **w}
            elif w:
                w.update(since=time.time(), step=n)
            else:
                if resume:
                    raise RuntimeError(f"Step {n} needs a valid WAIT_FOR before Sloop can resume the job wait.")
                self.ev(f"{tid}: WAITING without a usable WAIT_FOR line; not waiting")
                v = "STEP_DONE"
        dropped_wait = None
        if was_wait_wake and prev_wait and v != "WAITING":
            try:
                still_pending = not self.wait_met(prev_wait, tid)
            except RuntimeError:
                still_pending = True
            if still_pending:
                self.followup(
                    a,
                    f"Your previous background job (`WAIT_FOR: {prev_wait['kind']} {prev_wait['target']}`) has not "
                    f"signaled completion yet, and `{self.R(a, out)}` ended with `STATUS: {v}` instead of `WAITING`. "
                    f"If the job is still running, update `{self.R(a, out)}` with `STATUS: WAITING` and the same "
                    f"`WAIT_FOR:` line. If you verified that the job was cancelled or terminated, confirm termination "
                    f"and its final state explicitly in `{self.R(a, out)}` and keep `STATUS: {v}`.",
                )
                mk2 = read_marker(out, "STATUS")
                if mk2:
                    v, det = mk2
                if v == "WAITING":
                    w2 = parse_wait_for(read_text(out))
                    if w2 and w2["kind"] == "cmd" and not cfg.ALLOW_WAIT_COMMANDS:
                        w2 = None
                    if w2 and (w2["kind"], w2["target"]) == (prev_wait["kind"], prev_wait["target"]):
                        w = {**prev_wait, **w2}
                    elif w2:
                        w = dict(w2, since=time.time(), step=n)
                    else:
                        if prev_wait["kind"] == "cmd" and not cfg.ALLOW_WAIT_COMMANDS:
                            raise RuntimeError(f"Step {n} needs a file monitor. The original command wait is disabled.")
                        w = dict(prev_wait)
                else:
                    dropped_wait = dict(prev_wait)
                    self.ev(f"{tid} step {n}: cleared unfinished background job monitor "
                            f"({prev_wait['kind']} {prev_wait['target']}) after review wake; reviewers asked to verify termination")
        self.ev(f"{tid} step {n}: coder -> {v} {det}".rstrip())
        self.collect_results(tid)
        with self.lock:
            h = t["health"]
            wd = self.team_dir(tid)
            prev_head = t.get("phase_head")
            new_head = git_head(wd) if is_git(wd) else None
            if is_git(wd):
                same = new_head == prev_head
                if not (was_wait_wake and same):
                    h["no_commit_streak"] = h["no_commit_streak"] + 1 if same else 0
            self.set_team_phase(tid, "review", coder_status=v, wait=w, wait_review_wake=None,
                                wait_dropped=dropped_wait)
        if prev_head and new_head and new_head != prev_head:
            big = large_commit_files(wd, prev_head, new_head)
            if big:
                desc = ", ".join(f"{x['path']} ({fmt_bytes(x['bytes'])})" for x in big[:4])
                self.ev(f">>> {tid} step {n}: committed large file(s): {desc}")

    def _team_block_reason(self, tid: str) -> dict | None:
        """Describe why an active team is currently preventing a full checkpoint, or None if parked and clear."""
        t = self.team(tid)
        if not t.get("active"):
            return None
        now = time.time()
        step = t.get("step")
        ph_min = int((now - float(t.get("phase_started") or now)) / 60)
        if t.get("error") and step:
            return {"team": tid, "workstream": t.get("workstream"), "kind": "error", "phase": t.get("phase"),
                    "step": step, "min": ph_min, "action": "Resolve the team error in Requests and resume"}
        for q in self.st.get("pending") or []:
            if str(q.get("agent") or "").startswith(f"{tid}-"):
                q_min = int((now - float(q.get("since") or t.get("phase_started") or now)) / 60)
                return {"team": tid, "workstream": t.get("workstream"), "kind": "question", "phase": t.get("phase"),
                        "step": step or t.get("last_step"), "min": q_min, "action": "Answer the question in Requests"}
        for b in list(self.blocked):
            if b.startswith(f"{tid}-"):
                b_min = int((now - float((self.blocked_info.get(b) or {}).get("since") or t.get("phase_started") or now)) / 60)
                return {"team": tid, "workstream": t.get("workstream"), "kind": "terminal", "phase": t.get("phase"),
                        "step": step or t.get("last_step"), "min": b_min,
                        "action": "Respond to the terminal prompt in Requests or Agents"}
        th = self.threads.get(tid)
        if (th and th.is_alive() and not self.parked.get(tid)) or step:
            return {"team": tid, "workstream": t.get("workstream"), "kind": "turn", "phase": t.get("phase"),
                    "step": step or t.get("last_step"), "min": ph_min, "action": ""}
        return None

    def _is_team_stalled(self, tid: str, include_long_turn: bool = False) -> bool:
        """True when `tid` has an active stall condition (error with step, team question, or terminal prompt;
        optionally including a long running turn >= PEER_STALL_MIN for local-replan busy checks)."""
        t = self.team(tid)
        if not t.get("active"):
            return False
        if t.get("error") and t.get("step"):
            return True
        if any(str(q.get("agent") or "").startswith(f"{tid}-") for q in self.st.get("pending") or []):
            return True
        if any(b.startswith(f"{tid}-") for b in self.blocked):
            return True
        if include_long_turn and t.get("step") and not self.parked.get(tid):
            now = time.time()
            if now - float(t.get("phase_started") or now) >= max(1, int(getattr(cfg, "PEER_STALL_MIN", 5))) * 60:
                return True
        return False

    def _other_in_flight(self, exclude_tid: str = "") -> dict:
        """Map active peer team -> assigned step ID for peers currently mid-step."""
        return {o: int(self.team(o)["step"]) for o in self.active_teams()
                if o != exclude_tid and self.team(o).get("step")}

    def _other_team_long_busy(self, tid: str) -> bool:
        return any(self.team(o).get("phase") == "wait" or self._is_team_stalled(o, include_long_turn=True)
                   for o in self.active_teams() if o != tid)

    def _global_deferral_blocked(self) -> bool:
        """Only positively independent assignments may run past a checkpoint."""
        active = self.active_teams()
        teams = [self.team(tid) for tid in active]
        dc = self.st.get("deferred_checkpoint")
        if dc and (not cfg.DEFER_ROUTINE_CHECKPOINT or any(n >= self.N for n in dc["extra_steps"].values())):
            return True
        if (self.st.get("checkpoint") or self.st.get("code_cleanup") or self.st.get("review_errors")
                or len(teams) < 2):
            return True
        if any(t.get("integrate") or t.get("rot_flag") or t.get("swarm") or t.get("pending_swarm")
               or (t.get("error") and not t.get("local_error")) for t in teams):
            return True
        # A question addressed to one agent can still concern everyone's budget or permissions.
        if any(q.get("scope") != "team" for q in self.st.get("pending", [])):
            return True
        for label in list(self.blocked):
            if (label.split("-")[0] not in active
                    or self.blocked_info.get(label, {}).get("kind") not in ("trust", "update")):
                return True
        streams = {t.get("workstream") for t in teams}
        paths = {self.team_dir(tid).resolve() for tid in active}
        return not all(streams) or len(streams) != len(teams) or len(paths) != len(teams)

    def _original_steps(self, dc: dict) -> list:
        """Never let a slow extra step become a new reason to delay the same checkpoint."""
        return [tid for tid, step in dc["in_flight"].items()
                if tid in self.active_teams() and step and self.team(tid).get("step") == step]

    def _team_can_continue_deferred(self, tid: str) -> bool:
        dc = self.st.get("deferred_checkpoint")
        if not dc or not dc.get("stalled") or self._global_deferral_blocked():
            return False
        if (self.st.get("paused") or self.stop_req.is_set() or tid in dc["in_flight"]
                or not any(self._is_team_stalled(o) for o in self._original_steps(dc))):
            return False
        t = self.team(tid)
        if not t.get("active") or t.get("error") or self._is_team_stalled(tid):
            return False
        if t.get("directive_completed"):
            return cfg.TEAM_LOCAL_REPLAN and _under_replan_cap(t)
        return bool(t.get("independent_continuation"))

    def _reconcile_deferred_checkpoint(self) -> None:
        """Under the assignment lock, promote the original request or grant limited continuation."""
        with self.lock:
            dc = self.st.get("deferred_checkpoint")
            if not dc or self.stop_req.is_set() or self.st.get("paused"):
                return
            remaining = self._original_steps(dc)
            if remaining and not self._global_deferral_blocked():
                stalled = any(self._is_team_stalled(o) for o in remaining)
                if dc.get("stalled") != stalled:
                    dc["stalled"] = stalled
                    self.save()
                if not stalled or any(self._team_can_continue_deferred(o) for o in self.active_teams()):
                    return
            # request_checkpoint replaces deferred state in one save. No unguarded window.
            self.request_checkpoint(dc["reason"])

    def _defer_routine_checkpoint(self, tid: str, reason: str) -> bool:
        """Snapshot the steps already running when the routine checkpoint first comes due."""
        with self.lock:
            if self._global_deferral_blocked() or self.st.get("paused") or self.stop_req.is_set():
                return False
            if not self.st.get("deferred_checkpoint"):
                original = self._other_in_flight(tid)
                if not original:
                    return False
                self.st["deferred_checkpoint"] = {
                    "due_at": time.time(), "reason": reason, "in_flight": original,
                    "extra_steps": {}, "stalled": False,
                }
                self.save()
            self._reconcile_deferred_checkpoint()
            return bool(self.st.get("deferred_checkpoint"))

    def local_replan_team(self, tid: str) -> bool:
        """Give a finished team its next directive locally while another team is on a long wait/turn.
        Returns True if a new directive was assigned, False to fall back to a global checkpoint."""
        a = self.agents["planner"]
        with self.lock:
            seq = self.st.get("local_replan_seq", 0) + 1
            self.st["local_replan_seq"] = seq
            self.save()
        replan_dir = self.p.root / "local-replans"
        replan_dir.mkdir(parents=True, exist_ok=True)
        card = replan_dir / f"lr{seq:03d}-{tid}.task.md"
        out = replan_dir / f"lr{seq:03d}-{tid}.md"
        dir_out = replan_dir / f"lr{seq:03d}-{tid}.directive.md"
        v, det, bad = self.marker_turn(a, card, lambda f: self.local_replan_card(tid, out, dir_out, f),
                                       out, "PLAN", "CONTINUE", f"local replan for {tid}")
        v, det = self.resolve_human(a, card, out, "PLAN", v, det, "CONTINUE")
        if bad or v != "CONTINUE" or not dir_out.exists():
            return False
        plan = skills.prepare(self, out.with_suffix(".skills-proposal.json"))
        ws = parse_plan(read_text(dir_out))
        if not ws:
            return False
        slug, name, body = ws[0]
        label = f"D{self.st.get('plan_no', 1):03d}L{seq}"
        text = (f"# Directive {label} · workstream `{slug}` (team {tid})\n"
                f"_Local replan while other teams continue running._\n\n{body}\n")
        t = self.team(tid)
        old_ws, old_ms = t.get("workstream"), t.get("milestone")
        new_ms = plan_milestone(body) or old_ms
        slug_changed = slug != old_ws
        ms_changed = bool(old_ms and new_ms and new_ms != old_ms)
        no_ms_switch = slug_changed and not old_ms and not new_ms
        with self.lock:
            # Recheck eligibility under lock after the planner turn returns and before writing/assigning work.
            stop_req = getattr(self, "stop_req", None)
            if (self.st.get("checkpoint") or self.st.get("paused") or (stop_req and stop_req.is_set())
                    or self.st.get("code_cleanup") or not t.get("active")
                    or not _under_replan_cap(t) or ms_changed):
                return False
            if self.st.get("deferred_checkpoint") and (
                    not self._team_can_continue_deferred(tid) or not _independent_continuation(body)):
                return False
            if len(self.active_teams()) > 1 and (
                    self._global_deferral_blocked() or not self._other_team_long_busy(tid)
                    or any(self.team(o).get("workstream") == slug for o in self.active_teams() if o != tid)):
                return False
            if self.is_isolated(tid):
                self.ensure_clone(tid)
            self.loop_dir(tid).mkdir(parents=True, exist_ok=True)
            (self.loop_dir(tid) / "DIRECTIVE.md").write_text(text)
            (self.p.directives / f"{label}-{tid}.md").write_text(text)
            t.update(workstream=slug, title=name, directive=label, new_directive=True, directive_held_back=False,
                     rot_flag=False, directive_completed=False, milestone=new_ms,
                     steps_since_cp=0, health=new_health(), error=None, wait_review_wake=None,
                     independent_continuation=_independent_continuation(body),
                     local_replans_since_cp=int(t.get("local_replans_since_cp") or 0) + 1)
            skills.assign(t, plan)
            if cfg.RESET_AT_CHECKPOINT or ms_changed or no_ms_switch:
                for role in cfg.TEAM_ROLES:
                    ast = self.st["agents"][f"{tid}.{role}"]
                    ast["fresh"] = True
                    ast["compact"] = False
            else:
                # A successful local replan follows an accepted directive.
                for role in cfg.REVIEW_ROLES:
                    rast = self.st["agents"][f"{tid}.{role}"]
                    if _reviewer_reset_due(rast, boundary=True):
                        rast["fresh"] = True
                        rast["compact"] = False
                coder_ast = self.st["agents"][f"{tid}.coder"]
                c_tsr = int(coder_ast.get("turns_since_reset", coder_ast.get("turns", 0)) or 0)
                c_tsc = int(coder_ast.get("turns_since_compact", c_tsr) or 0)
                if cfg.CODER_RESET_TURNS and c_tsr >= cfg.CODER_RESET_TURNS:
                    coder_ast["fresh"] = True
                    coder_ast["compact"] = False
                elif slug_changed or (cfg.CODER_COMPACT_TURNS and c_tsc >= cfg.CODER_COMPACT_TURNS):
                    coder_ast["compact"] = True
            self.save()
        self.ev(f"team {tid}: local replan assigned {label} (`{slug}`) without stalling on busy peer teams")
        return True

    def _new_wait_objections(self, tid: str, wait: dict, current: dict) -> tuple:
        """Older waits only recorded which steps woke the coder. Recover their issues if available."""
        seen = set(wait.get("handled_objections", []))
        # Reconstruct wrapped bullets from old, line-based keys when upgrading mid-wait.
        for step in wait.get("handled_objection_steps", []):
            for role in cfg.REVIEW_ROLES:
                path = self.step_dir(tid, step) / f"review-{role}.md"
                marker = read_marker(path, "VERDICT")
                if marker and marker[0] == "CHANGES":
                    seen.update(review_objection_keys(role, read_text(path), marker[1]))
        new_roles = [role for role, keys in current.items() if keys - seen]
        return new_roles, sorted(seen.union(*current.values()))

    def phase_review(self, tid: str) -> None:
        t = self.team(tid)
        n = t["step"]
        d = self.step_dir(tid, n)
        jobs = []
        for role in cfg.REVIEW_ROLES:
            a = self.agent_of(tid, role)
            jobs.append((self.review_turn, a, d / f"review-{role}.task.md",
                         (lambda f, role=role: self.review_card(tid, role, n, f)), d / f"review-{role}.md",
                         "VERDICT", f"review step {n}", "step", n, None))
        verdicts = {}
        objections = {}
        for role, (v, det, skipped) in zip(cfg.REVIEW_ROLES, self.parallel(jobs)):
            a = self.agent_of(tid, role)
            if not skipped:
                v, det = self.resolve_human(a, d / f"review-{role}.task.md", d / f"review-{role}.md", "VERDICT", v, det,
                                            "OK")
                self.scan_record(a, d / f"review-{role}.md", {"team": tid, "step": n})
            verdicts[role] = v
            if v == "CHANGES" and t.get("wait") and cfg.WAKE_ON_WAIT_OBJECTION:
                objections[role] = review_objection_keys(role, read_text(d / f"review-{role}.md"), det)
        directive_done = t.get("coder_status") == "DIRECTIVE_DONE"
        directive_accepted = directive_done and all(v in ("OK", "SKIPPED") for v in verdicts.values())
        directive_held_back = directive_done and any(v == "CHANGES" for v in verdicts.values())
        self.ev(f"{tid} step {n}: " + ", ".join(f"{r} {v}" for r, v in verdicts.items()))
        if directive_held_back:
            self.ev(f"{tid} step {n}: DIRECTIVE_DONE held back (reviewers requested CHANGES); coder continues")
        row = self.step_feed(tid, n, verdicts, directive_held_back=directive_held_back)
        wait_obj = t.get("wait") if isinstance(t.get("wait"), dict) else None
        wake_mode = ""  # "", "completed", or "early"
        if t.get("coder_status") == "WAITING" and wait_obj and objections:
            obj_roles, handled = self._new_wait_objections(tid, wait_obj, objections)
            if self.wait_met(wait_obj, tid):
                obj_roles = list(objections)
                wake_mode = "completed"
            elif obj_roles:
                wake_mode = "early"
        with self.lock:
            h = t["health"]
            h["both_changes_streak"] = h["both_changes_streak"] + 1 if all(
                v == "CHANGES" for v in verdicts.values()) else 0
            cstreak = h.setdefault("changes_streak", {})
            for role, v in verdicts.items():
                cstreak[role] = cstreak.get(role, 0) + 1 if v == "CHANGES" else 0
            t["steps_since_cp"] = t.get("steps_since_cp", 0) + 1
            t.setdefault("cp_steps", []).append(n)
            reasons = []
            if directive_accepted:
                t["directive_completed"] = True
            reasons += [f"the {r} reviewer flagged OFF_TRACK" for r, v in verdicts.items() if v == "OFF_TRACK"]
            if any(v == "OFF_TRACK" for v in verdicts.values()):
                t["rot_flag"] = True
            if h["no_commit_streak"] >= cfg.TRIGGER_NO_COMMIT_STEPS:
                reasons.append(f"no new commits for {h['no_commit_streak']} steps")
            if h["both_changes_streak"] >= cfg.TRIGGER_BOTH_CHANGES_STEPS:
                reasons.append(f"both reviewers asked for changes {h['both_changes_streak']} steps in a row")
                t["rot_flag"] = True
            for role, cnt in cstreak.items():
                if cnt >= cfg.TRIGGER_SINGLE_REVIEWER_CHANGES and h["both_changes_streak"] < cfg.TRIGGER_BOTH_CHANGES_STEPS:
                    reasons.append(f"the {role} reviewer asked for changes {cnt} steps in a row")
            for role, c in h["malformed_streak"].items():
                if c >= cfg.TRIGGER_MALFORMED_STREAK:
                    reasons.append(f"its {role} wrote unusable files {c} times in a row")
                    self.st["agents"][f"{tid}.{role}"]["fresh"] = True
                    h["malformed_streak"][role] = 0
            scheduled = t["steps_since_cp"] >= self.N
            cl = self.st.get("code_cleanup") or {}
            cleaning = cl.get("status") == "running" and cl.get("team") == tid
            if cleaning and t["steps_since_cp"] >= cl.get("steps", 2) and t["steps_since_cp"] < self.N:
                reasons.append(f"the code cleanup used its {cl.get('steps', 2)} steps")
            # Health and cleanup take precedence over both routine triggers, even when they coincide.
            # Keep a pending merge visible to peers from card creation through both reviews.
            routine = not reasons and not cl and not t.get("integrate")
            t["integrate"] = []
            if directive_accepted:
                reasons.insert(0, "the coder reports its directive is done")
            if scheduled:
                reasons.append(f"scheduled (every {self.N} steps)")
            if isinstance(row, dict):
                self.st.setdefault("unpublished_steps", []).append(row)
            if wake_mode == "completed":
                wr_done = {"result": "finished", **wait_obj, "review_objections": obj_roles, "objection_step": n}
                self.set_team_phase(tid, "coder", last_step=n, step=None, wait=None, wait_result=wr_done,
                                    wait_review_wake=None, wait_dropped=None, directive_held_back=directive_held_back)
                self.ev(f"{tid} step {n}: background job finished during review; delivering results with "
                        f"{', '.join(obj_roles)} objections")
            elif wake_mode == "early":
                w_keep = dict(wait_obj)
                w_keep["handled_objections"] = handled
                w_keep["objection_woken"] = True
                w_keep["handled_objection_steps"] = list(w_keep.get("handled_objection_steps") or []) + [n]
                wake_rec = {"step": n, "roles": obj_roles, "wait": dict(w_keep)}
                self.set_team_phase(tid, "coder", last_step=n, step=None, wait=w_keep,
                                    wait_review_wake=wake_rec, wait_dropped=None, directive_held_back=directive_held_back)
                self.ev(f"{tid} step {n}: queuing early coder wake for {', '.join(obj_roles)} objection(s) on WAITING job")
            else:
                self.set_team_phase(tid, "wait" if t.get("wait") else "coder", last_step=n, step=None,
                                    wait_dropped=None, directive_held_back=directive_held_back)
            self.flush_steps(recover=len(self.st.get("unpublished_steps", [])) > 1)
        if directive_accepted:
            self.fire_event("directive_done")
        self.fire_event("step_done")
        if reasons:
            reason = f"team {tid}: " + "; ".join(reasons)
            if routine and len(self.active_teams()) > 1:
                self._routine_checkpoint(tid, reason, scheduled, directive_accepted)
            else:
                self.request_checkpoint(reason)

    def _routine_checkpoint(self, tid: str, reason: str, scheduled: bool, accepted: bool) -> None:
        # A scheduled checkpoint stays due even if the final step also closed the directive.
        if cfg.DEFER_ROUTINE_CHECKPOINT and (scheduled or self.st.get("deferred_checkpoint")
                                             or self._other_in_flight(tid)):
            if not self._defer_routine_checkpoint(tid, reason):
                if not self.st.get("checkpoint"):
                    self.request_checkpoint(reason)
                return
            if not accepted or not self._team_can_continue_deferred(tid):
                return
        elif (scheduled or not accepted or not cfg.TEAM_LOCAL_REPLAN
              or not _under_replan_cap(self.team(tid)) or self._global_deferral_blocked()
              or self.st.get("paused") or self.stop_req.is_set() or not self._other_team_long_busy(tid)):
            self.request_checkpoint(reason)
            return
        if not self.local_replan_team(tid):
            self.request_checkpoint(reason)

    def wait_met(self, w: dict, tid: str) -> bool:
        if w["kind"] == "file":
            return (self.team_dir(tid) / w["target"]).exists()
        if w["kind"] != "cmd" or not cfg.ALLOW_WAIT_COMMANDS:
            raise RuntimeError("Command waits are disabled. Use a file monitor for this job.")
        try:
            return subprocess.run(w["target"], shell=True, cwd=self.team_dir(tid), capture_output=True,
                                  timeout=60).returncode == 0
        except subprocess.TimeoutExpired:
            return False

    def wait_log_info(self, tid: str, w: dict) -> dict:
        """Locate and tail a waiting team's background job log file (explicit WAIT_LOG or sibling *.log/*.out)."""
        if not w:
            return {}
        wd = self.team_dir(tid)
        cand = None
        if w.get("log"):
            p = (wd / w["log"]).resolve()
            if str(p).startswith(str(wd.resolve()) + os.sep) and p.is_file():
                cand = p
        if cand is None and w.get("kind") == "file":
            parent = (wd / w["target"]).parent
            if parent.is_dir():
                logs = [x for x in parent.iterdir() if x.is_file() and x.suffix.lower() in (".log", ".out", ".txt")]
                if logs:
                    cand = max(logs, key=mtime)
        if cand is None:
            return {}
        return {
            "path": rel(cand, self.repo),
            "tail": tail_file(cand, lines=14),
            "age_sec": max(0, int(time.time() - mtime(cand))),
        }

    def phase_wait(self, tid: str) -> None:
        t, a = self.team(tid), self.agent_of(tid, "coder")
        w = t.get("wait")
        if not w:
            return self.set_team_phase(tid, "coder")
        wake = self.wakes.setdefault(tid, threading.Event())
        a.set("background job running")
        try:
            while True:
                if self.wait_met(w, tid):
                    result = "finished"
                    break
                if time.time() > w["since"] + cfg.WAIT_MAX_HOURS * 3600:
                    result = "timeout"
                    break
                for _ in range(max(1, self.wait_poll)):
                    if wake.is_set():
                        break
                    if self.hold_needed(tid):
                        return  # park at this boundary; the wait resumes afterwards
                    time.sleep(1)
                if wake.is_set():
                    wake.clear()
                    result = "woken"
                    break
        finally:
            a.set("idle")
        self.ev(f"{tid}: background job {result}")
        self.set_team_phase(tid, "coder", wait=None, wait_result={"result": result, **w})

    def collect_results(self, tid: str) -> None:
        """Copy new lines from an isolated team's results file into the main one (tagged with the team)."""
        if not self.is_isolated(tid) or not cfg.RESULTS_FILE.startswith(cfg.LOOP):
            return
        src = self.team_dir(tid) / cfg.RESULTS_FILE
        lines = read_text(src).splitlines()
        t = self.team(tid)
        new = lines[t.get("results_offset", 0):]
        if not new:
            return
        with self.p.results.open("a") as f:
            for line in new:
                try:
                    obj = json.loads(line)
                    obj.setdefault("team", tid)
                except json.JSONDecodeError:
                    obj = {"team": tid, "raw": line}
                f.write(json.dumps(obj) + "\n")
        with self.lock:
            t["results_offset"] = len(lines)
            self.save()

    def parallel(self, jobs: list) -> list:
        futs = [self.pool.submit(*job) for job in jobs]
        while True:
            _, pending = cf.wait(futs, timeout=1)
            if not pending:
                return [f.result() for f in futs]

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

    def request_checkpoint(self, reason: str, **extra) -> None:
        with self.lock:
            self.st["deferred_checkpoint"] = None
            cp = self.st.get("checkpoint")
            if cp:
                if reason not in cp["reason"]:
                    cp["reason"] += "; " + reason
                cp.update(extra)
            else:
                self.st["checkpoint"] = {"id": len(self.st["checkpoints"]), "reason": reason, "stage": "merge",
                                         "at": time.time(), **extra}
            self.save()
        self.ev(f"checkpoint requested: {reason}")

    def run_checkpoint(self) -> None:
        cp = self.st["checkpoint"]
        k = cp["id"]
        if cp.get("stage") == "merge" and not cp.get("announced"):
            self.ev(f"checkpoint c{k:02d}: {cp['reason']}")
            cp["announced"] = True
        self.queue_refactor()
        cl = self.st.get("code_cleanup") or {}
        refactor = cl.get("mode") == "refactor" and cl.get("stage") != "complete"
        order = ["rollback", "merge", *(["refactor"] if refactor else []), "reviews", "planner", "apply"]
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
            elif s == "apply":
                self.cp_apply(k)
                return
            with self.lock:
                cp["stage"] = order[order.index(s) + 1]
                cp["stage_started"] = time.time()
                self.save()

    def merge_teams(self, cp: dict) -> None:
        notes = []
        if not self.can_parallel():
            cp["merge_notes"] = notes
            return
        for tid in sorted(self.st["teams"]):
            if (self.st.get("code_cleanup") or {}).get("mode") == "refactor" and not self.team(tid).get("active"):
                continue
            if self.team(tid).get("workdir", ".") == "." or not (self.team_dir(tid) / ".git").exists():
                continue
            t, wd = self.team(tid), self.team_dir(tid)
            ws = t.get("workstream") or "?"
            try:
                fetch_team_branch(self.repo, wd, t["branch"])
                if git_ok(self.repo, "merge-base", "--is-ancestor", t["branch"], "HEAD"):
                    n = self.sync_clone(tid)
                    if n:
                        notes.append(n)
                    continue
                if dirty(self.repo, untracked=False):
                    notes.append(f"team {tid}'s work ({ws}) wasn't merged: the main checkout has uncommitted changes")
                    continue
                git(self.repo, "merge", "--no-ff", "--no-edit", "-m",
                    f"loop: merge team {tid} (workstream {ws})", t["branch"])
                notes.append(f"team {tid}'s work ({ws}) was merged into the main branch")
                n = self.sync_clone(tid)
                if n:
                    notes.append(n)
            except RuntimeError as e:
                if "untracked working tree files would be overwritten" in str(e):
                    notes.append(f"team {tid}'s work ({ws}) wasn't merged: it adds files that are already in the main "
                                 "checkout, untracked; move them aside and it merges at the next checkpoint")
                    continue
                subprocess.run(["git", "merge", "--abort"], cwd=self.repo, capture_output=True)
                notes.append(f"team {tid}'s work ({ws}) conflicts with the main branch; team t1 will integrate it "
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
            if k > 0 and v == "OFF_TRACK":
                with self.lock:
                    self.team(tid)["rot_flag"] = True
            with self.lock:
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
        v, det, _ = self.marker_turn(a, card, lambda f: self.planner_card(k, f), out, "PLAN", "CONTINUE",
                                     f"checkpoint c{k:02d} plan")
        if v == "NEEDS_HUMAN":
            with self.lock:
                self.st["checkpoint"]["swarm_authorized"] = True
        v, det = self.resolve_human(a, card, out, "PLAN", v, det, "CONTINUE")
        self.scan_record(a, out, {"checkpoint": k})
        self.check_proposal(a, k, started)
        if v == "COMPLETE":
            open_ms = self.unfinished_milestones()
            if open_ms:
                desc = ", ".join(f"{m['id']} ({m.get('status') or 'planned'})" for m in open_ms)
                self.ev(f"c{k:02d}: planner returned PLAN: COMPLETE with unfinished milestone(s): {desc}; asking to clarify")
                self.followup(
                    a,
                    f"You ended `{self.R(a, out)}` with `PLAN: COMPLETE`, but these milestones are not done or dropped: "
                    f"{desc}. Either keep working (write plan P{k + 1:03d} to `{self.R(a, self.p.plan)}` and end "
                    f"`{self.R(a, out)}` with `PLAN: CONTINUE`), mark any already-satisfied milestone done in `## Record` "
                    "(once every \"Done when\" criterion is met/moot and supported claims back it), or end with "
                    "`PLAN: NEEDS_HUMAN: <reason>` if the human should decide to end early. Then stop."
                )
                m = read_marker(out, "PLAN")
                if m:
                    v, det = m
                v, det = self.resolve_human(a, card, out, "PLAN", v, det, "CONTINUE")
                self.scan_record(a, out, {"checkpoint": k})
                self.check_proposal(a, k, started)
                open_ms = self.unfinished_milestones()
                if v == "COMPLETE" and open_ms:
                    desc = ", ".join(f"{m['id']} ({m.get('status') or 'planned'})" for m in open_ms)
                    reply = self.wait_for_human(
                        a,
                        f"the planner wants to end the loop (PLAN: COMPLETE), but these milestones are still open: "
                        f"{desc}. Reply 'complete' to end the loop anyway, or give guidance to continue.",
                        out,
                        "PLAN",
                    )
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
                    self.scan_record(a, out, {"checkpoint": k})
                    if v == "COMPLETE" and self.unfinished_milestones():
                        v = "CONTINUE"
            if v == "COMPLETE":
                return v

        def plan_problem():
            if mtime(self.p.plan) < started - 1:
                return f"you didn't write plan P{k + 1:03d} to `{self.R(a, self.p.plan)}`"
            ws = parse_plan(read_text(self.p.plan))
            if not ws:
                return f"`{self.R(a, self.p.plan)}` has no `## Workstream: <name>` sections"
            if len(ws) > self.max_teams():
                return f"the plan has {len(ws)} workstreams but at most {self.max_teams()} can run"
            return None

        asked = False
        while True:
            prob = plan_problem()
            if not prob:
                self.check_plan_milestones(a)
                return v
            if not asked:
                asked = True
                self.followup(a, f"Problem with your plan: {prob}. Fix `{self.R(a, self.p.plan)}` (format in "
                                 "PROTOCOL.md), then stop.")
                continue
            if k > 0 and parse_plan(read_text(self.p.plan)):
                self.ev(f"the planner's new plan is unusable ({prob}); keeping the current plan")
                return v
            reply = self.wait_for_human(a, f"the planner's plan is unusable: {prob}. Give it guidance, or fix "
                                           f"{rel(self.p.plan, self.repo)} yourself and answer 'done'", self.p.plan, None)
            if reply and reply.strip().lower() not in ("done", "ok", "fixed"):
                self.followup(a, f"The human says: {reply} Now write a valid plan to `{self.R(a, self.p.plan)}`.")
            started = 0.0

    def plan_milestones_problem(self):
        known = {m["id"] for m in self.milestones()}
        cleaning = bool(self.st.get("code_cleanup"))  # the cleanup workstream advances no milestone
        bad = [name for slug, name, body in parse_plan(read_text(self.p.plan))
               if plan_milestone(body) not in known and not (cleaning and is_cleanup(slug))]
        return (f"these workstreams don't name one of the milestones ({', '.join(sorted(known))}): "
                + ", ".join(bad)) if bad else None

    def check_plan_milestones(self, a: Agent) -> None:
        if not self.record_on():
            return
        prob = self.plan_milestones_problem()
        if prob:
            self.followup(a, f"In `{self.R(a, self.p.plan)}`, {prob}. Give each workstream a `### Milestone` section "
                             "with the id of the milestone it advances, then stop.")
            prob = self.plan_milestones_problem()
            if prob:
                self.ev(f"the plan doesn't tie every workstream to a milestone ({prob})")

    def cp_apply(self, k: int) -> None:
        cp = self.st["checkpoint"]
        v = cp.get("plan_value", "CONTINUE")
        self.done_now = []
        applied = self.apply_record(k)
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
        starting = bool(cl and cl.get("status") == "queued" and cl.get("planned_at") == k and v != "COMPLETE")
        assigned = {}
        if v != "COMPLETE":
            ws = parse_plan(read_text(self.p.plan))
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
        old_milestones = {self.team(tid).get("milestone") for tid in self.active_teams()}
        label = f"D{k + 1:03d}"
        summary = {tid: (w[0], first_line_of(w[2] or "", "Objective")) for tid, w in assigned.items()}
        for tid, (slug, name, body) in sorted(assigned.items()):
            if tid not in self.st["teams"] or f"{tid}.coder" not in self.st["agents"]:
                self.add_team(tid)
            t = self.team(tid)
            changed = t.get("workstream") != slug
            was_completed = bool(t.get("directive_completed"))
            assignment_boundary = changed or was_completed
            old_ms = t.get("milestone")
            new_ms = plan_milestone(body) if body is not None else old_ms
            ms_changed = bool(old_ms and new_ms and new_ms != old_ms)
            no_ms_switch = changed and not old_ms and not new_ms
            rot = bool(t.get("rot_flag"))
            if self.is_isolated(tid) and not t.get("active") and (self.team_dir(tid) / ".git").exists():
                note = self.sync_clone(tid)
                if note:
                    self.ev(note)
            if body is not None:
                others = [f"- `{s}` (team {o}): {obj or 'see PLAN.md'}" for o, (s, obj) in sorted(summary.items())
                          if o != tid]
                text = (f"# Directive {label} · workstream `{slug}` (team {tid})\n"
                        f"_From the planner's plan P{k + 1:03d} at checkpoint c{k:02d}. The full plan is in "
                        f"`{cfg.LOOP}/PLAN.md`._\n\n{body}\n")
                if others:
                    text += ("\n## Other workstreams running in parallel\nStay out of their areas unless your directive "
                             "says otherwise.\n" + "\n".join(others) + "\n")
                if starting and tid == cfg.LEAD:
                    text += cleanup_directive(cl, now, base, self.rules.get("cleanup", ""), cited_files(self.repo))
                if self.is_isolated(tid):
                    self.ensure_clone(tid)
                self.loop_dir(tid).mkdir(parents=True, exist_ok=True)
                (self.loop_dir(tid) / "DIRECTIVE.md").write_text(text)
                (self.p.directives / f"{label}-{tid}.md").write_text(text)
            with self.lock:
                t.update(active=True, workstream=slug, title=name, steps_since_cp=0, cp_steps=[],
                         directive_held_back=False, rot_flag=False, directive_completed=False,
                         local_replans_since_cp=0, health=new_health(), error=None)
                if changed and not t.get("wait"):
                    t["wait_review_wake"] = None
                if body is not None:
                    t.update(directive=label, new_directive=True, milestone=new_ms,
                             independent_continuation=_independent_continuation(body))
                    sw_spec = parse_swarm_spec(body)
                    if sw_spec and not t.get("swarm"):
                        if cp.get("swarm_authorized"):
                            t["pending_swarm"] = {
                                "goal": sw_spec.get("goal") or first_line_of(body, "Objective") or name,
                                "explorers": sw_spec.get("explorers"),
                                "max_rounds": sw_spec.get("max_rounds"),
                                "model_strategy": sw_spec.get("models"),
                                "max_local_heavy": sw_spec.get("max_local_heavy"),
                                "approaches": sw_spec.get("approaches") or [],
                                "dev_eval": sw_spec.get("dev_eval") or "",
                                "held_out": sw_spec.get("held_out") or "",
                                "authorized_by": "human_checkpoint",
                            }
                            self.ev(f"{tid}: authorized swarm queued from checkpoint c{k:02d}")
                        else:
                            self.ev(f"{tid}: ignored unprompted ### Swarm block in PLAN.md (swarms require human request or approval)")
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
        retired_swarms = []
        with self.lock:
            for tid, t in self.st["teams"].items():
                if tid not in assigned and t.get("active"):
                    t["active"] = False
                    if t.get("swarm"):
                        retired_swarms.append((tid, t["swarm"]))
                        t["swarm"] = None
                        t["phase"] = "coder"
                    self.ev(f"team {tid} (workstream {t.get('workstream')}) finished")
            cp_entry = {"id": k, "reason": cp["reason"], "plan": v, "tag": tag, "at": time.time(),
                        "teams": {tid: w[0] for tid, w in assigned.items()}}
            if commit:
                cp_entry["commit"] = commit
            if memory.get("error"):
                cp_entry["skill_error"] = memory["error"]
            elif memory:
                self.st["skill_version"] = memory["version"]
            cp_entry["skill_version"] = self.st.get("skill_version", "")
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
            self.save()
        for rtid, rsw in retired_swarms:
            self._close_swarm_agents(rtid, rsw)
            self._cleanup_round_worktrees(rsw)
        self.feed_add({"kind": "checkpoint", "id": k, "reason": cp["reason"], "plan": v, "tag": tag,
                       "teams": {tid: {"workstream": w[0], "milestone": self.team(tid).get("milestone"),
                                       "directive": self.team(tid).get("directive"), "new_directive": w[2] is not None}
                                 for tid, w in sorted(assigned.items())},
                       "merge_notes": cp.get("merge_notes") or [],
                       **({"assessments": cp.get("assessments")} if cp.get("assessments") else {}),
                       "digest": strip_markers(section(read_text(self.p.cp(k) / "planner.md"), "For the human")),
                       "record": [c.get("line") or c["do"].replace("_", " ") for c in applied]})
        if cfg.SLIDES_AFTER_CHECKPOINT and self.record_on():
            self.request_slides(f"checkpoint c{k:02d}", after_plain=True)
        self.request_briefing(f"checkpoint c{k:02d}")
        for tid in self.active_teams():
            try:
                self.ensure_team_agents(tid)
            except (HerdrError, RuntimeError) as e:
                self.alert(f"couldn't start team {tid}: {e}")
        teams_txt = ", ".join(f"{tid}: {w[0]}" for tid, w in sorted(assigned.items())) or "no teams"
        self.ev(f"c{k:02d} done: planner -> {v}; {teams_txt}" + (f"; tagged {tag}" if tag else ""))
        self.archive_old()
        self.storage_hygiene(k)
        self.fire_event("next_checkpoint")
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

    def do_rollback(self, cp: dict) -> None:
        k = cp.get("rollback_to")
        tag = next((c.get("tag") for c in self.st["checkpoints"] if c["id"] == k), None)
        if not tag or dirty(self.repo):
            self.alert("rollback skipped: " + ("that checkpoint has no git tag" if not tag else
                                               "the main checkout has uncommitted changes"))
            return
        stamp = f"hl-{self.st['run_id']}-abandoned-{int(time.time())}"
        git(self.repo, "tag", "-f", stamp)
        git(self.repo, "reset", "--hard", tag)
        sha = git(self.repo, "rev-parse", tag)
        for tid in sorted(self.st["teams"]):
            wd = self.team_dir(tid)
            if not self.is_isolated(tid) or not (wd / ".git").exists():
                continue
            try:
                if is_worktree(wd):
                    git(self.repo, "tag", "-f", f"{stamp}-{tid}", git_head(wd) or sha)
                    git(wd, "reset", "--hard", sha)
                else:
                    git(self.repo, "fetch", "--quiet", str(wd), f"+HEAD:refs/tags/{stamp}-{tid}")
                    git(wd, "fetch", "--quiet", "origin")
                    git(wd, "reset", "--hard", sha)
            except RuntimeError as e:
                self.ev(f"couldn't roll back {tid}'s checkout: {e}")
        with self.lock:
            for a in self.st["agents"].values():
                a["fresh"] = True
                a["compact"] = False
                a["compact_status"] = None
                a["compact_cooldown"] = 0
                a.pop("compact_explicit", None)
            self.st["deferred_checkpoint"] = None
            self.st["skill_version"] = next((c.get("skill_version", "") for c in self.st["checkpoints"]
                                              if c["id"] == k), "")
            for t in self.st["teams"].values():
                t.pop("skill_selection", None)
                t.update(wait=None, wait_review_wake=None, integrate=[], local_replans_since_cp=0,
                         handoff_floor=max(int(t.get("handoff_floor") or 0), int(t.get("last_step") or 0)))
            save_json(self.p.pending, {"events": [c for c in self.pending_record() if c.get("by") == "human"]})
        self.feed_add({"kind": "rollback", "to": k, "kept_under": stamp})
        self.alert(f"rolled back to c{k:02d}; the abandoned work is kept under tags {stamp}*. Re-planning.", False)

    def archive_old(self) -> None:
        def pack(items: list, dest: Path, base: Path) -> None:
            if dest.exists():
                dest = dest.with_name(dest.name.replace(".tar.gz", f"-{int(time.time())}.tar.gz"))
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
        cutoff = time.time() - cfg.ARCHIVE_INBOX_AFTER_DAYS * 86400
        for tid in sorted(self.st["teams"]):
            ld = self.loop_dir(tid)
            try:
                steps = sorted(int(x.name) for x in (ld / "steps").iterdir()
                               if x.is_dir() and x.name.isdigit()) if (ld / "steps").exists() else []
                old = steps[:-keep] if len(steps) > keep else []
                if old:
                    pack([ld / "steps" / f"{n:04d}" for n in old], ld / "archive" / f"steps-{old[0]:04d}-{old[-1]:04d}.tar.gz", ld)
                cps = sorted(x for x in (ld / "checkpoints").iterdir() if x.is_dir()) if (ld / "checkpoints").exists() else []
                if len(cps) > cfg.KEEP_CHECKPOINTS_LIVE:
                    oldc = cps[:-cfg.KEEP_CHECKPOINTS_LIVE]
                    pack(oldc, ld / "archive" / f"checkpoints-{oldc[0].name}-{oldc[-1].name}.tar.gz", ld)
                inbox = ld / "inbox"
                olda = [f for f in inbox.iterdir() if mtime(f) < cutoff] if inbox.exists() else []
                if olda:
                    pack(olda, ld / "archive" / f"inbox-{time.strftime('%Y%m%d')}.tar.gz", ld)
            except OSError as e:
                self.ev(f"archiving skipped for {tid}: {e}")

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

    # ── threads ──
    def hold_needed(self, tid: str) -> bool:
        t = self.team(tid)
        # A requested checkpoint waits for assigned steps, including across a coordinator restart.
        if (self.st.get("paused") or self.stop_req.is_set() or (self.st.get("checkpoint") and not t.get("step"))
                or t.get("error") or not t.get("active") or self.st.get("phase") == "done"):
            return True
        if self.st.get("deferred_checkpoint") and not t.get("step"):
            return not self._team_can_continue_deferred(tid)
        return False

    def team_loop(self, tid: str) -> None:
        while not self.exiting.is_set():
            t = self.team(tid)
            if not t.get("active") or self.st.get("phase") == "done":
                self.parked[tid] = True
                return
            try:
                ph = t["phase"]
                if self.stop_req.is_set() or t.get("error") or (ph in ("coder", "wait", "swarm") and self.hold_needed(tid)):
                    self.parked[tid] = True
                    while (self.st.get("research_sessions") or self.hold_needed(tid)) and t.get("active") and not self.exiting.is_set():
                        time.sleep(0.5)
                    self.parked[tid] = False
                    continue
                if ph == "coder" and not t.get("step") and t.get("directive_completed"):
                    # A peer may have stalled after this team finished its directive.
                    if not self.st.get("deferred_checkpoint") or not self.local_replan_team(tid):
                        self.request_checkpoint(f"team {tid}: completed directive requires a checkpoint")
                    continue
                if ph == "coder" and t.get("pending_swarm") and not t.get("step") and not t.get("swarm"):
                    with self.lock:
                        ps = t.pop("pending_swarm", None)
                        self.save()
                    if ps:
                        self.start_swarm(tid, **ps)
                        continue
                if ph == "coder":
                    self.phase_coder(tid)
                elif ph == "review":
                    self.phase_review(tid)
                elif ph == "wait":
                    self.phase_wait(tid)
                elif ph == "swarm":
                    self.phase_swarm(tid)
            except StopLoop:
                continue
            except AgentGone as e:
                self.alert(f"team {tid} lost contact with an agent: {e}. Check its terminal, then resume.")
                with self.lock:
                    t["error"] = str(e)
                    t["local_error"] = True
                    self.save()
            except Exception as e:
                cfg.log.error("team %s crashed:\n%s", tid, traceback.format_exc())
                self.alert(f"team {tid} hit an error ({e}); it's paused. Check the log, then /resume.")
                with self.lock:
                    t["error"] = str(e)
                    t["local_error"] = False
                    self.save()

    def sync_threads(self) -> None:
        if self.stop_req.is_set() or self.st.get("research_sessions"):
            return
        for tid in self.active_teams():
            th = self.threads.get(tid)
            if not th or not th.is_alive():
                self.parked[tid] = False
                th = threading.Thread(target=self.team_loop, args=(tid,), daemon=True, name=f"team-{tid}")
                self.threads[tid] = th
                th.start()

    def all_parked(self) -> bool:
        for tid in self.active_teams():
            th = self.threads.get(tid)
            if th and th.is_alive() and not self.parked.get(tid):
                return False
        return True

    def checkpoint_waiters(self) -> list:
        """Teams still blocking a pending or deferred checkpoint, with distinct cause and action."""
        if not self.st.get("checkpoint") and not self.st.get("deferred_checkpoint"):
            return []
        out = []
        for tid in self.active_teams():
            b = self._team_block_reason(tid)
            if b:
                out.append(b)
        return out

    def main_loop(self) -> None:
        self.queue_refactor()  # an older run may still be in its single-team cleanup
        self.sync_threads()
        while True:
            if self.recheck.is_set():
                self.recheck.clear()
                try:
                    self.ensure_all_agents()
                except (HerdrError, RuntimeError) as e:
                    self.alert(f"couldn't restart agents: {e}")
            if self.st.get("phase") == "done":
                if self.record_on() and (self.deck_busy or self.st.get("deck_requests")):
                    time.sleep(1)
                    continue
                self.ev("run complete (use `run --fresh` to start a new one)")
                return
            if (self.stop_req.is_set() and self.all_parked() and not self.st["pending"]
                    and not self.st.get("review_errors") and not self.deck_busy):
                raise StopLoop("stop requested")
            self._reconcile_deferred_checkpoint()
            if (self.st.get("checkpoint") and not self.st.get("paused") and self.all_parked()
                    and not any(self.team(tid).get("step") for tid in self.active_teams())):
                try:
                    self.run_checkpoint()
                except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as e:
                    cl = self.st.get("code_cleanup") or {}
                    if cl.get("mode") != "refactor":
                        raise
                    with self.lock:
                        cl["error"] = str(e)
                        self.st["paused"] = True
                        self.save()
                    self.alert(f"Refactoring paused. {e}. Check the worktrees and resume.")
                except AgentGone as e:
                    self.alert(f"checkpoint stalled: {e}. Check the planner's and reviewers' terminals, then resume.")
                    with self.lock:
                        self.st["paused"] = True
                        self.save()
                self.sync_threads()
                continue
            self.sync_threads()
            now = time.monotonic()
            if now - self._last_disk_check >= 60.0:
                self._last_disk_check = now
                self.check_disk_guard()
            time.sleep(0.5)

    def hard_exit(self, code: int = 130) -> None:
        try:
            self.ev("stopped now. The agents keep running; resume any time.")
            self.exiting.set()
            self.stop_brainstorming()
            self.save()
            self.stop_server()
            logging.shutdown()
        finally:
            os._exit(code)

    def run(self) -> int:
        signal.signal(signal.SIGINT, signal.default_int_handler)
        signal.signal(signal.SIGTERM, lambda *_: self.hard_exit(143))
        self.prepare_files()
        self.flush_steps(recover=True)
        self.start_server()  # before the agents, so the app can show "starting"
        hard, code = False, 0
        try:
            self.starting = True
            warn = herdr_check()
            if warn:
                self.ev(f"note: {warn}")
            self.ev("starting the agents in herdr")
            try:
                self.ensure_all_agents()
            except (HerdrError, RuntimeError, OSError) as e:
                self.ev(f">>> couldn't start the agents: {e}")
                code = 1
                return code
            finally:
                self.starting = False
            threading.Thread(target=self.console, daemon=True).start()
            threading.Thread(target=self.deck_worker, daemon=True, name="slides").start()
            threading.Thread(target=self.briefing_worker, daemon=True, name="briefing").start()
            threading.Thread(target=self.blocked_watch, daemon=True, name="blocked").start()
            self.deck_wake.set()
            print(f"\nOpen the {cfg.APP_TITLE} app (`sloop` or `{Path(sys.argv[0]).name} app`), "
                  "or type plain language here (/help).\n", flush=True)
            self.main_loop()
        except StopLoop as e:
            self.ev(f"stopped ({e}). The agents keep running; resume any time.")
        except KeyboardInterrupt:
            hard, code = True, 130
            self.ev("stopped now. The agents keep running; resume any time.")
        finally:
            self.exiting.set()
            self.stop_brainstorming()
            for a in self.agents.values():
                a.set("idle")
            self.save()
            self.stop_server()
            logging.shutdown()
            if hard:
                os._exit(code)
        self.pool.shutdown(wait=False, cancel_futures=True)
        return code

    # ── conversations ──
    def write_status_md(self) -> None:
        from .cli import format_status
        self.p.status_md.write_text(f"# Loop status, {time.strftime('%Y-%m-%d %H:%M')}\n\n"
                                    + format_status(self.status(), plain=True) + "\n")

    def converse(self, a: Agent, text: str, qid: str = ""):
        q = None
        with self.lock:
            if qid:
                q = next((x for x in self.st["pending"] if x["id"] == qid), None)
                if not q:
                    raise ValueError(f"no open question {qid}")
                a = self.find_agent(q["agent"])
                q.setdefault("thread", []).append({"who": "you", "text": text[:4000], "t": time.time()})
            self.st["msg_seq"] += 1
            mid = f"m{self.st['msg_seq']:04d}"
            self.save()
        inbox = self.loop_dir(a.team) / "inbox"
        card, reply, actions = inbox / f"{mid}.task.md", inbox / f"{mid}.reply.md", inbox / f"{mid}.actions.json"
        if not q:
            self.say_convo("you", (f"@{a.label} " if a.role != "planner" else "") + text, kind="msg", to=a.label)
        if a.lock.locked():
            yield {"msg": f"{a.label} is busy ({a.activity}); your message goes in when it finishes..."}
        else:
            yield {"msg": f"{a.label} is thinking..."}
        if a.role == "planner" and not q:
            self.write_status_md()
        self.turn(a, card, lambda f: self.message_card(a, mid, text, reply, actions, f, q),
                  lambda: True if reply.exists() else None,
                  f"Please write your reply to `{self.R(a, reply)}` now.", "message from the human",
                  keep=bool(q))
        answer = read_text(reply).strip() or "(no reply)"
        if q:
            with self.lock:
                q["thread"].append({"who": a.label, "text": answer[:6000], "t": time.time()})
                self.save()
            yield {"ok": True, "msg": f"{a.label}: {answer}"}
            return
        done = []
        if a.role == "planner" and actions.exists():
            acts = None
            for attempt in range(2):
                try:
                    data = json.loads(read_text(actions))
                    acts = data.get("actions", []) if isinstance(data, dict) else data
                    break
                except json.JSONDecodeError as e:
                    if attempt:
                        break
                    self.followup(a, f"`{self.R(a, actions)}` isn't valid JSON ({e}). Rewrite it as "
                                     '{"actions": [...]} and stop.')
            done = self.apply_actions(acts or [])
        self.say_convo(a.label, answer + (("\n\nDone: " + "; ".join(done)) if done else ""), kind="msg", done=done,
                       reply=answer[:4000])
        yield {"ok": True, "msg": f"{a.label}: {answer}" + (("\n\nDone: " + "; ".join(done)) if done else "")}

    def apply_actions(self, acts: list) -> list:
        done = []
        for act in acts:
            if not isinstance(act, dict):
                continue
            do = str(act.get("do", "")).lower()
            try:
                if do in ("pause", "resume"):
                    with self.lock:
                        self.st["paused"] = do == "pause"
                        if do == "resume":
                            for t in self.st["teams"].values():
                                t["error"] = None
                        self.save()
                    done.append("paused the loop" if do == "pause" else "resumed the loop")
                elif do == "stop":
                    self.stop_req.set()
                    done.append("stopping after the current turns")
                elif do == "checkpoint":
                    self.request_checkpoint(act.get("reason") or "the human asked for a re-plan")
                    done.append("a checkpoint will run after the teams' current steps")
                elif do == "tell":
                    targets = self.find_agents(act.get("to", "all"))
                    with self.lock:
                        for x in targets:
                            self.st["tells"].setdefault(x.id, []).append(str(act.get("text", "")))
                        self.save()
                    done.append("queued a message for " + ", ".join(x.label for x in targets))
                elif do == "note":
                    self.add_note(str(act.get("text", "")), by="planner")
                    done.append("added a standing note")
                elif do == "order":
                    oid = self.add_order(act.get("when"), act.get("event"), str(act.get("then", "notify")).lower(),
                                         milestone=act.get("milestone"), by="planner", replaces=act.get("replaces"))
                    o = next(x for x in self.st["orders"] if x["id"] == oid)
                    done.append(f"added standing order {oid} ({self.order_text(o).replace(' → ', ', then ')})"
                                + (f", replacing {o['replaces']}" if o.get("replaces") else ""))
                elif do == "cancel_order":
                    done.append(self.cancel_order(str(act.get("id", "")), by="planner"))
                elif do == "set" and "checkpoint_every" in act:
                    with self.lock:
                        self.st["checkpoint_every"] = max(1, int(act["checkpoint_every"]))
                        self.save()
                    done.append(f"checkpoints every {self.N} steps")
                elif do == "restart":
                    a = self.find_agent(act.get("agent", ""))
                    with self.lock:
                        self.st["agents"][a.id]["fresh"] = True
                        self.save()
                    done.append(f"{a.label}'s context resets before its next task")
                elif do == "swarm":
                    tid = str(act.get("team") or cfg.LEAD).strip().lower()
                    if tid not in self.st["teams"] or not self.team(tid).get("active"):
                        raise ValueError(f"team '{tid}' is not active")
                    if not self.can_parallel():
                        raise ValueError("swarm exploration requires a git repository with at least one commit on a branch")
                    t = self.team(tid)
                    if t.get("swarm") or t.get("pending_swarm"):
                        raise ValueError(f"team {tid} already has an active or queued swarm")
                    goal = str(act.get("goal") or t.get("title") or t.get("workstream") or "Swarm exploration").strip()
                    spec = {
                        "goal": goal,
                        "explorers": act.get("explorers"),
                        "max_rounds": act.get("max_rounds"),
                        "model_strategy": act.get("models") or act.get("model_strategy"),
                        "max_local_heavy": act.get("max_local_heavy"),
                        "approaches": act.get("approaches") if isinstance(act.get("approaches"), list) else [],
                        "dev_eval": str(act.get("dev_eval") or ""),
                        "held_out": str(act.get("held_out") or ""),
                        "authorized_by": "human_direct",
                    }
                    with self.lock:
                        t["pending_swarm"] = spec
                        self.save()
                    k_eff = max(2, min(cfg.SWARM_MAX_EXPLORERS, int(spec["explorers"] or cfg.SWARM_MAX_EXPLORERS)))
                    done.append(f"queued a {k_eff}-explorer swarm on {tid} ({goal[:80]})")
                elif do:
                    done.append(f"skipped unknown action '{do}'")
            except (ValueError, TypeError) as e:
                done.append(f"couldn't {do}: {e}")
        for d in done:
            self.ev("action: " + d)
        return done

    def add_note(self, text: str, by: str = "you") -> int:
        items = split_note_input(text)
        if not items:
            raise ValueError("empty note")
        date = time.strftime("%Y-%m-%d")
        with self.lock:
            existing = read_text(self.p.notes)
            blocks = [format_note_block(it, date=date, by=by) for it in items]
            if not existing.strip():
                content = "# Standing instructions from the human\n\n" + "\n".join(blocks) + "\n"
            else:
                sep = "" if existing.endswith("\n") else "\n"
                content = existing + sep + "\n".join(blocks) + "\n"
            self.p.notes.write_text(content)
        for tid in self.active_teams():
            self.mirror_shared(tid)
        return len(items)

    def notes_list(self) -> list:
        return parse_notes_items(read_text(self.p.notes))

    def paused_notes_list(self) -> list:
        from .util import _note_summary_fields
        out = []
        for idx, p in enumerate(self.st.get("paused_notes") or [], 1):
            text = str(p.get("text") or "").strip()
            title, body, collapsible = _note_summary_fields(text)
            out.append({
                "n": idx, "date": p.get("date", ""), "by": p.get("by", ""), "text": text,
                "title": title, "body": body, "collapsible": collapsible, "active": False,
            })
        return out

    def edit_note(self, n: int, new_text: str) -> str:
        new_text = (new_text or "").strip()
        if not new_text:
            raise ValueError("empty note")
        with self.lock:
            raw = read_text(self.p.notes)
            blocks = parse_notes_blocks(raw)
            if not 1 <= n <= len(blocks):
                raise ValueError(f"no note {n}")
            b = blocks[n - 1]
            lines = raw.splitlines()
            formatted = format_note_block(new_text, date=b["date"] or time.strftime("%Y-%m-%d"),
                                          by=b["by"] or "you").splitlines()
            lines[b["start"]:b["end"]] = formatted
            self.p.notes.write_text("\n".join(lines).rstrip() + "\n")
        for tid in self.active_teams():
            self.mirror_shared(tid)
        return "Updated the rule. Every agent re-reads NOTES.md with its next task."

    def toggle_note(self, which: str, n: int) -> str:
        if which == "active":
            with self.lock:
                raw = read_text(self.p.notes)
                blocks = parse_notes_blocks(raw)
                if not 1 <= n <= len(blocks):
                    raise ValueError(f"no note {n}")
                b = blocks[n - 1]
                lines = raw.splitlines()
                del lines[b["start"]:b["end"]]
                self.p.notes.write_text(("\n".join(lines).rstrip() + "\n") if any(x.strip() for x in lines) else "")
                self.st.setdefault("paused_notes", []).append({
                    "text": b["text"], "date": b["date"], "by": b["by"], "paused_at": time.time(),
                })
                self.save()
            for tid in self.active_teams():
                self.mirror_shared(tid)
            return "Paused the rule. Agents won't see it until you resume it."
        if which == "paused":
            with self.lock:
                paused = self.st.setdefault("paused_notes", [])
                if not 1 <= n <= len(paused):
                    raise ValueError(f"no paused note {n}")
                item = paused.pop(n - 1)
                existing = read_text(self.p.notes)
                block = format_note_block(item["text"], date=item.get("date") or time.strftime("%Y-%m-%d"),
                                          by=item.get("by") or "you")
                if not existing.strip():
                    content = "# Standing instructions from the human\n\n" + block + "\n"
                else:
                    sep = "" if existing.endswith("\n") else "\n"
                    content = existing + sep + block + "\n"
                self.p.notes.write_text(content)
                self.save()
            for tid in self.active_teams():
                self.mirror_shared(tid)
            return "Resumed the rule. Every agent re-reads NOTES.md with its next task."
        raise ValueError("expected 'active' or 'paused'")

    def remove_note(self, n: int, which: str = "active") -> str:
        if which == "paused":
            with self.lock:
                paused = self.st.setdefault("paused_notes", [])
                if not 1 <= n <= len(paused):
                    raise ValueError(f"no paused note {n}")
                paused.pop(n - 1)
                self.save()
            return "Removed the paused rule."
        with self.lock:
            raw = read_text(self.p.notes)
            blocks = parse_notes_blocks(raw)
            if not 1 <= n <= len(blocks):
                raise ValueError(f"no note {n}")
            b = blocks[n - 1]
            lines = raw.splitlines()
            del lines[b["start"]:b["end"]]
            self.p.notes.write_text(("\n".join(lines).rstrip() + "\n") if any(x.strip() for x in lines) else "")
        for tid in self.active_teams():
            self.mirror_shared(tid)
        return "Removed the rule. Every agent re-reads NOTES.md with its next task."

    def replace_notes(self, raw_md: str) -> str:
        text = (raw_md or "").strip()
        with self.lock:
            if not text:
                self.p.notes.write_text("")
            else:
                if not text.startswith("#"):
                    text = "# Standing instructions from the human\n\n" + text
                self.p.notes.write_text(text + "\n")
        for tid in self.active_teams():
            self.mirror_shared(tid)
        return "Saved NOTES.md. Every agent re-reads it with its next task."

    def cancel_order(self, oid: str, by: str = "you") -> str:
        with self.lock:
            o = next((x for x in self.st["orders"] if x["id"].lower() == oid.lower() and x["active"]), None)
            if not o:
                raise ValueError(f"no active order {oid}")
            o["active"], o["cancelled"] = False, {"t": time.time(), "by": by}
            self.save()
        return f"cancelled {o['id']}"

    def orders_view(self) -> dict:
        def one(o):
            return dict({k: o[k] for k in ("id", "when", "event", "then", "milestone", "by", "created", "fired",
                                           "cancelled", "replaced_by", "replaces", "acked") if o.get(k) is not None},
                        text=self.order_text(o))
        os_ = self.st["orders"]
        return {"active": [one(o) for o in os_ if o["active"]],
                "fired": [one(o) for o in os_ if o.get("fired") and not o.get("acked")],
                "history": [one(o) for o in os_ if not o["active"]][-15:]}

    # ── status & telemetry ──
    def health_summary(self) -> dict:
        steps = [e for e in jsonl_dicts(self.p.feed, 300) if e.get("kind") == "step"]
        total = len(steps)
        single = sum(1 for e in steps if e.get("single_reviewed") or any(
            v in ("SKIPPED", "MISSING", "UNAVAILABLE") for v in (e.get("verdicts") or {}).values()))
        dual = max(0, total - single)
        pass_ok = sum(1 for e in steps if (e.get("verdicts") or {}) and all(
            v == "OK" for v in (e.get("verdicts") or {}).values()))
        now = time.time()
        long_turns = []
        for a in self.agents.values():
            if a.team is not None and not self.team(a.team).get("active"):
                continue
            mins = int((now - a.since) / 60)
            if a.activity not in ("idle", "background job running") and mins >= 60:
                long_turns.append({"agent": a.label, "activity": a.activity, "min": mins})
        dc = self.st.get("deferred_checkpoint")
        dc_view = ({"due_min": int((now - float(dc.get("due_at") or now)) / 60),
                    "reason": dc.get("reason") or "", "stalled": bool(dc.get("stalled")),
                    "extra_steps": dict(dc.get("extra_steps") or {})}
                   if isinstance(dc, dict) else None)
        return {
            "steps_total": total,
            "dual_reviewed": dual,
            "single_reviewed": single,
            "dual_rate": round(100 * dual / total) if total else 100,
            "ok_rate": round(100 * pass_ok / total) if total else None,
            "long_turns": long_turns,
            "checkpoint_waiters": self.checkpoint_waiters(),
            "deferred_checkpoint": dc_view,
            "headless_reviewers": bool(cfg.HEADLESS_REVIEWERS),
            "disk_alerts": storage_alerts_fast(self.repo),
        }

    def status(self) -> dict:
        with self.lock:
            st = self.st
            last = st["checkpoints"][-1] if st["checkpoints"] else None
            cp = st.get("checkpoint")
            teams = []
            for tid in sorted(st["teams"]):
                t = st["teams"][tid]
                if not t.get("active"):
                    continue
                w = t.get("wait") or self.refactor_waits.get(tid)
                teams.append({"id": tid, "workstream": t.get("workstream"), "directive": t.get("directive"),
                              "plain": directive_plain(self.p.root, t.get("directive"), tid).get("title"),
                              "phase": t["phase"], "step": t.get("step") or t.get("last_step"),
                              "steps_since_cp": t.get("steps_since_cp", 0), "wait": w,
                              "wait_log": self.wait_log_info(tid, w) if w else None,
                              "error": t.get("error"), "parked": bool(self.parked.get(tid)),
                              "swarm": self.swarm_status(tid),
                              "pending_swarm": bool(t.get("pending_swarm")),
                              "agents": {r: (self.agents[f"{tid}.{r}"].activity,
                                             int((time.time() - self.agents[f"{tid}.{r}"].since) / 60))
                                         for r in cfg.TEAM_ROLES}})
            pl = self.agents["planner"]
            return {
                "repo": str(self.repo), "run": st["run_id"], "phase": st.get("phase"),
                "paused": bool(st.get("paused")), "stopping": self.stop_req.is_set(), "starting": self.starting,
                "plan": f"P{st.get('plan_no', 0):03d}",
                "last_checkpoint": f"c{last['id']:02d}" if last else None,
                "checkpoint": {"id": cp["id"], "reason": cp["reason"], "stage": cp.get("stage")} if cp else None,
                "every": self.N, "planner": (pl.activity, int((time.time() - pl.since) / 60)), "teams": teams,
                "pending": [{k: q[k] for k in ("id", "agent", "reason", "question")} for q in st["pending"]],
                "review_errors": list(st.get("review_errors", [])),
                "orders": [{"id": o["id"], "text": self.order_text(o)} for o in st["orders"] if o["active"]],
                "convo": [{"t": time.strftime("%H:%M", time.localtime(c["t"])), "who": c["who"], "text": c["text"]}
                          for c in st["convo"][-6:]],
                "events": [f"{time.strftime('%H:%M', time.localtime(t))} {m}" for t, m in list(self.events)[-8:]],
            }

    def summaries(self) -> list:
        clean = strip_markers
        out = []
        last = self.st["checkpoints"][-1] if self.st["checkpoints"] else None
        if last:
            digest = clean(section(read_text(self.p.cp(last["id"]) / "planner.md"), "For the human"))
            if digest:
                out.append({"title": f"Planner, at checkpoint c{last['id']:02d}", "text": digest})
        for tid in self.active_teams():
            t = self.team(tid)
            n = t.get("last_step")
            if n:
                s = clean(section(read_text(self.step_dir(tid, n) / "coder.md"), "For the human"))
                if s:
                    out.append({"title": f"Team {tid} ({t.get('workstream')}), step {n}", "text": s})
        return out

    def brief(self) -> str:
        return "\n\n".join(f"■ {s['title']}\n{s['text']}" for s in self.summaries()) or "No summaries yet."

    def gui_state(self) -> dict:
        s = self.status()
        with self.lock:
            s["convo"] = [{"t": time.strftime("%H:%M", time.localtime(c["t"])), "who": c["who"], "text": c["text"]}
                          for c in self.st["convo"][-40:]]
            live = [a for a in self.agents.values() if a.team is None or self.team(a.team).get("active")]
            s["agents_list"] = [a.label for a in live]
            s["agents_info"] = [{"label": a.label, "name": a.name, "role": a.role, "team": a.team, "kind": a.kind,
                                 "model": (self.st["agents"].get(a.id, {}).get("model")
                                           or cfg.agent_model_label(
                                               a.kind, a.role,
                                               args=self.running_args(a),
                                           )),
                                 "approach": self.st["agents"].get(a.id, {}).get("approach") or "",
                                 "swarm_slot": self.st["agents"].get(a.id, {}).get("swarm_slot") or "",
                                 "activity": a.activity, "min": int((time.time() - a.since) / 60),
                                 "turns": int(self.st["agents"].get(a.id, {}).get("turns", 0) or 0),
                                 "turns_since_reset": int(
                                     self.st["agents"].get(a.id, {}).get(
                                         "turns_since_reset",
                                         self.st["agents"].get(a.id, {}).get("turns", 0),
                                     ) or 0
                                 ),
                                 "held": self.hold_left(a),
                                 "headless": bool(cfg.HEADLESS_REVIEWERS and a.role in cfg.REVIEW_ROLES)} for a in live]
            s["pid"] = os.getpid()
            cps_raw = list(self.st["checkpoints"][-20:])
            cps_total = len(self.st["checkpoints"])
            run_id = str(self.st.get("run_id") or "")
        s["checkpoints_total"] = cps_total
        s["checkpoint_list"] = checkpoint_list_view(self.repo, cps_raw, run_id=run_id, limit=20)
        s["summaries"] = self.summaries()
        s["record"] = self.record_summary()
        s["health"] = self.health_summary()
        with self.lock:
            s["convo"] = [dict(c, **{k: v for k, v in raw.items() if k in ("kind", "to", "done", "reply", "qid")})
                          for c, raw in zip(s["convo"], self.st["convo"][-40:])]
            s["requests"] = [self.request_context(q) for q in self.st["pending"]]
            s["review_errors"] = list(self.st.get("review_errors", []))
            s["orders_view"] = self.orders_view()
            s["notes"] = self.notes_list()
            s["paused_notes"] = self.paused_notes_list()
            s["notes_raw"] = read_text(self.p.notes)
            s["queued"] = [{"agent": self.agents[aid].label, "n": i + 1, "text": t}
                           for aid, ts in self.st["tells"].items() if aid in self.agents for i, t in enumerate(ts)]
            s["blocked"] = sorted(self.blocked)
            s["blocked_info"] = [dict({k: v for k, v in (self.blocked_info.get(b) or {}).items() if k != "read"}, agent=b) for b in s["blocked"]]
            s["cleanup"] = {"now": self.cleanup_view(), "suggest": self.st.get("cleanup_suggest"),
                            "size": self.st.get("code_size"), "base": self.st.get("code_base"),
                            "last": (self.st.get("cleanups") or [None])[-1]}
            s["slides"] = {
                "busy": self.deck_busy, "stage": self.deck_stage, "reviewer": self.deck_reviewer,
                "queued": len(self.st.get("deck_requests", [])),
                "requests": [r["request"] for r in self.st.get("deck_requests", []) if r.get("request")],
                **({k: self.deck_progress[k] for k in ("pct", "started_at", "round", "two_stage", "has_reviewer", "cold_on", "steps", "step_idx", "step_total") if k in self.deck_progress} if self.deck_busy and self.deck_progress else {}),
            }
        return s

    def request_context(self, q: dict) -> dict:
        plain, parsed = question_for_display(q.get("question", ""), q.get("plain_question"))
        out = dict({k: q.get(k) for k in ("id", "agent", "reason", "question", "file", "since")},
                   thread=q.get("thread", []), plain_question=plain, parsed=parsed)
        a = self.agents.get(q["agent"].replace("-", ".", 1)) if q["agent"] != "planner" else self.agents["planner"]
        out["role"] = a.role if a else ""
        out["report"] = read_text(self.repo / q["file"])[:12000] if q.get("file") else ""
        tid = a.team if a else None
        if tid and tid in self.st["teams"]:
            t = self.team(tid)
            ms = next((m for m in self.milestones() if m["id"] == t.get("milestone")), None) if self.record_on() else None
            n = t.get("last_step")
            pl = directive_plain(self.p.root, t.get("directive"), tid)
            out.update(team=tid, workstream=t.get("workstream"), step=t.get("step") or n,
                       plain_title=pl.get("title"), plain_summary=pl.get("summary"),
                       milestone=t.get("milestone"), milestone_title=ms["title"] if ms else None,
                       objective=heading_body(read_text(self.loop_dir(tid) / "DIRECTIVE.md"), "Objective")[:2000],
                       last_step=n, last_summary=strip_markers(section(read_text(self.step_dir(tid, n) / "coder.md"),
                                                                       "For the human"))[:4000] if n else "")
        return out

    # ── commands ──
    def handle(self, cmd: str, args: list):
        def ok(msg, **kw):
            return {"ok": True, "msg": msg, **kw}
        cmd = {"reply": "say", "ask": "msg", "toggle-pause": "toggle"}.get(cmd, cmd)
        try:
            if cmd == "status":
                yield ok("", status=self.status())
            elif cmd == "state":
                yield ok("", state=self.gui_state())
            elif cmd == "hold":
                a = self.find_agent(args[0])
                secs = float(args[1]) if len(args) > 1 else 60.0
                with self.lock:
                    self.holds[a.id] = time.time() + secs if secs > 0 else 0
                yield ok(f"{a.label} gets no loop tasks " + (f"for {int(secs)} s." if secs > 0 else "until you release it."))
            elif cmd == "release":
                a = self.find_agent(args[0])
                with self.lock:
                    self.holds.pop(a.id, None)
                yield ok(f"{a.label} is back with the loop.")
            elif cmd == "brief":
                yield ok(self.brief())
            elif cmd in ("pause", "resume", "toggle"):
                new = {"pause": True, "resume": False}.get(cmd, not self.st.get("paused"))
                with self.lock:
                    self.st["paused"] = new
                    if not new:
                        (self.st.get("code_cleanup") or {}).pop("error", None)
                        for t in self.st["teams"].values():
                            t["error"] = None
                    self.save()
                if not new:
                    self.recheck.set()
                self.ev("pause requested: holding after the current turns" if new else "resumed")
                yield ok("Pausing after the current turns. You can still talk to everyone." if new else "Resumed.")
            elif cmd == "stop":
                self.stop_req.set()
                if args and args[0].lstrip("-") == "now":
                    self.ev("stop now requested")
                    threading.Timer(0.5, self.hard_exit).start()
                    yield ok("Stopping now. The agents keep running; resume any time.")
                else:
                    self.ev("stop requested: stopping after the current turns")
                    yield ok("Stopping after the current turns. The agents keep running; resume any time.")
            elif cmd == "checkpoint":
                self.request_checkpoint(" ".join(args).strip() or "the human asked for one")
                yield ok("A checkpoint will run after the teams' current steps.")
            elif cmd == "cleanup":  # cleanup <json {size, others, note, after}>: a code cleanup, planned at a checkpoint now
                yield ok(self.ask_cleanup(json.loads(" ".join(args)) if args else {}))
            elif cmd == "cleanup_cancel":
                yield ok(self.cancel_cleanup())
            elif cmd == "refactor_accept_baseline":
                yield ok(self.accept_refactor_baseline())
            elif cmd == "cleanup_dismiss":  # "Not now" on a suggested cleanup: ask again once the code grows from here
                with self.lock:
                    sug = self.st.get("cleanup_suggest")
                    self.st["cleanup_suggest"] = None
                    if sug:
                        self.st["code_base"] = {"lines": sug.get("lines"), "files": sug.get("files"),
                                                "why": "dismissed", "at": time.time()}
                    self.save()
                yield ok("Sloop will ask again once a milestone is done or the code has grown more.")
            elif cmd == "say":
                text = " ".join(args).strip()
                if not text:
                    raise ValueError("say what?")
                m = re.match(r"^#?(q\d+)[:\s]+(.*)$", text, re.S | re.I)
                if m:
                    yield ok(self.answer(m.group(1).lower(), m.group(2).strip()))
                elif self.st["pending"]:
                    yield ok(self.answer(None, text))
                else:
                    yield from self.converse(self.agents["planner"], text)
            elif cmd == "msg":
                if len(args) < 2:
                    raise ValueError("usage: @<agent> <message>")
                yield from self.converse(self.find_agent(args[0]), " ".join(args[1:]))
            elif cmd == "followup":
                if len(args) < 2 or not " ".join(args[1:]).strip():
                    raise ValueError("usage: followup <question id> <message>")
                yield from self.converse(self.agents["planner"], " ".join(args[1:]).strip(), qid=args[0].lstrip("#"))
            elif cmd == "tell":
                targets = self.find_agents(args[0])
                with self.lock:
                    for x in targets:
                        self.st["tells"].setdefault(x.id, []).append(" ".join(args[1:]))
                    self.save()
                yield ok("Queued for " + ", ".join(x.label for x in targets) + " (with their next task).")
            elif cmd == "note":
                added = self.add_note(" ".join(args))
                yield ok(f"Added {added} rule{'s' if added != 1 else ''} to NOTES.md; every agent re-reads it with its next task.")
            elif cmd == "orders":
                os_ = [f"{o['id']}: {self.order_text(o)}" for o in self.st["orders"] if o["active"]]
                yield ok("\n".join(os_) or "No standing orders.")
            elif cmd == "cancel":
                yield ok(self.cancel_order(args[0]))
            elif cmd == "order":
                o = json.loads(args[0]) if args else {}
                if not isinstance(o, dict):
                    raise ValueError("expected an order as JSON")
                when = " ".join(str(o.get("when") or "").split()) or None
                oid = self.add_order(when, o.get("event") or None, str(o.get("then", "notify")).lower(),
                                     milestone=o.get("milestone"), by="you", replaces=o.get("replaces"))
                yield ok(f"Added standing order {oid}." + (f" It replaces {o['replaces']}." if o.get("replaces") else ""))
            elif cmd == "ack":
                with self.lock:
                    o = next((x for x in self.st["orders"] if x["id"].lower() == args[0].lower()), None)
                    if not o:
                        raise ValueError(f"no order {args[0]}")
                    o["acked"] = True
                    self.save()
                yield ok("OK.")
            elif cmd == "cancel_generation":
                yield ok(self.cancel_generation(args[0]))
            elif cmd == "slides":
                if not self.record_on():
                    raise ValueError("the slides need a project record (research/MILESTONES.md)")
                fresh = bool(args and args[0] == "--fresh")
                msg_args = args[1:] if fresh else args
                self.request_slides("you asked to regenerate" if fresh else "you asked", " ".join(msg_args),
                                    fresh=fresh, human=True)
                yield ok("The reporter is regenerating the slides from scratch." if fresh
                         else ("The reporter will update the slides" + (" with your change." if msg_args else ".")))
            elif cmd == "story_save":
                if not self.record_on():
                    raise ValueError("the story contract needs a project record (research/MILESTONES.md)")
                text = args[0] if args else ""
                probs = story_problems(text)
                if probs:
                    raise ValueError(" ".join(probs))
                write_story(self.repo, text, human_edited=True, strict=True)
                self.request_slides("you edited the story", fresh=True, human=True)
                yield ok("Saved the story contract and queued a fresh slides update.")
            elif cmd == "note_remove":
                if len(args) >= 2 and args[0] == "paused":
                    yield ok(self.remove_note(int(args[1]), which="paused"))
                else:
                    yield ok(self.remove_note(int(args[0])))
            elif cmd == "note_edit":
                yield ok(self.edit_note(int(args[0]), " ".join(args[1:])))
            elif cmd == "note_toggle":
                yield ok(self.toggle_note(args[0], int(args[1])))
            elif cmd == "notes_replace":
                yield ok(self.replace_notes(args[0] if args else ""))
            elif cmd == "untell":
                a, n = self.find_agent(args[0]), int(args[1])
                with self.lock:
                    q = self.st["tells"].get(a.id, [])
                    if not 1 <= n <= len(q):
                        raise ValueError(f"no queued message {n} for {a.label}")
                    q.pop(n - 1)
                    self.save()
                yield ok(f"Withdrawn; {a.label} won't get it.")
            elif cmd == "proposals":
                ps = [p for p in self.st.get("proposals", []) if p["status"] == "pending"]
                yield ok("\n\n".join(f"{p['id']} (from checkpoint c{p['checkpoint']:02d}):\n{p['why']}" for p in ps)
                         or "No open milestone proposals.")
            elif cmd in ("approve", "reject"):
                yield ok(self.decide_proposal(args[0], cmd == "approve", " ".join(args[1:]).strip()))
            elif cmd == "record_edit":
                yield ok(self.record_edit(json.loads(args[0])))
            elif cmd == "record_change":
                yield ok(self.human_change(json.loads(args[0])))
            elif cmd == "restart":
                a = self.find_agent(args[0])
                with self.lock:
                    self.st["agents"][a.id]["fresh"] = True
                    self.st["agents"][a.id]["compact"] = False
                    self.save()
                yield ok(f"{a.label}'s context resets before its next task.")
            elif cmd == "respawn":
                a = self.find_agent(args[0])
                yield ok(self.respawn_agent(a))
            elif cmd == "term_pick":  # term_pick <agent> <option index> <sig>: answer the menu in its terminal
                yield ok(self.term_pick(args[0], int(args[1]), args[2] if len(args) > 2 else ""))
            elif cmd in ("review_retry", "review_respawn", "review_skip"):
                action = cmd.split("_", 1)[1]
                eid = args[0] if args else ""
                yield ok(self.resolve_review_error(eid, action))
            elif cmd == "wake":
                if (self.st.get("code_cleanup") or {}).get("stage") == "drain":
                    raise ValueError("the refactor needs confirmed job completion")
                tid = args[0] if args else next((t for t in self.active_teams() if self.team(t).get("wait")), None)
                if not tid or not self.team(tid).get("wait"):
                    raise ValueError("no team has a background job running")
                self.wakes.setdefault(tid, threading.Event()).set()
                yield ok(f"Ending {tid}'s wait; its coder gets its next task.")
            elif cmd == "rollback":
                k = int(args[0].lower().lstrip("c"))
                if not any(c["id"] == k and c.get("tag") for c in self.st["checkpoints"]):
                    raise ValueError(f"no tagged checkpoint c{k:02d}")
                cp = self.st.get("checkpoint")
                if cp and cp.get("stage") not in ("merge", "rollback"):
                    raise ValueError("a checkpoint is in progress; try again when it's done")
                self.request_checkpoint(f"the human rolled back to checkpoint c{k:02d}", stage="rollback",
                                        rollback_to=k)
                yield ok(f"Rolling back to c{k:02d} once the teams finish their current steps, then re-planning.")
            elif cmd == "swarm":
                if (self.st.get("code_cleanup") or {}).get("mode") == "refactor":
                    raise ValueError("wait for the refactor to finish before starting a swarm")
                # Direct human/CLI swarm trigger: `swarm <tid> <json_or_goal>`
                tid = args[0] if args else cfg.LEAD
                raw = " ".join(args[1:]).strip() if len(args) > 1 else ""
                if raw.startswith("{"):
                    spec = json.loads(raw)
                else:
                    spec = {"goal": raw or "Swarm exploration"}
                if tid not in self.st["teams"] or not self.team(tid).get("active"):
                    raise ValueError(f"team '{tid}' is not active")
                if not self.can_parallel():
                    raise ValueError("swarm exploration requires a git repository with at least one commit on a branch")
                t = self.team(tid)
                if t.get("swarm") or t.get("pending_swarm"):
                    raise ValueError(f"team {tid} already has an active or queued swarm")
                with self.lock:
                    t["pending_swarm"] = {
                        "goal": str(spec.get("goal") or t.get("title") or t.get("workstream") or "Swarm exploration"),
                        "explorers": spec.get("explorers"),
                        "max_rounds": spec.get("max_rounds"),
                        "model_strategy": spec.get("models") or spec.get("model_strategy"),
                        "max_local_heavy": spec.get("max_local_heavy"),
                        "approaches": spec.get("approaches") if isinstance(spec.get("approaches"), list) else [],
                        "dev_eval": str(spec.get("dev_eval") or ""),
                        "held_out": str(spec.get("held_out") or ""),
                        "authorized_by": "human_cmd",
                    }
                    self.save()
                yield ok(f"Queued swarm exploration on {tid}.")
            elif cmd == "log":
                n = int(args[0]) if args else 40
                with self.lock:
                    lines = [f"{time.strftime('%H:%M:%S', time.localtime(t))} {m}" for t, m in list(self.events)[-n:]]
                yield ok("\n".join(lines))
            else:
                raise ValueError(f"unknown command '/{cmd}' (try /help)")
        except (ValueError, IndexError) as e:
            yield {"ok": False, "msg": str(e) or "bad arguments"}
        except Exception as e:
            cfg.log.error("command %s failed:\n%s", cmd, traceback.format_exc())
            yield {"ok": False, "msg": f"error: {e}"}

    def console(self) -> None:
        from .cli import HELP_TEXT, format_response, parse_input
        while True:
            line = sys.stdin.readline()
            if not line:
                return
            line = line.strip()
            if not line:
                continue
            cmd, args = parse_input(line)
            if cmd == "help":
                print(HELP_TEXT, flush=True)
                continue
            if cmd == "rollback" and "--yes" not in args:
                print("rollback resets the branch: repeat it with --yes to confirm", flush=True)
                continue
            args = [x for x in args if x != "--yes"]

            def run(cmd=cmd, args=args):
                for r in self.handle(cmd, args):
                    print(format_response(r), flush=True)
            if cmd in ("say", "msg"):
                threading.Thread(target=run, daemon=True).start()
            else:
                run()

    def start_server(self) -> None:
        sp = sock_path(self.repo)
        if sp.exists():
            sp.unlink()
        loop = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                try:
                    req = json.loads(self.rfile.readline() or b"{}")
                    via = req.get("via")
                    if isinstance(via, str) and via and req.get("cmd") not in ("status", "state"):
                        loop.ev(f"from your {via[:20]}: " + " ".join(
                            [str(req.get("cmd", ""))] + [str(a) for a in req.get("args", [])])[:200])
                    for r in loop.handle(req.get("cmd", ""), list(req.get("args", []))):
                        self.wfile.write((json.dumps(r) + "\n").encode())
                        self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError, json.JSONDecodeError):
                    pass

        class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
            daemon_threads = True

        self.server = Server(str(sp), Handler)
        os.chmod(sp, 0o600)
        self.sock_ino = sp.stat().st_ino
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        info = state_dir() / f"{loop_key(self.repo)}.json"
        save_json(info, {"repo": str(self.repo), "pid": os.getpid(), "sock": str(sp), "started": time.time()})
        os.chmod(info, 0o600)

    def stop_server(self) -> None:
        sp, info = sock_path(self.repo), state_dir() / f"{loop_key(self.repo)}.json"
        try:
            if self.sock_ino and sp.stat().st_ino == self.sock_ino:
                sp.unlink()
        except OSError:
            pass
        try:
            if json.loads(info.read_text()).get("pid") == os.getpid():
                info.unlink()
        except (OSError, ValueError):
            pass
        if self.server:
            try:
                self.server.shutdown()
                self.server.server_close()
            except OSError:
                pass
