"""Compare the checked-in wire format to the PR base or pre-push revision."""

import json
import re
import subprocess
import sys

from .contract import ROOT, SPEC, VERSION


def structural(prop):
    return {k: v for k, v in prop.items() if k not in {"title", "description", "examples"}}


def incompatible(previous: dict, current: dict) -> list[str]:
    """Preserve existing field definitions, requiredness, event routes and framing."""
    changes = []
    if current["x-client-record-bytes"] != previous["x-client-record-bytes"]:
        changes.append("client record limit")
    for name, old in previous["$defs"].items():
        new = current["$defs"].get(name)
        if not new:
            changes.append(name)
            continue
        if name in ("client", "service"):
            routes = new["discriminator"]["mapping"]
            for event, ref in old["discriminator"]["mapping"].items():
                if routes.get(event) != ref:
                    changes.append(f"{name}.{event}")
            continue
        if old.get("additionalProperties") != new.get("additionalProperties"):
            changes.append(f"{name}.additionalProperties")
        if set(old.get("required", ())) != set(new.get("required", ())):
            changes.append(f"{name}.required")
        for field, definition in old["properties"].items():
            if structural(new["properties"].get(field, {})) != structural(definition):
                changes.append(f"{name}.{field}")
    return changes


def check_base(commit: str):
    if not re.fullmatch(r"[a-f0-9]{40}", commit):
        raise ValueError("Expected a Git commit SHA")
    if commit == "0" * 40:
        return  # First push of a branch.

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT.parent, text=True)

    names = git("ls-tree", "--name-only", commit, "protocol/").splitlines()
    versions = [
        int(m[1])
        for name in names
        if (m := re.fullmatch(r"protocol/doppio-protocol\.v(\d+)\.json", name))
    ]
    if not versions:
        return  # The contract is being introduced.
    latest = max(versions)
    if VERSION not in (latest, latest + 1):
        raise SystemExit("Advance the protocol by one version at a time")
    for version in versions:
        path = ROOT / f"doppio-protocol.v{version}.json"
        base = json.loads(git("show", f"{commit}:protocol/{path.name}"))
        if version < VERSION:
            if not path.is_file() or json.loads(path.read_text()) != base:
                raise SystemExit(f"Keep the retired contract {path.name} intact")
            continue
        changed = incompatible(base, json.loads(SPEC.read_text()))
        if changed:
            raise SystemExit("Protocol version change required for " + ", ".join(changed))


if __name__ == "__main__":
    check_base(sys.argv[1])
