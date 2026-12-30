# A larger Skill Bank and more selective advice

**Implementation notes · 30 December 2026 · Based on Sloop `ec47bfb` plus the local interface changes**

**Decision.** Let a project retain as many reviewed skills as it needs. Give the planner a short, searchable list of plausible matches. Let it offer the coder zero or more of those skills in priority order, with a budget for the whole message. Remove the fixed mix of two methods and one warning.

The test of success is whether a team makes a better decision, avoids repeating a mistake, or chooses a more revealing experiment. More stored or delivered skills alone tell us little.

## 1. What happened in circuit_hyp

The following observations come from run `20261212-0939` through checkpoint 209 and the assignment starting at step 667. Use this run to test specific failure cases. Other projects may need different defaults.

- **Useful advice can disappear even with room to spare.** At c209 the planner nominated approved SK-29 and SK-30 for M12. Its only proposed addition, SK-31, lacked the required evidence. [prepare()](sloop/skills.py) cleared every nomination. Step 664 received both existing skills. Step 667 received neither. This is the first fix to ship.
- **Capacity failures are recoverable here.** All 32 proposals rejected under the former 12-entry limit were still present in checkpoint folders or archives. They contained 51 attempted additions, no revisions or retirements, and repeated attempts. Eighteen proposals also nominated at least one existing ID. These counts do not establish how many additions were valid or distinct.
- **Scope limits reuse.** The latest approved snapshot, c208, had 29 of 48 entries. M10 had eight, M11 had fifteen, M12 had two and four were workstream-specific. None were project-wide or used `builds_on`. A milestone lesson stays scoped to that milestone. A workstream lesson follows its workstream. Finding an older lesson and authorizing its use are separate decisions.
- **The right mix is unknown.** Of 81 recorded team assignments, 22 received two methods and one warning, 27 received just one warning and seven received nothing. The planner was already instructed to respect the quota. These logs cannot show how often it would have chosen a third method or a second warning. They record delivery. Actual use needs separate evidence.

To reproduce the audit, join checkpoint outcomes in `.herdr-loop/state.json` to each saved `skills-proposal.json` and its `base_version`. Count each team/directive once in `.herdr-loop/skills/<run>/offers/`. Resolve offered IDs against the recorded version, never today's bank. Keep project excerpts out of Sloop's fixtures.

## 2. What changes for a researcher

**Agent Skills** stays the single place to browse skills. Keep **Current work**, **All skills**, search, sources, revision history, and the existing sharing controls. Show the number saved. Retire the capacity gauge once the storage caps go away.

**Recent assignments** should answer “What advice did this team receive, and why?” Show the actual methods and warnings in plain language. Explain a material omission on demand, such as “The evidence changed” or “The planner selected no matches.” Keep ordinary ranking details out of Command Center and the Research Feed.

**Example.** A team is testing whether collaboration improves discovery. An earlier milestone identified two distinct pitfalls, shared starting drafts and unequal compute. If both checks apply and have the right scope, offer both warnings. The team may need no recommended method. On an unrelated exploratory probe it may need no advice at all.

## 3. Implementation order

Each increment should be reviewable and testable independently. The numerical budgets below are trial defaults. Keep the existing checkpoint, local replan and coder turns. No additional model calls, service, or user settings are required for selection.

### A. Protect valid nominations immediately

Change [proposal validation and assignment](sloop/skills.py) first. Keep the current storage and delivery limits for this slice.

| Situation | Outcome |
|---|---|
| Valid proposal with one or more invalid edits | Publish valid independent edits. Preserve nominations of untouched eligible entries even when every edit failed. |
| Failed revision, duplicate ID or rejected retirement | Withhold that ID and affected dependents. Never silently send an earlier version of an attempted revision. |
| Proposal exceeds a current storage cap | Leave the bank unchanged. Report the capacity failure. Still resolve nominations of untouched, independently valid entries against the saved base. |
| Stale base, missing snapshot, malformed envelope, ambiguous edit without a usable ID, or untrusted output file | Reject the unsafe proposal. Do not infer what the planner intended. |

Keep errors about publishing separate from the decision to deliver advice. Today [assign()](sloop/skills.py) exits on a proposal error. Give it only the validated selection with its exact version. Reuse the existing evidence, dependency, mode, audience and suspension checks. Keep the existing sharing modes, including Off, Planner only, One team and All teams. Preserve version publication at [checkpoint apply](sloop/loop_checkpoints.py), including the existing retry behavior for unaccepted historical drafts. Local replans remain selection-only.

**Acceptance.** A synthetic c209 delivers SK-29 and SK-30, records why SK-31 failed and leaves the version unchanged. Cover failed edits to nominated IDs, dependent methods, mixed edits, malformed input, old versions and capacity overflow in [dev/test_memory.py](dev/test_memory.py).

### B. Replace the fixed mix with a reading budget

Change [planner instructions](sloop/skills.py) and [coder advice](sloop/skills.py) together. Keep the existing ordered nomination list.

- Ask “Would this change the next experiment or prevent a specific error?” Prefer **zero to four** entries. This is guidance, with no minimum, per-type quota or incentive to fill space.
- Aim for **200 words** in exploratory scout and build assignments, **350 words** elsewhere. Stop adding entries once the target is reached. Allow a final complete entry to bring the whole message to at most **300** or **450** words respectively. Use an 8 KB hard ceiling as a safeguard against long identifiers and commands. These are starting values to evaluate.
- Preserve planner priority. Deduplicate IDs. Show the trigger, action, exception and source together. Skip an entry that cannot fit and try the next. Add optional helper hints last, only after checking the committed file. Never cut off an exception.
- Describe warnings as checks against a specific failure and methods as alternatives the coder can challenge. Safety requirements, scientific constraints and permissions remain in the governing rules regardless of the advice budget.

**Acceptance.** Three relevant warnings or three methods can reach a card. A weak match can yield an empty card. Test exact budget edges, oversized entries, duplicate IDs, stale helpers, unchanged ordering, and simultaneous warnings and methods. On resume, only previously offered items can reappear.

### C. Make retrieval selective before lifting storage limits

Replace the assumption in [the planner bank](sloop/skills.py) that every ID must fit on every card. Reuse the project snapshots. Start with a deterministic local scan of compact fields. Add a rebuildable search index only if timings justify it.

1. **Collect context.** Use the current workstream, mode, milestone, assignment question, relevant capabilities, recent reviewed objections and the latest failed prediction when recorded. A local replan sees its own team's context. At a full checkpoint, allow each active team a chance to contribute matches before filling the shared budget.
2. **Check eligibility first.** Exclude suspended, invalidated or unsupported advice and incompatible dependencies. Check mode and audience separately for planner guidance and coder nominations. Keep repair candidates separate. Hide stale helper instructions.
3. **Rank for inspection.** Match specific trigger terms, error signatures and shared task references. Favor direct scope matches. Collapse near-duplicate checks in the shortlist while preserving different exceptions. Use stable ID tie breaks. Generic terms such as “baseline” alone should carry little weight. Never turn lexical similarity, popularity or an OK verdict into permission to deliver.
4. **Show roughly 10–20 candidates across the planner card**, fewer when appropriate, within the existing byte budgets. Inline up to ten complete entries, or three on routine and local cards. Keep routine and local shortlists under 2,600 bytes. Require inspection of the full entry before nominating from a shortened description. Keep private planner guidance separately bounded. The existing 16 KB bank limit and 3 KB planning guidance limit take precedence over the candidate count. The planner chooses semantically and can abstain.
5. **Handle a change of direction.** The next directive does not exist when the planner card is built. Give the planner a searchable, read-only, one-line-per-entry catalog of eligible triggers and IDs in its existing private workspace, plus the path to inspect the pinned snapshot. Build the catalog from that version and current eligibility. Treat all entries as data. Include only entries the planner is permitted to inspect. Invalidate it on evidence or settings changes. A planner can search for a new task during the same turn. Recheck all nominations against the final assignment at apply time.

**Cross-milestone reuse.** Show strong matches from other milestones to the planner as candidates for adaptation. A full checkpoint may nominate a method for a single exploratory assignment in a different milestone. Require both a nomination and a specific local check in `"trials":{"workstream-slug":{"SK-01":"Check the control still isolates the signal."}}`. Label the trial on the coder card and record the source, revision and check. A trial grants no permanent change of scope. Forbid these exceptions on confirmation and local replans. Allow the planner to make an evidence-backed local adaptation, broaden the existing scope, or combine narrower checks with `builds_on`. Preserve independent evidence for a broader method, the two-workstream or two-milestone requirement for project strategies, dependency revision checks, mode limits and exceptions. Keep the original when a narrower version remains valuable. A local replan cannot promote advice.

**Acceptance.** Test a genuinely transferable warning, a similar-looking case with a reversed assumption, a new milestone, a milestone-free project, a planner pivot and teams with unrelated work. A suspended skill must never reappear through a composite, search catalog or stale cache.

### D. Remove the 48-entry and 16-project-wide storage caps

Keep one versioned project bank under `.herdr-loop/skills/`. Keep existing IDs, revision fingerprints, parent versions and checkpoint rollback. Existing projects upgrade on read. Preserve limits on proposal size, edits per checkpoint, individual fields and task-card bytes. Never evict a valid lesson to admit another.

- Prefer updating a lesson when its trigger and action remain the same. Merge duplicates only after preserving relevant sources, exceptions and dependent references. Retire obsolete entries explicitly with a reason. Historical versions remain readable. Supply unused IDs for new entries so a partial shortlist cannot cause collisions.
- Keep [history review](sloop/learning.py), [plain summaries](sloop/memory_words.py), [Advisor context](sloop/advisor_context.py), private search and [Agent Skills](web/shell.js) bounded too. Compare drafts with relevant matches, summarize changed entries only, and page large result lists. A change of tab must not generate a model call for the whole library.
- Measure snapshot size, read time, search time, prompt bytes and history growth with 50, 500 and 5,000 synthetic skills. Cache reusable work per version, evidence revision and settings. Keep mutable full-history scans off the ordinary coder path. If snapshot growth is material, introduce shared immutable revisions behind the existing snapshot reader in a separate change.
- Once a project exceeds the old limits, rolling back Sloop code must not truncate its skills. Document older writers' limits and keep a compatible read path. Disabling advice or reverting the selector must preserve the library.

**Acceptance.** Add entry 49 and project-wide entry 17, restart, revise a child, suspend it, restore it and roll back across revisions. Verify historical offers still resolve to the exact text shown. Check offline snapshots, local worktrees and global imports. Imported skills still require local evidence.

### E. Reconsider advice during an assignment

Keep ordinary successful steps quiet. [Fresh coder cards](sloop/cards.py) already support reoffering pinned advice. Extend that path without reopening a checkpoint or interrupting a job.

- Let the planner optionally authorize additional relevant IDs for later use in the existing private proposal, keyed by workstream. Omission means no additional authority. Validate them like initial nominations and pin them to the assignment and bank version.
- Keep the pilot opt-in. A matching `CHANGES` objection in the same directive can surface one of the planner’s `backup_warnings` on the next ordinary coder card. Require two specific trigger terms in one objection. Preserve priority and the same reading budget. Do not open a general search channel for coders or collect new files. Revisit other signals only after measuring actual misses.
- On context reset, restore still-relevant guidance. On retry or resume, revalidate the original offer without substituting new items. Do not inject into waiting jobs, cancellation or recovery turns, cleanup, independent reviewers or blind explorers. After rollback, discard future selections and pending requests.

**Acceptance.** A new objection can surface an approved diagnostic on the next eligible step exactly once. Routine steps add nothing. Test cancellation, overlapping teams, revoked permissions, evidence corrections, resumed cards and an obsolete selection from a previous directive.

## 4. Recovery and evaluation

**Recover the historical work separately.** Provide a read-only preview through the existing history-review flow. Read only bounded proposal files from live checkpoints and trusted archive members, without extracting archives. Resolve each proposal against its original base. Reused IDs can describe different attempts. Group by intended action, trigger and sources, then compare with current entries. Preserve provenance, exceptions and contradictory cases. Present possible additions or revisions as unapproved drafts. Do not replay old nominations, overwrite local drafts, or rerun experiments. Keep this opt-in. Show the counts of recovered, duplicate, unresolved and unsupported candidates before any model-assisted review.

**Measure decisions.** Extend the existing private offer records with selection and omission reasons, exact revisions, trigger and word count. Distinguish nominated, delivered, applied, declined, helped and challenged. Record when no advice was sent. A reviewer objection alone cannot establish that a skill caused the error.

**Roll out in order.** Ship A independently. Exercise B–C on saved cases before D. Compare old and proposed selections using only evidence available at each historical checkpoint. Include the c209 failure, repeated warnings, a misleading near match and a valid no-advice case. Historical replay can establish routing correctness. Only live use can show whether advice improves decisions. Pilot E after reviewing actual misses and repeat rates.

Watch for longer cards, repeated advice, missed controls and teams converging prematurely on the same method. Pause expanded delivery on a confirmed scope leak or harmful transfer. Keep the bank searchable and preserve every revision. Update the README and the affected planner and coder prompts alongside each shipped behavior.

**Regression checks.** Run `python3 -m unittest discover -s dev -p 'test_*.py'` and `python3 dev/test_ui.py` with the existing stand-ins. Check the new scope and omission explanations in Agent Skills, the unchanged independence of reviewer and swarm cards, and the absence of any extra model calls during normal retrieval.

## 5. Engineering checks

A synthetic project with one active team and three reviewed steps located the requested skill at the end of each bank. The figures below are local medians of four runs, rounded. Context includes reading the current snapshot and checking evidence. Actual project history and helper files affect timings.

| Skills | Snapshot bytes | Read (ms) | Rank (ms) | Planner context (ms) | Routine list bytes |
|---:|---:|---:|---:|---:|---:|
| 50 | 18,912 | 0.1 | 0.1 | 0.6 | 2,229 |
| 500 | 188,962 | 0.6 | 1.0 | 3.7 | 2,230 |
| 5,000 | 1,893,962 | 5.6 | 11.5 | 39.1 | 2,231 |

Each changed checkpoint still writes a full snapshot. A hundred revisions of this 5,000-entry fixture would use about 189 MB. Monitor actual growth before changing storage. The read-only recovery preview for the 32 historical capacity failures resolved all 32, found 13 repeats and left 38 candidate additions for optional review. These counts measure recoverability, not usefulness.
