# Sloop UI & Product Design Principles

*(Reference for contributors and agents. Read this before proposing or making any UI, copy, or interaction changes to Sloop.)*

---

## 1. One Way to Do Everything

Every action should have **one obvious home**. Duplicating controls across tabs, cards, or menus creates visual noise and forces the user to wonder whether two buttons do slightly different things.

- **Agent management lives in `Workspace → Agents` — nowhere else.** `Reset context`, `Restart process`, terminal access, and typing holds belong in the selected agent's header in `Agents`. On `Command Center`, the `Teams` card is strictly a live status overview: clicking an agent row jumps to that agent in `Workspace → Agents`, with zero hover button clusters. Show only interactive research-loop agents (Planner and Teams) in `Agents` — keep headless reviewers like the Plan Critic and the background slide Reporter out of `Agents`, since you inspect critiques in `Evidence → Activity → Checkpoints` and steer slides in `Story → Slides`.
- **Model selection lives where its scope belongs.** Single-surface tools (**Project Brief**, **Research Advisor**, **Record Editor**, **Visualizations**, **Story / Evidence** plain-language writer/reviewer, and **Slides** writer/reviewer) place a compact paired `[Model | Effort]` dropdown inline right on that surface. Shared loop agent roles (**Planner**, **Plan Critic**, **Coder**, **Bug / code reviewer**, **Science reviewer**) live together in **Settings**, since each role applies across every team and run.
- **Scheduling lives in `Schedule`.** Don't duplicate scheduling forms, milestone `When done` buttons, or describe scheduling as a job of `Direct the Planner`.
- **Code and storage cleanups start in `Workspace → File Explorer`.** Its *Clean up the code…* button opens the cleanup's options (a cleanup Sloop suggests in `Requests` opens the same dialog), and *Clean up storage…* opens Project Storage (a disk alert's *Inspect* opens the same dialog).
- **Code & diff inspection lives in `Workspace → File Explorer` — nowhere else.** Non-image file links, commit links, and "View code" buttons on claims, experiments, and steps open directly in `File Explorer` (with relevant files and line ranges highlighted) rather than cramped text modals.
- **Loop steering goes to the Planner.** Don't put an agent-selector dropdown in `Direct the Planner` when non-planner messaging overlaps with `Research Advisor` (read-only Q&A) and `Agents` (live terminals).

---

## 2. Silence When Healthy; Flourishes Only for Important Alerts

Default UI should be **calm, typographic, and borderless**. Pills, colored borders, badges, and callout boxes lose all signal when routine healthy states wear them too.

**Rule of thumb:** Only add a badge, pill, color accent, or card when it alerts the user to something **important that would otherwise be obscured**.

- **Hide empty alert regions completely, and put active requests first.**
  - When anything needs the user, place `Requests` at the very top of `Command Center` — **above** `Project Brief`.
  - Hide `Requests` when nothing needs the user (never show an empty card saying *"Nothing needs you right now"*).
  - Hide `Run Health` unless there is an actual problem (`single-reviewed` steps, a team holding up a checkpoint, or a long-running turn ≥ 60m). Do not display routine healthy stats like `Dual-reviewed: 100%` or `First-pass OK: 37%`.
  - Explain a blocker and its action once in Requests. Mark a request that delays a checkpoint there. Keep independent warnings visible.
  - Show team assignments and current work first. Show each team’s agents inline. Keep job details and run statistics collapsed.
  - Hide the `Scheduled` triggers bar unless at least one trigger is active.
- **Suppress routine "all good" labels in the Research Feed.**
  - Do not put `Step done` pills on ordinary steps.
  - Do not repeat green `Bug reviewer: OK` / `Science reviewer: OK` on every step. Only display reviewer verdicts when a reviewer did **not** say OK (`asked for changes`, `off track`, `skipped`, `Single-reviewed`), so problems jump out immediately while scanning.
  - Style routine metadata (`Team 1`, `M1`, `2 new steps`, `read-only`) as plain quiet text or links — not bordered boxes or pills.
- **No decorative badges or accent stripes.** Avoid `live` pills, tab counts (`Agents (7)`), redundant `pre-registered` badges when a `Predicted` column is already visible, and colored accent bars on non-alert cards. Reserve yellow highlights and colored borders for genuine alerts, open requests, warnings, and scientific status distinctions in the Research Record.

---

## 3. Zero Internal Trivia, Zero Jargon, Minimal Friction

The interface is for a researcher steering science, not debugging the loop's internal state machine.

- **Keep the header clean.** Show project name, high-level status (`Running`, `Paused`, `Waiting for you`, `Review outage`), and primary controls (`Pause` · `Resume` · `Schedule` · `Stop` + `Search` · `Settings` · `Show in Finder`). The run's controls stay in place when the run is paused or stopped, greyed out when they can't act, so the header doesn't shift; `Resume` continues a paused or stopped run. Never clutter the header with internal trivia like `Plan P026, last checkpoint c25, checkpoints every 5 steps`.
- **Use plain human concepts, never internal loop jargon.**
  - Prefer *Command Center*, *Project Brief*, *Direct the Planner*, *Project instructions*, *Schedule*, *assignment/work*, and human team labels (*Team 1*, *Team 2* rather than `t1`, `t2`).
  - Avoid leaking internal words like *directive*, *sub-goal*, *standing orders*, or IDs like `new directive D003` into primary labels.
- **Cut redundant granularity.** Don't offer overlapping options in menus (e.g., `directive_done` is redundant once `step_done` and `next_checkpoint` exist).
- **Make routine actions one-click.** Only open a confirmation or input modal when an action is destructive (`Stop`, `Roll back`, `Restart process`, `Retire instruction`) or genuinely requires text (`Custom watchpoint…`). Routine actions like *Schedule → Run checkpoint after current steps* should execute in one click with a toast.
- **One look for each kind of control.** Every action in a bar (a tab's toolbar, a panel's header or footer, an agent's header) is a small bordered button (`button.tool`), all the same size, so nothing in a toolbar looks like a link while its neighbor looks like a button. Quiet text buttons are only for small actions on one item inside the content: an item's *Ask*, *Show more*, an instruction's *Revise* or *Retire*, `×`. The window's header keeps its two groups: the run's controls as buttons, the app's utilities (*Search*, *Settings*, *Export snapshot*, *Show in Finder*) as text.
- **Name an action by what it does.** When two buttons do similar work, the labels say how they differ (*Update 3 changed* next to *Rewrite all from scratch*, not *Update* next to *Rewrite all*).
- **Tuck secondary/rare tools away by default.** Keep the three latest events visible in Research Feed. Put reports and rollback inside expandable checkpoint entries. Keep retracted claims and secondary record browsers collapsed.

---

## 4. Synthesize for 10-Second Situational Awareness

Never force the user to parse raw logs, flattened text walls, or mechanical counters to figure out what is going on.

- **Command Center is for managing the research.** Show the quiet 1-line scientific objective, requests, current status, recent human decisions, independent strategic advice, objections, and teams. Link directly to the underlying Story chapter or Evidence record.
- **Story is for understanding the research.** Three lenses share one narrative backbone: **Progress** (default — newest chapter first, human check-in pivots, and expandable earlier research eras), **How it works** (scientific objective, 3-layer capability cards with embedded visuals, and Putting it together), and **Slides** (the presentation deck and storyline). Start at the newest chapter in Progress, reveal reports or measurements in place, and keep Story’s unread gaps independent of the Activity counter. Preview historical writing costs before using model quota.
- **Evidence is for verifying the research.** Three audit lenses: **Experiments** (step-grouped scientific comparisons with safe operational-check hiding), **Activity** (complete chronological audit trail and Checkpoints), and **Records** (specifications with objective drift detection, Claims, Hypotheses, Your decisions, Historical knowledge, and Earlier milestones when present).
- **Workspace ▾ holds live tools.** Tuck **Agents**, **Agent Skills**, **Visualizations**, and **File Explorer** into a compact right-side dropdown beside **Planner** and **Advisor** (showing `Workspace: <Tool>` when active, and excluding private tools from exported snapshots).
  - **Say each thing once:** no section restates another or the Teams panel.
  - Each part is its own panel with a gentle tint (Current status blue, Recent progress green, Sticking points amber, the rest neutral), so a long brief is easy to scan. The tints belong to the sections and never change with what's in them, so they aren't alerts.
  - Auto-refresh in the background after checkpoints, always display clearly **which model** generated it, and let the user switch concrete models inline right beside `Refresh`.
- **Give Planner and Advisor one shared drawer beside any tab.**
  - Make the distinction visible. Planner can direct work. Advisor provides read-only help. Switching preserves each draft and the current tab.
  - Keep the private transcript and action receipts above the composer. Signal unread replies on the Planner button and preserve the reader’s place when they scroll up.
  - Leave requests, completed-task handoffs, watchpoints and run health in Command Center above Current Status. Project Brief follows Current Status directly.
  - Instruct the planner to keep routine steering replies brief (2–4 lines, no boilerplate headers).
- **Maintain lasting constraints in Project instructions.** Route Add, Revise and Retire through the Planner. Show the exact saved wording from `## Human constraints` in `NOTEBOOK.md`, with the scope of each instruction (Always or Confirmation only). Honor existing `NOTES.md` in older projects.
- **Keep pending instructions in Agents.** Group identical one-off messages together, allow withdrawal per recipient and hide the section when the queue is empty.

---

## 5. Clear Separation of the Communication & Analysis Surfaces

Keep each surface's role unmistakable:

| Surface | Role | Can mutate loop/files? |
|---|---|---|
| **Research Advisor** (drawer) | Understand, explain with running examples, red-team claims/decisions, inspect dissent, draft optional messages or Visualization prompts | **No** (read-only, sandboxed, never blocks agents) |
| **Visualization** (tab) | Interactive data visualizations computed from real project files (`extract.py` → Plotly) and on-demand conceptual visual explainers | **No** (read-only on repo; sandboxed execution & iframe) |
| **File Explorer** (tab) | Read-only repository browser, syntax-highlighted code & commit diffs, bidirectional claim/experiment/step code traceability, and the project's lines of code and size on disk | **No** (read-only; its actions are *Clean up the code…*, which asks the loop for a cleanup that Team 1 does, and *Clean up storage…*, which deletes only Sloop's own files) |
| **Direct the Planner** (drawer) | Steer priorities, redirect workstreams, send durable team guidance (with action receipts) | **Yes** (via planner `actions.json`) |
| **Agents** (tab) | Live terminal inspection, direct typing intervention, `Reset context`, `Restart process` | **Yes** (direct PTY) |

- **Three core tabs organize the reading arc left to right:** `Command Center` (manage the research) → `Story` (understand the research: `Progress · How it works · Slides`) → `Evidence` (verify the research: `Experiments · Activity · Records`), with live workspace tools (`Agents`, `Agent Skills`, `Visualizations`, `File Explorer`) in the compact right-side `Workspace ▾` menu beside `Planner` and `Advisor`.

---

## 6. Pedagogy & Epistemic Rigor Without Clutter

- **Lead with the concept; keep the precise wording one click away without dropdown clutter.** The record is written by agents, for precision. Where a person reads it, show first the plain version a newcomer could answer basic questions from (what it says, why it matters, what backs it), checked by a second model, and offer a single `Plain | Original` toggle on the page rather than repeating per-item *In the team's words* disclosures everywhere. Never repeat status pill labels (`Supported`, `Met`, `Established`) at the start of reasons, and never let the plain version replace the record itself.
- **Avoid unnecessary jargon, and make every technical term effortlessly hoverable.** Prefer plain language whenever it is just as accurate; when technical terms are needed, surface instant 0 ms hover popovers (backed by `OBJECTIVE.md` `## Terms` > auto-harvested Project Brief & explained terms in `.herdr-loop/glossary.json` > built-in ML/research core terms) plus an on-demand **Explain** pill when highlighting (or Alt/Option-clicking) any unfamiliar term or phrase, which caches the explanation for instant future hovers. Use the same instant hover popover (`data-tip`) for provenance badges and status glyphs instead of slow native `title` tooltips.
- **Make scientific rigor visible where it matters** (in Research Record & Experiments): Predict → Observe → Explain comparisons, meaningful provenance badges (`pre-registered`, `independently reviewed`, `replicated` — with instant hover definitions), quiet checklist glyphs (never `"no mark yet"` pills), and direct Code/Visualization links.
- **Fail closed on safety & oversight.** Never silently auto-approve crashed/missing reviews; surface diagnostics and require an explicit human choice if proceeding single-reviewed.
- **Structure human questions for fast, calibrated decisions:** clear crux, concrete options with trade-offs, and an explicit recommendation (rendered as clickable option cards).

---

## 7. Pre-Change Sanity Checklist

Before adding or keeping **any** UI element, ask:

1. **Is there already another place to do this?** If yes, put it in one place only.
2. **Does this pill/badge/border alert the user to something important that would otherwise be obscured?** If it just says "everything is normal", remove it.
3. **Is this internal loop trivia (`P026`, `D003`, `every 5 steps`)?** If the user doesn't make decisions from it, drop it.
4. **If this panel is empty or healthy, can it stay hidden or collapsed?** Default to hidden/collapsed.
5. **Can this be one click instead of a form or modal?** Prefer one-click for non-destructive actions.
6. **Will a returning user understand the state in 10 seconds without reading raw text blobs?** Synthesize, lead with the takeaway, and fold details.
