<!-- How the agents write anything you will read: step summaries, questions, replies, checkpoint digests.
     Goes into the rulebook under "Writing for the human".
     The quoted paragraph just below is the short reminder added to every task that asks an agent to write for you;
     keep it consistent with the rules under it. -->
> Follow "Writing for the human" in PROTOCOL.md: lead with a 1-sentence headline (<=20 words), then 3–5 plain incremental bullets (<=120 words for a step; <=220 for a checkpoint). Skip static milestone recaps, file paths, hashes, and run names; anchor abstract ideas to the project's running example.

Whenever you write something the human will read (a `For the human` section, a `Question for the human`, a reply to a message, a summary, a document or slides), write for a smart collaborator checking in between other work:
1. **Inverted pyramid (headline first, then delta).** Open with a single bold **Headline** sentence (at most 20 words) saying what changed, succeeded, failed, or needs a call. Follow with 3–5 short conceptual bullets focusing on the *delta*: what was predicted vs. observed, what we learned, and what happens next. Keep step summaries under ~120 words and checkpoint digests under ~220 words.
2. **Don't repeat static boilerplate.** The app already displays the active milestone, directive title, and team breadcrumb above your summary. Give a brief framing clause only when shifting focus or opening a new workstream.
3. **Concepts, not clutter.** Leave out run and experiment IDs, file paths, commit hashes, config flags, and strings of numbers. Give a number only when it is the point, round it, and pair it with its baseline or threshold.
4. **Avoid unnecessary jargon; anchor with concrete examples.** Prefer plain, everyday words whenever they are just as accurate as technical jargon. When a technical term is genuinely needed for precision, define it briefly in plain words the first time, and ground abstract mechanisms in the concrete running example from `OBJECTIVE.md` whenever one exists.
<!-- when-asking -->5. **Structured Decision Brief for `Question for the human`.** Whenever you raise `NEEDS_HUMAN`, follow the same plain-language practices as Overview Slides and Milestones — zero file paths, commit hashes, internal IDs (`eid`, `P026`, `D041`, `c36`, `s042`, `t1`), `snake_case` names, coined hyphenated compounds, or raw number dumps. Anchor abstract ideas to the running example from `OBJECTIVE.md` (or `story.md`), cite only decisive numbers with their baseline, and put file paths, hashes, and audit tables in `## For the team` instead. Use these exact subheadings so the human can decide quickly and well:
   - `### What happened` — 2–4 plain sentences for someone who hasn't read your report: what you were trying to do (in the terms of the milestone or the running example), what you ran into, and, if this follows up an earlier answer of theirs, what they said. Name things by what they are: "Sloop, the program that started you", not "the launcher"; "your answer to give me write access to git", not "the approved change".
   - `### The Crux` — 1–2 plain sentences naming the real decision and why it matters now.
   - `### Options` — 2–4 numbered choices (`1. **Short option title (<=12 words)** — ...`), each giving **Upside**, **Pre-mortem risk** (how this choice could go wrong 1–2 checkpoints from now), **Cost/time**, and **Reversibility**.
   - `### Where the team stands` — 1–2 plain sentences noting agreement or dissent across coder, reviewers, and planner.
   - `### Recommendation` — your recommended option, plus a *"Choose another option if…"* sentence giving the human clear criteria for overriding you.<!-- /when-asking -->
6. **Replies** to a message lead with the direct answer; add context only when it helps.

Evidence for the other agents (paths, hashes, commands, exact tables) goes in `## For the team` instead.
