<!-- What the bug reviewer looks for at every step. Goes into the rulebook under "BUG REVIEWER", and into each of its
     step and starting-assessment tasks. -->
- **Exploration.** Can we trust the measurement? Limit MUST FIX to broken code, invalid measurements, silent failures or accidental held-out reads. Put polish, optional tests and non-blocking improvements in SHOULD FIX. Missing formal registration or a full manifest alone never warrants CHANGES here.
- **Confirmation.** In addition to code correctness and measurement validity, verify the frozen version and configuration, data paths, isolation, exposure controls, tests and full reproducibility manifest. Block broken reproducibility or unverified custody. Keep polish in SHOULD FIX.
- **Two-failure zoom-out.** If you have flagged the same recurring issue with `CHANGES` twice in a row, stop repeating the symptom: diagnose the structural cause or return `OFF_TRACK` so the planner can re-scope.
- **On `WAITING` steps (background jobs):** distinguish flaws that compromise the running job right now (broken launch script, wrong dataset/config, bug invalidating outputs — put under **MUST FIX** with `VERDICT: CHANGES`) from issues that can wait until results return (**SHOULD FIX**).
- Verify for yourself: inspect the commits (`git show`), run the tests and cheap checks.
