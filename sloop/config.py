"""Default settings, user config loader, and protocol/record constants."""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

# ═══════════════ DEFAULTS (override them in herdr_loop_config.py) ═══════════════
PLANNER = {"kind": "agy", "args": []}
TEAM_ROLES = {                     # every team has these three agents
    "coder": {"kind": "codex", "args": []},      # coder: implements code and runs experiments
    "bugs": {"kind": "agy", "args": []},         # bug reviewer: correctness, tests, reproducibility
    "science": {"kind": "claude", "args": []},   # science reviewer: methodology, validity, claims
}
AGENT_ARGS: dict = {}              # shortcut: {"planner": [...], "coder": [...], "bugs": [...], "science": [...]}
REPORTER = {"kind": "claude", "args": []}  # keeps the slides (projects with a project record); without args of its
                                           # own, it uses those of another agent of the same kind
PLANNER_MODEL = "agy:gemini-4-neon@xhigh"  # model/effort for Planner (empty = PLANNER/AGENT_ARGS default)
CODER_MODEL = "codex:gpt-6.3-astra@high"   # model/effort for Team Coders (empty = TEAM_ROLES/AGENT_ARGS default)
BUGS_MODEL = "agy:gemini-4-neon@high"      # model/effort for Bug / code reviewers (empty = default)
SCIENCE_MODEL = "claude:opus@xhigh"        # model/effort for Science reviewers (empty = default)
REPORTER_MODEL = "claude:opus@high"        # model/effort for Overview Slides writer (empty = default)
SLIDES_REVIEW_MODEL = "agy:gemini-4-neon@high"  # model that reviews Overview Slides (empty = auto other provider)
SLIDES_AFTER_CHECKPOINT = True     # the reporter updates the slides after every checkpoint (and whenever you ask)
SLIDES_PLAIN_WAIT_SEC = 900        # after a checkpoint, the slides wait this long at most for the plain words to finish
SLIDES_STORY = True                # plan Overview Slides from a story contract (story.md) and storyline (storyline.json)
SLIDES_COLD_READ = True            # review Overview Slides with a separate cold read (deck text only) before accuracy check
BRIEFING_AFTER_CHECKPOINT = True   # auto-refresh the independent Project Brief after every checkpoint
BRIEFING_STATUS_MIN = 15           # refresh only Current status during a run (0 = manual only)
PLAN_CRITIC_ENABLED = True         # independent challenge before high-leverage plans run
PLAN_CRITIC_MODEL = ""             # Auto prefers a different provider from the active planner
PLAN_CRITIC_TIMEOUT_SEC = 480      # time limit for the read-only critique
BRIEFING_MODEL = ""                # model name from CHAT_MODELS for Project Brief (empty = Advisor setting or first installed)
ADVISOR_TERMINALS = True           # allow the Advisor to request recent agent output for this project
ADVISOR_MODEL = ""                 # model name from CHAT_MODELS for Research Advisor & record drafting (empty = first installed)
DATAVIZ_MODEL = "claude:opus@high"         # model for Visualization generation (empty = first installed)
DATAVIZ_REVIEW_MODEL = "codex:gpt-6.3-astra@high"  # model that reviews Visualization figures (empty = auto other provider)
PLAIN_AFTER_CHECKPOINT = True      # rewrite the Explorer's changed parts in plain words after every checkpoint
PLAIN_COLD_READ = True             # review Milestones plain words with a separate blind cold read before accuracy check
PLAIN_MODEL = "claude:opus@high"           # model that writes Milestones plain words (empty = first installed)
PLAIN_REVIEW_MODEL = "codex:gpt-6.3-astra@high"    # model that reviews Milestones plain words (empty = auto other provider)
CHAT_MODELS = [                    # the app's chat about a project: command-line agents run headless on your
    {"name": "Claude Code", "kind": "claude", "args": []},   # subscriptions; "args" picks a model, e.g.
    {"name": "Codex", "kind": "codex", "args": []},          # ["--model", "sonnet"]; kinds: claude, codex, agy
    {"name": "Antigravity", "kind": "agy", "args": []},
]
CHAT_TIMEOUT_SEC = 900             # longest a chat reply may take
MEMORY_MODEL = "claude:opus@high"  # writes plain-language summaries in Memory
MEMORY_REVIEW_MODEL = "agy:gemini-4-neon@high"  # checks Memory summaries (empty = auto other provider)
HISTORY_MODEL = "claude:opus@high"  # scans project history for possible lessons
HISTORY_REVIEW_TIMEOUT_SEC = 7200  # limit for one Project memory model call
MAX_TEAMS = 3                      # most workstreams the planner may run in parallel
AUTONOMY_MODE = "high"             # "high" (act on best judgment; strategic check-ins only) or "standard"
AUTONOMY_MODES = ("high", "standard")
SWARM_ALLOW_SUGGESTIONS = True     # planner may suggest a swarm via Requests when stuck/at a fork (never auto-launches)
SWARM_ALLOW_EARLY_BRANCHING = False  # opt-in: allow planner to propose bounded 2-3 way swarms early for competing hypotheses
SWARM_MAX_EXPLORERS = 3            # max isolated parallel explorers per swarm round (2-6)
SWARM_MAX_ROUNDS = 2               # max exploration rounds before forced convergence (1-4)
SWARM_EXPLORER_MODELS = "diverse_frontier"  # "diverse_frontier" (installed frontier CLIs) or "same" (CODER_MODEL)
SWARM_EXPLORER_1_MODEL = ""        # model/effort for each swarm explorer, like CODER_MODEL ("codex:gpt-6.3-astra@high");
SWARM_EXPLORER_2_MODEL = ""        # empty = picked by SWARM_EXPLORER_MODELS. Used from the next swarm round.
SWARM_EXPLORER_3_MODEL = ""
SWARM_EXPLORER_4_MODEL = ""
SWARM_EXPLORER_5_MODEL = ""
SWARM_EXPLORER_6_MODEL = ""
SWARM_SYNTH_MODEL = ""             # model/effort for the swarm's synthesizer (empty = the coder's)
SWARM_MAX_LOCAL_HEAVY = 1          # legacy fallback constant (planner sets per-swarm Local heavy max from machine specs)
CHECKPOINT_EVERY = 5               # steps (per team) between scheduled checkpoints
TRIGGER_NO_COMMIT_STEPS = 3        # early checkpoint: a team's coder made no commit this many steps in a row
TRIGGER_BOTH_CHANGES_STEPS = 3     # early checkpoint: both reviewers asked for changes this many steps in a row
TRIGGER_SINGLE_REVIEWER_CHANGES = 3  # early checkpoint: either reviewer asked for changes this many steps in a row
TRIGGER_MALFORMED_STREAK = 3       # early checkpoint: an agent wrote unusable files this many turns in a row
FAST_CRASH_SEC = 15                # turn finishing faster than this without output triggers outage diagnostics
# Per-project network overrides (absolute folder -> bool). Existing lists remain explicit allowlists.
CODER_NETWORK_PROJECTS = {}
PLANNER_NETWORK_PROJECTS = {}
REVIEWER_NETWORK_PROJECTS = {}
SWARM_NETWORK_PROJECTS = {}
HEADLESS_REVIEWERS = False         # run step/checkpoint reviews headless (codex exec / claude -p) instead of in panes
HEADLESS_EXPLORATION_REVIEWS = False  # opt-in: run exploration step reviews headless (medium effort); confirmation & checkpoints stay interactive
ISOLATE_LEAD_TEAM = False          # run team t1 in its own git worktree instead of the main checkout
TEAM_LOCAL_REPLAN = True           # replan a finished team locally when another team is mid-long-turn
DEFER_ROUTINE_CHECKPOINT = True    # allow bounded continuation when a peer stalls on an error, question, or prompt
MAX_LOCAL_REPLANS_PER_TEAM = 2     # max local replans per team between full checkpoints
PEER_STALL_MIN = 5                 # minutes a peer turn runs before TEAM_LOCAL_REPLAN treats it as long-busy
WAKE_ON_WAIT_OBJECTION = True      # wake coder for new reviewer objections on a running job
CLEANUP_SUGGEST = True             # suggest a code cleanup in Requests when a milestone is done or the code grew
CLEANUP_GROWTH = 0.5               # ... by this fraction since the last cleanup (or the run's start)
CLEANUP_MIN_LINES = 2000           # never suggest one for less code than this
CLEANUP_STEPS = {"light": 2, "thorough": 4}  # single-team steps, or maximum waves in a thorough refactor
CLEANUP_BASELINE_MAX_MIN = 20      # target max minutes for pre/post-refactor verification suites (0 = unlimited)
RESET_AT_CHECKPOINT = False        # legacy: force hard context clear on all team roles at every checkpoint
PLANNER_COMPACT_CHECKPOINTS = 8    # soft-compact planner every N checkpoints where supported (0 = off)
PLANNER_RESET_CHECKPOINTS = 16     # after N full checkpoints, reset at a project milestone change or at 2N (0 = off)
PLANNER_RESET_EVERY = 8            # legacy alias (maps to compact=N, reset=2*N if set in older herdr_loop_config.py)
CODER_COMPACT_TURNS = 8            # soft-compact coder after N turns since last compact/reset (0 = off)
CODER_RESET_TURNS = 18             # after N turns, reset at assignment change or 2N if compaction works (0 = off)
REVIEWER_RESET_TURNS = 6           # after N turns, reset at assignment change or at 2N (0 = off)
CLEAR_COMMAND = {"agy": "/clear", "codex": "/clear", "claude": "/clear"}
CLEAR_WAIT_SEC = 4
COMPACT_COMMAND = {
    "claude": "/compact Keep our active directive, key file paths, test commands, and dead ends already ruled out.",
    "codex": "/compact",
    "agy": "",
}
COMPACT_WAIT_SEC = 6
GOAL_FILE_PREFIXES = ("README", "MILESTONE", "ROADMAP", "GOAL")
SHARE_INTO_TEAMS = ["data", "datasets", ".venv*", "venv*", "models"]  # untracked folders/globs linked into parallel teams
WAIT_POLL_SEC = 60
WAIT_MAX_HOURS = 24
ALLOW_WAIT_COMMANDS = False        # also allow `WAIT_FOR: cmd <shell command>` (runs outside any agent sandbox)
RESULTS_FILE = ".herdr-loop/results.jsonl"
KEEP_STEPS_LIVE = 10
KEEP_CHECKPOINTS_LIVE = 3
KEEP_SLIDE_VERSIONS = 25
ARCHIVE_INBOX_AFTER_DAYS = 7
DISK_WARN_FREE_GB = 20             # warn in Overview when volume free space drops below this (0 = off)
DISK_PAUSE_FREE_GB = 5             # auto-pause the loop when volume free space drops below this (0 = off)
DISK_SPIKE_GB = 5                  # warn when a single checkpoint grows the project by more than this (0 = off)
LARGE_FILE_WARN_MB = 25            # flag tracked git files / commits larger than this in MB (0 = off)
TURN_NOTIFY_MIN = 90
NOTIFY_MACOS = True
APP_PORT = 8765                    # the app's port on 127.0.0.1 (a nearby free one if it's taken)
TYPING_HOLD_SEC = 60               # an agent you type to gets no loop tasks until this long after your last key
PHONE_LIST = "Sloop"               # the Reminders list `herdr_loop.py phone` keeps in step with your loops (keep it unshared)
PHONE_POLL_SEC = 15                # how often the phone remote checks the loops and the list
PHONE_ALERT_DELAY_SEC = 30         # a new reminder alerts this long after it's made, so it reaches your phone first
PHONE_ACTION_HOURS = 12            # a tick on a reminder older than this does nothing
PHONE_SHOW_TERMINAL = False        # put the last lines of a stuck agent's terminal in its reminder (secrets masked)
PHONE_CAFFEINATE = True            # the phone remote keeps the Mac from sleeping when idle while it runs
APP_TITLE = "Sloop"
RULES_DIR = ""                     # folder with the agents' rules (rules/*.md); empty = rules/ next to herdr_loop.py
# ═════════════════════════════════════════════════════════════════════════════════

# Snapshot of clean defaults so reloading user config starts from a known baseline
_DEFAULT_SETTINGS = {
    k: (dict(v) if isinstance(v, dict) else list(v) if isinstance(v, list) else v)
    for k, v in list(globals().items())
    if k.isupper() and k != "BASE_DIR"
}
_DEFAULT_SETTINGS["TEAM_ROLES"] = {k: dict(v) for k, v in TEAM_ROLES.items()}
_DEFAULT_SETTINGS["CHAT_MODELS"] = [dict(x) for x in CHAT_MODELS]

MODEL_SETTING_KEYS = (
    "PLAN_CRITIC_MODEL",
    "BRIEFING_MODEL",
    "ADVISOR_MODEL",
    "DATAVIZ_MODEL",
    "DATAVIZ_REVIEW_MODEL",
    "PLAIN_MODEL",
    "PLAIN_REVIEW_MODEL",
    "MEMORY_MODEL",
    "MEMORY_REVIEW_MODEL",
    "SLIDES_REVIEW_MODEL",
)
ROLE_MODEL_KEYS = (
    "PLANNER_MODEL",
    "CODER_MODEL",
    "BUGS_MODEL",
    "SCIENCE_MODEL",
    "REPORTER_MODEL",
)
SWARM_MODEL_KEYS = (*(f"SWARM_EXPLORER_{i}_MODEL" for i in range(1, 7)), "SWARM_SYNTH_MODEL")
_ROLE_SETTING_MAP = (
    ("PLANNER_MODEL", "planner"),
    ("CODER_MODEL", "coder"),
    ("BUGS_MODEL", "bugs"),
    ("SCIENCE_MODEL", "science"),
    ("REPORTER_MODEL", "reporter"),
)
_DEFAULT_ROLE_ARGS = {
    "agy": ["--mode=auto"],
    "codex": ["--sandbox", "workspace-write", "--ask-for-approval", "never"],
    "claude": ["--permission-mode", "auto"],
}

# Flags that keep an unattended agent from stopping at a prompt when it starts. Codex asks whether to update when a
# new version is out, and waits for an answer; Claude Code and Antigravity update in the background without asking.
_UNATTENDED_FLAGS = {"codex": ["-c", "check_for_update_on_startup=false"]}
_UNATTENDED_OK: dict = {}


def unattended_args(kind: str) -> list:
    """`_UNATTENDED_FLAGS` for `kind`, if its installed CLI takes them. Codex refuses settings it doesn't know, and an
    agent that can't start is worse than one that may ask, so this checks once per process."""
    flags = _UNATTENDED_FLAGS.get(kind) or []
    if flags and kind not in _UNATTENDED_OK:
        try:
            ok = subprocess.run([kind, *flags, "features", "list"], capture_output=True, stdin=subprocess.DEVNULL,
                                timeout=30).returncode == 0
        except (OSError, subprocess.SubprocessError):
            ok = False
        _UNATTENDED_OK[kind] = ok
        if not ok:
            log.info("%s doesn't take %s; its agents may stop at an update prompt", kind, " ".join(flags))
    return list(flags) if _UNATTENDED_OK.get(kind) else []


# Codex's workspace-write sandbox keeps every .git read-only, and a worktree's git folder (outside its checkout) too,
# and the rest of the project: a Codex coder or explorer couldn't commit, or queue a heavy run through Sloop's lock in
# .herdr-loop/locks. Sloop gives such an agent a permission profile instead: the same sandbox, plus write access to
# its checkout's git folders and the lock folder (checked with `codex sandbox`: commits and the lock work, and other
# writes outside its folder are still refused). Profiles don't mix with --sandbox, so that flag goes.
_CODEX_PROFILE_OK: dict = {}


_NETWORK_ROLES = {"coder": "coder", "planner": "planner", "bugs": "reviewer", "science": "reviewer",
                  "explorer": "swarm", "synthesizer": "swarm"}
_NETWORK_KEYS = {group: group.upper() + "_NETWORK_PROJECTS" for group in _NETWORK_ROLES.values()}


def network_enabled(repo, role: str) -> bool | None:
    """None for agents outside these four project settings (e.g. the slide writer)."""
    group = _NETWORK_ROLES.get(role, role)
    if group not in _NETWORK_KEYS:
        return None
    projects = globals()[_NETWORK_KEYS[group]]
    path = str(Path(repo).resolve())
    if isinstance(projects, dict):
        return projects.get(path, group in ("coder", "planner")) is True
    return isinstance(projects, list) and path in projects


def network_prompt(text: str, enabled: bool | None) -> str:
    if enabled is None:
        return text
    if enabled:
        rule = "Network access is allowed for this task within project scope and provider permissions."
    else:
        rule = ("Network access is off for this role. Use local resources only. Do not make network calls or "
                "use web tools. Report blocked dependencies. Other roles have their own network settings.")
    return text + "\n" + rule


def codex_workspace_args(args: list) -> list | None:
    """Flags without workspace-write, or None for a sandbox policy Sloop doesn't manage."""
    at = next((i for i, x in enumerate(args) if x in ("--sandbox", "-s") and args[i + 1:i + 2] == ["workspace-write"]),
              None)
    if at is not None:
        return args[:at] + args[at + 2:]
    if "--sandbox=workspace-write" in args:
        return [x for x in args if x != "--sandbox=workspace-write"]
    return None


def codex_sandbox_args(args: list, cwd, repo, *, network: bool = False) -> list:
    """Grant workspace-write agents their git folders and the queue lock. Set network access explicitly
    in both sandbox formats so a user's global Codex settings don't determine a project's permissions."""
    args = list(args)
    rest = codex_workspace_args(args)
    if rest is None:
        return args
    locks = Path(repo) / LOOP / "locks"
    locks.mkdir(parents=True, exist_ok=True)
    grant = [str(locks.resolve())]
    r = subprocess.run(["git", "-C", str(cwd), "rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir"],
                       capture_output=True, text=True)
    if r.returncode == 0:
        grant += [str(Path(x).resolve()) for x in r.stdout.split() if x]
    grant = list(dict.fromkeys(grant))
    profile = ["-c", 'default_permissions="sloop"', "-c", 'permissions.sloop.extends=":workspace"', "-c",
               "permissions.sloop.filesystem={" + ",".join(f"{json.dumps(p)}=\"write\"" for p in grant) + "}"]
    if "codex" not in _CODEX_PROFILE_OK:
        try:
            ok = subprocess.run(["codex", *profile, "features", "list"], capture_output=True,
                                stdin=subprocess.DEVNULL, timeout=30).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            ok = False
        _CODEX_PROFILE_OK["codex"] = ok
        if not ok:
            log.info("codex doesn't take a permission profile on its command line; its agents get --add-dir instead, "
                     "which lets them use the run queue but may not let them commit")
    if _CODEX_PROFILE_OK["codex"]:
        return rest + profile + ["-c", f"permissions.sloop.network.enabled={json.dumps(network)}"]
    return args + [x for p in grant for x in ("--add-dir", p)] + [
        "-c", f"sandbox_workspace_write.network_access={json.dumps(network)}"]


@lru_cache(maxsize=None)
def _supports_session_settings(kind: str) -> bool:
    try:
        r = subprocess.run([kind, "--help"], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=10)
        return r.returncode == 0 and "--settings " in r.stdout + r.stderr
    except (OSError, subprocess.TimeoutExpired):
        return False


def _agy_permissions(enabled: bool) -> dict | None:
    # A session override can replace the whole permissions object. Preserve existing rules, including
    # higher-priority asks and denials. Don't forward unrelated settings or change the user's file.
    f = agy_settings_file()
    try:
        rules = json.loads(f.read_text()).get("permissions", {}) if f.exists() else {}
    except (OSError, ValueError, AttributeError):
        return None
    if not isinstance(rules, dict):
        return None
    entries = rules.setdefault("allow" if enabled else "deny", [])
    if not isinstance(entries, list):
        return None
    if "read_url(*)" not in entries:
        entries.append("read_url(*)")
    return rules


def _codex_review_args(args: list, enabled: bool) -> list:
    """codex exec rejects the interactive approval flag. Keep its policy and existing filesystem scope."""
    out = []
    it = iter(args)
    for arg in it:
        if arg in ("--ask-for-approval", "-a"):
            value = next(it, None)
            if value is None:
                raise ValueError(f"Missing value for {arg}")
            out += ["-c", "approval_policy=" + json.dumps(value)]
        elif arg.startswith("--ask-for-approval="):
            out += ["-c", "approval_policy=" + json.dumps(arg.split("=", 1)[1])]
        else:
            out.append(arg)
    if codex_workspace_args(args) is not None:
        out += ["-c", f"sandbox_workspace_write.network_access={json.dumps(enabled)}"]
    return out


@contextmanager
def session_args(kind: str, args: list, enabled: bool | None, *, headless=False):
    """Launch-only options. Custom settings files and agents outside the role switches stay untouched."""
    if enabled is None:
        yield args
    elif kind == "codex":
        yield _codex_review_args(args, enabled) if headless else args
    elif (any(x == "--settings" or x.startswith("--settings=") for x in args)
          or kind not in ("agy", "claude") or not _supports_session_settings(kind)):
        yield args
    elif kind == "claude":
        # When enabled, let Claude's own rules decide. Never disable the user's filesystem sandbox.
        settings = {"sandbox": {"network": {"strictAllowlist": True}},
                    "permissions": {"deny": ["WebFetch", "WebSearch"]}}
        yield args if enabled else args + ["--settings", json.dumps(settings, separators=(",", ":"))]
    else:
        permissions = _agy_permissions(enabled)
        if permissions is None:
            yield args
            return
        # Existing rules can contain private paths or commands. Keep them out of argv and herdr logs.
        with tempfile.NamedTemporaryFile("w", prefix="sloop-agy-", suffix=".json") as f:
            json.dump({"permissions": permissions}, f)
            f.flush()
            yield args + ["--settings", f.name]


# Antigravity asks "Do you trust the contents of this project?" the first time it starts in a folder, and waits. Its
# answers are kept in this file's "trustedWorkspaces" list (a trusted folder doesn't cover the folders inside it), so
# the loop adds each folder inside a project where it starts an Antigravity agent. SLOOP_AGY_SETTINGS moves it (tests).
_TRUST_LOCK = threading.Lock()


def agy_settings_file() -> Path:
    return Path(os.environ.get("SLOOP_AGY_SETTINGS") or Path.home() / ".gemini" / "antigravity-cli" / "settings.json")


def _edit_agy_trust(change) -> bool:
    """Apply `change(list) -> list` to Antigravity's trusted folders, keeping the rest of the file. False if the file
    can't be read as Antigravity's settings, so nothing of Antigravity's is overwritten."""
    f = agy_settings_file()
    with _TRUST_LOCK:
        try:
            d = json.loads(f.read_text()) if f.exists() else {}
        except (OSError, ValueError):
            return False
        tw = d.get("trustedWorkspaces", []) if isinstance(d, dict) else None
        if not isinstance(tw, list):
            return False
        new = change(list(tw))
        if new == tw:
            return True
        d["trustedWorkspaces"] = new
        try:
            f.parent.mkdir(parents=True, exist_ok=True)
            tmp = f.with_name(f.name + ".sloop-tmp")
            tmp.write_text(json.dumps(d, indent=2) + "\n")
            if f.exists():
                os.chmod(tmp, f.stat().st_mode & 0o777)
            os.replace(tmp, f)
        except OSError:
            return False
    return True


def folder_forms(folder) -> list:
    """A folder as written and with symlinks resolved (/tmp is /private/tmp on a Mac): either may be what a CLI sees."""
    p = Path(folder).absolute()
    return list(dict.fromkeys([str(p), str(p.resolve())]))


def trust_folder(kind: str, folder) -> bool:
    """Trust `folder` for `kind`'s CLI before an agent starts there, so it doesn't stop to ask. Only Antigravity needs
    it: Claude Code and Codex haven't asked in the loop's folders."""
    if kind != "agy":
        return False
    forms = folder_forms(folder)
    return _edit_agy_trust(lambda tw: tw + [p for p in forms if p not in tw])


def untrust_folder(folder) -> None:
    """Take a folder the loop is deleting (a swarm explorer's) off Antigravity's trusted list."""
    forms = folder_forms(folder)
    _edit_agy_trust(lambda tw: [x for x in tw if x not in forms])

# Settings the app's Settings dialog and inline model pickers may safely inspect and edit (Mac-only)
EDITABLE_KEYS = (
    "PLAN_CRITIC_ENABLED",
    "PLAN_CRITIC_MODEL",
    "PLAN_CRITIC_TIMEOUT_SEC",
    "PLANNER_MODEL",
    "CODER_MODEL",
    "BUGS_MODEL",
    "SCIENCE_MODEL",
    "REPORTER_MODEL",
    "MAX_TEAMS",
    "AUTONOMY_MODE",
    "SWARM_ALLOW_SUGGESTIONS",
    "SWARM_ALLOW_EARLY_BRANCHING",
    "SWARM_MAX_EXPLORERS",
    "SWARM_MAX_ROUNDS",
    "SWARM_EXPLORER_MODELS",
    *SWARM_MODEL_KEYS,
    "CHECKPOINT_EVERY",
    "TRIGGER_SINGLE_REVIEWER_CHANGES",
    "PLANNER_COMPACT_CHECKPOINTS",
    "PLANNER_RESET_CHECKPOINTS",
    "CODER_COMPACT_TURNS",
    "CODER_RESET_TURNS",
    "REVIEWER_RESET_TURNS",
    "SLIDES_AFTER_CHECKPOINT",
    "SLIDES_STORY",
    "SLIDES_COLD_READ",
    "BRIEFING_AFTER_CHECKPOINT",
    "BRIEFING_STATUS_MIN",
    "ADVISOR_TERMINALS",
    "BRIEFING_MODEL",
    "ADVISOR_MODEL",
    "DATAVIZ_MODEL",
    "DATAVIZ_REVIEW_MODEL",
    "PLAIN_AFTER_CHECKPOINT",
    "PLAIN_COLD_READ",
    "PLAIN_MODEL",
    "PLAIN_REVIEW_MODEL",
    "MEMORY_MODEL",
    "MEMORY_REVIEW_MODEL",
    "SLIDES_REVIEW_MODEL",
    "HEADLESS_REVIEWERS",
    "HEADLESS_EXPLORATION_REVIEWS",
    "ISOLATE_LEAD_TEAM",
    "TEAM_LOCAL_REPLAN",
    "DEFER_ROUTINE_CHECKPOINT",
    "WAKE_ON_WAIT_OBJECTION",
    "CLEANUP_SUGGEST",
    "CLEANUP_BASELINE_MAX_MIN",
    "SHARE_INTO_TEAMS",
    "TYPING_HOLD_SEC",
    "TURN_NOTIFY_MIN",
    "DISK_WARN_FREE_GB",
    "DISK_PAUSE_FREE_GB",
    "DISK_SPIKE_GB",
    "LARGE_FILE_WARN_MB",
    "NOTIFY_MACOS",
)


def config_file() -> Path:
    return BASE_DIR / "herdr_loop_config.py"


def _reset_defaults() -> None:
    g = globals()
    for k, v in _DEFAULT_SETTINGS.items():
        if k == "TEAM_ROLES":
            g[k] = {rk: dict(rv) for rk, rv in v.items()}
        elif k == "CHAT_MODELS":
            g[k] = [dict(x) for x in v]
        elif isinstance(v, dict):
            g[k] = dict(v)
        elif isinstance(v, list):
            g[k] = list(v)
        else:
            g[k] = v


_CONFIG_SIG = None
_BASE_ROLE_KINDS: dict = {}
_EXPLICIT_USER_KEYS: set = set()


def _config_sig():
    cfg = config_file()
    try:
        if cfg.exists():
            st = cfg.stat()
            return (st.st_mtime_ns, st.st_size)
    except OSError:
        pass
    return None


def _load_user_config() -> None:
    global _CONFIG_SIG, _BASE_ROLE_KINDS, _EXPLICIT_USER_KEYS
    _reset_defaults()
    cfg = config_file()
    g = globals()
    _CONFIG_SIG = _config_sig()
    _EXPLICIT_USER_KEYS = set()
    if cfg.exists():
        ns: dict = {}
        exec(compile(cfg.read_text(), str(cfg), "exec"), ns)
        # The original Codex switch recorded grants only. Import them without overriding role settings
        # or changing the default for new projects.
        grants = ns.get("CODEX_NETWORK_PROJECTS")
        if isinstance(grants, list):
            ns.setdefault("CODER_NETWORK_PROJECTS", {p: True for p in grants if isinstance(p, str)})
        _EXPLICIT_USER_KEYS = {k for k in ns if k.isupper() and k in _DEFAULT_SETTINGS}
        for k, v in ns.items():
            if k.isupper() and k in _DEFAULT_SETTINGS:
                g[k] = v
        # Backwards compatibility: map legacy PLANNER_RESET_EVERY -> separate compact/reset settings unless overridden
        if "PLANNER_RESET_EVERY" in ns:
            legacy_pr = max(0, int(ns["PLANNER_RESET_EVERY"] or 0))
            if "PLANNER_COMPACT_CHECKPOINTS" not in ns:
                g["PLANNER_COMPACT_CHECKPOINTS"] = legacy_pr
            if "PLANNER_RESET_CHECKPOINTS" not in ns:
                g["PLANNER_RESET_CHECKPOINTS"] = 2 * legacy_pr
    legacy = {"codex": "bugs", "claude": "science"}  # v2 AGENT_ARGS keys
    for k, args in (g["AGENT_ARGS"] or {}).items():
        k = legacy.get(k, k) if legacy.get(k) not in g["AGENT_ARGS"] else k
        if k == "planner":
            g["PLANNER"] = {**g["PLANNER"], "args": list(args)}
        elif k == "reporter":
            g["REPORTER"] = {**g["REPORTER"], "args": list(args)}
        elif k in g["TEAM_ROLES"]:
            g["TEAM_ROLES"][k] = {**g["TEAM_ROLES"][k], "args": list(args)}
    if not g["REPORTER"]["args"]:  # e.g. the permission flags that keep an agent from stopping to ask
        same = [r["args"] for r in (g["PLANNER"], *g["TEAM_ROLES"].values()) if r["kind"] == g["REPORTER"]["kind"]]
        g["REPORTER"] = {**g["REPORTER"], "args": list(next((x for x in same if x), []))}
    _BASE_ROLE_KINDS = {
        "PLANNER_MODEL": g["PLANNER"]["kind"],
        "CODER_MODEL": g["TEAM_ROLES"]["coder"]["kind"],
        "BUGS_MODEL": g["TEAM_ROLES"]["bugs"]["kind"],
        "SCIENCE_MODEL": g["TEAM_ROLES"]["science"]["kind"],
        "REPORTER_MODEL": g["REPORTER"]["kind"],
    }
    _apply_role_model_overrides(g)


def reload_if_changed() -> bool:
    """Reload herdr_loop_config.py only if the file's mtime or size changed since last load."""
    sig = _config_sig()
    if sig == _CONFIG_SIG:
        return False
    _load_user_config()
    return True


def _role_flags_for_spec(spec: str, current_kind: str, current_args: list, all_roles: list) -> tuple:
    """Resolve a role's '<kind>:<model_id>@<effort>' or '<harness>@<effort>' override into (new_kind, new_args),
    preserving permission/sandbox flags when keeping the same harness or borrowing matching flags when switching."""
    s = str(spec or "").strip()
    if not s:
        return current_kind, _fit_args(current_kind, current_args, all_roles)
    base_spec, eff = split_model_spec(s)
    new_kind, mid = "", ""
    if ":" in base_spec:
        k, m = base_spec.split(":", 1)
        k, m = k.strip().lower(), m.strip()
        if k in ("claude", "codex", "agy") and m and _MODEL_ID_RE.match(m):
            new_kind, mid = k, m
    else:
        for cm in globals().get("CHAT_MODELS") or []:
            if cm.get("name") == base_spec or cm.get("kind") == base_spec:
                k = str(cm.get("kind") or "").strip().lower()
                if k in ("claude", "codex", "agy"):
                    new_kind = k
                    break
        if not new_kind and base_spec.lower() in ("claude", "codex", "agy"):
            new_kind = base_spec.lower()
    if not new_kind:
        return current_kind, _fit_args(current_kind, current_args, all_roles)

    if new_kind == current_kind and _flags_fit(new_kind, current_args):
        base_args = _strip_model_and_effort_flags(current_args or [])
    else:
        # Switched harness (or flags written for another one): borrow non-model permission/sandbox flags from
        # another role of that harness, else safe default
        base_args = _borrow_flags(new_kind, all_roles)

    extra = []
    if mid:
        if new_kind == "agy":
            if eff and not _EFFORT_SUFFIX_RE.search(mid):
                cli_mid = f"{mid}-{eff}"
            elif not _EFFORT_SUFFIX_RE.search(mid):
                av = model_catalog().get("agy_variants", {}).get(mid)
                cli_mid = av["variants"].get(av["default"]) if av else mid
            else:
                cli_mid = mid
            extra = ["--model", cli_mid]
        elif new_kind == "claude":
            extra = ["--model", mid] + (["--effort", eff] if eff else [])
        elif new_kind == "codex":
            extra = ["--model", mid] + (["-c", f'model_reasoning_effort="{eff}"'] if eff else [])
    elif eff:
        if new_kind == "claude":
            extra = ["--effort", eff]
        elif new_kind == "codex":
            extra = ["-c", f'model_reasoning_effort="{eff}"']
    return new_kind, base_args + extra


def _apply_role_model_overrides(g: dict) -> None:
    """Apply PLANNER_MODEL / CODER_MODEL / BUGS_MODEL / SCIENCE_MODEL / REPORTER_MODEL onto role configs."""
    all_before = [dict(g["PLANNER"]), dict(g["REPORTER"]), *(dict(v) for v in g["TEAM_ROLES"].values())]
    for key, role in _ROLE_SETTING_MAP:
        spec = str(g.get(key) or "").strip()
        if not spec:
            continue
        if role == "planner":
            nk, na = _role_flags_for_spec(spec, g["PLANNER"]["kind"], g["PLANNER"]["args"], all_before)
            g["PLANNER"] = {"kind": nk, "args": na}
        elif role == "reporter":
            nk, na = _role_flags_for_spec(spec, g["REPORTER"]["kind"], g["REPORTER"]["args"], all_before)
            g["REPORTER"] = {"kind": nk, "args": na}
        elif role in g["TEAM_ROLES"]:
            cur = g["TEAM_ROLES"][role]
            nk, na = _role_flags_for_spec(spec, cur["kind"], cur["args"], all_before)
            g["TEAM_ROLES"][role] = {"kind": nk, "args": na}


_CLI_NAMES = {"agy": "Antigravity", "claude": "Claude Code", "codex": "Codex"}
_ROLE_LABELS = {
    "planner": "Planner",
    "coder": "Coder",
    "bugs": "Bug / code reviewer",
    "science": "Science reviewer",
    "reporter": "Overview Slides reporter",
}
_ROLE_KEY_BY_ROLE = {role: key for key, role in _ROLE_SETTING_MAP}


def _cli_installed(kind: str, path: str = None) -> bool:
    return kind in ("claude", "codex", "agy") and bool(shutil.which(kind, path=path))


def installed_clis(path: str = None) -> list:
    """Installed supported agent CLIs on PATH, in fallback priority order."""
    return [k for k in ("agy", "claude", "codex") if _cli_installed(k, path=path)]


def _raw_role_config(role: str) -> dict:
    g = globals()
    if role == "planner":
        return dict(g["PLANNER"])
    if role == "reporter":
        return dict(g["REPORTER"])
    return dict((g["TEAM_ROLES"] or {}).get(role) or {"kind": "claude", "args": []})


def _borrow_args_for_kind(kind: str) -> list:
    g = globals()
    return _borrow_flags(kind, [g["PLANNER"], g["REPORTER"], *(g["TEAM_ROLES"] or {}).values()])


def _resolve_default_kind(role: str, base_kind: str, avail: list, coder_kind: str = "") -> tuple:
    """Resolve a role's default harness against installed CLIs. Returns (kind, fell_back)."""
    if base_kind in avail or not avail:
        return base_kind, False
    if role in ("bugs", "science") and coder_kind:
        other = next((k for k in avail if k != coder_kind), None)
        if other:
            return other, True
    return avail[0], True


def resolve_role_spec(role: str, path: str = None) -> dict:
    """Resolve effective (kind, args) for a loop role, automatically falling back to an installed CLI
    when the role is on a built-in default (not explicitly pinned in herdr_loop_config.py) and its
    default CLI isn't installed. Explicit user *_MODEL overrides never silently fall back so preflight
    can report the missing CLI clearly."""
    g = globals()
    key = _ROLE_KEY_BY_ROLE.get(role, "")
    override = str(g.get(key) or "").strip() if key else ""
    explicit = bool(override and key in _EXPLICIT_USER_KEYS)
    raw = _raw_role_config(role)
    raw_kind = str(raw.get("kind") or "").strip().lower()
    raw_args = list(raw.get("args") or [])
    avail = installed_clis(path=path)

    if explicit:
        return {
            "role": role,
            "kind": raw_kind,
            "args": raw_args,
            "configured_kind": raw_kind,
            "override": override,
            "fallback": False,
            "installed": raw_kind in avail,
        }

    coder_kind = ""
    if role in ("bugs", "science"):
        coder_raw = _raw_role_config("coder")
        coder_ov = str(g.get("CODER_MODEL") or "").strip()
        if coder_ov and "CODER_MODEL" in _EXPLICIT_USER_KEYS:
            coder_kind = str(coder_raw.get("kind") or "").strip().lower()
        else:
            coder_kind, _ = _resolve_default_kind("coder", str(coder_raw.get("kind") or "").strip().lower(), avail)

    kind, fell_back = _resolve_default_kind(role, raw_kind, avail, coder_kind=coder_kind)
    args = _borrow_args_for_kind(kind) if fell_back else raw_args
    return {
        "role": role,
        "kind": kind,
        "args": args,
        "configured_kind": raw_kind,
        "override": "" if fell_back else override,
        "fallback": fell_back,
        "installed": kind in avail,
    }


SWARM_MODEL_STRATEGIES = ("diverse_frontier", "same")


def resolve_swarm_explorer_specs(k: int, strategy: str = None, path: str = None, overrides: bool = True) -> list:
    """Resolve (kind, args, model) for `k` swarm explorers.
    - `"diverse_frontier"` (default): Explorer 1 uses resolved `coder`; Explorers 2..K round-robin across
      other installed frontier CLIs reusing each CLI's configured frontier role args (never weak/mini models).
      Automatically falls back to single-model Self-MoA (`coder`) when only 1 CLI is installed.
    - `"same"`: All K explorers use the resolved `coder` model/args (Self-MoA with distinct approach charters).
    `SWARM_EXPLORER_<i>_MODEL`, when set (and `overrides`), picks explorer i's model instead.
    """
    out = _auto_swarm_explorer_specs(k, strategy, path)
    if overrides:
        for i, e in enumerate(out):
            kind, args = _swarm_override(f"SWARM_EXPLORER_{i + 1}_MODEL", e["kind"], e["args"], path)
            if (kind, args) != (e["kind"], e["args"]):
                e.update(kind=kind, args=args, model=agent_model_label(kind, args=args))
    return out


def resolve_swarm_synth_spec(path: str = None) -> dict:
    """(kind, args, model) for the swarm's synthesizer: SWARM_SYNTH_MODEL if set, else the coder's."""
    coder = resolve_role_spec("coder", path=path)
    kind, args = _swarm_override("SWARM_SYNTH_MODEL", coder["kind"], list(coder.get("args") or []), path)
    return {"kind": kind, "args": args, "model": agent_model_label(kind, args=args)}


def _swarm_override(key: str, kind: str, args: list, path: str = None) -> tuple:
    """(kind, args) with the model setting `key` applied, or unchanged when it's empty or names a CLI that isn't
    installed (an explorer that can't start would only drop out of the round)."""
    spec = str(globals().get(key) or "").strip()
    if not spec:
        return kind, list(args)
    g = globals()
    nk, na = _role_flags_for_spec(spec, kind, args, [g["PLANNER"], g["REPORTER"], *(g["TEAM_ROLES"] or {}).values()])
    if not _cli_installed(nk, path=path):
        log.info("%s asks for %s, which isn't installed; using the automatic choice", key, nk)
        return kind, list(args)
    return nk, na


def _auto_swarm_explorer_specs(k: int, strategy: str = None, path: str = None) -> list:
    n = max(1, int(k or 1))
    strat = str(strategy or globals().get("SWARM_EXPLORER_MODELS") or "diverse_frontier").strip().lower()
    if strat not in SWARM_MODEL_STRATEGIES:
        strat = "diverse_frontier"
    coder = resolve_role_spec("coder", path=path)
    coder_entry = {"kind": coder["kind"], "args": list(coder.get("args") or [])}
    pool = [coder_entry]
    if strat == "diverse_frontier":
        avail = installed_clis(path=path)
        seen_kinds = {coder_entry["kind"]}
        # Reuse configured frontier role specs for other installed CLIs so user model/effort overrides apply
        role_by_kind = {}
        for role in ("planner", "bugs", "science", "reporter"):
            spec = resolve_role_spec(role, path=path)
            rk = spec.get("kind") or ""
            if rk and rk in avail and rk not in role_by_kind:
                role_by_kind[rk] = {"kind": rk, "args": list(spec.get("args") or [])}
        for kind in avail:
            if kind in seen_kinds:
                continue
            seen_kinds.add(kind)
            entry = role_by_kind.get(kind) or {"kind": kind, "args": _borrow_args_for_kind(kind)}
            pool.append(entry)
    out = []
    for i in range(n):
        chosen = pool[i % len(pool)]
        out.append({
            "slot": f"s{i + 1}",
            "kind": chosen["kind"],
            "args": list(chosen["args"]),
            "model": agent_model_label(chosen["kind"], args=chosen["args"]),
        })
    return out


def preflight_roles(path: str = None, include_reporter: bool = False) -> dict:
    """Check loop role CLI availability (after default auto-fallback).
    Returns {ok, installed_clis, missing, fallbacks, roles, message, fallback_note}."""
    avail = installed_clis(path=path)
    check_roles = ("planner", "coder", "bugs", "science") + (("reporter",) if include_reporter else ())
    roles, missing, fallbacks = {}, [], []
    for role in check_roles:
        spec = resolve_role_spec(role, path=path)
        roles[role] = spec
        if not spec["installed"]:
            missing.append({
                "role": role,
                "label": _ROLE_LABELS.get(role, role),
                "kind": spec["kind"],
                "cli_label": _CLI_NAMES.get(spec["kind"], spec["kind"]),
                "explicit": bool(spec["override"]),
                "setting": _ROLE_KEY_BY_ROLE.get(role, ""),
            })
        elif spec["fallback"]:
            fallbacks.append({
                "role": role,
                "label": _ROLE_LABELS.get(role, role),
                "from_kind": spec["configured_kind"],
                "from_label": _CLI_NAMES.get(spec["configured_kind"], spec["configured_kind"]),
                "to_kind": spec["kind"],
                "to_label": _CLI_NAMES.get(spec["kind"], spec["kind"]),
            })
    pf = {
        "ok": len(missing) == 0,
        "installed_clis": avail,
        "missing": missing,
        "fallbacks": fallbacks,
        "roles": roles,
    }
    pf["message"] = preflight_message(pf)
    pf["fallback_note"] = preflight_fallback_note(pf)
    return pf


def preflight_message(pf: dict) -> str:
    """Human-readable error when preflight_roles() fails, or '' when ready."""
    if not pf or pf.get("ok"):
        return ""
    if not pf.get("installed_clis"):
        return ("No supported agent CLI (claude, codex, or agy) is installed on PATH. "
                "Install at least one (Claude Code, Codex, or Antigravity), then reopen Sloop.")
    parts = []
    for m in pf.get("missing") or []:
        parts.append(f"{m['label']} is set to {m['cli_label']} ({m['kind']}), which isn't installed on PATH.")
    return " ".join(parts) + " Choose an installed model in Settings or install the missing CLI."


def preflight_fallback_note(pf: dict) -> str:
    """Concise note explaining automatic fallback when 1+ default CLIs aren't installed, else ''."""
    fbs = (pf or {}).get("fallbacks") or []
    if not fbs or not pf.get("ok"):
        return ""
    missing_lbls = []
    for fb in fbs:
        if fb["from_label"] not in missing_lbls:
            missing_lbls.append(fb["from_label"])
    to_lbls = []
    for fb in fbs:
        if fb["to_label"] not in to_lbls:
            to_lbls.append(fb["to_label"])
    m_txt = " and ".join(missing_lbls)
    t_txt = " / ".join(to_lbls)
    verb = "isn't" if len(missing_lbls) == 1 else "aren't"
    return f"{m_txt} {verb} installed — roles on Default automatically use {t_txt}."


from .models import (  # noqa: F401
    EFFORT_LABELS,
    EFFORT_ORDER,
    _CLAUDE_ALIASES,
    _CLAUDE_EFFORTS,
    _CLAUDE_FAMILY_ORDER,
    _CLAUDE_SESS_CACHE,
    _CLI_ONLY_FLAGS,
    _CODEX_DEFAULT_EFFORTS,
    _EFFORT_DISP_RE,
    _EFFORT_SUFFIX_RE,
    _MODEL_CAT_CACHE,
    _MODEL_CAT_LOCK,
    _MODEL_CAT_TTL,
    _MODEL_ID_RE,
    _claude_catalog_models,
    _claude_model_efforts,
    _claude_model_sort_key,
    _claude_session_model,
    _cli_default_model_effort,
    _discover_cli_models,
    _flags_fit,
    _format_claude_model,
    _model_cache_stamp,
    _parse_args_model_effort,
    _sort_efforts,
    _strip_model_and_effort_flags,
    build_model_catalog,
    format_agent_model_label,
    format_model_display_name,
    split_model_spec,
)


def _borrow_flags(kind: str, all_roles: list) -> list:
    """Permission/sandbox flags for `kind`: another role's that fit it, else the safe default."""
    same = [_strip_model_and_effort_flags(r.get("args") or []) for r in all_roles if r.get("kind") == kind]
    return list(next((x for x in same if x and _flags_fit(kind, x)), _DEFAULT_ROLE_ARGS.get(kind, [])))


def _fit_args(kind: str, args: list, all_roles: list) -> list:
    return list(args or []) if _flags_fit(kind, args) else _borrow_flags(kind, all_roles)


def model_catalog(force: bool = False) -> dict:
    """Grouped base-model + ordered thinking-effort catalog across CHAT_MODELS backends (cached per PATH/HOME)."""
    return build_model_catalog(list(globals().get("CHAT_MODELS") or []), force=force)


def model_display_name(spec: str, fallback: str = "") -> str:
    """Human-readable label for a model spec ('agy:gemini-4-neon@xhigh', 'claude:opus@high', 'Codex', etc.)."""
    return format_model_display_name(spec, model_catalog(), fallback=fallback)


def editable_config(path: str = None, *, repo: Path = None) -> dict:
    """Current values of the settings the app's Settings dialog and inline model pickers edit."""
    g = globals()
    cat = model_catalog()
    flat_choices = [{"value": "", "label": "Auto (first installed)", "ok": True}]
    for grp in cat["groups"]:
        for opt in grp["options"]:
            lbl = opt["label"] + ("" if opt["ok"] else " (not installed)")
            flat_choices.append({"value": opt["value"], "label": lbl, "ok": opt["ok"]})
    avail = installed_clis(path=path)
    base_roles = _BASE_ROLE_KINDS or {
        "PLANNER_MODEL": _DEFAULT_SETTINGS["PLANNER"]["kind"],
        "CODER_MODEL": _DEFAULT_SETTINGS["TEAM_ROLES"]["coder"]["kind"],
        "BUGS_MODEL": _DEFAULT_SETTINGS["TEAM_ROLES"]["bugs"]["kind"],
        "SCIENCE_MODEL": _DEFAULT_SETTINGS["TEAM_ROLES"]["science"]["kind"],
        "REPORTER_MODEL": _DEFAULT_SETTINGS["REPORTER"]["kind"],
    }
    coder_base = base_roles.get("CODER_MODEL", "agy")
    coder_eff, _ = _resolve_default_kind("coder", coder_base, avail)
    role_defaults = {}
    for key, role in _ROLE_SETTING_MAP:
        bk = base_roles.get(key, "agy")
        ek, _ = _resolve_default_kind(role, bk, avail, coder_kind=coder_eff)
        role_defaults[key] = _CLI_NAMES.get(ek, ek)
    pf = preflight_roles(path=path, include_reporter=False)
    coder = resolve_role_spec("coder", path=path)
    vals = {k: g[k] for k in EDITABLE_KEYS}
    # If a role is using a built-in default whose CLI isn't installed, show Default (auto-fallback) in Settings
    # so saving unrelated Settings never accidentally pins an uninstalled CLI into herdr_loop_config.py.
    for key, role in _ROLE_SETTING_MAP:
        if key in vals and key not in _EXPLICIT_USER_KEYS and (pf["roles"].get(role) or {}).get("fallback"):
            vals[key] = ""
    providers = {m.get("kind") for m in g["CHAT_MODELS"] or []} & set(avail)
    for key in ("MEMORY_MODEL", "MEMORY_REVIEW_MODEL"):
        if key not in _EXPLICIT_USER_KEYS and vals[key].partition(":")[0] not in providers:
            vals[key] = ""
    from . import guards as _guards
    return {
        "file": str(config_file()),
        "exists": config_file().exists(),
        "values": vals,
        "network": None if repo is None else {
            "repo": str(repo),
            "enabled": {group: network_enabled(repo, group) for group in _NETWORK_KEYS},
        },
        "guards": None if repo is None else _guards.view(repo, isolate_lead=bool(vals.get("ISOLATE_LEAD_TEAM"))),
        "defaults": {k: _DEFAULT_SETTINGS[k] for k in EDITABLE_KEYS},
        "model_groups": cat["groups"],
        "role_defaults": role_defaults,
        # what each swarm picker's Auto stands for now (by SWARM_EXPLORER_MODELS and the loop agents' models)
        "swarm_auto": {
            **{f"SWARM_EXPLORER_{i + 1}_MODEL": e["model"]
               for i, e in enumerate(resolve_swarm_explorer_specs(6, path=path, overrides=False))},
            "SWARM_SYNTH_MODEL": agent_model_label(coder["kind"], args=coder.get("args") or []),
        },
        "preflight": {k: pf[k] for k in ("ok", "installed_clis", "missing", "fallbacks", "message", "fallback_note")},
        "choices": {
            "AUTONOMY_MODE": [
                {"value": "high", "label": "High autonomy — strategic check-ins only (recommended)", "ok": True},
                {"value": "standard", "label": "Standard — check in on ambiguities & moderate forks", "ok": True},
            ],
            "SWARM_EXPLORER_MODELS": [
                {"value": "diverse_frontier", "label": "Diverse frontier models (recommended)", "ok": True},
                {"value": "same", "label": "Same model (Coder on all explorers)", "ok": True},
            ],
            "PLAN_CRITIC_MODEL": [dict(flat_choices[0], label="Auto (other provider)")] + flat_choices[1:],
            "BRIEFING_MODEL": flat_choices,
            "ADVISOR_MODEL": flat_choices,
            "DATAVIZ_MODEL": flat_choices,
            "DATAVIZ_REVIEW_MODEL": [dict(flat_choices[0], label="Auto (other provider)")] + flat_choices[1:],
            "MEMORY_MODEL": flat_choices,
            "MEMORY_REVIEW_MODEL": [dict(flat_choices[0], label="Auto (other provider)")] + flat_choices[1:],
            "PLAIN_MODEL": flat_choices,
            "PLAIN_REVIEW_MODEL": [dict(flat_choices[0], label="Auto (other provider)")] + flat_choices[1:],
            "SLIDES_REVIEW_MODEL": [dict(flat_choices[0], label="Auto (other provider)")] + flat_choices[1:],
        },
    }


def available_chat_models() -> list:
    """Return configured CHAT_MODELS entries with live availability on PATH."""
    g = globals()
    out = []
    for m in g.get("CHAT_MODELS") or []:
        kind = str(m.get("kind", ""))
        name = str(m.get("name") or kind)
        out.append({
            "name": name,
            "kind": kind,
            "args": list(m.get("args") or []),
            "ok": kind in ("claude", "codex", "agy") and bool(shutil.which(kind)),
        })
    return out


def is_model_setting_explicit(key: str) -> bool:
    """True when `key` is explicitly assigned in herdr_loop_config.py (vs. using Sloop's built-in default)."""
    cf = config_file()
    if not cf.exists():
        return False
    try:
        ns: dict = {}
        exec(compile(cf.read_text(), str(cf), "exec"), ns)
        return key in ns
    except Exception:
        return False


def resolve_model_setting(key: str, override: str = "") -> tuple:
    """Resolve a model setting against CHAT_MODELS, supporting '<kind>:<model_id>@<effort>' specs,
    '<harness>@<effort>', and legacy CLI names.
    Reads herdr_loop_config.py live so inline model edits apply immediately even to running processes.
    Built-in defaults automatically fall back to an installed CLI if their default CLI isn't on PATH.
    Returns (model_dict_or_None, configured_spec, effective_label, models_list).
    """
    configured = str(globals().get(key) or "")
    explicit_in_file = False
    cf = config_file()
    if cf.exists():
        try:
            ns: dict = {}
            exec(compile(cf.read_text(), str(cf), "exec"), ns)
            if key in ns:
                configured = str(ns[key] or "")
                explicit_in_file = True
        except Exception:
            pass
    want = str(override or configured or "").strip()
    models = available_chat_models()
    chosen = None
    if want:
        base_spec, eff = split_model_spec(want)
        cat = model_catalog()
        if ":" in base_spec:
            wkind, mid = base_spec.split(":", 1)
            wkind, mid = wkind.strip().lower(), mid.strip()
            base = next((m for m in models if m["kind"] == wkind), None)
            if base is not None and mid and _MODEL_ID_RE.match(mid):
                chosen = dict(base)
                extra = []
                if wkind == "agy":
                    av = cat.get("agy_variants", {}).get(mid)
                    if av:
                        use_eff = eff if eff in av["variants"] else av["default"]
                        cli_mid = av["variants"].get(use_eff) or mid
                        extra = ["--model", cli_mid]
                        eff = use_eff
                    else:
                        extra = ["--model", mid]
                elif wkind == "claude":
                    extra = ["--model", mid] + (["--effort", eff] if eff else [])
                elif wkind == "codex":
                    extra = ["--model", mid] + (["-c", f'model_reasoning_effort="{eff}"'] if eff else [])
                chosen["args"] = _strip_model_and_effort_flags(base.get("args") or []) + extra
                chosen["model_id"] = mid
                chosen["effort"] = eff
                chosen["spec"] = f"{wkind}:{mid}" + (f"@{eff}" if eff else "")
                chosen["cli_name"] = base["name"]
                chosen["name"] = model_display_name(chosen["spec"], fallback=f"{mid} ({base['name']})")
        else:
            for m in models:
                if m["name"] == base_spec or m["kind"] == base_spec:
                    chosen = dict(m)
                    extra = []
                    if eff:
                        if m["kind"] == "claude":
                            extra = ["--effort", eff]
                        elif m["kind"] == "codex":
                            extra = ["-c", f'model_reasoning_effort="{eff}"']
                    chosen["args"] = (_strip_model_and_effort_flags(m.get("args") or []) + extra) if eff else list(m.get("args") or [])
                    chosen["model_id"] = ""
                    chosen["effort"] = eff
                    chosen["spec"] = m["name"] + (f"@{eff}" if eff else "")
                    chosen["cli_name"] = m["name"]
                    chosen["name"] = model_display_name(chosen["spec"], fallback=m["name"])
                    break
    # A built-in provider can be missing from PATH or omitted from a custom CHAT_MODELS.
    if not override and not explicit_in_file and (chosen is None or not chosen.get("ok")):
        chosen = None
        configured = ""
        want = ""
    if chosen is None and not want:
        base = next((m for m in models if m["ok"]), models[0] if models else None)
        if base is not None:
            chosen = dict(base)
            chosen["model_id"] = ""
            chosen["effort"] = ""
            chosen["spec"] = base["name"]
            chosen["cli_name"] = base["name"]
    eff_lbl = chosen["name"] if chosen else (model_display_name(want) if want else "none")
    return chosen, configured, eff_lbl, models


def agent_model_label(kind: str, role: str = "", args: list = None, session_id: str = "") -> str:
    """Human-readable active model (+ effort) label for a loop agent in the Agents tab."""
    kind = str(kind or "").lower()
    if args is None and role:
        rc = resolve_role_spec(role)
        if not rc or not kind or str(rc.get("kind") or "").lower() == kind:
            args = (rc or {}).get("args") or []
        else:
            args = []
    return format_agent_model_label(kind, args or [], session_id=session_id, get_catalog=model_catalog)


def _coerce_setting(key: str, val):
    if key not in EDITABLE_KEYS:
        raise ValueError(f"setting '{key}' can't be edited from the app")
    default = _DEFAULT_SETTINGS[key]
    if isinstance(default, bool):
        if isinstance(val, bool):
            return val
        if isinstance(val, str):
            return val.strip().lower() in ("1", "true", "yes", "on")
        return bool(val)
    if isinstance(default, int):
        n = int(val)
        if key == "BRIEFING_STATUS_MIN":
            if n < 0:
                raise ValueError("Current status interval must be zero or more minutes")
            return n
        bounds = {
            "MAX_TEAMS": (1, 8),
            "SWARM_MAX_EXPLORERS": (2, 6),
            "SWARM_MAX_ROUNDS": (1, 4),
            "CHECKPOINT_EVERY": (1, 50),
            "PLAN_CRITIC_TIMEOUT_SEC": (1, 7200),
            "TRIGGER_SINGLE_REVIEWER_CHANGES": (1, 20),
            "PLANNER_COMPACT_CHECKPOINTS": (0, 100),
            "PLANNER_RESET_CHECKPOINTS": (0, 100),
            "CODER_COMPACT_TURNS": (0, 100),
            "CODER_RESET_TURNS": (0, 100),
            "REVIEWER_RESET_TURNS": (0, 100),
            "TYPING_HOLD_SEC": (5, 600),
            "TURN_NOTIFY_MIN": (5, 720),
            "CLEANUP_BASELINE_MAX_MIN": (0, 480),
            "DISK_WARN_FREE_GB": (0, 2000),
            "DISK_PAUSE_FREE_GB": (0, 500),
            "DISK_SPIKE_GB": (0, 500),
            "LARGE_FILE_WARN_MB": (0, 2000),
        }
        lo, hi = bounds.get(key, (0, 10000))
        if not lo <= n <= hi:
            raise ValueError(f"{key} must be between {lo} and {hi}")
        return n
    if isinstance(default, list):
        if isinstance(val, str):
            items = [x.strip() for x in re.split(r"[,;\n]+", val) if x.strip()]
        elif isinstance(val, list):
            items = [str(x).strip() for x in val if str(x).strip()]
        else:
            raise ValueError(f"{key} must be a list of folder names or glob patterns")
        for it in items:
            if "/" in it or "\\" in it or ".." in it:
                raise ValueError(f"invalid entry '{it}' in {key}: use top-level names or patterns only")
        return items
    if isinstance(default, str):
        s = str(val or "").strip()
        if key == "AUTONOMY_MODE":
            low = s.lower()
            if low not in AUTONOMY_MODES:
                raise ValueError(f"{key} must be one of: {', '.join(AUTONOMY_MODES)}")
            return low
        if key == "SWARM_EXPLORER_MODELS":
            low = s.lower()
            if low not in SWARM_MODEL_STRATEGIES:
                raise ValueError(f"{key} must be one of: {', '.join(SWARM_MODEL_STRATEGIES)}")
            return low
        if key in MODEL_SETTING_KEYS or key in ROLE_MODEL_KEYS or key in SWARM_MODEL_KEYS:
            chat_models = globals().get("CHAT_MODELS") or []
            valid_kinds = {str(m.get("kind") or "") for m in chat_models} & {"claude", "codex", "agy"}
            valid = {""} | {str(m.get("name") or m.get("kind") or "") for m in chat_models} | valid_kinds
            base_s, eff_s = split_model_spec(s)
            if "@" in s and not eff_s:
                raise ValueError(f"unknown thinking effort in '{s}' for {key}")
            if base_s in valid:
                if not base_s and eff_s:
                    raise ValueError(f"invalid model '{s}' for {key}")
                return f"{base_s}@{eff_s}" if eff_s else base_s
            if ":" in base_s:
                k, mid = base_s.split(":", 1)
                k, mid = k.strip().lower(), mid.strip()
                if k in valid_kinds and mid and _MODEL_ID_RE.match(mid):
                    return f"{k}:{mid}@{eff_s}" if eff_s else f"{k}:{mid}"
            raise ValueError(f"unknown model '{s}' for {key}")
        return s
    raise ValueError(f"unsupported setting '{key}'")


def update_user_config(updates: dict, *, repo: Path = None) -> dict:
    """Safely update editable settings in herdr_loop_config.py (preserving existing comments/other lines)."""
    if not isinstance(updates, dict) or not updates:
        raise ValueError("no settings given")
    clean = {k: _coerce_setting(k, v) for k, v in updates.items() if k in EDITABLE_KEYS}
    if "NETWORK_ACCESS" in updates:
        switches = updates["NETWORK_ACCESS"]
        if repo is None or not isinstance(switches, dict) or not switches:
            raise ValueError("Network access needs a selected project and role switches")
        path = str(repo.resolve())
        for group, enabled in switches.items():
            if group not in _NETWORK_KEYS or not isinstance(enabled, bool):
                raise ValueError("Network access needs a known role and a boolean")
            key = _NETWORK_KEYS[group]
            projects = globals()[key]
            if isinstance(projects, dict):
                clean[key] = {**projects, path: enabled}
            elif isinstance(projects, list):
                clean[key] = [p for p in projects if p != path] + ([path] if enabled else [])
            else:
                raise ValueError(f"{key} must be a project map or list")
    if not clean:
        raise ValueError("no editable settings in request")
    cfg = config_file()
    if cfg.exists():
        lines = cfg.read_text().splitlines()
    else:
        ex = BASE_DIR / "herdr_loop_config.example.py"
        lines = ex.read_text().splitlines() if ex.exists() else ["# Sloop settings (herdr_loop_config.py)", ""]
    remaining = dict(clean)
    new_lines = []
    for line in lines:
        replaced = False
        for k in list(remaining):
            if re.match(rf"^\s*{re.escape(k)}\s*=", line):
                new_lines.append(f"{k} = {repr(remaining.pop(k))}")
                replaced = True
                break
        if not replaced:
            new_lines.append(line)
    if remaining:
        if new_lines and new_lines[-1].strip():
            new_lines.append("")
        for k, v in remaining.items():
            new_lines.append(f"{k} = {repr(v)}")
    text = "\n".join(new_lines).rstrip() + "\n"
    compile(text, str(cfg), "exec")
    tmp = cfg.with_suffix(".py.tmp")
    tmp.write_text(text)
    tmp.replace(cfg)
    _load_user_config()
    return editable_config(repo=repo)


_load_user_config()

# ─────────────────────────────── constants ───────────────────────────────
LOOP = ".herdr-loop"
LEAD = "t1"
REVIEW_ROLES = ("bugs", "science")
ROLE_TITLE = {"planner": "PLANNER", "coder": "CODER", "bugs": "BUG REVIEWER", "science": "SCIENCE REVIEWER",
              "reporter": "REPORTER", "explorer": "SWARM EXPLORER", "synthesizer": "SWARM SYNTHESIZER"}
SHARED_FILES = ("PROTOCOL.md", "PROTOCOL-coder.md", "PROTOCOL-reviewer.md", "PROTOCOL-planner.md", "INSTRUCTIONS.md", "NOTEBOOK.md", "NOTES.md", "KICKOFF.md", "PLAN.md")
CHUNK_MS = 120_000
MARKERS = {
    "PLAN_VERDICT": ["APPROVE", "CHALLENGE"],
    "STATUS": ["STEP_DONE", "DIRECTIVE_DONE", "WAITING", "NEEDS_HUMAN"],
    "VERDICT": ["OK", "CHANGES", "OFF_TRACK", "NEEDS_HUMAN"],
    "ASSESSMENT": ["ON_TRACK", "DRIFTING", "STUCK", "NEEDS_HUMAN"],
    "PLAN": ["CONTINUE", "CHECK_IN", "COMPLETE", "NEEDS_HUMAN"],
    "DECK": ["UPDATED", "UNCHANGED"],
    "STORY": ["UPDATED", "UNCHANGED"],
    "EXPLORER": ["CANDIDATE_READY", "ABANDONED", "WAITING", "NEEDS_HUMAN"],
    "SWARM_REVIEW": ["REVIEWED", "NEEDS_HUMAN"],
    "SWARM_DECISION": ["PROMOTE", "SYNTHESIZE", "NEXT_ROUND", "NO_WINNER", "NEEDS_HUMAN"],
}
MARKER_HINTS = {
    "DIRECTIVE_DONE": "your directive's 'Done when' criteria are met; cite the evidence",
    "WAITING": "a long job is running; put a WAIT_FOR line just above this one (and optional WAIT_LOG: <path>)",
    "OK": "no MUST FIX", "CHANGES": "at least one MUST FIX",
    "OFF_TRACK": "drifting from the directive or the objective, or going in circles: calls an early checkpoint",
    "CHECK_IN": "full planning only, report the answer and pause without a follow-up plan",
    "COMPLETE": "the scientific objective is met: ends the loop",
    "NEEDS_HUMAN": "rare — only for hard access/credential blockers, destructive/irreversible actions, or (planner) broad strategic re-scoping after a major line of inquiry closes; otherwise decide and continue",
    "CANDIDATE_READY": "finished exploring your assigned approach and wrote CANDIDATE.md with honest dev metrics",
    "ABANDONED": "approach proved infeasible or a dead end; explain why clearly in CANDIDATE.md",
    "REVIEWED": "finished comparing all swarm candidates side-by-side",
    "PROMOTE": "merge ONE winning slot (e.g. SWARM_DECISION: PROMOTE: s2) into the team branch and converge",
    "SYNTHESIZE": "combine two complementary slots (e.g. SWARM_DECISION: SYNTHESIZE: s1, s2) in 1 convergence round",
    "NEXT_ROUND": "keep elite(s) and spawn orthogonal replacement angles for the next exploration round",
    "NO_WINNER": "no valid candidate cleared the bar; archive lessons and re-plan cleanly",
}
DEFAULT_REMINDER = 'Follow "Writing for the human" in PROTOCOL.md.'
RULE_FILES = {"everyone": "everyone.md", "writing": "writing.md", "planner": "planner.md", "coder": "coder.md",
              "bugs": "bug-reviewer.md", "science": "science-reviewer.md", "claims": "claims.md",
              "milestones": "milestones.md", "goals_milestones": "objective-and-milestones.md", "reporter": "reporter.md",
              "slides_story": "slides-story.md", "slides_review": "slides-review.md", "slides_lint": "slides-lint.md",
              "plain": "plain.md", "setup": "setup.md", "swarm": "swarm.md",
              "cleanup": "cleanup.md"}
ORDER_ACTIONS = ("stop", "pause", "notify", "checkpoint")
ORDER_EVENTS = ("next_checkpoint", "directive_done", "step_done")
EVENT_TEXT = {"next_checkpoint": "at the next checkpoint", "directive_done": "when a team next finishes its directive",
              "step_done": "after the next step", "milestone_done": "when {m} is done"}
RECORD_DIR = "research"  # the project record, in the repository: scientific objective, capabilities, milestones, claims, decisions
OBJECTIVE_FILE, OLD_OBJECTIVE_FILE = "OBJECTIVE.md", "GOALS.md"  # the objective was called "the goals" until Dec 2026
CAPABILITIES_FILE = "CAPABILITIES.md"  # technical capabilities / system pieces: stable Idea + evolvable Approach
MILESTONE_STATUSES = ("planned", "active", "done", "blocked", "dropped")
CAPABILITY_STATUSES = ("planned", "partial", "done", "blocked", "dropped")
CLAIM_STATUSES = ("proposed", "supported", "contested", "refuted", "retracted")
HYPOTHESIS_STATUSES = ("active", "favored", "weakened", "falsified", "inconclusive", "abandoned")
RECORD_KEYS = ("STANDARD_MET", "CLAIM_NEW", "CLAIM_EVIDENCE", "CLAIM_STATUS", "MILESTONE_STATUS", "MILESTONE_NOTE", "MILESTONE_CHECK",
               "FINDING_SET", "FINDING_WHY", "FINDING_CLAIMS", "FINDING_DROP",
               "CAPABILITY_STATUS", "CAPABILITY_APPROACH",
               "HYPOTHESIS_SET", "HYPOTHESIS_STATUS")
RECORD_CAN = {"CLAIM_NEW": ("coder", "science", "planner"), "CLAIM_EVIDENCE": ("coder", "bugs", "science"),
              "MILESTONE_STATUS": ("planner",), "MILESTONE_NOTE": ("planner",),
              "MILESTONE_CHECK": ("planner",), "FINDING_SET": ("planner",), "FINDING_WHY": ("planner",),
              "FINDING_CLAIMS": ("planner",), "FINDING_DROP": ("planner",),
              "STANDARD_MET": ("science",), "CAPABILITY_STATUS": ("planner",), "CAPABILITY_APPROACH": ("planner",),
              "HYPOTHESIS_SET": ("planner",), "HYPOTHESIS_STATUS": ("planner",)}
CHECK_STATES = ("met", "partly", "open", "moot")  # the progress of a milestone's "Done when" criterion
CLAIM_STATUS_CAN = {"supported": ("science",), "refuted": ("science",), "proposed": ("science",),
                    "contested": ("science", "bugs"), "retracted": ("coder", "science", "planner")}
IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg")
FEED_KINDS = {"steps": ("step",), "swarms": ("swarm",), "checkpoints": ("checkpoint", "rollback"),
              "questions": ("question", "answer"),
              "decisions": ("answer", "proposal", "proposal_decided", "human_change", "order_fired")}
HERDR_TESTED_FILE = BASE_DIR / "herdr-tested.json"

log = logging.getLogger("herdr_loop")
