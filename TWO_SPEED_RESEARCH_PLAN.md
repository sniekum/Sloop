# Two-speed research in Sloop

**Implementation plan v2 · 24 December 2026 · Baseline `5615598`**

**Decision.** Make exploration the default for every new research assignment. Let a team answer one scientific question through as many cheap, related trials as useful in a step. Reserve pre-registration, protected evaluation and full independent verification for explicit confirmation. Keep both reviewers on every step, including job launches.

**Success looks like this.** A coder tries twenty variants on a familiar development task, finds that nineteen fail, checks the remaining one against a simple rival and reports the whole investigation in one turn. One registry entry points to the sweep, including failures. Reviewers can challenge a broken measurement immediately. Nobody needs to allocate fresh data or write twenty predictions. A later test of generalization starts from a frozen candidate and a separate, untouched evaluation.

## 1. What changes in the work

| Decision | Exploration (default) | Confirmation (explicit) |
|---|---|---|
| Question | Which approach works, where does it break, and what should we try next? | Does this frozen approach meet this previously specified criterion? |
| Data | Reuse authorized development and workbench data openly. No automatic vaults or rationing fresh splits. | Use an authorized, untouched split, task family or fresh model appropriate to the claim. Audit exposure and custody first. |
| Before running | A working hypothesis is useful. Skip formal registration for routine probes. | Persist the candidate version, hypothesis, predicted outcome, thresholds, controls, evaluation population and decision rule before observation. |
| Unit of work | One coherent investigation, including adaptive sweeps and follow-ups. | One registered evaluation, which can include multiple planned trials. Keep unplanned follow-ups separate. |
| Output | A development result, diagnostic or negative finding with scope and limitations. | A reproducible test against the frozen rule, with independent verification before certification. |

Before a broad sweep, sanity-check the measurement, baseline and an applicable positive control on one quick case. Stop when the turn runs long or the cumulative changes become difficult to review.

**Stop a batch** when the question has a useful answer, the route is exhausted, the agreed budget or scope would change, a human instruction requires a pause, or substantial compute requires `WAITING`. One cheap test may suffice. Remove the current two-to-four-trial prescription. Preserve job monitors, checkpoint scheduling, existing compute limits and stop/resume behavior. Apply the two-failure zoom-out to recurrent technical or methodological blockers. Two honestly rejected hypotheses are progress.

**Review the conclusion the coder actually draws.** A single seed, proxy or small sample can steer the next experiment. It cannot establish the target result. Require a real target test for a target claim, including an actual intervention for a causal claim. Put a simple comparator beside each reported performance number. For a sweep, a shared baseline column is sufficient. Report the search breadth, failures and selection of the winner.

| Reviewer | Exploration blockers | Confirmation adds |
|---|---|---|
| Bug | Broken code, invalid measurements, silent failures, accidental held-out access. | Verify frozen code and configuration, reproducibility manifest, data paths, exposure controls and reproducibility of the reported computation. |
| Science | Invalid comparisons, missing relevant baselines, hidden negatives, leakage, a proxy passed off as the target, or claims beyond the tested scope. | Check the time and contents of registration, frozen thresholds, exposure history, controls, uncertainty, deviations, and independent evaluation against the registered decision rule. |

Use `SHOULD FIX` for polish and useful follow-ups. Missing formal pre-registration, ordinary dev reuse, an informative negative or an explicitly inconclusive result alone never justify `CHANGES` in exploration. Keep independent reviews, the existing verdicts, prompt review of compromised running jobs and protections against silently abandoning jobs. At `DIRECTIVE_DONE` check the actual assignment. An exploration directive may finish with a well-supported negative. It must not acquire a new held-out requirement during review.

**Project instructions still govern.** Preserve `NOTES.md` precedence, approved scope, frozen protocols, compute permissions, evaluator isolation and existing project rules. A mode grants no new data access. For example, dropping the researcher's pre-trial note does not remove a discovery algorithm's requirement to predict before seeing an intervention outcome. In `circuit_hyp` the standing two-speed note and repository-specific registration rules need to be read together. Resolve any genuine conflict explicitly before changing that project's practices. This change edits only Sloop.

## 2. How the planner selects a mode

Keep the existing `## Workstream` structure. These excerpts show successive assignments. Include the usual milestone and other required fields in a real plan.

```markdown
## Workstream: routing
### Mode
exploration
### Objective
Does the new selector improve real swap accuracy over the simple baseline on familiar tasks?
### Done when
Explain where the advantage survives and where it fails, or rule it out on this workbench.
```

```markdown
## Workstream: routing
### Mode
confirmation
### Objective
Test the frozen selector from dev-sweep-17 on the untouched transfer tasks.
### Guidance
The gain survived both development controls. Freeze the cited implementation and comparison.
Use the independent evaluator and register the prediction and decision rule before release.
### Done when
Report the registered pass or fail decision, exposure audit and independent verification.
```

- Start new methods, prototypes, debugging and routine diagnostics in exploration. Repeat `confirmation` explicitly on each new directive that needs it. Omission defaults to `exploration` even when the workstream name stays the same. Keeping the existing directive unchanged preserves its mode.
- Promote only when development evidence warrants spending the evaluation resource, or for an already justified formal validation gate. Use existing Objective, Guidance and Done when sections to identify the candidate, claim, supporting development evidence, untouched resource and pass/fail rule. No extra form, agent or routine human approval.
- A valid negative confirmation can finish the evaluation while leaving a success criterion unmet. Return revisions to exploration. Record any exposure, including a partial or failed run. Treat exposed material as development-only for subsequent adaptive work on that claim. A restart, rollback or renamed split cannot restore freshness.
- Swarm proposals, comparisons and synthesis stay exploratory on their common development benchmark. Promotion selects a candidate. Request a separate confirmation directive to test the winner. Keep cleanup and refactor assignments under their existing engineering rules.

## 3. Implementation order

### A. Parse once and preserve the assignment

1. Add `plan_mode(body)` beside [`plan_milestone`](sloop/record.py#L302) and export it through [`herdr_loop.py`](herdr_loop.py). Preserve [`parse_plan`](sloop/util.py#L138) and its three-element tuples. Accept `### Mode` with a value on the next nonblank line or `### Mode: confirmation`, case-insensitively. Missing means exploration. Reject empty, unknown, conflicting or repeated fields. Ignore unrelated headings and quoted examples.
2. Validate both [full plans](sloop/loop_checkpoints.py#L321) and [local replans](sloop/loop.py#L1691), with and without a project record. Use the existing planner correction path. Revalidate after milestone corrections and before applying changes. Never let the current fallback reread and assign an invalid mode. Keep the previous valid assignment on a failed replan, or require a valid initial plan. Snapshot the last plan before the planner writes. On fallback retain active team directives, including local replans newer than the snapshot. A failed local replan falls back to a full checkpoint.
3. Store the resolved mode per team and include one canonical `### Mode` in both copies of each new directive, including locally issued ones. On upgrade read an existing directive when the state field is absent. An unmarked legacy directive defaults to exploration for new work. Preserve any stricter running protocol and the original card for an interrupted step. Never backfill a mode onto old evidence.
4. Pin the step's mode where [`phase_coder`](sloop/loop.py#L1444) assigns the step number. Carry it through review, step publication, wait, objection wake, job completion and resume. Keep the launch step, directive and mode with the wait. For example, if an exploration sweep finishes after the planner proposes confirmation, collect and review its results as exploratory. Handle outstanding results under the launch conditions before starting a different mode. A checkpoint may replan peers without converting an outstanding job. Preserve the job monitor through reassignment. Rollbacks must clear abandoned assignment metadata and retain exposure history independently of the rolled-back branch.

### B. Change the protocol and all live prompts together

- Edit [the protocol generator](sloop/prompts.py#L52), including its hard-coded experiment examples, report outline, project record and `PLAN.md` format. Update `rules/everyone.md`, `coder.md`, `bug-reviewer.md`, `science-reviewer.md`, `planner.md`, `claims.md`, `milestones.md` and `swarm.md` in [the rules directory](rules/). Update both READMEs. Regenerate through [the existing rule loader](sloop/loop.py#L328). Do not hand-edit generated files.
- In [task cards](sloop/cards.py#L323), put the mode and applicable instructions immediately below the title for coders, both step reviewers and [checkpoint reviewers](sloop/cards.py#L495). Reinforce the pinned mode in [resume prompts](sloop/cards.py#L285) without regenerating a partially completed card. Replace unconditional prediction and report requirements, including the `Pre-registration / Results` heading. Maintain mode-specific reviewer guidance in the editable rules. Avoid duplicating divergent instructions across card builders.
- Both [planner cards](sloop/cards.py#L546) and [local replans](sloop/cards.py#L700) show each relevant team's mode and pending jobs. At checkpoint zero show the default and assess prior work on its documented terms. Later checkpoint reviews label steps by their own modes, including mixed histories after local replans. Keep the current assignment distinct from the proposed next one.

### C. Keep each result's original scope

For exploration, append one completed row per experiment or coherent sweep to the configured registry (default `.herdr-loop/results.jsonl`). Example with illustrative numbers only.

```json
{"id":"dev-sweep-17","mode":"exploration","team":"t1","step":84,"commit":"abc1234","command":"python sweep.py --seed 7","seed":7,"metrics":{"tried":20,"better_than_baseline":1,"best":0.74,"baseline":0.63},"artifacts":["runs/17/all-trials.json"],"notes":"Development only. Best of 20 on reused tasks."}
```

Give a candidate, key control, standalone job or directly cited trial its own ID when it needs to be referenced separately. The linked table must let a reader recover configurations, seeds, outcomes and failed trials. Preserve milestone and claim links where applicable. Confirmation rows use `"mode":"confirmation"` and link the pre-observation registration, frozen inputs, full manifest, metrics, deviations, exposure record and independent evaluation when available. Keep immutable observation files separate. A mode label by itself establishes neither timing nor independence.

- Have coders include the mode. Sloop enforces the pinned step or launch mode at ingestion before review. Limit stamping to results owned by that step, including in the shared lead registry. Flag conflicts. Never upgrade an explicitly exploratory diagnostic during a confirmation step. Exclude uncertain origins from confirmation credit. Always tag [swarm imports](sloop/swarm.py#L870) exploratory. Preserve historical rows and avoid duplicate imports on retries.
- Store the mode on [step events](sloop/loop_record.py#L667) and checkpoint assignments. Show it in [team status](sloop/loop_control.py#L372), the CLI, Command Center, feed and Explorer. In [claim badges](sloop/record.py#L550) and [experiment views](sloop/record.py#L669), exploratory hypotheses and expected outcomes must never earn a pre-registered badge. Keep historical entries readable with unknown mode. Preserve existing legacy badge behavior without treating it as confirmation.
- Reuse the project's exposure log where available. Otherwise record what was opened and when in the confirmation artifacts referenced by the append-only registry. Inspect previous attempts, including abandoned branches, before reuse. If custody is uncertain, use a different resource or leave the claim unconfirmed. Sloop cannot infer unseen data from a filename.

### D. Allow development claims and protect held-out milestones

Keep `CLAIM_NEW`, `CLAIM_EVIDENCE`, current statuses and the independent science-reviewer requirement. A claim such as “On the reused development tasks, the selected variant beat the baseline” may be supported. A claim of generalization needs its own evidence. Resolve evidence mode from the cited result, even when attached much later. Files and commits can corroborate the result. Neither inherits the attaching team's mode.

Use the optional `[confirmation]` prefix on a human-approved milestone title or “Done when” criterion. Keep `MILESTONE_CHECK` syntax unchanged. Label individual results by mode in `CLAIMS.md` and checkpoint reviews.

- Add a minimum check to the [readiness guard](sloop/loop_record.py#L183). A marked milestone requires a supported claim with an unambiguous confirmation result attached by the time of independent science approval. Later attachments need renewed review. Preserve existing checks for every milestone.
- Apply this check to [projected changes](sloop/loop_record.py#L139) and [checkpoint application](sloop/loop_record.py#L367), including same-checkpoint changes in order. No extra approval agent or criterion reference grammar.
- Reviewers and the planner still verify each criterion individually, including unmarked held-out requirements. A single confirmed claim can pass the automated minimum without satisfying two different transfer tests. Check scientific fit, exposure, independent evaluation and passing thresholds explicitly. Do not infer requirements from keywords, silently waive them as moot or rewrite historical records. Projects without a record use the same scientific standard.

## 4. Verification and rollout

| Test owner | Required cases |
|---|---|
| [Modes](dev/test_modes.py) and [workflow](dev/test_workflow.py) | Replace assertions that currently require pre-registration on every trial. Cover omitted, explicit, malformed and duplicate modes, two teams in different modes, same-name reassignment, local replans, invalid-plan fallback and legacy resume. |
| Rendered protocol and cards | With and without a project record, check fresh and continuing coder, bug, science, checkpoint and planner prompts. Verify `NOTES.md` precedence, no unconditional prediction instruction, and strict confirmation checks. Cover `WAITING`, `DIRECTIVE_DONE` and the initial assessment. |
| [Fake-herdr and record](dev/test_record.py) | Run a dev sweep, fail a control, fix it, then confirm a frozen candidate. Exercise a wait crossing a checkpoint, restart, rollback, swarm promotion, mixed evidence, duplicate IDs, actual support by an independent reviewer, and blocked closure on dev-only evidence. Preserve ordinary development milestones. |
| [Browser](dev/test_ui.py) | Check team, feed and experiment labels, pre-registration badges and filters, and old projects with no mode field. |

Run the offline suites in disposable environments from the repository root.

```sh
python3 dev/test_modes.py -v
python3 dev/test_workflow.py -v
python3 dev/test_record.py
python3 dev/test_memory.py
python3 dev/test_advisor.py
python3 dev/test_refactor.py
python3 dev/test_phone.py
python3 -m unittest dev.test_generation dev.test_visual_review
uv run --with playwright python dev/test_ui.py
```

The separate [herdr integration check](dev/test_herdr.py) exercises the real service. The proposed changes do not alter its command interface. Report exact commands, outcomes and any skipped dependencies. Use fake agents for lifecycle tests. Inspect sample prompts and reviews separately since string assertions cannot establish reviewer judgment.

Ship rules and controller changes together. The controller [refreshes rules during a run](sloop/loop.py#L335), so test an upgrade across a stop/resume and document when to restart the controller to avoid mixed instructions. No project-specific flag or stored-history migration.

For the first real development cycle compare useful variants per reviewed step, time to a decision, procedural objections and invalid measurements with recent comparable work. Inspect one negative and one apparent win. Treat any held-out exposure or misattributed evidence as a reason to stop the affected evaluation and investigate. This plan authorizes no new experiments or changes to live runs.

## 5. Review checks

1. Can a reader reproduce the sweep, including failed variants, from its table?
2. Distinguish an honest proxy used for prioritization from a false target claim. Require comparators for ranking or improvement, while allowing pure plumbing checks without artificial metrics.
3. Verify that a marked milestone with multiple criteria receives individual scientific scrutiny even when it passes the automatic minimum.
4. Can a late job result, rollback, mixed checkpoint or resumed legacy turn still change the apparent scope of the evidence?
