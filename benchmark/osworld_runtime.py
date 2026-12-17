"""Provision the public OSWorld 2.1 Docker runtime by digest, without launching it."""

import hashlib
import json
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

if __package__:
    from .osworld_release import CACHE
else:
    from osworld_release import CACHE

REPO = "happysixd/osworld-docker"
DIGEST = "sha256:0e6497a9295647cf05bf2b2af522fdd79bdeba2737595259cab310a3bcf6baa9"
IMAGE = f"{REPO}@{DIGEST}"
TAG = f"{REPO}:osworld-v2.1"
REGISTRY = f"https://registry-1.docker.io/v2/{REPO}"


def available(image):
    return (
        subprocess.run(["docker", "image", "inspect", image], timeout=15, capture_output=True).returncode
        == 0
    )


def request(url, headers):
    import requests

    for retry in range(8):
        try:
            r = requests.get(url, headers=headers, timeout=(10, 45))
            if r.status_code == 200 and r.url.startswith("https://"):
                return r.content
            if r.status_code in (401, 403, 404, 429):
                raise RuntimeError(f"Public Docker Hub request returned HTTP {r.status_code}")
        except requests.RequestException:
            pass
        if retry < 7:
            time.sleep(min(8, retry + 1))
    raise RuntimeError("Public Docker Hub is unreachable after retries")


def store_blob(root: Path, raw: bytes, digest: str, expected: int):
    actual = hashlib.sha256(raw).hexdigest()
    if len(raw) != expected or f"sha256:{actual}" != digest:
        raise ValueError("Docker image digest or length mismatch")
    (root / actual).write_bytes(raw)


def public_headers():
    # The daemon and host can have different network routes. Use only the
    # official public registry and its anonymous, repository-scoped pull grant.
    endpoint = f"https://auth.docker.io/token?service=registry.docker.io&scope=repository:{REPO}:pull"
    token = json.loads(request(endpoint, {}))["token"]
    return {
        "Authorization": "Bearer " + token,
        "Accept": "application/vnd.docker.distribution.manifest.v2+json",
    }


def archive(root):
    headers = public_headers()
    blobs = root / "blobs/sha256"
    blobs.mkdir(parents=True)
    manifest = request(f"{REGISTRY}/manifests/{DIGEST}", headers)
    store_blob(blobs, manifest, DIGEST, len(manifest))
    source = json.loads(manifest)
    for blob in [source["config"], *source["layers"]]:
        data = request(f"{REGISTRY}/blobs/{blob['digest']}", headers)
        store_blob(blobs, data, blob["digest"], blob["size"])
    descriptor = {
        "mediaType": source["mediaType"],
        "digest": DIGEST,
        "size": len(manifest),
        "platform": {"os": "linux", "architecture": "amd64"},
        "annotations": {
            "io.containerd.image.name": "docker.io/" + TAG,
            "org.opencontainers.image.ref.name": "osworld-v2.1",
        },
    }
    (root / "index.json").write_text(json.dumps({"schemaVersion": 2, "manifests": [descriptor]}))
    (root / "oci-layout").write_text(json.dumps({"imageLayoutVersion": "1.0.0"}))
    target = root / "runtime.tar"
    with tarfile.open(target, "w") as tar:
        for name in ("blobs", "index.json", "oci-layout"):
            tar.add(root / name, arcname=name)
    return target


def provision():
    if not available(IMAGE):
        try:
            subprocess.run(
                ["docker", "image", "pull", "--platform", "linux/amd64", IMAGE],
                timeout=180,
                capture_output=True,
            )
        except subprocess.TimeoutExpired:
            pass
    if not available(IMAGE):
        print(
            "Daemon pull unavailable. Verifying the pinned public OCI layers from Docker Hub.",
            flush=True,
        )
        with tempfile.TemporaryDirectory(dir=CACHE) as temp:
            bundle = archive(Path(temp))
            if available(TAG):
                raise RuntimeError(
                    "Existing OSWorld release tag points at a different digest. Preserving it."
                )
            result = subprocess.run(
                ["docker", "image", "load", "--input", str(bundle)], timeout=180, capture_output=True
            )
            if result.returncode or not available(IMAGE):
                raise RuntimeError("Verified OCI archive could not be loaded into Docker")
    print("Docker runtime ready", IMAGE)


if __name__ == "__main__":
    try:
        provision()
    except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as exc:
        sys.exit(str(exc))
