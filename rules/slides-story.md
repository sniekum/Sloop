<!-- How the reporter plans the story before writing slide HTML: the story contract (slides/story.md) and the
     headlines-only storyline (slides/storyline.json).
     Adapted from: tyroneross/pyramid-principle (Apache-2.0), vedraut/slidesage (MIT), RehgLab/ArcDeck (MIT),
     mblode/agent-skills presentation-creator (MIT), arjunprabhulal/agent-skills plain-language (MIT), and
     shreyashankar/plain-writing-skill (MIT). See rules/THIRD_PARTY.md for full notices and changes. -->

**Follow Research.** Teach the objective and system parts in the same order and with the same example.
In Act 2 follow the decisive experiments in time order, including failed tests and changes of approach.
Milestone-specific directions below apply only when preserving links in older decks. Earlier milestones
are historical sources. Never require a milestone map or infer verification from a historical label. When the project has no outlined technical pieces, use
`pieces: []`, explain setup, evaluation and baseline in Act 1, and show the strongest evidence, limits and
next test on the final status board. Skip piece pairs and piece-specific review questions in that case.
Never invent milestones or capabilities to fill a template.

### 1. Plan the story before writing slides
Before writing HTML, keep two small files in `.herdr-loop/slides/`:
- **`story.md`** (the story contract): stays stable across routine updates and changes only when the objective, milestone progress, or central evidence changes — or when the human edits it. If the human edited `story.md`, treat their edits as authoritative.
- **`storyline.json`** (the headlines-only outline): lists the system's core technical pieces (`pieces`), its taught concepts (`concepts`), and every slide in exact 3-act narrative order with its stable id, section, pithy conceptual headline, subtitle takeaway, and live evidence.

### 2. The story contract (`slides/story.md`)
Use these exact `##` headings so Sloop can check and display the contract:
- `## Readers` — Two readers: the operator (checking in between other work, needing what changed, what works, and what needs a call) and a newcomer from an adjacent field. List the 1–3 ideas the newcomer is assumed to know already.
- `## The audience question` — One sentence naming the central research question or overarching scientific objective (from `research/OBJECTIVE.md`).
- `## The main point` — One plain sentence saying where the project stands overall across Acts 2–3. (Keep **Slide 1's cover title and Slide 2** focused on the project's *scientific objectives* — do NOT turn them into a spoiler of current results or implementation details.)
- `## Key findings` — choose a few decisive comparisons that support or qualify the main point. Cite selected sources as `claim:claim-id` or `result:result-id` in backticks. Include each exact reference in slide evidence. Keep older Finding IDs when updating a story that cites them. Skip unsupported takeaways.
- `## The spine` — Name the 3–5 core technical pieces of the system (with short conceptual names reused throughout the deck) and trace the 3-act arc in six short lines:
  - **Scientific objective:** the project's overarching scientific goal, why it matters, why obvious approaches fall short, and what counts as scientific proof (Slide 1 cover title & Slide 2 — zero implementation details or results)
  - **System idea:** the full system at a glance and its 3–5 connected technical pieces
  - **Early validation:** what early milestones established or revealed
  - **Crucial test / twist:** what real-world tests showed (completed results, surprises, or gaps)
  - **Planned next:** what upcoming experiments are not yet run and what they will test
  - **System status:** which system pieces are validated today and what remains
- `## Running examples` — The 1–2 concrete examples from `OBJECTIVE.md` that anchor the entire deck.
- `## Terms` — Every load-bearing term with one clear choice per term:
  - **teach:** needed and unfamiliar — define it once in plain words on its first slide, then use it consistently;
  - **replace:** swap for an everyday phrase that is just as accurate (give the replacement);
  - **cut:** internal or unnecessary for this reader — leave it out of the main story.
- `## Keep out of the main story` — Engineering plumbing, internal process chores (restart fixes, folder tooling, harness bugs), file names, or tuning minutiae that belong in the Appendix or in the Code and Milestones tabs.
- `## Slide budget` — Target slide count per act (Act 1 Conceptual System, Act 2 Implementation & Milestones, Act 3 System Status, optional Appendix).

### 3. The storyline (`slides/storyline.json`)
Write valid JSON with these top-level keys:
- `"main_point"`: one plain sentence matching `story.md`.
- `"pieces"`: ordered list of the 3–5 main technical pieces of the system (the golden thread linking Act 1 → Act 2 → Act 3). **When `research/CAPABILITIES.md` exists, use its live (non-dropped) capabilities verbatim as `"pieces"`** (same names, slugs, and order, mapping each capability's Idea → Slide 1 and Approach → Slide 2); otherwise include only pieces outlined in the objective or available project documents. Use `[]` when there are none. Each piece has this format, with `"milestones": []` when none apply.
  `{"id": "short-slug", "name": "Short conceptual name", "role": "One plain phrase of what it does", "milestones": ["M1", "M2"], "status": "done | partial | blocked | planned"}`
- `"concepts"`: list of concepts taught or assumed in the deck:
  `{"id": "short-slug", "label": "plain name", "needs": ["prereq-id"], "assumed": false, "policy": "teach"}`
  - Concepts cannot depend on each other in a loop.
  - Every concept used by a slide (`uses`) must be marked `"assumed": true` or taught (`teaches`) on that slide or an earlier slide.
- `"eras"` (optional, strongly recommended for multi-day projects): 3–7 concise chronological research phases used by **Story → Progress** to summarize earlier completed history without relying on milestones:
  `{"id": "era-slug", "title": "Can the method handle real examples?", "date_range": "Dec 14 – Dec 18", "motivation": "Why the project needed this whole phase", "question": "What test could resolve the uncertainty?", "takeaway": "What changed and what remained open", "status": "completed | active", "evidence": ["claim:id", "result:id"]}`
  Title the entire pursuit in 3–9 familiar words. Leave model names, internal labels, apparatus and individual outcomes to the slides. In one or two sentences of motivation, link the previous phase’s unresolved problem (or the initial objective) to why this approach was worth trying. A reader seeing only the titles and motivations should understand the turns in the project. Preserve historical uncertainty and distinguish plans from results.
- `"slides"`: ordered list of every slide in the deck (including cover and dividers), structured in **three clear acts**:
  ```json
  {
    "id": "stable-slug",
    "section": "system | implementation | status | appendix",
    "kind": "cover | divider | content",
    "headline": "Pithy conceptual title (3–9 words, no semicolons)",
    "sub": "One clear sentence stating the takeaway, verdict, or bridge to the next slide",
    "beat": "system:cover | system:objective | system:overview | piece:<piece-id>:idea | piece:<piece-id>:method | impl:roadmap | impl:M1 | status:board | status:next",
    "teaches": ["concept-id"],
    "uses": ["earlier-concept-id"],
    "evidence": ["claim:id", "result:id", "milestone:M1"],
    "numbers": [{"text": "97%", "vs": "80% bar", "src": "claim:id"}],
    "layout": "cover | divider | diagram | flow | poe | stats | cards | table | traj"
  }
  ```

### 4. Rules for a strong, smooth 3-act storyline
- **Follow the 3-act structure in order — never a pile of unconnected slides:**
  1. **Act 1 — Conceptual System (`system`):**
     - **Slide 1 — Cover (`kind: "cover"`, `beat: "system:cover"`):** `headline` (3–9 words) MUST summarize the **overarching scientific objective** of the project (from `research/OBJECTIVE.md`) — broad, enduring, and conceptual. Never put a specific implementation detail, milestone ID, or experimental result in Slide 1's title!
     - **Slide 2 — Scientific Objectives (`kind: "content"`, `beat: "system:objective"`):** A clean, self-contained summary of the **project's scientific objectives** from `research/OBJECTIVE.md` — the core research question, why it matters, why standard approaches fall short, what counts as scientific proof/success, and 1–2 motivating examples. Keep Slide 2 strictly at the scientific-objective level (NO implementation architecture, algorithm details, milestone lists, or experimental results!).
     - **Full System Overview (`beat: "system:overview"`):** Whole system diagram naming the 3–5 pieces and showing how they connect.
     - **2 consecutive slides per technical piece in pipeline order**:
       - **Slide 1 — Idea (`beat: "piece:<piece-id>:idea"`):** explains the conceptual idea of the piece — what problem it solves, intuition, core definitions, what comes in and what goes out to the next piece, and high-level pass/fail criteria.
       - **Slide 2 — Implementation / Method (`beat: "piece:<piece-id>:method"`):** explains how the piece is (or will be) implemented at a level that gives a reasonable technical understanding of the method/algorithm — concrete algorithmic steps or mathematical formulation, measured vs. fitted vs. predicted quantities, quantitative pass/fail or stopping rules, and a worked running-example trace (clearly marked as planned/proposed if not yet built).
  2. **Act 2 — Chronological Implementation (`implementation`):** Section divider → **Milestone Map (`M1..Mn` in order)** linking each milestone to the Act 1 technical piece(s) it builds/tests → **Milestone-by-milestone walkthrough in exact chronological order (`M1 → M2 → … → Mn`)**, clearly separating **completed** experiment results & interpretations from **planned** experiments that are not done yet.
  3. **Act 3 — System Status (`status`):** Section divider → **Final System Status Board** returning directly to **Act 1's exact named technical pieces**, showing each piece's completion status, connected milestones, what works, and what remains (plus an optional **Decisions & Next Steps** slide only when human decisions are pending).
  4. **Optional Appendix (`appendix`):** Only for secondary scorecards, equations, or diagnostic deep-dives that would interrupt the main flow.
- **Write intuitive, pithy, conceptual titles (3–9 words; never > 15 words):**
  - Good titles name the concept or method cleanly — e.g., *"Discovering Causal Circuits in Language Models"* (Slide 1 cover — overarching scientific objective), *"Scientific Objectives: Verifiable Mechanistic Explanations"* (Slide 2 — scientific goals & proof bar), *"The Four-Piece Discovery System"*, *"C2 (Idea): Isolating Causal Directions"*, *"C2 (Method): Fitting Low-Rank Patching Vectors"*, *"C4 (Method, Planned): Held-Out Stress Test"*, *"M5: Verb Agreement Passes, Greater-Than Declines"*, *"M6 (Planned): Locked Six-Task Pilot"*, *"System Status: What Works and What Remains"*.
  - **Number the technical capabilities as the Milestones tab does:** when `research/CAPABILITIES.md` exists, each capability's Idea and Method `headline`s start with its number (*"C2 (Idea): …"*, *"C2 (Method): …"*), and the Full System Overview and System Status Board label each piece with the same number. Without that file, number the pieces you outline the same way (*"Piece 2 (Idea): …"*).
  - Put the detailed verdict, caveat, or qualification in `"sub"` (the `<p class="sub">` subtitle), NEVER crammed into the title!
  - **Ban** 15+ word mini-abstract titles, semicolons (`;`) in titles, `"Step 4, Continued"` / `"Part 2"` titles (give each piece's Idea and Method slides distinct conceptual/methodological titles!), narrow result/implementation titles on Slide 1's cover, and engineering-plumbing slides.
- **Smooth transitions from slide to slide:** Every slide should flow naturally from the previous one — Act 1 opens with the scientific objective (Slide 1 cover title & Slide 2 objectives summary) before introducing the system overview and walking each piece's Idea → Method pair in pipeline order; Act 2 walks milestones in exact chronological order (`M1 → Mn`); Act 3 closes the loop back to Act 1's exact system pieces. Reading `headline — sub` from Slide 1 to the end must read like one connected narrative with zero abrupt jumps or duplicate slides.
- **Clearly differentiate Completed vs. Planned experiments:** Never mix planned runs or forecasts with measured results. Label unrun experiments explicitly as **Planned · Not Yet Run** and state what they will test and what counts as pass/fail.
- **Keep slide ids stable** across updates (e.g., `cover`, `objective`, `system-overview`, `piece-directions-idea`, `piece-directions-method`, `ms-m1-m2`, `ms-m5`, `status-board`) so Sloop can track belief changes cleanly.
- **Respect claim status firmness** (especially in `"sub"` and slide bodies): state `supported` claims directly; qualify `proposed` claims as early/unchecked; frame `contested` claims as open questions; cover `refuted`/`retracted` claims only under what failed and why.
- **Avoid coined jargon:** follow the `Terms` decisions in `story.md`.
