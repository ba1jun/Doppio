"""Local OSWorld provisioning contracts. No credentials, network or container launches."""

import hashlib
import io
import os
import subprocess
import tempfile
import textwrap
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from benchmark import osworld_download as download
from benchmark import osworld_guest as guest
from benchmark import osworld_release as release
from benchmark import osworld_runtime as runtime
from benchmark.osworld_docker import PORTS, loopback_ports, private_port


class Access(unittest.TestCase):
    def test_access_errors_do_not_disclose_private_response_data(self):
        for status in (401, 403):
            denied = OSError("secret diagnostic")
            denied.response = SimpleNamespace(status_code=status)
            with patch.object(download, "metadata", side_effect=denied) as head:
                problem = download.check_access(download.TASKS)
                self.assertIn(f"HTTP {status}", problem)
                self.assertNotIn("secret diagnostic", problem)
                head.assert_called_once()

    def test_gate_diagnosis_is_specific_without_relaying_server_text(self):
        cases = (
            (403, "You are not in the authorized list", "lacks dataset approval"),
            (403, "Your request is awaiting a review", "awaiting review"),
            (403, "Please enable access to public gated repositories", "active token"),
            (403, "Unknown error", "account consent"),
            (401, "You are not in the authorized list", "account consent"),
        )
        for status, explanation, expected in cases:
            denied = OSError()
            denied.response = SimpleNamespace(status_code=status)
            denied.server_message = explanation + " private account detail"
            with (
                self.subTest(status=status, expected=expected),
                patch.object(download, "metadata", side_effect=denied),
            ):
                problem = download.check_access(download.ASSETS)
                self.assertIn(expected, problem)
                self.assertIn(download.ASSETS.name, problem)
                self.assertNotIn("private account detail", problem)

    def test_retry_network_failures_but_reject_moved_revisions(self):
        dataset = download.ASSETS
        with (
            patch.object(
                download, "metadata", side_effect=[TimeoutError(), dataset.revision, "untrusted"]
            ),
            patch.object(download.time, "sleep") as sleep,
        ):
            self.assertIsNone(download.check_access(dataset))
            sleep.assert_called_once()
            self.assertIn("revision", download.check_access(dataset))

    def test_one_restricted_dataset_does_not_block_the_other(self):
        with (
            patch.object(download, "verify", return_value=["missing"]),
            patch.object(download, "check_access", side_effect=["denied", None]) as probe,
            patch.object(download, "download", return_value=None) as fetch,
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(download.provision(), 1)
            self.assertEqual(probe.call_count, 2)
            fetch.assert_called_once_with(download.ASSETS)

    def test_cached_datasets_do_not_require_an_active_hub_login(self):
        with (
            patch.object(download, "verify", return_value=[]),
            patch.object(download, "check_access", return_value=None) as probe,
            patch.object(download, "download") as fetch,
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(download.provision(), 0)
            probe.assert_not_called()
            self.assertEqual(download.provision(access_only=True), 0)
            self.assertEqual(probe.call_count, 2)
            fetch.assert_not_called()

    def test_successful_downloader_requires_inventory_verification(self):
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(download.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as run,
            patch.object(download, "verify", return_value=["digest mismatch"]),
            redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(download.download(download.TASKS), "digest mismatch")
            command = run.call_args.args[0]
            self.assertIn(download.TASKS.revision, command)
            self.assertIn("--keep-stale", command)
            self.assertNotIn("--token", command)
            self.assertEqual(run.call_args.kwargs["env"]["HF_XET_CHUNK_CACHE_SIZE_BYTES"], "0")


class Runtime(unittest.TestCase):
    def test_public_container_layers_must_match_digest_and_length(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = b"reference"
            digest = "sha256:" + hashlib.sha256(data).hexdigest()
            for body, size in ((b"corrupted", len(data)), (data, len(data) + 1)):
                with self.assertRaises(ValueError):
                    runtime.store_blob(root, body, digest, size)
                self.assertEqual(list(root.iterdir()), [])
            runtime.store_blob(root, data, digest, len(data))
            self.assertEqual((root / digest.removeprefix("sha256:")).read_bytes(), data)

    def test_published_digest_includes_zip_framing_and_payload(self):
        original = b"header" + b"disk" + b"footer"
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(guest, "DISK_BYTES", 4),
            patch.object(guest, "DIGEST", hashlib.sha256(original).hexdigest()),
        ):
            work = Path(tmp)
            image = work / "image"
            image.write_bytes(b"disk")
            (work / "header").write_bytes(b"header")
            (work / "footer").write_bytes(b"footer")
            guest.validate(image, work)
            for corrupt in (image, work / "header", work / "footer"):
                stable = corrupt.read_bytes()
                corrupt.write_bytes(b"x" * len(stable))
                with self.assertRaises(ValueError):
                    guest.validate(image, work)
                corrupt.write_bytes(stable)

    def test_segments_do_not_overlap_or_leave_a_tail(self):
        cursor = 0
        for offset, size in guest.segments():
            self.assertEqual(offset, cursor)
            self.assertLessEqual(size, guest.PART)
            cursor += size
        self.assertEqual(cursor, guest.DISK_BYTES)

    def test_loopback_mappings_restore_on_success_and_failure(self):
        bindings = {
            f"{k}/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(30000 + i)}]
            for i, k in enumerate(PORTS)
        }
        provider = Mock()
        provider.container.attrs = {"NetworkSettings": {"Ports": bindings}}
        original = provider._wait_for_vm_ready
        with loopback_ports(provider):
            self.assertEqual(provider._get_available_port(5000), ("127.0.0.1", None))
            provider._wait_for_vm_ready()
            self.assertEqual(provider.server_port, 30000)
            original.assert_called_once()
        self.assertIs(provider._wait_for_vm_ready, original)
        bindings["5000/tcp"][0]["HostIp"] = "0.0.0.0"
        with self.assertRaises(RuntimeError), loopback_ports(provider):
            provider._wait_for_vm_ready()
        self.assertIs(provider._wait_for_vm_ready, original)
        original.assert_called_once()

    def test_isolation_rejects_unknown_mounts_ports_and_images(self):
        provider = Mock()
        client = provider.client
        disk = Path("/release/disk")
        expected = dict(
            image=runtime.IMAGE,
            volumes={str(disk): {"bind": "/System.qcow2", "mode": "ro"}},
            ports=dict.fromkeys(PORTS, ("127.0.0.1", None)),
            environment={"KVM": "N"},
            cap_add=["NET_ADMIN"],
        )
        with loopback_ports(provider, isolated_disk=disk):
            run = provider.client.containers.run
            for override in (dict(image="unexpected"), dict(volumes={}), dict(ports={5000: 5000})):
                with self.assertRaises(ValueError):
                    run(**(expected | override))
            client.containers.run.assert_not_called()
            remove = client.containers.run.return_value.remove
            run(**expected).remove()
            remove.assert_called_once_with(v=True)
        self.assertIs(provider.client, client)
        kwargs = client.containers.run.call_args.kwargs
        self.assertNotIn("cap_add", kwargs)
        self.assertNotIn("ports", kwargs)
        self.assertEqual(kwargs["network_mode"], "none")
        self.assertEqual(kwargs["environment"]["NETWORK"], "N")
        self.assertNotIn("VGA", kwargs["environment"])
        self.assertNotIn("CPU_MODEL", kwargs["environment"])
        self.assertEqual(kwargs["environment"]["DISPLAY"], "disabled")
        self.assertIn("restrict=on", kwargs["environment"]["ARGUMENTS"])
        self.assertEqual(expected["environment"], {"KVM": "N"})

    def test_disconnected_provider_rejects_network_or_published_ports(self):
        for mode, bindings in (("bridge", {}), ("none", {"5000/tcp": [{"HostPort": "5000"}]})):
            provider = Mock()
            provider.container.attrs = {"HostConfig": {"NetworkMode": mode}}
            provider.container.ports = bindings
            with self.assertRaises(RuntimeError), loopback_ports(provider, isolated_disk=Path("guest")):
                provider._wait_for_vm_ready()

    def test_relay_requires_fixed_container_and_port_and_never_forwards_vnc(self):
        for identity, port in (("not-a-container", 5000), ("a" * 64, 1234)):
            with self.assertRaises(ValueError), private_port(identity, port):
                self.fail("Invalid guest relay opened")
        with (
            patch("benchmark.osworld_docker.socketserver.ThreadingTCPServer") as server,
            patch("benchmark.osworld_docker.subprocess.run") as run,
            patch("benchmark.osworld_docker.threading.Thread"),
        ):
            identity = "c" * 64
            for port in (8006, 5000):
                with private_port(identity, port):
                    address, handler = server.call_args.args
                    self.assertEqual(address, ("127.0.0.1", 0))
                    connection = Mock()
                    handler(connection, address, server)
            self.assertEqual(server.return_value.__enter__.return_value.shutdown.call_count, 2)
            run.assert_called_once()
            self.assertEqual(
                run.call_args.args[0],
                ["docker", "exec", "-i", identity, "nc", "-N", "127.0.0.1", "5000"],
            )
            self.assertIs(run.call_args.kwargs["stdin"], connection)
            self.assertIs(run.call_args.kwargs["stdout"], connection)


@unittest.skipUnless(os.getenv("DOPPIO_OSWORLD_CONTRACT") == "1", "Requires the pinned release checkout")
class Adapter(unittest.TestCase):
    def test_pinned_provider_requests_only_loopback_mappings(self):
        root = release.CACHE / "OSWorld-V2"
        release.check_release(root, "054")
        script = textwrap.dedent("""
        import sys
        from pathlib import Path
        from unittest.mock import Mock,patch
        from desktop_env.providers.docker.provider import DockerProvider
        from docker.utils.utils import _convert_port_binding
        sys.path.insert(0,str(Path.cwd().parents[2]))
        from benchmark.osworld_docker import loopback_ports,PORTS
        with patch('desktop_env.providers.docker.provider.docker.from_env') as factory:
            p=DockerProvider(None)
            p._wait_for_vm_ready=Mock()
            run=factory.return_value.containers.run
            run.return_value.attrs={"NetworkSettings":{"Ports":{f"{k}/tcp":[{"HostIp":"127.0.0.1","HostPort":str(31000+i)}] for i,k in enumerate(PORTS)}}}
            with loopback_ports(p):
                p.start_emulator("inert",True,"Ubuntu")
            assert p.get_ip_address("inert")=="localhost:31000:31002:31001:31003"
            for mapping in run.call_args.kwargs["ports"].values():
                assert _convert_port_binding(mapping)=={"HostIp":"127.0.0.1","HostPort":""}
        """)
        subprocess.run([str(root / ".venv/bin/python"), "-c", script], cwd=root, check=True, timeout=60)
