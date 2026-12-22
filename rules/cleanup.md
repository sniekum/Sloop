<!-- Shared by the checkpoint refactor and the single-team cleanup directive. -->
**What a cleanup is for.** Make the code easier for a newcomer, and for the agents, to read and change, **without changing what it computes**. A cleanup adds no features and runs no new experiments.

**What to do, most valuable first:**
1. **Delete code nothing uses:** modules nothing imports or runs, functions nothing calls, commented-out blocks, stray scripts. Git keeps the history.
2. **Retire superseded versions.** When a newer version of a module or script is the one in use (`_v2`, `_new`, a dated copy), remove the old one.
3. **Archive finished one-off experiments.** Code that only produced results for finished milestones, and that nothing else uses, leaves the main code. Follow the project's own convention if it has one (a `legacy/` or `archive/` folder, say). Otherwise delete it and add a line to `ARCHIVE.md` at the top of the repository: what it was, and the commit to check out to run it again.
4. **Archive old process notes.** Plans, reviews and handoffs about finished work move to an archive folder. Keep what a newcomer needs: the README, how to run things, the decisions still in force.
5. **Make each file say what it does.** A module's opening comment says in plain words what the code does and how to use it. Protocol history (amendments, revision numbers, review ids) belongs in the decision records, not there.
6. **Thorough cleanups only:** move code repeated across experiments into shared modules, and split very large files (thousands of lines) along clear seams. Update every caller, and keep an old import path working where scripts or the record still use it.

**What to leave alone:**
- **Files a live claim cites as evidence** (the directive lists them): same place, same name.
- **Results and data:** result files, logs, model checkpoints and datasets stay untouched. A cleanup changes code and notes, never evidence.
- **Work in progress:** code that another team is changing, or that an active milestone's experiments still run.
- **Behavior:** the same inputs give the same outputs. If you find a bug, report it under `## For the team` instead of fixing it inside the cleanup.

**When the task card says Refactor**

- The planner acts as lead architect. Use the notebook, current research plan, earlier cleanup reports and independent inspections. Decide which changes are worth doing. Specify interfaces before assigning callers. Keep related changes together. Order dependencies in waves and list the files each team owns. Preserve scripts, tests and reproduction paths for current work. Leave uncertain deletions alone.
- During inspection, stay read-only. The lead engineer establishes a bounded behavioral verification baseline (fast unit/integration tests, import/CLI checks, and small deterministic golden checks—not multi-hour full-model or experiment runs). Document what ran, any excluded heavy suites (and why), environment gaps, missing data, and skipped checks. Never claim a pass based on a completion file alone.
- As an engineer, work only on your current assignment. Check each deletion against callers, entry points, configuration and reproduction instructions. Use focused tests for each change. Keep commits small. Report unfinished work, problems and evidence. Leave merging to Sloop.
- As correctness reviewer, independently check the diff and test evidence. Trace removed names and compatibility imports. Check that every cited file remains in place, results and data are unchanged, archived code can be reproduced, and the same inputs produce the same outputs.
- As architecture reviewer, compare the new design with the old one. Look for duplication, accidental coupling, misleading names, unnecessary abstractions and broken module boundaries. Give specific reasons for accepting or requesting changes. Keep optional polish separate.
- After integration, the lead engineer re-runs the exact verification baseline suite recorded during inspection. Both reviewers inspect the combined change, interactions between teams, test coverage, behavior and outstanding risks against that baseline (do not reject for documented exclusions of multi-hour experiment suites, or for pre-existing baseline failures the human explicitly accepted—enforce zero new regressions). Request changes on regressions or missing evidence. A step limit never implies approval.

**For a single-team cleanup outside refactor mode**
- **Before the first change,** run a bounded behavioral verification suite (fast unit/integration tests plus small deterministic golden or ledger checks—skipping multi-hour model/experiment runs unless asked, and noting what was run and what was excluded). Run the same checks again after each step: the same tests must pass.
- **Coder:** keep each commit to one kind of change (deletions, moves, merges, headers) so it can be reviewed quickly. In your report, list what you removed or moved and why that was safe, with rough line counts before and after.
- **Bug reviewer:** check that behavior didn't change. The tests pass before and after, nothing still imports or calls what was removed (search for every removed name), and moved code kept its callers working.
- **Science reviewer:** check that every claim's evidence still points to a file that exists, that no result, data or analysis changed, and that whatever was archived can be found again from `ARCHIVE.md` or the archive folder.
- **Done when** this cleanup's steps are used, or nothing valuable is left within its scope. Then report `STATUS: DIRECTIVE_DONE`.
