<!-- How a code cleanup is done. Not part of PROTOCOL.md: it goes into the planner's task card at the checkpoint
     that plans a cleanup, and into the cleanup's directive, which its coder and both reviewers read. The loop adds
     the mechanics: how thorough this cleanup is, its steps, the files the record cites, and the human's note. -->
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

**How to check it:**
- **Before the first change,** run the project's full test suite, including slow tests and any golden or ledger checks, and note the result. Run it again after each step: the same tests must pass.
- **Coder:** keep each commit to one kind of change (deletions, moves, merges, headers) so it can be reviewed quickly. In your report, list what you removed or moved and why that was safe, with rough line counts before and after.
- **Bug reviewer:** check that behavior didn't change. The tests pass before and after, nothing still imports or calls what was removed (search for every removed name), and moved code kept its callers working.
- **Science reviewer:** check that every claim's evidence still points to a file that exists, that no result, data or analysis changed, and that whatever was archived can be found again from `ARCHIVE.md` or the archive folder.
- **Done when** this cleanup's steps are used, or nothing valuable is left within its scope. Then report `STATUS: DIRECTIVE_DONE`.
