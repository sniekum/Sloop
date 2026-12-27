# Sloop Roadmap: Closing the HExA Loop & Sharpening User Insight

**Implementation plan · v2 · post-Phase-1 bug-fix pass (baseline `98e3710`+)**

Sloop already has the core building blocks for HExA-style scientific agents (multi-level Skill Bank with verified Git helpers, Two-Speed exploration vs. confirmation, blind mechanism-partitioned Swarms, and Quick Start + hypothesis-driven research) and deep human provenance (Findings/Claims/Experiments, DataViz, File Explorer, Glossary, Advisor, Overview Slides, Snapshots).

**Guiding principle:** Distinguish what Sloop can **mechanically observe** from what requires **scientific judgment**. A reviewer verdict, a swarm victory, a Git commit timestamp, and a higher numeric metric are all useful observations—none alone proves that a skill helped, a method replicated, a prediction was prospective, or an experiment beat a rival under comparable conditions.

---

## Sequencing

| Priority | Workstream | Primary payoff |
|---|---|---|
| **1** | Confirmation provenance & replication badges *(swarm promotion correctness landed in Phase 1)* | Stop false `pre-registered` / `replicated` badges and enforce prospective confirmation |
| **2** | Role-specific protocols, rule contradiction cleanup & mid-directive skill re-injection | Immediate ~65–75% protocol token reduction for coders/reviewers; coherent autonomy rules |
| **3** | Experiment comparison table, Direct the Planner history & human vs. agent search separation | Highest-value user insight win without LLM cost or privacy leaks |
| **4** | Durable hypothesis ledger (`research/hypotheses.jsonl`) & live Hypotheses panel | Preserve competing explanations, transition rationales, and dead ends across resets |
| **5** | Unconfounded skill application & outcome tracking | Close the HExA feedback loop without penalizing warnings on hard problems |
| **6** | Swarm learning & opt-in early hypothesis branching | Learn from K-way comparisons and `NO_WINNER` failures without conflating dev wins with review |
| **7** | Accurate phase-interval telemetry & measured exploration review efficiency | Honest wall-time vs. agent-time accounting; measure headless exploration before changing defaults |
| **8** | Opt-in Global Skill Library & Settings / summary-pipeline cleanup | Cross-project skill transfer once local feedback works; cleaner Settings without losing model overrides |

---

## Priority 1 — Confirmation Provenance & Replication Integrity

*(Note: The two swarm promotion correctness fixes—blocking explicit `PROMOTE`/`SYNTHESIZE` of `DISQUALIFIED` slots and raising `RuntimeError` instead of returning stale `HEAD` in `_promote_branch()`—have already been applied and tested in Phase 1.)*

**Problem:** Today a confirmation row can earn `pre-registered` with a nonexistent `registration` path ([`sloop/record.py`](sloop/record.py#L651)), and `replicated` fires for any 2 distinct result IDs—including an experiment plus its own `corrects_id` correction ([`sloop/record.py`](sloop/record.py#L675)). Checking only that a Git file exists at the experiment commit still doesn't prove registration preceded observation if both were committed together.

**Plan:**
1. **Launch-time prospective registration capture ([`sloop/loop.py`](sloop/loop.py), [`sloop/loop_record.py`](sloop/loop_record.py#L51)):**
   - For `"mode": "confirmation"` directives, capture the registration file path/ID and content hash **before** observation acquisition—at background job launch (`STATUS: WAITING`, preserved in `wait` state across recovery) or on an earlier committed/timestamped step in the same confirmation directive. Maintain compatibility with non-Git projects (file hash + pre-launch capture) and legacy registration IDs.
   - Enforce this check in **both** [`_confirmed()`](sloop/loop_record.py#L51) (milestone closure eligibility) and [`claim_badges()`](sloop/record.py#L651) (`pre-registered` badge).
   - *Synchronous single-turn scope:* For a short synchronous confirmation step without a prior registration step or `WAITING` launch, Sloop cannot mechanically observe intra-turn ordering; require either an explicit prior registration step for `[confirmation]` milestone gates or flag the badge as awaiting Science Reviewer timing audit rather than claiming mechanical pre-registration.
2. **Honest `replicated` badge ([`sloop/record.py`](sloop/record.py#L675)):**
   - Exclude rows linked via `corrects_id` / `superseded_by` (same underlying run repaired) and retracted rows when counting distinct replications; require ≥2 independent non-superseded result IDs (different seeds, splits, or steps) before awarding `replicated`.

---

## Priority 2 — Role-Specific Protocols, Rule Cleanup & Skill Re-Injection

**Problem:** Measured `PROTOCOL.md` sizes are **49.2 KB** (structured), **38.6 KB** (Quick Start), and **29.4 KB** (legacy record-free)—every fresh coder and `"Quick independent review"` exploration reviewer loads all of it before role rules are re-pasted onto task cards. `AUTONOMY_MODE="standard"` ([`sloop/prompts.py`](sloop/prompts.py#L153)) contradicts hardcoded high-autonomy wording in `rules/everyone.md` and `rules/planner.md`; `NOTES.md` still competes with `NOTEBOOK.md ## Human constraints`; and [`skills._selected()`](sloop/skills.py#L681) pins advice to the first step number (`selection.get("step", n) != n`), so advice vanishes after mid-directive `CODER_RESET_TURNS`.

**Plan:**
1. **Role-specific reading protocols ([`sloop/prompts.py`](sloop/prompts.py), [`sloop/cards.py`](sloop/cards.py)):**
   - Keep full `PROTOCOL.md` generated from the same sources as the canonical reference (preserving all existing error-recovery and record-correction pointers), and generate concise `PROTOCOL-coder.md`, `PROTOCOL-reviewer.md`, and `PROTOCOL-planner.md` so each fresh agent reads only the rules for its role. Measure actual byte/token savings per role.
   - Deduplicate `planner_card()` so mode, autonomy, human-constraint, and exploration guidance each appear once instead of 2–3×.
2. **Resolve rule contradictions:**
   - Gate high-autonomy blocks in `rules/everyone.md` and `rules/planner.md` with `<!-- high-autonomy -->...<!-- /high-autonomy -->` inside `load_rules()` so `AUTONOMY_MODE="standard"` is coherent.
   - Retire `NOTES.md` as an active write target in `prompts.py` and `rules/everyone.md` (retaining read-only compatibility for legacy projects).
3. **Mid-directive skill re-injection ([`sloop/skills.py`](sloop/skills.py#L681), [`sloop/cards.py`](sloop/cards.py#L406)):**
   - Update `_selected()` to track `offered_steps` (list) rather than pinning a single `step` integer, permitting re-injection when a coder starts a fresh context (`fresh=True`) mid-directive while still preventing re-injection of revoked/suspended entries on resume (`check_resume()`).
4. **Defaults ([`sloop/config.py`](sloop/config.py)):**
   - Enable `WAKE_ON_WAIT_OBJECTION = True` and `DEFER_ROUTINE_CHECKPOINT = True` (both tested and guarded).
   - Keep `HEADLESS_EXPLORATION_REVIEWS` **opt-in** initially (see Priority 7) until context-rebuild overhead is measured.

---

## Priority 3 — Experiment Comparison Table, Planner History & Search Boundaries

**Problem:** [`web/explorer.js`](web/explorer.js#L237) renders experiments as flat cards with raw JSON `metrics` blobs and no comparison tools; [`web/overview.js`](web/overview.js#L931) shows only the single latest Direct the Planner exchange with no history drawer; and `Cmd-K` Search misses Hypotheses, Notebook, Steering, and Skill Bank.

**Plan:**
1. **Experiment Comparison Table & 2-Run Diff ([`web/explorer.js`](web/explorer.js#L237), [`sloop/record.py`](sloop/record.py)):**
   - Add a toggleable **Table / Cards** view with sortable numeric `metrics` columns, filters by **Mode** (`exploration`/`confirmation`), **Milestone**, **Team**, and free-text search, plus **`Correction`** and **`Superseded by <id>`** badges (sharing supersession resolution moved from `sloop/viz.py` into `sloop/record.py`).
   - Add checkbox selection on any 2 runs → inline **Compare 2 runs** drawer (metric deltas, command/config diff, git commit diff) with zero LLM calls.
   - **No blind `Best` badge:** Allow universal sorting/comparison, but reserve automatic **`Best feasible`** ranking strictly for experiments that share an explicit comparison basis (common `comparison_group` / protocol, declared primary metric + direction, baseline, and feasibility constraints—excluding superseded/retracted runs).
2. **Direct the Planner history without snapshot leaks ([`web/overview.js`](web/overview.js#L918), [`sloop/loop_control.py`](sloop/loop_control.py)):**
   - Keep the clean single-receipt default in `#convo` and add a collapsible **`Earlier exchanges (N)`** drawer reading the existing 40-item `s.convo` array.
   - Persist complete human steering exchanges and action receipts in a **private append-only `.herdr-loop/steering.jsonl`** (never written to `feed.jsonl` and never exported by `sloop/app_snapshot.py`, keeping private conversations out of shareable HTML snapshots).
3. **Separate human `Cmd-K` search from agent recall ([`sloop/record.py`](sloop/record.py#L1024), [`herdr_app.py`](herdr_app.py)):**
   - Keep `search_project(..., include_private=False)` strictly excluding private skills, steering, and notebook content (preserving existing reviewer/blind-swarm isolation and `dev/test_memory.py` guarantees).
   - Enable `include_private=True` **only** for the interactive human UI `Cmd-K` endpoint so humans can search Hypotheses, Skill Bank, Notebook/Constraints, and Steering in one place, while any future agent `herdr_loop.py recall` CLI remains strictly `include_private=False`.

---

## Priority 4 — Durable Hypothesis Ledger & Live Hypotheses Panel

**Problem:** `## Working hypotheses` inside `NOTEBOOK.md` survives resets, but hypotheses disappear during notebook condensation and lack durable, searchable many-to-many links to experiments, claims, and swarms.

**Plan:**
1. **Authoritative `research/hypotheses.jsonl` ([`sloop/record.py`](sloop/record.py), [`sloop/loop_record.py`](sloop/loop_record.py)):**
   - Record fields: `id` (`H1`, `H2`, …), `statement`, `scope`, `status` (`active` | `favored` | `weakened` | `falsified` | `inconclusive` | `abandoned`), `next_test`, and append-only `transitions` recording `{t, checkpoint, status, prediction, observation, interpretation, evidence_ids}`—preserving **why** beliefs changed and distinguishing scientific falsification from inconclusive runs or practical/budget abandonment.
   - Planner updates via two lightweight `## Record` lines (`HYPOTHESIS_SET`, `HYPOTHESIS_STATUS`), keeping `NOTEBOOK.md` as a short working summary.
   - Support **many-to-many** links: optional `"hypothesis_ids": ["H1", "H2"]` on `results.jsonl` rows and `### Swarm` approaches (so one discriminating experiment links to every hypothesis it separated).
2. **Selective context injection (no prompt bloat):**
   - Inject only the small active/favored set plus relevant recently ruled-out alternatives (matching active workstreams/milestones) into `planner_card()`, never dumping every historical hypothesis unconditionally.
3. **Live Hypotheses & Dead Ends UI ([`web/explorer.js`](web/explorer.js), [`web/overview.js`](web/overview.js)):**
   - Surface active/favored hypotheses with status pills, latest transition rationale, clickable experiment links (`E17`), and a collapsible **Falsified / Inconclusive / Abandoned** drawer in **Results / Milestones** (and a compact summary card on Command Center).

---

## Priority 5 — Unconfounded Skill Application & Outcome Tracking

**Problem:** `offers/*.json` is logged for the UI, never fed back to the planner during curation, and [`skills._facts()`](sloop/skills.py#L226) omits hypotheses, expectations, notes, and `exploration_progress`. However, mechanically auto-flagging a skill after 2 `CHANGES` verdicts is confounded (warnings get offered preferentially on hard, risky steps).

**Plan:**
1. **Reuse `learning.py` case extraction for live planner feedback ([`sloop/skills.py`](sloop/skills.py#L226), [`sloop/learning.py`](sloop/learning.py#L67)):**
   - Share the `results.jsonl` trial extractor (including `hypothesis`, `expected`, `notes`, `corrects_id`/`superseded_by`) between `learning.py` and `skills._facts()`, and join `offers/*.json` + `exploration_progress` onto each step fact in `planner_lines()`.
2. **Separate mechanical observation from planner judgment (no new coder forms):**
   - Sloop mechanically records **`offered`** (`offers/*.json`).
   - At full checkpoints, the planner may optionally attach a lightweight private `assessments` map in `skills-proposal.json` (keyed by `source` + `skill_id`, status in `applied` | `declined` | `helped` | `challenged` | `inconclusive`, plus a brief 1-line note)—inferred from reviewed reports, objections, and outcomes **without** adding a coder self-report block or leaking skill IDs to reviewers.
   - Never auto-suspend or auto-penalize a skill based purely on raw `CHANGES` counts; surface the private assessment rollup on each Skill Bank card in the Memory tab (`Offered 5× · 3 helped · 1 declined · 1 inconclusive`) so the human and planner judge usefulness on evidence.

---

## Priority 6 — Swarm Learning & Opt-In Early Hypothesis Branching

**Plan:**
1. **Index finalized swarms in History, Skills & Search ([`sloop/history.py`](sloop/history.py), [`sloop/record.py`](sloop/record.py), [`sloop/skills.py`](sloop/skills.py)):**
   - Include finalized `kind == "swarm"` events, comparative review summaries, `NO_WINNER` outcomes, and swarm `results.jsonl` rows in `history.published()`, `learning.py`, and `search_project()`.
   - **Preserve scientific distinctions:** winning a development swarm comparison is **not** equivalent to passing independent scientific review or establishing a reusable strategy. Keep `skills._valid()` requiring completed comparative dual review (or a verified discriminating comparison + independent review) before promoting a swarm win to a `strategy`; `NO_WINNER` / bug-disqualification findings with explicit reviewer objections can validly seed `warning`s.
   - Inject `skills.planner_guidance()` into `swarm_charter_card()` and `swarm_decide_card()` while keeping individual blind explorers strictly isolated.
2. **Opt-in early hypothesis branching (`SWARM_ALLOW_EARLY_BRANCHING = False` default):**
   - Allow projects that opt in to launch bounded 2–3 way swarms to test competing hypotheses early (preserving existing compute limits, `heavy_lock`, and authorization controls) instead of requiring deadlock first.

---

## Priority 7 — Accurate Telemetry & Measured Exploration Efficiency

**Plan:**
1. **Accurate phase-interval telemetry ([`sloop/loop.py`](sloop/loop.py), [`sloop/loop_control.py`](sloop/loop_control.py), [`web/overview.js`](web/overview.js)):**
   - Record clean start/end phase intervals on all steps, both review modes (not only exploration), waits, checkpoints, and background narrative workers going forward.
   - Display a compact Command Center strip clearly distinguishing **elapsed wall time** from **cumulative agent time** (coding / review / checkpoint / background summaries), step counts, and first-pass dual-OK rate—never fabricating percentages from incomplete legacy logs.
2. **Opt-in `HEADLESS_EXPLORATION_REVIEWS` (measure before changing defaults):**
   - Add an opt-in setting running exploration step reviews headless (medium effort) while keeping full-effort interactive reviewers for confirmation and checkpoints; measure wall time, token spend, and repeat-objection rates on a real project before considering changing the default.
3. **Expose `guards.json` in Settings:**
   - Surface `frozen_paths` and `sealed_paths` cleanly in Project Settings and warn prominently when `sealed_paths` is configured with `ISOLATE_LEAD_TEAM = False`.

---

## Priority 8 — Global Skill Library & UI / Pipeline Cleanup

**Plan:**
1. **Opt-in Global Skill Library (deferred until Priority 5 local feedback is proven):**
   - Human-triggered **Promote to Global Library** on vetted `project`-scoped skills, showing an explicit preview of the exact sanitized fields (stripped of repo paths, `sources`, `tool`, and workstream IDs) written to `~/.local/state/herdr-loop/global-skills.json`.
   - New projects receive matching global priors strictly as **unverified drafts** requiring local reviewed evidence before publishing.
2. **Share plain-summary infrastructure without dropping per-role control:**
   - Factor shared retry, lint, caching, and lock utilities between [`sloop/plain.py`](sloop/plain.py) and [`sloop/memory_words.py`](sloop/memory_words.py) while keeping domain-specific prompts and separate Memory model overrides intact.
   - Organize Settings' 15 model pickers visually into 3 clear groups (**Research**, **Review**, **Summaries, Slides & Advisor**) with per-role overrides cleanly accessible (preserving Claude version pinning).
   - Wire or remove the dead `briefing_since` delta fields in `/api/briefing` and centralize `Results` vs. `Milestones` labels (`recordTabLabel()`).

---

## Verification & Acceptance Criteria

Every priority ships with offline regression tests (fake herdr / synthetic repos) before moving on:

| Priority | Required automated tests |
|---|---|
| **1** | Synthetic confirmation run with nonexistent `registration` file and `corrects_id` correction earns **neither** `pre-registered` nor `replicated` and fails `_confirmed()`; pre-launch captured registration passes across `WAITING` + restart + non-Git repo; independent multi-seed runs earn `replicated`. |
| **2** | Generated role-specific protocols match source rules, reduce coder/reviewer bytes substantially, and preserve full `PROTOCOL.md` reference; `AUTONOMY_MODE="standard"` has zero high-autonomy contradictions; mid-directive coder reset re-injects active skills via updated `_selected()` while `check_resume()` still strips suspended skills. |
| **3** | Comparison table sorts/filters and diffs 2 runs cleanly, renders `Correction` / `Superseded` badges, never shows `Best` across incompatible runs, and shows `Best feasible` only when a shared comparison basis + constraints exist; steering history saves to private `steering.jsonl` and is absent from exported HTML snapshots; `search_project(include_private=False)` returns zero private skills/steering while human UI `Cmd-K` finds them. |
| **4** | `hypotheses.jsonl` round-trips many-to-many `hypothesis_ids`, preserves transition rationales across notebook condensation and planner resets, distinguishes `falsified` vs. `inconclusive` vs. `abandoned`, and injects only the bounded active + relevant ruled-out slice into `planner_card()`. |
| **5** | Offered skills on hard steps with `CHANGES` verdicts are **not** mechanically penalized; planner private assessments persist across versions without leaking skill IDs to reviewers or coders; Memory tab renders assessment counts accurately. |
| **6** | Finalized swarm events + `NO_WINNER` outcomes + swarm `results.jsonl` rows appear in `history.published()`, `learning.py`, and `search_project()`; raw dev swarm wins without review cannot auto-publish as strategies; blind explorers remain isolated from `planner_guidance()`. |
| **7** | Phase-interval telemetry separates wall time from overlapping parallel agent time, degrades cleanly on legacy runs with missing fields, and warns when `sealed_paths` is set with `ISOLATE_LEAD_TEAM = False`. |
| **8** | Global Skill Library promotion previews and strips all repo-local paths/sources, seeds new projects strictly as unverified drafts, and shared summary utilities preserve independent Memory model/reviewer settings. |

**Explicit non-goals:** No external vector DB or daemon (stay Python 3.9 stdlib-only); no executable code stored inside `.herdr-loop/skills/` (keep Git-native verified helpers); no new top-level tabs beyond the existing 7; no relaxation of independent Bug & Science review or confirmation custody guarantees.
