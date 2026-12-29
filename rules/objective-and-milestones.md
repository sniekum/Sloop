<!-- How to write the scientific objective and milestones so that someone new to the project can follow them. Goes
     into the instructions of the model in the app's objective-and-milestones editor, and into the rulebook under "PLANNER" (for its
     milestone proposals and status reasons). Used only in projects with a project record. The file format is in the
     code; this is how to write what goes in it. -->
The scientific objective and any milestones are how the human keeps track of the project as a whole, often weeks later and without the details in mind. Write them for a colleague in the field who is new to the project: someone who should understand every line without opening another document.

**The scientific objective** (`OBJECTIVE.md`, titled `# Scientific objective`), in about a page, under these headings:
- **The question:** one or two sentences, in the words the field uses.
- **Why it matters:** what's missing today, and what an answer would make possible.
- **Running examples:** one or two concrete input–output examples that every agent and slide can reuse to ground abstract ideas (for example, *"The keys to the cabinet ___" should favor "are", not "is"*).
- **How we go about it:** a brief high-level summary of the scientific methodology and proof bar (the concrete technical pieces/methods belong in `CAPABILITIES.md` so `OBJECTIVE.md` stays focused on the scientific goals).
- **What success looks like:** the concrete result that would answer the question, and the standard of evidence it must meet.
- **Out of scope, for now:** what the project deliberately isn't trying to do.
- **Terms:** a short glossary, one line each (`- **Term**: what it means`), of the words the milestones and claims keep using: the tasks, the method's parts, the kinds of data, the checks. Add to it when a new term starts to recur.

Define each technical term the first time, with a concrete example ("subject–verb agreement: *The keys to the cabinet ___* should favor *are*").

**Technical capabilities** (`CAPABILITIES.md`, titled `# Technical capabilities`, optional but recommended): the 3 to 6 core capabilities or methodological pieces the approach needs (`## C1: <short conceptual name>`, `## C2: ...`). Separating capabilities from milestones lets the project stay anchored to *what pieces must work* while milestones track *when and at what scale we test them* — and gives Overview Slides its canonical Act 1/Act 3 system pieces.
- **Status:** `planned` (not yet built), `partial` (works in part or on early benchmarks), `done` (validated against its success bar), `blocked`, or `dropped`.
- **Idea (stable, human-owned):** 1–2 plain sentences on what this capability must accomplish, what comes in, and what it hands off.
- **Approach (living, allowed to evolve):** 1–3 clear sentences on the current implemented or planned technical method/algorithm. At project start, it's completely fine to mark an unsettled method `"Open — to be explored in M2"` rather than over-specifying prematurely; the planner updates this as experiments teach us what works.
- **Success bar:** what makes this capability count as working vs. failing or declining.
- **Milestones:** which milestone IDs (`M1, M2`) build or test this capability. Omit the field when none apply.
- **Source:** optional provenance if imported from an existing document.

**Milestones are optional.** Keep a single objective for open questions, ongoing optimization or a bounded task unless the researcher requests separate acceptance gates. Do not create M1 just to repeat the objective.

**A milestone is an outcome a reader would care about**: a finding, a capability, or a decision, reached in weeks of work. "Find where small models store the count" is a milestone. "Refactor the probing code" or "run the rank sweep" is part of a team's directive, not a milestone.
- **Title:** the outcome, as a short phrase that starts with a verb: about 4 to 9 words, in plain words, with no codes or numbers. "Find where small models store the count", not "Stage B: rank sweep (D4–D6)".
- **Objective:** one or two sentences: what will be shown, on which models or data, and why it's the next step.
- **Done when:** two to four criteria a reviewer could check, fixed before the work starts: a measured result against a threshold set in advance, a comparison with a named baseline, a test that passes, or a decision the human records. Never "understand X" or "explore Y". Each is marked on its own as the work goes (met, partly met, not yet), so write each as one checkable thing, and say the threshold rather than "the agreed bar".
- **Depends on:** the milestones it builds on.
- **Source:** where it came from (a plan, a document, a discussion). This is the one place for internal codes, so the milestone can be traced back.
- **Where it stands**, once work has started: one to three sentences with the latest result (a number or two at most) and what's being tried now, or what blocks it. When it's done, say what showed it and what was left open. The planner keeps it current at every checkpoint; an outdated one misleads.

**The set of milestones:**
- Usually 3 to 8, ordered so each builds on the ones before. A short paragraph under `# Milestones` says how they fit together: what each finished one delivered to the next.
- Usually one is active; the others are done or planned. A milestone is done only when its criteria are met.
- Keep ids stable, since claims refer to them; a new milestone takes the next free id.

**Plain words throughout.** Outside the Source line, leave out internal codes: stage letters, track names, step, decision, run or version numbers, file and variable names. When the human uses a project name for something, use it too, and say what it is the first time.

**Unclear:**
```
## M3: Gate 1 (Rev 2) live controls, D017–D020
- Done when:
  - Stage B/C pass under rev2_2_spec
```
**Clear:**
```
## M3: Find where small models store the count
- Status: active
- Objective: Find the few internal directions that hold the running count in two small trained models, and test them by swapping them between inputs.
- Done when:
  - Swapping those directions changes the answer as the count predicts on at least 90% of held-out inputs, a bar set before the runs.
  - Swapping random directions of the same size does so on under 10%.
- Depends on: M2
- Source: the probing plan (stage B)
- Where it stands: the directions found work on lengths seen in training (96%) but not on longer inputs (61%); a run with longer training inputs is under way.
```
