"""Summarize completed live controller runs and retain every premature end."""

import argparse
import json
import statistics
from pathlib import Path

from .report import distribution


def summarize(rows: list[dict]) -> dict:
    if not rows or len({r["seed"] for r in rows}) != len(rows):
        raise ValueError("Need one row per independent seed")
    valid = []
    incomplete = []
    for row in rows:
        samples = row["reactions_ms"]
        distribution(samples)
        if (
            type(row["hits"]) is not int
            or row["hits"] != len(samples)
            or type(row["misses"]) is not int
            or row["misses"] < 0
            or not 0 < row["duration_s"] <= 60
        ):
            raise ValueError("Inconsistent run counters")
        if row["valid"] is True and row["duration_s"] == 60 and not row["failure"]:
            valid.append(row)
        else:
            incomplete.append({k: row[k] for k in ("seed", "duration_s", "failure", "hits", "misses")})
    hits = sum(r["hits"] for r in valid)
    misses = sum(r["misses"] for r in valid)
    samples = [ms for r in valid for ms in r["reactions_ms"]]
    return {
        "scope": "pixels_to_controller_coordinates",
        "attempted": len(rows),
        "full_minutes": len(valid),
        "incomplete": incomplete,
        "hits_by_run": [r["hits"] for r in valid],
        "hits": hits,
        "misses": misses,
        "accuracy": hits / (hits + misses) if hits + misses else None,
        "hits_per_minute": hits / len(valid) if valid else None,
        "reaction_ms": {
            "mean": statistics.fmean(samples) if samples else None,
            **distribution(samples),
        },
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("log", type=Path, help="One JSONL file from benchmark.reaction")
    log = parser.parse_args().log
    report = summarize([json.loads(row) for row in log.read_text().splitlines() if row.strip()])
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
