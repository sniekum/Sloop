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
import tempfile
import threading
import time
import traceback
from collections import deque
from pathlib import Path

from . import config as cfg
from . import exploration, guards, skills, strategy
from .briefing import generate_briefing, is_briefing_busy, read_live_briefing_settings
from .plain import generate_plain, is_plain_busy, read_live_plain_settings, rewrite_request_plain
from .cards import CardsMixin, review_objection_keys
from .history import corrected_steps, review_excerpts
from .refactor import RefactorMixin
from .phone import agent_name
from .swarm import SwarmMixin, parse_swarm_spec, queue_authorized_swarm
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
from .prompts import NO_ASK, NO_ASK_GUIDANCE, NoAskBlocked, load_rules, marker_options, protocol_text, rules_dir, rules_signature
from .record import (
    capabilities_diff,
    capabilities_problem,
    milestones_diff,
    milestones_problem,
    parse_capabilities,
    parse_milestones,
    parse_record_lines,
    directive_fields, step_directive_kind,
    is_registration_path,
    plan_milestone,
    plan_mode,
    registration_file_hash,
    rename_objective,
    render_claims_md,
    set_capability_field,
    set_capability_status,
    set_milestone_field,
    set_milestone_status,
)
from .slides_lint import lint_summary
from .slides_story import record_story_file, story_file, story_problems, write_story
from .feed import checkpoint_list_view, question_for_display
from .slides import run_slides_pipeline, slides_reviewer_model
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
    directive_plain, pin_assignment,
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
    team_name,
)


from .loop_checkpoints import (
    CheckpointsMixin,
    _independent_continuation,
    _reviewer_reset_due,
    _under_replan_cap,
)
from .loop_control import ControlMixin
from .loop_record import RecordMixin
from .loop_slides import SlidesMixin, _DeckCanceled


class Loop(CardsMixin, SwarmMixin, RefactorMixin, RecordMixin, SlidesMixin, CheckpointsMixin, ControlMixin):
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
        self.rules_sig = (rules_signature(), self.record_on(), bool(self.milestones()), self.p.no_ask)
        self.rules = load_rules(no_ask=self.rules_sig[-1])
        self.sock_ino = None
        self.starting = False
        self.st.setdefault("review_errors", [])
        self.st.setdefault("review_error_seq", 0)
        self.done_now: list = []           # milestones the current checkpoint marked done (a cleanup's cue)
        self.brief_wake = threading.Event()
        self.brief_trigger = self.advice_trigger = ""
        self.brief_proc = None
        self.status_thread = threading.Thread(target=self.status_worker, daemon=True, name="current-status")
        self.idea_procs = set()
        self.brief_req_n = self.brief_done_n = 0   # briefing rounds asked for / finished (checkpoint slides wait on them)
        self._last_disk_check = 0.0
        for tid, t in self.st.get("teams", {}).items():
            if "mode" not in t:
                try:
                    t["mode"] = plan_mode(read_text(self.loop_dir(tid) / "DIRECTIVE.md"))
                except ValueError as exc:
                    # Old directives could use a free-form heading with this name.
                    t["mode"] = "exploration"
                    self.ev(f"{tid}: unrecognized legacy directive ({exc}). No confirmation credit.")
            # A legacy turn in progress cannot acquire confirmation credit on upgrade.
            if t.get("step"):
                t.setdefault("step_mode", "unknown")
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

    def record_interval(self, kind: str, t0: float, t1: float, **meta) -> None:
        """Append one exact phase interval [t0, t1] to `.herdr-loop/telemetry.jsonl` for wall vs. agent time."""
        try:
            t0f, t1f = float(t0), float(t1)
            if t0f <= 0 or t1f < t0f:
                return
            row = {"kind": str(kind), "t0": round(t0f, 3), "t1": round(t1f, 3),
                   "dur": round(t1f - t0f, 2), "run": self.st.get("run_id")}
            for k, v in meta.items():
                if v is not None:
                    row[k] = v
            with self.lock:
                self.p.telemetry.parent.mkdir(parents=True, exist_ok=True)
                with self.p.telemetry.open("a") as f:
                    f.write(json.dumps(row) + "\n")
        except (OSError, TypeError, ValueError):
            pass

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
        return {"id": tid, "active": False, "workstream": None, "title": "", "directive": None, "mode": "exploration",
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
        changed = False
        targets = [
            (self.p.protocol, protocol_text(self)),
            (self.p.root / "PROTOCOL-coder.md", protocol_text(self, role="coder")),
            (self.p.root / "PROTOCOL-reviewer.md", protocol_text(self, role="reviewer")),
            (self.p.root / "PROTOCOL-planner.md", protocol_text(self, role="planner")),
        ]
        for path, text in targets:
            if read_text(path) != text:
                path.write_text(text)
                changed = True
        return changed

    def refresh_rules(self) -> None:
        """Pick up edits to rules/*.md, or a project record appearing: rewrite PROTOCOL.md; header() tells each agent to
        re-read it."""
        sig = (rules_signature(), self.record_on(), bool(self.milestones()), self.p.no_ask)
        if sig == self.rules_sig:
            return
        with self.lock:
            if sig == self.rules_sig:
                return
            self.rules, self.rules_sig = load_rules(no_ask=sig[-1]), sig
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
            return f"{team_name(tid)}'s checkout has uncommitted changes, so it wasn't updated"
        return f"{team_name(tid)}'s checkout couldn't be updated to the main branch ({err})"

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

    def _task_spec(self, a: Agent) -> dict:
        spec = self.role_spec(a.role)
        if a.role in cfg.REVIEW_ROLES and a.team:
            t = self.team(a.team)
            if (t.get("phase") == "review" and t.get("step")
                    and exploration.active(t, self.st.get("code_cleanup"))):
                return dict(spec, args=exploration.review_args(spec["kind"], spec.get("args") or []))
        return spec

    def start_agent(self, a: Agent, pane: str) -> None:
        ast = self.st["agents"].get(a.id, {})
        args = list(ast["args"]) if ast.get("args") is not None else list(self.role_spec(a.role).get("args") or [])
        if a.kind == "agy":
            # A replacement process can have its own trust prompt inside the previous one's debounce window.
            with self.trust_lock:
                self.trust_answered.pop(a.id, None)
        extra = cfg.unattended_args(a.kind)  # e.g. no update prompt; not part of started_args (settings_changed)
        launch = args + (extra if extra and extra[-1] not in args else [])
        network = None
        if self.in_project(a.cwd):  # the project or a worktree Sloop made in it: don't stop to ask whether to trust it
            cfg.trust_folder(a.kind, a.cwd)
            network = cfg.network_enabled(self.repo, a.role)
            if a.kind == "codex":
                launch = cfg.codex_sandbox_args(launch, a.cwd, self.repo, network=bool(network))
        with cfg.session_args(a.kind, launch, network) as flags:
            cmd = ["agent", "start", a.name, "--kind", a.kind, "--pane", pane, "--timeout", "120000"]
            if flags:
                cmd += ["--", *flags]
            try:
                herdr(*cmd)
            except HerdrError:
                if not self.agent_alive(a):
                    raise
        with self.lock:
            self.st["agents"][a.id].update(pane=pane, fresh=True, compact=False, turns=0,
                                           turns_since_reset=0, turns_since_compact=0,
                                           compact_status=None, compact_cooldown=0, compact_kind=a.kind,
                                           started_args=list(args), started_network=network)
            self.st["agents"][a.id].pop("started_codex_network", None)
            self.st["agents"][a.id].pop("compact_explicit", None)
            self.save()
        self.ev(f"started {a.label} ({a.kind}) as '{a.name}'")

    def settings_changed(self, a: Agent) -> str:
        """What Settings now give this agent's role that it wasn't started with (another CLI, model, effort
        or network permissions), or ''. Swarm agents pin their models but follow network changes.
        The reporter has its own check (ensure_reporter)."""
        ast = self.st["agents"].get(a.id) or {}
        network = cfg.network_enabled(self.repo, a.role)
        # Only Codex had launch restrictions before role settings. A missing launch record
        # on a new agent isn't evidence that it started offline.
        previous = ast.get("started_codex_network", False) if a.kind == "codex" else None
        launched = "started_args" in ast or ast.get("pane")
        started = ast.get("started_network", previous if launched else network)
        if network is not None and started != network and self.in_project(a.cwd):
            return "new network permissions"
        if a.role != "planner" and a.role not in cfg.TEAM_ROLES:
            return ""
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
            self._send_prompt(a, cfg.network_prompt(text, cfg.network_enabled(self.repo, a.role)))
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

    def _headless_review(self, a: Agent, spec: dict, prompt: str):
        kind = spec.get("kind") or a.kind
        enabled = cfg.network_enabled(self.repo, a.role)
        with cfg.session_args(kind, list(spec.get("args") or []), enabled, headless=True) as args:
            return run_headless_turn(kind, args, a.cwd, cfg.network_prompt(prompt, enabled))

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
                self.settle(a)  # The new process may have a startup prompt of its own.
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
                if self.p.no_ask:
                    prompt = NO_ASK_GUIDANCE + "\n" + prompt
                elif NO_ASK_GUIDANCE in read_text(card):
                    prompt = "No-ask is now off. Follow the current protocol for questions.\n" + prompt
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
                    hspec = self._task_spec(a)
                    hkind = hspec.get("kind") or a.kind
                    if hkind != a.kind:
                        a.kind = hkind
                        with self.lock:
                            ast["kind"] = hkind
                            self.save()
                    rc, diag_tail, _ = self._headless_review(a, hspec, prompt)
                    r = check()
                    if r is None and fix_msg and rc == 0:
                        self.ev(f"{a.label}: output missing or malformed; asking it to fix it")
                        rc, diag_tail, _ = self._headless_review(a, hspec, fix_msg)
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
               f"your task card `{self.R(a, card)}` says. Its last line must be exactly one of: {marker_options(key, self.p.no_ask)}")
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
                    step=None, checkpoint=None, force_headless: bool = False):
        """Fail-closed review turn. Never defaults a missing/crashed review to OK/ON_TRACK:
        pauses this review, captures terminal/CLI diagnostics, notifies the human, and waits for
        Retry, Restart agent, or explicit Proceed single-reviewed once (or direct fix of `out`)."""
        headless = bool((cfg.HEADLESS_REVIEWERS or force_headless) and a.role in cfg.REVIEW_ROLES)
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
    def rewrite_pending(self, entry, kind, text, agent=None, out=None):
        """Publish the original first. A late rewrite cannot replace a newer request."""
        def current():
            with self.lock:
                return (not self.stop_req.is_set() and not self.exiting.is_set() and not self.p.no_ask
                        and not entry.get("answered") and entry.get("status", "pending") == "pending"
                        and any(x is entry for x in self.st.get("pending" if agent else "proposals", [])))

        def rewrite():
            try:
                result = rewrite_request_plain(self.repo, text, kind=kind,
                                               about=self.request_about(agent, out) if agent else "",
                                               is_stopped=lambda: not current())
                with self.lock:
                    if result.get("rewritten") and current():
                        entry["plain_question" if agent else "plain_why"] = result["text"][:8000 if agent else 3000]
                        self.save()
            except Exception:
                cfg.log.exception("Could not simplify request %s", entry["id"])

        threading.Thread(target=rewrite, daemon=True).start()

    def wait_for_human(self, a: Agent, reason: str, out: Path, key):
        """Return an actual reply, None for a terminal resolution, or NO_ASK for agent judgment."""
        if self.p.no_ask:
            return NO_ASK
        report = read_text(out).strip()
        question = (strip_markers(section(report, "Question for the human")) or reason)[:8000]
        with self.lock:
            if self.p.no_ask:
                return NO_ASK
            self.st["q_seq"] += 1
            qid = f"q{self.st['q_seq']}"
            entry = {"id": qid, "agent": a.label, "reason": reason, "question": question,
                     "file": rel(out, self.repo), "since": time.time(), "thread": []}
            if a.team and key in ("STATUS", "VERDICT") and re.search(
                    rf"(?m)^QUESTION_SCOPE: TEAM[ \t]*\n{key}: NEEDS_HUMAN(?::[^\n]*)?\Z", report):
                entry["scope"] = "team"
            if not self.st.get("code_cleanup") and strategy.scientific_request(a.role, reason + " " + question):
                entry["scientific"] = True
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
        if entry.get("scientific"):
            self.request_advice(f"decision {qid}")
        self.say_convo(a.label, f"Question {qid}:\n\n{question}", kind="question", qid=qid)
        a.set("waiting for you")
        self.rewrite_pending(entry, "question", question, a, out)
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
                if self.p.no_ask:
                    self.feed_add({"kind": "question_returned", "id": qid, "agent": a.label,
                                   "thread": entry["thread"]})
                    self.ev(f"{qid}: No-ask enabled. Returning the decision to {a.label}.")
                    return NO_ASK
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
            if q["agent"] == "planner" and not q.get("answered"):
                cp = self.st.get("checkpoint") or {}
                q["answered"] = True  # persist with the grant, including on restart before the reply is consumed
                if "id" in cp:
                    self.grant_swarm_auth(f"question {q['id']}", text, q.get("question", ""), cp["id"])
            q["answered"] = True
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
        if q.get("scientific"):
            self.request_advice("decision answered")
        return f"Sent to {q['agent']} ({q['id']})."

    def decide_without_asking(self, a: Agent, card: Path, out: Path, key: str):
        """Require a genuine revised report. A policy switch is never an answer or a verdict."""
        self.ev(f"No-ask: {a.label} is deciding how to proceed.")
        for _ in range(2):
            if self.stop_req.is_set():
                raise StopLoop("stop requested during No-ask decision")
            prompt = (f"{NO_ASK_GUIDANCE}\nThis overrides any invitation to ask in the original task. "
                      f"Read `{self.R(a, card)}` and your existing report `{self.R(a, out)}`. "
                      "Continue from the work already done. Do not repeat launches or completed actions. "
                      f"Remove the question and rewrite `{self.R(a, out)}`. Its last line must be one of: "
                      f"{marker_options(key, no_ask=True)}")
            sent = time.time()
            if cfg.HEADLESS_REVIEWERS and a.role in cfg.REVIEW_ROLES:
                spec = self._task_spec(a)
                with a.lock:
                    a.set("deciding without questions")
                    try:
                        self._headless_review(a, spec, prompt)
                    finally:
                        a.set("idle")
            else:
                self.followup(a, prompt)
            marker = read_marker(out, key, since=sent)
            if marker and marker[0] != "NEEDS_HUMAN":
                self.scan_orders(out, a)
                return marker
            if marker and not self.p.no_ask:
                return marker
        raise NoAskBlocked(f"{a.label} could not produce a valid {key} report in No-ask mode. "
                           "Check the report or turn No-ask off before resuming.")

    def resolve_human(self, a: Agent, card: Path, out: Path, key: str, value: str, detail: str, default: str):
        while value == "NEEDS_HUMAN":
            reply = self.wait_for_human(a, detail or f"see {rel(out, self.repo)}", out, key)
            if reply is NO_ASK:
                value, detail = self.decide_without_asking(a, card, out, key)
                continue
            if reply is None:
                m = read_marker(out, key)
                if m and m[0] != "NEEDS_HUMAN":
                    self.scan_orders(out, a)
                    return m
                detail = f"The updated report needs a valid final {key} line."
                continue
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
                 "`ORDER_MET: <id>: YES: <one-line evidence>` just above your marker line. Only when you're confident."]
                + [f"- **{o['id']}**: {self.order_text(o)}" for o in conds] + [""])

    def scan_orders(self, path: Path, a: Agent) -> None:
        # All marker paths, including No-ask and human follow-ups, defer draft orders.
        cp = self.st.get("checkpoint") or {}
        if a.role == "planner" and cp.get("stage") == "planner" and path == self.p.cp(cp["id"]) / "planner.md":
            return
        lines = read_text(path).strip().splitlines()
        for line in reversed(lines[:-1]):
            m = re.fullmatch(r"ORDER_MET:\s*(O\d+):\s*YES:\s*(\S.*)", line.strip().replace("`", ""))
            if not m:
                break
            oid, why = m.groups()
            if "?" in why or re.search(r"\b(?:no|not|unmet|pending|uncertain|maybe|unknown|possibly)\b", why, re.I):
                continue
            if any(o["id"] == oid and o["active"] and o.get("when") for o in self.st["orders"]):
                self.fire_order(oid, f"{a.label}: {why}")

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
            # Persist the hold in the same snapshot as consumption, even on restart.
            if o["then"] in ("pause", "stop"):
                self.st["paused"] = True
                if o["then"] == "stop":
                    self.stop_req.set()
            self.save()
        self.alert(f"standing order {oid} ({self.order_text(o)}) fired: {why}")
        self.say_convo("loop", f"Standing order {oid} fired ({self.order_text(o)}): {why}", kind="order")
        self.feed_add({"kind": "order_fired", "id": oid, "text": self.order_text(o), "why": why})
        if o["then"] == "checkpoint":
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

    # ── team phases (each team runs in its own thread) ──
    def phase_coder(self, tid: str) -> None:
        if self.check_disk_guard():
            return
        t, a = self.team(tid), self.agent_of(tid, "coder")
        rules = t.get("step_guards") if t.get("step") else None
        if rules is None:
            rules = guards.load(self.repo)
        guards.check(self.repo, self.team_dir(tid), rules, t.get("phase_head") if t.get("step") else None)
        with self.lock:
            assigned = bool(t.get("step"))
            if not assigned:
                # A peer can finish, or a global request arrive, after team_loop checked.
                if self.hold_needed(tid) or t.get("directive_completed"):
                    return
                origin = t.get("wait_result") or t.get("wait") or (t.get("wait_review_wake") or {}).get("wait")
                t["step_mode"] = origin.get("mode", "unknown") if origin else t.get("mode", "exploration")
                t["step_directive_kind"] = (origin or t).get("directive_kind") or "unknown"
                t["step_directive"] = (origin or {}).get("directive", t.get("directive"))
                t["launch_step"] = (origin or {}).get("step")
                t["origin_registrations"] = dict((origin or {}).get("registrations") or {})
                t["step"] = self.st["next_step"]
                t["assignment"] = (origin.get("assignment") if origin else
                                   pin_assignment(self.p, self.st["run_id"], tid, t))
                self.st["next_step"] += 1
                t["phase_started"] = time.time()
                t["phase_head"] = git_head(self.team_dir(tid))
                t["step_guards"] = rules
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
        wall_t0 = time.time()
        v, det, bad = self.marker_turn(a, card, lambda f: self.coder_card(tid, n, f), out, "STATUS", "STEP_DONE",
                                       f"step {n}", resume=resume, fail_closed=resume or was_wait_wake)
        wall_t1 = time.time()
        t["coder_seconds"] = None if resume else round(time.monotonic() - began, 1)
        if hasattr(self, "record_interval"):
            self.record_interval("coding", wall_t0, wall_t1, team=tid, step=n, mode=t.get("step_mode"), resumed=resume)
        if bad and self.stop_req.is_set():
            raise StopLoop("stopped before the coder finished its report")
        if (resume or was_wait_wake) and bad:
            raise RuntimeError(f"Step {n} still needs a valid coder report. Check the coder's terminal and resume.")
        v, det = self.resolve_human(a, card, out, "STATUS", v, det, "WAITING" if prev_wait else "STEP_DONE")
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
        if w and w.get("step") == n:
            w.update(assignment=t.get("assignment"), directive_kind=step_directive_kind(t),
                     mode=t.get("step_mode", "unknown"), directive=t.get("step_directive", t.get("directive")))
        if t.get("step_mode") == "confirmation":
            captured = self._capture_registrations(tid, read_text(out), read_text(self.loop_dir(tid) / "DIRECTIVE.md"))
            if captured:
                if w and w.get("step") == n:
                    w["registrations"] = dict(captured)
                with self.lock:
                    dregs = t.setdefault("directive_registrations", {})
                    sdir = t.get("step_directive", t.get("directive"))
                    for path, sha in captured.items():
                        # Preserve the earliest captured hash for this directive so later edits cannot overwrite it.
                        if path not in dregs or dregs[path].get("directive") != sdir:
                            dregs[path] = {"sha256": sha, "step": n, "directive": sdir}
                    self.save()
        guards.check(self.repo, self.team_dir(tid), rules, t.get("phase_head"))
        self.ev(f"{tid} step {n}: coder -> {v} {det}".rstrip())
        self.collect_results(tid)
        self.scan_record(a, out, {"team": tid, "step": n})
        with self.lock:
            h = t["health"]
            wd = self.team_dir(tid)
            prev_head = t.get("phase_head")
            new_head = git_head(wd) if is_git(wd) else None
            if is_git(wd):
                same = new_head == prev_head
                if not (was_wait_wake and same):
                    h["no_commit_streak"] = h["no_commit_streak"] + 1 if same else 0
            self.set_team_phase(tid, "review", coder_status=v, wait=w, wait_result=None, wait_review_wake=None,
                                review_wake_step=was_wait_wake,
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
        """Replan a completed or stalled assignment locally while a peer is on a long wait/turn.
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
        ws = parse_plan(read_text(dir_out))
        if len(ws) != 1:
            return False
        slug, name, body = ws[0]
        if self.record_on() and self.plan_milestones_problem(read_text(dir_out), pending=False):
            return False
        try:
            mode, dkind, body = directive_fields(body)
        except ValueError as exc:
            self.ev(f"{team_name(tid)}: invalid local replan ({exc}), requesting a full checkpoint")
            return False
        if mode == "confirmation":
            self.ev(f"{team_name(tid)}: confirmation requires a full checkpoint")
            return False
        plan = skills.prepare(self, out.with_suffix(".skills-proposal.json"), tid=tid)
        label = f"D{self.st.get('plan_no', 1):03d}L{seq}"
        text = (f"# Directive {label} · workstream `{slug}` ({team_name(tid)})\n"
                f"_Local replan while other teams continue running._\n\n{body}\n")
        t = self.team(tid)
        old_ws, old_ms = t.get("workstream"), t.get("milestone")
        new_ms = plan_milestone(body)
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
            if slug_changed:
                t.update(prep_streak=0, prep_reason="")
            t.update(workstream=slug, title=name, mode=mode, directive_kind=dkind, directive=label, new_directive=True, directive_held_back=False,
                     rot_flag=False, directive_completed=False, milestone=new_ms,
                     directive_registrations={}, origin_registrations={},
                     steps_since_cp=0, health=new_health(), error=None, wait_review_wake=None,
                     independent_continuation=_independent_continuation(body),
                     local_replans_since_cp=int(t.get("local_replans_since_cp") or 0) + 1)
            if self.can_parallel():
                queue_authorized_swarm(self, tid, name, body, label=f"local replan {label}")
            skills.assign(t, plan)
            if cfg.RESET_AT_CHECKPOINT or ms_changed or no_ms_switch:
                for role in cfg.TEAM_ROLES:
                    ast = self.st["agents"][f"{tid}.{role}"]
                    ast["fresh"] = True
                    ast["compact"] = False
            else:
                # Each local replan starts a new directive, including course corrections.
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
        self.request_advice("local plan changed")
        self.ev(f"{team_name(tid)}: local replan assigned {label} (`{slug}`) without stalling on busy peer teams")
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
        began = time.monotonic()
        wall_t0 = time.time()
        t = self.team(tid)
        n = t["step"]
        d = self.step_dir(tid, n)
        exp_headless = bool(cfg.HEADLESS_EXPLORATION_REVIEWS and exploration.active(t, self.st.get("code_cleanup")))
        jobs = []
        for role in cfg.REVIEW_ROLES:
            a = self.agent_of(tid, role)
            args = (self.review_turn, a, d / f"review-{role}.task.md",
                    (lambda f, role=role: self.review_card(tid, role, n, f)), d / f"review-{role}.md",
                    "VERDICT", f"review step {n}", "step", n, None)
            jobs.append((*args, True) if exp_headless else args)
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
        review_sec = round(time.monotonic() - began, 1)
        if hasattr(self, "record_interval"):
            self.record_interval("review", wall_t0, time.time(), team=tid, step=n, mode=t.get("step_mode"),
                                 headless=bool(cfg.HEADLESS_REVIEWERS or exp_headless))
        row = self.step_feed(tid, n, verdicts, directive_held_back=directive_held_back)
        if isinstance(row, dict):
            row["review_seconds"] = review_sec
            row["science_build_exempt_eligible"] = exploration.build_exempt_eligible(
                t, row, read_text(d / "coder.md"), self.N, self.st.get("code_cleanup"))
        progress = ""
        if (exploration.active(t, self.st.get("code_cleanup")) and step_directive_kind(t) != "build"
                and not t.get("review_wake_step")):
            progress = exploration.classify(
                read_text(d / "review-science.md") if verdicts.get("science") in ("OK", "CHANGES", "OFF_TRACK") else "",
                bool(t.get("wait") and t.get("coder_status") == "WAITING"))
            if progress == "measurement" and verdicts.get("bugs") in ("CHANGES", "OFF_TRACK"):
                progress = "unclassified"
            if isinstance(row, dict):
                row["exploration_progress"] = progress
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
            if verdicts.get("science") == "CHANGES":
                t.update(science_unresolved_step=n,
                         science_unresolved_directive=t.get("step_directive") or t.get("directive"))
            elif verdicts.get("science") == "OK":
                t.pop("science_unresolved_step", None)
                t.pop("science_unresolved_directive", None)
            intervention = 0
            if progress:
                intervention = exploration.record(t, progress, read_text(self.loop_dir(tid) / "DIRECTIVE.md"))
                if isinstance(row, dict):
                    row["prep_streak"] = t.get("prep_streak", 0)
                if progress == "preparation" and t["prep_streak"] >= 2:
                    self.ev(f"{tid}: {t['prep_streak']} preparation steps without a scientific measurement")
            h["both_changes_streak"] = h["both_changes_streak"] + 1 if all(
                v == "CHANGES" for v in verdicts.values()) else 0
            cstreak = h.setdefault("changes_streak", {})
            for role, v in verdicts.items():
                cstreak[role] = cstreak.get(role, 0) + 1 if v == "CHANGES" else 0
            t["steps_since_cp"] = t.get("steps_since_cp", 0) + 1
            t.setdefault("cp_steps", []).append(n)
            t.setdefault("cp_kinds", {})[str(n)] = step_directive_kind(t)
            t.setdefault("cp_modes", {})[str(n)] = t.get("step_mode", t.get("mode", "exploration"))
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
            if t.get("replan_after_wait") and not t.get("wait"):
                t.pop("replan_after_wait")
                reasons.append(f"{team_name(tid)} has reviewed the deferred job result")
            build_due = ""
            if not cleaning and not is_cleanup(t.get("workstream")):
                confirmed = (t.get("step_mode") == "confirmation" and not wait_obj and
                             any(r.get("id") in (row or {}).get("results", []) and r.get("mode") == "confirmation"
                                 and r.get("team") == tid and r.get("step") in (n, t.get("launch_step") or n)
                                 for r in jsonl_dicts(self.p.results)))
                build_due = exploration.build_review(t, progress, verdicts, confirmed)
            local_check = ((intervention == 3 or build_due == "local") and not reasons and not scheduled and not cl
                           and not t.get("integrate") and not wait_obj and not t.get("wait_dropped")
                           and all(v == "OK" for v in verdicts.values()))
            # A coincident scheduled checkpoint already performs the first scope review.
            # Leave that checkpoint eligible for the normal guarded local deferral.
            if build_due and not (build_due == "local" and scheduled):
                reasons.append("reassess the build scope" if build_due == "local" else
                               "repeated builds without a reviewed measurement")
            if intervention:
                reasons.append(f"{intervention} preparation steps without a scientific measurement")
            # Health and cleanup take precedence over both routine triggers, even when they coincide.
            # Keep a pending merge visible to peers from card creation through both reviews.
            routine = not reasons and not cl and not t.get("integrate")
            t["integrate"] = []
            if directive_accepted:
                reasons.insert(0, "the coder reports its directive is done")
            if scheduled:
                reasons.append(f"scheduled (every {self.N} steps)")
            if isinstance(row, dict):
                if row.get("results"):
                    from .record import result_supersession
                    lineage = result_supersession(jsonl_dicts(self.p.results))
                    if any(r in lineage["corrects"] or lineage["status"](r) != "current" for r in row["results"]):
                        row["invalidates_evidence"] = True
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
            reason = f"{team_name(tid)}: " + "; ".join(reasons)
            if (local_check and cfg.TEAM_LOCAL_REPLAN and _under_replan_cap(t)
                    and not self._global_deferral_blocked() and self._other_team_long_busy(tid)
                    and not self.st.get("paused") and not self.stop_req.is_set()
                    and self.local_replan_team(tid)):
                return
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
        if hasattr(self, "record_interval"):
            self.record_interval("wait", float(w.get("since") or time.time()), time.time(),
                                 team=tid, step=w.get("step"), mode=w.get("mode"))
        self.ev(f"{tid}: background job {result}")
        self.set_team_phase(tid, "coder", wait=None, wait_result={"result": result, **w})

    def _capture_registrations(self, tid: str, report_text: str, directive_text: str = "") -> dict:
        """Capture existing confirmation registration files and their SHA-256 hashes before observation."""
        wd = self.team_dir(tid)
        cands = []
        for text in (report_text, directive_text):
            for m in re.finditer(r"^[ \t]*(?:[-*][ \t]+)?\*{0,2}REGISTRATION\*{0,2}:[ \t]*`?([^\s`\n]+)`?", text, re.M | re.I):
                cands.append(m.group(1).strip(".,;:"))
            for m in re.finditer(r"[`\"'\s(]([A-Za-z0-9_./-]*?(?:reg|prereg)[A-Za-z0-9_./-]*\.[a-z0-9]{1,6})[`\"'\s),;:]", text, re.I):
                cands.append(m.group(1))
        out = {}
        for raw in cands:
            norm, sha = registration_file_hash(self.repo, raw, wd=wd)
            if norm and sha and norm not in out:
                out[norm] = sha
        return out

    def collect_results(self, tid: str) -> None:
        """Stamp new coder rows before review. Other teams can append to the lead registry too."""
        t = self.team(tid)
        wd = self.team_dir(tid)
        src = wd / cfg.RESULTS_FILE
        isolated = self.is_isolated(tid) and cfg.RESULTS_FILE.startswith(cfg.LOOP + "/")
        mode, step = t.get("step_mode", "unknown"), t.get("step")
        step_dir = t.get("step_directive", t.get("directive"))
        launch_regs = t.get("origin_registrations") or {}
        dir_regs = t.get("directive_registrations") or {}
        warnings = t["mode_warnings"] = []
        with self.lock:
            if not src.is_file():
                return
            original = src.read_bytes()
            lines = original.splitlines(keepends=True)
            mark = t.get("results_mark") or 0
            offset = t.get("results_offset", 0) if isolated else mark
            additions = []
            for i in range(offset, len(lines)):
                try:
                    row = json.loads(lines[i])
                except (ValueError, UnicodeError):
                    continue
                if not isinstance(row, dict) or not row.get("id"):
                    continue
                # Only this step's writer can own the row. Never re-label an earlier experiment.
                if not isolated and (row.get("swarm") or row.get("team", tid) != tid):
                    continue
                if i >= mark and step:
                    same_step = row.get("step") in (step, t.get("launch_step") or step)
                    owned = same_step and row.get("team", tid if isolated else None) == tid
                    actual = mode if owned else "unknown"
                    # A diagnostic inside a confirmation turn is still development evidence.
                    if actual == "confirmation" and row.get("mode") not in (None, "confirmation"):
                        actual = "exploration" if row["mode"] == "exploration" else "unknown"
                    if row.get("swarm"):
                        actual = "exploration"
                    if not owned or row.get("mode") not in (None, mode):
                        warnings.append(f"{str(row['id'])[:80]} recorded as {actual} after checking step ownership")
                    reg_changed = False
                    if owned and actual == "confirmation" and row.get("registration"):
                        reg = str(row.get("registration") or "").strip()
                        if is_registration_path(reg):
                            norm, cur_sha = registration_file_hash(self.repo, reg, wd=wd)
                            prior = dir_regs.get(norm) if norm else None
                            if not cur_sha:
                                reg_ver = "missing"
                                warnings.append(f"{str(row['id'])[:80]} cites missing registration file '{reg}'")
                            elif norm in launch_regs:
                                reg_ver = "prospective_launch" if launch_regs[norm] == cur_sha else "post_launch_modified"
                                if reg_ver == "post_launch_modified":
                                    warnings.append(f"{str(row['id'])[:80]} registration '{norm}' changed after job launch")
                            elif prior and prior.get("directive") == step_dir and int(prior.get("step") or 0) < int(step):
                                reg_ver = "prospective_prior_step" if prior.get("sha256") == cur_sha else "post_launch_modified"
                                if reg_ver == "post_launch_modified":
                                    warnings.append(f"{str(row['id'])[:80]} registration '{norm}' changed after earlier capture")
                            elif t.get("launch_step") and launch_regs:
                                reg_ver = "post_launch_modified"
                                warnings.append(f"{str(row['id'])[:80]} registration '{norm}' was not captured at job launch")
                            else:
                                reg_ver = "same_step_file"
                            if row.get("registration_verified") != reg_ver or (cur_sha and row.get("registration_sha256") != cur_sha):
                                row["registration_verified"] = reg_ver
                                if cur_sha:
                                    row["registration_sha256"] = cur_sha
                                reg_changed = True
                    identity = {}
                    if owned and not row.get("swarm"):
                        identity = {"directive_kind": step_directive_kind(t), "run": self.st["run_id"]}
                    if (reg_changed or row.get("mode") != actual or row.get("team") != tid
                            or any(row.get(k) != v for k, v in identity.items())):
                        row.update(identity)
                        row.update(mode=actual, team=tid)
                        lines[i] = (json.dumps(row) + "\n").encode()
                if isolated:
                    row.setdefault("team", tid)
                    additions.append(row)
            if b"".join(lines) != original:
                # Preserve all untouched lines byte-for-byte, including legacy and concurrent peer rows.
                with tempfile.NamedTemporaryFile(dir=src.parent, delete=False) as f:
                    tmp = Path(f.name)
                    f.writelines(lines)
                try:
                    if src.read_bytes() != original:
                        raise RuntimeError("Experiment registry changed during collection. Resume to retry.")
                    tmp.chmod(src.stat().st_mode)
                    tmp.replace(src)
                finally:
                    tmp.unlink(missing_ok=True)
            if isolated and additions:
                # A stop after append but before save must not publish the same results twice.
                existing = {(str(r.get("id")), r.get("team"), str(r.get("step")))
                            for r in jsonl_dicts(self.p.results)}
                with self.p.results.open("a") as f:
                    for row in additions:
                        if (str(row["id"]), tid, str(row.get("step"))) not in existing:
                            f.write(json.dumps(row) + "\n")
                t["results_offset"] = len(lines)
                self.save()

    def parallel(self, jobs: list) -> list:
        futs = [self.pool.submit(*job) for job in jobs]
        while True:
            _, pending = cf.wait(futs, timeout=1)
            if not pending:
                return [f.result() for f in futs]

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
                        self.request_checkpoint(f"{team_name(tid)}: completed directive requires a checkpoint")
                    continue
                if (ph == "coder" and t.get("pending_swarm") and not t.get("step") and not t.get("swarm")
                        and t.get("mode") != "confirmation" and not t.get("wait_result") and not t.get("wait_review_wake")):
                    self.dispatch_swarm(tid)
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
                self.alert(f"{team_name(tid)} lost contact with an agent: {e}. Check its terminal, then resume.")
                with self.lock:
                    t["error"] = str(e)
                    t["local_error"] = True
                    self.save()
            except Exception as e:
                cfg.log.error("team %s crashed:\n%s", tid, traceback.format_exc())
                self.alert(f"{team_name(tid)} hit an error ({e}); it's paused. Check the log, then /resume.")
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
                except NoAskBlocked as e:
                    with self.lock:
                        self.st["paused"] = True
                        self.save()
                    self.alert(f"Checkpoint paused. {e}")
                except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as e:
                    cl = self.st.get("code_cleanup") or {}
                    with self.lock:
                        if cl.get("mode") == "refactor":
                            cl["error"] = str(e)
                        self.st["paused"] = True
                        self.save()
                    if cl.get("mode") == "refactor":
                        self.alert(f"Refactoring paused. {e}. Check the worktrees and resume.")
                    else:
                        self.alert(f"Checkpoint paused: {e}")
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
            if self.status_thread.is_alive():
                self.status_thread.join(timeout=2)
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
            self.status_thread.start()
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
            if self.status_thread.is_alive():
                self.status_thread.join(timeout=2)
            for a in self.agents.values():
                a.set("idle")
            self.save()
            self.stop_server()
            logging.shutdown()
            if hard:
                os._exit(code)
        self.pool.shutdown(wait=False, cancel_futures=True)
        return code

