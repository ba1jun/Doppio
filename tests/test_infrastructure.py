import json
import plistlib
import tempfile
import tomllib
import unittest
import zipfile
from pathlib import Path

from doppio.capabilities import available
from doppio.metrics import Metrics
from doppio.video import schedule
from scripts.audit_release import REQUIRED, ROOT, audit


class Infrastructure(unittest.TestCase):
    def test_release_rejects_retired_editor_resources(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "test.zip"
            with zipfile.ZipFile(path, "w") as archive:
                archive.writestr("Doppio.app/Contents/Resources/Board/board.js", "")
            with self.assertRaisesRegex(ValueError, "Obsolete bundled editor"):
                audit(path)

    def test_release_accepts_only_the_declared_app_template_and_licenses(self):
        info = plistlib.loads(Path("mac/Info.plist").read_bytes())
        self.assertEqual(
            info["CFBundleShortVersionString"],
            tomllib.loads(Path("pyproject.toml").read_text())["project"]["version"],
        )
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "app.zip"
            for extra, override, error in [
                ("config/credentials.yaml", {}, "Unexpected"),
                ("MacOS/Recorder", {}, "Unexpected"),
                ("Resources/capture.mov", {}, "Unexpected"),
                ("../foreign", {}, "Unexpected"),
                (None, {"MacOS/Doppio": b"/Users/example/file.o"}, "Local user path"),
                (None, {"Helpers/doppio-service": b"/Users/example/file.o"}, "Local user path"),
                (None, {"Resources/credentials.example.yaml": b"modified"}, "Configuration differs"),
                (None, {"Resources/LICENSE.txt": b"modified"}, "License differs"),
                (None, {"Resources/Freefall-LICENSE.txt": b"modified"}, "License differs"),
                (
                    None,
                    {"Info.plist": plistlib.dumps(dict(info, CFBundleShortVersionString="0.0.0"))},
                    "versions differ",
                ),
                (None, {}, None),
            ]:
                with zipfile.ZipFile(path, "w") as archive:
                    for name in REQUIRED:
                        contents = b"fixture"
                        if name == "Info.plist":
                            contents = plistlib.dumps(info)
                        if name.endswith("example.yaml"):
                            contents = Path("config/credentials.example.yaml").read_bytes()
                        if name == "Resources/LICENSE.txt":
                            contents = Path("LICENSE").read_bytes()
                        if name == "Resources/Freefall-LICENSE.txt":
                            contents = Path("mac/Resources/Freefall-LICENSE.txt").read_bytes()
                        archive.writestr(ROOT + name, override.get(name, contents))
                    if extra:
                        archive.writestr(ROOT + extra, b"")
                if error:
                    with self.assertRaisesRegex(ValueError, error):
                        audit(path)
                else:
                    audit(path)
                    self.assertTrue(path.with_suffix(".zip.sha256").read_text().endswith("  app.zip\n"))

    def test_video_hierarchy(self):
        samples = list(schedule(0, 100, 24))
        self.assertEqual(samples[:4], [0, 50, 25, 75])
        self.assertEqual(len(set(samples)), 24)

    def test_permissions(self):
        self.assertNotIn("send", available("com.google.Chrome", False, True, "content"))
        self.assertNotIn("compose", available("com.google.Chrome", False, False, "typed"))
        self.assertNotIn("clock", available("com.google.Chrome", False, True, "typed"))
        self.assertNotIn("press", available("com.google.Chrome", False, True, "proactive"))
        self.assertIn("press", available("unknown", False, False, "speech"))
        self.assertNotIn("open", available(None, False, False, "typed"))

    def test_only_numeric_metrics_are_recorded(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "metrics.jsonl"
            record = Metrics(lambda *a: None, str(path))
            record("do not log this", 0)
            record("decision_ms", 25.9)
            self.assertEqual(json.loads(path.read_text())["metric"], "decision_ms")
