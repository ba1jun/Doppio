"""Check the complete Mac bundle inventory before publishing its portable SHA-256."""

import hashlib
import plistlib
import stat
import sys
import tomllib
import zipfile
from pathlib import Path, PurePosixPath

ROOT = "Doppio.app/Contents/"
LICENSES = {
    "Resources/LICENSE.txt": "LICENSE",
    "Resources/Freefall-LICENSE.txt": "mac/Resources/Freefall-LICENSE.txt",
}
REQUIRED = {
    "Info.plist",
    "_CodeSignature/CodeResources",
    "MacOS/Doppio",
    "Helpers/doppio-service",
    "Resources/AppIcon.icns",
    "Resources/credentials.example.yaml",
    "Resources/dependencies.json",
    "Resources/ThirdPartyNotices.txt",
    *LICENSES,
    "Resources/editor.js",
    "Resources/clock.jsx",
}


def audit(path: Path):
    with zipfile.ZipFile(path) as archive:
        allowed = {ROOT + member for member in REQUIRED}
        directories = {
            str(parent) + "/"
            for file in allowed
            for parent in PurePosixPath(file).parents
            if str(parent) != "."
        }
        names = set()
        for member in archive.infolist():
            name = member.filename
            if "Board" in PurePosixPath(name).parts or name.endswith("/editor-dependencies.json"):
                raise ValueError("Obsolete bundled editor in release")
            if name in names or name not in allowed | directories:
                raise ValueError("Unexpected or duplicate archive entry")
            mode = stat.S_IFMT(member.external_attr >> 16)
            expected = stat.S_IFDIR if member.is_dir() else stat.S_IFREG
            if mode and mode != expected:
                raise ValueError("Invalid file type in release")
            names.add(name)
        if missing := allowed - names:
            raise ValueError(f"Missing {sorted(missing)[0]}")
        if archive.testzip() is not None:
            raise ValueError("ZIP integrity failure")
        info = plistlib.loads(archive.read(ROOT + "Info.plist"))
        if (
            info.get("CFBundleIdentifier") != "dev.doppio.companion"
            or info.get("CFBundleExecutable") != "Doppio"
        ):
            raise ValueError("Unexpected application identity")
        project = Path(__file__).resolve().parents[1]
        version = tomllib.loads((project / "pyproject.toml").read_text())["project"]["version"]
        if info.get("CFBundleShortVersionString") != version:
            raise ValueError("App and service versions differ")
        for executable in ("MacOS/Doppio", "Helpers/doppio-service"):
            if b"/Users/" in archive.read(ROOT + executable):
                raise ValueError("Local user path in release executable")
        template = project / "config/credentials.example.yaml"
        if archive.read(ROOT + "Resources/credentials.example.yaml") != template.read_bytes():
            raise ValueError("Configuration differs from release template")
        for member, source in LICENSES.items():
            if archive.read(ROOT + member) != (project / source).read_bytes():
                raise ValueError(f"License differs from {source}")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    path.with_suffix(".zip.sha256").write_text(f"{digest}  {path.name}\n")
    print(digest, path.name)


if __name__ == "__main__":
    audit(Path(sys.argv[1]))
