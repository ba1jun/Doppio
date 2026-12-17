"""Live model selection on generated editor surfaces, with no host input or mailbox."""

import argparse
import asyncio
import json
from contextlib import nullcontext

from aiohttp import ClientError

from .desktop_voice import sensors, spoken_clips
from .field_workflow import surface
from .session import Controller


async def trial(source=False, keyboard=False):
    instruction = "帮我在这封邮件的正文里输入今天下午开会，其他地方留空。"
    if not keyboard:
        try:
            (speech,) = await spoken_clips([instruction])
        except (ClientError, TimeoutError, OSError) as error:
            return {"passed": 0, "host_actions": 0, "error": type(error).__name__, "rows": []}
    rows = []
    async with Controller(source=source) as client:
        if not keyboard:
            async with asyncio.timeout(55):
                await client.warmed.wait()
        for name, service, role in (
            ("body", "gmail", "AXInsertField"),
            ("empty", "gmail", "AXEmptyField"),
            ("project", "other", "AXInsertField"),
        ):
            mail = service == "gmail"
            spoken = mail and not keyboard
            fields = ["To", "Subject", "Message Body"] if mail else ["Owner", "Title", "Description"]
            pixels, items = surface(["Send", "Discard"] if mail else ["Publish", "Cancel"], fields)
            items[-1]["role"] = role
            token = items[-1]["id"]
            expected = "今天下午开会" if mail else "Cedar"

            async def publish(pixels=pixels, items=items, service=service, mail=mail):
                await client.frame(pixels)
                await client.send(
                    "controls",
                    window=client.channel,
                    seq=client.seq,
                    items=items,
                    service=service,
                    editor=mail,
                )

            await client.start(
                "com.google.Chrome",
                mic=spoken,
                control=True,
                continuous=True,
                voice=False,
                apps=["chrome", "gmail"],
                pace="fast",
                effort="none",
            )
            row = {"case": name, "spoken": spoken, "passed": False}
            rows.append(row)
            sample_start = len(client.samples)
            try:
                feed = sensors(client, publish=publish) if spoken else nullcontext()
                async with feed as stream:
                    if spoken:
                        stream.extend(speech)
                        commit = await client.wait("utterance", limit_s=18)
                        row["recognized"] = expected in commit["text"]
                        start = commit["at_ms"]
                    else:
                        await publish()
                        start = client.elapsed()
                        await client.send(
                            "say",
                            text=instruction if mail else "Insert just Cedar in the Description field.",
                        )
                    event = await client.wait("action", "idle", "question", limit_s=25)
                    action = event.get("action", {})
                    op = action.get("op", event["event"])
                    entries = action.get("fields", []) if op == "fill" else [action]
                    target = len(entries) == 1 and entries[0].get("id") == token
                    correct = target and entries[0].get("text", "").strip("。.") == expected
                    routine = event.get("routine") is True
                    row.update(
                        operation=op,
                        only_requested_field=target,
                        content=correct,
                        routine=routine,
                        ms=round(event["at_ms"] - start),
                        passed=correct
                        and routine
                        and row.get("recognized", True)
                        and op == ("insert" if role == "AXInsertField" else "fill"),
                    )
            except (RuntimeError, TimeoutError) as error:
                row["error"] = type(error).__name__
            samples = client.samples[sample_start:]
            row["decision_calls"] = sum(name == "decision_ms" for name, _ in samples)
            row["reasoning_calls"] = sum(name == "reasoning_ms" for name, _ in samples)
            client.epoch += 1
            await client.send("control", mode="stop")
    return {"passed": sum(r["passed"] for r in rows), "host_actions": 0, "rows": rows}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", action="store_true")
    parser.add_argument("--keyboard", action="store_true")
    report = asyncio.run(trial(**vars(parser.parse_args())))
    print(json.dumps(report))
    raise SystemExit(int(report["passed"] != 3))
