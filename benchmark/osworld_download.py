"""Authorize, fetch and verify each pinned HF dataset independently via upstream's release tools."""

import argparse
import os
import subprocess
import sys
import time
from dataclasses import dataclass

if __package__:
    from . import osworld_release as release
else:
    import osworld_release as release


@dataclass(frozen=True)
class Dataset:
    kind: str
    name: str
    revision: str
    sample: str
    options: tuple[str, ...]


TASKS = Dataset(
    "tasks",
    "xlangai/osworld_v2_tasks",
    "0a1aadad95aa79b00b3783e717d865089ab06e26",
    "task_054.py",
    ("--keep-stale",),
)
ASSETS = Dataset(
    "assets",
    "xlangai/osworld_v2_assets_gated",
    release.ASSETS_COMMIT,
    "shared/email_031.tar.gz",
    ("--target-dir", "cache/osworld_v2_assets_v2.1"),
)
ROOT = release.CACHE / "OSWorld-V2"


def metadata(dataset):
    from huggingface_hub import get_hf_file_metadata, hf_hub_url

    url = hf_hub_url(dataset.name, dataset.sample, repo_type="dataset", revision=dataset.revision)
    return get_hf_file_metadata(url, timeout=15).commit_hash


def access_error(dataset, status, exc):
    """Classify known gate responses without echoing request or account details."""
    message = (getattr(exc, "server_message", None) or "").lower()
    page = f"https://huggingface.co/datasets/{dataset.name}"
    if status == 403:
        if "not in the authorized list" in message:
            return f"HTTP 403. This account lacks dataset approval. Review access at {page}"
        if "awaiting a review" in message:
            return f"HTTP 403. Dataset access request awaiting review at {page}"
        if "enable access to public gated" in message:
            return f"HTTP 403. Check the active token's gated dataset read scope for {page}"
    return f"HTTP {status}. Check account consent and token read scope at {page}"


def check_access(dataset):
    """Use a bounded HEAD on a pinned file. Public directory listings do not prove access."""
    for attempt in range(3):
        try:
            if metadata(dataset) != dataset.revision:
                return "Unexpected pinned dataset revision"
            return None
        except OSError as exc:
            status = getattr(getattr(exc, "response", None), "status_code", None)
            if status in (401, 403):
                return access_error(dataset, status, exc)
            if status and status not in (408, 429, 500, 502, 503, 504):
                return f"Hub returned HTTP {status}"
            if attempt == 2:
                return f"Hub unavailable after retries ({type(exc).__name__})"
            time.sleep(2**attempt)


def verify(dataset):
    if dataset.kind == "tasks":
        return release.verify_tasks(ROOT, release.Suite("all", release.FULL_IDS, True))
    return release.verify_assets(ROOT / ASSETS.options[-1], release.CACHE / "gated-inventory.json")


def download(dataset):
    # Keep the token in the HF client. Never put it into argv or copy raw child
    # diagnostics, which can contain short-lived signed object URLs.
    cmd = [
        sys.executable,
        f"scripts/tools/download_osworld_v2_{dataset.kind}.py",
        "--benchmark-release",
        release.RELEASE,
        "--revision",
        dataset.revision,
        *dataset.options,
    ]
    env = {**os.environ, "HF_HUB_DISABLE_PROGRESS_BARS": "1", "HF_HUB_DISABLE_TELEMETRY": "1"}
    # Store the snapshot once. The pinned Xet client otherwise retains another
    # multi-gigabyte chunk cache outside the target directory.
    env.setdefault("HF_XET_CHUNK_CACHE_SIZE_BYTES", "0")
    for attempt in range(3):
        print(f"{dataset.kind} · pinned download attempt {attempt + 1}", flush=True)
        try:
            p = subprocess.run(cmd, cwd=ROOT, env=env, timeout=7200, capture_output=True)
        except subprocess.TimeoutExpired:
            return "Download timed out. Rerun to reuse cached files."
        if p.returncode == 0:
            return " ".join(verify(dataset)) or None
        if b"Unable to access the" in p.stderr:
            return "Access denied by the release downloader. Check account and read scope."
        if attempt < 2:
            time.sleep(2**attempt)
    return "Release downloader failed after retries. Check network and local storage."


def provision(access_only=False):
    failed = False
    for dataset in (TASKS, ASSETS):
        if not access_only and not verify(dataset):
            print(f"{dataset.kind} · local files already verified")
            continue
        problem = check_access(dataset)
        if not problem and not access_only:
            problem = download(dataset)
        if problem:
            print(f"{dataset.kind} · {problem}")
            failed = True
        else:
            print(f"{dataset.kind} · " + ("read access confirmed" if access_only else "files verified"))
    return int(failed)


def main():
    from huggingface_hub import constants, get_token
    from huggingface_hub.utils import logging as hub_logging

    hub_logging.set_verbosity_error()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check-access",
        action="store_true",
        help="Inspect active HF access without downloading datasets",
    )
    args = parser.parse_args()
    if constants.ENDPOINT.rstrip("/") != "https://huggingface.co":
        parser.error("Use the official Hugging Face endpoint for these gated datasets")
    if not args.check_access:
        release.check_release(ROOT, "all")
    active = bool(get_token())
    print("Hugging Face client credential available" if active else "No active Hugging Face login")
    if active and constants.HF_HUB_DISABLE_IMPLICIT_TOKEN:
        print("HF_HUB_DISABLE_IMPLICIT_TOKEN prevents upstream from using the active login")
    result = provision(args.check_access)
    if result and not active:
        print(
            "Use the approved account with var/osworld/OSWorld-V2/.venv/bin/hf auth login, then retry make osworld-setup."
        )
    return result


if __name__ == "__main__":
    raise SystemExit(main())
