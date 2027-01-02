# Sloop

**Sloop coordinates teams of coding agents for scientific research.** Start with a scientific question or an optimization target. A planner assigns work to teams, coders run experiments, and separate reviewers check the implementation and the science. You can follow the evidence from a one-sentence update down to a measurement, a review, or a code change.

[Install](#install) · [Start a project](#add-a-project-and-start-a-run) · [Find a feature](#where-to-look) · [Steer a run](#direct-the-planner) · [Check the evidence](#research) · [How the loop works](#how-the-loop-works) · [Terminal commands](#from-a-terminal) · [File reference](#files)

## Why Sloop

Suppose you ask an agent to make a model faster without losing accuracy. By morning it has tried 30 configurations. Which ones beat the baseline on the same workload? Did the fastest one drop difficult examples? What did the team rule out, and is the best candidate ready for a held-out test?

Sloop keeps the work and the decisions together. **Overview** shows what is happening now, recent progress, sticking points, and what to do next. **Story** explains how the research progressed over time (`Progress`), how the system works (`How it works`), and the presentation deck (`Slides`). **Evidence** lets you verify every comparison (`Experiments`), chronological event (`Activity`), and formal ledger (`Records`). **Agent Skills**, **Visualizations**, **File Explorer**, and **Agents** sit inline beside them, with **Planner** and **Advisor** on the right.

![Reading a Timeline chapter with a reviewer objection and three linked reports](screenshots/timeline.png)

*An example Timeline chapter from a simulated project. Open the review or the original reports to check why a result was set aside.*

## What it does

- **Run one task or a longer investigation.** Start from a prompt, import an existing project, or outline your approach and the evidence you need. Pause for an answer after each assignment or let the planner keep iterating within your limits.
- **Test ideas in parallel.** The planner can split a question across teams. For competing solutions to the same problem, authorize a swarm to propose, build, and compare alternatives.
- **Review the plan and the work.** A Plan Critic checks selected plans before teams start. Bug and Science reviewers independently check each research step. Exploration encourages quick tests on development data. Confirmation requires stronger evidence for a frozen candidate.
- **Follow the reasoning.** Inspect predictions, results, competing explanations, and decisions. The planner can reuse lessons from earlier work and connect findings across studies.
- **Stay in control.** Answer a question, set a watchpoint, redirect a team, inspect its terminal, or roll the project back to a Git checkpoint. Generate slides and interactive visualizations or share an offline snapshot.

### Where to look

| If you want to… | Open |
|---|---|
| Answer a question or check independent strategic advice | [Overview](#overview) |
| Catch up on an overnight run | [Story](#timeline) → Progress |
| Understand the method, capabilities, and conclusions | [Story](#research) → How it works |
| Explain the project to a collaborator | [Story](#overview-slides) → Slides |
| Check a prediction, comparison, or objection | [Evidence](#research) → Experiments or Activity |
| Audit specifications, claims, hypotheses, or decisions | [Evidence](#research) → Records |
| See what agents have learned to do or avoid | [Agent Skills](#agent-skills) |
| Plot results or illustrate how a method works | [Visualizations](#visualization) |
| Inspect changes, refactor code, or free disk space | [File Explorer](#file-explorer) |
| Inspect a live terminal or handle a permission prompt | [Agents](#agents) |

Open the [Planner](#direct-the-planner) or [Advisor](#research-advisor) beside any tab.

Sloop runs on your machine. [herdr](https://herdr.dev) manages the interactive agent sessions. The agents use your signed-in command-line tools and their model providers. Research, summaries, reviews, and other model calls use your accounts and may incur charges.

## Install

### Requirements

- macOS or Linux, Python 3.9 or later, and [herdr](https://herdr.dev). The desktop installer can install herdr. The Mac app bundle, Apple Reminders remote, and macOS sandbox protections are platform-specific.
- At least one supported CLI installed, on your `PATH`, and signed in — `agy` (Antigravity), `codex` (Codex CLI), or `claude` (Claude Code). The default roles use all three. The start screen reports missing tools and available fallbacks. Separate roles can use the same provider.
- Git for branches, parallel worktrees, checkpoint tags, and rollback. A folder without Git can run one team. A new repository needs a first commit and a branch for parallel work.
- Optional Chrome or Chromium for rendered reviews of slides and visualizations. Without a usable browser, the reviewer has less information about layout.

### Steps

```sh
git clone https://github.com/sniekum/Sloop.git ~/tools/Sloop
cd ~/tools/Sloop
sh install_app.sh
```

The installer creates a private Python environment with [pywebview](https://pywebview.flowrl.com), installs `~/.local/bin/sloop`, and on macOS adds `~/Applications/Sloop.app`. Launch the app from Spotlight or run `~/.local/bin/sloop`. Rerun the installer if you move the checkout or change the terminal `PATH` that the Mac app should use.

To use a browser without the desktop installer, install herdr and the agent CLIs first. Run `python3 herdr_loop.py app --browser` from the Sloop checkout and keep that process running.

**Before the first run**, review [settings and permissions](#settings-and-models). Sloop works with built-in defaults. The optional [example configuration](herdr_loop_config.example.py) enables automatic actions and suppresses some CLI approval prompts. Review its `AGENT_ARGS` before using it. This command copies it only if you have no local configuration. Git ignores the local file.

```sh
test -e herdr_loop_config.py || cp herdr_loop_config.example.py herdr_loop_config.py
```

Use a project you trust. Sloop can add project and worktree folders to Antigravity’s trusted folders and answer its folder trust prompt. It disables the Codex startup update check for unattended sessions. Check your CLI versions separately.

### herdr versions

[herdr-tested.json](herdr-tested.json) records the tested version, protocol, and release checksums. The installer offers to install that version in `~/.local/bin` if herdr is missing. You can also run `sh install_herdr.sh`. An existing installation stays in place.

Sloop reports version mismatches and a server that needs restarting. If a CLI update changes how herdr detects the end of a turn, run `python3 dev/test_herdr.py`. It checks a private herdr server and starts agent sessions in a test directory. Add `--turn claude`, `--turn codex`, or `--turn agy` to send a short test prompt. Maintainers can use `--record` after a successful compatibility check.

### Updating Sloop

**If your project has earlier milestones**, keep the earlier controller available until you have [reviewed and converted the record](#bringing-forward-projects-with-earlier-milestones). You can read existing work immediately. Starting or resuming the new planner requires that review. Finish outstanding jobs and settle pending edits with the earlier controller first.

A running project has its own controller process. Use **Stop run → Stop after current turns** and wait for it to exit. From a clean Sloop checkout, run `git pull --ff-only` and reopen the app. After any required conversion, **Resume run** continues with the same project and history.

## Using Sloop

### Add a project and start a run

Choose **Add a project** in the sidebar and select the folder where the agents should work. A clean Git checkout with a first commit is a good starting point. Agents can see and may commit existing changes. Keep credentials and any genuinely sealed evaluation data outside their reach.

**Start with a question.** In a fresh project, enter a request in Overview. Give the planner a goal, a comparison, any limits, and a way to tell when you want an answer.

> Find a faster configuration for this model on the development set. Compare throughput with the current baseline on the same GPU. Keep validation accuracy within one percentage point of baseline. Spend at most four GPU-hours, leave the final test set untouched, and report the best trade-off.

Or start with an open question such as *Which examples does this model get wrong most often, and what do those failures have in common?*

Choose **Create project** to save the objective. In a Git project, Sloop commits `research/OBJECTIVE.md` on the selected branch. Overview shows **Ready to start**. You can review the record or close Sloop and return later. No research agents launch during setup.

When you're ready, choose **Run behavior**, check **More options**, and press **Start** in the header. More options includes the branch, reference documents, checkpoint interval, agent name prefix, and learning from completed reviews when available. Keep secrets out of the request.

**Describe the approach.** You can draft, import, or write the [project record](#setting-up-the-record). The objective is enough to start. If the method has several parts, give each one a technical capability. You can edit these later under **Research → Project details**.

**Continue an existing run.** Choose **Resume run** to pick up saved progress. **Start a new run instead** archives the previous run and starts a new planner and teams. Reopening the app reconnects to a controller that is still running.

At the first checkpoint, **c00**, reviewers inspect the project and prior work, the planner drafts initial assignments, and the Plan Critic can challenge them. An existing project may also offer [Learn from previous research](#learn-from-previous-research), a separate review for reusable lessons.

### Choose when to check in

| Run behavior | What happens |
|---|---|
| **One task at a time** | The planner works through as many steps and checkpoints as needed to answer the assignment, then hands back the result, limitations, and possible next steps. |
| **Keep iterating** | The default for new runs. The planner pursues follow-ups within the goal and permissions. It can still hand control back when authorized work runs out. |

During a run, change this with **Schedule → Pause after each task**. Changing the setting leaves an already paused run paused.

At a check-in, ask the planner a follow-up without starting more work, give it a new assignment, or press **Resume** to replan from the suggested next step. If a message leaves the run paused, **Start this task** lets you explicitly start the proposed work. A task can end with a negative or inconclusive answer.

Finishing one assignment can leave the overall objective open. When the planner believes it has an answer, it checks in, including in No-ask mode. **Conclude project** is available after outstanding changes and jobs resolve. You can conclude with a negative or inconclusive answer. Ending the run grants no scientific sign-off.

### No-ask mode

With questions enabled, **Settings → Autonomy & check-in frequency** controls how often agents consult you. High autonomy is the default and reserves questions for major decisions, changes of scope, and hard blockers.

Turn on **No-ask** in the project header to let agents resolve research questions using their best judgment. It applies to every team, survives restarts and new runs in that project, and sends pending agent questions back to their authors to decide. Turn it off to restore your usual autonomy setting.

**No-ask and run behavior are independent.** For a single unattended sweep, use No-ask with One task at a time. For ongoing follow-ups, pair it with Keep iterating. You can still steer the planner. Existing budgets, permissions, review requirements, and human instructions apply. Terminal prompts, review outages, and execution errors can still require you.

### Stopping, resuming and quitting

| Action | Effect |
|---|---|
| **Pause** | Hold work after current turns. The controller stays available and you can talk to the agents. |
| **Schedule** | Toggle **Pause after each task**, request a checkpoint, pause after the next step or checkpoint, get a notification, or add a custom watchpoint. |
| **Stop run → Stop after current turns** | Wait for active turns to finish, then exit the controller. Use this before an upgrade. |
| **Stop immediately** or **Stop now** | Exit the controller without waiting for active turns. Interactive agents can keep working in herdr. |
| **Resume** or **Resume run** | Continue a paused run or restart its controller. Sloop checks saved reports and waits for active agents before sending more work. |
| **Quit the app** | Close the window and app process. Running project controllers continue in the background. |
| **Close a project in the sidebar** | Stop its active controller after current turns and move the project to **Recently closed**. Its files remain in place. |

**Pausing or stopping Sloop does not cancel external jobs.** A cluster job or paid API request can continue consuming resources. Check the job itself before assuming it stopped. After an interruption, the coder can continue an unfinished step using its task card, commits, working files, and experiment log. A replacement session only has the context Sloop can recover.

**Cancel generation** in Overview Slides, Research Record, or Visualization stops that writing job independently. Canceling slides also clears queued updates. A running controller can keep generating slides and record summaries after you quit the app. App-owned jobs stop on quit. On reopening, eligible slide and plain-language jobs can resume from saved progress for up to 24 hours and three automatic restarts. Retry an interrupted Visualization manually. Earlier versions remain available.

### Overview

Start here after a long run. Check **Requests**, then read **Project Brief** (opening with **Currently running**) to see what is active and decide which evidence to inspect.

| Area | What to look for |
|---|---|
| **Requests** | Questions, terminal prompts, review outages, fired triggers, team errors, and cleanup suggestions. |
| **Project Brief** | Opens with **Currently running** (what the teams are actively executing right now; refreshes automatically whenever new work starts, on its timer, or independently via **↻**), followed by **Recent progress**, **Sticking points & tensions**, and **What should we do next?** (pairing the Planner’s recommendation with the Brief writer’s independent assessment and **What would change our mind**). |
| **Teams** | See each team’s assignment, what it aims to learn, and what it’s doing now. Click an agent to open its terminal. Expand **Job details** to inspect a monitored job. **Run statistics** shows timing and review counts. |
| **Run health** | Look for review gaps, long turns, stalled checkpoints, repeated preparation, and storage warnings. If a request is holding up a checkpoint, the request itself says so. Click **Waiting for you** in the header to jump to Requests. |

The Project Brief is a read-only synthesis. Sloop gives the writer a shortlist of evidence, including counterexamples, corrected results, and disagreements. The writer weighs the original question and standard of proof against the adopted plan at every research checkpoint, including check-ins. Significant new reviews, corrections and scientific requests can trigger a shorter reassessment between checkpoints. Both use the Brief model and count toward its usage. Switch off automatic updates in Settings to use **Refresh** manually. **Currently running** updates independently whenever new work starts, on its own timer (**Currently running refresh interval (minutes)** in Settings, 0 for manual only), or via its **↻** button.

If a new review arrives, **Earlier assessment** shows the last comparison with its date and the new review above it. It's read-only. Sloop hides it if the assignment, instructions or underlying evidence change. A reassessment can run while Sloop writes longer research summaries.

**Discuss with Advisor** brings the Planner’s recommendation and the writer’s assessment into a follow-up. When the writer suggests a change, **Edit in Planner** opens the draft for you to review and send. Advice never starts a task or changes the plan by itself. Sloop withdraws outdated drafts even with automatic updates off. Your edits stay in Planner. Check the reason before choosing **Keep as my own draft** and sending it yourself.

**Responding to a request**

- For an agent question, select an option to fill in your reply, edit it, and press **Send answer**. **Ask a follow-up** keeps the question open. You can inspect the original wording when Sloop has simplified a question. Your answer becomes a recorded decision.
- For a terminal prompt, use the displayed menu options or open the terminal. Sloop rechecks the menu before sending a selection.
- For a failed step or checkpoint review, inspect the report or terminal, then retry or restart the reviewer. **Proceed single-reviewed once** explicitly accepts a gap for that review. Sloop flags it in run health and the feed. The advisory [Plan Critic](#independent-plan-review) has a different failure policy.
- For an error or storage warning, inspect the affected team or files before resuming.

Use **Schedule → Custom watchpoint…** for an action tied to a condition, such as “pause when a candidate meets both speed and accuracy targets.” An agent must report the condition met with evidence. Watchpoints depend on those reports. Use the active triggers above Current Status to cancel one. On macOS, the optional [phone remote](#from-your-phone) lets you respond to requests away from your desk.

### Direct the Planner

Click **Planner** beside **Advisor** on any tab. Both use the right side of the window. Switch between them without losing either draft. Drag the divider to change their shared width and double-click it to reset. With the divider focused, use the arrow keys to resize or Enter to reset.

**Planner messages can change the work.** For example, “Have Team 2 check whether the speedup survives a fixed batch size. Keep Team 1 on accuracy.” The transcript shows replies and the actions taken or queued. A blue dot indicates an unread reply. Enter sends, Shift+Enter inserts a line, and ↑ in an empty box recalls an earlier message. Scroll up for history or use **Latest** to return to the newest reply.

If you change direction during a background job, **Teams** shows the proposed change. The original assignment still governs collection and review. Once the result is reviewed, the planner reconsiders the next step using the latest instructions and evidence.

Use **Project instructions** for constraints that should survive a new assignment. **Add instruction…**, **Revise**, and **Retire** let you ask the planner to maintain them in dedicated `.herdr-loop/INSTRUCTIONS.md` (read-only during checkpoints; older projects storing `## Human constraints` in `NOTEBOOK.md` migrate automatically). Check **Read exact wording** for the saved text. **Always** applies across both modes. **Confirmation only** applies during formal validation. Find one-off messages under **Agents → Pending instructions**.

Answering a Planner question guides the current assignment. Sloop records the answer separately from your standing instructions. If standing instructions change unexpectedly during planning, **Review instructions** shows the exact diff in **Overview** with one-click **Restore & resume** and **Accept change & resume** (or **Approve addition & resume** for a pure addition), plus **Direct the Planner**. Sloop rechecks the plan before work continues.

### Research Advisor

Use **Advisor** for questions about the project. For example, “What evidence would distinguish a real speedup from a change in the workload?” Choose **Plain** for a conceptual explanation or **Technical** for equations, metrics, and code details.

- Select text or use **Ask** or **Ask Advisor** on a claim, experiment, request, file, slide, or feed entry to attach it to the question.
- Ask what the teams are doing. The Advisor gets a fresh guide to saved plans, task cards, reviews, handoffs, job markers, and available lessons on each question. Work in progress can be ahead of that record.
- For questions like “Why is Team 2 stuck?”, the Advisor can request recent terminal output from the running project’s planner, coders and interactive reviewers. You don’t need to attach anything. The reply identifies each terminal consulted and when Sloop read it. Treat these observations as provisional. A line saying a test started doesn’t establish that it passed.
- The Advisor can draft a planner message, a slide change, or a Visualization request. Review or edit it before sending. The Advisor itself has no loop controls.
- Choose a model in the panel header. The app saves conversations per project. **New** starts a separate conversation. Switching models can share the existing conversation with the new provider.

**Terminal access is on by default.** To turn it off across projects, uncheck **Settings → Loop & automation → Allow the Advisor to read agent terminals**. The Advisor can request up to three excerpts per question, each limited to 200 lines and 12,000 characters. Asking for more from one agent goes further back in the same snapshot. The lookup cannot type, interrupt work, or read private swarm sessions. It needs a running controller. A stopped run still has its saved files.

Each lookup sends an excerpt to the selected Advisor model and uses an extra model turn. Sloop masks common credentials, but output may still contain sensitive information. Sloop saves the answer and source times in the chat. The CLI or provider may retain the excerpt, and the answer may quote it.

Sloop requests read-only access for Advisor calls. On macOS with `sandbox-exec`, it also denies writes under the project directory. On other systems it relies on the provider tools and their settings. See [Protecting files and data](#protecting-files-and-data).

### Timeline

**Story** opens at the latest chapter. **Project history** lists eras with the newest first. Select an era title to read its overview or use the arrow beside it to browse its chapters without losing your place. Chapters run in reading order, so **Next chapter** takes you forward in time. **Catch up** opens the first unread chapter. **Mark chapter as read** marks only the events in that chapter on this device. **Catch up** still finds earlier gaps. Jumping straight to **Latest** keeps your place in unread work.

Published steps and checkpoints appear immediately. **Progress** connects a team’s earlier work and public assignment to the results. A new era explains why the project took that direction. The usual post-checkpoint summary job can write and independently review passages from the two most recent groups of up to ten reports. **Summarize recent activity** uses the configured writer and reviewer on that same small window. Earlier work stays available as dated reports. Select a step beneath a paragraph to read its assignment, measurements and reviews in the chapter. Search and experiment cards open the same step. **How it works** dates each capability by its latest linked published step, including shared work.

**Update reading history** previews up to 100 published entries at a time. Select a starting batch and a final entry, then choose Story alone or Story and Experiments. The preview shows the models, source size, review gaps, expected calls and an estimate with revisions. Opening Timeline or previewing a range uses no model quota. Starting the update sends the selected evidence and project context to those models. It leaves experiments and scientific records untouched.

Each finished batch is saved independently. If you cancel, restart Sloop or a live summary takes priority, open the preview again. It shows the last update’s model turns, approvals and remaining work. **Preview retry** selects a failed Story batch. The updater skips unchanged approved material and leaves comparison groups that cross the selection boundary alone. A failed review keeps the original reports available. **Earlier wording**, when available, lets you compare the previous approved version and restore it if the sources still match.

To connect older comparisons to system components, choose **Update reading history → Review links to Research**. Inspect why each link was suggested and save the ones that help explain the method. These links are local reading aids. They use no model calls, leave the original assignment intact and confer no scientific approval.

**Experiments** shows the complete registry, including early tests. Use **Scouting or no question** to find work outside the outline.

**All activity** lists events newest first. Search the reports and review objections or narrow the list to issues. Use **Show older** and **Show newer** to page through history. Search can take you directly to an old step or checkpoint. Select **Filter** to narrow the results by team, entry type, or milestone. **Mark all as read** clears the activity count and dots independently of your Story position.

- Select a published step to open the same report inside Story. **Return to All activity** brings you back to the index. Displaced steps retain their dated records. Open a report for the assignment, predictions, measurements, review objections and commits. Follow a commit or **View step code** into File Explorer.
- Select **Checkpoints** to see checkpoints and rollbacks. Expand a checkpoint for the planner’s decision, reviewer verdicts, Plan Critic objections, assignments, merge notes, and record changes. For the current run’s 20 most recent checkpoints, Sloop also links available reports and offers rollback where the checkpoint, run and Git tag still agree. **Rolled back** marks earlier work outside the current history. Select **Checkpoints** again to return to recent events.
- Swarm rounds, questions, answers, and decisions have their own entries.
- When evaluating a prediction, distinguish the expectation in the assignment at launch, the prediction the coder reported with the result, and the planner’s later explanation. Only the first is known to have been in that assignment before the step.

### Overview Slides

The deck introduces the scientific objective and any outlined capabilities, explains the experiments and findings, and closes with the current evidence and next test. Without milestones, it groups experiments by question or workstream.

| Control | When to use it |
|---|---|
| **Generate slides** | Create the first deck from the project record. |
| **Update** | Incorporate new work into the latest deck, including while the loop is stopped. The reporter changes only affected slides. If nothing relevant changed, Sloop keeps the current version. |
| **Regenerate** | Rebuild the entire deck and its story. Use this for old Markdown decks or duplicate slide IDs. |
| **Ask for a change…** | Give the reporter a specific request, such as “Show the accuracy trade-off next to throughput.” |
| **Storyline** and **Edit story** | Read the headlines in order, jump to a slide, or edit the audience, main argument, examples, and terminology in `story.md`. |
| **Compare** | See a changed slide beside the previous version and inspect the text changes. |

After checkpoints, automatic updates normally wait up to 15 minutes for refreshed Research Record summaries. The reporter prepares a story and headlines, then builds the deck. Sloop checks structure, numbers, citations, and wording. A separate reviewer can read the deck without project context, check it against the record, and inspect rendered slides when a browser is available. Incremental updates focus visual review on changed pages. Inspect any remaining warnings in the deck.

Use **Explore in Research** to go from a saved slide to the related system part or question. **Follow the experiment** leads to linked evidence when available. **Return to Overview Slides** takes you back to that version and position. If there is no reliable chapter match, use **Research overview**.

Open **Models** in the toolbar to pick the writer and reviewer. **Export HTML** saves a standalone deck. Storyline also offers an export with a **Check yourself** quiz. Use **Print / PDF** to print through your browser. The live deck and versions are under `.herdr-loop/slides/`. The copy in `research/slides/` reflects the most recent checkpoint that saved it.

### Research

Use the record to answer *What do we know, how do we know it, and what is still disputed?* Start with the scientific objective and follow the system components in order. For the order of events, use [Timeline](#timeline).

Select an assignment in **Current focus** or a source on a claim to read it in place. Select it again to close it. Use the path above a question to move up to its parent or the Research overview. When you follow a link to related evidence, **Return to…** restores your previous view, including filters and reading position.

- **Research** starts with the scientific objective and the method. Follow the capability chapters in the same order as Slides. Each chapter explains the current approach, how it evolved, the evidence against it, and what to try next. A link to Timeline returns you to the original comparison. **Putting it together** covers the whole system and findings that cut across chapters.
- **Project details** holds the editable objective, technical specifications, decisions and earlier milestones. The planner’s current strategy is in **Direct the Planner**.

**All records** opens the complete claim and hypothesis lists. Older questions remain available under the related chapter or the end-to-end account. A link to a capability indicates relevance. Verification requires an independent assessment.

#### Organize an existing project

Existing Knowledge remains readable. In **Research**, choose **Organize existing research** to have the configured writer propose questions and links from the record. The preview uses one model call. Discard it freely. To save it, pause or stop the run, let active turns finish and ensure the research record has no uncommitted changes. Saving makes a local commit to `research/knowledge.jsonl` and keeps the original evidence intact.

Already have questions? Choose **Review suggested links** in Research. The writer uses one call to suggest system parts and up to three key comparisons per question. Review the additions and removals, then discard the preview or choose **Save links** under the same conditions as saving an outline. This preserves titles, evidence and revision history. You can skip this step and browse the existing outline immediately. Opening Research does not start a model call.

Choose **Update chapters** to write and independently review missing or outdated chapter summaries. **Research summaries** lets you select the writer and reviewer. With automatic summaries on, Sloop refreshes changed chapters after checkpoints. The planner maintains question titles and links. A separate writer explains the results. The Project Brief and Overview Slides can reuse these reviewed answers.

At each regular checkpoint, science reviewers revisit up to two earlier claims with corrections. Each reviewer checks claims proposed by someone else. A corrected measurement counts toward a supported claim only after it is linked to the claim and independently reviewed. Updating the written summary cannot clear this check.

#### Follow a claim to its evidence

From a capability chapter, expand experiments or supporting evidence to inspect the original runs. Use **All records → All claims** to search the whole project. Claims link to source files, commits and measured results.

**All claims** lists every current claim once, including claims outside the short summary. Sort by date or filter by milestone, text or review status. Disputes and pending proposals are visible above the list. Withdrawn claims remain accessible in their own history. Project-wide claims appear alongside earlier milestone evidence.

Open a claim’s **Evidence & history** to inspect the experiments, files, commits and review decisions behind it. **Challenge this claim** lets you contest it and tell the planner why. **View code** and **Visualize evidence** open the relevant tools.

| Badge | What it records |
|---|---|
| **Pre-registered** | A qualifying confirmation prediction has evidence of registration before observation. Sloop checks the registration record or a science reviewer’s verification of external registration. |
| **Independently reviewed** | An agent other than the proposer marked the claim supported. Read the current status as well as the review history. |
| **Replicated** | Science explicitly identified a concordant repeat in two current experiments with distinct result histories. A corrected version of one experiment cannot count as its own repeat. |

Only the science reviewer can mark a claim supported or refuted, and it cannot certify its own proposal. A development claim can be supported within its stated scope. Read the mode and evaluation conditions before treating it as held-out evidence.

#### Compare experiments

1. Open **Evidence → Experiments**. Use **Key evidence** for cited or designated results, or filter by milestone, hypothesis, team, mode, kind, registration or search text. When only some runs match, choose **Show full comparison** to see the others alongside the marked matches. **Back** restores your filters.
2. **Explain this experiment** asks the Research Advisor about the selected test, comparison or individual run in a new conversation. It uses your configured model. Ask follow-up questions there or open an editable visualization draft. You decide whether to generate the chart. **Write reviewed summary** creates a short account for the card through the usual writer and reviewer. Expand **Run details and original evidence** for the predictions, measurements, linked claims, commit and files.
3. Read paired measures and required limits together. Larger groups open with selected measurements. Expand the table for all methods. A shortcut can score highly on one measure by failing another. Where ranking conditions are missing, Sloop shows the measurements without choosing a winner. Check any disputed or unreviewed result alongside the matched baseline. A development result stays exploratory even when both reviewers agree.
4. Switch to **Table**, sort by a metric, and select two runs to see the differences, including **B − A** for shared numeric metrics. The comparison uses recorded data and requires no model call.
5. Follow the evidence back to the code, or ask the Advisor about an unexpected difference.

**Plain-language summaries** are separate from the source record. Automatic updates prioritize changed entries and cover up to 20 recent or key experiment groups per refresh. The summary reviewer checks clarity and fidelity to the source, with a revision pass for flagged text. Use the controls in Experiments to summarize older groups or individual runs. The record toolbar also lets you update changed text, rewrite a milestone or the whole record, choose the writer and reviewer, or cancel generation. Check original wording for exact qualifications.

#### Hypotheses and Knowledge

Open **Hypotheses** under **Browse all records**.

**Hypotheses** tracks explanations the teams are testing. Open an entry to see what strengthened or weakened it, which measurements mattered, and what test might settle it. Closed explanations and dead ends remain available. Retrospective entries are labeled separately from predictions made during a live assignment.

Research keeps the original **Knowledge** summaries with their evidence. Open a question and expand **Original evidence and review history**. Unlinked and suspended summaries are accessible from the Research landing page. Old links still open the source. Each synthesis gives a takeaway, its limits, and links to supporting or contrasting evidence. **Needs review** identifies entries whose sources require another look. Sloop withholds them from the planner’s current guidance. Use **Question this** to raise a concern, **Suspend** to set an entry aside, or **Restore** to make it eligible again. Even with the Skill Bank off, the planner receives supported conclusions with their scope, measurement references and caveats. A pending challenge or a correction can withhold a conclusion until it is reviewed. Earlier projects keep their planner interpretations under **Earlier findings** in the original milestone or project scope. Their labels describe the status of the underlying claims. Existing links still work without rerunning historical analysis.

For example, “the speedup appears only for short sequences” belongs in Research once the evidence supports it. “Always check sequence length before comparing throughput” is a reusable method for the [Skill Bank](#agent-skills). “The speedup comes from reduced padding” is a hypothesis until a test separates it from other explanations.

### Agent Skills

The **Skill Bank** holds reusable advice from reviewed work. Amber cards show a **Mistake to avoid**. Green cards show a **Method to reuse**. Each explains when the advice applies, what to do, why, and when to skip it. Open **Sources and scope** for supporting evidence, dependencies, and any linked helper. Sloop checks a helper against the committed file before offering a usage hint. It does not run the helper automatically.

A method may also cite a specific project claim. **Scientific basis** opens that claim. When the claim or its evidence changes, Sloop pauses the affected advice for review. Methods that depend on project claims stay local.

**Current work** shows project-wide skills and those scoped to active workstreams. **All skills** includes earlier work. Search across both views by phrase, skill ID, or milestone number such as `M11`. These filters only change what you see. **Recent assignments** shows which skills actually reached a coder.

**Share skills with** controls this project. Select a mode and click **Apply**.

| Setting | Behavior |
|---|---|
| **All teams (automatic)** | The default when opting into learning. The planner can offer relevant lessons to any matching coder. |
| **One team** | Limit automatic suggestions to the selected team. |
| **Planner only** | The planner can curate and use the bank without adding advice to coder cards. |
| **Off** | Stop learning and delivery. Keep saved lessons. |

For a new project, **Learn from completed reviews** on the launch form enables learning at checkpoints. It does not start a historical review. Existing projects retain their saved choice.

The Skill Bank has no fixed size limit. Sloop searches it locally before planning and gives each active team a chance to contribute matches to a short list. The planner can look up another trigger if the direction changes. It can revise a skill, combine checks that work together, or retire an obsolete entry. Sloop keeps earlier versions. Older releases with size limits can read larger banks but may reject edits.

**Which skills carry over?** A workstream skill follows its assignment. A project method needs independent, reviewed applications. New work must address distinct questions with separate results. Earlier milestone skills keep their original scope. The planner may explicitly offer an earlier method for one exploratory assignment to check whether it transfers. This never grants permanent promotion.

**How much advice appears?** The planner may choose any mix of methods and warnings, including none. For exploratory scouting and building, Sloop aims for 200 words with a limit of 300. Other assignments aim for 350 with a limit of 450. Each suggestion must fit with its exception and sources. A coder starting with fresh context can receive the advice again. The planner can use lessons intended for it. Reviewers and independent explorers receive no automatic suggestions.

- **Recent assignments** shows what reached the coder, any trial conditions, and reasons for omissions. Outcomes such as *helped*, *declined*, or *challenged* are the planner’s assessments of reviewed work. An offer alone tells you nothing about whether the advice worked.
- **Ask planner…** drafts a request to reconsider a lesson. **Suspend** prevents future use and can also disable dependent lessons. **Restore** makes a lesson eligible again if its evidence and dependencies still check out. **Revision history** and **Skipped changes** explain edits and validation failures. If an edit fails, Sloop withholds that entry and affected dependents. Unrelated valid nominations can still reach the team.
- **Skipped changes → Review skipped proposals** appears when a previous bank limit blocked proposals. Preview the surviving additions for free. With learning enabled, stage up to 24 drafts at a time for the planner’s next full review. You can return after review for another batch. Staging leaves existing skills, local drafts and past assignments intact. Edits to older skills and proposals that need helpers, dependencies or scientific claim links require separate review.
- **Plain** requests summaries for new or changed material. A reviewer checks for missing conditions and exceptions, and the writer can retry with feedback. **Refresh** continues unfinished work. **Original** shows the source wording. Expand **Planner’s internal scratchpad** for the original `NOTEBOOK.md`. Edit lasting instructions through [Direct the Planner](#direct-the-planner).
- **Promote to global…** previews which fields of an eligible project-wide lesson will enter your local Global Skill Library. Sloop strips project-specific references, source links, and helpers. Check the remaining text before confirming. In another project, **Import global priors** stages unverified drafts alongside that project’s own candidates. They need local evidence and planner approval before delivery.

#### Learn from previous research

On opening an eligible existing project, **Learn from previous research?** offers a one-time review. Inspect **Sources**, choose a model and effort, and use **Learn from history**. The invitation enables automatic sharing unless you already chose a different mode. **Remind me later** waits a day and **Skip** dismisses the invitation.

To start later, enable learning in Agent Skills and open **Settings → Agent Skills → Reanalyze project history**. That review leaves the sharing mode unchanged. The default is Claude Opus High (`HISTORY_MODEL`). This selection is independent of the summary writer and reviewer.

- With Sloop history, the review looks in archives for missing objections and reads eligible step summaries, reviews, and linked experiment details in batches. It excludes terminal sessions, chat, and `loop.log`.
- Without reviewed steps, Sloop can use excerpts from up to 48 project documents, reports, and experiment logs and up to 40 recent Git commit subjects. Check for confidential material before sending it to a provider. These drafts start unverified.

**Taking longer than usual** appears after 15 minutes on a call. The default limit is two hours **per call**. Sloop retries failed calls and can split a reading batch. **Cancel review** or quitting the app interrupts it. Choose **Resume review** in Agent Skills with the same model and effort to reuse completed batches whose inputs still match. If you dismissed it, reopen the review from Settings.

The finished review supplies candidate lessons to the planner. At a full research checkpoint the planner can evaluate, combine, revise, accept, or discard them. A completed scan can therefore leave the Skill Bank unchanged. For a record of what the work established, see [Hypotheses and Knowledge](#hypotheses-and-knowledge).

#### Bringing earlier work into Hypotheses and Knowledge

The planner can reconcile earlier notebook ideas and gaps in Knowledge during ordinary planning. To request a deeper retrospective draft, preview eligible evidence from the Sloop checkout first.

```sh
python3 herdr_loop.py backfill --repo /path/to/project
```

Add `--model claude:opus@high` to send selected project excerpts to your Claude CLI in a single tool-free call. This uses your quota. The draft can cover up to ten explanations and eight Knowledge entries. Eligible results must be current, cited by a supported claim and come from steps approved by both reviewers. If an older draft cites Findings, preserve it separately and request a fresh draft before applying.

Inspect `.herdr-loop/backfill-proposal.json`, remove entries you disagree with, and rerun the preview to recheck the draft. Finish any pending checkpoint and stop the controller or pause it until the teams are idle. Check out the run branch and make sure `research/` has no uncommitted changes. Then add `--apply` to the preview command. Sloop checks for stale inputs and makes a local Git commit limited to the two ledgers. Original predictions, results, claims, and milestone decisions stay intact. Retrospective interpretations never count as advance predictions.

### Visualization

Ask for a chart or an interactive explanation even while the loop is stopped. Start in **Visualization**, choose **Visualize** on a data file, or use **Visualize evidence** on a claim.

1. State the comparison, units, and controls you care about. For example, “Plot validation accuracy against examples per second. Separate the batch sizes and mark the baseline.”
2. Choose **Current & comparable only** for a current comparison, **Allow historical comparison** to include earlier work, or **Only selected sources** to specify the inputs.
3. For a data-backed figure, inspect **Data used**, the caption, caveats, and any omitted results. **Edit sources** lets you change the inputs. A conceptual explainer is labeled illustrative.
4. Choose the builder and reviewer in the toolbar. When a browser is available, the reviewer can inspect wide and narrow renderings. Check any warnings after revision.
5. **Re-run data** executes the saved extraction script on updated files without a model call. **Regenerate** rebuilds the visualization. **Export HTML** saves a standalone copy.

Data-backed figures can execute model-written Python on your computer. Sloop audits file access during extraction. On macOS with `sandbox-exec`, it also denies network access and project writes for the extraction process. Other platforms lack that OS-level wrapper. The browser sandbox for the displayed figure is separate from the extraction process.

### File Explorer

Browse the project tree, filter files, inspect commit history, switch between Markdown source and rendered views, or select line ranges with Shift-click. **Ask Advisor** can attach a file or selected lines. The browser filters ignored and sensitive filenames. Treat that as a convenience when navigating.

Follow **View code** from a claim or **View step code** from the feed to see the relevant changes. **Referenced by** takes you back from a file to the claims and experiments that cite it.

**Clean up storage…** shows disk usage, large items, and cleanup options. Inspect the proposed deletions before confirming. Old step and run archives may be your only copies of reports. A retired checkout can contain unique untracked files. Git compaction can remove tags preserving work displaced by rollback. The storage view also lets you set a soft disk budget.

Defaults warn below 20 GB free and pause below 5 GB. A checkpoint that grows the project by more than 5 GB and large Git files can also trigger warnings. Change the limits in Settings.

### Refactoring and code cleanup

Open **File Explorer → Clean up the code…**. Give the planner boundaries, such as “Unify the experiment runners and preserve the plotting API.” A cleanup changes source files. Use the storage controls separately to reclaim disk space.

- **Light** gives Team 1 about two steps to check unused code, old versions, one-off scripts, and documentation.
- **Thorough** can reorganize interfaces, remove duplication, and split oversized components. On a Git branch, choose **Pause them** to let teams refactor together. **Keep them working** leaves other research running and assigns cleanup to Team 1. Without a branch, cleanup also uses one team.

A parallel refactor waits for outstanding steps and jobs, parks research sessions, and starts fresh contexts. The lead records a baseline. The planner acts as architect and assigns disjoint paths in separate worktrees. Later waves can depend on earlier ones. The defaults target a 20-minute baseline suite and up to four waves.

**Refactor progress** covers baseline testing, planning, coding, verification, and applying changes. A test-suite percentage covers that suite alone. Reproducible pre-existing failures can be recorded as the baseline. An unusable baseline pauses the work. Correctness and architecture reviewers check assignments and the integrated result. Sloop requires verification against the baseline and approvals before advancing the branch. Inspect **Requests** and `.herdr-loop/checkpoints/cNN/refactor/` if progress stops. Use **Resume** after resolving a blocker. To interrupt a refactor, stop and resume the same run. See the [cleanup rules](rules/cleanup.md).

### Agents

Open **Agents** to inspect interactive herdr terminals, handle a permission prompt, or talk directly to an agent. Headless calls such as the Plan Critic have no terminal here.

- Expand **Pending instructions** to see one-off messages awaiting delivery with an agent’s next task. A shared message appears once with all its recipients. Use **Withdraw** beside a recipient to cancel delivery to that agent only. The section disappears when the queue is empty.
- Typing holds new tasks for 60 seconds after your last key by default. Sloop also waits for the agent to finish answering. **Keep holding** extends the hold until you hand the agent back.
- On macOS, Option-drag selects text. Use ⌘C and ⌘V to copy and paste. On Linux, use Shift-drag and Ctrl+Shift+C to copy. **Take over** transfers input control from another window.
- **Reset context** clears conversational context for subsequent work. **Restart process** replaces the agent process. For an instruction that should persist across sessions, send it to the planner.

### Search and terms

Press **⌘K** or **Ctrl+K** to search the record, reviewed experiments, decisions, planner notes, skills, steering history, feed, slides, and filenames. The search covers retained feed and decision history. A reviewer’s objection becomes searchable after review.

**Look in archives** can recover older objection excerpts in batches. Reopen search to continue. Missing or ambiguous reports can leave gaps. Underlined project terms have definitions. Hover or click one to read it, or select a short phrase and choose **Explain**.

### Sharing a snapshot

**Export snapshot** saves a read-only HTML file that opens offline. It includes Overview (Current Status, brief, and objective context), Story (Progress, How it works, and Slides), Evidence (Experiments, public Activity, and Records), saved Visualizations, and available previews of linked evidence. Commit messages and filenames can appear. The snapshot omits live agents, steering and Advisor conversations, Agent Skills, File Explorer, code diffs, search, and the app’s access token.

The snapshot includes public entries from the most recent 500 feed events. It excludes pending edits and their file previews. Review the export before sharing. Reports, decisions, figures, and evidence previews can contain sensitive project information. Anyone with the file can read and redistribute it.

### Checking a team’s saved work

Use **File Explorer → Clean up storage…** to see why Sloop retained a team folder. A small ignored file can be the only copy of a measurement. Sloop checks ownership, merged commits, shared files, saved results and archives before removing a checkout. If it cannot prove a folder is safe to reuse, it keeps the folder and identifies the blocked team. Inspect and preserve unique work before clearing that slot.

The controller verifies each step’s results in the project registry before publishing their IDs. In a shared checkout, write new measurements to the step’s own `results.jsonl` as directed on the task card. If collection fails, fix the reported file or storage problem and retry the team to resume the transfer. To check historical references without changing anything, run `python3 herdr_loop.py audit-results --repo /path/to/project`. An ID in a report is a lead for investigation. Restoring a missing measurement requires the original evidence.

### Settings and models

**Settings** in the header covers loop roles, review models, learning, swarms, network access, protected paths, automation, context resets, and storage. Most preferences apply across projects. Network overrides, protected paths, and lesson delivery are project-specific. Check the start screen for the actual tools available on this machine.

These are the built-in choices in [sloop/config.py](sloop/config.py). Your local `herdr_loop_config.py` and the installed CLIs determine what runs.

| Role or feature | Default model and effort | Where to change it |
|---|---|---|
| Planner | Gemini 4 Neon, xhigh | Settings |
| Coder | GPT-6.3 Astra, high | Settings |
| Bug reviewer | Gemini 4 Neon, high | Settings |
| Science reviewer | Claude Opus, xhigh | Settings |
| Plan Critic | Auto, preferring another provider | Settings |
| Overview Slides | Claude Opus high writes, Gemini 4 Neon high reviews | Slides toolbar |
| Research Record summaries | Claude Opus high writes, GPT-6.3 Astra high reviews | Research Record toolbar |
| Visualization | Claude Opus high builds, GPT-6.3 Astra high reviews | Visualization toolbar |
| Agent Skills summaries | Claude Opus high writes, Gemini 4 Neon high reviews | Settings → Agent Skills |
| History review | Claude Opus high | History review prompt or Settings → Agent Skills |
| Project Brief and Advisor | The Brief follows the configured Advisor model and effort when available unless you set a separate Brief model. Otherwise the first installed chat model is used. | Brief or Advisor header |

Changing a loop role affects that role across teams. Sloop can restart the affected session with fresh context before its next task. A change to summary models leaves existing summaries in place until updated or rewritten. Some settings take effect at the next run or restart.

Reviewers normally work in interactive panes. **Headless exploration step reviews** moves exploration reviews to command-line calls without panes. **Headless reviewers** also covers confirmation and checkpoint reviews. Both options are off by default. You still get both reviewer verdicts when a review completes.

**Network access** defaults to on for coders and planners and off for reviewers and swarm workers. The four switches follow the role across model changes. Existing project allowlists in the config can override these defaults. Running tasks keep their current access.

For Codex in managed `workspace-write` mode, Sloop configures network access at launch. This covers commands such as SSH, rsync, and API calls without requiring a global Codex config edit. It requests write access to the checkout’s Git directories and the run queue. Older Codex versions without permission profiles may still block Git commits. Claude Code and Antigravity use different provider permissions. Sloop requests restrictions where supported, but an “off” switch is not a universal network firewall. “On” still depends on provider policy, authentication, and connectivity. These switches govern agent tools. Model calls still go to their providers.

The local app server listens on `127.0.0.1` and uses a token in the [app state directory](#files). Protect that directory as well as your project.

### Protecting files and data

In **Settings → Protected paths**, enter comma-separated, literal paths relative to the project. Sloop saves them in `.herdr-loop/guards.json`. You can also create the file yourself.

```json
{
  "frozen_paths": ["protocol/baseline.json"],
  "sealed_paths": ["data/audit"]
}
```

- **Frozen paths** must be tracked in Git. Sloop checks for modifications around coder turns and before integrating branches or promoting a swarm result. A failed check stops integration so you can inspect the change.
- **Sealed paths** must stay untracked. Sloop excludes the shared parent folder from links into new isolated checkouts and flags protected paths in existing isolated checkouts. In this example that can exclude the whole `data` link. Team 1 normally works in the main checkout. Consider **Isolate Team 1 in worktree** for extra separation.

These checks catch accidental changes and sharing. They cannot detect every read or transient edit. For real held-out evaluation, keep the data outside the agents’ reach under an independent evaluator. A rollback cannot make exposed data fresh again.

State compute limits and data boundaries in **Project instructions**. Use a separately enforced quota or budget for hard spending limits. Sloop cannot account for every call a script or remote job makes.

## How the loop works

### The agents

A **planner** maintains the notebook, weighs evidence, and assigns work. Each active team has a **coder**, a **bug reviewer** for correctness and reproducibility, and a **science reviewer** for experimental design and the strength of the conclusions. The planner works within the goal and acceptance criteria you authorize.

A **workstream** is one line of research. A **directive** is the assignment a team receives for that workstream. A **step** is a coder turn and its reviews. A **checkpoint** brings the teams’ evidence together and decides what to do next. An assignment from you can span several directives and checkpoints.

The **Plan Critic** reviews proposed strategy in a separate read-only call. A **reporter** prepares the slides. Briefs, summaries, visualizations, and Advisor replies use separate model calls. These jobs can use model quota even when the research teams are idle.

### Steps, checkpoints and reviews

1. The planner writes `PLAN.md`. Sloop parses and validates it and gives each team a `DIRECTIVE.md` with its objective, constraints, and evaluation criteria.
2. The coder changes code or runs experiments, records results in `.herdr-loop/results.jsonl`, and writes a step report. The two reviewers work in parallel. Blocking objections go back to the coder. A reviewer can flag work as off track.
3. A long experiment can run in the background. The coder reports `WAITING` with a completion condition. Reviewers inspect the launch while the job runs. With `WAKE_ON_WAIT_OBJECTION` enabled by default, a new blocking objection can wake the coder to investigate. The coder checks whether it can safely continue, cancel, or replace the job. The default monitoring limit is 24 hours. A monitoring timeout does not terminate an external job.
4. A scheduled checkpoint is due after five steps per team by default (`CHECKPOINT_EVERY`). A completed directive, drift, repeated objections, missing commits, or malformed reports can trigger an earlier review.
5. At a full checkpoint, Sloop brings teams to a safe boundary, integrates their branches, collects trajectory reviews, and asks the planner to reassess the evidence. Selected plans go through independent critique. Sloop applies the final record changes, tags the checkpoint when Git is available, and assigns the next work or checks in with you.

**Keeping teams moving.** With `TEAM_LOCAL_REPLAN`, a finished team can receive a limited follow-up while a peer is busy. The default cap is two local replans per team between full checkpoints. `DEFER_ROUTINE_CHECKPOINT` allows bounded independent work when a routine checkpoint stalls and the planner has marked the work eligible. Separate checkouts, stable inputs, and compute limits matter. Global requests still take precedence. Merges, record publication, and checkpoint summaries wait for the full checkpoint.

**Context over time.** Compaction condenses a conversation. A reset starts fresh. Coders and reviewers normally wait for a directive boundary or workstream change once a reset is due, subject to a higher safety limit. A coder whose tool cannot compact can reset at the ordinary threshold. The planner normally tries compaction every eight full checkpoints and becomes due for a reset after sixteen. A change of research subject, mode or kind can then trigger the reset, with a hard limit of thirty-two checkpoints. Local replans do not advance those counts. The notebook, assignments, step reports, review objections, and eligible lessons help fresh sessions recover.

If a checkpoint stops during a record update, fix the reported file or Git problem and resume. Sloop keeps the prepared changes and checks each destination before retrying. Preserve any conflicting edits separately so you can reconcile them after recovery.

### Independent plan review

The **Plan Critic** is on by default. It checks the draft against the human’s instructions, prior predictions, recent comparisons, team reviews, and proposed record edits. Its job is to catch a decision worth changing, such as a missing baseline, a confounded comparison, premature confirmation, or an expensive experiment a cheaper test could settle.

- **When it runs.** The initial research plan, new lines of work, entry into confirmation, material changes to the adopted strategy or scope, shifts in the type of research, challenged hypotheses, warning signs, and explicit planner requests can trigger critique. Continuing research plans also get a periodic check at c03, c06, and so on. Rewording a directive alone does not trigger a review.
- **When it skips.** Routine continuations and builds without a trigger, local replans, cleanup and refactoring, check-ins, and completion decisions bypass critique. A local replan cannot move a team into confirmation.
- **Who decides.** Approval lets the plan proceed immediately. A challenge raises up to three specific objections. The planner gets one revision round and can revise or overrule each objection with a reason. The planner retains the final decision. Sloop waits to publish record edits and standing-order actions until the plan is final.
- **What happens on failure.** If the critic is missing, times out, or returns an unusable verdict, Sloop records the failure and keeps the validated draft. An invalid revision gets one format correction attempt. If it still fails, Sloop keeps the draft. Stopping the controller preserves the checkpoint stage so completed reviews can be reused on resume.

Open **Timeline → All activity → Checkpoints** and expand a checkpoint to see the trigger, model, elapsed time, outcome, objections, and planner responses. **Open critique** shows the saved report when available. Overruled concerns are available to the Project Brief writer.

In **Settings**, choose a model, turn off **Review plans independently**, or change the default 480-second timeout. Auto prefers Astra High for a Neon planner and Neon High for an Astra planner. Other combinations use the available providers. A same-provider critique is labeled in checkpoint history. An Antigravity critique needs the macOS read-only wrapper. If that protection is unavailable, Sloop records the review as unavailable and keeps the validated plan.

### Exploration and confirmation

A directive has two independent fields. **Kind** describes the work. **Mode** describes the evidence standard.

| Kind | Question the team should answer |
|---|---|
| **Scout** | What is happening? Map unfamiliar behavior or collect observations that suggest explanations. |
| **Test** | Which explanation or candidate better predicts the outcome? Compare against a meaningful alternative or baseline. |
| **Build** | What tool or component must work before the next experiment? Verify the component and state which test it unlocks. |

**Exploration** is the default when `### Mode` is omitted, even on a continuing workstream. Reuse authorized development data openly. Sanity-check the measurement before a broad sweep. A short prediction can cover a related batch of trials. Keep commands, seeds, metrics, baselines, failures, and the trial table. Compare the result with the expectation and diagnose surprises before retuning. Initial observations can come before a hypothesis.

Reviewers focus on what could invalidate the work, such as a broken measurement, leakage, a missing comparator, or a proxy presented as the target. Formal pre-registration is optional for routine exploration. Sloop reduces exploration review effort where supported. Explicit project constraints still apply.

**Confirmation** tests a frozen candidate on untouched evaluation data or a fresh model. The planner must opt in. A confirmation directive always uses Test. A confirmation workstream in `PLAN.md` includes these fields.

```markdown
### Kind
test

### Mode
confirmation
```

Save hypotheses, predictions, and thresholds before observation. For a local registration, put a line such as `REGISTRATION: protocol/reg-1.json` in an earlier report under the same directive, or in the directive before dispatch. Use the same project-relative path in the result. A file first captured after a background job starts, including older launch-only records, has unverified timing. Check data custody and exposure, retain full reproducibility information, and obtain independent verification. Changing the method returns the work to development. Background jobs keep their launch mode and assignment through a wait, a checkpoint, or a restart.

Prefix a success criterion or capability success bar with `[confirmation]` when it requires a registered confirmatory result. At checkpoint review, Science can attest to the exact standard using a supported claim and an eligible result. Sloop checks ownership, independent review, evidence timing and current validity. Editing the scope or disputing a source can invalidate the assessment.

**When preparation keeps repeating.** For exploratory research, the science reviewer distinguishes measurements, launches, preparation, and external blockers. A useful negative counts as a measurement. A rehearsal can still be preparation even if it produced metrics. Two preparation steps prompt a warning. At three, the planner normally reassesses the assignment. An explicit `PREP_EXCEPTION:` can explain why another step is needed. Four require a full checkpoint. Measurements and real launches clear the count.

**Builds have separate checks.** Sloop asks for reassessment every three build steps and warns about repeated build directives without a reviewed measurement. Both reviewers still run on routine builds. The feed field `science_build_exempt_eligible` records whether a step might qualify for lighter review in the future. Compare it with the actual Science verdict to see what would have been missed. Completion, waiting, new results or claims, unresolved objections, reassessment boundaries, and attribution problems can rule a step out.

### Parallel teams and git

The default limit is three teams. Team 1 normally works on the run branch in your checkout. Set `ISOLATE_LEAD_TEAM` to give it a separate Git worktree too. Other teams use `.herdr-loop/teams/tN/` on branches such as `loop/<run>-t2`. Sloop can use a clone when a worktree is unavailable.

Untracked directories matching `SHARE_INTO_TEAMS`, such as `data`, `models`, and virtual environments, can be linked into other checkouts. A change through a shared link can affect other teams. Review [protected paths](#protecting-files-and-data) before launching work.

At a checkpoint, Sloop merges team work onto the run branch. Local edits can delay integration. Merge conflicts can become an assignment for Team 1. **Roll back** previews affected decisions and jobs and checks the working tree before restoring a checkpoint tagged `hl-<run>-cNN`. Sloop preserves displaced commits under Git tags. Inspect `displaced.json` in the rollback checkpoint directory for earlier decisions. The Feed preserves recorded exposures and known defects across rollback. Reusing a recorded split cannot qualify it as untouched. Recheck external jobs and any exposure that wasn’t recorded.

### Swarms

Parallel teams work on separate assignments. A swarm tries different solutions to **one** team’s problem. In **Direct the Planner**, send an explicit command with a goal.

```text
Run a 3-explorer swarm on reducing prediction error
```

That targets Team 1. To choose Team 2, use `Run a 3-explorer swarm on t2 for reducing prediction error`. You can also choose an explicit launch option in Requests. Authorization is single-use and tied to a team, goal, assignment, and limits. A question about swarming does not authorize a launch. Use **Cancel swarm** for a pending launch.

1. **Propose independently.** Explorers start fresh with the same brief and different starting questions. Each proposes three approaches. By default Sloop seeks a mix of available providers. The planner groups anonymous proposals by mechanism and picks distinct approaches. If you specified all the approaches, it can go straight to building them.
2. **Build and compare.** Each explorer works in a separate checkout. The team’s reviewers compare the results. The planner can choose one, ask a synthesizer to combine approaches, run another round, or stop without a winner.
3. **Inspect the decision.** Timeline → All activity shows swarm rounds. Briefs, candidates, and comparisons are under `.herdr-loop/swarms/`. Sloop retains candidates for retry if a decision remains invalid after a repair attempt.

Defaults allow up to three explorers and two rounds. Direct launch commands authorize one heavy local task at a time. Configure explorer count, models, effort, synthesizer, and whether the planner can suggest swarms in Settings.

### The project record

The durable scientific record lives in `research/` inside the project. An objective is enough to activate it. Existing projects with `GOALS.md` or `MILESTONES.md` also load. The agents propose changes in reports. Sloop holds them for a checkpoint, validates who can make each change, and commits the accepted record when Git is available.

| File in `research/` | Contents |
|---|---|
| `OBJECTIVE.md` | Your goal, optional running examples, and an optional `## Terms` glossary |
| `MILESTONES.md` | Earlier milestones, preserved for historical links and review |
| `CAPABILITIES.md` | Optional technical components, approaches, and success criteria |
| `progress.json` | Historical criterion checks |
| `claims.jsonl` | Scoped claims, evidence links, and review history |
| `findings.jsonl` | Earlier planner interpretations and their sources, when present |
| `CLAIMS.md` | A human-readable list of claims grouped by milestone or project |
| `hypotheses.jsonl` | Competing explanations, their revisions, and dead ends |
| `knowledge.jsonl` | Research questions, their order and evidence links, and existing cross-study syntheses |
| `decisions.jsonl` | Human answers, adopted changes and independent assessments of standards |
| `slides/` | The deck and story saved with the record |

The experiment registry lives separately in `.herdr-loop/results.jsonl`. Back up the project’s working history as well as its Git repository if you need to keep the underlying measurements, reports, and review details.

#### Setting up the record

Choose **Draft with a model**, **Import existing documents**, or **Write manually**. A model-assisted draft can read selected project material and ask questions. Check the result before saving. The editor supports cards and Markdown.

An ordinary objective is enough. To define a standard, list it in `research/OBJECTIVE.md`.

```markdown
## Success criteria
- Report speed and accuracy on the same examples as the baseline.
- [confirmation] On untouched examples, improve median speed by 20% without reducing accuracy.
```

In `research/CAPABILITIES.md`, start each piece with `## C1: Short name`. Use `- Idea:`, `- Approach:` and `- Success bar:`. The planner can change the approach as the evidence changes. You own the success bar. A historical “done” label alone has no independent verification.

#### How the planner uses the record

The planner maintains a short `## Research plan` in `.herdr-loop/NOTEBOOK.md`. The last adopted version appears in Direct the Planner. `PLAN.md` assigns the next work. Under `### Capabilities`, the planner can list relevant IDs such as `C1, C3`. Sloop attaches those links to each step, including results that come back after a wait. New claims belong to the project.

#### Bringing forward projects with earlier milestones

You can browse earlier records without converting them. Before starting the new planner on such a project, use the following commands from Sloop. The preview reads local files only. Save the file privately, outside your research repository, since it may include unpublished material.

```sh
umask 077
python3 herdr_loop.py convert-record --repo /path/to/project > ~/sloop-review.json
```

Read the inventory, including dependencies, proposals, orders and queued edits. Resolve blockers using the earlier controller before switching versions. Stop the controller on the run branch. If the inputs changed, preview again. Edit only the `review` object. Check every current criterion, add any restrictions from prose to `instructions`, preserve deferred work in `strategy` and provide explicit replacement conditions and proposal dispositions where requested. The entries in `review.criteria` follow the order of each earlier milestone’s tests. For a locked evaluation whose original wording omits the `[confirmation]` tag, change just its entry from `objective` to `objective:confirmation`. Sloop keeps the original wording and enforces the registration and review checks. Existing tags carry over automatically. Set `approved` to `true` only after reviewing the mapping.

```sh
python3 herdr_loop.py convert-record --repo /path/to/project --apply ~/sloop-review.json
```

Inspect the research file changes before resuming. If interrupted, repeat the same apply command. Before resuming you can use `--restore` instead of `--apply ~/sloop-review.json`. Restore refuses to overwrite later edits. The private recovery copy is `.herdr-loop/objective-conversion.json`. Keep it out of shared exports. Conversion keeps past records, never reruns an experiment and makes no model calls.

#### Check an already converted project

If the private recovery copy is missing or a scheduled stop needs review, inspect the existing conversion locally. Keep the inventory private. You can run this check without converting the project again.

```sh
umask 077
python3 herdr_loop.py convert-record --repo /path/to/project --inventory > ~/sloop-inventory.json
```

Check the instructions, dependencies, success criteria and schedules against the approved mapping. Sloop lists later instruction edits separately. A required local commitment that cannot be verified can prevent startup. Restore the private project data or resolve the missing commitments while stopped. For a new conversion, `next_checkpoint`, `directive_done` and `step_done` are exact event replacements. A prose replacement needs a human check.

To acknowledge a reviewed hold, fill in each entry under `resolutions` in a fresh inventory, leaving all other fields unchanged. If a condition still matters, put its enforcement in place first. The command below records your decision locally and leaves the scientific record and scheduled actions unchanged.

```sh
python3 herdr_loop.py convert-record --repo /path/to/project --reconcile ~/sloop-inventory.json
```

When you edit an objective or capability, inspect the sign-offs the change would invalidate before saving. Earlier decisions preserve the original wording and the reviewer's reason when available.

While the loop is running, changes made in the record editor wait for the next checkpoint. With no loop running, saving in the editor writes the record and commits it when possible. Older projects using `research/GOALS.md` are migrated to `research/OBJECTIVE.md` on startup.

### Customizing the agents

For a project-specific rule, use **Planner → Project instructions**. Earlier `.herdr-loop/NOTES.md` files are still honored. For defaults across projects, edit the files under [rules/](rules/README.md) or set `RULES_DIR` in your local configuration.

| Files under `rules/` | What they control |
|---|---|
| `everyone.md`, `writing.md` | Evidence standards, questions, and how agents explain their work |
| `planner.md`, `coder.md` | Assignment design, experiment practice, and reporting |
| `bug-reviewer.md`, `science-reviewer.md` | Correctness and scientific review |
| `plan-critic.md` | The independent challenge to a draft plan |
| `claims.md` | Evidence, claim status changes and scope |
| `objective-and-milestones.md`, `setup.md` | Drafting or editing a project record |
| `swarm.md`, `cleanup.md` | Comparing alternatives and reviewing refactors |
| `reporter.md`, `slides-story.md`, `slides-kit.html` | Deck structure, examples, and presentation |
| `slides-review.md`, `slides-lint.md`, `plain.md` | Review, automated checks, and plain-language writing |

The controller generates `PROTOCOL.md` and shorter planner, coder, and reviewer versions from the applicable rules. Edit the source rules to keep your changes across regenerations. Agents pick up rule updates on subsequent tasks. The Plan Critic and presentation tools also use dedicated prompts. Sloop’s Python code defines the required markers, file formats, and validation checks.

### From a terminal

Run these commands from the Sloop checkout. Replace `/path/to/project` with your project folder. The installed `sloop` command opens the app. Use `herdr_loop.py` for the controller and its commands.

```sh
python3 herdr_loop.py --help
python3 herdr_loop.py run --help
```

For a new, single-goal project, start an interactive run with a request.

```sh
python3 herdr_loop.py run --repo /path/to/project --checkin \
  --objective "Investigate development-set errors. Use local CPU only and stop after one hour."
```

Omit `--checkin` for ongoing follow-ups. To pass a long objective from a file, use `--create-objective --prompt-file path/to/objective.md`. For an existing record or to resume a stopped controller, use `python3 herdr_loop.py run --repo /path/to/project`. Use `--fresh` only to archive the previous run and start over. `--yes` accepts startup defaults. It is separate from No-ask mode.

From a second terminal, target a running controller with `--repo`. Each line below is a separate example.

```sh
python3 herdr_loop.py status --repo /path/to/project
python3 herdr_loop.py brief --repo /path/to/project
python3 herdr_loop.py panel --repo /path/to/project
python3 herdr_loop.py msg planner "Which assumption will the next experiment test?" --repo /path/to/project
python3 herdr_loop.py msg t2-coder "What is the current bottleneck?" --repo /path/to/project
python3 herdr_loop.py checkpoint --repo /path/to/project
python3 herdr_loop.py pause --repo /path/to/project
python3 herdr_loop.py resume --repo /path/to/project
python3 herdr_loop.py stop --repo /path/to/project
```

Inside the run console, `/help` lists commands. Use `/no-ask on` or `/no-ask off` for questions, `/checkin on` or `/checkin off` for handoffs, `/orders` to list triggers, and `/cancel O2` to cancel one by ID. Plain text can answer a waiting question. Use `@planner` or `@t2-coder` to direct a message explicitly.

### From your phone

The optional **Phone remote** uses Apple Reminders on a Mac and an iPhone signed into the same iCloud account. Enable Reminders in iCloud on both devices. Keep the **Sloop** list private and in iCloud. Question text and available actions appear in that list.

1. Run `python3 herdr_loop.py phone setup` on the Mac. Grant the requested Reminders access and complete the test from your phone.
2. Enable **Phone remote** in Settings or run `python3 herdr_loop.py phone` in a terminal. The remote can follow multiple running projects.
3. Tick an **action underneath** a question, failed review, or proposal to choose that action. Ticking the parent item just dismisses it on the phone. You can also pause or resume a run. Use the app for free-form replies, terminal permissions, settings, and rollback.

The remote checks that the item is current and each action is within `PHONE_ACTION_HOURS`, 12 by default. It logs actions to `phone.log`. Sync can take time. The remote can continue after the window closes and normally prevents idle sleep while running. Turn it off in Settings or stop the terminal process. `python3 herdr_loop.py phone clear` removes the reminders Sloop created.

## Reference

### Files

Alongside the [Git-tracked project record](#the-project-record), Sloop keeps working state under `.herdr-loop/` in each project.

| File or directory | Purpose |
|---|---|
| `state.json`, `STATUS.md` | Resumable controller state and a readable status snapshot |
| `KICKOFF.md`, `NOTEBOOK.md`, `PLAN.md` | Starting request, planner notes and human constraints, and current plan |
| `PROTOCOL.md`, `PROTOCOL-*.md` | Generated rulebooks |
| `DIRECTIVE.md`, `directives/` | Current and saved team assignments |
| `steps/NNNN/` | Task cards, coder report, and step reviews in the team’s own checkout |
| `checkpoints/cNN/` | Checkpoint reviews, planner report, and, when applicable, `draft/`, `plan-critique.md`, and `revision/` |
| `results.jsonl`, `feed.jsonl`, `telemetry.jsonl` | Experiment registry, chronological events, and recorded time intervals |
| `record-pending.json`, `steering.jsonl` | Pending record edits and private Direct the Planner history |
| `briefing.json`, `briefing-status.json`, `plain.json`, `glossary.json` | Brief, independently refreshed status, record summaries, and term definitions |
| `skills/`, `recall/` | Local lesson bank, delivery history, and recovered review excerpts |
| `guards.json` | Optional frozen and sealed path settings |
| `slides/`, `swarms/` | Live deck, versions, story, and swarm comparisons |
| `teams/tN/` | Isolated team checkouts with their own working state |
| `archive/`, `logs/`, `inbox/` | Retained older work, logs, and messages |

App state defaults to `~/.local/state/herdr-loop/` or `$XDG_STATE_HOME/herdr-loop/`. It includes `app.json` with the local port and token, `projects.json`, controller output under `runs/`, Advisor conversations under `chat/`, visualizations under `viz/`, `global-skills.json`, and app and phone logs.

### Development

See [AGENTS.md](AGENTS.md) for development invariants and testing. The controller and app support Python 3.9 and later. The desktop window uses pywebview. The test harness under `dev/fake-herdr/` simulates herdr and agent CLIs.

```sh
python3 -m unittest discover -s dev -p 'test_*.py'
python3 dev/test_record.py --python "$(command -v python3)"
uv run --with playwright python dev/test_ui.py --python "$(command -v python3)"
```

The second command exercises complete loops in temporary projects. The third needs `uv` and Google Chrome and drives the app in a temporary browser profile. The separate [herdr compatibility test](#herdr-versions) uses your installed tools.

## License

Sloop is distributed under the [MIT License](LICENSE). See [vendor/VERSIONS.md](vendor/VERSIONS.md) for bundled libraries and [rules/THIRD_PARTY.md](rules/THIRD_PARTY.md) for credits and licenses for the slide rules and checks.
