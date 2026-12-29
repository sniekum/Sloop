# Sloop

Sloop (**S**cience **loop**) runs agentic research loops and keeps you in charge by providing steering controls and critical context for making informed decisions. You set a scientific objective and milestones. A planner and teams of agents (a coder and two reviewers per team) work toward them for hours or days. Sloop turns their work into something you can take in quickly: a project brief, a record of what has been shown and how firmly, slides that tell the story, and figures drawn from the project's data. When a decision needs you, it asks.

The agents run in [herdr](https://herdr.dev), a terminal multiplexer for coding agents. Sloop gives you one window to watch, steer and step in, with a live terminal into every agent.


## Why Sloop

Coding agents can now run experiments for hours at a time. Left alone, a few things tend to go wrong:
- **They drift.** The work slides from the question into side quests and polish.
- **They grade their own work.** The agent that proposed a result is quick to call it confirmed.
- **Their output is hard to follow.** Step logs full of run names, file paths and numbers don't tell you what the project now believes, or why.
- **You find out late.** A wrong turn or a crashed reviewer can go unnoticed until hours of work rest on it.

Sloop is built around those problems:
- **Start with a question or a research plan.** Ask for one result, explore a dataset, optimize a method within a budget, or define milestones with explicit acceptance criteria. The planner chooses experiments and revisits the evidence at checkpoints.
- **Evidence-backed scientific record.** Results become *claims* connected to clear evidence chains that roll up into *findings* and *milestones*, while the objective and milestones stay yours to approve or reject.
- **Independent dual review.** Every step gets a bug review and a science review (by default from different model families than the coder), and only a reviewer can mark a claim supported, never the agent that proposed it.
- **Code-enforced data contracts.** Structured handoffs between agents are enforced in code to prevent communication breakdown.
- **Insight into agent activities and project state.** Auto-generated progress summaries, explanatory slides, data visualizations, and subgoal/claim-centric code inspection explain the work in plain language, each checked by a second model before you see it.
- **Tools to manage, steer, and inspect agent orchestrators, teams, and swarms.** Questions arrive as decision briefs with options and a recommendation, and you can redirect the planner in a sentence, set standing rules, schedule pauses, or open a live terminal into any agent.
- **Escalation to the user.** If a reviewer crashes or says nothing usable, Sloop stops and asks you rather than treating silence as approval.

![Four of Sloop's tabs on a live research project: Command Center, Overview Slides, Research Record and Visualization](screenshots/sloop-overview.png)

*Sloop on a live research project. Top: Command Center and Overview Slides. Bottom: Research Record and Visualization.*

## What it does

- **Runs the research loop.** A planner and up to three teams in parallel, each team in its own git worktree. Checkpoints come every few steps, or sooner when something looks off, and each is tagged in git so you can roll back. A team can also run a *swarm*: several explorers try different approaches to the same problem, and the planner compares them before one is kept.
- **Keeps a project record** in `research/` in your repo: the objective, the technical capabilities, the milestones, and the findings and claims with their evidence.
- **Shows where things stand** across seven tabs.
  - **Command Center:** what needs you, a project brief, the teams, and the controls for steering.
  - **Overview Slides:** a deck that tells the project's story, kept up to date after checkpoints.
  - **Research Record** links findings to experiments for both single goals and structured projects.
  - **Agent Skills** shows reusable methods, mistakes to avoid and the planner’s original notebook.
  - **Visualization** creates charts from project data and interactive diagrams that explain concepts and methods.
  - **File Explorer:** a read-only browser for the code and commits, linked to the claims and experiments. It's also where you ask for a code cleanup or free up disk space.
  - **Agents:** a live terminal into every agent.
- **Answers your questions** in the **Research Advisor**, a read-only chat beside every tab.
- **Shares** a read-only snapshot of a project as one HTML file that opens offline.

## Install

### Requirements

- macOS (the main target) or Linux.
- Python 3.9 or newer.
- [herdr](https://herdr.dev). Sloop is tested with the version in `herdr-tested.json` (0.9.5 now), and the installer can install it for you. See [herdr versions](#herdr-versions).
- At least one of the agent command-line tools, installed and signed in: `agy` (Antigravity), `codex` (Codex CLI) or `claude` (Claude Code). The defaults use all three. If a role's tool is missing, that role uses one you have, and the start screen says which.
- git, for parallel teams, checkpoints and rollback. A folder that isn't a git repo works with one team and no rollback.
- Optional: Google Chrome or Chromium. With one installed, Sloop checks how each slide and chart actually looks before publishing it.

### Steps

```
git clone https://github.com/sniekum/Sloop ~/tools/Sloop
cd ~/tools/Sloop
cp herdr_loop_config.example.py herdr_loop_config.py    # then read and edit it
sh install_app.sh
```

`install_app.sh`:
- creates a private Python environment with [pywebview](https://pywebview.flowrl.com), which gives the app its own window;
- installs a `sloop` command in `~/.local/bin`;
- on a Mac, installs **Sloop.app** in `~/Applications` (the one in your home folder). Open it from Spotlight, or drag it to your Dock;
- if herdr isn't installed, offers to install the version Sloop is tested with into `~/.local/bin`, after checking the download against the checksum herdr's GitHub release publishes. It never replaces a herdr you already have. (`install_herdr.sh` does this on its own too.)

Run the installer again if you move the folder or your PATH changes. The app keeps the PATH your terminal had at install time, so it can find herdr and the agent tools.

Without the installer, `python3 herdr_loop.py app` works too. It opens in your browser if pywebview isn't installed.

**Settings** live in `herdr_loop_config.py`, which git ignores. Most of them can also be changed in the app's **Settings** dialog. The example file turns off the agents' approval prompts, because an agent waiting for approval stalls its team. Read what each flag allows before you use it. For the same reason, Sloop starts Codex agents with its update check off (`check_for_update_on_startup=false`), so they never wait at Codex's update prompt; update Codex yourself from time to time. Claude Code and Antigravity update in the background without asking. Codex's sandbox keeps git's own folder read-only, so a Codex agent couldn't commit its work or queue a heavy run. When the example file's `--sandbox workspace-write` is in use, Sloop starts Codex agents with the same sandbox plus write access to their checkout's git folders and the run queue, and nothing else. Antigravity also asks whether to trust each new folder it works in. Sloop adds the project's folders, and the worktrees it makes inside it, to Antigravity's trusted folders before an agent starts there, and says yes if the question still comes up. It takes a swarm explorer's folder off the list again when it deletes it. Any other question in an agent's terminal shows up as a request, even when the loop isn't waiting on that agent.

### herdr versions

herdr is young and changes often, so Sloop keeps track of which version it works with.
- **`herdr-tested.json`** records the herdr version Sloop was last checked against, its protocol number, and the checksums of that release's files.
- **The app and each run compare it with yours.** If your herdr is a different version, or herdr's background server needs a restart, the sidebar says so (click it for details), and so do the start screen and the run's log. It's a note, not a block: a newer herdr usually works.
- **After updating herdr, run `python3 dev/test_herdr.py`.** It checks every herdr command Sloop relies on, using Sloop's own code, against a private herdr server, so it never touches the herdr you use or any running loop. It starts each kind of agent (Antigravity, Codex, Claude) in `~/.cache/sloop-herdr-check` without prompting them, so it costs nothing. If something changed, it names the command or reply. `--turn claude` (or `codex`, `agy`) also has one agent answer a one-word prompt. `--record` writes the new version into `herdr-tested.json` after a pass.
- **herdr also updates how it recognizes each agent's state**, separately from its own version. The version check can't see those updates, so if agents' turns start ending at the wrong time, run the test again.

## Using Sloop

### Add a project and start a run

**Add a project** in the sidebar and pick a folder, usually a git repo. The sidebar shows whether each project's loop is running, paused, stopped or waiting for you. The « button folds the sidebar into a narrow strip that still counts the requests waiting for you. The × beside a project closes it: nothing in its folder changes, and it moves to *Recently closed* at the bottom of the list, where one click opens it again. Closing a project whose run is going first stops the run after its agents' current turns, as *Stop* does.

When you first open an existing project, **Learn from previous research?** in Command Center offers a one-time review. Preview the sources, choose a model and thinking effort, then click **Learn from history**. This enables automatic sharing of approved lessons with all matching teams unless the project already has a different setting. **Remind me later** postpones the invitation for 24 hours. **Skip** dismisses it. You can still start a review later in **Settings → Agent Skills → Reanalyze project history**.

In a fresh folder, enter a request in **Command Center** and press **Start**. For example, “Find a faster configuration on this GPU. Keep validation accuracy within one percentage point of baseline and spend at most four GPU-hours.” An open question like “Which examples does this model get wrong most often?” works too. Include permissions and limits. **More options** has branch, reference files, memory, checkpoint interval and agent names.

Quick Start saves the full request in `research/OBJECTIVE.md` and creates a single open-ended M1 in `research/MILESTONES.md`. When you select a new branch, Sloop creates it before committing those files. Keep secrets out of the prompt. Existing records stay intact. To start with several milestones, choose **Set up a structured research project** to draft, import or write the record. See [Setting up the record](#setting-up-the-record).

Choose when Sloop hands control back at launch. During a run, use **Schedule → Pause after each task** to change this setting.

- **One task at a time** is the Quick Start default. An assignment can span several checkpoints. When the planner has an answer, including an inconclusive result, Sloop pauses and shows the evidence and next options. Ask a question to stay paused, give an explicit new task, or use **Resume** to replan from the suggested next step. If your message left work paused, **Start this task** confirms the proposed request. Already launched jobs can keep running and incurring costs during a pause.
- **Keep iterating** is the default for structured projects. Sloop can pursue follow-ups within the authorized goal and limits. It still checks in when it runs out of authorized work. Changing cadence by itself leaves a paused run paused.

Open **Research Record** for findings, claims, experiments and decisions. **Edit goal** updates the lasting objective and keeps the previous wording and reason in the decision history. **Break into milestones…** opens a draft with M1 and its evidence intact. Save to convert the project, or cancel to leave it alone.

From a terminal, run `python3 herdr_loop.py run --quick-task --prompt "Investigate validation errors"` in the Sloop checkout with `--repo /path/to/project`. Use `--no-checkin` to keep iterating or `--checkin` to pause after each assignment. In a running loop’s console, use `/checkin on` or `/checkin off`.

Every run begins with **checkpoint c00**. The reviewers assess what already exists: your planning documents, the code, `git log` and earlier runs. If they find earlier work, they go through its commits and results and add the claims, findings and experiments it supports to the record. Then the planner writes its notebook and the first plan. That's how Sloop picks up a project that's partway done.

### Independent plan review

Before teams start, the **Plan Critic** checks the proposed experiment against the evidence and your instructions. It looks for overlooked findings, missing controls, premature confirmation and simpler ways to answer the question. It runs at c00, at research checkpoints numbered c03, c06 and so on, and on major decisions such as a new investigation, a challenged hypothesis or entry into confirmation. The planner can also request a review. Local replans must go through a full checkpoint to enter confirmation.

An approval lets the plan proceed immediately. A challenge gives the planner one chance to revise the plan or explain why it disagrees with each objection. Open **Command Center → Checkpoints** to see those decisions and the original critique. The Research Feed shows the outcome. If the critic fails or times out, or the revision fails validation, Sloop records the problem and keeps the validated draft.

In **Settings**, you can disable independent plan review, select a critic or change the eight-minute timeout. Auto prefers Astra High for a Neon planner and Neon High for an Astra planner. Sloop labels reviews that use the same provider as the planner.

Both step reviewers still run on routine builds. Sloop records which steps might safely need only engineering review in the future. Each step in `.herdr-loop/feed.jsonl` includes `science_build_exempt_eligible` alongside the actual verdicts, so you can check what Science caught on those steps.

### No-ask mode

No-ask suppresses mid-task questions. **One task at a time** still pauses to give you an answer. Choose **Keep iterating** for unattended follow-ups within your limits.

Turn on **No-ask** beside **Pause** in the project header before starting a run or while it is running. This applies to every team in that project and stays on across restarts and new runs. Turn it off to restore your usual autonomy setting. In a running loop's console, use `/no-ask on` or `/no-ask off`.

Agents make their own decisions, including strategic ones, and explain their assumptions in their reports. Sloop returns open agent questions to their authors to decide. You can still send instructions to the planner. Your answers and approvals are never inferred. The planner keeps working within the current milestones and leaves new proposals for later.

Existing permissions, budgets and review requirements still apply. Agents should defer unavailable actions and keep working on authorized alternatives. Terminal permission prompts, failed reviews and other errors can still require your attention. If an agent repeatedly fails to give a valid decision, Sloop pauses the affected work.

### Stopping, resuming and quitting

**The loop doesn't live in the window.** Each loop runs as its own background process, so closing the app never stops a run, and reopening the app reconnects to it. The app also starts herdr's background server if it isn't running. If the computer sleeps, everything pauses until it wakes. After a restart, open the app and press *Resume run*.

The header has **Pause**, **Resume**, **Schedule** and **Stop**. They stay in place, greyed out when they can't act. **Resume** continues a paused or stopped run.
- **Stop after the current turns** lets the agents finish what they're doing before the loop exits.
- **Stop now** saves the run at once. The agents in herdr can keep working. On **Resume**, Sloop reuses reports that finished meanwhile and waits for agents that are still busy. If a step still needs a report, the agent is asked to continue the same task from its saved progress, with the team's commits, working files and experiment log to keep it from repeating work. A replacement agent recovers from what's on disk, but not from the earlier conversation.

**Background writing jobs** (the slides, the plain words in Research Record, charts and explainers):
- A running loop owns its slide updates and plain-word rewrites, and they continue when you quit the app.
- Jobs the app runs itself stop when you quit. When you reopen the app, slides resume at their next unfinished stage (if no loop is running for the project) and plain words at the pieces still left; the stage that was running may run again. Saved progress expires after 24 hours or three automatic restarts. Visualization jobs don't resume; retry them by hand.
- **Cancel generation** in Overview Slides, Research Record or Visualization stops that job without stopping the research loop. Canceling slides also clears their queued updates. Finished pieces and earlier versions stay, and canceled work doesn't restart when the app opens.

### Command Center

The page for running the project, top to bottom:

- **Requests** appear at the very top, highlighted, only when something needs you:
  - **Questions from the agents**, each with its context: the team's work in plain words, its milestone, its report so far, and what it did last. Agents write questions as a decision brief: what happened, the crux, two to four options with upside, risk, cost and reversibility, where the team stands, and a recommendation. Clicking an option card fills in your answer.
    - *Ask a follow-up* gets a reply from the agent before you decide. It keeps waiting, with its context intact.
    - *Send answer* lets it continue. Your answer is recorded as a decision, with the full question, under the team's milestone.
    - If you settle it in the agent's terminal instead, the request disappears by itself.
  - **Questions and proposals cluttered with file paths, IDs or jargon** are rewritten in plain words automatically, and so is every question from a team. A team's rewrite is told what the team is working on, its report for the step and your last answers to that agent, so it can say what happened in terms you'll follow. The agent's own wording stays one click away, under *Original agent wording*.
  - **Milestone proposals** from the planner, which you approve or reject in Research Record.
  - **Review outages.** If a reviewer crashes or ends without a valid verdict (an expired login or a used-up quota, say), the loop holds that review and shows the end of its terminal, with *Open terminal*, *Retry review*, *Restart agent & retry* and *Proceed single-reviewed once*. It never approves the step by itself.
  - **An agent waiting in its terminal.** The request says in plain words what it's asking, for example whether to install an update or to run a command, and shows the command. If its terminal shows a menu, its options are buttons: click one to choose it there. Sloop checks that the menu hasn't changed since you saw it, and an option that would close the agent's program asks first. When Sloop can't read a menu, the request shows what the terminal shows, with *Open its terminal*.
  - **Fired triggers** (until you press OK) and **a team stopped by an error**.
  - **A suggested code cleanup**, last: when a milestone is done and the code has grown since the last cleanup, or when it has grown by half (`CLEANUP_SUGGEST`, `CLEANUP_GROWTH`). *Choose options…* opens the cleanup's options (see File Explorer below); *Not now* asks again only after the code grows further.
- **Current Status** summarizes the run in one or two sentences. It stays visible above Project Brief even when you collapse the brief. While the loop runs, the status updates every 15 minutes, even with the app closed.
  - Use **↻** beside the timestamp to refresh just the status with the selected Project Brief model. Change **Settings → Current status refresh interval (minutes)** (`BRIEFING_STATUS_MIN`) or set it to 0 to disable the timer.
  - If a result is corrected or a checkpoint is rolled back, Sloop checks whether the saved summary still applies. It can show the last reviewed step while waiting for a refresh. Sloop checks whether figures appear in current evidence. To verify which method did better, open the comparison.
- **Working hypotheses** shows the latest revision, even when a test ruled out the explanation. Click through to the specific update in **Hypotheses & dead ends** to see the evidence, objections and proposed next test.
- **Project Brief** gives an independent, read-only summary of the run. **Big picture** explains the scientific goal and how the current milestone serves it. Recent changes, sticking points and next steps point to relevant evidence, including contrary results. Follow links to individual experiments, changes of mind and Knowledge. A separate count links to steps and checkpoints since your previous visit in this browser.
  - The full brief refreshes after each checkpoint (`BRIEFING_AFTER_CHECKPOINT`) or when you press **Refresh** in its header. Each full refresh includes a new status and restarts the timer.
- **Run health and storage** appear only when there's a problem: single-reviewed steps, a team holding up a checkpoint, a very long turn, or disk space. Sloop warns when free space drops below `DISK_WARN_FREE_GB` (20 GB), pauses the run below `DISK_PAUSE_FREE_GB` (5 GB), and flags a checkpoint that grew the project by more than `DISK_SPIKE_GB` or large files committed to git. *Inspect* (or *Clean up storage…* in the File Explorer) shows where the space went and frees it.
- **Schedule** lets you turn **Pause after each task** on or off for the rest of the run. You can also request a checkpoint after the current steps, pause once after the next checkpoint or step, get a notification after the next step, or add a custom watchpoint. You can cancel active one-time triggers above Current Status in Command Center.
  - A custom watchpoint fires when an agent explicitly reports the condition met, with evidence. A scheduled pause or stop takes effect before teams leave the checkpoint. Independently running jobs can continue.
- **Teams:** what every agent is doing right now. When a team waits on a long experiment, you see the live end of its log. Clicking an agent opens its terminal in the **Agents** tab.
- **Direct the Planner** opens from the **Planner** button beside **Advisor** on any tab. Use Planner to steer a running or paused project and Advisor for read-only questions. They share the right side of the window. Switching between them keeps each draft in place. Sloop remembers which one you left open for each project. A blue dot on Planner signals an unread reply. Requests and completed-task handoffs stay in Command Center even when the drawer is closed.
  - Tell the planner how to steer in plain words (*"try approach B in parallel"*, *"stop chasing the last half-point"*, or persistent constraints like *"never touch split X"*). The planner keeps durable human constraints in `NOTEBOOK.md` (`## Human constraints`), prunes them once superseded, and propagates active ones into team directives. The private transcript shows each reply and what the planner did or queued. Enter sends, Shift+Enter adds a line and ↑ in an empty box recalls an earlier message. Scroll up for history or use **Latest** to return to the newest reply. One-off notes for a team show as chips on that team's card, where you can withdraw them.
- **Checkpoints** (with *Roll back*), folded away by default.

The header also has **Search** (⌘K), **Settings**, **Export snapshot** and **Show in Finder**. The page updates live as the run moves.

System notifications come only for what needs you: questions, review outages, proposals, fired triggers, an agent waiting in its terminal, and errors that stop work. Away from the Mac, the phone remote sends the same moments to your phone (see [From your phone](#from-your-phone)).

### Research Feed

Below Command Center, and also when no loop is running: every step, checkpoint, question and decision, newest first.
- **Each step** shows its team and milestone, the coder's summary, *Predicted* and *Observed* side by side for experiments that stated a prediction first, its commits (click one to see it in the File Explorer), and the record changes it proposes. A reviewer's verdict shows only when it wasn't OK: asked for changes, off track, skipped or single-reviewed.
- **Checkpoints** are dividers with the planner's summary and each team's new assignment.
- **Questions** appear with your answers.
- **Filters:** a team, a kind of entry, a milestone.
- **What's new:** entries since you last looked are marked until you press *Mark all as read*.

### Overview Slides

A project with a record gets a slide deck that explains it. Where Research Record and the Research Feed track the work, the deck tells the project's story in terms of its ideas, for someone from a neighboring field.

**How the deck is organized**, in three acts:
1. **The system.** A cover and the scientific objective, then the whole system on one page, then two slides for each of its main technical pieces: the idea (what it does and why it's needed) and the method (how it works, traced through a running example). The pieces come from [`CAPABILITIES.md`](#the-project-record) when the project has one.
2. **The milestones, in order.** A map of all milestones, then each milestone: which pieces it tests, what was found and what it means, with planned experiments clearly set apart from finished ones.
3. **Where the system stands.** The same pieces again, each with its status, what works today and what's left. Optionally the decisions and next steps, and an appendix.

**How it's made.** A separate **reporter** agent writes the deck, separate from the teams so they never wait for it:
- **From checked plain words.** Before each update, Sloop gathers the story contract, the milestones, findings and claims in the same plain words Research Record shows, each claim's status (which sets how firmly a slide may state it), what changed since the last deck, the project's terms, and the brief's big picture. The agents' own wording is used only to check numbers. After a checkpoint, the update waits for the plain words to be rewritten first, for at most `SLIDES_PLAIN_WAIT_SEC` (15 minutes).
- **Story first** (`SLIDES_STORY`). The reporter keeps a short story contract (`story.md`): the audience, the main point, the key findings, the running examples, which terms to teach and which to avoid, and what stays out of the main story. Then it writes the deck's headlines alone, as a storyline. Code checks that every key finding is covered, that each claim cited exists, and that no slide uses a concept before the slide that teaches it. For a new deck, or when the storyline's shape changes, a critic model also reads the headlines alone to check that they tell the story. Only then is the HTML written.
- **Automatic checks** catch broken structure, slides that are too long or full of numbers, internal names, undefined acronyms, numbers with no source, headlines that overstate a claim still being tested, and stock filler phrases. A failed check gets one automatic fix. The limits and word lists are in `rules/slides-lint.md`.
- **A two-part review by another model** (`SLIDES_COLD_READ`, `rules/slides-review.md`). First a **cold read**: from an empty folder, the reviewer sees only the deck's text and answers the questions a newcomer would ask. Then an **accuracy check** against the record: are the numbers, statuses and caveats right, and is anything jargon-heavy or too thin? With Chrome installed, the reviewer also gets a picture of every slide and a list of slides that overflow or show broken images. A deck that fails gets a revision.
- **Fit.** A slide that's too full gets smaller text, and the app records which slides overflowed or shrank a lot so the next update can split or trim them.

Use **Generate slides** for the first deck. After that, choose the action that fits your goal.

- **Update** brings the latest deck up to date with new work, even when the loop is stopped. The reporter returns only the slides to replace, add or remove. Sloop keeps the rest intact, checks the overall story and focuses the visual review on the affected pages. **Up to date** means there is nothing new to check. A check that finds no relevant change creates no version.
- **Regenerate** rebuilds the whole deck and rechecks its story. Use this once for old Markdown decks or decks with duplicate slide IDs.
- **Ask for a change…** gives the reporter a specific request, such as “add a slide comparing the two ablations.”

Automatic checkpoint updates still follow `SLIDES_AFTER_CHECKPOINT`.

**Reading it:**
- **What changed in version …** lists new slides, changed takeaways (*was → now*) and new evidence. **Compare with v{N-1}** shows a changed slide beside its previous version, with a text diff.
- **Storyline** (next to *Slides*) shows the whole argument as numbered headlines grouped by act, so you can read it in a minute. Click a headline to jump to its slide. **Edit story** opens `story.md`. Your edits take precedence over the reporter's rewrites and start a fresh update.
- Links to a milestone or claim open it in Research Record. Choose the writer and reviewer models in the toolbar.

**Exporting:** *Export HTML* downloads the deck as one self-contained file, with a *Start here* slide for newcomers after the cover and a closing list of the terms the deck uses. From the Storyline view, an option adds a five-question *Check yourself* quiz. *Print / PDF* opens the deck in your browser to print.

The deck is `.herdr-loop/slides/deck.html`, one `<section>` per slide, with its earlier versions beside it. At each checkpoint it's copied, with `story.md`, into `research/slides/` and committed with the record. The app strips scripts and unknown styles before showing it.

### Research Record

Where the project stands, organized by its objective and milestones rather than by steps.

**In plain words first.** The agents write the record to be precise, which makes it hard to follow if you weren't there. After each checkpoint (`PLAIN_AFTER_CHECKPOINT`), a separate read-only model rewrites the pieces whose record text changed, active milestones first. It uses the same running examples and term choices as the slides. Automatic checks catch file paths, internal IDs, coined jargon and number dumps. Then a second model from another provider does a blind cold read (`PLAIN_COLD_READ`) followed by an accuracy check against the record, which catches both untranslated jargon and summaries thinned out until they say nothing. Pieces that fail get one revision. **Update N changed** writes summaries only for the pieces that are new or changed since the last ones were written (the toolbar says *Up to date* when there are none). **Rewrite M\<n\> from scratch** and **Rewrite all from scratch** throw the summaries away and write them again, for example after choosing a different writer. Choose the writer and reviewer models in the toolbar. The plain words are kept apart from the record (in `.herdr-loop/plain.json`), never in `research/`.

What the tab shows:
- **The scientific objective**, then each **milestone** with its status, a count of its findings and claims, and whether a team is working on it now.
- **A milestone's page** leads with **where it stands**, what's **being worked on now** (click to see the assignment the team actually got), and how each of its **"done when" criteria** is going: met, partly met, not yet, or no longer needed. A folded **map** draws how the claims support the findings, and the findings the milestone.
- **Findings** come next: what the project has learned toward the milestone, each with why it matters. The planner writes them, and their status follows from their claims: *established* when every claim under them is supported, *emerging* while some are only proposed, *in question* when one is contested or refuted.
- **Claims** are folded under their finding. Each says why it stands where it does and what work it came from. *The evidence* lists each source with a sentence on what it shows; click a source to open it. Then comes who changed the claim's status, when and why. *Pre-registered* requires a confirmation prediction and evidence that registration preceded observation. Sloop checks the captured registration against the file or uses independent science review of an external record. *Independently reviewed* means a different agent supported the claim. *Replicated* requires the science reviewer to identify two current experiments from distinct result lineages and confirm that the repeat agrees with the original. A correction needs fresh review. *Challenge this claim* marks it contested and tells the planner why. *View code* and *Visualize evidence* open the File Explorer and Visualization tabs.
- **Technical capabilities**, when the project has them: each piece's idea, its current approach and its status.
- **Hypotheses** tracks explanations under investigation and why the team revised or ruled them out. **Knowledge** brings together findings across studies, with links to sources.
- **Experiments** groups compatible comparisons and keeps runs from the same step together when possible. A step batch can include unrelated tests. Open a group to see predictions, raw metrics, controls, links to claims and later interpretations. **Key evidence** narrows the view to cited or designated results. Filters also search older pages. Use **Table** to sort and select two runs to compare.
- Each new directive can specify `### Kind`. **Scout** maps unfamiliar behavior, **Test** checks a prediction or comparison and **Build** verifies a tool needed for research. Confirmation always uses Test. Sloop asks the planner to reassess prolonged builds. Older work without a recorded kind stays unlabeled.
- When automatic plain-language updates are on, each refresh covers up to 20 recent or key experiment groups. Use the summary controls in Experiments for older groups or individual runs on demand. Summaries stay available in snapshots.
- **The planner's proposals** to change the milestones, at the top, with *Approve* and *Reject*.
- **Not tied to a milestone** (work that advances none of them) and **Your decisions** (your answers and milestone decisions).

Changes made during a run wait for the next checkpoint, and the tab marks them as waiting until then. *Edit the objective and milestones* opens the [editor](#setting-up-the-record).

### Visualization

Ask for a chart of experimental results or an interactive explanation of an idea, even when the loop is stopped. Describe what you want to see in **Visualization**, press *Visualize* on a data file in File Explorer, or choose *Visualize evidence* on a claim.
- **Data you can trace.** For a chart drawn from data, the model writes a small extraction script, and the chart is drawn from what it returns. The script runs in a sandbox with no network that can't change the project, and every file it opens is logged. A **Data used** table under the chart maps each series to its experiment, milestone and files. *Edit sources* changes them and redraws.
- **Only comparable data, unless you say otherwise.** The default scope, *Current & comparable only*, never fills a gap with old, superseded or retracted runs; anything left out is named on the figure. *Allow historical comparison* lifts that, and *Only selected sources…* limits the script to the files you choose (enforced while it runs).
- **Plain captions.** Labels use the project's terms instead of field names, and each chart gets a **Takeaway**, **How to read this** and **Caveats**.
- **Checked by a second model** (`DATAVIZ_REVIEW_MODEL`) for accuracy, comparability and clarity. With Chrome installed, it also sees the chart rendered at wide and narrow widths. A figure that fails gets one revision; if problems remain, the figure says so.
- **Refresh without a model.** When the source files change, the chart says it's out of date, and *Re-run data* runs the same script again.
- **Explainers** (interactive diagrams of an idea) are labeled as illustrations. **Export HTML** saves a figure as one offline file, with its caption, caveats and sources.

### File Explorer

A read-only browser for the project's code and history.
- A file tree that respects `.gitignore` and hides secrets such as `.env`, a filename filter, syntax highlighting, line numbers you can click (Shift-click for a range), rendered or source view for Markdown, and each file's commit history.
- **From the research to the code:** *View code* on a claim, *Code* on an experiment, *View step code* in the Research Feed, and any file or commit link in the app open the files involved, with the changed lines highlighted.
- **And back:** a file that claims or experiments cite shows *Referenced by* links to them. Data files have *Visualize*, and *Ask Advisor* sends the file, or the lines you selected, to the Research Advisor.
- **The top line** shows the project's lines of code (its source files in git, not data, notes or vendored libraries) and its size on disk (everything in the folder, git's history and Sloop's files included).
- **Clean up storage…** shows where the space went (your files, git's history, Sloop's own files, and the largest items) and frees Sloop's own files. Tick what may go, each with the space it frees: finished teams' working copies, old run and step archives and old slide versions (keeping the newest few; you choose how many), older versions of visualizations, old logs, and compacting git's history. Two start unticked because what they delete can't come back: finished working copies that still hold files of their own, and compacting git's history, which also drops the tags that keep the steps a rollback undid (git then deletes those steps, at once or within about a month). *Delete selected* asks once more, listing what goes. It never touches your project's files or experiment outputs. You can also set a soft disk budget for the project here.
### Refactoring and code cleanup

Open **File Explorer → Clean up the code…**. Add any boundaries you want the planner to respect, such as “simplify the experiment runners and keep the plotting API stable.” If the run is stopped or paused, you can have Sloop pause again afterward. A thorough cleanup can take hours.

- **Light** gives Team 1 about two steps to check unused code, old versions, one-off scripts, notes and file headers.
- **Thorough** also performs grounded architectural refactoring: unifying duplicated implementations into canonical interfaces, splitting oversized monoliths along clear domain seams, and aligning module boundaries with upcoming capabilities and milestones (`CAPABILITIES.md`, `MILESTONES.md`) while guarding against speculative over-abstraction. Choose **Pause them** on a Git branch to let teams refactor together. **Keep them working** leaves other research running and assigns cleanup to Team 1 alone. Projects without a Git branch also use a single team.

For a thorough cleanup with research paused, the checkpoint waits for outstanding steps and jobs. Sloop preserves the research sessions and starts fresh contexts with the same role settings. Each team inspects the code independently. The lead establishes a bounded behavioral verification baseline (fast unit/integration and deterministic golden checks within `CLEANUP_BASELINE_MAX_MIN`, asking before launching heavier suites). The planner acts as lead architect and assigns disjoint paths to teams in separate Git worktrees, up to `MAX_TEAMS`. Later waves can depend on earlier ones. The default limit is four waves (`CLEANUP_STEPS`).

The bug and science reviewer slots become **correctness** and **architecture** reviewers. Both review each assignment and the combined result. The lead reruns the exact recorded baseline suite. Sloop requires a passing test report for the integrated commit and both approvals before fast-forwarding your branch. It pauses on conflicts, unexpected edits or missing evidence. Command Center shows **Refactor progress** across baselines, planning, code changes, verification and applying changes. The bar advances by stage and merged wave. A percentage next to a test suite covers that suite alone.

If a check reports an issue while Sloop is monitoring a job, let the job finish. Sloop reviews the results automatically. **Requests** shows any questions or reviews that need your input. If the baseline runs reliably with documented pre-existing failures, Sloop records them, shows a warning in Command Center, and continues to planning while validation enforces zero new regressions. If the test environment is broken or no usable baseline can run, Sloop pauses so you can inspect the report and choose **Resume** to retry. Reports live under `.herdr-loop/checkpoints/cNN/refactor/`. See [the cleanup rules](rules/cleanup.md).

**To interrupt or upgrade a cleanup**, choose **Stop** and then **Resume run** in Command Center. **Stop now** can leave an agent finishing its turn. Sloop reconnects and checks saved reports. An older thorough cleanup with research paused transfers at the next safe boundary, keeping its commits and waiting for any active job. Starting a new run archives the old one.

### Agents

A live terminal into every agent in the loop, the same terminal herdr shows. Watch, answer an approval prompt, or type to an agent directly. *Reset context* and *Restart process* are in each agent's header.
- **Typing holds the agent.** Once you type into an agent's terminal, the loop won't send it a new task until 60 seconds after your last key (`TYPING_HOLD_SEC`), and then waits for it to finish answering you. The bar above the terminal shows when an agent is held. *Keep holding* holds it until you press *Hand back*.
- **Selecting text:** the terminals use the mouse, so a plain drag goes to the agent. Hold **Option** and drag to select. ⌘C copies, ⌘V pastes and ⌘A selects everything. (On Linux: Shift-drag, Ctrl+Shift+C.) When an agent copies something, it lands on your clipboard too.
- Terminals keep working while the loop is stopped, since the agents keep running in herdr.
- Only one window can type into an agent at a time. If its terminal is open elsewhere, you get a *Take over* button.

### Research Advisor

A read-only chat, opened with **Advisor** at the right of the tabs, for understanding the project without touching it.
- **What it's for:** what a claim rests on, what a term means in the running example, the weak points of an argument, a pre-mortem on a decision, why the plan changed, what a slide shows. Quick prompts (*Walk me through this*, *Pre-mortem*, *Red-team it*, *Explain w/ example*, *Catch me up*) and a **Plain / Technical** switch set the depth.
- **Team activity** asks what each team is doing and where it may be blocked. On every question, including follow-ups, the Advisor gets a fresh guide to the saved plan, team task cards, recent reviews, handoffs, job markers and published lessons when learning is enabled. It can follow those links into each team's checkout. The guide can lag work in progress. It doesn't include live terminal conversations or give the Advisor control of other agents.
- **Asking about one thing:** the small *Ask* button on a milestone, finding, claim, piece of work, feed step, term or request (and *Ask Advisor* on a slide or file) opens the Advisor with that item attached. Selecting a passage of text shows an *Ask Advisor* button that does the same with the text.
- **It can read the project but not change it.** On macOS, the app runs it so that any write inside the project's folder is refused, whatever the tool tries. On Linux it relies on each tool's own read-only mode, which Codex and Antigravity don't always respect.
- **Changes come back as drafts.** Ask for a change to the slides, and the reply ends with a request for the reporter. Ask for a change to the milestones or the work, and it ends with a message for the planner. Ask for a plot, and it can offer an *Open in Visualization* draft. *Send* passes a draft on, and *Edit and send* lets you reword it first.
- **Which model:** pick it in the Advisor's header (`ADVISOR_MODEL`, from the tools in `CHAT_MODELS`). Each runs as its command-line tool on your own subscription.
- **Conversations are kept** per project in the app's state folder, not in the project. If you switch models partway, the new one gets the conversation so far. *New conversation* starts afresh, and the drop-down at the top goes back to an earlier one.

### Exploration and confirmation

The planner records changes in understanding in the hypothesis ledger. Open **Research Record → Hypotheses** for the live ledger and closed explanations. The Feed distinguishes the team's assignment at launch, predictions reported alongside a result, and the planner's later interpretation. A long job keeps its original assignment across replanning and restart.

A single informal prediction can cover a sweep. Compare the outcome with the expectation and diagnose surprises before trying more variants. Initial observations can help form a hypothesis.

Each research team starts in **exploration**. Reuse authorized development data, sanity-check the measurement before sweeping, and log the full trial table behind one development result. Both reviewers check each step, including background launches. A useful negative can finish a directive. Pre-registration is optional for routine probes. Project instructions in `.herdr-loop/NOTES.md` and existing data restrictions still apply.

**Start with a measurement.** The planner gives each team one question and asks for the cheapest real test in the first step when feasible. One preparation step is normal. Keep the registry, trial table and short step report current. Save optional documentation and inventory updates for a checkpoint. The planner checks old notebook constraints against their sources and distinguishes `[always]` from `[confirmation-only]`. Unclassified constraints, explicit instructions and mandatory project checks stay binding.

Both reviewers check the change and the evidence needed to trust it. They skip unrelated suites and optional improvements. Sloop caps higher review effort at medium for exploratory steps where supported, using low if that is the only lighter Antigravity variant. Pinned agents retain their settings. Checkpoint and confirmation reviews use the configured effort. Changing effort can start a fresh reviewer session.

**When preparation keeps repeating**, the science reviewer distinguishes measurements, real experiment launches, preparation and external blockers. A useful negative counts as a measurement. A rehearsal still counts as preparation even if it logs metrics. The Feed shows the classification. Command Center shows measurements and average elapsed review time over up to ten recent exploration steps, counting the two parallel reviews once.

- After one preparation step the next card reminds the team to run a real test. After two, the cards and Command Center warn about the delay.
- At three, the planner revisits the assignment locally when possible, otherwise at a checkpoint. For a genuine blocker or new component the planner can justify extra preparation with a `PREP_EXCEPTION:` line giving the reason and next measurement.
- At four, Sloop requires a full checkpoint even with an exception. Existing review objections and scheduled checkpoints can still trigger one earlier. Measurements and real launches clear the count. External blockers and unclassified steps leave it unchanged. Confirmation, cleanup and job objection follow-ups are excluded.

Ask the planner for **confirmation** when a candidate is ready for a formal test. In that workstream of `PLAN.md` it writes

```markdown
### Mode
confirmation
```

A new directive without a mode defaults to exploration. Jobs retain their launch mode. Confirmation freezes the candidate, registers predictions and thresholds before observation, audits exposure and requires independent verification on protected evaluation data. Revising the method returns to development. A rollback cannot make exposed data fresh.

The project record can support a claim scoped to development. Held-out criteria require confirmation evidence. An optional `[confirmation]` prefix on a milestone title or a “Done when” criterion adds a minimum closure check for one independently supported claim backed by a confirmation result. Reviewers still check each criterion separately. Legacy results without a known mode do not qualify for this check.

After upgrading, stop and resume an existing controller to load the new assignment logic. Interrupted steps retain their original cards.

### Protecting files and data

To opt in, put literal project-relative paths in `.herdr-loop/guards.json` before starting a run. Either list can be omitted.

```json
{
  "frozen_paths": ["protocol/baseline.json"],
  "sealed_paths": ["data/audit"]
}
```

- **Frozen paths** must be tracked in Git. Sloop checks for pending changes before dispatching a coder and compares the checkout with the starting commit after the turn. It also checks before merging team branches or promoting a swarm result. If a check fails, inspect the changes and restore the protected version before resuming. Sloop never undoes edits automatically.
- **Sealed paths** must stay out of Git. Sloop skips the entire shared parent (here `data`) when linking folders into new team or swarm checkouts. An existing isolated team checkout containing the protected path needs attention before its next coder step. Sloop leaves existing links and permissions alone.

These checks catch accidental changes and sharing. They cannot detect every read, transient edit or access through another program or machine. Keep genuinely sealed data under a separate evaluator's control, outside the agents' reach.

**Experiment spending.** Set a budget in the standing instructions and use an independently enforced limit where available. Sloop sees agent launches and reports. A script on another machine can spend money without sending Sloop any usage events. A hard shared limit would require all workers to use a controlled service that holds the credentials, reserves an upper bound before each call, refuses calls when cost or remaining funds are unknown and reconciles actual charges. A local log or a billing alert alone cannot enforce that limit.

### Search and terms

- **Search** (⌘K) looks through milestones, findings, claims, reviewed experiments, the feed, slides, decisions and file names. Search includes all retained feed and decision rows. A reviewer’s objection becomes searchable as soon as the step finishes review.
- **Look in archives** appears in search when older objections are missing. It reads retained reports in batches and saves a local copy of eligible excerpts. You can close search and continue later. Gaps can remain if a report is missing, ambiguous or unreadable. An explicit reviewer follow-up can link an objection to a later correction.
- **Terms explain themselves.** Terms from the objective's `## Terms` list, from the brief, and common research terms are underlined throughout the app. Hover or click one for a short definition, with *Ask Advisor* for more. Select (or Option-click) any other word or short phrase for an **Explain** button; its explanation is saved for the next hover.

### Agent Skills

Open **Agent Skills** to see the Skill Bank. Amber cards are labeled **Mistake to avoid** and green cards are labeled **Method to reuse**. Each lesson starts with what to do and explains when to try it, why it matters and when to skip it. Open **Sources and scope** to see which work the lesson applies to and where the evidence came from.

**Project instructions** under Direct the Planner shows your current constraints and their original wording. For an audit, expand the planner’s internal scratchpad in Agent Skills to read the original `NOTEBOOK.md`. Its contents are no longer summarized separately.

With learning enabled, opening Agent Skills in **Plain** sends new or changed instructions and approved lessons to the summary writer and reviewer. The reviewer checks for missing conditions, limits and exceptions. Sloop saves each approved summary immediately. It sends only rejected items back to the writer with the previous draft and corrections, for up to three revisions per refresh. If more work is needed, **Refresh** continues from the saved feedback. Within each group, mistakes appear first, followed by methods to reuse. Each lesson shows its complete plain summary when available. Otherwise, it shows the full lesson. **Original** always shows the source text. Switching views lets work in progress finish. **Stop summaries** cancels the current pass.

When you opt into learning, **All teams (automatic)** is the default. The planner checks evidence at full research checkpoints, keeps up to **48 lessons** (at most **16 project-wide**) and selects useful ones for each new assignment. There’s no separate approval step. Each coder can receive up to two strategies and one warning within 320 words on the first task card. A team may get no suggestions if none apply. Independent reviewers and swarm explorers receive no automatic advice.

- **New projects** can start learning at ordinary checkpoints. Leave **Learn from completed reviews** checked on the first launch form to enable Automatic, or clear it to stay Off. This does not start a historical review.
- **Existing projects** keep their saved mode. To switch, choose **All teams (automatic)** and click **Apply**. You can also choose **One team** or **Planner only**. In the latter mode, the planner can save and use lessons without sharing them with coders. **Off** stops learning and delivery while retaining saved lessons.
- **Skipped lessons and proposals** explains validation failures. If a warning lacks a recorded reviewer objection, Sloop skips it and keeps independent, supported entries. An invalid revision cannot nominate the old text in its place. A stale proposal or one that exceeds the bank limit is rejected as a whole.

**Where a lesson applies.** The Skill Bank groups project-wide lessons first, then lessons for active milestones and workstreams. Expand **Other milestones and workstreams** to see dormant ones. A lesson can guide planning, coding or both. A team receives advice only when the planner selects it and the research mode matches. For example, a shortcut marked **Exploration only** stays out of confirmation cards.

**What supports a lesson.** A project-wide warning needs one documented reviewer objection. A project-wide method needs completed steps accepted by both reviewers across at least two workstreams or two milestones. A combined lesson needs evidence of its own. Suspending one of its supporting lessons also pauses the combination. Restoring the same lesson makes the combination available again if all its other checks pass. A change to a supporting lesson requires the planner to reassess the combination.

**Reusable checks.** Open **Sources and scope** to see supporting lessons and any linked repository helper. The planner checks that the helper went through the normal review process. Sloop verifies the committed file and checks the team's copy before including a usage hint. If the file has changed or is missing, the text can still appear without the hint. Sloop never runs a helper automatically.

**Reviewing past work is optional.** The planner already learns from a sample of recent and older work at full checkpoints. If you're importing a project with substantial earlier work, the [import invitation](#add-a-project-and-start-a-run) offers a more thorough review. To revisit older work later, open **Settings → Agent Skills → Reanalyze project history** for the selected project. Check the sources and click **Start review**. This starts immediately and leaves the project's sharing settings unchanged.

The review uses multiple model calls. It defaults to **Claude Opus** with **High** effort (`HISTORY_MODEL`), independently of Project Brief. If Claude is unavailable, the built-in default falls back to an installed model. Your choice of model and effort applies to this review only.

- **With Sloop history**, the review automatically looks in archives for missing objections. It sends bounded excerpts from every eligible reviewed step and linked experiment to the model in batches, then compares candidate lessons with existing project knowledge. Sloop excludes terminal sessions, chat and `loop.log`.
- **Without reviewed steps**, expand **Sources** before accepting. Sloop selects up to 48 documents, reports and experiment logs and up to 40 recent Git commit subjects. It sends short excerpts to the model. Check the list for confidential material. These ideas are labeled **unverified**. The planner needs independent Sloop review evidence before it can publish one.

Project memory shows the active batch and elapsed time. After 15 minutes on one call, **Taking longer than usual** appears while the review continues. Each call has a two-hour limit by default (`HISTORY_REVIEW_TIMEOUT_SEC`). A timeout, model error or unusable reply triggers one retry. Sloop splits a failed reading batch in two and saves each half separately. Single cases and joint rankings retry intact.

You can switch tabs or keep researching. **Cancel review** or quitting the app interrupts the review. In **Agent Skills**, click **Resume review** to continue with the same model and effort. Sloop reuses completed batches whose inputs still match. **Dismiss** hides the reminder and keeps the saved work. To resume later or change models, use **Settings → Agent Skills → Reanalyze project history**.

Once the review finishes, its controls disappear. The planner considers up to 24 suggestions at the next full research checkpoint. It can revise, combine, approve or discard them. The **Skill Bank** section shows the lessons the planner has approved, including those learned from new work. Open **Sources and scope** on any lesson to check its evidence. Only approved lessons with supporting evidence can reach coders.

Use **Suspend** to prevent future use of an individual lesson. **Recent assignments** shows what was offered, the reviewed summary and any objections. An offer does not prove a method was used or that it helped. **Revision history** explains changes. Disabling delivery cannot retract context an agent has already seen.

The bank and delivery history live under `.herdr-loop/skills/`. The archive excerpts live under `.herdr-loop/recall/`. Neither is part of the project record or exported snapshot. Agents running as the same user may be able to read these files. Use separate environments where genuine blindness is required. See the [research memory plan](RESEARCH_MEMORY_PLAN.md) for eligibility, rollback and pilot evaluation.

#### Bringing earlier work into Hypotheses and Knowledge

Existing projects keep their run and project record. At the first ordinary checkpoint after upgrading, the planner checks for unresolved notebook ideas or gaps in Knowledge when earlier findings exist. This uses the regular planning turn. A deeper retrospective review is optional. You can preview what is eligible for a one-time historical review from the Sloop directory.

```sh
python3 herdr_loop.py backfill --repo /path/to/project
```

To request a draft, add `--model claude:opus@high`. This sends the working hypotheses, ledger summaries, Topic titles, established findings and brief result labels to your Claude CLI in one tool-free call. It uses your quota. Only current results from steps approved by both reviewers qualify. The review covers up to ten explanations and eight Knowledge entries. Large records exceeding the single-call limit can use ordinary planner checkpoints instead.

Read `.herdr-loop/backfill-proposal.json`. Check that the chosen comparisons support each interpretation and that suggested notebook aliases refer to the same explanations. Delete unwanted entries from the arrays. The preview command rechecks the draft without calling a model. Once the loop is idle and paused or stopped, run the same command with `--apply`. Sloop checks for changed sources and makes a local commit limited to the two ledgers. It leaves the notebook, original predictions, results, claims and milestone decisions intact. Move the draft aside before requesting another review.

**Research Record → Hypotheses** separates retrospective entries from current assignments. Their dates identify the review, and they never count as advance predictions. A planner can revisit a historical entry through a new update. Knowledge entries link back to the original findings. **Settings → Agent Skills → Reanalyze project history** separately prepares reusable lessons for the planner.

### Sharing a snapshot

**Export snapshot**, in the header, saves a read-only copy of the project as one HTML file in your Downloads folder, to email or share however you like. It opens offline, with nothing to install, in any recent browser (Chrome, Safari, Edge or Firefox from 2023 on).
- **What it shows:** Current Status, the Project Brief and Research Feed, Research Record, the slides (including the Storyline view) and saved charts and explainers, as they were when you exported. Whoever opens it can look around but can't change or run anything.
- **What else is in it:** previews of the files the record points to and of its images. Commits keep their message and list of changed files.
- **What it leaves out:** the agents, the Advisor, the File Explorer and source code, search, the app's token, and your computer's file paths.
- Before saving, the dialog shows what's in it and how big it is; a typical project is 3 to 5 MB. Anyone who gets the file can read everything in it and pass it on.

### Settings and models

**Settings** (in the header) edits `herdr_loop_config.py` safely. It covers:
- In **Agent Skills**, choose a model and thinking effort for **Summary writer** and **Summary reviewer**, then click **Save settings**. The defaults are Claude Opus High (`MEMORY_MODEL`) and Gemini 4 Neon High (`MEMORY_REVIEW_MODEL`). The choices apply to new and changed summaries across all projects. Sloop keeps existing summaries. The Research Record reviewer and the model used to [reanalyze project history](#agent-skills) have separate settings.
- **Loop agent models:** the tool, model and thinking effort for the planner, the coders, the bug reviewers and the science reviewers. Each applies to every team. A running loop restarts each affected agent with its new model before that agent's next task (or right away when you resume a run). The restarted agent starts with an empty context.
- **Network access** defaults to on for coders and planners and off for reviewers and swarms. Changes are saved for the selected project. The four switches cover coders, the planner, bug and science reviewers (including headless reviews), and swarm explorers and synthesizers. Each applies across teams and follows the role when you change models. The original Codex switch carries over as individual coder grants. An explicit role list such as `PLANNER_NETWORK_PROJECTS = []` still restricts access to the listed projects. During a swarm, planners and reviewers keep their own settings and brainstorming stays tool-free.
  - Saving a change restarts affected agents with fresh context before their next task. Running tasks keep their current access. Sloop leaves the provider’s filesystem policy in place.
  - Off tells the agent to work locally. Codex enforces the switch for workspace-write commands, including SSH, rsync and API calls. No edits to `~/.codex/config.toml` are needed.
  - Claude Code and Antigravity can still have network access when off. Where session settings are available, Sloop requests a strict host allowlist for sandboxed Claude commands and denies WebFetch and WebSearch when off. Turning access on restores Claude’s own policy. Antigravity gets a session rule allowing or denying URL reads alongside existing permissions. Sloop leaves custom `--settings` arguments alone. Provider and custom sandbox rules can still block connections when on.
- **Swarm exploration:** whether the planner may suggest swarms, their size, and the model and effort for each explorer and for the synthesizer (see [Swarms](#swarms-trying-several-approaches-at-once)).
- **Loop & automation:** how many teams may run at once (`MAX_TEAMS`), how often to checkpoint, whether to refresh the brief, slides and plain words after checkpoints, how often each agent's context is compacted or cleared, and the storage limits.

Models for everything else are picked right where they're used, each as a *model* and *effort* pair: the Project Brief, the plain words in Research Record (writer and reviewer), Overview Slides (writer and reviewer), Visualization (builder and reviewer) and the Advisor. By default, a surface's reviewer comes from a different provider than its writer. The default models are listed in `herdr_loop_config.example.py`.

The app follows your system's light or dark mode. Its server listens only on your own machine (127.0.0.1) and requires a secret token, kept in `~/.local/state/herdr-loop/app.json`.

## How the loop works

### The agents

- **Planner** (Antigravity by default, in its own herdr workspace): owns the objective, the milestones, a running notebook and the plan. It decides when to split the work into parallel workstreams, and it's who you talk to. It takes the reviewers seriously on correctness, but it's told to be ambitious and to steer away from minutiae.
- **Teams**, one per workstream (up to `MAX_TEAMS`, default 3), each in its own herdr workspace:
  - a **coder** (Codex by default) that works one step at a time and chooses its own steps;
  - a **bug reviewer** (Antigravity by default) that checks correctness, tests and reproducibility;
  - a **science reviewer** (Claude Code by default) that checks methods, validity, and whether the results support the claims.
- **Reporter** (Claude Code by default): writes the slides. It isn't on a team and isn't shown in the Agents tab; you steer it from Overview Slides.

The Project Brief, the plain words, the reviews of slides and charts, Visualization and the Advisor run as one-off, read-only calls to the agent tools rather than as agents in herdr.

### Steps, checkpoints and reviews

- **A step** is one piece of work by a team's coder, followed by both reviewers' verdicts. The coder writes a short summary for you and record lines for the claims it touches.
- **Long experiments** don't hold up a turn. The coder starts a job in the background and ends its step waiting for it. The loop wakes it when the job finishes (for at most `WAIT_MAX_HOURS`, 24), and Command Center shows the job's log meanwhile.
- **Checkpoints** come every `CHECKPOINT_EVERY` steps per team (default 5), or earlier when something looks off:
  - a reviewer says the work is drifting, or the coder says its assignment is done;
  - a team stops committing;
  - both reviewers ask for changes several steps in a row, or even one reviewer asks three times in a row (`TRIGGER_SINGLE_REVIEWER_CHANGES`);
  - an agent keeps writing reports the loop can't use.
- **At a checkpoint**, the teams pause, their work is merged, the reviewers assess the whole, and the planner updates the plan and gives each team its next assignment. Then the loop applies the record changes made since the last checkpoint and tags the result in git.
- **One team at a time when it helps.** When a team finishes its assignment while another is in the middle of a long job, `TEAM_LOCAL_REPLAN` (on by default) gives the finished team new work without stopping the others.
- **Delayed checkpoints** can allow limited extra steps with `DEFER_ROUTINE_CHECKPOINT` enabled. The planner marks eligible assignments with `CONTINUATION: INDEPENDENT`. They need separate checkouts, stable inputs and their own compute allocation. A question holds everyone at the checkpoint unless the coder or reviewer marks it `QUESTION_SCOPE: TEAM`. New work stops when the original steps finish, a limit is reached or a global request arrives. Record updates, slides and the brief still wait for the full checkpoint.
- **Reviewing a running job** can wake the coder early with `WAKE_ON_WAIT_OBJECTION` enabled. Sloop groups new blocking issues into one turn and remembers each reviewer's normalized MUST FIX text for that job. Rewording an issue can trigger another turn. The coder checks the job and its authority to act before any cancellation. Continuing the same job keeps its original timeout.
- **Reviews fail closed.** A review without a valid verdict is held, and you decide what happens (see Requests above).
- **Context and resets.** Compaction condenses a conversation. A hard reset clears it before the next task. Settings specifies when each role becomes due for a reset. A value of 0 disables that scheduled reset. Manual resets, rollback and recovery from repeated unusable reports still apply.
  - Coders and reviewers normally wait for the directive to be accepted or the workstream to change. They can keep working on requested fixes through a routine checkpoint, up to twice their turn threshold. If coder compaction is disabled, unavailable or failing, the coder resets at the ordinary threshold. A milestone switch or a strong drift signal can reset a team earlier. Fresh reviewers get the previous review to check outstanding fixes.
  - The planner keeps strategic decisions in `NOTEBOOK.md`. By default, Sloop requests compaction every 8 full checkpoints where supported. After 16, the planner resets when the project moves entirely to new milestones, or at 32 even if work continues. A local replan does not advance these counts.
- **Everything written for you** (step summaries, questions, replies) leads with a one-sentence headline and a few plain bullets on what changed: no run names, file paths or strings of numbers, and every technical term is explained or tied to a running example. Confirmation follows **Predict → Observe → Explain**, with predictions saved before observation. Routine exploration can start with a probe. These rules are in `rules/writing.md`.

### Parallel teams and git

- Team 1 works in your checkout, on the run's branch. Set `ISOLATE_LEAD_TEAM = True` to give it its own git worktree as well, leaving your working tree untouched between checkpoints.
- Every other team works in a **git worktree** under `.herdr-loop/teams/tN/` on branch `loop/<run>-tN` (or a full clone on older git setups). Worktrees share git's storage with your repo. Untracked top-level folders matching `SHARE_INTO_TEAMS` (patterns like `data`, `models`, `.venv*`) are linked into them rather than copied.
- At every checkpoint, each team's work is merged into your branch, and its worktree catches up. If a merge conflicts, team 1's coder resolves it as part of its next step. Uncommitted changes to tracked files in your checkout hold the merges until a later checkpoint; untracked files don't, unless a team adds a file with the same name.
- **Roll back** previews the affected decisions and running jobs. It checks for uncommitted changes before restoring the code and record to `hl-<run>-cNN`. Git tags preserve the displaced commits. Review `displaced.json` in the rollback checkpoint directory to recover selected decisions. Earlier approvals stay out of the new assignment. Check external jobs separately because stopping Sloop's monitoring can leave them running.

### Swarms: trying several approaches at once

When a team is stuck or at a fork, it can compare several approaches to the same problem. In **Direct the Planner**, write `Run a 3-explorer swarm on reducing prediction error`. This selects team 1. To choose a team, write `Run a 3-explorer swarm on t2 for reducing prediction error`. At a check-in, an explicit command asks the planner to plan the next assignment.

You can also select the explicit launch option in **Requests** (`SWARM_ALLOW_SUGGESTIONS`). Each approval applies once to a specific team, goal, assignment and set of limits. These commands allow one heavy local task at a time. Use **Cancel swarm** while a launch is pending. If a decision stays invalid after a repair attempt, Sloop holds the candidates for a retry.

- **Ideas first.** Each explorer (up to `SWARM_MAX_EXPLORERS`) gets the same brief and a different starting question, in a fresh session, and proposes three approaches. By default the explorers come from different providers (`SWARM_EXPLORER_MODELS`): explorer 1 uses the coder's model, and each other installed tool adds an explorer with the model of the first loop agent on it (planner, then bug reviewer, science reviewer, slides writer). To choose them yourself, set each explorer's model and effort in Settings (`SWARM_EXPLORER_1_MODEL` to `SWARM_EXPLORER_6_MODEL`); one left on Auto keeps the automatic choice. A change applies from the next round. The planner sees all the ideas without model names, groups them by how they work, and picks approaches from different groups. If you named every approach yourself, the team goes straight to building them.
- **Then build and compare.** Each explorer builds its approach in a separate worktree, and the team's reviewers compare the results. The planner can keep one, combine two (the synthesizer uses the coder's model unless you set `SWARM_SYNTH_MODEL`), run another round (up to `SWARM_MAX_ROUNDS`), or stop without a winner. `SWARM_MAX_LOCAL_HEAVY` limits how many heavy local runs (GPU or memory) go at once.
- The comparisons appear in the Research Feed. The briefs, proposals and grouping decisions are saved under `.herdr-loop/swarms/<id>/`.

### The project record

A project can keep a record of where it stands, organized by what it's trying to show rather than by when the work happened. It lives in `research/` in your repo, in git, so you and other tools can read it:

```
research/OBJECTIVE.md      the scientific objective, in your words, with a ## Terms list and running examples
research/CAPABILITIES.md   optional: the 3 to 6 technical pieces the approach needs
research/MILESTONES.md     the milestones, each with a status and "done when" criteria
research/findings.jsonl    the findings: what the project has learned, each over the claims that support it
research/claims.jsonl      the claims: specific results, each tied to a milestone, with its evidence and history
research/CLAIMS.md         the findings and claims, readable (written by the loop)
research/decisions.jsonl   your decisions: answers to questions, milestone changes
research/progress.json     the marks on each milestone's "done when" criteria
research/slides/           the slides and their story contract, as of the last checkpoint
```

The objective used to be called the goals, in `research/GOALS.md`. A project with that file has it renamed to `OBJECTIVE.md`, in a commit of its own, the next time a loop starts in it.

#### Setting up the record

For a project without a record, Sloop offers three ways:
- **Draft it with a model.** It reads the project, asks you what it needs to know, and drafts the objective, capabilities and milestones into the editor.
- **Import your documents.** A model turns your own planning documents into an objective and milestones, each linked back to where it came from (a `Source` line).
- **Write it yourself**, in the editor.

The editor has the objective as text, and a card per milestone: title, status, objective, "done when" criteria, what it depends on, and notes. You can add, reorder and remove milestones, or switch to the Markdown view. The model's chat stays beside the editor. The editor won't save milestones Sloop can't use, such as one with no title or two with the same id. With no loop running, saving writes the files and commits them. While a loop runs, your changes wait for its next checkpoint, and the planner is told what changed and why. A status the agents changed in the meantime stays changed. `rules/objective-and-milestones.md` says what makes a good objective and milestone.

You can also write the files yourself. Each milestone is a section:

```
## M1: Measure a trustworthy baseline
- Status: active
- Objective: Measure the baseline on held-out data.
- Done when:
  - held-out accuracy is reported with three seeds
  - the split is checked for leakage
```

The status is one of planned, active, done, blocked or dropped. A running loop notices the file and starts using it from its agents' next tasks.

Each capability in `CAPABILITIES.md` is a section too (`## C1: <name>`), with a **Status** (planned, partial, done, blocked or dropped), an **Idea** (what the piece must do; yours), an **Approach** (the current or planned method, which may start as "open, to be explored in M2"), a **Success bar** and the **Milestones** that test it. The planner updates the approach and status as experiments show what works. Capabilities keep the project anchored to *which pieces must work*, while milestones track *when and at what scale each is tested*. The slides use them as the system's pieces.

#### What changes with a record

- **Every workstream names the milestone it advances**, and so does every step that comes from it.
- **Agents record claims as they go.** An agent proposes a new claim only for a result that changes what the project believes about a milestone. Diagnostics, corrections and reruns become evidence on an existing claim, and the science reviewer merges near-duplicates. Each claim links its evidence (an experiment, a file or a commit), each with a sentence saying what it shows. Only the science reviewer can mark a claim *supported* or *refuted*, and never one it proposed itself. Either reviewer can mark it *contested*, saying what would settle it. The details are in `rules/claims.md`.
- **The planner sums the claims up as findings.** At each checkpoint it places every new claim under a finding (or starts one), rewords findings that later results changed, and drops ones that turned out wrong (`rules/milestones.md`).
- **The milestones stay yours.** The planner marks each milestone's status, keeps its "where it stands" line current and marks the progress of its criteria, but it can't rewrite the milestones. It proposes changes instead, with its reasons, and you approve or reject them in Research Record.
- **Only the loop writes `research/`, and only at checkpoints.** Changes the agents ask for wait until the next checkpoint, when every team is paused. The loop then applies them and commits `research/` on its own, so a step never leaves those files half-changed and merges stay clean. A rollback drops waiting changes, except yours.

### Customizing the agents

The agents' rules are Markdown files in `rules/`:

| File | What it covers |
|---|---|
| `writing.md` | How the agents write anything you read, including the decision brief for questions |
| `everyone.md` | Evidence standards, and when an agent should stop and ask you |
| `planner.md` | How the planner weighs its reviewers, how ambitious it is, when it runs work in parallel |
| `coder.md` | How the coder handles reviews and experiments |
| `bug-reviewer.md`, `science-reviewer.md` | What each reviewer looks for |
| `swarm.md` | When to suggest a swarm and how to compare approaches |
| `claims.md`, `milestones.md` | What counts as a claim and when it's supported; how the planner treats milestones, findings and capabilities |
| `objective-and-milestones.md` | How to write the objective, capabilities and milestones so a newcomer can follow them (for the planner and the record editor) |
| `setup.md` | How the model in the record editor works with you: what to read first, what to ask, what to draft |
| `reporter.md`, `slides-story.md`, `slides-kit.html` | How the deck is built: its acts, the story contract and storyline, and the HTML building blocks |
| `slides-review.md`, `slides-lint.md` | The slide reviewer's questions and scoring, and the limits and word lists for the automatic checks |
| `plain.md` | How the plain words in Research Record and in rewritten requests are written and checked |

Edit them freely. Each agent picks up a change with its next task, even mid-run. The mechanics the loop depends on (marker lines, file formats, report sections) stay in the code. `rules/README.md` has the details.

For one project only, add a [Standing Rule](#command-center) or tell the planner "from now on, …". Standing rules override the files in `rules/` where the two conflict.

### From a terminal

Everything in the app also works from a terminal, for example from scripts:

```
python3 herdr_loop.py run [--prompt "..."] [--fresh]    start or resume in the current repo (prints its own log)
python3 herdr_loop.py say "stop once the new model beats the baseline"
python3 herdr_loop.py msg t2-coder "why did you switch optimizers?"
python3 herdr_loop.py status | brief | pause | resume | stop [--now] | checkpoint | rollback c03
python3 herdr_loop.py proposals | approve mp1 | reject mp1 "why"   the planner's proposed milestone changes
python3 herdr_loop.py panel                                a text version of the dashboard
```

`python3 herdr_loop.py --help` lists the rest. Loops started this way show up in the app too. `gui.sh` opens the app and can be bound to a herdr key; `herdr-plugin.toml` is an optional herdr plugin with the same actions.

### From your phone

When you're away from the Mac, `python3 herdr_loop.py phone` puts the moments that need you on your iPhone (and Apple Watch) through Apple Reminders. It keeps one Reminders list, **Sloop**, in step with every running loop.

**It works only on a Mac, and only with an iPhone signed in to the same iCloud account as that Mac**, with Reminders turned on in iCloud on both. iCloud is what carries the list between them, so the list has to be in your iCloud account in Reminders, not under *On My Mac*. An Apple Watch paired with that iPhone gets the alerts too.

What it does:

- Each question, stuck agent, review that didn't finish, milestone proposal, fired trigger, team error and finished run becomes a reminder that alerts.
- What you can do about it is listed right under it, as reminders to tick: one per answer for a question (the recommended one says so), *Restart* or *Pause the run* for a stuck agent, *Retry the review*, *Restart the reviewer and retry* or *Go ahead with only one review* for a review that didn't finish, and *Approve the new milestones* or *Reject the proposal* for a milestone proposal. A proposal's reminder says why the planner wants the change and lists what it changes, milestone by milestone; the proposed milestones in full are in the app. A rejection from the phone can't say why; to tell the planner why, reject it in the app.
- Each project also has a status line (tick it to refresh it) and a *Pause the run* or *Resume the run* reminder.

Ticking a reminder under an item acts on it; ticking the item itself only clears it from your phone. Once it has acted, the item's reminder reads *Done: …*. If the item changed in the meantime (you answered on the Mac, say), nothing is sent, and a *Not done: …* reminder says why.

What it can't do, on purpose: approve an agent's own permission prompt (that means typing into its terminal), pass on anything you type, roll back, or change settings. A stuck agent can only be restarted, or the run paused.

How it stays safe:

- It opens no port and listens for nothing. It talks to the loops over their local sockets and to the Reminders app through `osascript`; iCloud carries the list to your phone.
- It acts only on reminders it made, for items that are still the same in the loop, within `PHONE_ACTION_HOURS` (12 by default), and each kind of tick sends one fixed command.
- Every action is logged in `~/.local/state/herdr-loop/phone.log`, and in the loop's log as "from your phone: …".
- The list holds the text of your questions. Turn on Advanced Data Protection for iCloud so that Reminders are end-to-end encrypted; without it, Apple can read them. Don't share the list: anyone it's shared with could tick.

To set it up, run `python3 herdr_loop.py phone setup` once. macOS asks to let the app you ran it from (Terminal, say) control Reminders; allow it. Setup makes a test reminder and times your tick from the phone. Then turn it on when you leave: with the **Phone remote** switch at the top of the app's Settings, or with `python3 herdr_loop.py phone` in a terminal or a herdr pane. The switch (or Ctrl-C, or `kill`) also stops it. Started from the app, it keeps running after you close the app, as loops do. Only one runs at a time, however you start it, and ticks made while it's off wait for its next start. While it runs, it keeps the Mac from sleeping when idle, so your loops keep going too; the display can still sleep, and closing a laptop's lid still puts it to sleep. `PHONE_CAFFEINATE = False` turns that off. `python3 herdr_loop.py phone clear` removes everything it made; the empty list stays until you delete it in Reminders. iCloud usually syncs within seconds, but on a bad day it can take minutes. Reminder alerts show on the Mac too; turn them off for Reminders in System Settings → Notifications if they bother you.

Its settings are `PHONE_LIST`, `PHONE_POLL_SEC`, `PHONE_ALERT_DELAY_SEC`, `PHONE_ACTION_HOURS`, `PHONE_CAFFEINATE` and `PHONE_SHOW_TERMINAL` (off by default; it adds the last lines of a stuck agent's terminal to its reminder, with likely keys and tokens masked).

## Reference

### Files

In each project, `.herdr-loop/` (git ignores it):

```
state.json, STATUS.md     the loop's state, and a status snapshot the planner reads
PROTOCOL.md               the agents' rulebook, built from rules/
KICKOFF.md                your description of the run (optional NOTES.md is still honored if present)
NOTEBOOK.md, PLAN.md      the planner's summary (including Human constraints) and plan; directives/ has each team's assignments
results.jsonl             the experiment registry (parallel teams' results are copied in, tagged by team)
feed.jsonl                what happened, in order: steps, checkpoints, questions and answers (kept across runs)
briefing.json, plain.json the Project Brief, and the plain words shown in Research Record
glossary.json             explanations of terms, saved for the hover definitions
slides/                   the deck, its versions, story.md and storyline.json
record-pending.json       changes to the record waiting for the next checkpoint
steps/NNNN/               team 1's step reports and reviews, and the task each agent got
checkpoints/cNN/          the reviewers' assessments and the planner's report
swarms/                   each swarm's briefs, proposals and comparisons
inbox/                    your messages and the agents' replies
teams/tN/                 parallel teams' worktrees (each with its own .herdr-loop/)
archive/, logs/           older material, and rotated logs
```

In `~/.local/state/herdr-loop/`: the app's port and token (`app.json`), the project list (`projects.json`), each loop's output (`runs/`), Advisor conversations (`chat/`), saved visualizations (`viz/`), the phone remote's reminders, log, lock and output (`phone-reminders.json`, `phone.log`, `phone.lock`, `phone-run.out`), and logs (`app.log`, `herdr-server.log`).

### Development

See `CLAUDE.md` for how the pieces fit together. `dev/fake-herdr/herdr` stands in for the herdr command line, with fake agents, so you can test without real ones. `dev/test_record.py` runs live loops against it, and `dev/test_ui.py` drives the app in headless Chrome. Keep `herdr_loop.py`, `herdr_app.py` and `sloop/` compatible with Python 3.9 and free of third-party dependencies (pywebview is optional).


## License

MIT; see `LICENSE`. The bundled libraries keep their own licenses, listed in `vendor/VERSIONS.md`: xterm.js, marked, KaTeX and Mermaid are MIT, and DOMPurify is Apache-2.0. Adaptations in the slide rules and checks are credited in `rules/THIRD_PARTY.md`.
