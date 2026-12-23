# Sloop research workflow plan (v3)

**22 December 2026 · Design for Sloop `2d1e309` · Planning only**

Give each team a scientific question worth pursuing across several turns. Let it choose cheap tests, remember what it learned and continue useful independent work when a peer stalls. Keep each numbered step resumable and independently reviewed.

**Decision on Persistent mode.** Address checkpoint delays for every model now. Defer the automatic per-directive effort override until we have tried the new workflow and measured steering delays. Then pilot it on one coder if sustained reasoning is still the bottleneck. A fully asynchronous rewrite is unnecessary for that pilot.

## 1. What needs to synchronize?

Separate two decisions in the existing loop. When is the next routine checkpoint due? When is it safe to change the shared project state?

| Operation | Earliest safe point |
|---|---|
| Continue independent work or give a finished team a local directive | After that team’s step review, within its existing authority and the limits in section 2.4 |
| Merge and synchronize checkouts, assess progress across teams, apply held record changes, tag a checkpoint or redistribute work | Full checkpoint with all active teams parked and no assigned steps outstanding |
| Start a refactor baseline | Full checkpoint plus the existing [refactor checks](sloop/refactor.py#L240), including outstanding jobs and live writers |
| Redirect a running coder | When it yields a usable report or supports a safe interruption and resume. A queued instruction alone gives no timing guarantee. |

The [lead team can write directly to the main checkout](README.md#parallel-teams-and-git). Even isolated teams can share linked data and compute. [Merging](sloop/loop.py#L3040) can update a participant's checkout, and [applying a plan](sloop/loop.py#L3239) can replace or retire its assignment. Keep the existing safety checks for those operations. A future design could integrate only finished teams using isolated snapshots and revalidation of late results. Take on that complexity only if required global operations remain a measured bottleneck.

## 2. Implementation order

### 2.1 Delegate questions and allow related trials

**Files** — [planner rules](rules/planner.md), [coder rules](rules/coder.md), [task cards](sloop/cards.py) and [protocol](sloop/prompts.py).

- Use the existing directive to state the question, plausible competing explanations, permitted data and compute, and what observation would distinguish the explanations. Give the coder discretion over the route. Keep explicit instructions for frozen protocols, acceptance criteria and workstream boundaries. Use plain language in the existing workstream block.

> Does the apparent improvement survive a matched baseline, or does the scoring rule reward a trivial strategy? Use the existing development outputs only. Show which examples distinguish the two explanations and stop if answering requires fresh data.

- A step may include 2–4 cheap, related tests or controls. One decisive test suffices. Report at a clear answer, a clean negative result, the agreed limit, a need for substantial compute or a change of scope. Report unsuccessful trials and remaining uncertainty. Treat the count as guidance. Existing project-specific limits and pre-launch review requirements take precedence.
- Keep Predict–Observe–Explain. Before each trial, persist its ID, hypothesis and expected result in the project's registration or a dated note in the step directory. Afterward append one completed row per trial to `RESULTS_FILE` (default `.herdr-loop/results.jsonl`). Link the prediction and result by ID in the row and report. Identify unplanned follow-ups as exploratory. The current [results view](sloop/record.py#L669) checks fields, so it cannot independently establish timing.
- Both reviewers examine the cumulative diff, evidence and report, including on `WAITING` steps. Keep separate checkpoint reviews focused on trajectory, integration and readiness across all steps since the last checkpoint. Preserve the existing `VERDICT` and `ASSESSMENT` vocabularies. Drop combined reviews and assessment caching.

### 2.2 Correct compaction accounting

In [`turn()`](sloop/loop.py#L880), use `compacted = self.compact_context(a)`. Reset `turns_since_compact` only on success or a fresh context. Clear the one-shot request after handling it and distinguish success, failure and unsupported providers in the log.

- An empty `COMPACT_COMMAND` disables automatic attempts for that provider. Keep normal hard resets available.
- On failure, keep the count and skip automatic retries for the next two completed turns. Apply the cooldown to both threshold and checkpoint-triggered requests. Permit explicit retry. Clear stale failure state after success, reset or provider change. Never retry on every turn or let failures postpone the hard limit.

### 2.3 Preserve useful context through resets

Extend [`_team_handoff_lines()`](sloop/cards.py#L99). It already summarizes up to three team steps, recent files and open fixes. Use the existing step reports as the source of durable context.

- Ask the coder for a short handoff in its report when a reset is approaching, a directive closes or a significant dead end changes the next move. Capture the open question, decisive evidence and paths, failed approaches, next test and live job IDs. Keep it free-form. Avoid another registry or a mandatory marker.
- On fresh context, add the latest applicable note to the existing summary. Match run and workstream, identify the source step and discard rolled-back or superseded advice. Keep the deterministic summary when a reset is unexpected or the note is absent. The project record and current instructions remain authoritative. Reconnect interrupted steps using the original card and report.
- `turns_since_reset` spans directives. Prefer compaction within a directive and defer routine coder resets to an actual assignment boundary in `cp_apply()` or `local_replan_team()`. Reaching the step interval or holding back `DIRECTIVE_DONE` keeps the directive open.
- Honor manual resets, `RESET_AT_CHECKPOINT`, `rot_flag` and team milestone changes. Keep the usual coder reset threshold if compaction is disabled, unsupported or failing. With successful compaction, use twice the configured nonzero reset interval as a hard ceiling.
- For each reviewer, treat `REVIEWER_RESET_TURNS` as a threshold. Keep reviewing fixes on the same assignment until acceptance, a workstream change or twice the threshold. A fresh reviewer must be able to check the prior objections. Headless reviews remain independent new sessions.
- Keep strategic rationale, dead ends, outstanding objections and conditions for changing course in `NOTEBOOK.md`. After `PLANNER_RESET_CHECKPOINTS` full checkpoints, rotate the planner when all active milestones change. A local replan, a change to one parallel team or a cleanup does not constitute a project transition. Keep regular compaction where supported and reset by twice the threshold. Repeated malformed planner reports trigger recovery independently of team results. Zero disables scheduled rotation for that role.

### 2.4 Let independent teams continue when a routine checkpoint is delayed

**Files** — [`phase_review()`](sloop/loop.py#L2683), [local replanning](sloop/loop.py#L2609), [team and main loops](sloop/loop.py#L3601), [planner card](sloop/cards.py#L670) and [settings](sloop/config.py).

[`main_loop()`](sloop/loop.py#L3683) requires both parked teams and no outstanding assigned steps. A normal [background wait](sloop/loop.py#L2863) parks after review with its step cleared. A team that errors mid-step can park **and still block**. An unanswered team question, a terminal prompt or a long coder or reviewer turn can leave a step outstanding. Show these cases separately in `checkpoint_waiters()` and Command Center, including the team, step, elapsed time and any action needed.

1. **Distinguish the trigger.** Consider local work when the automatic `CHECKPOINT_EVERY` interval of `N` steps expires or a directive is accepted. Preserve `TEAM_LOCAL_REPLAN` for eligible completed directives. Use the trigger conditions directly. Human requests and standing orders take precedence when they fire.
2. **Remember when a routine sync is due.** Persist its due time and the IDs of steps already in flight. Hold new assignments while short steps finish. Recheck for late stalls, including a question, terminal prompt, error with an assigned step or a long turn (initially five minutes). If no steps remain, request the full checkpoint immediately. Make these decisions before setting the global `st["checkpoint"]` hold. Never cancel an active checkpoint to release a team.
3. **Allow bounded continuation.** If a peer stalls, release only teams with independent work and no conflicting writes, inputs or compute needs. Keep the current directive, unresolved fixes, health counters, wait targets and `cp_steps`. Run both reviews after every extra step. After acceptance, `local_replan_team()` can assign independent work on the same milestone. That method replaces the directive and resets counters, so never use it to extend unfinished work. Recheck eligibility under the coordinator lock after the planner returns and before assigning work.
4. **Return to a full checkpoint.** Stop issuing work as soon as the original blockers clear, then finish outstanding steps and synchronize. Start with at most `N` extra steps per continuing team while due and two local replans per team between full checkpoints. Persist the counts across restarts and local assignments. Reaching either limit forces a checkpoint request. Show any remaining blocker. Clear deferred state on application or rollback.
5. **Escalate immediately when needed.** A user request, project-wide permission issue, shared resource conflict, merge dependency, change of milestone, completion decision, cleanup, refactor, rollback or existing health escalation closes the continuation window. If independence is unclear, wait. Pause and stop retain their existing semantics. Do not clear a failed peer's step to force a merge.

For example, if Team 1 reaches step five of a directive while Team 2 is blocked on a team-specific Git prompt, Team 1 may finish its independent controls under the same directive. Once Team 2 finishes its outstanding step, both teams finish current reviews and synchronize. If the prompt concerns shared write access needed by both teams, pause the affected work instead.

Local progress never satisfies a due checkpoint. Held record edits, the checkpoint tag, automatic slides, the brief and `next_checkpoint` orders wait for the real checkpoint. Surface this delay and preserve human edits. Global requests arriving during a deferral must win even across restart.

### 2.5 Get launch objections to the coder promptly

**Files** — [step review](sloop/loop.py#L2683), [job monitoring](sloop/loop.py#L2830), [coder and reviewer cards](sloop/cards.py#L327), [bug](rules/bug-reviewer.md) and [science](rules/science-reviewer.md) reviewer instructions.

- Keep both reviews concurrent with the job. Ask reviewers to distinguish issues that compromise this run from later corrections. Use the existing `CHANGES` verdict. A reviewer's objection triggers investigation. Cancellation requires separate authority.
- If either reviewer requests changes on a `WAITING` step, check the existing completion target once both reviews return. If complete, deliver the results and objections together. Otherwise queue one early coder turn for the unresolved objections at the next safe opportunity. Respect pause, stop and required checkpoints. Identify the wake as review feedback and preserve the original target, start time, logs and job identity through restart.
- The coder can justify continuing, resolve a safe issue, or cancel an invalid job within existing authority. Verify ownership, scope and actual job state before cancellation. Ask the human when uncertain. A file or command monitor alone conveys no cancellation rights. Confirm termination and preserve evidence before clearing the wait. A replacement needs its own authorization under the project rules.
- Re-entering `WAITING` for the same job retains the original timeout. Remember which objections were handled to avoid a wake/review loop. Reconcile late completion and interrupted cancellation before any relaunch. Keep `WAIT_FOR: file <path>`, optional `WAIT_LOG` and the existing opt-in `WAIT_FOR: cmd <command>` behavior.

## 3. When to try Persistent mode

Try the new directives and continuity changes on real work and test checkpoint deferral with a deliberately blocked peer. Track whether difficult questions still lose momentum specifically because a coder must end a turn. Separate that from time lost to permission prompts, background computation, peer delays or late reviews.

**First pilot.** If the coder still loses the thread, use one human-selected question in an isolated, single-team test run. Use the [existing coder effort setting](sloop/config.py#L27) where supported, keeping the model and provider fixed. Start with one reviewed step. No planner override is needed.

Agree on how long the human can wait for a response. Ask for a report by then, at a useful stopping point or before costly work, whichever comes first. Retain both reviewers, compute limits, ordinary stall detection and `STATUS: WAITING` for long jobs. Compare scientific progress and time to review against similar ordinary steps. Test a steering request during a long turn and measure when it takes effect.

**Limits.** A prompt to yield is cooperative. A step cap, a higher notification threshold and “Revoke after this turn” cannot bound the current turn. A single team can also delay its own review. If steering proves too slow, shorten the work between reports or verify safe interruption and resumption on that harness before expanding use. Never infer a safe handoff from silence, kill an agent on a timer or treat a stopped coordinator as proof that its agents stopped.

**Only if the pilot improves progress within the agreed response time** should we consider an opt-in per-directive effort override. Limit it to one coder at a time, validate support, display the active effort and reason, and fall back visibly if unavailable. Restore the default at expiry, closure, cancellation or user revocation. Preserve revocation across restart. Test that the chosen effort is confined to that coder through a restart, a settings change and a mid-turn revocation. Keep overrides out of other teams, reviews, swarms and refactors.

## 4. Evidence behind the priorities

These are observations from the `circuit_hyp` run `20261212-0939` through step 291, using `.herdr-loop/feed.jsonl` and `.herdr-loop/logs/loop.log`. The counts describe that run. Objections alone do not establish a defect or wasted computation.

| Observation | Consequence |
|---|---|
| Reviewers requested changes on 9 of 47 non-waiting M10 steps. Both M10 waiting steps passed. Across milestones, 12 of 31 waiting steps received objections. Four of those jobs registered completion within a second after review. | Keep both reviewers and check completion before waking a coder. |
| Team 1 reset between steps 256 and 259 within D066, and 276 and 277 within D071. | Even a short directive can cross the reset threshold. |
| For 18 checkpoints first requested at the automatic step interval, the median delay before starting was under a second. Two accounted for about 92% of the total delay. At c16 a terminal prompt preceded a 12h 23m delay. At c65 Team 2 needed Git access during step 251 and Team 1 waited 11h 54m. | Address long stalls selectively. Elapsed delay is an upper bound on recoverable work time. |
| The checkpoint review phase took a median 95 seconds at c69, c70, c74, c75 and c76, from the first reviewer start to planner start. | Retain a fresh assessment after integration. |

## 5. Verification and rollout

Ship each change separately. Use fake herdr in `dev/test_workflow.py` alongside [existing loop tests](dev/test_record.py). Exercise the timing cases with controlled events. Introduce checkpoint deferral and automatic review wakes separately, initially opt-in. Treat missing state in older runs as no deferral or wake pending.

| Area | Required checks |
|---|---|
| Trials and review | Distinct trial IDs, one row per completed trial, a negative result, both reviewers. Only an independent science reviewer can mark a claim `supported`. Preserve `scan_record()` and `apply_record()`. |
| Context | Success, failure cooldown, unsupported command, disabled thresholds, mid-directive reset due, forced reset, missing or stale note, rollback, reconnect and model change. |
| Checkpoints | Short peer, normal job wait, error with and without an assigned step, late terminal block, outstanding corrections, concurrent requests, caps, restart, prompt catch-up and a human request during local planning. Verify one global application and no lost steps, held edits or duplicated events. |
| Background jobs | Completion during review, wake once, justified continuation, uncertain ownership, crash between cancellation request and confirmation, no duplicate launch. |
| Compatibility | Python 3.9+, standard library runtime, no JS build, record on/off, single-team non-Git runs, direct-writing lead, isolated teams, headless review, pause, stop, Stop now and resume. Keep swarm opt-in and refactor safety checks intact. |

Compare logs before and after each rollout on one or two projects. Track time healthy teams spend blocked, age of the oldest deferred checkpoint, human request to action, launch-to-review and objection-to-response times, repeated dead ends after resets and decisions reached per reviewed step. Record missed objections or repeated work as well as savings. Enable new defaults only after recovery tests and observed runs support them.
