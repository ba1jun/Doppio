"""Measure typed intent batches on a synthetic surface. No desktop writer or receipts."""

import asyncio
import json
from collections import Counter

from .field_workflow import surface
from .session import Controller


async def trial():
    pixels, buttons = surface(["Back", "Next", "Search"])
    rows = []
    proposals = []
    routed = asyncio.Event()

    def on_metric(name, _value):
        if name == "intent_ms":
            routed.set()

    def observe(event):
        if event["event"] == "action":
            proposals.append(event["turn"])

    async with Controller(source=True, observer=observe, on_metric=on_metric) as client:
        for case, request, expected in (
            ("launch", "Open Preview please.", {"op": "open", "target": "preview"}),
            ("button", "Click the Next button.", {"op": "press", "id": buttons[1]["id"]}),
            ("redirect", "Press Back.", {"op": "press", "id": buttons[0]["id"]}),
        ):
            row = {"case": case, "passed": False}
            rows.append(row)
            try:
                await client.start(
                    "com.apple.TextEdit",
                    control=True,
                    continuous=True,
                    pace="fast",
                    effort="none",
                    apps=["preview", "chrome", "notes", "textedit"],
                )
                await client.frame(pixels)
                await client.send("controls", window=client.channel, seq=client.seq, items=buttons)
                proposals.clear()
                if case == "redirect":
                    # Acknowledge the old turn's intent before replacing the active planner.
                    old = len(client.samples)
                    routed.clear()
                    await client.send("say", text="Explain the purpose of every visible button.")
                    await asyncio.wait_for(routed.wait(), 8)
                    if any(name == "first_output_ms" for name, _ in client.samples[old:]):
                        raise RuntimeError("No outstanding work")
                start, index = client.elapsed(), len(client.samples)
                await client.send("say", text=request)
                result = await client.wait("action", "question", "idle", limit_s=20)
                calls = Counter(name for name, _ in client.samples[index:])
                correct = (
                    result.get("action") == expected
                    and result.get("routine") is True
                    and proposals == [client.turn]
                )
                row.update(
                    correct=correct,
                    passed=correct and calls["decision_ms"] == 1 and calls["reasoning_ms"] == 0,
                    proposal_ms=round(client.elapsed() - start),
                    decision_calls=calls["decision_ms"],
                    reasoning_calls=calls["reasoning_ms"],
                )
            except (TimeoutError, RuntimeError) as exc:
                row["error"] = type(exc).__name__
                category = str(exc).split(" ", 1)[0]
                if category in {"closed", "error", "pause", "fatal", "Unexpected", "No"}:
                    row["failure_event"] = category
            finally:
                client.epoch += 1
                await client.send("control", mode="stop")
    return {"proposals_only": True, "passed": sum(r["passed"] for r in rows), "rows": rows}


if __name__ == "__main__":
    result = asyncio.run(trial())
    print(json.dumps(result))
    raise SystemExit(int(result["passed"] != len(result["rows"])))
