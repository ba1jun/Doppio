"""Offline checks for the opt-in native OSWorld emulator. No sockets or guests started."""

import hashlib
import io
import os
import subprocess
import tarfile
import tempfile
import textwrap
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from benchmark import osworld_qemu as qemu
from benchmark import osworld_release as release
from benchmark.run import bypass_loopback_proxy


class NativeGuest(unittest.TestCase):
    def test_controller_keeps_loopback_out_of_an_existing_http_proxy(self):
        with patch.dict(os.environ, {"NO_PROXY": "example.org"}, clear=True):
            bypass_loopback_proxy()
            bypass_loopback_proxy()
            for name in ("NO_PROXY", "no_proxy"):
                self.assertEqual(os.environ[name], "example.org,127.0.0.1,localhost")

    def test_native_command_exposes_only_private_guest_services_on_disposable_media(self):
        args = qemu.command("qemu-system-x86_64", Path("/disk,archive/guest"), Path("/tmp/guest"))
        self.assertEqual(args[args.index("-display") + 1], "none")
        self.assertEqual(args[args.index("-monitor") + 1], "none")
        self.assertEqual(args[args.index("-audio") + 1], "none")
        self.assertEqual(args[args.index("-cpu") + 1], "Nehalem")
        self.assertEqual(args[args.index("-accel") + 1], "tcg,thread=multi")
        network = args[args.index("-netdev") + 1].split(",")
        self.assertIn("restrict=on", network)
        self.assertEqual(
            [field for field in network if field.startswith("hostfwd")],
            [f"hostfwd=unix:/tmp/guest/{port}-20.20.20.21:{port}" for port in (5000, 9222, 8080)],
        )
        disks = [args[i + 1] for i, arg in enumerate(args) if arg == "-drive"]
        self.assertEqual(len(disks), 2)
        self.assertIn("/disk,,archive/guest", disks[0])
        self.assertTrue(all("snapshot=on" in disk.split(",") for disk in disks))
        for bad in ("relative", "/tmp/end-guest", "/tmp/guest,add", "/tmp/bad:path"):
            with self.assertRaises(ValueError):
                qemu.command("qemu", Path("/disk"), Path(bad))

    def test_reject_wrong_guest_or_unsupported_volume_before_start(self):
        vm = qemu.IsolatedQemu(Path("/release"))
        with patch.object(qemu.subprocess, "Popen") as spawn:
            for path, headless, os_type in (
                ("/other", True, "Ubuntu"),
                (vm.disk, False, "Ubuntu"),
                (vm.disk, True, "Windows"),
            ):
                with self.assertRaises(ValueError):
                    vm.start_emulator(path, headless, os_type)
            with self.assertRaises(ValueError):
                vm.prepare_volume(vm.disk, 48, "Ubuntu")
            spawn.assert_not_called()

    def test_sized_volume_rejects_unverified_sources_and_preserves_existing_overlay(self):
        vm = qemu.IsolatedQemu(Path("/release"))
        for size in (False, 0, 49, 81, "60", 60.0):
            with self.assertRaises(ValueError):
                vm.prepare_volume(vm.disk, size, "Ubuntu")
        vm.prepare_volume(vm.disk, 64, "Ubuntu")
        with self.assertRaises(ValueError):
            vm.finalize_volume(vm.disk, 64, "Ubuntu", None, None, "")
        with tempfile.TemporaryDirectory() as tmp, patch.object(qemu.subprocess, "run") as run:
            folder = Path(tmp)
            overlay = folder / "volume.qcow2"
            self.assertEqual(qemu.sized_disk(vm.disk, folder, 50), vm.disk)
            with patch.object(qemu.shutil, "which", return_value=None), self.assertRaises(ValueError):
                qemu.sized_disk(vm.disk, folder, 60)
            with patch.object(qemu.shutil, "which", return_value="/img"):
                overlay.write_bytes(b"existing")
                with self.assertRaises(ValueError):
                    qemu.sized_disk(vm.disk, folder, 64)
                self.assertEqual(overlay.read_bytes(), b"existing")
                run.assert_not_called()
                overlay.unlink()
                run.return_value.returncode = 1
                with self.assertRaises(RuntimeError):
                    qemu.sized_disk(vm.disk, folder, 64)
                self.assertEqual(run.call_args.args[0][-4:], ["-b", str(vm.disk), str(overlay), "64G"])
                self.assertEqual(run.call_args.kwargs["cwd"], folder)
                self.assertNotIn("DOPPIO_CONFIG", run.call_args.kwargs["env"])

    def test_invalid_firmware_and_missing_binary_prevent_startup(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(qemu, "FIRMWARE", Path(tmp) / "boot.fd"),
            patch.object(qemu.shutil, "which", return_value=None) as path,
        ):
            with self.assertRaisesRegex(ValueError, "executable"):
                qemu.validate_runtime()
            path.return_value = "/bin/qemu"
            qemu.FIRMWARE.write_bytes(b"unexpected")
            with self.assertRaisesRegex(ValueError, "firmware"):
                qemu.validate_runtime()

    def test_preflight_detects_unloadable_runtime_without_environment_or_diagnostics(self):
        with (
            patch.object(qemu, "verify_firmware"),
            patch.object(qemu, "executable", return_value="/guest/emulator"),
            patch.object(qemu.subprocess, "run") as probe,
        ):
            probe.return_value = SimpleNamespace(returncode=1, stdout=b"private")
            with self.assertRaisesRegex(ValueError, "version") as raised:
                qemu.validate_runtime()
            self.assertNotIn("private", str(raised.exception))
            self.assertEqual(probe.call_args.args[0], ["/guest/emulator", "--version"])
            self.assertEqual(set(probe.call_args.kwargs["env"]), {"TMPDIR", "LANG", "PATH"})
            probe.return_value = SimpleNamespace(returncode=0, stdout=b"QEMU emulator version 11.0.0")
            self.assertEqual(qemu.validate_runtime(), "/guest/emulator")
            with patch.object(qemu, "image_program", return_value=("/guest/image", {})) as image:
                qemu.validate_runtime([50])
                image.assert_not_called()
                with self.assertRaisesRegex(ValueError, "version"):
                    qemu.validate_runtime([60, 80])
                self.assertEqual(probe.call_args.args[0], ["/guest/image", "--version"])
                probe.side_effect = [
                    probe.return_value,
                    SimpleNamespace(returncode=0, stdout=b"qemu-img version 11.0.0"),
                ]
                qemu.validate_runtime([64])

    @unittest.skipUnless(os.name == "posix", "Native provider uses Unix sockets")
    def test_guest_lock_excludes_overlap_and_releases_on_cancellation(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            with self.assertRaises(KeyboardInterrupt), qemu.exclusive_guest(folder):
                with self.assertRaisesRegex(RuntimeError, "already"), qemu.exclusive_guest(folder):
                    self.fail("second guest acquired the same slot")
                raise KeyboardInterrupt
            with qemu.exclusive_guest(folder):
                pass

    def test_firmware_provisioning_checks_layer_and_file_digests_and_preserves_edits(self):
        raw = b"firmware"
        blob = io.BytesIO()
        with tarfile.open(fileobj=blob, mode="w") as tar:
            entry = tarfile.TarInfo("usr/share/OVMF/edk2-x86_64-code.fd")
            entry.size = len(raw)
            tar.addfile(entry, io.BytesIO(raw))
        digest = hashlib.sha256(blob.getvalue()).hexdigest()
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(qemu, "FIRMWARE", Path(tmp) / "boot.fd"),
            patch.object(qemu, "FIRMWARE_LAYER", digest),
            patch.object(qemu, "FIRMWARE_BYTES", len(raw)),
            patch.object(qemu.osworld_runtime, "public_headers", return_value={}),
            patch.object(qemu.osworld_runtime, "request", return_value=b"damaged") as request,
        ):
            with self.assertRaisesRegex(ValueError, "layer"):
                qemu.provision_firmware()
            request.return_value = blob.getvalue()
            with self.assertRaisesRegex(ValueError, "image"):
                qemu.provision_firmware()
            self.assertFalse(qemu.FIRMWARE.exists())
            with patch.object(qemu, "FIRMWARE_SHA256", hashlib.sha256(raw).hexdigest()):
                qemu.provision_firmware()
                self.assertEqual(qemu.FIRMWARE.read_bytes(), raw)
                request.reset_mock()
                qemu.provision_firmware()
                qemu.FIRMWARE.write_bytes(b"edited")
                with self.assertRaises(ValueError):
                    qemu.provision_firmware()
                self.assertEqual(qemu.FIRMWARE.read_bytes(), b"edited")
                request.assert_not_called()

    def test_loopback_only_and_no_vnc_service(self):
        with self.assertRaises(ValueError), qemu.guest_port(Path("/tmp/guest"), 22):
            self.fail("opened SSH listener")
        with (
            patch.object(qemu.socketserver, "ThreadingTCPServer") as server,
            patch.object(qemu.threading, "Thread"),
            patch.object(qemu.socket, "socket") as unix,
        ):
            with qemu.guest_port(Path("/tmp/guest"), 8006):
                address, handler = server.call_args.args
                self.assertEqual(address, ("127.0.0.1", 0))
                handler(Mock(), address, server)
            unix.assert_not_called()
            server.return_value.__enter__.return_value.shutdown.assert_called_once()

    def test_native_screenshot_keeps_original_png_and_never_follows_redirects(self):
        vm = qemu.IsolatedQemu(Path("/release"))
        vm.ports[5000] = 32222
        payload = b"\x89PNG\r\n\x1a\noriginal"
        with patch.object(qemu.http.client, "HTTPConnection") as tcp:
            conn = tcp.return_value
            response = conn.getresponse.return_value.__enter__.return_value
            response.status = 200
            response.read.return_value = payload
            self.assertEqual(vm.screenshot(), payload)
            tcp.assert_called_once_with("127.0.0.1", 32222, timeout=45)
            conn.request.assert_called_once_with("GET", "/screenshot")
            response.read.assert_called_once_with(qemu.MAX_PNG + 1)
            conn.close.assert_called_once()
            with patch.object(qemu, "MAX_PNG", len(payload) - 1):
                self.assertIsNone(vm.screenshot())
            response.read.return_value = b"html"
            self.assertIsNone(vm.screenshot())
            response.status = 302
            response.read.reset_mock()
            self.assertIsNone(vm.screenshot())
            response.read.assert_not_called()
            conn.getresponse.side_effect = TimeoutError
            self.assertIsNone(vm.screenshot())
            self.assertEqual(conn.close.call_count, 5)

    def test_cancelled_boot_closes_process_and_never_inherits_credentials(self):
        vm = qemu.IsolatedQemu(Path("/release"))
        with (
            patch.dict(os.environ, {"HF_TOKEN": "private", "OSWORLD_CLIENT_PASSWORD": "private"}),
            patch.object(qemu, "validate_runtime", return_value="qemu"),
            patch.object(qemu, "exclusive_guest", return_value=nullcontext()),
            patch.object(qemu.shutil, "disk_usage", return_value=SimpleNamespace(free=qemu.RESERVE)),
            patch.object(qemu.subprocess, "Popen") as popen,
            patch.object(qemu.time, "sleep", side_effect=KeyboardInterrupt),
        ):
            process = popen.return_value
            process.poll.return_value = None
            process.wait.side_effect = [subprocess.TimeoutExpired("qemu", 10), 0]
            with self.assertRaises(KeyboardInterrupt):
                vm.start_emulator(vm.disk, True, "Ubuntu")
            self.assertEqual(set(popen.call_args.kwargs["env"]), {"TMPDIR", "LANG", "PATH"})
            self.assertFalse(popen.call_args.kwargs["cwd"].exists())
            process.terminate.assert_called_once()
            process.kill.assert_called_once()
            self.assertFalse(vm.ports)

    def test_boot_revert_and_release_allow_a_new_guest(self):
        vm = qemu.IsolatedQemu(Path("/release"))
        with (
            patch.object(qemu, "validate_runtime", return_value="qemu"),
            patch.object(qemu, "exclusive_guest", side_effect=lambda _: nullcontext()),
            patch.object(qemu.shutil, "disk_usage", return_value=SimpleNamespace(free=qemu.RESERVE)),
            patch.object(qemu.subprocess, "Popen") as popen,
            patch.object(Path, "is_socket", return_value=True),
            patch.object(qemu, "guest_port", side_effect=lambda _, port: nullcontext(port + 10000)),
        ):
            popen.return_value.poll.return_value = None
            vm.start_emulator(vm.disk, True, "Ubuntu")
            self.assertEqual(vm.get_ip_address(vm.disk), "127.0.0.1:15000:19222:18006:18080")
            with self.assertRaises(ValueError):
                vm.start_emulator(vm.disk, True, "Ubuntu")
            vm.revert_to_snapshot(vm.disk, "init_state")
            vm.start_emulator(vm.disk, True, "Ubuntu")
            vm.stop_emulator(vm.disk)
            vm.stop_emulator(vm.disk)
            self.assertEqual(popen.call_count, 2)
            self.assertEqual(popen.return_value.terminate.call_count, 2)


class Selection(unittest.TestCase):
    def test_volume_check_reads_only_class_level_integer_literals(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tasks = root / "evaluation_examples/task_class"
            tasks.mkdir(parents=True)
            (tasks / "task_001.py").write_text(
                "volume_size = 75\nclass T:\n    volume_size: int = 64\n"
                "    def unused(self):\n        volume_size = 79\nraise AssertionError\n"
            )
            (tasks / "task_002.py").write_text("class T:\n    volume_size = 50\n")
            (tasks / "task_003.py").write_text("class T:\n    volume_size = undefined()\n")
            suite = release.Suite("isolated", ("001", "002", "003"), False)
            self.assertEqual(release.volume_sizes(root, suite), [64, 50])

    def test_isolated_is_a_separate_hash_checked_subset_with_overlapping_dependencies(self):
        offline = release.Suite("offline", ("001", "002", "003", "004"), False)
        dependencies = {"website": {"001", "002"}, "gitlab": {"001"}}
        root = Path("/release")
        with (
            patch.object(release, "verify_tasks", return_value=["wrong hash"]) as verify,
            patch.object(release, "service_tasks", return_value=dependencies) as services,
        ):
            with self.assertRaisesRegex(ValueError, "wrong hash"):
                release.isolated_candidates(root, offline)
            services.assert_not_called()
            verify.return_value = []
            candidates = release.isolated_candidates(root, offline)
            self.assertEqual(candidates, release.Suite("isolated", ("003", "004"), False))
            with self.assertRaises(ValueError):
                release.isolated_candidates(root, release.Suite("all", ("001", "002"), True))

    def test_native_provider_refuses_networked_or_service_tasks_even_without_extra_flags(self):
        with (
            patch.object(release, "verify_tasks", return_value=[]),
            patch.object(release, "verify_assets", return_value=[]),
            patch.object(release, "service_counts", return_value={"website": 1, "gitlab": 0}) as count,
            patch.object(release, "check_docker") as docker,
        ):
            for internet in (False, True):
                if internet:
                    count.return_value = {"website": 0, "gitlab": 0}
                suite = release.Suite("001", ("001",), internet)
                errors = release.check_environment(None, None, suite, native_qemu=True)
                self.assertTrue(any("Restricted guest" in message for message in errors))
            docker.assert_not_called()


@unittest.skipUnless(os.getenv("DOPPIO_OSWORLD_CONTRACT") == "1", "Requires the pinned release checkout")
class ProviderContract(unittest.TestCase):
    def test_native_selection_retains_release_manager_and_restores_docker_provider(self):
        root = release.CACHE / "OSWorld-V2"
        release.check_release(root, "054")
        script = textwrap.dedent("""
        import sys
        from pathlib import Path
        from desktop_env.providers import create_vm_manager_and_provider
        from desktop_env.providers.docker import provider
        from desktop_env.providers.docker.manager import DockerVMManager
        sys.path.insert(0, str(Path.cwd().parents[2]))
        from benchmark.osworld_qemu import IsolatedQemu, provider_for_guest
        original = provider.DockerProvider
        with provider_for_guest(Path.cwd()):
            manager, emulator = create_vm_manager_and_provider("docker", None)
            assert isinstance(manager, DockerVMManager)
            assert isinstance(emulator, IsolatedQemu)
            assert not emulator.ports
        assert provider.DockerProvider is original
        """)
        subprocess.run([str(root / ".venv/bin/python"), "-c", script], cwd=root, check=True, timeout=60)
