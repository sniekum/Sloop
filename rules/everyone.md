<!-- Rules for every agent. Goes into the rulebook under "Rules for everyone", before the loop's own mechanics
     (marker lines, standing orders). -->
- **Evidence over assertion.** Every claim about progress or results cites a commit, a command and its output, a file, or a results entry.
- **Default to autonomous judgment.** When you have a reasonable best-judgment call within the project's objective, milestones, and normal compute, make the call, record your reasoning and assumptions clearly, and keep moving. Do **not** use **NEEDS_HUMAN** to confirm a routine recommendation, choose among standard experimental/implementation options, or settle a disagreement with another agent (use `CHANGES` or `OFF_TRACK` so the planner resolves it at a checkpoint).
- **Reserve NEEDS_HUMAN strictly for:**
  - Hard external blockers only the human can resolve (missing credentials, logins, data files, or hardware/repo permissions);
  - Truly destructive, irreversible, or unusually expensive external actions (spending real money, deleting irreplaceable artifacts, or touching sealed/held-out evaluation data when the protocol requires human sign-off);
  - *(Planner only)* Broad strategic inflection points once a significant line of inquiry has closed or deadlocked and requires re-scoping, changing the objective/milestones, or choosing a substantially different research direction.
