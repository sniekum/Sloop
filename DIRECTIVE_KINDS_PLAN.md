# Research Activity Kinds (`scout` / `test` / `build`) Plan (v3)

Status: Implemented alongside the Research Record and Project Brief updates
Scope: Introduce an orthogonal directive-level **`### Kind`** (`scout` / `test` / `build`) alongside **`### Mode`** (`exploration` / `confirmation`), authoritative Sloop-stamped `directive_kind` metadata, and local-replan-friendly build safeguards — without adding coder-turn bureaucracy or invented-hypothesis ceremony.
Companion plan: `UI_IA_REFINEMENT_PLAN.md` (v3, Increment 2 in the shared 6-increment rollout).

---

## 1. Motivation: Upstream Activity Selection (Not Just Post-Hoc Validation)

Sloop's recent validator updates (`sloop/record.py:431-478`, `sloop/cards.py:921-930`) already reject bloated, overlong recipe-style statements (such as `H4c`, `H7b`, and `H2c`) when they are submitted to `research/hypotheses.jsonl`.

The remaining gap is **upstream**: before writing a directive, the planner only has one explicit axis — **`Mode: exploration | confirmation`**, which governs *data hygiene and statistical rigor* (iterating on development data vs. running a frozen pre-registered gate on protected evaluation data). It does **not** explicitly choose *what kind of research activity* a workstream is doing:

- **Scouting** an unfamiliar dataset, model behavior, or failure landscape before clear explanations exist;
- **Testing** a falsifiable prediction or comparing competing mechanisms/methods to reduce uncertainty;
- **Building** or repairing a concrete tool, harness, or capability that unblocks upcoming research.

Naming this choice explicitly at the **directive level** helps the planner write sharper directives, keeps `build` work from masquerading as hypotheses (or triggering false-positive "stalled preparation" warnings on step 1), and lets humans filter and follow the scientific arc end to end — **while keeping coder turns completely flexible** (a coder in a `test` directive can still write a probe script, run multiple trials, and analyze them in a single turn).

---

## 2. The Two-Axis Model (`Mode` × `Kind`)

| | **`scout`** | **`test`** | **`build`** |
|---|---|---|---|
| **`exploration`** | Characterize unfamiliar data, behavior, or failure modes | Test a falsifiable prediction, discriminate between explanations, or run controlled comparisons | Create, repair, or verify a capability/harness that unblocks research |
| **`confirmation`** | ❌ Disallowed | Validate a frozen candidate/claim under pre-registered rules | ❌ Disallowed |

### Crucial Classification Rule: Classify by *Uncertainty Resolved*, Not Domain
Engineering, methodological, and efficiency questions are often **legitimate scientific `test` directives** — do **not** automatically lump optimization, calibration, or method evaluation into `build`.

| Concrete activity | Kind | Why |
|---|---|---|
| Implement a cosine pre-screen module or Docker isolation relay | **`build`** | Resolving an engineering deliverable, not a scientific hypothesis |
| Characterize cosine similarity distributions across tasks and decoys | **`scout`** | Mapping an unfamiliar landscape before committing to a sharp test |
| Test whether clean-activation cosine similarity predicts transferable causal structure | **`test`** | Falsifiable methodological/mechanistic hypothesis |
| Determine whether screening reduces discovery cost at matched interchange fidelity | **`test`** | Falsifiable efficiency comparison with clear decision criterion |

---

## 3. Low-Ceremony Outcome Contracts (No Invented Hypotheses)

To avoid incentivizing fake hypotheses (and to stay fully compatible with **local replanning**, which issues a new directive without applying `HYPOTHESIS_SET` to `research/hypotheses.jsonl`), keep the required outcome for each kind crisp and non-bureaucratic:

| Kind | Required outcome | Guidance on hypotheses |
|---|---|---|
| **`scout`** | An **informative characterization** of the data, behavior, or failure modes. | Do **not** invent an upfront hypothesis. Propose candidate explanations *when warranted* by what was observed. |
| **`test`** | A **falsifiable prediction, comparison, or decision criterion** before observing outcomes. | Link durable ledger hypotheses (`research/hypotheses.jsonl`) *when applicable*. For explanatory investigations, explicitly encourage **competing predictions** (*"Cause A vs. Cause B"*). For straightforward benchmark/threshold comparisons, a clear baseline, threshold, or null prediction suffices. |
| **`build`** | A **verified capability** (concrete `Done when` check) that enables a **named downstream research objective** (`Why`). | Do **not** open a ledger hypothesis for the build deliverable itself — tie progress to **Capabilities** (`CAPABILITY_APPROACH` / `CAPABILITY_STATUS`) and/or **Milestones** (`MILESTONE_CHECK`). *(Still allowed to note an unexpected phenomenon for a future `test` if discovered during building.)* |

---

## 4. Build Safeguards Without Global Synchronization Stalls

A legitimate `build` directive should not get nagged on Step 1 as "preparation without scientific measurement", **and** it must not become an escape hatch for endless plumbing or create cross-team checkpoint stalls.

### 4.1 Science reviewer rubric per kind
- **`scout`:** Keep `PROGRESS: MEASUREMENT | LAUNCH | PREPARATION | BLOCKED`, clarifying that `MEASUREMENT` explicitly covers descriptive characterizations, failure-mode audits, and pilot baselines. Standard `prep_streak` rules apply.
- **`test`:** Keep `PROGRESS: MEASUREMENT | LAUNCH | PREPARATION | BLOCKED` and standard `prep_streak` rules unchanged.
- **`build`:** **Skip the `PROGRESS` marker** on `build` directives (keeps the parser and reviewer prompt minimal). Retain normal `VERDICT: OK | CHANGES | OFF_TRACK`, with the science reviewer checking **minimalism & unblock value**: *"Is this the smallest verified build needed to unblock the stated downstream objective, or is it scope-creeping / gold-plating?"*

### 4.2 Escalation ladder (reusing local replanning & checkpoint deferral)
Do **not** turn step 3 of a `build` into an automatic global synchronization barrier (which would stall parallel teams). Instead, integrate with Sloop's existing local replanning and checkpoint deferral machinery:

| Condition | Response |
|---|---|
| **First `build` directive** | Requires concrete verification check (`Done when`) and named downstream research objective (`Why`). |
| **3 steps inside a `build` directive** | Trigger a planner reassessment of scope — via **local replan** when other teams are busy, or normal checkpoint when idle. |
| **2 consecutive `build` directives** (`build_directive_streak >= 2`) | Inject a prominent warning into the planner's checkpoint/replan card (*"Team t1 has run 2 consecutive build directives without a reviewed scientific measurement — verify this engineering is strictly blocking the next scientific question."*). |
| **Continued building without scientific progress** (`build_directive_streak >= 3` or repeated build reassessments) | Escalate to a **full checkpoint** for broader strategic reassessment. |

**Anti-gaming reset rule:** `build_directive_streak` resets to `0` **only when the team produces an actual reviewed scientific measurement** (a reviewed `PROGRESS: MEASUREMENT` on a non-`build` step with both reviews OK, or reviewed confirmation evidence) — merely relabeling the next directive `scout` or `test` does **not** clear the streak.

---

A launch suspends reassessment during the wait and earns no measurement credit on its own. Count distinct build directives only after reviewed work. Do not count idle assignments, wake-ups or retries twice. A completed checkpoint consumes the escalation without triggering a checkpoint loop. Reset obsolete state on rollback. Keep lightweight exploration review effort separate from progress classification. Preserve ordinary cleanup behavior.

## 5. Authoritative Sloop-Owned `directive_kind` Metadata

Follow Sloop's existing `step_mode` pattern exactly rather than asking coders to self-report `"kind"` or reconstructing from historical feed logs. Use the field name **`directive_kind`** consistently (avoiding collision with `"kind"` in wait records, feed events, and assignment metadata).

### 5.1 Parsing (`sloop/record.py`)
- Add `DIRECTIVE_KINDS = ("scout", "test", "build")`.
- Add `directive_kind(body: str, mode: str = "exploration") -> tuple[str, str]` mirroring `directive_mode(body)` (`sloop/record.py:361-393`):
  - Parses optional `### Kind` heading (`scout` | `test` | `build`, case-insensitive; rejects unknown values or duplicate headings).
  - Enforces `confirmation` + (`scout` | `build`) → `ValueError("confirmation mode requires ### Kind: test")`.
  - **Backward-compatible when omitted:** returns `"test"` if `mode == "confirmation"`, else `""` (unspecified). Keep missing kinds valid in the parser; introduce explicit `### Kind` through planner guidance first before considering strict parser enforcement.
- Add `plan_kind(body: str, mode: str = "exploration") -> str` and `step_directive_kind(t) -> str`.

### 5.2 Propagation & authoritative stamping (`sloop/loop_checkpoints.py`, `sloop/loop.py`, `sloop/cards.py`)
1. **At checkpoint & local replan directive creation:** resolve `dkind, body = directive_kind(body, mode)` alongside `mode, body = directive_mode(body)`, materialize `### Kind\n<dkind>` in `DIRECTIVE.md` when present, store `t["directive_kind"] = dkind` on team state. Count each distinct build directive at its first reviewed step, so an assignment that never ran cannot trigger escalation.
2. **At coder step launch (`sloop/loop.py`):** pin `t["step_directive_kind"] = t.get("directive_kind") or "unknown"` alongside `t["step_mode"]`, and preserve it across background `WAITING` jobs, review wake-ups, and recovery (identical lifecycle to `step_mode` / `wait["mode"]`).
3. **In `collect_results()` (`sloop/loop.py:2237`):** stamp `"directive_kind": t.get("step_directive_kind", "unknown")` and the run identity authoritatively onto each owned new row written to **`.herdr-loop/results.jsonl`** (`cfg.RESULTS_FILE`) — coders don't have to remember to type it, and historical rows cleanly keep `"unknown"` (rendered without a fake badge in the UI).
4. **In `experiments_view()` (`sloop/record.py:1221`):** expose `"directive_kind": str(r.get("directive_kind") or "unknown")` directly from `.herdr-loop/results.jsonl`.
5. **In `sloop/cards.py` & prompts (`rules/planner.md`, `rules/coder.md`, `sloop/prompts.py`):**
   - Add concise `### Kind` format and guidance in `PLAN.md` template and planner checkpoint cards.
   - Show a compact 1-line **Activity kind** banner on the coder card (only for the active kind) and adapt the science reviewer's rubric line when `directive_kind == "build"`.
   - Record `"directive_kind"` on step history/feed entries alongside `"mode"`.

### 5.3 UI surface (composes with `UI_IA_REFINEMENT_PLAN.md`)
- **Command Center → Teams:** display compact pill alongside mode when `directive_kind` is known (e.g. `Scout · dev`, `Test · dev`, `Test · confirm`, `Build · dev`).
- **Research Record → Experiments (Increment 3):** display kind pill on groups/cards and provide a `Directive kind` filter dropdown (`All kinds`, `Test`, `Scout`, `Build`).

---

## 6. Verification Plan (Increment 2)

- **`dev/test_modes.py` and `dev/test_record.py`**
  - `directive_kind()` parses `scout` / `test` / `build`, rejects invalid values and duplicate headings, rejects `confirmation` + `scout`/`build`, and keeps omitted `### Kind` backward-compatible (`"test"` for confirmation, `""` for exploration).
  - `experiments_view()` surfaces `directive_kind` directly from `.herdr-loop/results.jsonl` and preserves `"unknown"` for legacy rows.
- **`dev/test_exploration.py`, `dev/test_modes.py` and `dev/test_workflow.py`**
  - `step_directive_kind` is pinned on launch, survives `WAITING` jobs and review wake-ups, and is stamped by `collect_results()` into `.herdr-loop/results.jsonl`.
  - `build` directives skip `PROGRESS` parsing, trigger local reassessment at 3 build steps (without forcing a global barrier when another team is busy), warn at `build_directive_streak >= 2`, escalate to full checkpoint on continued building, and reset `build_directive_streak` **only** on an actual reviewed scientific measurement (not merely relabeling the next directive).
  - Local replan works cleanly for `test` directives without requiring pre-applied ledger hypothesis IDs.
- **`dev/test_ui.py`:**
  - Command Center Teams card renders `Scout` / `Test` / `Build` badges when present and stays clean for legacy runs without a kind.
