"""Install only pinned, hash-verified detector files. Never load model code at install time."""

import hashlib
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
ASSETS = HERE.parent / "var/turns"


def matches(path, digest):
    if not path.is_file():
        return False
    if len(digest) == 40:
        data = path.read_bytes()
        return hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest() == digest
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest() == digest


def install(item):
    name, record = item
    path = ASSETS / name
    if matches(path, record["hash"]):
        return
    path.parent.mkdir(exist_ok=True, parents=True)
    partial = path.with_suffix(path.suffix + ".download")
    subprocess.run(
        [
            "curl",
            "--fail",
            "--silent",
            "--show-error",
            "--location",
            "--proto",
            "=https",
            "--retry",
            "3",
            "--connect-timeout",
            "20",
            "--max-time",
            "1800",
            "--output",
            str(partial),
            record["url"],
        ],
        check=True,
    )
    if not matches(partial, record["hash"]):
        raise ValueError(f"Unverified asset: {name}")
    partial.replace(path)


if __name__ == "__main__":
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(install, json.loads((HERE / "manifest.json").read_text()).items()))
    print("Silero and VoxTurn assets verified. See var/turns/vox/LICENSE and NOTICE for usage terms.")
