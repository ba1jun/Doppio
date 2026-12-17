"""Real generated speech and controller. Isolated destinations, no native writer or mailbox."""

import argparse
import asyncio
import json

from doppio.capabilities import APPLICATIONS

from .desktop_voice import sensors, spoken_clips
from .field_workflow import surface
from .session import Controller

CASES = (
    ("empty", "先帮我打开 Gmail 的新邮件撰写窗口。", "press"),
    ("inbox", "请打开 Gmail 收件箱。", "gmail"),
    ("blank", "请在 Gmail 里打开一个空白写信窗口，什么也不用填。", "press"),
    ("missing", "请帮我写一封邮件，先不要发。", "question"),
    ("app", "打开电脑上的文本编辑应用。", "textedit"),
    ("search", "请用浏览器搜索二零二四年奥运会的赛程。", "search"),
)


async def trial(source=False):
    clips = await spoken_clips([text for _, text, _ in CASES])
    inbox, controls = surface(["Search", "Compose", "Settings"])
    results = []
    async with Controller(source=source) as client:

        async def publish_inbox():
            await client.frame(inbox)
            await client.send(
                "controls", window=client.channel, seq=client.seq, items=controls, service="gmail"
            )

        async with asyncio.timeout(55):
            await client.warmed.wait()
        for (case, _, target), clip in zip(CASES, clips, strict=True):
            await client.start(
                "com.google.Chrome",
                apps=sorted(APPLICATIONS),
                mic=True,
                control=True,
                continuous=True,
                voice=True,
                pace="fast",
                effort="none",
            )
            row = {"case": case, "passed": False}
            results.append(row)
            async with sensors(client, publish=publish_inbox if target == "press" else None) as audio:
                audio.extend(clip)
                try:
                    commit = await client.wait("utterance", limit_s=18)
                    row["remaining_audio_ms"] = round(len(audio) / 32)
                    result = await client.wait("action", "question", "idle", "utterance", limit_s=30)
                    action = result.get("action", {})
                    operation = action.get("op", result["event"])
                    name = action.get("target", operation)
                    matched = name == target
                    if target == "press":
                        matched &= action == {"op": "press", "id": controls[1]["id"]}
                    if target == "search":
                        matched &= any(
                            v in action.get("query", "") for v in ("2024", "二零二四", "二〇二四")
                        )
                    row.update(
                        result=name,
                        elapsed_ms=round(result["at_ms"] - commit["at_ms"]),
                        passed=matched
                        and result["turn"] == commit["turn"]
                        and (operation == "question" or result.get("routine") is True),
                    )
                except (RuntimeError, TimeoutError) as exc:
                    row["result"] = type(exc).__name__
            client.epoch += 1
            await client.send("control", mode="stop")
    return {"passed": sum(r["passed"] for r in results), "proposals_only": True, "rows": results}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", action="store_true")
    report = asyncio.run(trial(**vars(parser.parse_args())))
    print(json.dumps(report))
    raise SystemExit(int(report["passed"] != len(CASES)))
