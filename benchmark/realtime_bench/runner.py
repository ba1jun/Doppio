"""Run the pinned public suite locally. No models unless --live is explicit."""

import argparse
import asyncio
import hashlib
import json
import multiprocessing
import os
import platform
import subprocess
import time
from concurrent.futures import ProcessPoolExecutor
from contextlib import nullcontext
from datetime import UTC, datetime
from itertools import groupby
from pathlib import Path

import yaml

from doppio.config import load

from .environment import ProtocolError, guest_env, serve
from .episode import play
from .report import report, step_intervals

ROOT = Path(__file__).resolve().parents[2]
ENV = ROOT / "var/realtime-bench/env"
RESULTS = ROOT / "results/realtime-bench"
SUITE = "513cf74cc247fcfa6600ced4082fdf94a71d1094f5727146c3afbd08c623df3e"
HARNESS = "23925293445cc0312baa3f34c391bdb38441dc356845a27ff353b916e08b28fa"


def groups(env):
    raw = (env / "realtime_tasks/sets/public.yaml").read_bytes()
    if (
        hashlib.sha256(raw).hexdigest()
        != "6516a066db26d807fdbdfb9aa6d9130cbb103d16430a5a59bd633873f60b2961"
    ):
        raise ValueError("Unexpected task manifest")
    return {c["public_category"]: c["task_ids"] for c in yaml.safe_load(raw)["categories"]}


def check_environment(env):
    def output(*command):
        return subprocess.check_output(
            command, cwd=env, env=guest_env(env), text=True, stderr=subprocess.DEVNULL, timeout=60
        ).strip()

    suites = output(".venv/bin/tide", "suites")
    if not all(key in suites for key in (SUITE, HARNESS, "15 tasks")):
        raise ProtocolError("Wrong task suite or harness")
    version = output("apptainer", "version")
    if not version.startswith("1.4."):
        raise ProtocolError("Unsupported Apptainer")
    return dict(
        apptainer=version,
        guest_python=output(".venv/bin/python", "--version"),
        uv=output("uv", "--version"),
        kernel=platform.release(),
        cpu_count=os.cpu_count(),
        memory_gib=round(os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE") / 2**30, 1),
    )


def fingerprint():
    h = hashlib.sha256()
    for folder in ("doppio", "benchmark"):
        for path in sorted((ROOT / folder).rglob("*.py")):
            h.update(
                str(path.relative_to(ROOT)).encode() + b"\0" + hashlib.sha256(path.read_bytes()).digest()
            )
    return h.hexdigest()


def agent_identity(card):
    """Let the pinned Tide release canonicalize the full card, including model metadata."""
    return subprocess.check_output(
        [
            ".venv/bin/python",
            "-I",
            "-c",
            "import sys; from tide.interface.agent_card import AgentCard; "
            "print(AgentCard.model_validate_json(sys.stdin.read()).id)",
        ],
        input=json.dumps(card),
        cwd=ENV,
        env=guest_env(ENV),
        text=True,
        stderr=subprocess.DEVNULL,
        timeout=30,
    ).strip()


def score(doc, task, mode, group, agent_id):
    (g,) = doc["groups"]
    (row,) = g["tasks"]
    expected = {
        "agent_id": agent_id,
        "suite_id": "public",
        "suite_version": "1.5+dev",
        "mode": "default",
        "clock_mode": "wall",
        "suite_hash": SUITE,
        "harness_hash": HARNESS,
        "public_category": group,
        "interaction_mode": mode,
        "protocol": "wall-clock",
        "expected": 1,
        "scored": 1,
        "invalid": 0,
        "missing": 0,
        "partial": False,
    }
    if (
        any(g.get(k) != v for k, v in expected.items())
        or row["task_id"].split("__")[-1] != task
        or row.get("status") != "scored"
        or row["outcome"] not in ("pass", "fail", "timeout")
        or row["solved"] is not (row["outcome"] == "pass")
        or not g.get("runtime_config_hash")
    ):
        raise ProtocolError("Invalid or inconsistent result")
    return {
        "status": "scored",
        "score": int(row["solved"]),
        "outcome": row["outcome"],
        "world_s": row["world_time_s"],
        "seed": g["seed"],
        "decisions": row["decisions"],
        "configuration": g["runtime_config_hash"],
        "agent_id": g["agent_id"],
        "basis_age_s": row.get("streaming", {}).get("actions", {}).get("frame_age_s"),
    }


def now():
    return datetime.now(UTC).isoformat()


async def episode(task, group, path, cfg, settings, identity, row):
    mode = settings["mode"]
    async with serve(ENV, path, task, mode, row) as endpoint:
        await play(endpoint, cfg, mode, settings["profile"], row)
    if row["exit_code"] or row["end"] == "invalid_run":
        raise ProtocolError("Episode invalid")
    folder = ENV / "temp" / row["episode"]
    result = json.loads((folder / "report.json").read_text())
    row.update(score(result, task, mode, group, identity))
    row["step_intervals_s"] = step_intervals(folder, task, mode, result["groups"][0]["tasks"][0])


def isolated_episode(*args):
    # The usage meter patches the provider for this process only.
    row = {}
    try:
        asyncio.run(episode(*args, row))
    except Exception as exc:
        row["error"] = type(exc).__name__
    return row


async def collect(meta, path, cfg, log):
    settings = meta["card"]["settings"]
    jobs = meta["jobs"]
    categories = {t: g for g, tasks in meta["groups"].items() for t in tasks}

    async def worker(queue, pool):
        while "halt" not in meta:
            item = next(queue, None)
            if item is None:
                return
            task, attempt = item
            if fingerprint() != settings["source_sha256"]:
                meta["halt"] = "source_changed"
                return
            row = dict(task=task, attempt=attempt, started=now(), status="invalid", score=None)
            start = time.monotonic()
            args = task, categories[task], path, cfg, settings, meta["agent_id"]
            try:
                if pool is None:
                    await episode(*args, row)
                else:
                    row.update(
                        await asyncio.get_running_loop().run_in_executor(pool, isolated_episode, *args)
                    )
            except Exception as exc:
                row["error"] = type(exc).__name__
            finally:
                row.update(finished=now(), wall_s=round(time.monotonic() - start, 3))
                log.write(json.dumps(row) + "\n")
                log.flush()
                print(task, attempt, row["status"], row["score"], row.get("error", ""), flush=True)
            policy = row.get("policy", {})
            if row["status"] != "scored":
                meta.setdefault("halt", "invalid_episode")
            elif policy.get("model_failures") and not policy["counts"].get("input_sent"):
                meta.setdefault("halt", "model_failure_without_dispatch")

    # Finish in-flight attempts after a halt. Never start the next round early.
    with (
        ProcessPoolExecutor(jobs, mp_context=multiprocessing.get_context("spawn"))
        if jobs > 1
        else nullcontext()
    ) as pool:
        for _, queue in groupby(meta["schedule"], key=lambda item: item[1]):
            await asyncio.gather(*(worker(queue, pool) for _ in range(jobs)))
            if "halt" in meta:
                break


async def run(args):
    os.umask(0o077)
    catalog = groups(ENV)
    all_ids = [t for ids in catalog.values() for t in ids]
    selected = {"all": all_ids, "sample": [v[0] for v in catalog.values()]}.get(args.task, [args.task])
    if not set(selected) <= set(all_ids):
        raise ValueError("Unknown task")
    if not args.name or Path(args.name).name != args.name or args.name in (".", ".."):
        raise ValueError("Invalid name")
    schedule = [(t, i + 1) for i in range(args.rounds) for t in selected]
    host = await asyncio.to_thread(check_environment, ENV)
    cfg = load() if args.live else None
    commit = (
        await asyncio.to_thread(
            subprocess.check_output, ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
        )
    ).strip()
    card = {
        "name": "Doppio" if cfg else "observer",
        "version": commit[:12],
        "observation": "screenshot",
        "settings": {"profile": args.profile, "mode": args.mode, "source_sha256": fingerprint()},
    }
    if cfg:
        cfg.runtime.metrics_path = ""
        cfg.reasoning.headers()
        cfg.decision.headers()
        card["models"] = [
            {"model": cfg.reasoning.model, "role": "main", "reasoning_effort": "none"},
            {"model": cfg.decision.wire_model, "role": "decision"},
        ]
        card["settings"].update(
            min_probability=cfg.runtime.min_probability,
            decision_timeout_s=cfg.runtime.decision_timeout_s,
            visual_decision_timeout_s=cfg.runtime.visual_decision_timeout_s,
            reasoning_timeout_s=cfg.runtime.reasoning_timeout_s,
            decision_images=cfg.decision.images,
            max_steps=cfg.runtime.max_steps,
            session_minutes=cfg.runtime.session_minutes,
        )
    identity = await asyncio.to_thread(agent_identity, card)
    if args.check:
        print("Realtime-Bench 1.5", len(all_ids), "public tasks", len(schedule), "planned")
        return
    out = RESULTS / args.name
    out.mkdir(parents=True, exist_ok=False, mode=0o700)
    meta = {
        "environment": host,
        "jobs": args.jobs,
        "live": args.live,
        "version": "env-1.5",
        "commit": commit,
        "card": card,
        "agent_id": identity,
        "schedule": schedule,
        "groups": catalog,
        "platform": platform.system() + " " + platform.machine(),
        "python": platform.python_version(),
        "started": now(),
        "suite": SUITE,
        "harness": HARNESS,
    }
    (out / "plan.json").write_text(json.dumps(meta, indent=2))
    path = out / "card.yaml"
    path.write_text(yaml.safe_dump(card))
    with (out / "runs.jsonl").open("x") as log:
        await collect(meta, path, cfg, log)
    meta["finished"] = now()
    (out / "plan.json").write_text(json.dumps(meta, indent=2))
    stats = report(out)
    (out / "summary.json").write_text(json.dumps(stats, indent=2))
    print("Scored", stats["scored"], "of", stats["planned"])
    if stats["unscored"] or stats["missing"] or "halt" in meta:
        raise SystemExit(1)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--task", required=True, help="public id, sample (first per category), or all")
    p.add_argument("--mode", choices=["streaming", "turn_based"], default="streaming")
    p.add_argument("--profile", choices=["native", "balanced"], default="balanced")
    p.add_argument("--rounds", type=int, choices=[1, 3], default=1)
    p.add_argument("--jobs", type=int, choices=range(1, 9), default=1, help="isolated workers per round")
    p.add_argument("--name", required=True, help="new local results folder")
    p.add_argument("--check", action="store_true")
    p.add_argument("--live", action="store_true", help="use billable configured models")
    try:
        asyncio.run(run(p.parse_args()))
    except Exception as exc:
        raise SystemExit(f"Preflight or reporting failed ({type(exc).__name__})") from None


if __name__ == "__main__":
    main()
