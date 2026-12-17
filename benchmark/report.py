"""Aggregate evaluator returns and preserve unscored attempts and timing denominators."""

import argparse
import json
import math
from collections import Counter
from pathlib import Path
from statistics import fmean

if __package__:
    from .osworld_release import COMMIT, FULL_IDS, RELEASE, is_offline_split
else:
    from osworld_release import COMMIT, FULL_IDS, RELEASE, is_offline_split


REVIEW_EVENTS = (
    "target_abstention",
    "safety_abstention",
    "scope_abstention",
    "target_deferred",
    "scope_deferred",
    "safety_deferred",
    "semantic_deferred",
    "scope_confirm",
    "target_unverified",
    "evidence_refreshed",
    "resolution_timeout",
    "resolution_provider_error",
    "resolution_invalid",
    "invalid_plan",
    "plan_correction",
    "turn_step_limit",
    "target_declined",
    "safety_declined",
    "goal_declined",
    "matches_abstention",
    "guest_review_required",
)


def percentile(values, p):
    return sorted(values)[max(0, math.ceil(p * len(values)) - 1)] if values else None


def distribution(values):
    if any(type(x) not in (float, int) or not math.isfinite(x) or x < 0 for x in values):
        raise ValueError("Invalid timing")
    return {"n": len(values), **{f"p{p}": percentile(values, p / 100) for p in (50, 95, 99)}}


def unresolved(step):
    """Count requests lacking an accepted resolution. No inference about the cause."""
    completed = len(step.get("reasoning_resolved_samples_ms", [])) + int("reasoning_resolved_ms" in step)
    return max(0, step.get("reasoning_escalation", 0) - completed)


def fail_context(rows):
    """Classify a single terminal FAIL only where calls and guest steps align.

    An episode may contain several phases, or ask a question without a guest
    step. Never attribute an earlier phase's failure to a later proposal.
    """
    reasons = Counter()
    calls = []
    for row in rows:
        steps = row.get("guest_steps", {})
        timings = row.get("timings", [])
        if (
            row.get("score") is None
            or steps.get("fail") != 1
            or steps.get("done", 0)
            or not timings
            or len(timings) != sum(steps.values())
        ):
            continue
        calls.append(len(timings))
        last = timings[-1]
        proposals = [name for name, flag in last.items() if name.startswith("proposed_") and flag == 1]
        if last.get("guest_review_required") == 1:
            reasons["human_review_required"] += 1
        elif last.get("turn_step_limit") == 1:
            reasons["turn_step_limit"] += 1
        elif unresolved(last):
            reasons["unresolved_escalation"] += 1
        elif last.get("safety_declined") and len(proposals) == 1:
            reasons["safety_declined"] += 1
        elif any(name.startswith("proposal_") and flag == 1 for name, flag in last.items()):
            # The controller already selected a proposal. An earlier Jev
            # abstention can have been resolved during the same call.
            reasons["after_selection"] += 1
        elif not proposals and row.get("agent_error") == "TimeoutError" and "reasoning_ms" not in last:
            reasons["timeout_before_proposal"] += 1
        elif (
            len(proposals) == 1
            and proposals[0] in {"proposed_click", "proposed_wait"}
            and any(last.get(event) == 1 for event in REVIEW_EVENTS)
        ):
            reasons[proposals[0].removeprefix("proposed_") + "_review"] += 1
        elif proposals == ["proposed_fail"] and not row.get("agent_error"):
            reasons["planner_fail"] += 1
        else:
            reasons["other_or_unknown"] += 1
    return {"n": len(calls), "last_stage": dict(reasons), "max_calls": max(calls, default=None)}


def summary(rows):
    ids = {(row["domain"], row["task_id"]) for row in rows}
    if not rows or len(rows) != len(ids):
        raise ValueError("Supply a nonempty run with one attempt per task")
    # A startup failure can lack model metadata. Do not drop it, or mix distinct runs.
    spec = {}
    for key in (
        "run_id",
        "worker_sha256",
        "policy",
        "controller_max_steps",
        "session_minutes",
        "release",
        "revision",
        "suite",
        "suite_size",
        "provider",
        "profile",
        "max_steps",
        "setup_boots",
        "refresh_unchanged",
        "pause_s",
        "proxy",
        "recording",
        "isolated_guest",
        "guest_vga",
        "guest_cpu",
        "reasoning",
        "decision",
        "effort",
        "pace",
        "decision_images",
        "min_probability",
    ):
        values = {row[key] for row in rows if key in row}
        if len(values) > 1:
            raise ValueError(f"Mixed specifications: {key}")
        if (
            key in {"run_id", "policy", "worker_sha256", "setup_boots", "refresh_unchanged"}
            and values
            and any(key not in row and (key != "policy" or row.get("timings")) for row in rows)
        ):
            raise ValueError(f"Missing specification: {key}")
        if values:
            spec[key] = values.pop()
    scores = [row["score"] for row in rows if row["score"] is not None]
    if any(type(x) not in (int, float) or not math.isfinite(x) or not 0 <= x <= 1 for x in scores):
        raise ValueError("Invalid scores")
    if any(row["status"] == "scored" and row["score"] is None for row in rows):
        raise ValueError("Missing evaluator return")
    expected = spec.get("suite_size")
    if expected is not None and (type(expected) is not int or expected < len(rows)):
        raise ValueError("Invalid suite size")
    complete = (
        spec.get("release") == RELEASE
        and spec.get("revision") == COMMIT
        and not spec.get("isolated_guest")
        and "setup_boots" not in spec
        and spec.get("provider") != "qemu-native"
        and all(row["status"] == "scored" and row["domain"] == "tasks" for row in rows)
    )
    full = (
        complete
        and spec.get("suite") == "all"
        and expected == len(FULL_IDS)
        and ids == {("tasks", task) for task in FULL_IDS}
    )
    offline = (
        complete
        and spec.get("suite") == "offline"
        and expected == 82
        and is_offline_split(row["task_id"] for row in rows)
    )
    counts = Counter()
    measured = [row for row in rows if "guest_steps" in row]
    for row in measured:
        steps = row["guest_steps"]
        if any(
            key not in {"input", "wait", "fail", "done"} or type(n) is not int or n < 0
            for key, n in steps.items()
        ) or sum(steps.values()) != len(row["guest_steps_ms"]):
            raise ValueError("Invalid guest step counts")
        counts.update(steps)
    decisions = Counter()
    policy_steps = escalated_steps = 0
    for row in rows:
        for step in row.get("timings", []):
            policy_steps += 1
            escalated_steps += int(step.get("reasoning_escalation", 0) > 0)
            for event in REVIEW_EVENTS:
                if step.get(event) == 1:
                    decisions[event] += 1
    out = {
        "specification": spec,
        "complete_2_1_run": full,
        "complete_offline_2_1_run": offline,
        "complete_offline_2_1_score_percent": 100 * fmean(scores) if offline else None,
        "attempted": len(rows),
        "tasks_with_policy_calls": sum(bool(row.get("timings")) for row in rows),
        "tasks_with_guest_steps": sum(bool(row.get("guest_steps_ms")) for row in rows),
        "tasks_with_step_breakdown": len(measured),
        "tasks_with_gui_input_attempts": sum(bool(r["guest_steps"].get("input")) for r in measured),
        "guest_step_counts": dict(counts),
        "single_fail_context": fail_context(rows),
        "review_events": dict(decisions),
        "policy_steps": policy_steps,
        "steps_with_escalation": escalated_steps,
        "escalated_step_fraction": escalated_steps / policy_steps if policy_steps else None,
        "reasoning_escalations": sum(
            step.get("reasoning_escalation", 0) for row in rows for step in row.get("timings", [])
        ),
        "unresolved_escalations": sum(
            unresolved(step) for row in rows for step in row.get("timings", [])
        ),
        "controller_input_receipts": sum(
            step.get("receipt_ok", 0) for row in rows for step in row.get("timings", [])
        ),
        "agent_errors": dict(Counter(r["agent_error"] for r in rows if r.get("agent_error"))),
        "scored": len(scores),
        "positive_returns": sum(score > 0 for score in scores),
        "perfect_returns": scores.count(1),
        "unscored": len(rows) - len(scores),
        "not_attempted": expected - len(rows) if expected is not None else None,
        "errors": sum(row["status"] != "scored" for row in rows),
        "failure_stages": dict(
            Counter(row.get("error_stage", row["status"]) for row in rows if row["status"] != "scored")
        ),
        "policy_abstentions": sum(row.get("abstentions", 0) for row in rows),
        "mean_evaluator_score": fmean(scores) if scores else None,
        "mean_including_unscored_as_zero": sum(scores) / len(rows) if scores else None,
        "complete_2_1_score_percent": 100 * fmean(scores) if full else None,
    }
    successful = [row for row in rows if row["status"] == "scored" and row["score"] == 1]
    samples = {
        "wall_s": [row["wall_s"] for row in rows],
        "interaction_s": [row["interaction_s"] for row in rows if "interaction_s" in row],
        "successful_wall_s": [row["wall_s"] for row in successful],
        "successful_interaction_s": [
            row["interaction_s"] for row in successful if "interaction_s" in row
        ],
    }
    for row in rows:
        if "refresh_ms" in row:
            samples.setdefault("refresh_ms", []).extend(row["refresh_ms"])
        for attempt in row.get("setup_attempts", []):
            samples.setdefault("task_setup_s", []).append(attempt["seconds"])
        if "display_wait_s" in row:
            samples.setdefault("display_wait_s", []).extend(row["display_wait_s"])
        if "guest_steps_ms" in row:
            samples.setdefault("guest_step_ms", []).extend(row["guest_steps_ms"])
        for step in row.get("timings", []):
            for name, value in step.items():
                if name.endswith("_samples_ms"):
                    samples.setdefault(name.removesuffix("_samples_ms") + "_ms", []).extend(value)
                elif name.endswith("_ms") and name != "guest_step_ms":
                    samples.setdefault(name, []).append(value)
    for name, values in samples.items():
        out[name] = distribution(values)
    # The simulator can stop before dispatch. Preserve all measured calls,
    # even if their sum exceeds the interval through the last guest step.
    out["time_totals_s"] = {
        label: round(math.fsum(samples[key]) / 1000, 3)
        for label, key in (
            ("policy_with_ipc", "ipc_total_ms"),
            ("guest_steps", "guest_step_ms"),
            ("after_answer", "answer_refresh_ms"),
            ("escalation_within_policy", "reasoning_resolved_ms"),
            ("refresh_within_guest_steps", "refresh_ms"),
        )
        if samples.get(key)
    }
    if any(row.get("interaction_s", 0) > row["wall_s"] for row in rows):
        raise ValueError("Interaction exceeds wall time")
    out["successful_within_120s"] = sum(t <= 120 for t in samples["successful_interaction_s"])
    return out


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("records", type=Path)
    args = parser.parse_args()
    print(
        json.dumps(
            summary([json.loads(line) for line in args.records.read_text().splitlines()]), indent=2
        )
    )
