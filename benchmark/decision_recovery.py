"""Live reasoning escalation stress check. No desktop access or system input."""

import asyncio
import json
import time
from collections import Counter

from doppio.config import load
from doppio.core.intent import classify
from doppio.core.workflows.navigation import choose_result
from doppio.domain.actions import Plan, Search
from doppio.providers.desktop import DesktopModels


async def trial():
    # Only this process uses the stricter threshold. Never lower the desktop's floor.
    cfg = load()
    cfg.runtime.min_probability = 1.0
    counts = Counter()
    rows = []

    def record(name, value):
        if name in {"reasoning_escalation", "reasoning_resolved_ms", "decision_unavailable"}:
            counts[name] += 1

    async with DesktopModels(cfg, record) as policy:
        start = time.monotonic()
        result = await classify(
            policy, "先帮我打开一封新的待写邮件。", "speech", "", False, [], continuous=True
        )
        rows.append(
            {
                "test": "intent",
                "ok": result in ("launch", "navigate", "command"),
                "ms": round(1000 * (time.monotonic() - start)),
            }
        )
        start = time.monotonic()
        links = [{"label": "Design · interactive color wheel"}, {"label": "Design · keyboard reference"}]
        link = await choose_result(
            policy,
            "Open the interactive tool to pick colors",
            Search(op="search", query="color wheel"),
            links,
        )
        rows.append(
            {"test": "target", "ok": link == links[0], "ms": round(1000 * (time.monotonic() - start))}
        )
        start = time.monotonic()
        plan = Plan.model_validate(
            {"alternatives": [{"op": "ask"}], "say": "Which document should I summarize?"}
        )
        answer = await policy.select(
            plan,
            {"available_ops": ["ask"], "current_request": "Summarize a document", "source": "speech"},
        )
        rows.append(
            {
                "test": "question",
                "ok": answer.op == "ask",
                "ms": round(1000 * (time.monotonic() - start)),
            }
        )
    return {
        "strict_threshold": 1.0,
        "live": True,
        "dispatched": 0,
        "checks": rows,
        "counts": dict(counts),
        "passed": all(row["ok"] for row in rows)
        and counts["reasoning_escalation"] > 0
        and counts["reasoning_escalation"] == counts["reasoning_resolved_ms"],
    }


if __name__ == "__main__":
    report = asyncio.run(trial())
    print(json.dumps(report))
    raise SystemExit(int(not report["passed"]))
