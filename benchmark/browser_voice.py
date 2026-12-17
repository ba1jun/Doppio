"""Interrupt a spoken question with a short answer, then redirect a pending Chrome proposal.

Live duplex protocol, synthetic input and neutral test image. No host writer or approvals.
"""

import argparse
import asyncio
import json

from .desktop_voice import sensors, spoken_clips
from .session import Controller


async def trial(source=False):
    prompts = (
        "帮我在网上搜一下。",
        "水星的直径。",
        "先别搜了，帮我打开 Gmail 邮箱。",
    )
    clips = await spoken_clips(prompts)
    pcm = asyncio.Event()
    commits = {}
    recognition = []
    questions = []
    proposals = []

    def observe(m):
        if m["event"] == "pcm":
            pcm.set()
        if m["event"] == "utterance":
            commits[m["turn"]] = m["at_ms"]
            recognition.append({"query": "水星" in m["text"], "mail": "gmail" in m["text"].casefold()})
        if m["event"] == "question":
            questions.append(m["at_ms"] - commits[m["turn"]])
        if m["event"] == "action":
            proposals.append(m["action"]["op"])

    async with Controller(source=source, observer=observe) as client:
        await client.start(
            "com.google.Chrome",
            apps=["chrome", "gmail"],
            mic=True,
            control=True,
            continuous=True,
            voice=True,
            pace="fast",
            effort="none",
        )

        async with sensors(client) as raw:
            raw.extend(clips[0])
            await client.wait("utterance")
            await client.wait("question")
            await asyncio.wait_for(pcm.wait(), 20)
            raw.extend(clips[1])
            await client.wait("utterance")
            first = await client.wait("action")
            raw.extend(clips[2])
            second = await client.wait("action")
            ok = (
                len(questions) == 1
                and len(commits) == 3
                and proposals == ["search", "open"]
                and "水星" in first["action"].get("query", "")
                and second["action"].get("target") == "gmail"
                and first["turn"] < second["turn"]
            )
            return {
                "passed": ok,
                "questions": len(questions),
                "pcm": pcm.is_set(),
                "proposals": proposals,
                "commits": len(commits),
                "approvals": 0,
                "recognized": recognition,
                "correct_search": "水星" in first["action"].get("query", ""),
                "correct_site": second["action"].get("target") == "gmail",
                "after_transcript_ms": [
                    *map(round, questions),
                    *[round(m["at_ms"] - commits[m["turn"]]) for m in (first, second)],
                ],
            }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", action="store_true")
    result = asyncio.run(trial(parser.parse_args().source))
    print(json.dumps(result))
    raise SystemExit(0 if result["passed"] else 1)
