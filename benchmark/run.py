"""Run in the pinned OSWorld-V2 environment. Doppio has a separate interpreter."""

import argparse
import base64
import hashlib
import io
import json
import math
import os
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from collections import Counter
from contextlib import ExitStack, contextmanager
from pathlib import Path

if __package__:
    from . import osworld_guest, osworld_qemu, osworld_runtime
    from . import osworld_release as release
    from .osworld_docker import loopback_ports
else:
    import osworld_guest
    import osworld_qemu
    import osworld_release as release
    import osworld_runtime
    from osworld_docker import loopback_ports

ROOT = release.ROOT
RELEASE = release.RELEASE
PYTHON = Path(os.getenv("DOPPIO_PYTHON", ROOT / ".venv/bin/python")).absolute()


class GuestDisplayUnavailable(RuntimeError):
    pass


class GuestInputUnconfirmed(RuntimeError):
    pass


class GuestStorageLow(RuntimeError):
    pass


class GuestSetupLimit(RuntimeError):
    pass


def check_setup_boots(completed, limit):
    if limit is not None and completed >= limit:
        raise GuestSetupLimit("Stopped before another clean setup boot")


def check_space(output):
    if any(shutil.disk_usage(p).free < osworld_guest.RESERVE for p in (output, "/tmp")):
        raise GuestStorageLow("Stopped to protect the guest free-space reserve")


def setup_failure(error):
    """Classify the failed controller boundary without serializing arguments or output."""
    operations = {
        "_download_setup": "asset",
        "_upload_file_setup": "upload",
        "_launch_setup": "launch",
        "_execute_setup": "command",
        "_execute_with_verification_setup": "verification",
        "_chrome_open_tabs_setup": "tabs",
        "_chrome_open_tabs_with_state_setup": "tabs",
        "_activate_window_setup": "window",
    }
    stage = "task"
    for _ in range(5):
        trace = error.__traceback__
        while trace:
            code = trace.tb_frame.f_code
            if Path(code.co_filename).name == "setup.py":
                stage = operations.get(code.co_name, stage)
            trace = trace.tb_next
        if error.__cause__ is None:
            break
        error = error.__cause__
    return {"operation": stage, "error": type(error).__name__}


@contextmanager
def single_dispatch(controller):
    """Disable transport retries only for generated input in DesktopEnv.step."""
    execute = controller.execute_python_command
    receipts = []

    def once(command):
        if receipts:
            raise GuestInputUnconfirmed("Multiple dispatches for one guest step")
        receipts.append(None)
        retries = controller.retry_times
        try:
            controller.retry_times = 1
            result = execute(command)
        finally:
            controller.retry_times = retries
        if (
            not isinstance(result, dict)
            or result.get("status") != "success"
            or type(result.get("returncode")) is not int
            or result["returncode"] != 0
        ):
            raise GuestInputUnconfirmed("No successful guest dispatch receipt")
        receipts[0] = hashlib.sha256(command.encode()).digest()
        return result

    controller.execute_python_command = once
    try:
        yield receipts
    finally:
        controller.execute_python_command = execute


def blank_display(png):
    """Reject nearly uniform startup frames, including sparse cursor remnants."""
    from PIL import Image

    with Image.open(io.BytesIO(png)) as image:
        if image.format != "PNG" or image.width * image.height > 16_777_216:
            raise GuestDisplayUnavailable("Unexpected guest image")
        dominant = max(image.convert("L").histogram())
        return dominant * 1000 >= image.width * image.height * 999


def preview(png):
    """Transient, low-resolution change detector. Never send a preview to the policy."""
    from PIL import Image

    if not png or len(png) > osworld_qemu.MAX_PNG:
        raise GuestDisplayUnavailable("Missing or oversized guest observation")
    with Image.open(io.BytesIO(png)) as image:
        if image.format != "PNG" or image.width * image.height > 16_777_216:
            raise GuestDisplayUnavailable("Unexpected guest observation")
        return image.convert("L").resize((240, 135))


def unchanged(before, after):
    from PIL import ImageChops

    # Cursor movement, a focused icon or a blinking caret can change a small
    # area while a newly launched window is still absent.
    levels = ImageChops.difference(before, after).histogram()
    return sum(levels[17:]) * 200 <= sum(levels)


def observe_input(before, frame, screenshot, durations):
    """Request at most one fresher observation. Never repeat guest input."""
    current = preview(frame)
    if before is not None and unchanged(before, current):
        start = time.monotonic()
        try:
            frame = screenshot()
            # A failed read cannot authorize reusing the earlier frame.
            current = preview(frame)
        finally:
            durations.append(round((time.monotonic() - start) * 1000, 2))
    return frame, current


def wait_for_desktop(screenshot, timeout=300):
    """Wait for the desktop before the official runner sets up a task."""
    start = time.monotonic()
    while True:
        frame = screenshot()
        if frame and not blank_display(frame):
            return round(time.monotonic() - start, 3)
        if time.monotonic() - start >= timeout:
            raise GuestDisplayUnavailable("Guest desktop did not paint before the startup deadline")
        time.sleep(5)


def bypass_loopback_proxy():
    """Keep local control traffic away from any HTTP proxy in the runner environment."""
    previous = os.environ.get("no_proxy") or os.environ.get("NO_PROXY", "")
    entries = [item.strip() for item in previous.split(",") if item.strip()]
    for host in ("127.0.0.1", "localhost"):
        if host not in entries:
            entries.append(host)
    os.environ["no_proxy"] = os.environ["NO_PROXY"] = ",".join(entries)


def policy_source(root):
    """Read only the worker and Doppio Python modules, never runtime data or configuration."""
    files = [root / "benchmark" / name for name in ("__init__.py", "agent.py")]
    files.extend(sorted((root / "doppio").rglob("*.py")))
    sources = {}
    for file in files:
        if file.resolve() != file.absolute() or not file.is_file():
            raise ValueError("Expected ordinary policy source files")
        sources[file.relative_to(root)] = file.read_bytes()
    return sources


@contextmanager
def frozen_policy(root):
    """Use the same Python source on every fresh worker invocation in this run."""
    sources = policy_source(root)
    digest = hashlib.sha256()
    with tempfile.TemporaryDirectory(prefix="doppio-policy-") as tmp:
        private = Path(tmp).resolve()
        for name, content in sources.items():
            dest = private / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open("xb") as stream:
                stream.write(content)
            digest.update(name.as_posix().encode() + b"\0")
            digest.update(hashlib.sha256(content).digest())
        if policy_source(private) != sources or policy_source(root) != sources:
            raise ValueError("Worker source changed during snapshot")
        yield private, digest.hexdigest()


class LiveAgent:
    def __init__(self, profile="balanced", *, worker_root=ROOT, effort="default", disconnected=False):
        env = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("OSWORLD_", "GITLAB_", "HF_"))
            and key
            not in {"WEBSITE_HOST_SUFFIX", "DOPPIO_MODEL_PROXY_PORT", "PYTHONPATH", "PYTHONSAFEPATH"}
        }
        # Resolve against the original workspace even when cwd is a private snapshot.
        for key, default in (("DOPPIO_CONFIG", "config/credentials.yaml"), ("DOPPIO_ENV", ".env")):
            env[key] = str(ROOT / Path(env.get(key, default)).expanduser())
        command = [str(PYTHON), "-B", "-m", "benchmark.agent", "--profile", profile, "--effort", effort]
        if disconnected:
            command.append("--disconnected")
        self.worker = subprocess.Popen(
            command,
            cwd=worker_root,
            # The policy only needs its own configuration. Keep evaluator
            # configuration and data access credentials out of the child.
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        try:
            self.models = self.receive(30)
        except BaseException:
            self.close()
            raise
        self.stats = []
        self.error = None
        self.abstentions = 0
        self.started = None
        self.expected = None
        self.awaiting_answer = False
        self.observe_answer = None
        self.task_current_date = None

    def receive(self, timeout=260):
        if not select.select([self.worker.stdout], [], [], timeout)[0]:
            raise TimeoutError("Agent worker did not respond")
        line = self.worker.stdout.readline()
        if not line:
            raise RuntimeError("Doppio agent exited. Check the live model configuration.")
        return json.loads(line)

    def reset(self, *args):
        self.expected = None
        self.awaiting_answer = False
        self.worker.stdin.write('{"reset":true}\n')

    def predict(self, instruction, obs):
        if self.started is None:
            self.started = time.monotonic()
        refresh_ms = None
        if self.awaiting_answer:
            # The pinned simulator supplies an answer on the old observation.
            # Capture the live surface before the new turn, even if unchanged.
            if self.observe_answer is None or not obs.get("user_response"):
                raise GuestDisplayUnavailable("No observation for simulator answer")
            start = time.monotonic()
            frame = self.observe_answer()
            refresh_ms = round((time.monotonic() - start) * 1000, 2)
        else:
            frame = obs["screenshot"]
        if not frame:
            raise GuestDisplayUnavailable("Guest screenshot missing")
        if not self.stats and frame.startswith(b"\x89PNG") and blank_display(frame):
            raise GuestDisplayUnavailable("Initial task frame was blank")
        start = time.perf_counter()
        # The simulator reuses this observation when answering a question.
        # A successful dispatch is acknowledged only on the first exchange.
        if self.expected != obs.pop("guest_receipt", None):
            raise GuestInputUnconfirmed("Missing or mismatched guest input receipt")
        confirmed = self.expected is not None
        self.expected = None
        self.worker.stdin.write(
            json.dumps(
                {
                    "instruction": instruction,
                    "screen": base64.b64encode(frame).decode(),
                    "answer": obs.get("user_response"),
                    "task_current_date": self.task_current_date,
                    **({"confirmed": True} if confirmed else {}),
                    **({"refreshed": True} if self.awaiting_answer else {}),
                }
            )
            + "\n"
        )
        result = self.receive()
        actions = result["actions"]
        self.awaiting_answer = not actions
        if len(actions) > 1:
            raise GuestInputUnconfirmed("Unexpected action batch")
        if actions and actions[0].startswith("import pyautogui; "):
            self.expected = hashlib.sha256(actions[0].encode()).digest()
        result["timing"]["ipc_total_ms"] = round((time.perf_counter() - start) * 1000, 2)
        if refresh_ms is not None:
            result["timing"]["answer_refresh_ms"] = refresh_ms
        self.stats.append(result["timing"])
        if "error" in result:
            if self.error in (None, "Uncertain"):
                self.error = result["error"]
            if result["error"] == "Uncertain":
                self.abstentions += 1
        return result["response"], result["actions"]

    def close(self):
        try:
            try:
                self.worker.stdin.close()
            except BrokenPipeError:
                pass
            self.worker.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.worker.kill()
            self.worker.wait()
        finally:
            self.worker.stdout.close()


def preflight(root, assets, suite, profile, *, isolate_guest=False, native_qemu=False, effort="default"):
    errors = release.check_environment(
        root, assets, suite, isolate_guest=isolate_guest, native_qemu=native_qemu
    )
    if native_qemu and not errors:
        sizes = release.volume_sizes(root, suite)
        osworld_qemu.validate_runtime(sizes)
        if sizes:
            print(f"Explicit guest volumes (GiB): {dict(sorted(Counter(sizes).items()))}")
    if not PYTHON.is_file():
        errors.append("Run make setup or set DOPPIO_PYTHON")
    else:
        try:
            agent = LiveAgent(profile, effort=effort, disconnected=isolate_guest or native_qemu)
            print("Policy ready:", json.dumps(agent.models))
            agent.close()
        except (OSError, RuntimeError, ValueError):
            errors.append("Check the Doppio worker, model configuration and credentials")
    if not (root / ".venv/bin/python").is_file():
        errors.append("Create the isolated runner environment with scripts/osworld-setup.sh")
    return errors


def run_task(task_id, suite, args, env_factory, load_task, run_example):
    domain = "tasks"
    dest = args.out / domain / task_id
    dest.mkdir(parents=True)
    record = {
        "release": RELEASE,
        "revision": release.COMMIT,
        "suite": suite.requested,
        "suite_size": len(suite.ids),
        "provider": args.provider_name,
        "profile": args.profile,
        "domain": domain,
        "task_id": task_id,
        "score": None,
        "max_steps": args.max_steps,
        "pause_s": args.sleep_after_execution,
        "proxy": args.proxy,
        "recording": args.record,
        "isolated_guest": getattr(args, "isolate_guest", False),
        "status": "error",
    }
    env = agent = None
    if getattr(args, "run_id", None):
        record.update(run_id=args.run_id)
    if getattr(args, "worker_sha256", None):
        record.update(worker_sha256=args.worker_sha256)
    if getattr(args, "native_qemu", False):
        record.update(guest_cpu=osworld_qemu.CPU, guest_vga="virtio")
    if getattr(args, "setup_boots", None) is not None:
        record.update(setup_boots=args.setup_boots)
    if getattr(args, "refresh_unchanged", False):
        record.update(refresh_unchanged=True)
    stage = "load"
    start = time.monotonic()
    try:
        # Load only the exact file previously verified against the release manifest.
        file = Path("evaluation_examples/task_class") / f"task_{task_id}.py"
        example = load_task(str(file))
        if str(example.get("id")) != task_id:
            raise ValueError("Task ID mismatch")
        if str(example.get("platform", "Ubuntu")).lower().startswith("win"):
            raise ValueError("Docker runner supports only the pinned Ubuntu guest")
        if type(example.get("volume_size")) is int:
            record["volume_gib"] = example.get("volume_size")
        stage = "worker"
        agent = LiveAgent(
            args.profile,
            worker_root=getattr(args, "worker_root", ROOT),
            effort=getattr(args, "effort", "default"),
            disconnected=record["isolated_guest"],
        )
        record.update(agent.models)
        stage = "boot"
        if getattr(args, "native_qemu", False):
            check_space(dest)
        env = env_factory(
            provider_name=args.provider_name,
            action_space=args.action_space,
            headless=True,
            cache_dir=str(args.out / "cache"),
            require_a11y_tree=False,
            screen_size=(1920, 1080),
            enable_proxy=args.proxy,
            client_password=os.getenv("OSWORLD_CLIENT_PASSWORD", ""),
            force_disable_vnc=True,
            force_disable_recording=not args.record,
            volume_size=example.get("volume_size"),
        )
        agent.observe_answer = env.observe_answer
        scores = []
        stage = "run"
        run_example(
            agent, env, example, args.max_steps, example.get("instruction", ""), args, str(dest), scores
        )
        stage = "score"
        score = float(scores[-1])
        if not math.isfinite(score) or not 0 <= score <= 1:
            raise ValueError("Invalid evaluator score")
        # A confidence abstention is a deliberate guest FAIL with an evaluator return.
        record.update(
            score=score, status="scored" if agent.error in (None, "Uncertain") else "agent_error"
        )
    except (KeyboardInterrupt, SystemExit):
        record["error_stage"] = "cancelled"
        raise
    except Exception as exc:
        record["error"] = type(exc).__name__
        if exc.__cause__ is not None:
            record["cause"] = type(exc.__cause__).__name__
        record["error_stage"] = getattr(env, "stage", stage) if stage == "run" else stage
        if isinstance(exc, GuestDisplayUnavailable):
            record["error_stage"] = "display"
        if isinstance(exc, GuestStorageLow):
            record["error_stage"] = "storage"
        if isinstance(exc, GuestSetupLimit):
            record["error_stage"] = "setup"
        print(f"{task_id} failed ({type(exc).__name__})", file=sys.stderr)
    finally:
        record["wall_s"] = round(time.monotonic() - start, 3)
        if agent:
            record.update(
                steps=len(agent.stats),
                timings=agent.stats,
                agent_error=agent.error,
                abstentions=agent.abstentions,
            )
        if env:
            record.update(guest_steps_ms=env.dispatch)
            first = getattr(agent, "started", None)
            last = getattr(env, "step_ended", None)
            if isinstance(first, float) and isinstance(last, float) and last >= first:
                record["interaction_s"] = round(last - first, 3)
            if isinstance(getattr(env, "guest_steps", None), Counter):
                record.update(guest_steps=dict(env.guest_steps))
            if isinstance(getattr(env, "setup_attempts", None), list):
                record.update(setup_attempts=env.setup_attempts)
            if isinstance(getattr(env, "display_wait_s", None), list):
                record.update(display_wait_s=env.display_wait_s)
            if getattr(args, "refresh_unchanged", False):
                record.update(refresh_ms=env.refresh_ms)
        for resource in (env, agent):
            if resource is not None:
                try:
                    resource.close()
                except Exception as exc:
                    record.update(cleanup_error=type(exc).__name__, status="cleanup_error")
        with (args.out / "runs.jsonl").open("a") as stream:
            stream.write(json.dumps(record, allow_nan=False) + "\n")
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--task", help="three-digit ID, isolated for local candidates, offline, or all")
    parser.add_argument("--max-steps", type=int, default=500)
    parser.add_argument("--sleep-after-execution", type=float, default=0.25)
    parser.add_argument("--profile", choices=("native", "balanced"), default="balanced")
    parser.add_argument("--effort", choices=("default", "none", "low", "medium"), default="default")
    parser.add_argument(
        "--refresh-unchanged",
        action="store_true",
        help="Read at most one newer screenshot after native guest input with little visible change",
    )
    parser.add_argument(
        "--setup-boots",
        type=int,
        help="Cap clean boot attempts per task on the native isolated selection",
    )
    parser.add_argument("--record", action="store_true", help="Allow upstream guest recordings")
    parser.add_argument(
        "--isolate-guest", action="store_true", help="Block outbound networking in offline guests"
    )
    parser.add_argument(
        "--native-qemu", action="store_true", help="Use isolated host-native QEMU for offline pilots"
    )
    parser.add_argument("--no-proxy", action="store_false", dest="proxy", help="Disable task proxies")
    parser.add_argument("--out", type=Path, default=ROOT / "results" / time.strftime("%Y%m%d-%H%M%S"))
    args = parser.parse_args()
    if args.native_qemu or args.task == "isolated":
        args.isolate_guest = True
    if args.refresh_unchanged and not args.native_qemu:
        parser.error("--refresh-unchanged requires --native-qemu")
    if args.setup_boots is not None and (
        args.task != "isolated" or not args.native_qemu or not 1 <= args.setup_boots <= 5
    ):
        parser.error("--setup-boots requires --task isolated --native-qemu and a limit of 1 to 5")
    if not args.task and not args.check:
        parser.error("Specify --task 001, --task isolated, --task offline, or --task all")
    if (
        args.max_steps < 1
        or not math.isfinite(args.sleep_after_execution)
        or args.sleep_after_execution < 0
    ):
        parser.error("Expected a positive step budget and a finite nonnegative pause")
    root = Path(os.getenv("OSWORLD_ROOT", release.CACHE / "OSWorld-V2")).expanduser().resolve()
    assets = (
        Path(os.getenv("OSWORLD_FILE_BASE_URL", root / "cache/osworld_v2_assets_v2.1"))
        .expanduser()
        .resolve()
    )
    try:
        suite = release.check_release(root, args.task or "all")
        print(f"Verified {RELEASE} {release.COMMIT} · {len(suite.ids)} tasks selected")
        errors = preflight(
            root,
            assets,
            suite,
            args.profile,
            isolate_guest=args.isolate_guest,
            native_qemu=args.native_qemu,
            effort=args.effort,
        )
    except (OSError, KeyError, ValueError) as exc:
        parser.error(str(exc))
    if errors:
        print("\n".join("- " + err for err in errors), file=sys.stderr)
        return 2
    if args.check:
        print("Local preflight passed. No VM or inference requested.")
        return 0

    try:
        osworld_guest.sync(root, workers=4)
        if not args.native_qemu:
            osworld_runtime.provision()
    except (ValueError, RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
        parser.error(f"Guest unavailable. {exc}")

    os.environ["OSWORLD_BENCHMARK_RELEASE"] = RELEASE
    os.environ["OSWORLD_FILE_BASE_URL"] = str(assets)
    bypass_loopback_proxy()
    args.out = args.out.resolve()
    args.out.mkdir(parents=True, exist_ok=False, mode=0o700)
    os.chdir(root)
    sys.path.insert(0, str(root))
    from desktop_env.desktop_env import DesktopEnv
    from lib_run_single import run_single_example
    from task_loader import load_task_from_file

    class TimedDesktop(DesktopEnv):
        def __init__(self, **kwargs):
            self.dispatch = []
            self.guest_steps = Counter()
            self.setup_attempts = []
            self.display_wait_s = []
            self.refresh_ms = []
            self.last_preview = None
            self.connections = ExitStack()
            if args.native_qemu:
                kwargs["provider_name"] = "docker"
                with osworld_qemu.provider_for_guest(root):
                    super().__init__(**kwargs)
            else:
                super().__init__(**kwargs)

        def _start_emulator(self):
            check_setup_boots(len(self.display_wait_s), args.setup_boots)
            self.stage = "boot"
            disk = root / "docker_vm_data" / osworld_guest.NAME if args.isolate_guest else None
            self.connections.close()
            try:
                if not args.native_qemu:
                    self.connections.enter_context(loopback_ports(self.provider, isolated_disk=disk))
                super()._start_emulator()
                if args.native_qemu:
                    self.controller.get_screenshot = self.provider.screenshot
                if args.isolate_guest:
                    self.stage = "display"
                    self.display_wait_s.append(wait_for_desktop(self.controller.get_screenshot))
            except BaseException:
                if self.stage == "display" or args.native_qemu:
                    self.close()
                else:
                    self.connections.close()
                raise
            self.stage = "setup"

        def close(self):
            try:
                super().close()
            finally:
                self.connections.close()

        def reset(self, *args, **kwargs):
            self.stage = "setup"
            self.last_preview = None
            observation = super().reset(*args, **kwargs)
            self.stage = "policy"
            return observation

        def _setup_task(self, *args, **kwargs):
            started = time.monotonic()
            details = {}
            try:
                result = super()._setup_task(*args, **kwargs)
                details["success"] = bool(result[0])
                return result
            except Exception as exc:
                details.update(success=False, **setup_failure(exc))
                raise
            finally:
                details["seconds"] = round(time.monotonic() - started, 3)
                self.setup_attempts.append(details)

        def _get_obs(self):
            result = super()._get_obs()
            if args.refresh_unchanged and self.stage == "policy":
                self.last_preview = preview(result["screenshot"])
            return result

        def observe_answer(self):
            frame = self.controller.get_screenshot()
            if args.refresh_unchanged:
                self.last_preview = preview(frame)
            return frame

        def step(self, action, pause=2):
            self.stage = "step"
            if args.native_qemu:
                check_space(args.out)
            if action in ("DONE", "FAIL", "WAIT"):
                kind = action.lower()
            elif action.startswith("import pyautogui; "):
                kind = "input"
            else:
                raise ValueError("Unexpected guest step")
            self.guest_steps[kind] += 1
            started = time.monotonic()
            try:
                with single_dispatch(self.controller) as receipts:
                    result = super().step(action, pause)
                if kind == "input":
                    if receipts != [hashlib.sha256(action.encode()).digest()]:
                        raise GuestInputUnconfirmed("No matching transport receipt")
                    result[0]["guest_receipt"] = receipts[0]
                if not result[0].get("screenshot"):
                    raise GuestDisplayUnavailable("Post-step screenshot missing")
                if args.refresh_unchanged and not result[2]:
                    obs = result[0]
                    if kind == "input":
                        obs["screenshot"], self.last_preview = observe_input(
                            self.last_preview,
                            obs["screenshot"],
                            self.controller.get_screenshot,
                            self.refresh_ms,
                        )
                    else:
                        self.last_preview = preview(obs["screenshot"])
                self.stage = "policy"
                return result
            finally:
                self.step_ended = time.monotonic()
                self.dispatch.append(round((self.step_ended - started) * 1000, 2))

        def evaluate(self):
            self.stage = "evaluate"
            return super().evaluate()

    args.provider_name = "qemu-native" if args.native_qemu else "docker"
    args.action_space = "pyautogui"
    args.observation_type = "screenshot"
    args.model = "doppio"
    args.result_dir = str(args.out)
    args.checkpoint_eval_mode = "off"
    args.eval_version = "v2"
    args.run_id = uuid.uuid4().hex
    print(f"Writing results to {args.out}")
    failed = False
    with frozen_policy(ROOT) as (args.worker_root, args.worker_sha256):
        for task_id in suite.ids:
            record = run_task(
                task_id, suite, args, TimedDesktop, load_task_from_file, run_single_example
            )
            failed |= record["status"] != "scored"
            if "cleanup_error" in record:
                print(
                    "Guest or worker cleanup failed. Inspect the local runner before resuming.",
                    file=sys.stderr,
                )
                break
            if args.isolate_guest and record.get("error_stage") in {
                "worker",
                "boot",
                "display",
                "storage",
            }:
                print("Stopped after an isolated guest or resource failure.", file=sys.stderr)
                break
    return int(failed)


if __name__ == "__main__":

    def terminate(signum, frame):
        # Let the same finally blocks as a keyboard interrupt release the VM.
        signal.signal(signum, signal.SIG_IGN)
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, terminate)
    sys.exit(main())
