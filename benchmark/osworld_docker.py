"""Docker runtime adaptation for the pinned OSWorld 2.1 provider."""

import re
import socketserver
import subprocess
import threading
from contextlib import ExitStack, contextmanager
from functools import partial
from types import SimpleNamespace

if __package__:
    from .osworld_runtime import IMAGE
else:
    from osworld_runtime import IMAGE

# Upstream uses these four internal ports and exposes localhost to the controller.
PORTS = {5000: "server_port", 8006: "vnc_port", 9222: "chromium_port", 8080: "vlc_port"}
GUEST_SERVICES = (5000, 9222, 8080)


def isolated_runtime(client, disk):
    """Keep the host-to-guest control path, disable new guest-to-network connections."""
    # The pinned runtime's normal user network enables outbound traffic and SSH/RDP
    # forwarding. Replace that network with a restricted QEMU user network.
    # Keep the image's normal DHCP address and explicit forwarding targets.
    forwards = ",".join(f"hostfwd=tcp::{p}-20.20.20.21:{p}" for p in GUEST_SERVICES)
    network = (
        "-netdev user,id=hostnet0,restrict=on,host=20.20.20.1,net=20.20.20.0/24,"
        f"dhcpstart=20.20.20.21,hostname=QEMU,{forwards} "
        "-device virtio-net-pci,romfile=,netdev=hostnet0,id=net0"
    )

    def run(image, **kwargs):
        if image != IMAGE or kwargs["volumes"] != {str(disk): {"bind": "/System.qcow2", "mode": "ro"}}:
            raise ValueError("Expected the pinned runtime and one read-only guest disk")
        if kwargs.pop("ports") != dict.fromkeys(PORTS, ("127.0.0.1", None)):
            raise ValueError("Expected loopback-only Docker port bindings")
        kwargs.pop("cap_add")
        # Disable browser VNC, preserving the pinned runtime's CPU and VGA defaults.
        kwargs["environment"] = dict(
            kwargs["environment"], NETWORK="N", ARGUMENTS=network, DISPLAY="disabled"
        )
        container = client.containers.run(
            image,
            platform="linux/amd64",
            network_mode="none",
            labels={"doppio.osworld": "isolated"},
            **kwargs,
        )
        # The image declares an anonymous /storage volume for guest writes.
        # Dispose of it with this container. The read-only base is a bind mount.
        container.remove = partial(container.remove, v=True)
        return container

    return SimpleNamespace(containers=SimpleNamespace(run=run))


@contextmanager
def private_port(container_id, internal):
    """Relay one upstream loopback connection to the exact VM, never to the host desktop."""
    if internal not in PORTS or not re.fullmatch("[a-f0-9]{64}", container_id):
        raise ValueError("Unrecognized OSWorld container or port")

    class Relay(socketserver.BaseRequestHandler):
        def handle(self):
            # The upstream provider requires a VNC port number even when
            # remote viewing is disabled. Refuse connections to that listener.
            if internal not in GUEST_SERVICES:
                return
            # The Docker CLI carries binary HTTP traffic on stdin/stdout. Only
            # fixed port numbers and the disposable container ID enter argv.
            try:
                subprocess.run(
                    ["docker", "exec", "-i", container_id, "nc", "-N", "127.0.0.1", str(internal)],
                    stdin=self.request,
                    stdout=self.request,
                    stderr=subprocess.DEVNULL,
                    timeout=300,
                )
            except (OSError, subprocess.TimeoutExpired):
                return

    with socketserver.ThreadingTCPServer(("127.0.0.1", 0), Relay) as server:
        server.daemon_threads = True
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            yield server.server_address[1]
        finally:
            server.shutdown()
            thread.join()


def resolve_bindings(container):
    container.reload()
    bindings = container.attrs["NetworkSettings"]["Ports"]
    ports = {}
    for internal, field in PORTS.items():
        entries = bindings.get(f"{internal}/tcp")
        if not entries or len(entries) != 1 or entries[0].get("HostIp") != "127.0.0.1":
            raise RuntimeError("Expected exactly one loopback binding per OSWorld guest port")
        ports[field] = int(entries[0]["HostPort"])
    if len(set(ports.values())) != len(PORTS) or any(not 0 < port <= 65535 for port in ports.values()):
        raise RuntimeError("Invalid OSWorld guest port")
    return ports


@contextmanager
def loopback_ports(provider, *, isolated_disk=None):
    """Use Docker's ephemeral host ports instead of enumerating other processes' sockets.

    The pinned provider asks for four mappings, starts the container, then calls
    its readiness method. Resolve ports immediately before that call. For an
    isolated VM keep the context open until the guest is closed.
    """
    allocate = provider._get_available_port
    ready = provider._wait_for_vm_ready
    client = provider.client
    connections = ExitStack()

    def mapping(internal):
        if internal not in PORTS:
            raise ValueError("Unrecognized OSWorld port")
        return ("127.0.0.1", None)

    def wait(*args, **kwargs):
        if isolated_disk is None:
            bindings = resolve_bindings(provider.container)
        else:
            container = provider.container
            container.reload()
            if container.attrs["HostConfig"]["NetworkMode"] != "none" or any(
                (container.ports or {}).values()
            ):
                raise RuntimeError("Expected a disconnected guest with no published Docker ports")
            bindings = {
                field: connections.enter_context(private_port(container.id, internal))
                for internal, field in PORTS.items()
            }
        for field, port in bindings.items():
            setattr(provider, field, port)
        return ready(*args, **kwargs)

    provider._get_available_port = mapping
    provider._wait_for_vm_ready = wait
    try:
        if isolated_disk is not None:
            provider.client = isolated_runtime(client, isolated_disk)
        yield
    finally:
        provider.client = client
        provider._get_available_port = allocate
        provider._wait_for_vm_ready = ready
        connections.close()
