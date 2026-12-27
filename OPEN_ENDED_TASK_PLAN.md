# Open-ended tasks and hypothesis-driven research in Sloop

**Implementation plan · v3 · baseline `c0c0be5`**

A user should be able to open a folder, ask Sloop to improve an algorithm or understand a dataset, and come back to an answer they can act on. The same research workflow should serve that request and a multi-year project with explicit scientific milestones.

**One research workflow, two entry points.** Quick Start creates one open-ended milestone behind the scenes. Structured projects keep their existing milestones. In both, the planner tracks competing explanations, the coder tests them and the team uses surprises to choose its next move. [Start with the research change](#3-how-every-research-team-should-experiment) independently of the new UI. No new research mode, agent role, tab or experiment approval step.

## 1. What the user sees

In a fresh [Command Center](web/overview.js), lead with **What would you like Sloop to work on?** Show a prompt, cadence choice and **Start**. Put branch, references, checkpoint interval, memory and agent prefix under **More options**. Leave Git, data sharing and compute notices visible. Group **Draft with a model**, **Import** and **Open editor** under **Set up a structured research project**. Prioritize resuming an existing run.

Proposed defaults are **One task at a time** for Quick Start and **Keep iterating** for structured projects. Change cadence in **Direct the Planner**. Existing runs retain their settings. Cadence determines when Sloop hands back control. Exploration and confirmation determine the standard of evidence.

For example, a first prompt might be *“Find a faster configuration for this model. Stay under 20 ms per request on this GPU, preserve validation accuracy within one percentage point, and spend at most four GPU-hours.”* Sloop should compare feasible candidates with the baseline, report if none qualifies, and preserve the search history. A follow-up like *“Run a diagnostic to find out why the smaller model missed the target”* starts another assignment under the same goal. A user investigating an unfamiliar dataset can start with a question and no numeric target.

## 2. Keep the goal, assignment and evidence distinct

| Information | Owner and existing home | When it changes |
|---|---|---|
| Enduring goal and constraints | Human, `research/OBJECTIVE.md` and `M1`, with standing instructions under `## Human constraints` in `NOTEBOOK.md` (`NOTES.md` remains readable for older projects) | Explicit user direction |
| Current assignment | Planner, a short `## Current assignment` in `NOTEBOOK.md` | A new request, scope change or handoff |
| Candidate explanations | Planner, `## Working hypotheses` in the same notebook | Reviewed observations change what is plausible |
| Next test and resources | Planner and coder, `PLAN.md` → team `DIRECTIVE.md` | A new directive or authorized local replan |
| Observations and surprises | Coder, `results.jsonl`, trial table and brief step report | Each completed experiment or coherent sweep |
| Supported conclusions and reusable lessons | Existing claim, finding and Skill Bank workflows | Independent review and the existing publication rules |

The assignment names the question, deliverable, constraints and stopping point. Never invent a threshold, budget or permission. Show the best feasible result or key finding with an evidence link near the top of the notebook. Preserve the previous answer and pending jobs’ launch terms when switching tasks.

### One project record

Extend the [record parser](sloop/record.py) and [record lifecycle](sloop/loop_record.py). Quick Start writes the goal to `research/OBJECTIVE.md` and a short entry to `research/MILESTONES.md`.

```markdown
# Goal

## M1: Reduce inference latency within the accuracy limit
- Status: active
- Kind: open-ended
- Objective: Find faster configurations while preserving the required validation accuracy.
```

- Parse `Kind: open-ended` explicitly. Missing or unknown values default to structured. Derive `open_ended` from exactly one marked `M1` with no capabilities except dropped ones. Share that predicate across setup, the running loop, record views, brief, slides and snapshots. No second persisted project-mode flag.
- Keep `CAPABILITIES.md` optional and omit `Done when` for a new open-ended M1. Default a missing workstream milestone to M1 in both full and local plans, including validation, directives, result attribution and skill selection. Require correction of explicitly invalid IDs. Keep cleanup exemptions. Preserve the existing path for runs without a record.
- Omit routine milestone proposals and empty criterion updates in open-ended cards. Preserve independent reviews, meaningful claims, findings, decisions, experiments and mode-specific evidence rules. A better tuning score normally needs only a result row. Finishing an assignment does not require a supported claim or close the project.
- **Edit goal** requires explicit human direction. Apply a goal change through existing record editing, with the prior goal and reason preserved. Update the objective and M1 together, reconcile current assignments and carry forward constraints. With a running loop, account for pending edits while planning and recheck the applied goal before dispatch. A change of tactics belongs in the notebook.

### Safe launch

Pass `quick_task` and the selected cadence from [`/api/start`](herdr_app.py) to the [new-run CLI path](sloop/cli.py). Validate a nonempty prompt and selected references. Check the required roles, including the reporter when automatic slides are enabled, before writing the record. Detect existing objectives, legacy `GOALS.md`, capabilities and partial records. Offer to reuse or finish existing setup instead of replacing files.

Create the requested run branch **before** writing the record. Today `write_record()` commits on the current branch and `wizard()` creates the run branch later. If a requested branch fails, stop Quick Start before writing to the original branch. Handle non-Git folders explicitly. Keep the full request in the existing kickoff context. Put a concise, single-line goal in milestone fields so pasted Markdown cannot create extra milestones or statuses. Explain which text will enter tracked files. Validate the generated record by parsing it back. Surface commit failures and make a failed launch safe to retry without duplicating M1 or overwriting edits.

Seed Direct the Planner with a timestamped kickoff message and the first planner response. Use the existing conversation shape. Never replay the prompt as a second task on restart.

## 3. How every research team should experiment

**What decision could this test change?** Carry the [planner’s question](rules/planner.md#L9) through the experiment and the next decision in Quick Start, structured projects and legacy runs. Preserve the [two-speed workflow](TWO_SPEED_RESEARCH_PLAN.md), mandatory project rules, custody, budgets and authorization limits.

In *Hierarchical Experimentalist Agents* (HExA, §2 pp. 3–4, Appendix C pp. 25–27, §J.3.1 p. 128), the actor adapts experiments to observations. The evolver distills strategies and corrections from successful and failed attempts, and the retriever selects relevant skills for future attempts. The notebook table and review guidance below are Sloop proposals. Their value needs testing here.

### Planner — maintain a small set of live explanations

At initial planning, name plausible explanations or the observation needed to form one. At full checkpoints, reconcile evidence across teams, especially conflicting results. Update `## Working hypotheses` within the existing notebook limit. Aim for three to five live entries when useful. Retire resolved entries into the checkpoint digest with evidence links. No new database, strict parser or required count.

Retain `### Objective` for existing summaries. When testing an explanation, include competing predictions, a comparator and what would change next under an optional `### Hypotheses & test` or equivalent prose. One hypothesis against a null explanation is enough. For example, the latency directive before development experiment E17 could read as follows.

```markdown
### Objective
Can making the model twice as fast bring requests under 20 ms?

### Hypotheses & test
H1 predicts a large fractional drop in total time if model compute is halved.
H2 predicts little change because input preparation dominates.
Time the model and the full request for both versions on the same inputs and GPU.
If model time falls but the target is still out of reach, isolate input preparation next.
```

Local replans can adjust the next test using reviewed evidence. Full checkpoints reconcile the shared notebook. Give swarm explorers the problem, evidence and constraints while leaving room for independent explanations.

### Coder — predict, observe and revise inside the existing turn

1. **Before a meaningful comparison**, state briefly what each plausible outcome would suggest. Reuse the directive’s prediction where it fits. For a new adaptive test, put a short expectation in the existing sweep table, run notes or working step report before observing the result. One expectation can cover a batch. No separate registration, extra commit, approval or per-variant form.
2. **Run the cheapest real test.** Sanity-check the metric and comparator before a broad sweep. Keep the existing one-preparation-step default, batching, failure reporting and long-job `WAITING` behavior. For background jobs, preserve the original expectation with the launch evidence and compare against it when the job returns, even across replans.
3. **Compare expected and observed outcomes.** In `## For the team`, state what happened, what surprised the team if anything, what remains ambiguous and how the next decision changed. Use a short bullet when that suffices. After a missed prediction or plateau, check the measurement or run a targeted diagnostic before more variants of the same idea. That diagnostic can happen immediately in the same turn.
4. **Keep only completed outcomes in the registry.** Explicitly allow the existing optional `hypothesis` and `expected` fields on `"mode": "exploration"` rows. Put measurements in `metrics` and the interpretation in `notes`. One coherent sweep can link a table with all trials and failures. Never invent prior expectations after observing data. A new explanation proposed afterward is a hypothesis for the next test.

Example of a completed row, shown across lines for readability. Store one JSON object per line.

```json
{
  "id": "E17", "mode": "exploration", "team": "t1", "step": 7, "milestone": "M1",
  "commit": "abc1234", "command": "python bench.py --batch 1", "seed": 7,
  "hypothesis": "H1. Model compute dominates latency.",
  "expected": "Halving model time should cut total latency substantially.",
  "metrics": {"baseline_model_ms": 6, "model_ms": 3, "baseline_total_ms": 30, "total_ms": 27},
  "notes": "H1 weakened. The remaining 24 ms outside the model could include input prep or transfer."
}
```

A single team bullet could read *“Model time halved, yet total latency fell just 10%, from 30 to 27 ms. Even eliminating the remaining 3 ms of model work would miss 20 ms. Test preloaded inputs next.”* That finding redirects the work without proving H2.

An exploration row cannot establish when the expectation was formed. Keep [registration badges](sloop/record.py#L597) and confirmation eligibility unchanged. Confirmation still requires advance registration, thresholds, frozen inputs, exposure checks and independent verification. Development evidence cannot become confirmation retroactively.

### Planner — revise the notebook after review

Here is the illustrative update after E17. The next directive can now test H2 directly.

| ID | Working hypothesis and scope | Status | Key evidence | Next distinguishing test |
|---|---|---|---|---|
| H1 | Model computation dominates end-to-end latency at batch size one. | Weakened | E17 halved model time with little change in total latency. | Compare full requests with preloaded inputs. |
| H2 | Input preparation dominates latency for these requests. | Active | E17 leaves substantial time outside the model. | Time preprocessing separately and bypass it on the same inputs. |

Keep local IDs stable. Status can be **active**, **favored**, **weakened** or **falsified** within a stated scope. Favoring an explanation never certifies it. An invalid run, inconclusive contrast or exhausted budget cannot falsify it. If alternatives predict the same outcome, record what could separate them.

### Keep observation and systematic search available

- **Unfamiliar model or dataset.** A first probe may simply map where errors occur. If errors cluster on long inputs, ask whether truncation or label mix explains it. Vary truncation on the same examples and compare errors within labels. Distinguish an observed pattern from a causal explanation.
- **Optimization.** Random, Bayesian and other broad searches are valid. State the baseline, feasible region, search budget, stopping rule and how the results will change the search. A batch can test whether a region contains a better feasible candidate. A plateau can prompt a noise check or a change of region. No causal story per configuration.
- **Repairs and infrastructure.** Fixing a harness, checking access or waiting on a job needs no fabricated hypothesis or measurement. A failed control calls the measurement into question first.

### Science reviewer — catch repeated guessing without adding a gate

Keep parallel independent reviews and [progress classification](sloop/exploration.py). A valid measurement remains a measurement even if the team chose the experiment poorly.

Give the science reviewer a short excerpt from the previous reviewed exploration measurement in the same directive, including across resets. The reviewer judges whether both steps tweaked variants for the same question and compares their rationales. Ignore launches, wake-ups, retries, rolled-back work and unrelated assignments. If context is missing, avoid inferring a pattern.

If neither step explains the search, tests an idea or diagnoses the previous result, flag the missing distinction briefly in **Notes**. Surface that concern in the checkpoint assessment so the planner can redirect the next test. The existing preparation warning still addresses tooling stalls. Use `OFF_TRACK` only for genuine drift requiring immediate replanning. Preserve `CHANGES` for substantive validity issues such as a broken intervention, missing performance comparator, leakage or overclaim. Missing informal predictions, a well-designed negative result and an initial descriptive probe are never blockers. Keep exploration’s three-line Notes limit and omit `SHOULD FIX`. No new counter, verdict, automatic checkpoint or review turn.

### What persists and what people see

- **Working memory.** On restart, compaction or reassignment, the planner reads the current assignment and hypotheses. A fresh team gets the relevant contrast, latest surprise and unresolved prediction through its directive and existing `## Handoff`. Exclude working hypotheses and human constraints from the three-field notebook summary. At a checkpoint, include the important change of mind in `## For the human` in plain language. Keep resolved history in reports and evidence links.
- **Memory tab.** Extract the optional notebook section in the [memory view](sloop/skills.py#L783). Show the planner’s short, plain-language entries under **Working hypotheses** in [Memory](web/shell.js#L585), including when the [plain summary](sloop/memory_words.py) is selected. Preserve IDs, status, evidence and next test. Render safely, retain the original text as a fallback and hide the section when absent. No extra summarizer call or duplicate table in the original view.
- **Experiments.** Show the expectation, observation and interpretation together in [experiment details](web/explorer.js). The [feed](sloop/feed.py#L57) already carries both fields. Replace [`expected || hypothesis`](web/feed.js#L96) with distinct labels when both are present. Call exploration expectations informal. Keep older rows readable.
- **Skill Bank.** A failed approach can reveal a useful diagnostic. Use the existing `LESSON_CANDIDATE` and planner review path for reusable mistakes and methods, with evidence, applicability, exceptions and dependencies where appropriate. Never promote a favored explanation automatically. Respect existing delivery settings and reviewer independence. Keep private advice and skill IDs out of shared directives and reports. The hypothesis loop works with learning disabled.

## 4. Return control at the right time

An assignment can span several directives and checkpoints. Use [full checkpoint planning](sloop/loop_checkpoints.py) to decide when to hand back control. Persist `checkin` (cadence) and `waiting_checkin` (pause reason) across restarts. Wire `--checkin`, `checkin on|off` and the inline toggle through the existing [controller](sloop/loop_control.py). Changing cadence alone never resumes work.

| Full checkpoint decision | Effect |
|---|---|
| `PLAN: CONTINUE` | The assignment still has work, or **Keep iterating** has an authorized next question. Validate the next plan normally. |
| `PLAN: CHECK_IN` | Pause with an answer in **One task at a time**, or under either cadence when the agreed limit is reached or no authorized work remains. No follow-up plan is written or validated. Hold finished teams idle. |
| `PLAN: COMPLETE` | End the project under existing completion checks. For an open-ended M1, require explicit human direction to conclude as well. Stopping a run remains available without certifying success. |

- **Boundaries.** Keep `NEEDS_HUMAN` for genuine questions when allowed. A scheduled checkpoint, `DIRECTIVE_DONE`, a surprise, cleanup or the initial planning pass alone never ends an assignment. Keep limited [local replans](sloop/loop.py) within scope. Escalate to a full checkpoint when a team has no further authorized work and the assignment may be settled. Restrict `CHECK_IN` to full planning, including validation of the shared [markers](sloop/config.py#L1282). In One task at a time, prefer a handoff after directives finish or two full checkpoints. Explain why a narrow remaining check is necessary if continuing. Never silently exceed a limit under either cadence.
- **Pause safely.** Reconcile reviews, pending edits, merges and jobs first. An outstanding result needed for the answer keeps the assignment active. Pausing can suspend polling while external jobs continue. Account for their cost and owner, and report any independently authorized continuing jobs. Preserve manual pauses, hard blockers and stop requests. Never treat an absent follow-up plan as permission to replay the last one.
- **Post once.** In the same saved transition that clears the checkpoint, store the pause and an identifiable, timestamped conversation message keyed by run and checkpoint. Reuse the digest with the answer, evidence, uncertainties and a useful next option if one exists. [Direct the Planner](web/overview.js#L908) must actually render it. Show **Ready for your next task** and update `needs_human`. Keep the active answer visible in full regardless of earlier dismissals. When No-ask is enabled in One task at a time, explain that the handoff still applies and Keep iterating is available. A handoff is a report.
- **Continue deliberately.** A question gets an answer and stays paused. A preference update changes guidance without starting work. An explicit new assignment or go-ahead can resume through the planner’s existing actions. Show what actually happened. A queued message, checkpoint or swarm action alone grants no permission to resume. If intent is ambiguous, stay paused. Offer **Start this task** for a proposed action left paused. **Resume** always replans before dispatch from the new request or prior suggestion. Skip duplicate reviews when nothing has changed. Consume the new request once and avoid checking in again before attempting it. With no authorized plan, show what is missing.
- **Keep answers available.** The handoff cannot depend on slides finishing. Respect [paused reporting workers](sloop/loop_slides.py), show pending or stale generation honestly and keep manual refresh available. Never resume research for a reporting update.

Preserve the existing [milestone closure checks](sloop/loop_record.py#L212), including supported evidence, contested claims, criteria and confirmation requirements. A user can receive a complete answer such as “No configuration met both limits” with M1 still active.

## 5. Fit the interface to the project

For a single open-ended M1, expose the same derived flag through setup, record summaries, [snapshots](sloop/app_snapshot.py) and reporting. Preserve structured layouts and existing routes elsewhere.

- **Results** replaces the Milestones label. Lead with findings and claims, experiments, the goal and any decisions. Hide empty capabilities, the lone milestone filter and “M1 of 1” labels. Keep evidence links, DataViz and existing navigation working.
- **Current Status and [Project Brief](sloop/briefing.py)** show the goal, current focus, latest result and what the team learned. For optimization, compare baseline and best feasible candidate under the same evaluation conditions. Show cost, trade-offs and unmet constraints. For investigation, distinguish observations, live explanations and open questions. Label development evidence throughout.
- **Overview Slides** cover the goal and evaluation, approaches tried, findings and trade-offs, best result and next question. Coordinate [generation](sloop/slides.py), [story planning](sloop/slides_story.py), [task cards](sloop/cards.py), [reporter](rules/reporter.md), [story](rules/slides-story.md) and [review](rules/slides-review.md) guidance. Keep `system`, `implementation` and `status` as section keys for Goal & Setup, Experiments & Findings and Best Result & Next. An empty `pieces` list alone cannot change the narrative. Preserve citations, independent content and rendered review, and incremental updates. Rebuild the outline when the project shape changes.
- **Break into milestones…** opens the existing [record editor](web/record.js) with a draft. Round-trip `Kind` on ordinary edits and include it in record diffs. On confirmed conversion remove the marker, retain M1’s meaning and evidence, and add milestones or capabilities. Preview any explicit remapping. Never silently move old evidence to a different question. Preserve history, working hypotheses, claims, findings and skill references. Cancellation changes nothing.

## 6. Delivery and verification

Ship in independently testable increments. The first works on current projects without Quick Start.

1. **Research loop.** Allow initial observations and systematic search in [exploration guidance](sloop/exploration.py#L8). Align [planner](rules/planner.md), [coder](rules/coder.md), [science reviewer](rules/science-reviewer.md), [protocol](sloop/prompts.py) and [cards](sloop/cards.py). Test full and local directives, fresh contexts, light reviews, conflicting team evidence, delayed results, optional fields, and unchanged registration and eligibility in `dev/test_modes.py`, `test_exploration.py` and `test_workflow.py`. Cover both memory views and learning off in `test_memory.py` and `test_ui.py`.
2. **Record and launch.** Exercise the predicate, field round-trip, graduation, default M1 attribution, partial setup, multiline prompts, wrong branch, failed preflight, retry and resume in `test_record.py`, `test_workflow.py` and `test_ui.py`. Check a normal one-milestone project and a legacy record-free run.
3. **Cadence.** Use fake agents for a multi-checkpoint assignment, an inconclusive handoff, a clarification, a changed task, a duplicate restart, active jobs, cleanup and manual pause. Verify one visible answer, no stale dispatch, no unexpected resume and unchanged completion checks. Cover both cadences with No-ask on and off in `test_workflow.py`, `test_no_ask.py` and `test_ui.py`.
4. **Presentation.** Verify live and exported navigation, evidence links, brief, deck generation, updates, review and graduation in `test_ui.py`, `test_generation.py`, `test_slide_update.py` and `test_visual_review.py`. Run the full suite before release.

**Behavioral acceptance.** Walk through the latency example, an unfamiliar dataset and a structured confirmation task. In a short pilot, look for an unexpected observation that changed the next action, a justified search that continued, and a negative result that narrowed the alternatives. Check that no new agent turns, artificial measurements or per-trial paperwork appeared. Judge the decisions from the reports and evidence. Counting filled-in predictions would reward boilerplate.

**Questions for review.** Would the proposed handoff default fit both interactive discovery and overnight optimization? Can a fresh team recover the competing predictions and choose the next diagnostic from its card alone? Which existing wording should be removed if the new guidance lengthens a routine step?
