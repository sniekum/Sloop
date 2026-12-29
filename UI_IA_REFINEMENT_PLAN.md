# UI & Information Architecture Refinement Plan (v3)

Status: Implemented in six increments
Scope: Clear tab/section boundaries (`Research Record`, `Knowledge`, `Agent Skills`), grouped & connected `Experiments`, terminal-style `Direct the Planner`, comparison-first summaries, and evidence links in the existing Project Brief.
Companion plan: `DIRECTIVE_KINDS_PLAN.md` (v3).

---

## Core Principle: Clarity Without Extra Ceremony

Every primary surface in Sloop should answer one distinct question with minimal chrome:

| Surface | Question it answers |
|---|---|
| **Command Center** | What is happening now, and where am I needed? |
| **Research Record** | What have we discovered, and how do we know? |
| **Agent Skills** | What have the agents learned about conducting research? |
| **Direct the Planner** | How can I influence what happens next? |
| **Advisor** | How can I better understand the project? |

---

## Increment 1 — Navigation Renames & `Agent Skills` Simplification

### 1.1 Consistent naming
| Current | New | Scope / Notes |
|---|---|---|
| Tab: `Milestones` (`#tab-explorer`) / `Results` (open-ended) | **`Research Record`** | Use **`Research Record`** consistently across both structured and open-ended projects so navigation and documentation stay uniform. |
| Sidebar item: `Topics` (`data-xsel="topics"`) | **`Knowledge`** | Matches `research/knowledge.jsonl` (cross-study syntheses + cross-milestone findings browser). Stays inside `Research Record` to preserve direct links into Milestones/Claims/Experiments and Snapshot export. |
| Tab: `Memory` (`#tab-memory`) | **`Agent Skills`** | Scoped strictly to procedural agent craft (Skill Bank, History review, and collapsed raw scratchpad audit). |

**Files:** `web/index.html`, `web/shell.js` (`recordTabLabel()`), `web/explorer.js`, `sloop/knowledge.py`, `sloop/record.py`, `herdr_app.py`, `dev/test_ui.py`.

### 1.2 Remove duplicate Hypotheses from `Agent Skills`
- Remove `#mem-hypotheses` from `web/index.html` and `renderMemoryHypotheses()` from `web/shell.js`.
- Hypotheses have **one** full ledger (`Research Record → Hypotheses`), plus the compact active-only summary card on Command Center.
- Retain `working_hypotheses()` in `sloop/record.py` strictly for checkpoint reconciliation (`unmatched` IDs), not as a second UI copy.

### 1.3 Demote `Planner’s notebook` (`NOTEBOOK.md`) & drop its redundant LLM summary
- **`sloop/memory_words.py`:** Remove `"notebook"` from `_sources()` and its prompt section. Keep `"instructions"` (powers **Project instructions** under `Direct the Planner`) and `"lesson/*"` (powers plain-language Skill Bank cards). Eliminates redundant checkpoint LLM calls that duplicated **Project Brief**.
- **`web/index.html`, `web/shell.js`, `web/app.css`:**
  - Switch `#memory-body` from a 2-column layout to a clean **full-width Skill Bank**.
  - Place `NOTEBOOK.md` in a **collapsed audit drawer** at the bottom (`<details id="mem-nb-panel">`, summary: `Planner’s internal scratchpad (NOTEBOOK.md)` + `Updated …`), with a concise 1-line note pointing to **Project Brief** for the human overview and **Research Record → Hypotheses** for active beliefs. Keep `Earlier project rules (NOTES.md)` collapsible when present.

---

## Increment 3 — Grouped, Connected, Evidence-Aware `Experiments` (Zero-Cost Deterministic UI)

*(Implemented after Increment 2 (`DIRECTIVE_KINDS_PLAN.md`) so real `directive_kind` badges and filters are available immediately.)*

### 3.1 Why grouping must come first
Real projects accumulate thousands of rows (e.g., `circuit_hyp` has 2,098 registered experiments, up to 36 in a single step, 1,534 with >5 metrics, and 0 declaring a `primary_metric`). Turning 2,098 compact rows into 2,098 tall narrative cards would degrade browsability and waste summary tokens.

### 3.2 Grouping & pagination model
In `sloop/record.py` (`experiments_view()` + helper `experiment_groups_view()` or client-side grouping over enriched rows):
1. **Grouping rule:**
   - Rows sharing a non-empty `comparison_group` within the same run and matching mode, milestone, dataset, split, target and budget group together as a **Comparison group**.
   - Remaining rows from the same `(run, team, positive step)` with `>= 2` runs group together as a **Step batch** (e.g., a 36-run sweep from step 555).
   - Genuine standalone 1-run steps render **directly as a single experiment card** (no redundant 1-item wrapper).
2. **Stable group identity (`group_key`):** deterministic key (a digest of the complete comparison basis or `step:<run>:<team>:<step>` or `exp:<id>` for singletons) used both for UI expand/collapse state and for Increment 5's comparison-first plain summaries.
3. **Pagination / windowing:** render the newest **30 groups** by default with a **`Show older (N more)`** button (and search/filters operate over the full list before slicing) so 2,098 rows remain instant in the browser.

### 3.3 Strict separation of Evidence vs. Interpretation
An experiment can be cited by a hypothesis or reinterpreted by a claim months after it ran. Each group/experiment card preserves three distinct layers using `ResultLinks` provenance:

1. **At launch (what was tested):**
   - Context pills: **`M11 · <Milestone Title>`** (milestone title from `MILESTONES.md`), **`directive_kind`** (`Scout` / `Test` / `Build`, when known), **`mode`** (`Development` / `Confirmation`), plus `Best feasible` / `Baseline` / `Correction` / `Superseded` badges.
   - Declared at execution: `declared_hypotheses` (with inline hypothesis statement when present), informal `hypothesis` / `expected`, `comparison_group`, `preregistered`.
2. **Observed (what the run produced):**
   - For a **multi-run group card (collapsed by default):** plain comparison summary (when cached in Increment 5) or concise deterministic summary + counts strip (`36 runs · 2 controls · 3 linked claims`) + **`View experiments (36) ▾`** lazy expansion into individual run cards or compact sub-table.
   - For an **individual run card:** top scalar metrics rendered as clean `label: value` chips (**never auto-converting `[0, 1]` floats to percentages** — scientific metrics like slopes, cosines, p-values, and ratios must keep raw clean decimals without invented `%` units), concise `notes`, and a collapsed **`Technical details & raw metrics`** drawer containing full metrics JSON/table, verbatim `command`, `seed`, `commit` preview, `config`, and `artifacts`/thumbnails (`Code` and `Visualize` remain 1-click accessible).
3. **Later informed (subsequent scientific reasoning):**
   - **Linked claims:** status pill + plain claim gist (from `XP.plain`) and `shows` sentence (clickable to open the claim).
   - **Hypothesis citations (`planner_citations`):** which hypotheses cited this run and at which checkpoint, rendering the hypothesis's **live current status** dynamically alongside its statement (clearly labeled `"Cited by H7b at c182"` vs. `"Tested H7b"`).

### 3.4 Filters & Table View
- **Default view:** **`All`**, grouped by comparison/step.
- **Quick filter chips:** `All`, `Key evidence` (cited by a live claim or hypothesis transition, or `preregistered` / `best_feasible` / `is_baseline`, excluding retracted/superseded), `Pre-registered`, `Supporting / unlinked`.
- **Dropdown filters:** `Milestone`, `Hypothesis`, `Directive kind` (`Scout` / `Test` / `Build`), `Mode`, `Team`, plus full-text search across plain summaries, hypothesis statements, claims, and raw fields.
- **Table view & 2-run side-by-side comparison drawer:** retained intact; works both across Table rows and across expanded group runs.

---

## Increment 4 — Terminal-Style `Direct the Planner` & Reliable Persistence

### 4.1 Backend persistence & identity fixes
1. **Lift the 4,000-character truncation (`sloop/loop_control.py:217-220`, `sloop/loop.py:234`):**
   - Raise the storage cap for `.herdr-loop/steering.jsonl` prompts and replies from `4000` to `65536` characters so real planner replies aren't clipped.
   - Keep `state.json` `convo` lean (still bounded in-memory tail), while **`GET /api/steering?repo=...`** serves the authoritative persistent transcript from `.herdr-loop/steering.jsonl`.
   - For previously truncated historical rows (`len == 4000`), if `.herdr-loop/inbox/<mid>.reply.md` (or `.task.md`) is still on disk, hydrate the full text on read cleanly.
2. **Stable message identity (`(run_id, msg_id)`):**
   - Include `run_id` and `msg_id` (`m0042`) on every exchange in `steering.jsonl` AND on live `state.convo` items (and tag optimistic client messages with a client nonce reconciled against the returned `msg_id` from `runCmd("steer", ...)`).
   - Eliminates duplicate transcript items during polling ticks and across loop restarts.
3. **Accurate status & dispositions:**
   - **Paused runs CAN still steer** (matches `web/shell.js:127`). Only stopped runs (no live loop) disallow steering (`#steer-wrap` stays hidden when `!ST.running`).
   - Show the **actual disposition** of actions from `done[]` faithfully (applied, queued, deferred, or rejected — never claiming every action runs immediately).
   - Include compact `planner_status: {busy, activity, msg_seq, paused}` in `/api/state` plus a transcript revision updated on completion. Sequence alone tracks submission. Recover only run-matched, prefix-verified legacy content. Extract just the quoted human message from task files.

### 4.2 Minimal-chrome terminal/chat transcript UI
- **Keep the existing collapsible `Direct the Planner` panel** and keep scheduling controls exclusively in the header **Schedule** menu. Avoid adding a permanent multi-line rules strip, extra status pills, or extra height toggles.
- **Single contextual status line** (shown only when relevant):
  - When planner is busy: *"Planner is finishing checkpoint c191. Your message will be delivered afterward."*
  - When paused: *"Run is paused — you can still steer the planner before resuming."*
  - When idle and running: subtle one-line placeholder/hint only; no extra chrome.
- **Single scrollable transcript pane (`#convo`):**
  - Bounded scroll container (`max-height: 360px`, `overflow-y: auto`), **starting scrolled to the bottom** on load and project switch.
  - Smart stick-to-bottom auto-scroll on new messages; if scrolled up, preserves scroll position and shows a compact **`↓ Latest`** button.
  - Full **unclamped** alternating `You` and `Planner` turns (no `<details>` hiding earlier exchanges, no 4-line reply clamping, no `×` dismiss receipt).
  - Compact **checkpoint divider lines** (`── Checkpoint c191 · 15:03 ──`) interspersed chronologically from checkpoint timestamps.
  - Actual `done[]` action disposition chips rendered neatly under planner replies.
  - For projects with >100 steering exchanges, a **`Load earlier messages`** button sits at the top of scrollback.
- **Optimistic send + terminal input ergonomics:**
  - Submitting appends an optimistic `You` row + inline thinking/queued status row at the bottom immediately, reconciled cleanly via `(run_id, msg_id)` once delivered (or restored to `#msg` on error).
  - **`Enter`** sends; **`Shift+Enter`** inserts newline (auto-growing up to 5 lines); **`Cmd/Ctrl+Enter`** also sends; **`↑` / `↓`** when `#msg` is empty cycles through previously sent prompts.
  - Compact muted keybind hint: `Enter to send · Shift+Enter newline · ↑ previous`.
- **Keep `Project instructions` drawer** directly below the composer and preserve `waiting_checkin` handoff banners above the transcript.

---

## Increment 5 — Incremental Comparison-First Experiment Summaries

### 5.1 Fix the cache-pruning trap in `sloop/plain.py:672-675`
Today, `generate_plain()` prunes every cached item whose key isn't in `plain_sources()`, and `plain_view()` only exposes keys returned by `plain_sources()`. Simply capping `plain_sources()` would **delete and hide** older cached experiment summaries on the next refresh.

**Fix by explicitly separating three sets in `sloop/plain.py`:**
1. **`all_sources(rv)` (retention & display set):** all milestones, findings, claims, and all current experiment comparison groups (`expgrp:<key>`) + any individually summarized experiments (`exp:<id>`) that still exist in `.herdr-loop/results.jsonl`. `generate_plain()` prunes **only** keys no longer in `all_sources`, and `plain_view()` returns **every** valid cached item in `all_sources`.
2. **`stale_sources` (needs-update set):** items whose immutable source hash changed or has no cached entry.
3. **`auto_eligible` (auto-generation budget):** for automatic post-checkpoint refreshes (`PLAIN_AFTER_CHECKPOINT`) and default `refresh`, generate all stale milestones/findings/claims plus **up to 20 changed comparison groups per checkpoint**, reserving up to ten spots for key evidence and filling the rest with the newest groups. Use a fixed window so repeated refreshes never silently backfill years of history.

### 5.2 Comparison-first summaries + stable hashing
- **Summary unit:** summarize each **comparison group** (`expgrp:<key>`, including singleton experiments) with:
  ```json
  {
    "question": "Short readable question or title (<= 14 words)",
    "takeaway": "Plain-language summary of what happened and key limits (<= 35 words)"
  }
  ```
- **Immutable source hash (no churn on belief updates):** hash only execution-time facts (IDs and group membership, correction/withdrawal state, `directive_kind`, `mode`, at-launch `hypothesis`/`expected`, aggregated/key metrics, and `notes`). **Exclude mutable hypothesis statuses** (active/favored/falsified) from the hash; render live belief status dynamically beside the cached summary.
- **On-demand backfill & individual run summaries:**
  - Show a compact plain-language bar on the Experiments view displaying how many comparison groups are summarized, with **`Summarize recent & key comparisons`** (up to 20) and a bounded **`Summarize next 20 older comparisons (N remaining)`** button so historical backfill is always controlled and cancellable.
  - Inside an expanded multi-run group, optionally allow a 1-click **`Summarize individual runs`** button if needed, cached under `exp:<id>` without ever being pruned by later auto-refreshes.
- **Snapshot compatibility:** cached `expgrp:*` and `exp:*` summaries automatically export in read-only Snapshots.

---

## Increment 6 — Evidence in the existing Project Brief

Keep the Record predictable and the Feed chronological. Keep live Current Status and Running now independent of checkpoint prose. No new panel, model, ranker or extra model pass.

- Supply the independent writer a bounded, varied set of exact references. Include substantive belief changes, claims, comparison summaries, reviewer objections, current Knowledge, capabilities and pending decisions. Deduplicate by question. Include older contrary evidence and flag corrections and withdrawals as events. Never use invalidated results as current support. Step batches can contain unrelated tests. Describe their findings separately and compare only compatible arms.
- Big Picture, Recent Discoveries & Changes, Sticking Points & Tensions and Next Steps & Decisions use up to three material points each. No filler. Examine counterevidence and surface it whenever material. Show a comparison table only for genuine alternatives to one decision. Explain what would change course and leave actual user requests in Requests. Preserve Advisor and planner access.
- Validate links to the exact record item, revision, experiment or comparison and Knowledge entry. Support hidden, filtered, paginated and snapshot destinations. Refresh stale evidence without turning ordinary status polls into summary generation.
- Capture a project visit boundary before polling. Count updates deterministically and link to the Feed. Use checkpoint-relative language in cached prose. Opening the tab never generates a brief just for a visit.

## Overall 6-Increment Rollout & Verification

Each increment lands as its own clean, independently verified commit:

| # | Increment | Key verification |
|---|---|---|
| 1 | Navigation renames (`Research Record`, `Knowledge`, `Agent Skills`), remove duplicate Hypotheses, demote `NOTEBOOK.md`, drop notebook LLM summary | `dev/test_memory.py` (no `"notebook"` in `_sources`), `dev/test_knowledge.py`, `dev/test_ui.py` |
| 2 | Directive kinds (`DIRECTIVE_KINDS_PLAN.md`) | `dev/test_record.py`, `dev/test_evolution.py`, `dev/test_workflow.py`, `dev/test_ui.py` |
| 3 | Grouped, connected, evidence-vs-interpretation `Experiments` UI + deterministic formatting & filters | `dev/test_evolution.py` (grouping + `ResultLinks` enrichment), `dev/test_ui.py` (grouping, raw decimal formatting, pagination, filters) |
| 4 | Terminal-style `Direct the Planner` + untruncated `steering.jsonl` + `(run_id, msg_id)` deduplication | Unit test for `GET /api/steering` + `inbox/` hydration + 65,536-character persistence; `dev/test_ui.py` (scroll-to-bottom, checkpoint dividers, `Enter`/`Shift+Enter`/`↑`, paused steering, no duplicates) |
| 5 | Comparison-first incremental plain summaries (`sloop/plain.py` 3-set cache fix) + bounded older-batch backfill | Unit test proving capped auto-refresh retains older cached `expgrp:*` items & ignores hypothesis status flips; `dev/test_ui.py` |
| 6 | Adaptive Project Brief in the existing layout | Grounding diversity, invalidations, validated deep links, per-project visits and snapshot navigation |
