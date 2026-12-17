"""Measure live, single-click grounding on public OSWorld 2.1 screencasts.

This is an independent diagnostic, never an official task result. Only the PNG and
instruction reach the worker. No predicted guest action is executed.
"""

import argparse
import hashlib
import json
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from statistics import median

from benchmark.report import distribution, percentile
from benchmark.run import ROOT, LiveAgent

SOURCE = "3a140a3df8f351b22bb5b9526846f078e738777f"
REMOTE = f"https://huggingface.co/datasets/xlangai/osworld_v2_assets/resolve/{SOURCE}"
CACHE = ROOT / "var/osworld/frames"


@dataclass(frozen=True)
class Screen:
    path: str
    sha256: str
    seconds: float

    def png(self):
        CACHE.mkdir(parents=True, exist_ok=True)
        video = CACHE / Path(self.path).name
        if not video.exists():
            with tempfile.TemporaryDirectory(dir=CACHE) as temp:
                path = Path(temp) / video.name
                subprocess.run(
                    [
                        "curl",
                        "--proto",
                        "=https",
                        "--fail",
                        "--silent",
                        "--show-error",
                        "--location",
                        "--max-time",
                        "180",
                        "--retry",
                        "2",
                        "--output",
                        str(path),
                        f"{REMOTE}/{self.path}?download=true",
                    ],
                    check=True,
                )
                self.verify(path)
                path.replace(video)
        else:
            self.verify(video)
        return subprocess.check_output(
            [
                "ffmpeg",
                "-nostdin",
                "-loglevel",
                "error",
                "-protocol_whitelist",
                "file",
                "-ss",
                str(self.seconds),
                "-i",
                str(video),
                "-frames:v",
                "1",
                "-f",
                "image2pipe",
                "-c:v",
                "png",
                "-",
            ]
        )

    def verify(self, path):
        with path.open("rb") as f:
            if hashlib.file_digest(f, "sha256").hexdigest() != self.sha256:
                raise ValueError(f"Unexpected video digest for {self.path}")


@dataclass(frozen=True)
class Target:
    name: str
    instruction: str
    bounds: tuple[int, int, int, int]

    def measure(self, actions, error=None):
        if error:
            return "abstain" if error == "Uncertain" else "error"
        if len(actions) != 1:
            return "other"
        click = re.fullmatch(r"import pyautogui; pyautogui\.click\((\d+), (\d+)\)", actions[0])
        if not click:
            return "other"
        x, y = map(int, click.groups())
        left, top, right, bottom = self.bounds
        return "hit" if left <= x <= right and top <= y <= bottom else "miss"


# Control bounds annotated from original-resolution frames before running the policy.
SCENES = (
    (
        Screen(
            "shared/labplot.mp4",
            "3449e090378005246404a6c751804d1e6e21c8d31daad9afd601fad3475f79bb",
            82.5,
        ),
        (
            Target(
                "labplot.advanced", "Click Advanced in the visible Fit panel.", (1521, 361, 1622, 396)
            ),
            Target(
                "labplot.residuals",
                "Click the residuals entry in the Project Explorer.",
                (159, 602, 338, 629),
            ),
            Target("labplot.log", "Click the Log tab within Results.", (1401, 641, 1486, 675)),
        ),
    ),
    (
        Screen(
            "task_055/shotcut_rolling_credits_tutorial.mp4",
            "296c4830d7efe975f207547a49d4dee84e90c108022f65055fade59afe3be81c",
            37.5,
        ),
        (
            Target(
                "shotcut.audio",
                "Click Audio in the Filters list to show audio filters.",
                (177, 184, 258, 204),
            ),
            Target("shotcut.export", "Click the Export button in the top toolbar.", (865, 49, 906, 98)),
            Target(
                "shotcut.history",
                "Click the History tab underneath the Recent file list.",
                (1747, 734, 1808, 760),
            ),
        ),
    ),
    (
        Screen(
            "task_050/reaper_ducking_sidechain.mp4",
            "4f8be14cf7cba31827b398b89f7c92637250dfe0ff2655ed76aa22f9d8ae86a3",
            37.5,
        ),
        (
            Target(
                "reaper.detector", "Click the Detector input dropdown in ReaGate.", (964, 623, 1207, 659)
            ),
            Target(
                "reaper.attack", "Click into the Attack numeric value field.", (1281, 394, 1353, 441)
            ),
            Target("reaper.param", "Click the Param button in the FX window.", (1284, 223, 1383, 263)),
        ),
    ),
)


def run(rounds, out, profile, effort="default"):
    frames = [(scene.png(), targets) for scene, targets in SCENES]
    observations = []
    worker = LiveAgent(profile, effort=effort)
    try:
        for _ in range(rounds):
            for frame, targets in frames:
                for target in targets:
                    worker.reset()
                    _, actions = worker.predict(target.instruction, {"screenshot": frame})
                    result = {
                        "target": target.name,
                        "status": target.measure(actions, worker.error),
                        "error": worker.error,
                        **worker.stats[-1],
                    }
                    worker.error = None
                    observations.append(result)
                    print(json.dumps(result), flush=True)
    finally:
        worker.close()
    times = [r["ipc_total_ms"] for r in observations]
    report = {
        "benchmark": "public-video-grounding-only",
        "official_tasks_evaluated": 0,
        "revision": SOURCE,
        **worker.models,
        "rounds": rounds,
        "attempts": len(times),
        "hits": sum(r["status"] == "hit" for r in observations),
        "misses": sum(r["status"] == "miss" for r in observations),
        "abstentions": sum(r["status"] == "abstain" for r in observations),
        "other": sum(r["status"] == "other" for r in observations),
        "errors": sum(r["status"] == "error" for r in observations),
        "first_output_ms": distribution(
            [r["first_output_ms"] for r in observations if "first_output_ms" in r]
        ),
        "reasoning_escalations": sum(r.get("reasoning_escalation", 0) for r in observations),
        "ipc_p50_ms": round(median(times), 2),
        "ipc_p95_ms": percentile(times, 0.95),
    }
    print(json.dumps(report, indent=2))
    if out:
        out.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with out.open("x") as f:
            json.dump({**report, "samples": observations}, f, indent=2)
    return int(report["errors"] != 0)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rounds", type=int, choices=range(1, 11), default=1)
    parser.add_argument("--profile", choices=("native", "balanced"), default="balanced")
    parser.add_argument("--effort", choices=("default", "none", "low", "medium"), default="default")
    parser.add_argument("--out", type=Path, help="New JSON file for numeric results")
    args = parser.parse_args()
    if args.out and args.out.exists():
        parser.error("--out must name a new file")
    raise SystemExit(run(args.rounds, args.out, args.profile, args.effort))
