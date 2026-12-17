"""List locked service dependencies and include installed license notices where available."""

import importlib.metadata as metadata
import json
import platform
import sys
import tomllib
from pathlib import Path

packages = {p["name"]: p for p in tomllib.loads(Path("uv.lock").read_text())["package"]}
pending = ["doppio"]
seen = set()
notices = []
inventory = []
while pending:
    name = pending.pop()
    if name in seen:
        continue
    seen.add(name)
    info = packages[name]
    pending.extend(d["name"] for d in info.get("dependencies", []))
    if name == "doppio":
        continue
    dist = metadata.distribution(name)
    if info["version"] != dist.version:
        raise RuntimeError("Build environment differs from lock")
    inventory.append(
        {"name": name, "version": dist.version, "license": dist.metadata.get("License-Expression")}
    )
    for file in dist.files or ():
        if "dist-info/" in str(file) and file.name.lower().startswith(("license", "copying", "notice")):
            notices.append(
                name + " " + dist.version + "\n" + Path(file.locate()).read_text(errors="replace")
            )
out = Path(sys.argv[1])
(out / "dependencies.json").write_text(
    json.dumps(
        {
            "python": platform.python_version(),
            "architecture": platform.machine(),
            "service": sorted(inventory, key=lambda v: v["name"]),
        },
        indent=2,
    )
)
(out / "ThirdPartyNotices.txt").write_text("\n\n".join(notices))
