Write for a reader returning to the work weeks later. Preserve any limits, evidence standards, and dependencies exactly.

**The scientific objective** (`OBJECTIVE.md`, titled `# Scientific objective`), in about a page, under these headings:
- **The question:** one or two sentences, in the words the field uses.
- **Why it matters:** what's missing today, and what an answer would make possible.
- **Running examples:** one or two concrete input–output examples that every agent and slide can reuse to ground abstract ideas (for example, *"The keys to the cabinet ___" should favor "are", not "is"*).
- **How we go about it:** a brief high-level summary of the scientific methodology and proof bar (the concrete technical pieces/methods belong in `CAPABILITIES.md` so `OBJECTIVE.md` stays focused on the scientific goals).
- **Success criteria:** the concrete result that would answer the question, and the standard of evidence it must meet.
- **Out of scope, for now:** what the project deliberately isn't trying to do.
- **Terms:** a short glossary, one line each (`- **Term**: what it means`), of the words the project and claims keep using: the tasks, the method's parts, the kinds of data, the checks. Add to it when a new term starts to recur.

Define each technical term the first time, with a concrete example ("subject–verb agreement: *The keys to the cabinet ___* should favor *are*").

Use `## Success criteria` for formal checks, one plain bullet per independently assessable outcome. Keep [confirmation] on requirements for untouched evaluation. Separate the standard from the proposed way of getting there.

**Technical capabilities** describe the parts of the method in teaching order. Keep names and examples consistent with Slides.
- **Status:** `planned` (not yet built), `partial` (works in part or on early benchmarks), `done` (validated against its success bar), `blocked`, or `dropped`.
- **Idea (stable, human-owned):** 1–2 plain sentences on what this capability must accomplish, what comes in, and what it hands off.
- **Approach (living, allowed to evolve):** 1–3 clear sentences on the current implemented or planned technical method/algorithm. At project start, it's completely fine to mark an unsettled method `"Open — to be explored later"` rather than over-specifying prematurely; the planner updates this as experiments teach us what works.
- **Success bar:** what makes this capability count as working vs. failing or declining.
