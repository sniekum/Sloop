# Checking Timeline and Research

Use this checklist after changing the reading experience or before expanding a historical update.
Keep the test project separate from a live run. These commands use temporary projects, saved
fixtures and stand-in agents. The browser test needs Playwright and Chrome.

```sh
python3 -m unittest discover -s dev -p 'test_*.py'
python3 dev/test_record.py
python3 dev/test_phone.py
python3 dev/test_ui.py --out /tmp/sloop-reading-check
```

## Follow a result

1. Start with a chapter containing a prediction, a review objection and a retry. Confirm
   that Timeline opens the newest chapter, long titles wrap in full and earlier chapters
   stay unread after jumping to the latest. Marking all activity read has its own effect.
2. Open a published step from All activity, search, Research and a comparison. Each route
   should identify the same dated event in Story, including after a restart that reuses a
   step number. Follow a comparison and return to the passage. Check keyboard focus, the
   saved search, open drawers and scroll position. Check displaced events separately.
3. Filter Experiments to a single arm. Open the full group. Look for the matched row, both
   measures, the baseline, qualifications and omitted methods. Test a shortcut that wins on
   one measure and fails a second, tied scores on different examples, a missing control,
   a disputed result and incompatible thresholds. A display label cannot qualify a result.
4. Check the same group in Research, the briefing and the offline snapshot. Follow a saved
   slide to its chapter and return to the same slide. Repeat at phone width. Inspect the
   exported data for private reviews, steering, older wording and unapproved drafts.
5. Use **Update reading history → Review links to Research**. Confirm the reasons, choose
   links and change an underlying result. Old choices must lose effect. Verify that no
   scientific evidence or original assignments changed.

## Check a bounded update

- Use **Update reading history** to preview a range. Record the boundaries, models, review
  gaps, affected summaries, estimated input and maximum model turns. Previewing and reviewing
  links are local. Starting a summary job uses the configured providers.
- Test interruptions during writing, cold reading and accuracy review. Check the count of
  attempted calls, remaining groups and saved approvals. A live summary should take priority
  between batches. After restart, preview the unfinished range and verify that it stays
  within the selection. An unchanged completed range needs zero calls.
- Check that a rejected revision retains the original data exposure caveat in the next
  request. Keep the failed batch visible beside later successful work. Change a cited
  measurement and check that the affected passage loses current support while unrelated
  passages stay readable. Try restoring earlier reviewed wording after a source change.

## Check the safeguards independently

Use a stopped copy to check `convert-record --inventory` before and after removing the local
recovery journal from that copy. Compare the original constraints, dependencies, orders and
proposal dispositions with their approved mapping. A missing local commitment should hold
startup. Review the proposed resolutions before recording them. Never repeat conversion to
refresh summaries.

Inspect sign-offs before and after changing a requirement, a referenced definition and an
unrelated example. Check that a changed assignment reaches the critic even if the name stays
the same. Test skill promotion with a renamed assignment and multiple result IDs from the
same study. Neither supplies a second independent application.

## What still needs a reader

Automated checks verify routing and sources. To judge the narrative, give someone unfamiliar
with a project four successive stopping points in one investigation. Ask what failed, why the
team tried again, which alternative the control ruled out and what remains undecided.
Check each answer against the reports available at that date. Repeat on an engineering task
and a project with no capabilities. A replay of current files can check event order but cannot
recover every earlier evidence state. Keep broader historical generation opt-in until the
reader can answer from Story and the supporting comparisons.
