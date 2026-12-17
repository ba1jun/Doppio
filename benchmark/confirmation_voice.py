"""Live Qwen replies to held proposals on a generated surface. No OS input, audio device or receipt."""

import argparse
import asyncio
import json

from .desktop_voice import sensors, spoken_clips
from .session import Controller


async def trial(*, source=False):
    clips = await spoken_clips(["取消。", "换个任务，请打开计算器。"])
    rows = []
    audio = asyncio.Event()
    token = None

    def observe(event):
        if event["event"] == "pcm" and event.get("confirmation") == token and token:
            audio.set()

    async with Controller(source=source, observer=observe) as client:
        for mode, clip in zip(("cancel", "redirect"), clips, strict=True):
            row = {"case": mode, "passed": False}
            rows.append(row)
            try:
                await client.start(
                    "com.apple.TextEdit",
                    apps=["preview", "calculator"],
                    control=True,
                    continuous=True,
                    mic=True,
                    voice=True,
                    pace="fast",
                    effort="none",
                )
                async with sensors(client) as raw:
                    await client.send("say", text="打开预览应用。")
                    request = await client.wait("action", "idle", "question", limit_s=18)
                    if request.get("action") != {"op": "open", "target": "preview"}:
                        row["error"] = "initial_request"
                        continue
                    token, turn = request["id"], request["turn"]
                    audio.clear()
                    start = client.elapsed()
                    # The isolated peer deliberately holds an otherwise harmless
                    # action to exercise the conversation, never granting it.
                    await client.send(
                        "confirmation", turn=turn, id=token, phase="ask", question="要打开这个应用吗？"
                    )
                    await asyncio.wait_for(audio.wait(), 15)
                    row["question_pcm_ms"] = round(client.elapsed() - start)
                    started = client.elapsed()
                    raw.extend(clip)
                    onset = await client.wait(
                        "confirmation_onset", "invalidate", "utterance", limit_s=10
                    )
                    row["onset_ms"] = round(onset["at_ms"] - started)
                    final = await client.wait(
                        "confirmation_text", "invalidate", "utterance", "idle", limit_s=15
                    )
                    row["commit_ms"] = round(final["at_ms"] - started)
                    row["bound"] = all(
                        e.get("id") == token and e["turn"] == turn for e in (onset, final)
                    )
                    if not row["bound"]:
                        continue
                    if mode == "cancel":
                        row["recognized"] = final["text"].strip(" .!！。") == "取消"
                        await client.send("cancel")
                        barrier = await client.wait("invalidate")
                        row["passed"] = barrier["turn"] > turn and row["recognized"]
                    else:
                        row["recognized"] = "计算器" in final["text"]
                        await client.send("confirmation", turn=turn, id=token, phase="redirect")
                        committed = await client.wait("utterance", limit_s=5)
                        updated = await client.wait("action", "question", "idle", limit_s=18)
                        row["new_action_ms"] = round(updated["at_ms"] - final["at_ms"])
                        row["passed"] = (
                            row["recognized"]
                            and committed["text"] == final["text"]
                            and updated["turn"] == committed["turn"] > turn
                            and updated.get("action") == {"op": "open", "target": "calculator"}
                        )
                        await client.send("cancel")
            except TimeoutError:
                row["error"] = "timeout"
            except RuntimeError:
                row["error"] = "controller"
    return {
        "synthetic_speech": True,
        "host_actions": 0,
        "passed": sum(r["passed"] for r in rows),
        "rows": rows,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", action="store_true")
    try:
        report = asyncio.run(trial(**vars(parser.parse_args())))
    except Exception as exc:
        print(json.dumps({"error": type(exc).__name__}))
        raise SystemExit(1) from None
    print(json.dumps(report))
    raise SystemExit(int(report["passed"] != 2))
