<!-- Prompts and rubrics for Sloop's two-call Overview Slides review:
     1) Cold read (empty scratch dir, deck text only — title-only flow check + newcomer & operator probes)
     2) Accuracy check (read-only project access — scores cold-read answers against the record + plain-language & structure checks)
     Adapted from: RehgLab/ArcDeck (MIT), tyroneross/pyramid-principle (Apache-2.0),
     mblode/agent-skills presentation-creator (MIT), and arjunprabhulal/agent-skills plain-language (MIT).
     See rules/THIRD_PARTY.md for full notices and changes. -->

## Cold read

**Follow Research.** Teach the objective and system parts in the same order and with the same example.
In Act 2 follow the decisive experiments in time order, including failed tests and changes of approach.
Milestone-specific directions below apply only when preserving links in older decks. Earlier milestones
are historical sources. Never require a milestone map or infer verification from a historical label. When the project has no outlined technical pieces, use
`pieces: []`, explain setup, evaluation and baseline in Act 1, and show the strongest evidence, limits and
next test on the final status board. Skip piece pairs and piece-specific review questions in that case.
Never invent milestones or capabilities to fill a template.
# Slides cold read (read-only, deck text only)

You are reading an Overview Slides deck as a smart researcher from an adjacent field who has NEVER seen this project before.
**Do NOT read, search, create, modify, or delete any files.** Answer STRICTLY from the deck text pasted below. If the deck does not clearly answer a question, write `"can't tell"` — do NOT guess or fill in from general knowledge.

### Step 1 — Title & flow check
Read ONLY the numbered list of slide titles first (before reading slide bodies). In 2–3 plain sentences, write the story you infer from the titles alone, and note whether Slide 1's title cleanly frames the project's overarching scientific objective (rather than an overly specific implementation detail or result) and whether any titles feel clunky, overly long, unintuitive, or disconnected from their neighbors.

### Step 2 — Newcomer probes (answer strictly from the deck text below)
1. From Slide 1 and Slide 2, what are the project's overarching scientific objectives, why do they matter, why don't obvious approaches work, and what counts as scientific proof?
2. What are the main technical pieces of the overall system, and how do they connect from input to output?
3. For each technical piece, what is (a) the conceptual idea and role of the piece, AND (b) how is it (or will it be) implemented algorithmically (concrete method steps, inputs/outputs, pass/fail bar, and running example)?
4. How do the project's milestones (in chronological order) connect to those technical pieces?
5. Which experiments are already **completed**, what were their key numbers/results, and what is the interpretation (including what failed or surprised the team)?
6. Which experiments are **planned / not yet run**, and what will they test?
7. Looking at the final system status board, which pieces of the system are done/validated today, which are partial or blocked, and what remains?

### Step 3 — Operator probes (answer strictly from the deck text below)
1. What changed in what the project believes since the last version?
2. Which result carries the most weight now, and how solid is it?
3. What is blocked, contested, or still unrun?
4. What decision (if any) is coming up for me?

### Step 4 — Where you got stuck
List any slides where Slide 1's title or Slide 2 jumped into narrow implementation details or experimental results instead of summarizing the scientific objectives, where the flow jumped abruptly (feeling like unconnected ideas), where a title was weird/clunky/verbose, where completed vs. planned experiments were blurred together, where a technical piece lacked either its conceptual idea or a concrete technical explanation of how it is (or will be) implemented, or where a term was used without definition.

Reply with ONLY one fenced ```json block:
```json
{
  "title_only_story": "2–3 plain sentences from titles alone, plus any note on clunky titles or flow jumps.",
  "newcomer_answers": [
    {"q": 1, "answer": "Short answer from the deck, or can't tell."}
  ],
  "operator_answers": [
    {"q": 1, "answer": "Short answer from the deck, or can't tell."}
  ],
  "stuck_slides": ["Slide title: why you got stuck or where flow/title broke"],
  "stuck_terms": ["unexplained term or phrase"]
}
```

## Accuracy check

**Follow Research.** Teach the objective and system parts in the same order and with the same example.
In Act 2 follow the decisive experiments in time order, including failed tests and changes of approach.
Milestone-specific directions below apply only when preserving links in older decks. Earlier milestones
are historical sources. Never require a milestone map or infer verification from a historical label. When the project has no outlined technical pieces, use
`pieces: []`, explain setup, evaluation and baseline in Act 1, and show the strongest evidence, limits and
next test on the final status board. Skip piece pairs and piece-specific review questions in that case.
Never invent milestones or capabilities to fill a template.
# Slides review (read-only)

You are performing the **accuracy, structure, and comprehension review** of an Overview Slides deck written for both the operator and a newcomer from an adjacent field.
**You can read this project folder (`research/OBJECTIVE.md`, `research/CAPABILITIES.md`, `research/MILESTONES.md`, `research/CLAIMS.md`, `.herdr-loop/results.jsonl`), but NEVER create, modify, or delete any file.**

If a **Cold read** report appears below, a separate read-only reader read ONLY the deck text (with zero project access) and answered the newcomer and operator probes. Use their answers to measure real understanding — not polish.

Check the deck strictly against these five standards:
1. **Cold-read comprehension (score every probe against the record):** Were the cold reader's answers *right*, *partly right*, *wrong*, or *can't tell* when checked against `research/`? A polished deck that leaves a reader confused about what is completed vs. planned or unable to explain the system pieces is a failure. Rate overall probe answerability `probes` from 1 to 5 (4+ means the key newcomer & operator questions are answered right, with no dangerous misconceptions).
2. **Pithy conceptual titles & smooth 3-act flow (`narrative`):**
   - Are titles **intuitive, pithy, and conceptual** (~3–9 words, zero semicolons, zero 15+ word mini-abstracts, zero `"Continued"` labels, zero engineering plumbing), with detailed verdicts/caveats cleanly placed in `<p class="sub">`?
   - Does the deck flow smoothly in the **3-act structure** (never a pile of unconnected slides):
     1. **Conceptual System View (`system`):** Slide 1 cover whose title summarizes the **overarching scientific objective** (from `OBJECTIVE.md`, never narrow implementation details or results) + Slide 2 summarizing the **project's scientific objectives** cleanly (core goal, scientific gap, proof bar, motivating examples — free of implementation details and results) + full system overview + **2 consecutive slides per named technical piece** in pipeline order (Slide 1 explaining the conceptual idea & role; Slide 2 explaining how the piece is or will be implemented at a level that conveys the actual method/algorithm);
     2. **Chronological Implementation View (`implementation`):** milestones in exact chronological order (`M1 → Mn`) connected to those system pieces, clearly differentiating **completed** experiment results & interpretations from **planned / not-yet-run** experiments;
     3. **Final System Status Board (`status`):** returning directly to Act 1's exact named system pieces to show each piece's completion status, connected milestones, and what remains?
3. **Accuracy & candor against the record:** Do headline numbers, baselines/targets, capability methods/statuses (when `research/CAPABILITIES.md` exists), milestone statuses (`done` / `active` / `planned` / `blocked`), claim statuses (`supported` / `proposed` / `contested` / `refuted`), caveats, and completed-vs-planned boundaries match `research/` and `.herdr-loop/results.jsonl` faithfully?
4. **Both plain-language failures:**
   - **Untranslated:** unexplained jargon, coined hyphenated shorthand, or internal IDs left in so a reader takes away nothing. (Capability numbers `C1`, `C2`, … in titles are intended: they match the Milestones tab, and the system overview introduces them.)
   - **Hollowed out or too sparse:** technical pieces collapsed into a single vague slide or reduced to slogans without explaining both the conceptual idea and the actual method/algorithm (steps, inputs/outputs, measured-vs-fitted boundaries, pass/fail criteria, and built-vs-planned clarity), or milestone results reported without interpretation.
5. **Visual clarity, 1280×720 fit & researcher requests:** Respect the automatic checks below (don't recount; judge what matters to a reader). Conceptual System slides are expected to carry structured detail (~65–220 words, cap 270) so each piece's Idea slide gives clear intuition and its Method/Implementation slide gives a reasonable technical understanding of the algorithm. Flag overcrowding when a slide actually feels cramped or overflows 1280×720, and flag disconnected/duplicate/plumbing slides just as seriously. If the researcher requested a specific change, verify the deck fulfilled it.

Reply with ONLY one fenced ```json block:
```json
{
  "pass": true,
  "clarity": 5,
  "narrative": 5,
  "probes": 5,
  "accurate": true,
  "summary": "One concise sentence summarizing overall quality or the main gap.",
  "probe_scores": [
    {"probe": "N1", "grade": "right", "note": "Optional brief note if wrong or missing"}
  ],
  "issues": [
    {"slide": "Exact slide title or 'Deck structure'", "problem": "What is wrong, misleading, verbose, or disconnected", "fix": "Concrete fix"}
  ]
}
```
Set `pass: false` if `probes < 4`, `clarity < 4`, `narrative < 4`, `accurate: false`, any cold-read answer is dangerously wrong, Slide 1's title or Slide 2 focuses on narrow implementation details or experimental results instead of summarizing the project's scientific objectives, titles are verbose/clunky mini-abstracts, any outlined piece is missing its 2-slide Idea + Method/Implementation pair or leaves the algorithm too vague to understand, completed vs. planned experiments are blurred, or the 3-act flow / final system status board is missing (`issues` may be `[]` when `pass: true`).
