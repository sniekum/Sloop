# Settings for herdr_loop.py and the Sloop app.
# Copy this file to herdr_loop_config.py (next to herdr_loop.py) and edit it. Anything you set here overrides
# the defaults at the top of herdr_loop.py, and herdr_loop_config.py is never part of updates.

# Which command-line agent plays each role. Built-in defaults: Antigravity (Gemini 4 Neon xhigh) plans,
# Codex (GPT-6.3 Astra high) codes, Antigravity (Gemini 4 Neon high) reviews for bugs, and Claude Code
# (Claude Opus xhigh) reviews the science. Any installed agent herdr can start works (with automatic fallback
# if a default CLI isn't installed).
# PLANNER = {"kind": "agy", "args": []}
# TEAM_ROLES = {
#     "coder": {"kind": "codex", "args": []},
#     "bugs": {"kind": "agy", "args": []},
#     "science": {"kind": "claude", "args": []},
# }

# Extra command-line flags for each role's agent (models, permission modes, ...).
# The loop is meant to run unattended, and an agent that stops to ask for approval stalls its team until you
# answer in its terminal. These flags let the agents work without asking, inside each tool's own sandbox or
# permission rules. Check what each one allows in that tool's documentation; delete a line to get prompts back.
AGENT_ARGS = {
    "planner": ["--mode=auto"],                                                # agy
    "coder": ["--sandbox", "workspace-write", "--ask-for-approval", "never"],  # codex
    "bugs": ["--mode=auto"],                                                   # agy
    "science": ["--permission-mode", "auto"],                                  # claude
}

# Per-role model/effort overrides (also editable in Sloop's Settings dialog; empty = use the harness default above,
# built-in defaults shown below):
# PLANNER_MODEL = "agy:gemini-4-neon@xhigh"
# PLAN_CRITIC_ENABLED = True  # challenge the initial plan and selected research checkpoints
# PLAN_CRITIC_MODEL = ""      # Auto prefers another provider
# PLAN_CRITIC_TIMEOUT_SEC = 480
# CODER_MODEL = "codex:gpt-6.3-astra@high"
# BUGS_MODEL = "agy:gemini-4-neon@high"
# SCIENCE_MODEL = "claude:opus@xhigh"
# REPORTER_MODEL = "claude:opus@high"
# SLIDES_REVIEW_MODEL = "agy:gemini-4-neon@high"   # reviews Overview Slides (empty = auto other provider)

# The reporter makes the slides in projects with a project record (research/MILESTONES.md). Without flags of its
# own (AGENT_ARGS "reporter"), it uses those of another agent of the same kind.
# REPORTER = {"kind": "claude", "args": []}
# SLIDES_AFTER_CHECKPOINT = True   # also update the slides after every checkpoint, not only when you ask
# SLIDES_PLAIN_WAIT_SEC = 900       # after a checkpoint, the slides wait at most this long for the plain words
# SLIDES_STORY = True               # keep a story contract (story.md) and storyline (storyline.json) before writing HTML
# SLIDES_COLD_READ = True           # run a deck-only cold read before the accuracy check during slide review

# Models for Sloop's read-only surfaces (built-in defaults fall back automatically
# to an installed CLI if their default CLI isn't installed):
# BRIEFING_AFTER_CHECKPOINT = True
# BRIEFING_STATUS_MIN = 15          # minutes between Current status updates during a run (0 disables the timer)
# ADVISOR_TERMINALS = True         # allow on-demand agent terminal excerpts in Advisor chat across projects
# BRIEFING_MODEL = ""              # Project Brief on Command Center (empty = first installed)
# MEMORY_MODEL = "claude:opus@high"              # Settings → Memory summary writer
# MEMORY_REVIEW_MODEL = "agy:gemini-4-neon@high"  # Settings → Memory summary reviewer
# HISTORY_MODEL = "claude:opus@high" # defaults for import and reanalysis only
# HISTORY_REVIEW_TIMEOUT_SEC = 7200  # per call for Learn from history
# ADVISOR_MODEL = ""               # Research Advisor & objective/milestone drafting (empty = first installed)
# DATAVIZ_MODEL = "claude:opus@high"               # Visualization charts and visual explainers
# DATAVIZ_REVIEW_MODEL = "codex:gpt-6.3-astra@high"  # reviews Visualization figures for clarity & comparability
# PLAIN_AFTER_CHECKPOINT = True     # rewrite the Explorer's changed parts in plain words after each checkpoint
# PLAIN_COLD_READ = True            # run a separate blind cold read (plain text only) before accuracy review
# PLAIN_MODEL = "claude:opus@high"                 # writes Milestones plain words
# PLAIN_REVIEW_MODEL = "codex:gpt-6.3-astra@high"  # reviews Milestones plain words

# The app's chat (ask about a project): which command-line agents its drop-down offers. Each one runs on your own
# subscription, in the project's folder, and can read the project but not change it. "args" can pick a model.
# CHAT_MODELS = [
#     {"name": "Claude Code", "kind": "claude", "args": []},
#     {"name": "Claude Sonnet", "kind": "claude", "args": ["--model", "sonnet"]},
#     {"name": "Codex", "kind": "codex", "args": []},
#     {"name": "Antigravity", "kind": "agy", "args": []},
# ]

MAX_TEAMS = 3            # most workstreams the planner may run in parallel (1 turns parallelism off)
# AUTONOMY_MODE = "high" # "high" (use best judgment; check in only on major strategic turns/re-scoping or hard blockers) or "standard"
CHECKPOINT_EVERY = 5     # steps per team between scheduled checkpoints

# Optional Swarm Exploration (inside a team: K isolated explorer coders + shared comparative Bug & Science reviewers).
# Swarms only launch when you explicitly request one via Direct the Planner or approve a Planner suggestion.
# SWARM_ALLOW_SUGGESTIONS = True               # planner may suggest a swarm via Requests when stuck or at a fork
# SWARM_MAX_EXPLORERS = 3                      # max isolated parallel explorers per swarm round (2-6)
# SWARM_MAX_ROUNDS = 2                         # max exploration rounds before forced convergence (1-4)
# SWARM_EXPLORER_MODELS = "diverse_frontier"   # "diverse_frontier" (installed frontier CLIs) or "same" (CODER_MODEL)
# SWARM_EXPLORER_1_MODEL = "codex:gpt-6.3-astra@xhigh"  # a model for each explorer (1-6), like CODER_MODEL;
# SWARM_EXPLORER_2_MODEL = "claude:opus@xhigh"         # empty = picked by SWARM_EXPLORER_MODELS
# SWARM_SYNTH_MODEL = ""                           # the synthesizer's model (empty = the coder's)
# SWARM_MAX_LOCAL_HEAVY = 1                    # max concurrent heavy local runs (0 = unlimited; remote/Unity stay parallel)

# Early-checkpoint trigger when a single reviewer asks for CHANGES this many steps in a row (even if the other
# reviewer says OK — prevents one reviewer from spinning silently without hitting the dual-reviewer trigger).
# TRIGGER_SINGLE_REVIEWER_CHANGES = 3

# Context-lifecycle policy (also editable in Settings). Instead of wiping every agent at every checkpoint, Sloop
# keeps coders warm across continuing directives, soft-compacts where the harness supports /compact (Claude Code,
# Codex; Antigravity uses native auto-compaction), and hard-resets on workstream switches, thrashing, or turn caps.
# PLANNER_COMPACT_CHECKPOINTS = 8  # soft-compact planner every N checkpoints where supported (0 = off; Antigravity auto-compacts natively)
# PLANNER_RESET_CHECKPOINTS = 16   # after N full checkpoints, reset at a project milestone change or at 2N (0 = off)
# CODER_COMPACT_TURNS = 8          # soft-compact coder after N turns since last compact/reset (0 = off)
# CODER_RESET_TURNS = 18           # after N turns, reset at assignment change or 2N if compaction works (0 = off)
# REVIEWER_RESET_TURNS = 6         # after N turns, reset at assignment change or at 2N (0 = off)
# RESET_AT_CHECKPOINT = False      # set True to restore legacy hard-clear of all team roles at every checkpoint

# Parallel teams use git worktrees under .herdr-loop/teams/tN/ (falling back to clones). Top-level untracked folders
# or globs listed here are symlinked into each team worktree instead of copied.
SHARE_INTO_TEAMS = ["data", "datasets", ".venv*", "venv*", "models"]

# Set True to give team t1 its own worktree too (keeps your main checkout untouched while a run is active; merges
# land in your main checkout at checkpoints). Applies to new runs.
# ISOLATE_LEAD_TEAM = False

# Replan a team locally when it finishes its directive while another team is in a long wait/turn, rather than
# blocking every team for a global checkpoint.
# TEAM_LOCAL_REPLAN = True

# Code cleanups (the Code tab's "Clean up the code…"). Sloop suggests one in Requests when a milestone is done and the
# code grew since the last cleanup, or when the code grew by CLEANUP_GROWTH; never below CLEANUP_MIN_LINES lines.
# A cleanup gets CLEANUP_STEPS steps before the checkpoint that ends it.
# CLEANUP_SUGGEST = True
# CLEANUP_GROWTH = 0.5
# CLEANUP_MIN_LINES = 2000
# CLEANUP_STEPS = {"light": 2, "thorough": 4}
# CLEANUP_BASELINE_MAX_MIN = 20      # target max minutes for pre/post-refactor verification suites (0 = unlimited)

# Opt-in: run step and checkpoint reviewers via stateless headless CLI calls (codex exec / claude -p / agy -p)
# instead of persistent herdr terminal panes.
# HEADLESS_REVIEWERS = False

# Settings → Network access. Coders and planners default to on. Reviewers and swarms default to off.
# Override by absolute project path, e.g. CODER_NETWORK_PROJECTS = {"/Users/me/private": False}.
# A legacy list still restricts access to the listed projects.
# CODER_NETWORK_PROJECTS = {}
# PLANNER_NETWORK_PROJECTS = {}
# REVIEWER_NETWORK_PROJECTS = {}  # bug and science reviewers, including headless reviews
# SWARM_NETWORK_PROJECTS = {}     # explorers and synthesizers

# An agent you type to in the app gets no loop tasks until this many seconds after your last key.
TYPING_HOLD_SEC = 60

# The app's port on 127.0.0.1 (it takes a nearby free port if this one is busy).
APP_PORT = 8765

# The agents' rules (how they write for you, the planner's stance, what reviewers look for) are Markdown files in
# rules/. To keep your own versions somewhere else, point this at a folder with the same file names.
# RULES_DIR = "~/my-sloop-rules"

# The phone remote (`python3 herdr_loop.py phone`) keeps this Reminders list in step with your loops. Keep the
# list unshared: anyone who can tick in it can act on your loops.
# PHONE_LIST = "Sloop"
# Add the last lines of a stuck agent's terminal to its reminder (likely keys and tokens are masked).
# PHONE_SHOW_TERMINAL = False
# While it runs, the phone remote keeps the Mac from sleeping when idle (the display can still sleep).
# PHONE_CAFFEINATE = True

# More settings (early-checkpoint triggers, context resets, background-job waits, notifications, archiving)
# are listed with their defaults in sloop/config.py; any of them can be set here too (or edited in the app's
# Settings dialog on the Mac).
