"""Aggregate a declared schedule without dropping invalid or absent trials."""

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean

from .metrics import intervals


def stop_reason(policy):
    """Refine a generic session stop only for the matching terminal rejection."""
    if policy["stop"] == "controller_error":
        names = [name for _, name, _ in policy.get("events", [])]
        # A denial in an earlier turn cannot explain a later model or host error.
        for i in range(len(names) - 1, -1, -1):
            if names[i] == "job_error":
                if i and names[i - 1 : i + 2] == ["goal_denied", "job_error", "rejected"]:
                    return "policy_denied"
                break
    return policy["stop"]


def summarize(schedule, rows):
    if not schedule or len(schedule) != len(set(schedule)):
        raise ValueError("Expected distinct planned attempts")
    missing = set(schedule)
    scores = defaultdict(list)
    stops = Counter()
    errors = Counter()
    outcomes = Counter()
    identities = set()
    statuses = Counter()
    gaps = []
    for row in rows:
        key = row["task"], row["attempt"]
        if key not in missing:
            raise ValueError("Unexpected or duplicate attempt")
        missing.remove(key)
        value = row["score"]
        if row.get("policy"):
            stops[stop_reason(row["policy"])] += 1
        if "error" in row:
            errors[row["error"]] += 1
        if "outcome" in row:
            outcomes[row["outcome"]] += 1
        if row["status"] == "scored":
            identities.add(row.get("agent_id"))
            if len(identities) > 1:
                raise ValueError("Mixed agent cards")
            if type(value) not in (int, float) or value not in (0, 1):
                raise ValueError("Expected a binary reward")
            scores[key[0]].append(value)
        elif value is not None:
            raise ValueError("Unscored attempt has a reward")
        statuses[row["status"]] += 1
        stamps = [at for at, name, _ in row.get("policy", {}).get("events", []) if name == "input_sent"]
        gaps.extend(b - a for a, b in zip(stamps, stamps[1:], strict=False))
    tasks = Counter(task for task, _ in schedule)
    valid = sum(map(len, scores.values()))
    passed = sum(map(sum, scores.values()))
    complete = valid == len(schedule)
    return {
        "planned": len(schedule),
        "attempted": len(rows),
        "missing": len(missing),
        "scored": valid,
        "unscored": len(rows) - valid,
        "passed": passed,
        "failed": valid - passed,
        "statuses": dict(statuses),
        "errors": dict(errors),
        "stops": dict(stops),
        "outcomes": dict(outcomes),
        "missing_attempts": sorted(missing),
        "pass_at_1": passed / valid if complete else None,
        "pass_cubed": mean(int(all(scores[t])) for t in tasks)
        if complete and set(tasks.values()) == {3}
        else None,
        "success_per_planned": passed / len(schedule),
        "dispatch_interval_ms": intervals(gaps),
        "per_task": {t: mean(scores[t]) if len(scores[t]) == n else None for t, n in tasks.items()},
    }


def diagnose(row):
    policy = row.get("policy", {})
    events = policy.get("events", [])
    signals = {
        "input_not_applied": "Execution",
        "input_refused": "Execution",
        "stale_or_revoked": "Controller",
        "safety_declined": "Safety",
        "goal_denied": "Safety",
        "goal_blocked": "Controller",
        "target_unverified": "Perception",
        "settle_timeout": "Perception",
        "decision_unavailable": "Model Service",
    }
    signal = next(((t, name) for t, name, _ in events if name in signals), None)
    return dict(
        task=row["task"],
        attempt=row["attempt"],
        outcome=row.get("outcome", row["status"]),
        stop=stop_reason(policy) if policy else None,
        raw_stop=policy.get("stop"),
        first_signal_ms=signal[0] if signal else None,
        signal=signal[1] if signal else None,
        inspect=signals[signal[1]]
        if signal
        else "Model Service"
        if policy.get("model_failures")
        else None,
        root_cause="Unknown",
    )


def report(folder):
    meta = json.loads((folder / "plan.json").read_text())
    rows = [json.loads(s) for s in (folder / "runs.jsonl").read_text().splitlines()]
    schedule = [tuple(item) for item in meta["schedule"]]
    result = summarize(schedule, rows)
    result["groups"] = {}
    for group, ids in meta["groups"].items():
        subset = [item for item in schedule if item[0] in ids]
        if subset:
            result["groups"][group] = summarize(subset, [r for r in rows if r["task"] in ids])
    usage = [r["policy"]["usage"] for r in rows if r.get("policy")]
    result["usage"] = {
        k: sum(item[k] for item in usage)
        for k in (
            "requests",
            "input_tokens",
            "output_tokens",
            "cost",
            "missing_cost",
            "missing_tokens",
            "cancelled",
        )
    }
    result["usage_coverage"] = len(usage)
    if result["usage"]["missing_cost"]:
        result["usage"]["reported_cost_subtotal"] = result["usage"]["cost"]
        result["usage"]["cost"] = None
    samples = defaultdict(list)
    for row in rows:
        for _, metric, value in row.get("policy", {}).get("events", []):
            if metric.endswith("_ms"):
                samples[metric].append(value)
    result["timings"] = {k: intervals(v) for k, v in samples.items()}
    result["halt"] = meta.get("halt")
    result["scope"] = (
        "local_controller" if meta.get("live", meta["card"]["name"] == "Doppio") else "observer"
    )
    result["official_time_per_step_s"] = None
    if result["scope"] == "observer":
        for table in (result, *result["groups"].values()):
            for key in ("pass_at_1", "pass_cubed", "success_per_planned", "per_task"):
                table.pop(key)
    result["diagnostics"] = [diagnose(row) for row in rows if row["score"] != 1]
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    print(json.dumps(report(parser.parse_args().folder), indent=2))
