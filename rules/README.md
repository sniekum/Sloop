# The agents' rules

These files are the judgment part of the agents' rulebook: how they write for you, how the planner weighs its reviewers, what each reviewer looks for, how the coder works, and when to ask you for help. Edit them freely.

- Each file becomes a section of `PROTOCOL.md`, the rulebook every agent reads (it's regenerated in each project's `.herdr-loop/`).
- **Changes apply from each agent's next task.** The loop notices the edit, rewrites `PROTOCOL.md`, and tells each agent to re-read it.
- Text inside `<!-- ... -->` is a note for you; the agents never see it.
- In `writing.md`, the quoted line at the top is the short reminder added to every task that asks an agent to write something for you.
- For one project only, use that project's `.herdr-loop/NOTES.md` instead (or tell the planner "from now on, ..."). Notes override these rules where the two conflict.
- The mechanics the loop depends on (marker lines, file formats, report sections) stay in `sloop/`.
- To keep your rules somewhere else, set `RULES_DIR` in `herdr_loop_config.py`.

| File | Section of the rulebook |
|---|---|
| `everyone.md` | Rules for every agent: evidence, and when to ask you |
| `writing.md` | Writing for the human: 3-tier inverted pyramid, running examples, and Structured Decision Briefs |
| `planner.md` | The planner's stance: direction, surfacing reviewer overrules/tensions, looming decisions, and parallelism |
| `coder.md` | How the coder works: two-failure zoom-out and Predict–Observe–Explain pre-registration |
| `bug-reviewer.md` | What the bug reviewer looks for: MUST FIX vs. SHOULD FIX and two-failure zoom-out |
| `science-reviewer.md` | What the science reviewer looks for: pre-registered prediction checks and independent certification |
| `claims.md` | What counts as a claim, curbing evidence clutter, and separating proposer from certifier (project record only) |
| `milestones.md` | How the planner treats milestones and ties findings to `"Done when"` criteria (project record only) |
| `objective-and-milestones.md` | How to write the scientific objective (including running examples) and milestones (project record only) |
| `reporter.md` | How the reporter builds the deck: findings-based story in categories with dividers, about 12–18 slides early on and 20–32 for a mature project, plus an optional Appendix (in the reporter's task card) |
| `slides-story.md` | How the reporter writes the story contract (`story.md`) and headlines-only storyline (`storyline.json`) before HTML |
| `slides-review.md` | Cold-read newcomer/operator probe questions and accuracy-review rubric for Overview Slides |
| `slides-lint.md` | Editable thresholds, allowed terms/acronyms, and AI-tell phrase lists for automatic slide and plain-language checks |
| `plain.md` | Prompts for plain-language Milestones/Claims/Evidence (writer, blind cold read, accuracy check) and lint-triggered request rewrites |
| `slides-kit.html` | The slides' building blocks (including `.poe`/`.surprise` and `.traj`), styled by `web/deck.css` |
| `THIRD_PARTY.md` | Licenses, copyrights, and adaptations for upstream skills and code used in the slides rules and checks |
| `cleanup.md` | How a code cleanup is done: what to remove, what to leave alone, and how the reviewers check it (in the planner's task card when it plans a cleanup, and in the cleanup's directive; not in the rulebook) |
| `setup.md` | How the model in the app's objective-and-milestones editor helps you set them up or change them |
