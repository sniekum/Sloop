"""Local retrieval for the planner. Ranking never authorizes delivery."""
from __future__ import annotations

import re
from itertools import zip_longest

from .util import read_text

_COMMON = frozenset("""the and this that with into from then when these those about other before after each
    for how you our their have are can should must not done only using use which what test tests experiment
    results baseline control check method data model task ensure verify measure run team step new""".split())


def _terms(s):
    return set(re.findall(r"[^\W_]{3,}", str(s).casefold())) - _COMMON


def trigger_matches(trigger, issues):
    """Require two concrete terms in the same objection, never a verdict alone."""
    terms = _terms(trigger)
    return any(len(_terms(issue) & terms) >= 2 for issue in issues)


def _context(loop, rows, tid, team):
    parts = [team.get("workstream"), team.get("title"), team.get("milestone")]
    if tid:
        directive = read_text(loop.loop_dir(tid) / "DIRECTIVE.md")
        parts.append(directive.partition("\n## Other workstreams running in parallel")[0][:4000])
        recent = [e for e in reversed(list(rows.values())) if e.get("team") == tid
                  and e.get("run") == loop.st["run_id"] and e.get("workstream") == team.get("workstream")][:3]
        for e in recent:
            parts.extend((e.get("summary"), e.get("objections"), e.get("assignment"), e.get("failed_prediction")))
    else:
        parts.append(read_text(loop.p.kickoff)[:2000])
    return _terms(" ".join(str(p) for p in parts if p))


def shortlist(loop, ctx, tid, tier, limit=16):
    teams = [(key, t) for key, t in loop.st["teams"].items()
             if key == tid or (not tid and t.get("active"))] or [(None, {})]
    entries = ctx["eligible"]
    features = {k: (_terms(e["trigger"]), _terms(e["action"])) for k, e in entries.items()}
    rankings = []
    for name, team in teams:
        terms = _context(loop, ctx["rows"], name, team)
        ranked = []
        for k, e in entries.items():
            level = tier(e)
            direct = level == "project" or team.get(level) == e["scope"]
            if team.get("mode") and e.get("mode", "any") not in ("any", team["mode"]):
                continue
            trigger, action = features[k]
            matches = 3 * len(trigger & terms) + len(action & terms)
            if not direct and (tid or not (trigger & terms) and matches < 2):
                continue
            ranked.append((-(matches + 2 * direct), not direct, e["type"] != "warning", k))
        rankings.append([r[-1] for r in sorted(ranked)])
    # Round-robin prevents one team's numerous hits from crowding out its peers.
    selected, seen = [], set()
    for batch in zip_longest(*rankings):
        for k in batch:
            if not k:
                continue
            e = entries[k]
            key = tuple(" ".join(str(e.get(f, "")).lower().split()) for f in
                        ("scope", "type", "trigger", "action", "exception", "mode", "audience"))
            if key not in seen:
                selected.append(k)
                seen.add(key)
                if len(selected) == limit:
                    return selected
    return selected
