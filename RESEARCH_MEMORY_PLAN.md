# Research memory and skill acquisition for Sloop

**Implementation plan · v6 · baseline `8d9505c`**

A fresh coder asks why a team abandoned a control. Search should find the original objection and the attempted fix. A week later another team designs a different control with the same flaw. **Can Sloop help them catch it before launch, even if nobody thinks to search?**

**Recommendation.** Protect retired archives, ship full-history search with new reviewer objections, then recover older objections. Seed an opt-in project bank with both strategies and warnings from reviewed work. Offer selected guidance automatically to each matching team. Keep inspection and a one-team trial available as optional controls. Track decisions in existing reviews. Reserve paired comparisons for ambiguous results. Defer the agent CLI, a general archive index and Moraine.

**Operator controls.** Open **Search → Project memory** in Sloop. Existing settings persist on upgrade. Opting into learning defaults to Automatic for all matching teams. One team limits delivery to a selected team. Inspect permits the planner to curate without coder delivery. Off preserves the bank and stops learning and delivery. The [project view](sloop/skills.py) shows the current bank, changes, skipped proposals and recent offers.

## 1. What should persist?

| A future agent needs to know | Where it belongs | How it returns |
|---|---|---|
| What is in flight? | Current context and [team handoff](sloop/cards.py#L74) | On a fresh team context |
| Why are we pursuing this direction? | Planner’s `NOTEBOOK.md` | Existing planning and orientation prompts |
| What has the evidence established? | [Project record](README.md#the-project-record), results and human decisions | Current status and original evidence IDs |
| How should we investigate a similar problem? | Proposed project skill bank | Planner-selected guidance on a new coder assignment |
| What happened on a particular attempt? | Reports, reviews, decisions and feed | Search with source links |

Keep the [existing reset policy](RESEARCH_WORKFLOW_PLAN.md#23-preserve-useful-context-through-resets). The handoff covers three recent team steps and looks back up to eight for a matching coder note. A useful procedure may outlive both windows.

### What the baseline history tells us

[Search](sloop/record.py#L910) at the baseline covered the last 300 feed entries and 200 decisions. In a 467-line snapshot of the `circuit_hyp` feed, the first 167 lines fell outside the window. They contained **108 step and 16 checkpoint summaries**. Even within the window, [step search](sloop/record.py#L1000) matched the title, coder summary and commits. The [step feed](sloop/loop.py#L2096) recorded verdicts but omitted the reviewers’ reasoning.

A read-only check on December 23, 2026 used a later cutoff in `circuit_hyp` run `20261212-0939`. To reproduce it, count step events through checkpoint 82 and match each reviewer slot to a live or archived report by run, team, step and role. Count one report per slot with the recorded final verdict.

| Observation | Implication |
|---|---|
| 233 steps in the feed (72–304), 103 with at least one `CHANGES` verdict | Count independent recurrences separately from two reviewers finding one flaw or one team finishing a repair. |
| 132 individual `CHANGES` verdicts, 110 corresponding reports recovered, all 110 archived | Historical recovery matters even for recent work. The 22 unmatched reports were from Team 2. The cause is unconfirmed. |
| The baseline extractor returned text for 149 of 298 recovered `OK` reviews. Of those, 133 began with “None.” | Gate extraction on the final verdict and distinguish actual objections from resolution notes. |

These counts describe available evidence. They do not measure repeat frequency or how much work advice would have saved. Steps before 72 are outside this feed sample.

## 2. What HExA changes

In the supplied *Hierarchical Experimentalist Agents* manuscript (HExA, §2 and Appendix C), a fixed actor experiments with retrieved skills. An evolver revises the bank using earlier skills and new attempts. Later attempts use those revisions. Evaluation freezes the bank.

| Evidence reported in the manuscript | Design consequence for Sloop |
|---|---|
| On Catapult, starting with prior trajectories and evolving the bank reached 84% versus 44% from an empty start (Table 13, p. 66, single runs on training seeds). | Seed from reviewed experience where available. New projects can start empty. |
| Removing outcome and efficiency labels reduced training success from 78% to 51% on Catapult and 42% to 20% on Two Body Problem (Table 14, p. 67). | Give the planner explicit feedback about what ran, what was valid and what the team learned. |
| On held-out Two Body Problem seeds, mistakes alone scored 17.3%, strategies alone 46% and both 50%. On Down to Earth the figures were 74.8%, 71.4% and 82.7%. Wrong-level strategies fell below the empty baseline on both (Table 15, p. 68). | Include both types immediately. Test misleading matches and let the planner abstain. |
| On Catapult, the evolving bank scored 82.7% versus 63.3% when hidden during collection, 56.7% with earliest versions, 48% with append-only updates and 62.7% with a summary (Table 17, pp. 71–72). | Keep revisions traceable. Let advice shape new attempts and retain an inspection option. |
| Combining source banks helped transfer on Catapult (Table 18). On DiscoverPhysics, strict success improved on Circle while methods were closer on Oscillator (Table 22). | Test combined procedures and transfer separately. Check explanations against controls even when the fit looks good. |

The manuscript is under review. Tables 13–14 concern learning during training. Tables 15 and 17 use held-out seeds. The summary comparison changes representation and instructions together. Sloop has incomplete reports, varied tasks and delayed scientific outcomes. A checkpoint can cover unrelated problems. Counting checkpoints cannot establish an equivalent amount of relevant experience.

## 3. Why leave Moraine out?

[Moraine](https://github.com/eric-tramel/moraine) can recover a diagnostic command and its output even if the coder reverted the change and omitted it from the report. Its [search and file history tools](https://moraine.sh/agent-mcp-search/interface.html) can expand a hit into its surrounding turn across supported sessions. **Sloop will miss experience never recorded in its own sources.**

| Decision factor | Assessment for Sloop |
|---|---|
| What can we trust? | Either design needs Sloop’s evidence links, review status, human decisions and rollback history. Transcript search alone cannot determine when a lesson applies or revise it after a counterexample. |
| Who can see what? | [Project-only retrieval](https://moraine.sh/agent-mcp-search/install.html) and [secret redaction](https://moraine.sh/configuration.html) help. A single project can still contain both reviewers’ live work, competing swarm proposals and restricted results. We need publication rules within a project. |
| Which agents are covered? | The [documented adapters](https://github.com/eric-tramel/moraine#supported-agent-harnesses) include Codex and Claude Code. Antigravity, used here for planning and bug review, is absent from that list. Sloop gets reports from all three. |
| Who maintains it? | Moraine adds [a running backend](https://moraine.sh/quickstart.html), ClickHouse and session ingestion. Native retrieval keeps Sloop’s Python 3.9 standard-library deployment but leaves archive handling and cache invalidation to us. Comparative costs are unmeasured. |

The strongest alternative is human-only Moraine for debugging undocumented work. It still needs a way to pass verified lessons to future teams. Section 4G sets out when to reconsider it.

## 4. Implementation sequence

### A0. Preserve retired team evidence

The original [team cleanup](sloop/storage.py#L297) packed live step folders but omitted prior archives and could continue on a write failure. Preserve existing step and checkpoint archives separately with run and team identity. Verify the copy before removing a checkout. If preservation fails, keep the checkout and report the failure.

### A1. Ship search and capture new objections

Ship Command-K search independently of archive import and agent tooling. Include finalized review text from the first release onward. Clearly identify historical coverage gaps.

1. **Search all retained feed and decision rows.** Remove the read windows in [`search_project()`](sloop/record.py#L910). Keep the UI result limits and [existing endpoint](herdr_app.py#L2178). Scan the retained rows and eligible objection excerpts directly. Rank exact IDs above phrases and terms. Use workstream and milestone to break ties.
2. **Capture future objections.** Once review is final, add short, source-linked `MUST FIX` excerpts to the step feed for each reviewer whose final verdict is `CHANGES`. Reuse the [parser](sloop/history.py#L15), preserve multiline bullets, discard “None” and resolution text, and exclude record markers and private notes. Keep other verdicts searchable as statuses. If the section is missing or ambiguous, link to the eligible review and flag the gap. Never fabricate a reason.
3. **Fix [navigation](web/shell.js#L362).** Step numbers recur after [fresh runs](sloop/cli.py#L85). Show the matched text, reviewer, date, verdict and exact event identity. Open the excerpt directly if the [rendered feed](sloop/slides_feed.py#L1805) omits the event. Link a verified later correction where available, such as step 215 for the step 213 objection. Never infer resolution from an adjacent `OK`. Keep the original objection visible even after resolution.

Filter on the final verdict **and** join multiline bullets. Regression-test objection identity across rewrapped reviews and previously handled waits.

### A2. Recover historical objections

In Search, choose **Look in archives** for a bounded, resumable [import](sloop/history.py#L175) from live reports, [step archives](sloop/loop.py#L3600), [retired teams](sloop/storage.py#L297) and [compressed runs](sloop/storage.py#L383). Write only the same filtered excerpts and source references to a rebuildable project-local file, leaving historical feeds and archives intact. Deduplicate by project, run, team, step and role. Prefer finalized feed excerpts. Skip ambiguous joins and report coverage by source and team.

For the historical acceptance test, search for `reproduction forecast`. The results should include the science objection at step 213 even though neither term appears in that step’s coder summary.

**Bound the import.** Stream only eligible regular Markdown reports from known roots. Limit member size, total bytes and member count per pass. Check that the source is still eligible before using imported text. Reject links, traversal and nested archives. Exclude prompts, inboxes, chats, arbitrary artifacts, drafts and sealed data. Run outside the coordinator lock. Apply §5 before showing any excerpt. A search miss with incomplete coverage should say what was unavailable.

### B. Seed both strategies and warnings from reviewed work

Learning includes curation and targeted delivery by default. Keep **at most 48 saved entries per project, including at most 16 project-wide**. Allow either type to remain empty when evidence is thin. A new project can learn from its first reviewed steps.

1. **Collect cases.** Use the source references from §4A1–A2 to pair objections with later corrections, verification and remaining limits. Include successful comparisons, informative failures and efficient diagnostics from steps without objections. Read only the relevant eligible passages. Reserve later cases for §4E before curating a historical test bank.
2. **Count recurrences while seeding.** Group by the underlying failure and the check that would have caught it. Collapse duplicate verdicts and successive repairs. Count fresh opportunities across directives and teams separately. Note which cases already had relevant handoff, notebook or project guidance, and which are uncertain. Report coverage and examples. Use frequency to prioritize lessons, with no minimum repeat count for starting the pilot.
3. **Curate a small initial bank.** Give the planner a bounded batch of cases at a full checkpoint. Prefer lessons with a clear decision they could change. Apply the same evidence thresholds to old and new cases. Keep unverified ideas in their source reports. A later `OK` alone cannot validate the proposed remedy.

**First open and upgrades.** Command Center offers to learn from reviewed steps, or from [bounded project sources](sloop/research_sources.py) if no Sloop reviews exist. Explain model usage before consent. Acceptance enables Automatic for an unconfigured project. Remember Skip and a one-day deferral in app state, preserve saved modes and suppress prompts for previously run passes. Empty projects can opt into Automatic on the first launch form and use normal checkpoints.

Repository suggestions are unverified. Show the file list and Git subject count before use. Keep file and commit references separate from reviewed source keys. Send suggestions privately for the planner to consider testing. Never synthesize reviewer verdicts or count repository materials alone toward publication.

**Optional history review.** With learning enabled, **Learn from history** starts a [background pass](sloop/learning.py) in the app. It runs only on request. Routine checkpoints continue to sample earlier cases without launching additional model calls.

- Recover available objections automatically through §4A2. Freeze the eligible step set after import. Include bounded summaries, both verdicts, objection and correction evidence, linked trial data, commit references and pending status. Split large trials across batches if necessary. Count each step once. Report missing objections and ambiguous or absent results. Exclude raw transcripts, arbitrary logs, pending record changes and abandoned work.
- Ask the selected model for up to six leads per batch, keeping single-case strategies available for corroboration across batches. Consolidate across teams, separate independent opportunities from repeated repairs and compare with bounded excerpts of the notebook, standing rules, prior lessons, claims, findings and existing bank. Text overlap only helps locate possible duplication. The model ranks the candidates. Recheck the evidence gates below and stage at most 24 drafts.
- Show the active batch, its size, elapsed call time and the per-call limit alongside the count of completed work. Show a quiet notice at 15 minutes and allow two hours per call by default. On a model failure, retry once in two smaller batches, keeping individual cases and joint rankings intact. Keep intermediate results private and reuse matching batches and completed halves after cancellation, failure or app exit. A failed or interrupted pass leaves the last completed drafts intact. New steps can arrive while a review runs. Changed input evidence requires a fresh check. Revalidate cited steps before showing drafts or passing them to the planner.
- Offer completed drafts once at a full research checkpoint with sample evidence, skipping local replans, cleanups and swarms. Record delivery in saved checkpoint state. Let the planner reject, merge or propose entries through §4C. An invalid proposal can be retried. Delivery requires a valid nomination and a team enabled by Automatic or One team.

Each entry has a stable ID, type, trigger, action, scope, exception and sources. Cite the run, reviewed step or checkpoint, and relevant experiment, decision or commit. Name assumptions about data, methods and tools. Link existing project guidance where possible. Keep findings and claim status in the project record.

**Evidence required for automatic use**

| Entry | Threshold | Limit |
|---|---|---|
| Warning | One concrete flaw verified by an independent reviewer, with evidence a later reader can check | Describe the symptom and a corrective test. Label a suspected cause as tentative. A verdict alone is insufficient. |
| Strategy | A discriminating comparison with a result ID or commit, or corroboration in two distinct directives | Cite completed steps accepted by both reviewers. Specify the conditions where the method helped and where it could fail. |
| Combined strategy | Evidence that the combined procedure satisfies the strategy threshold | Cite the contributing IDs and versions. Support for the parts alone is insufficient. |

**Examples to investigate from `circuit_hyp`**

These are candidates for review, with no automatic promotion.

| Review history | Potential guidance | Limit |
|---|---|---|
| Steps 142 and 213, with corrections at 143 and 215 | Before registration, compare proposed forecasts with saved measurements. Treat exact repeats as reproduction checks and disclose earlier bounds on new predictions. | A bound can constrain a genuinely new prediction without determining it. |
| Team 2 at 214–216 and Team 1 at 238–239 | When crediting a method for improvement, construct a simple rival with the same dose, information or available actions. Compare again. | Match the resource relevant to the claim. A stronger rival may change the scientific question. |
| Steps 270–271 | Check whether the available actions reveal the answer through their presence or the structure of the task. Vary these cues separately. | These adjacent repairs illustrate a shared failure mechanism. Count them once unless they represent independent attempts. |

### C. Give the planner outcome feedback and let it revise the bank

Use the existing [planner turn](sloop/cards.py#L546) at full research checkpoints. Supply the current bank, coder statuses, final verdicts, objection excerpts, linked result IDs and available metrics, elapsed time where measured and evidence links. Keep prompts bounded. Ask the planner to consider validity, informativeness, execution, cost and transferability where relevant. These are judgment prompts. Leave unknowns unknown. No ratings, extra report sections or dedicated agent are required.

Assess each distinct attempt the lesson cites, including individual trials in a multi-trial step. A `WAITING` launch remains pending until a later result can be linked. A valid experiment that rules out the favored hypothesis can be highly informative. A method that exposes a broken control can be valuable even when the experiment is invalid. **Keep these judgments separate.** Positive findings, reviewer approval, speed and popularity are poor substitutes for scientific value.

A coder or reviewer may include one optional `LESSON_CANDIDATE:` line with an observation and evidence. Collect it after review, outside record markers and human summaries. Omitted or malformed notes cause no retry. The planner should also look across teams for patterns nobody nominated.

- **Revise** triggers or exceptions, combine supported procedures, retire contradicted advice or leave the bank alone. At capacity, justify what a new entry replaces.
- **Propose** changes and ordered nominations together in a single optional `checkpoints/cNN/skills-proposal.json` containing `base_version`, `changes` and `nominations` keyed by workstream. Omission means no change or selection. Ignore stale output from previous attempts. A malformed proposal never stalls research.
- **Publish** a proposed change through [`cp_apply()`](sloop/loop.py#L3309) after applying the record. Check the base version, source eligibility, scope and review status. Record the effective version in checkpoint state. Show changes and skipped proposals in Project memory. Invalid proposals leave the prior eligible version intact and research continues.
- **Store** immutable snapshots on change under `.herdr-loop/skills/<run>/cNN.json` with parent and revision reasons. Retain them across fresh runs and recheck scope on reuse. Keep them out of [mirrored files](sloop/loop.py#L369), Git record commits and exports.

The [proposal validator](sloop/skills.py) accepts up to 32 edits in 128,000 bytes. Submit full replacement entries, each with `id`, `type`, `scope` (workstream slug, milestone ID or `project`), `trigger`, `action`, `exception`, `reason` and `sources` (run/team/step references). Use `comparison` for a single discriminating comparison. For retirement, provide the ID, `retire: true` and the reason. The planner judges scientific validity. The coordinator checks references, review state, scope and limits. Skip invalid edits individually and report their IDs and reasons. Reject both edits for a repeated ID. If no edits pass, ignore the proposal’s nominations and offer the historical drafts again. Stale, malformed or over-capacity proposals cannot publish a new version.

**Routing and composition.** New project entries persist `scope_kind: "project"`. Legacy snapshots with the literal slug `project` retain workstream scope. For that slug, explicitly use `scope_kind: "workstream"` in edits. Project strategies always require completed dual-OK steps in at least two workstreams or two milestones, even with a verified comparison. Project warnings need one recorded objection. State the shared mechanism and exception.

- `mode` defaults to `any`. Limit it to `exploration` or `confirmation` when needed. `audience` is `planner`, `coder` or `both`, defaulting to both for project-wide entries and coder otherwise. The planner sees up to eight applicable, mode-labeled lessons before its decision steps. Planner guidance uses up to 3,000 bytes. The separate curation view uses up to 16,000 bytes with a compact index and private snapshot lookup for omitted details. These limits exclude the history sample and one-time drafts.
- `builds_on` may name up to four eligible children at strictly lower levels (workstream, then milestone, then project). Each child must support all of the parent's modes and audiences. Sloop pins their content hashes on approval and checks them transitively before delivery. A missing, changed or suspended child withholds its dependents. Review a changed combination with fresh evidence and a full replacement edit.
- Optional `tool` contains a relative `path` (up to 200 characters) and single-line `usage` (up to 240 characters). The planner checks Bug and Science review. Sloop records the committed Git blob, rejects symlinks and sealed paths, and rechecks each receiving checkout on delivery and resume. An unavailable helper suppresses only its hint.

### D. Let the planner select advice for coders

Keep lexical matching for search. [Current search](sloop/record.py#L919) requires all tokens to match. The planner can recognize when “zeroing” and “ablation” describe the same intervention and when two superficially similar controls rely on different assumptions.

1. Resolve nominations against the validated bank at this checkpoint. Allow new and revised skills from the same accepted proposal immediately. Reject a stale base version. If a revision fails, skip its nomination entirely. Never substitute the earlier entry.
2. Bind accepted selections to the final assignment, directive and exact skill version. Recheck scope, suspension and eligibility at card creation. [Local replans](sloop/loop.py#L2677) may nominate published IDs only. An empty selection stays empty.
3. Offer **up to two strategies and one warning within 320 words total** on the [first coder card](sloop/cards.py#L323). Include trigger, action, exception and source. Drop lower-priority entries whole. Coders may decline advice. Preserve delivery history on resume and recheck eligibility before resending.

**Protect independent review.** Sloop [copies workstream text](sloop/loop.py#L3377) into directives and [reviewers read them](sloop/cards.py). Keep nominations and rendered advice out of `PLAN.md`, directives, notebooks and reviewer prompts. Reviewers evaluate the actual method and evidence. On [background launches](sloop/loop.py#L2771) review follows launch, so the coder needs any preventive warning beforehand.

Established project requirements still apply to everyone. A repeatedly validated check may later enter the ordinary project rules through independent review and the project’s existing approval process. Publishing a skill never changes a reviewer checklist.

**Track what happened.** Store the exact IDs and versions offered in private step metadata. Distinguish delivery, application, challenge and independent corroboration. Exclude rejected nominations from delivery counts. Only attribute use when supported by the report. A `CHANGES` verdict or failed control alone carries no penalty.

A reviewer can challenge a method without knowing its skill ID. When a specific counterexample is linked to an entry’s assumption and version, withhold that entry pending reassessment. Preserve human suspensions across restarts and revisions. Suspensions prevent future offers. They cannot retract advice already seen.

### E. Optional inspection and selection tests

For a cautious rollout, choose Inspect for one or two full checkpoints with delivery off. Check evidence, specificity, duplication, exceptions, planner time and retries. The planner may change its decisions simply by seeing the bank. This period checks curation and safety only.

Choose three to five past decisions and judging criteria in advance. Include a relevant match, a justified retry and a misleading near-match, such as applying a shuffle learned on independent synthetic features to correlated real features.

- Reconstruct the bank and planner inputs using only information available **before each decision**. Exclude later code, reports, caches and outcomes. Use a fresh planner session that cannot see the present-day bank or the original decision. Omit cases whose earlier state cannot be isolated. The examples in §4B are useful demonstrations, already examined and unsuitable as independent tests.
- Run selection against the original question. Check whether the right advice appeared, whether the exception was visible and whether the planner abstained when assumptions failed. Launch nothing. Record missed opportunities and misleading offers.
- Proceed to a limited pilot when useful advice reaches an applicable case, known mismatches are handled safely and reviewer isolation holds. Fix unsafe cases first. Too little evidence leaves effectiveness open. These checks cannot establish that a coder would have made a better decision.

### F. Observe delivery and adjust scope

Automatic includes all matching teams. To pilot with a single coder instead, select One team. Keep revising the bank at full checkpoints. Give the human a history view, per-entry suspension and an off switch for learning and delivery that leaves search intact. The [Research Advisor](herdr_app.py#L884) may explain published advice with its sources and limits.

**Use the existing turns.** Privately log offered IDs and versions, any evidence of use or rejection, and independent verdicts and objections. The coder need not cite the bank in the report. Leave application unknown if it cannot be established. Log abstentions and review possible missed alternatives. Never equate an `OK` with an improvement.

**Decide whether to expand.** Look for two or three distinct assignments with credible evidence of a sharper test or a prevented mistake, preserved exploration and no unresolved harm. This is a pilot judgment. Revert to search alone if advice becomes boilerplate, is routinely ignored or narrows exploration. Pause delivery for serious errors or disclosure. Only if outcomes remain ambiguous, consider isolated paired proposals with equal context budgets, frozen history, anonymous independent judging and no duplicate experiments.

### G. Add tools only for observed gaps

After A2, compare old and new search on ten questions chosen in advance about failed controls, rejected ideas, decisions and file-specific debugging. Aim for the right source in the first five results on at least eight questions. Record coverage, time to a useful answer, cold and warm latency and storage added. Classify misses. A hit alone cannot demonstrate saved compute.

| Observed gap | Next action |
|---|---|
| A retained source ranks poorly | Improve matching and rerun the query. |
| Useful context survives only in report bodies | Extend the bounded reader from A2 to eligible passages in completed reports, reviews, handoffs, directives and earlier notebooks. |
| Agents struggle to retrieve available history | Add read-only `recall` to the [CLI](sloop/cli.py#L496), reusing project search and §5. |
| Direct scans delay real work | Benchmark an optional, disposable SQLite FTS5 UI cache against direct search. Preserve literal identifiers and a direct fallback. |
| A debugging dead end went unrecorded | Improve the existing `## Handoff` note. If at least three consequential answers still exist only in authorized traces, compare human-only Moraine on the same questions, coverage and operating cost. |
| A lesson travels reliably within a workstream | Test adaptation to another milestone. Remove source-specific answers and recheck assumptions. Defer cross-project sharing. |

**If agent recall is added**, accept an explicit project root, return up to five short sourced hits by default and flag incomplete coverage. For example, `python3 herdr_loop.py recall --repo /path/to/project "negative control" --milestone M10`. A read-only check with [Sloop’s Codex profile](sloop/config.py) from Team 2 on one Mac could open Sloop and the main project feed. Its own checkout had no local feed. Test the actual command from lead and isolated checkouts under each supported harness with the loop running and stopped. Avoid broader permissions and cache writes by agents.

## 5. Publication, recovery and independence

| When | What becomes available |
|---|---|
| The coordinator [saves](sloop/loop.py#L320) the transition out of [step review](sloop/loop.py#L2853) after both review slots resolve | Search can show the summary, verdicts, eligible objections and links before the next checkpoint. Label skipped or missing reviews and omit their text. Withhold steps with no completed review. |
| A [full checkpoint is applied](sloop/loop.py#L3510) | Publish accepted record changes and save the effective bank version in private checkpoint state. Local replans do neither. |

The baseline wrote the step event before saving the transition. [Stage the finalized row](sloop/loop.py#L2798) with the phase save, then [append and retry](sloop/loop.py#L2056) by run, team and step. The live feed can show pending record edits to humans. Exclude them from search, memory and snapshots. For older work, require [evidence of completion](sloop/history.py#L60) such as a covering applied checkpoint or saved final step.

- **Access.** Apply the same eligibility checks before ranking, counting, excerpting and opening a source. Exclude pending record edits, in-flight results, candidate notes, private selections, current sibling reviews and restricted work. Keep human live progress separate. Filter agent queries to one project. Retrieved commands have no execution authority.
- **Independence.** Give blind swarm explorers and sealed evaluators no automatic guidance or agent recall. Same-user prompts and role flags cannot enforce isolation. Keep broader indexes, bank files and excluded evidence outside their accessible environment where blindness is required. Where isolation cannot be verified, keep the pilot separate from blind work. Check indirect exposure through plans, notebooks, task files, feed and exports.
- **Authority.** Recheck the current record and cite original evidence. Advice cannot establish a claim, change a budget, weaken a protocol or authorize work.
- **Rollback.** After a successful [rollback](sloop/loop.py#L3557), exclude the abandoned interval in that run, restore the last eligible ancestor and invalidate dependent advice. Label superseded work in explicit historical searches. Withhold uncertain ancestry from automatic use.
- **Recovery.** Write snapshots by atomic rename. Publish only the version referenced by a saved checkpoint. Ignore orphan files and retry without double application. Revalidate source access and identity after compression, moves or deletion. Remove restricted or deleted content from search and withhold dependent advice.

**Verification by increment.** Use `dev/test_memory.py`, `dev/test_record.py`, `dev/test_workflow.py` and `dev/test_ui.py` with temporary projects and fake herdr.

- **A0–A2.** Test both old windows, repeated step numbers, objection-only hits, multiline objections, “None. Resolved.” under `OK`, malformed reports, review skips, duplicate imports, archived and retired teams, refused members, missing sources, interrupted preservation and crashes on either side of the phase save. Confirm a reviewed launch is searchable before its checkpoint.
- **B–D.** Test history coverage across batches, manual cancellation and resume, stale sources, malformed output, draft privacy and checkpoint handoff. Test empty and seeded banks, duplicate repairs, both evidence thresholds, late results, valid negative findings, unknown feedback, optional notes, a full bank, revision, retirement, interrupted publication, repeated rollback and fresh runs. Check single-file proposals, same-checkpoint delivery, failed revisions without fallback, local selections, stale versions, whole-entry limits, suspensions, resumed cards and the off switch.
- **E–G.** Seed unique text in private, restricted, future and unrelated material. Verify it cannot surface in counts, snippets, direct opens, exports or unauthorized cards. Verify zero coder delivery during inspection, isolated one-team delivery, and independent selection across all matching teams in Automatic. Verify that mixed proposals preserve valid siblings and never deliver failed revisions. If built, test the CLI across worktrees and the cache under concurrent reads, archive rotation and failed rebuilds.

## 6. Questions for reviewers

1. Which past correction would change a future decision beyond what the existing handoff, notebook or lessons already provide?
2. Which apparently recurring objections reflect one unfinished repair? Which successful methods would mining objections alone miss?
3. Can the planner distinguish an informative negative result from a compromised experiment without adding paperwork?
4. What misleading match would most clearly expose unjustified transfer or lost exploration? Which checks merit independent adoption as ordinary project rules?
5. What would justify expanding the pilot, reverting to search alone or prioritizing human-only Moraine?
