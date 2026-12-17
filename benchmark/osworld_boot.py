"""Boot the pinned VM on a disposable internal Docker network. No task or inference."""

import json
import os
import shutil
import struct
import sys
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

if __package__:
    from . import osworld_guest as guest
    from . import osworld_release as release
    from . import osworld_runtime
else:
    import osworld_guest as guest
    import osworld_release as release
    import osworld_runtime


def poll(provider, timeout=300):
    begin = time.monotonic()
    last = -1
    while time.monotonic() - begin < timeout:
        elapsed = int(time.monotonic() - begin)
        if elapsed // 30 != last:
            last = elapsed // 30
            provider.container.reload()
            status = provider.container.status
            print(f"Guest startup {elapsed}s · {status}", flush=True)
            if status != "running":
                print("Container exit", provider.container.attrs["State"]["ExitCode"])
                raise RuntimeError("Container stopped before the guest API became available")
            if shutil.disk_usage(release.CACHE).free < guest.RESERVE:
                raise RuntimeError("Stopped to protect the free-space reserve")
        response = provider.container.exec_run(
            [
                "wget",
                "--tries=1",
                "--no-proxy",
                "--timeout=5",
                "--max-redirect=0",
                "-q",
                "-O",
                "-",
                "http://127.0.0.1:5000/screenshot",
            ]
        )
        header = response.output[:24]
        if (
            response.exit_code == 0
            and len(header) == 24
            and header.startswith(bytes.fromhex("89504e470d0a1a0a"))
        ):
            print(
                "Screenshot API ready, PNG dimensions",
                struct.unpack(">II", header[16:]),
                "in",
                int(time.monotonic() - begin),
                "seconds",
            )
            return True
        time.sleep(3)
    raise TimeoutError("Guest API did not become ready in the allotted time")


def main():
    root = Path(os.getenv("OSWORLD_ROOT", release.CACHE / "OSWorld-V2")).expanduser().resolve()
    release.check_release(root, "all")
    guest.sync(root, 4)
    osworld_runtime.provision()
    sys.path.insert(0, str(root))
    from desktop_env.providers.docker.provider import DockerProvider

    provider = DockerProvider(None)
    client = provider.client
    name = "doppio-guest-check-" + uuid.uuid4().hex[:10]
    manifest = json.loads((root / "benchmark_releases" / f"{release.RELEASE}.json").read_bytes())
    pin = manifest["provider_images"]["docker"]["ubuntu"]["runtime_image"]
    client.images.get(pin)
    network = client.networks.create(name, driver="bridge", internal=True, labels={"doppio.check": name})
    network.reload()
    disk = root / "docker_vm_data" / guest.NAME
    launched = []
    try:
        if network.attrs["Internal"] is not True:
            raise RuntimeError("Expected a private Docker network")

        def run(image, **kwargs):
            if image != pin or kwargs["volumes"] != {str(disk): {"bind": "/System.qcow2", "mode": "ro"}}:
                raise ValueError("Expected the exact pinned runtime and a read-only guest disk")
            # The check stays inside the network namespace. It needs no published
            # Docker ports or NET_ADMIN capability.
            kwargs.pop("ports")
            kwargs.pop("cap_add")
            kwargs["environment"].update(NETWORK="user", USER_PORTS="5000")
            container = client.containers.run(
                image,
                **kwargs,
                platform="linux/amd64",
                network=network.name,
                name=name,
                labels={"doppio.check": name},
            )
            launched.append(container)
            return container

        provider.client = SimpleNamespace(containers=SimpleNamespace(run=run))
        provider._wait_for_vm_ready = lambda: poll(provider)
        provider._get_available_port = lambda internal: internal
        provider.start_emulator(str(disk), True, "Ubuntu")
        print("Boot and screenshot check passed. No input or evaluator was invoked.")
    finally:
        try:
            for container in launched:
                from docker.errors import NotFound

                try:
                    container.remove(force=True, v=True)
                except NotFound:
                    pass
        finally:
            network.remove()
            client.close()
            print("Disposed of the isolated boot-check network and container.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        if type(exc) in (RuntimeError, TimeoutError, ValueError):
            print(type(exc).__name__, str(exc))
        else:
            print("Guest readiness failed", type(exc).__name__)
        sys.exit(1)
