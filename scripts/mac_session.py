"""Keep a granted application and its release files intact during a Mac test session."""

import argparse
import fcntl
import hashlib
import json
import re
import subprocess
import uuid
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / ".build"
APP = "Doppio.app"
RELEASE = ("Doppio-mac.zip", "Doppio-mac.zip.sha256")


def boot_session():
    value = subprocess.check_output(["/usr/sbin/sysctl", "-n", "kern.bootsessionuuid"], text=True)
    return str(uuid.UUID(value.strip()))


def fingerprint(out):
    app = out / APP
    subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", app], check=True)
    info = subprocess.check_output(
        ["/usr/bin/codesign", "-dv", "--verbose=4", app], text=True, stderr=subprocess.STDOUT
    )
    signature = re.search(r"^CDHash=([\da-f]{40})$", info, re.MULTILINE)
    if not signature or "Identifier=dev.doppio.companion" not in info.splitlines():
        raise ValueError("Expected a signed Doppio app in .build")
    return {
        "cdhash": signature[1],
        **{
            name: hashlib.sha256((out / name).read_bytes()).hexdigest()
            for name in RELEASE
            if (out / name).exists()
        },
    }


def update(out, mode, stage=None):
    # Serialize the last publication step with pinning, including builds already in progress.
    with (out / "publish.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        marker = out / "mac-session.json"
        if mode == "unpin":
            marker.unlink(missing_ok=True)
            print("Pin released. No application was replaced.")
            return
        pinned = marker.exists()
        if pinned:
            saved = json.loads(marker.read_text())
            if uuid.UUID(saved["boot"]) != uuid.UUID(boot_session()):
                marker.unlink()
                pinned = False
            elif saved["files"] != fingerprint(out):
                raise ValueError("The pinned Doppio signature or archive changed. Publication stopped.")
        if mode == "pin" and not pinned:
            temp = marker.with_suffix(".tmp")
            temp.write_text(json.dumps({"boot": boot_session(), "files": fingerprint(out)}))
            temp.replace(marker)
            pinned = True
        if mode in {"pin", "check"}:
            if not pinned:
                raise ValueError("No active Doppio pin for this boot session")
            print("Pinned for this boot:", json.loads(marker.read_text())["files"]["cdhash"])
            return
        if not stage or stage.parent != out or not stage.name.startswith("assemble-"):
            raise ValueError("Expected an assembly directory inside .build")
        if pinned or mode == "candidate":
            # Launch Services can follow a renamed directory even without the .app suffix.
            # Keep only a ZIP as the usable candidate. Break the loose bundle layout.
            candidate = stage / RELEASE[0]
            if not candidate.exists():
                candidate = stage / "Doppio-checkout.zip"
                subprocess.run(
                    ["/usr/bin/ditto", "-c", "-k", "--keepParent", stage / APP, candidate], check=True
                )
            (stage / APP / "Contents").rename(stage / "candidate-contents")
            (stage / APP).rmdir()
            print("Retained the active Doppio app. Staged build:", candidate)
            return
        if (out / APP).exists():
            (out / APP).rename(stage / "rollback-bundle")
        try:
            (stage / APP).rename(out / APP)
        except OSError:
            if (stage / "rollback-bundle").exists():
                (stage / "rollback-bundle").rename(out / APP)
            raise
        if (stage / RELEASE[0]).exists():
            for name in RELEASE:
                (stage / name).replace(out / name)
        print("Built", out / APP)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=["pin", "unpin", "check", "publish", "candidate"])
    parser.add_argument("stage", type=Path, nargs="?")
    args = parser.parse_args()
    OUT.mkdir(exist_ok=True)
    try:
        update(OUT, args.mode, args.stage)
    except (OSError, KeyError, ValueError, subprocess.CalledProcessError) as error:
        raise SystemExit(f"Mac session check failed: {error}") from None
