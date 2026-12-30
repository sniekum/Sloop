"""Group explicitly comparable observations, independently of evidence collection."""
from __future__ import annotations

import json


def _num_val(v):
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v) if (v == v and abs(v) != float("inf")) else None
    return None


def _constraints_ok(metrics: dict, constraints) -> bool:
    if not isinstance(constraints, dict) or not constraints:
        return True
    if not isinstance(metrics, dict):
        return False
    for k, bound in constraints.items():
        val = _num_val(metrics.get(k))
        if val is None:
            return False
        if isinstance(bound, dict):
            lo = _num_val(bound.get("min"))
            hi = _num_val(bound.get("max"))
            if lo is not None and val < lo:
                return False
            if hi is not None and val > hi:
                return False
    return True

_COMPARISON_BASIS = ("run", "mode", "milestone", "comparison_group", "dataset", "split", "target", "budget",
                     "unit", "units", "denominator", "primary_metric")


def basis(e):
    direction = str(e.get("metric_direction") or "").strip().lower()
    direction = ("max" if direction in ("max", "higher", "maximize", "up") else
                 "min" if direction in ("min", "lower", "minimize", "down") else "")
    return [*[e.get(k) for k in _COMPARISON_BASIS], direction]


def _mark_best_feasible(exps):
    """Separate the best observed number from the best eligible result that cleared both reviews."""
    groups = {}
    for row in exps:
        row.update(eligible=None, best_feasible=False, highest_observed=False)
        key = basis(row)
        if row["_comparison"] and row["run"] and str(row["primary_metric"]).strip() and key[-1]:
            groups.setdefault(json.dumps(key, sort_keys=True), []).append(row)
    for group in groups.values():
        if len(group) < 2:
            continue
        limits = [r["constraints"] for r in group if r.get("constraints")]
        if limits and any(c != limits[0] for c in limits):
            continue
        direction = basis(group[0])[-1]
        scored = []
        for row in group:
            metrics = row.get("metrics") or {}
            value = _num_val(metrics.get(row["primary_metric"]))
            if value is None or row["evidence_status"] not in ("current", "disputed"):
                row["eligible"] = False
            elif row["is_baseline"]:
                row["eligible"] = "baseline"
            elif row.get("feasible") is False or not _constraints_ok(metrics, limits[0] if limits else None):
                row["eligible"] = False
            else:
                row["eligible"] = True
                scored.append((value if direction == "max" else -value, row))
        if not scored:
            continue
        observed = max(v for v, _ in scored)
        best = max((v for v, r in scored if cleared(r)), default=None)
        for value, row in scored:
            row["highest_observed"] = value == observed
            row["best_feasible"] = value == best and cleared(row)


def cleared(row):
    return row.get("evidence_status") == "current" and row.get("review_status") == "reviewed"


def select(rows, limit, priority=()):
    """Keep whole examples. A question may span several comparisons with unrelated controls."""
    if not rows or limit < 1:
        return []
    chosen, seen = [], set()
    priority = set(priority)

    def take(row):
        if row and row.get("id") not in seen and len(chosen) < limit:
            chosen.append(row)
            seen.add(row["id"])

    def first(test):
        return next((r for r in rows if r.get("id") not in seen and test(r)), None)

    focus = first(lambda r: r["id"] in priority and cleared(r))
    lead = first(lambda r: r.get("best_feasible") and (not focus or basis(r) == basis(focus)))
    lead = lead or first(lambda r: r.get("best_feasible")) or focus
    take(lead)

    def matched(row):
        return not lead or basis(row) == basis(lead)

    def control(r):
        return r.get("is_baseline") and matched(r) and (
            not lead or not lead.get("baseline_id") or r["id"] == lead["baseline_id"])

    take(first(lambda r: control(r) and cleared(r)) or first(control))
    # Show a stronger challenger even if disqualified. Never declare it the reviewed winner.
    take(first(lambda r: matched(r) and r.get("review_status") == "disputed" and r.get("highest_observed"))
         or first(lambda r: matched(r) and r.get("review_status") == "disputed")
         or first(lambda r: r.get("review_status") == "disputed"))
    take(first(lambda r: matched(r) and r.get("highest_observed") and not cleared(r)))
    take(first(lambda r: r.get("is_correction") or r.get("corrects_id")))
    take(first(lambda r: r["id"] in priority))
    take(first(lambda r: r.get("superseded_by") or r.get("evidence_status") in ("withdrawn", "rolled_back")))
    # Old logs can lack scores or review provenance. Include both ends of long batches as context.
    if len(rows) > limit:
        take(rows[-1])
        take(rows[0])
    for test in (lambda r: r["id"] in priority, lambda r: r.get("key_evidence") and cleared(r), cleared, lambda r: True):
        for r in rows:
            if len(chosen) == limit:
                return chosen
            if test(r):
                take(r)
    return chosen


def compact_arm(row):
    """Preserve zero values, review state and the primary measure ahead of optional narrative."""
    keys = ("id", "mode", "arm", "comparison_group", "primary_metric", "metric_direction", "unit", "units",
            "denominator", "is_baseline", "best_feasible", "highest_observed", "evidence_status", "review_status",
            "registration_state", "corrects_id", "superseded_by", "split", "target", "dataset", "budget")
    item = {k: str(row[k])[:75] if k != "id" and len(str(row[k])) > 75 else row[k]
            for k in keys if row.get(k) or (k in ("budget", "denominator") and row.get(k) == 0)}
    if row.get("feasible") is False or row.get("eligible") is False:
        item["eligible"] = False
    metrics, metric = row.get("metrics"), row.get("primary_metric")
    if isinstance(metrics, dict):
        keys = sorted(metrics, key=lambda k: (k != metric, k))
        numeric = {str(k)[:70]: metrics[k] for k in keys[:4] if _num_val(metrics[k]) is not None}
        if numeric:
            item["metrics"] = numeric
    if "metrics" not in item and (metrics or row.get("raw_metrics") is not None):
        item["measures"] = str(metrics or row.get("raw_metrics"))[:200]
    if row.get("review_concerns"):
        item["review_concerns"] = str(row["review_concerns"])[:180]
    if row.get("notes"):
        item["notes"] = str(row["notes"])[:140]
    return item
