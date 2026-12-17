"""Resume the public, pinned Ubuntu Docker guest without retaining a second 15 GB copy."""

import argparse
import hashlib
import os
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from threading import Event, local

if __package__:
    from .osworld_release import CACHE
else:
    from osworld_release import CACHE

NAME = "osworld-v2-ubuntu-x86.qcow2"
REVISION = "6e16459a2feb5a8f1ed65babcfe7a2a6205d049d"
URL = f"https://huggingface.co/datasets/xlangai/v2-image/resolve/{REVISION}/{NAME}.zip"
DIGEST = "14b08aa7ba6c023ecb91d46de8df5de32af4d1d6bd75ea925519caf9677fc8b3"
# SHA-256 of the sole member in the verified archive, for pre-existing upstream installs.
DISK_DIGEST = "28b617987f3edf14edd835069cdde6a6e4708be8e4ae4eb957200d5da335186a"
# The release ZIP64 has one STORED member. Keep ZIP framing separate so the whole
# published digest can be verified without allocating a second copy of the disk.
ZIP_BYTES = 14_891_811_084
HEADER = 77
DISK_BYTES = 14_891_810_816
BLOCK = 1 << 20
PART = 128 * BLOCK
RESERVE = 18 * (1 << 30)
CONNECTIONS = local()
ATTEMPTS = 16


def segments():
    for offset in range(0, DISK_BYTES, PART):
        yield offset, min(PART, DISK_BYTES - offset)


def transfer(url, start, size, write, cancel):
    import requests

    if not hasattr(CONNECTIONS, "session"):
        CONNECTIONS.session = requests.Session()
    stop = start + size - 1
    received = 0
    for retry in range(ATTEMPTS):
        if cancel.is_set():
            raise InterruptedError("Cancelled download")
        begin = start + received
        try:
            with CONNECTIONS.session.get(
                url,
                headers={"Range": f"bytes={begin}-{stop}", "Accept-Encoding": "identity"},
                timeout=(12, 35),
                stream=True,
            ) as r:
                if r.status_code in {429, 500, 502, 503, 504}:
                    raise requests.ConnectionError()
                if (
                    r.status_code != 206
                    or not r.url.startswith("https://")
                    or r.headers.get("Content-Range") != f"bytes {begin}-{stop}/{ZIP_BYTES}"
                ):
                    raise ValueError(f"Unexpected guest range response (HTTP {r.status_code})")
                for data in r.iter_content(BLOCK):
                    if cancel.is_set():
                        raise InterruptedError("Cancelled download")
                    if received + len(data) > size:
                        raise ValueError("Oversized guest segment")
                    write(data)
                    received += len(data)
                if received == size:
                    return
        except requests.RequestException:
            pass
        if received == size:
            return
        if retry + 1 < ATTEMPTS:
            cancel.wait(min(10, 2**retry))
    raise RuntimeError("Transfer interrupted after retries. Rerun to resume.")


def region(stream, count):
    while count:
        data = stream.read(min(count, BLOCK))
        if not data:
            raise ValueError("Truncated guest image")
        count -= len(data)
        yield data


def validate(image, work=None):
    if image.is_symlink() or not image.is_file() or image.stat().st_size != DISK_BYTES:
        raise ValueError("Guest size mismatch")
    if work is None:
        with image.open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != DISK_DIGEST:
                raise ValueError("Existing guest differs from release. Preserving it.")
        return
    digest = hashlib.sha256((work / "header").read_bytes())
    with image.open("rb") as f:
        for data in region(f, DISK_BYTES):
            digest.update(data)
    digest.update((work / "footer").read_bytes())
    if digest.hexdigest() != DIGEST:
        raise ValueError("Guest SHA-256 mismatch. No guest will be activated.")


def sync(root, workers):
    from filelock import FileLock

    folder = root / "docker_vm_data"
    work = folder / (".download-" + REVISION)
    work.mkdir(parents=True, exist_ok=True, mode=0o700)
    disk = folder / NAME
    partial = work / "image.part"
    if work.is_symlink() or partial.is_symlink() or disk.is_symlink():
        raise ValueError("Refusing symlink in guest cache")
    with FileLock(str(work / "write.lock"), timeout=0):
        if disk.exists():
            validate(disk)
            print("Pinned guest already verified")
            return
        partial.touch(mode=0o600, exist_ok=True)
        todo = []
        with partial.open("rb") as f:
            for offset, size in segments():
                receipt = work / f"{offset}.sha256"
                if receipt.is_file() and partial.stat().st_size >= offset + size:
                    f.seek(offset)
                    check = hashlib.sha256()
                    for data in region(f, size):
                        check.update(data)
                    if check.hexdigest() == receipt.read_text():
                        continue
                todo.append((offset, size))
        remaining = sum(size for _, size in todo)
        if shutil.disk_usage(work).free < RESERVE + remaining:
            raise OSError("Not enough disk space for the guest and an 18 GiB reserve")
        stop = Event()
        for name, start, count in (
            ("header", 0, HEADER),
            ("footer", HEADER + DISK_BYTES, ZIP_BYTES - HEADER - DISK_BYTES),
        ):
            with (work / name).open("wb") as f:
                transfer(URL, start, count, f.write, stop)
        if not (work / "header").read_bytes().startswith(b"PK\x03\x04"):
            raise ValueError("Bad ZIP header")

        def fetch(part):
            offset, size = part
            if shutil.disk_usage(work).free < RESERVE + min(workers * PART, remaining):
                raise OSError("Stopped to protect free disk space")
            sha = hashlib.sha256()
            with partial.open("r+b") as f:
                f.seek(offset)

                def write(data):
                    sha.update(data)
                    f.write(data)

                transfer(URL, HEADER + offset, size, write, stop)
            (work / f"{offset}.sha256").write_text(sha.hexdigest())
            return size

        print(f"Remaining {remaining / 1e9:.2f} GB", flush=True)
        began = time.monotonic()
        done = 0
        with ThreadPoolExecutor(max_workers=workers) as pool:
            try:
                for future in as_completed([pool.submit(fetch, job) for job in todo]):
                    done += future.result()
                    elapsed = max(0.01, time.monotonic() - began)
                    print(
                        f"{(DISK_BYTES - remaining + done) / 1e9:.2f} GB of {DISK_BYTES / 1e9:.2f} GB | {done / 1e6 / elapsed:.1f} MB/s",
                        flush=True,
                    )
            finally:
                stop.set()
        validate(partial, work)
        os.link(partial, disk)
        partial.unlink()
        print(f"Verified {NAME}.zip SHA-256 {DIGEST}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, choices=range(1, 7), default=4)
    options = parser.parse_args()
    try:
        sync(
            Path(os.getenv("OSWORLD_ROOT", CACHE / "OSWorld-V2")).expanduser().resolve(), options.workers
        )
    except (ValueError, RuntimeError, OSError) as exc:
        sys.exit(str(exc))
