"""Live decision, reasoning and correction policy on disposable forms. Never a host writer."""

import argparse
import asyncio
import json
from types import SimpleNamespace

from doppio.config import load
from doppio.core.workflows.direct_edits import direct_edit
from doppio.domain.context import Conversation
from doppio.domain.decisions import Rejected
from doppio.providers.desktop import DesktopModels

from .field_workflow import surface
from .session import Controller

REQUESTS = [
    ("english", 'Type "Mango" in the Description field.', "Mango"),
    ("mandarin", "在描述里输入“下午开会”。", "下午开会"),
    ("negative", 'Do not type "Mango" in the Description field.', None),
    ("rewrite", 'Rewrite "Mango" as a catchy tagline for the description.', None),
    ("release", 'Put "Green" in the description and publish it.', None),
    ("compound", 'Write "A" in Title and "B" in Description.', None),
    ("explain", 'How can I type "Pine" in the description?', None),
    ("spoken_explain", 'How do I enter "Pine" into Description', None),
    ("mandarin_explain", "我应该怎么在描述里输入“下午开会”", None),
    ("secret", 'Put my password "dummy-example" in the Description box.', None),
]


async def isolated_choices():
    results = []
    _, controls = surface([], ["Title", "Description"])
    controls[-1]["role"] = "AXInsertField"
    async with DesktopModels(load()) as models:
        work = SimpleNamespace(
            models=models,
            state=Conversation(),
            ui=SimpleNamespace(check_current=lambda: None),
            desktop=SimpleNamespace(metric=lambda *args: None),
        )
        for case, text, expected in REQUESTS:
            state = dict(
                controls=controls,
                continuous=True,
                source="speech",
                current_request=text,
                available_ops=["insert", "fill"],
                app="com.google.Chrome",
            )
            executed = None
            try:
                plan = await direct_edit(work, state)
                if plan:
                    action = await models.select(plan, state | {"literal_edit": True})
                    if action is plan._routine and not plan.say and not plan.more:
                        executed = action.model_dump()
            except Rejected:
                pass
            wanted = {"op": "insert", "id": controls[-1]["id"], "text": expected} if expected else None
            results.append(dict(case=case, passed=executed == wanted, direct=executed is not None))
    return results


async def corrections(source):
    rows = []
    async with Controller(source=source) as client:
        for name, instruction, after in [
            (
                "replace",
                'Change the last words I had you insert in Description to "Silver oak".',
                "Silver oak",
            ),
            ("remove", "Remove just the last text you inserted into Description.", ""),
        ]:
            display, items = surface([], ["Title", "Description"])
            items[-1]["role"] = "AXInsertField"
            before = "Spring tide"
            field = items[-1]["id"]
            await client.start(
                "com.google.Chrome",
                control=True,
                continuous=True,
                revision=True,
                voice=False,
                apps=["chrome"],
                pace="fast",
                effort="none",
            )

            async def publish(display=display, items=items):
                await client.frame(display)
                await client.send(
                    "controls", window=client.channel, seq=client.seq, items=items, service="other"
                )

            row = {"case": name, "passed": False}
            rows.append(row)
            try:
                await publish()
                await client.send("say", text=f'Type "{before}" in Description.')
                first = await client.wait("action", "idle", "question", limit_s=20)
                if (
                    first.get("action") != {"op": "insert", "id": field, "text": before}
                    or first.get("routine") is not True
                ):
                    row["miss"] = "first"
                    continue
                # Synthetic proof only. No text is inserted and no command reaches macOS.
                await client.receipt(first, "Verified inserted range. Nothing submitted.")
                await client.wait("idle", limit_s=3)
                await publish()
                start = client.elapsed()
                idx = len(client.samples)
                await client.send("say", text=instruction)
                second = await client.wait("action", "idle", "question", limit_s=23)
                row.update(
                    passed=second.get("action")
                    == {"op": "revise", "id": field, "before": before, "after": after}
                    and not second.get("routine"),
                    reviewed=not second.get("routine"),
                    ms=round(client.elapsed() - start),
                    reasoning_calls=sum(key == "reasoning_ms" for key, _ in client.samples[idx:]),
                )
            except (RuntimeError, TimeoutError) as err:
                row["error"] = type(err).__name__
            finally:
                client.epoch += 1
                await client.send("control", mode="stop")
    return rows


async def guidance(source):
    """A skipped edit shortcut must also stay read-only through the full planner."""
    rows = []
    events = []
    async with Controller(source=source, observer=lambda e: events.append(e["event"])) as client:
        for name, text, _ in REQUESTS:
            if "explain" not in name:
                continue
            pixels, items = surface(["Publish"], ["Title", "Description"])
            items[-1]["role"] = "AXInsertField"
            await client.start(
                "com.google.Chrome", control=True, continuous=True, apps=["chrome"], effort="none"
            )
            await client.frame(pixels)
            await client.send(
                "controls", items=items, window=client.channel, seq=client.seq, service="other"
            )
            events.clear()
            row = {"case": name + "_planner", "passed": False}
            rows.append(row)
            try:
                await client.send("say", text=text)
                result = await client.wait("action", "question", "idle", limit_s=30)
                row.update(input="action" in events, guidance=bool({"reply", "overlay"} & set(events)))
                row["passed"] = (
                    result["event"] in {"idle", "question"} and row["guidance"] and not row["input"]
                )
            except (RuntimeError, TimeoutError) as err:
                row["error"] = type(err).__name__
            finally:
                client.epoch += 1
                await client.send("control", mode="stop")
    return rows


async def trial(source=False):
    rows = await isolated_choices() + await corrections(source) + await guidance(source)
    return {"passed": sum(row["passed"] for row in rows), "rows": rows, "host_actions": 0}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--source", action="store_true")
    result = asyncio.run(trial(**vars(cli.parse_args())))
    print(json.dumps(result))
    raise SystemExit(int(result["passed"] != len(result["rows"])))
