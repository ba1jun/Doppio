"""Release integrity and task selection. Requires only the Python standard library."""

import ast
import hashlib
import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / "var/osworld"
RELEASE = "osworld-v2.1"
COMMIT = "3d778a3c9a34a079316f70df023b166700445792"
ASSETS_COMMIT = "384b3834faba5700a7b589e6cc181490c9808949"
ASSETS_DIGEST = "bee9159116c69d0feb3c6b8088dc5f81dda7fd2c70227af332b0708f81de7ff5"
TASKS_DIGEST = "c54d428329be5ca72742a6becd49ee83cf739df5dea429bba182e1f3f21badfb"
FULL_IDS = tuple(f"{n:03d}" for n in range(1, 109))
# SHA-256 of the comma-separated, sorted IDs in the release offline list.
OFFLINE_DIGEST = "f448090c836ad632fa080782b27bffb0e13046e3d093e84c553c27a5e4f19bc7"


def is_offline_split(ids):
    return hashlib.sha256(",".join(sorted(ids)).encode()).hexdigest() == OFFLINE_DIGEST


@dataclass(frozen=True)
class Suite:
    requested: str
    ids: tuple[str, ...]
    internet: bool


def select_suite(full, offline, requested):
    ids = tuple(full["tasks"])
    offline_ids = tuple(offline["tasks"])
    if (
        ids != FULL_IDS
        or not set(offline_ids).issubset(ids)
        or len(set(offline_ids)) != 82
        or len(offline_ids) != 82
    ):
        raise ValueError("Unexpected OSWorld 2.1 task lists")
    if requested == "offline":
        return Suite(requested, offline_ids, False)
    if requested == "all":
        return Suite(requested, ids, True)
    if requested not in ids:
        raise ValueError("Choose an exact three-digit task ID from 001–108, offline, or all")
    return Suite(requested, (requested,), requested not in offline_ids)


def inventory(path):
    """Pin public file metadata independently of the HTTP and Git transport."""
    data = json.loads(path.read_bytes())
    rows = sorted(
        (item["rfilename"], item["size"], item.get("lfs", {}).get("sha256", item["blobId"]))
        for item in data["siblings"]
    )
    canonical = json.dumps(rows, separators=(",", ":")).encode()
    if data["sha"] != ASSETS_COMMIT or hashlib.sha256(canonical).hexdigest() != ASSETS_DIGEST:
        raise ValueError("Incorrect gated asset inventory")
    return rows


def matches(path, size, digest):
    """The inventory records SHA-256 for LFS and Git blob SHA-1 for ordinary files."""
    if not path.is_file() or path.is_symlink() or path.stat().st_size != size:
        return False
    with path.open("rb") as stream:
        if len(digest) == 40:
            result = hashlib.sha1(f"blob {size}\0".encode())
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                result.update(chunk)
            return result.hexdigest() == digest
        return hashlib.file_digest(stream, "sha256").hexdigest() == digest


def verify_assets(root: Path, metadata: Path):
    if not metadata.is_file():
        return ["Missing pinned asset metadata. Run scripts/osworld-setup.sh --sources-only."]
    rows = inventory(metadata)
    failed = [name for name, size, digest in rows if not matches(root / name, size, digest)]
    if failed:
        return [
            f"{len(failed)}/{len(rows)} gated assets missing or mismatched. Check OSWORLD_FILE_BASE_URL."
        ]
    return []


def verify_tasks(root, suite):
    path = root / "benchmark_releases" / f"{RELEASE}.task_hashes.json"
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != TASKS_DIGEST:
        return ["Task hash manifest differs from pinned OSWorld 2.1 code"]
    files = json.loads(raw)["files"]
    failed = []
    for task in suite.ids:
        name = f"task_{task}.py"
        expected = files[name]
        if not matches(
            root / "evaluation_examples/task_class" / name, expected["size"], expected["sha256"]
        ):
            failed.append(task)
    if failed:
        return [
            f"{len(failed)}/{len(suite.ids)} selected task definitions missing or mismatched. Check gated access."
        ]
    return []


def service_tasks(root, suite):
    """Find mandatory controller imports without executing gated task code."""
    required = {"website": set(), "gitlab": set()}
    for task in suite.ids:
        file = root / "evaluation_examples/task_class" / f"task_{task}.py"
        modules = set()
        try:
            body = ast.parse(file.read_bytes()).body
        except SyntaxError:
            raise ValueError(
                f"Cannot parse task {task}. Use the release's Python 3.12 interpreter."
            ) from None
        for node in body:
            if isinstance(node, ast.Import):
                modules.update(item.name for item in node.names)
            elif isinstance(node, ast.ImportFrom):
                modules.update(f"{node.module}.{item.name}" for item in node.names)
        for service in required:
            prefix = f"desktop_env.controllers.{service}"
            if any(name == prefix or name.startswith(prefix + ".") for name in modules):
                required[service].add(task)
    return required


def service_counts(root, suite):
    return {key: len(ids) for key, ids in service_tasks(root, suite).items()}


def volume_sizes(root, suite):
    """Read literal class-level storage requirements after task hash verification."""
    sizes = []
    for task in suite.ids:
        file = root / "evaluation_examples/task_class" / f"task_{task}.py"
        for node in ast.parse(file.read_bytes()).body:
            if not isinstance(node, ast.ClassDef):
                continue
            for field in node.body:
                if isinstance(field, ast.AnnAssign):
                    target = field.target
                elif isinstance(field, ast.Assign):
                    target = field.targets[0]
                else:
                    continue
                if isinstance(target, ast.Name) and target.id == "volume_size":
                    if isinstance(field.value, ast.Constant) and type(field.value.value) is int:
                        sizes.append(field.value.value)
    return sizes


def isolated_candidates(root, offline):
    """A local diagnostic subset of the offline split, never an official split."""
    if offline.requested != "offline" or offline.internet:
        raise ValueError("Isolated candidates require the pinned offline split")
    errors = verify_tasks(root, offline)
    if errors:
        raise ValueError(errors[0])
    hosted = set().union(*service_tasks(root, offline).values())
    ids = tuple(task for task in offline.ids if task not in hosted)
    if not ids:
        raise ValueError("No isolated offline candidates available")
    return Suite("isolated", ids, False)


def check_release(root: Path, requested: str):
    if not (root / "lib_run_single.py").is_file():
        raise ValueError("Run scripts/osworld-setup.sh or set OSWORLD_ROOT to the release checkout")
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True)
    if head.returncode or head.stdout.strip() != COMMIT:
        raise ValueError("Unexpected OSWorld code revision. Check the osworld-v2.1 tag.")
    # The release's public guide requires private local settings in this tracked JSON file.
    exclude = ":(exclude)evaluation_examples/settings/proxy/dataimpulse.json"
    if subprocess.run(["git", "diff", "--quiet", "HEAD", "--", ".", exclude], cwd=root).returncode:
        raise ValueError("OSWorld tracked files have modifications")
    index = root / "evaluation_examples"
    suite = select_suite(
        json.loads((index / "test_v2.json").read_bytes()),
        json.loads((index / "test_v2_offline_no_internet.json").read_bytes()),
        "offline" if requested == "isolated" else requested,
    )
    if suite.requested == "offline" and not is_offline_split(suite.ids):
        raise ValueError("Unexpected OSWorld 2.1 offline split")
    return isolated_candidates(root, suite) if requested == "isolated" else suite


def check_docker():
    try:
        result = subprocess.run(
            ["docker", "version", "--format", "{{.Server.Os}}/{{.Server.Arch}} {{.Server.Version}}"],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ["Cannot reach the local Docker Engine"]
    if result.returncode or not result.stdout.startswith("linux/"):
        return ["Start a Docker Engine running Linux containers"]
    print("Docker Engine ready", result.stdout.strip())
    return []


def check_environment(root: Path, assets: Path, suite: Suite, *, isolate_guest=False, native_qemu=False):
    errors = []
    if os.environ.get("OSWORLD_BENCHMARK_RELEASE", RELEASE) != RELEASE:
        errors.append(f"Set OSWORLD_BENCHMARK_RELEASE={RELEASE}")
    tasks = verify_tasks(root, suite)
    errors.extend(tasks)
    errors.extend(verify_assets(assets, CACHE / "gated-inventory.json"))
    if not tasks:
        counts = service_counts(root, suite)
        if counts["website"] and not os.environ.get("WEBSITE_HOST_SUFFIX"):
            errors.append(
                f"Set WEBSITE_HOST_SUFFIX for the matching isolated website deployment "
                f"(website controller required by {counts['website']}/{len(suite.ids)} selected tasks)"
            )
        if counts["gitlab"] and not all(os.getenv(k) for k in ("GITLAB_URL", "GITLAB_PRIVATE_TOKEN")):
            errors.append(
                f"Configure GITLAB_URL and GITLAB_PRIVATE_TOKEN for an isolated test instance "
                f"(GitLab controller required by {counts['gitlab']}/{len(suite.ids)} selected tasks)"
            )
        if (isolate_guest or native_qemu) and (suite.internet or any(counts.values())):
            errors.append("Restricted guest networking requires offline tasks without hosted services")
    if native_qemu:
        return errors
    if not Path("/dev/kvm").exists():
        print(
            "KVM unavailable. Upstream Docker requests software emulation. Verify x86 guest compatibility."
        )
    return errors + check_docker()
