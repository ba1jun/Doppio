"""Opt-in, headless TCG provider for the pinned Ubuntu guest on an ARM host."""

import hashlib
import http.client
import io
import os
import select
import shutil
import socket
import socketserver
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path

if __package__:
    from . import osworld_runtime
    from .osworld_docker import GUEST_SERVICES, PORTS
    from .osworld_guest import NAME, RESERVE
    from .osworld_release import CACHE
else:
    import osworld_runtime
    from osworld_docker import GUEST_SERVICES, PORTS
    from osworld_guest import NAME, RESERVE
    from osworld_release import CACHE

# usr/share/OVMF/edk2-x86_64-code.fd in the pinned Docker runtime.
FIRMWARE = CACHE / "runtime/edk2-x86_64-code.fd"
FIRMWARE_SHA256 = "2df617a6fd1bae41ec7c0e3bceca96c928a5a88d8dc198468d34733393ab2792"
FIRMWARE_LAYER = "e86b12a9a827203748c852cea6019d1edc132d80fca9f48c920aaa13e1acbcb8"
FIRMWARE_BYTES = 3_653_632
CPU = "Nehalem"
MAX_PNG = 16 * 1024 * 1024
# Logical size of the verified image and largest requested 2.1 guest volume.
BASE_GIB = 50
MAX_GIB = 80


def executable():
    program = shutil.which(os.environ.get("OSWORLD_QEMU", "qemu-system-x86_64"))
    if not program:
        raise ValueError("Install qemu-system-x86_64 or set OSWORLD_QEMU to its executable path")
    return str(Path(program).resolve())


def verify_firmware():
    if (
        not FIRMWARE.is_file()
        or FIRMWARE.is_symlink()
        or FIRMWARE.stat().st_size != FIRMWARE_BYTES
        or hashlib.sha256(FIRMWARE.read_bytes()).hexdigest() != FIRMWARE_SHA256
    ):
        raise ValueError("Missing or incorrect OSWorld UEFI firmware. See docs/osworld.md.")


def provision_firmware():
    """Read only the pinned firmware member. Never extract an arbitrary archive tree."""
    if FIRMWARE.exists() or FIRMWARE.is_symlink():
        verify_firmware()
        return
    blob = FIRMWARE.parent / "oci/blobs/sha256" / FIRMWARE_LAYER
    if blob.is_file() and not blob.is_symlink():
        data = blob.read_bytes()
    else:
        data = osworld_runtime.request(
            f"{osworld_runtime.REGISTRY}/blobs/sha256:{FIRMWARE_LAYER}", osworld_runtime.public_headers()
        )
    if hashlib.sha256(data).hexdigest() != FIRMWARE_LAYER:
        raise ValueError("OSWorld UEFI layer digest mismatch")
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        member = archive.getmember("usr/share/OVMF/edk2-x86_64-code.fd")
        if not member.isfile() or member.size != FIRMWARE_BYTES:
            raise ValueError("Unexpected OSWorld firmware member")
        firmware = archive.extractfile(member).read()
    if hashlib.sha256(firmware).hexdigest() != FIRMWARE_SHA256:
        raise ValueError("OSWorld UEFI image digest mismatch")
    FIRMWARE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with FIRMWARE.open("xb") as stream:
        stream.write(firmware)


def check_program(program, env, prefix):
    # A binary on PATH can still fail to load its shared libraries. Probe it
    # under the same clean environment used at boot, without opening a disk.
    try:
        version = subprocess.run(
            [program, "--version"],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("Cannot run native QEMU. Check its executable and libraries.") from None
    if version.returncode or not version.stdout.startswith(prefix):
        raise ValueError("Native QEMU version check failed. Check its executable and libraries.")


def image_program(folder):
    program = shutil.which(os.environ.get("OSWORLD_QEMU_IMG", "qemu-img"))
    if not program:
        raise ValueError("Install qemu-img or set OSWORLD_QEMU_IMG to prepare a larger guest")
    env = {"PATH": "/usr/bin:/bin", "LANG": "C", "TMPDIR": str(folder)}
    if sys.platform == "darwin" and os.getenv("OSWORLD_QEMU_IMG_LIBRARY_PATH"):
        env["DYLD_LIBRARY_PATH"] = os.environ["OSWORLD_QEMU_IMG_LIBRARY_PATH"]
    return str(Path(program).resolve()), env


def validate_runtime(sizes=()):
    program = executable()
    verify_firmware()
    check_program(
        program, {"PATH": "/usr/bin:/bin", "LANG": "C", "TMPDIR": "/tmp"}, b"QEMU emulator version "
    )
    if any(not BASE_GIB <= s <= MAX_GIB for s in sizes):
        raise ValueError("Unsupported native guest volume size")
    if any(s > BASE_GIB for s in sizes):
        check_program(*image_program("/tmp"), b"qemu-img version ")
    return program


def sized_disk(disk, folder, size):
    """Grow only a new sparse backing overlay inside the private guest lifetime."""
    if size is None or (type(size) is int and size == BASE_GIB):
        return disk
    if type(size) is not int or not BASE_GIB < size <= MAX_GIB:
        raise ValueError("Unsupported guest disk size")
    program, env = image_program(folder)
    overlay = folder / "volume.qcow2"
    if overlay.exists() or overlay.is_symlink() or disk.is_symlink() or not disk.is_absolute():
        raise ValueError("Expected a new overlay and a verified absolute guest disk")
    result = subprocess.run(
        [
            program,
            "create",
            "-q",
            "-f",
            "qcow2",
            "-F",
            "qcow2",
            "-b",
            str(disk),
            str(overlay),
            f"{size}G",
        ],
        cwd=folder,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=30,
    )
    if result.returncode or overlay.is_symlink() or not overlay.is_file():
        raise RuntimeError("Could not create private QEMU guest volume")
    return overlay


@contextmanager
def exclusive_guest(folder):
    """Hold one native slot through process and service cleanup, including boot failures."""
    import fcntl

    with (folder / "native-guest.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("A native guest is already using this release") from None
        yield


def command(program, disk, folder):
    # QEMU parses a '-' in a Unix socket name as the start of the guest address.
    if any(c in str(folder) for c in ",:-") or not folder.is_absolute():
        raise ValueError("Unsafe QEMU socket directory")
    forwards = ",".join(f"hostfwd=unix:{folder}/{p}-20.20.20.21:{p}" for p in GUEST_SERVICES)
    network = (
        "user,id=hostnet0,restrict=on,host=20.20.20.1,net=20.20.20.0/24,"
        f"dhcpstart=20.20.20.21,hostname=QEMU,{forwards}"
    )
    # No host shares, input, display, audio, VNC, monitor, SSH or public listener.
    return [
        program,
        "-nodefaults",
        "-no-user-config",
        "-no-reboot",
        "-display",
        "none",
        "-monitor",
        "none",
        "-audio",
        "none",
        "-machine",
        "q35,smm=off,vmport=off,hpet=off",
        "-accel",
        "tcg,thread=multi",
        "-cpu",
        CPU,
        "-smp",
        "4,sockets=1,cores=4,threads=1",
        "-m",
        "4G",
        "-device",
        "virtio-vga",
        "-device",
        "qemu-xhci,id=xhci",
        "-device",
        "usb-tablet",
        "-device",
        "virtio-rng-pci",
        "-device",
        "virtio-balloon-pci",
        "-device",
        "virtio-scsi-pci,id=scsi0",
        "-drive",
        f"file={str(disk).replace(',', ',,')},format=qcow2,if=none,id=boot,snapshot=on",
        "-device",
        "scsi-hd,drive=boot,bus=scsi0.0,bootindex=1",
        "-drive",
        f"if=pflash,file={str(FIRMWARE).replace(',', ',,')},format=raw,snapshot=on",
        "-netdev",
        network,
        "-device",
        "virtio-net-pci,romfile=,netdev=hostnet0,id=net0",
    ]


@contextmanager
def guest_port(folder, port):
    """Keep the TCP listener for the controller even if the guest exits unexpectedly."""
    if port not in PORTS:
        raise ValueError("Unknown guest service")

    class Relay(socketserver.BaseRequestHandler):
        def handle(self):
            # The upstream interface needs a VNC number. Reject those connections.
            if port not in GUEST_SERVICES:
                return
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as guest:
                try:
                    guest.settimeout(30)
                    guest.connect(str(folder / str(port)))
                    self.request.settimeout(30)
                    peers = {guest: self.request, self.request: guest}
                    while ready := select.select(list(peers), [], [], 300)[0]:
                        for source in ready:
                            data = source.recv(65536)
                            if not data:
                                return
                            peers[source].sendall(data)
                except OSError:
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


def stop(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


class IsolatedQemu:
    def __init__(self, root):
        self.disk = root / "docker_vm_data" / NAME
        self.volume_size = None
        self.resources = ExitStack()
        self.ports = {}

    def start_emulator(self, path_to_vm, headless, os_type):
        if (
            self.ports
            or not headless
            or os_type != "Ubuntu"
            or Path(path_to_vm).absolute() != self.disk
            or self.disk.is_symlink()
        ):
            raise ValueError("Expected the prepared, headless Ubuntu guest")
        program = validate_runtime()
        with ExitStack() as stack:
            stack.enter_context(exclusive_guest(self.disk.parent))
            # QEMU uses this private directory for both write overlays and sockets.
            folder = Path(stack.enter_context(tempfile.TemporaryDirectory(dir="/tmp", prefix="osworld")))
            if shutil.disk_usage(folder).free < RESERVE:
                raise OSError("Stopped to protect the guest free-space reserve")
            disk = sized_disk(self.disk, folder, self.volume_size)
            process = subprocess.Popen(
                command(program, disk, folder),
                cwd=folder,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                env={"PATH": "/usr/bin:/bin", "TMPDIR": str(folder), "LANG": "C"},
            )
            stack.callback(stop, process)
            deadline = time.monotonic() + 15
            while not all((folder / str(p)).is_socket() for p in GUEST_SERVICES):
                if process.poll() is not None or time.monotonic() >= deadline:
                    raise RuntimeError("Native QEMU failed to bind its private service sockets")
                time.sleep(0.1)
            self.ports = {p: stack.enter_context(guest_port(folder, p)) for p in PORTS}
            self.resources = stack.pop_all()

    def get_ip_address(self, path_to_vm):
        return "127.0.0.1:" + ":".join(str(self.ports[p]) for p in (5000, 9222, 8006, 8080))

    def screenshot(self):
        # The upstream 10-second read timeout can elapse while TCG encodes a
        # full-color desktop. Keep its exact endpoint, dimensions and PNG bytes.
        try:
            with closing(http.client.HTTPConnection("127.0.0.1", self.ports[5000], timeout=45)) as conn:
                conn.request("GET", "/screenshot")
                with conn.getresponse() as response:
                    if response.status != 200:
                        return None
                    data = response.read(MAX_PNG + 1)
            if len(data) <= MAX_PNG and data.startswith(b"\x89PNG\r\n\x1a\n"):
                return data
        except (OSError, http.client.HTTPException):
            pass
        return None

    def stop_emulator(self, path_to_vm):
        self.resources.close()
        self.ports.clear()

    def revert_to_snapshot(self, path_to_vm, snapshot_name):
        self.stop_emulator(path_to_vm)

    def prepare_volume(self, path_to_vm, volume_size, os_type):
        if (
            self.ports
            or os_type != "Ubuntu"
            or Path(path_to_vm).absolute() != self.disk
            or type(volume_size) is not int
            or not BASE_GIB <= volume_size <= MAX_GIB
        ):
            raise ValueError("Expected the prepared Ubuntu guest and a supported volume size")
        self.volume_size = volume_size

    def finalize_volume(
        self, path_to_vm, volume_size, os_type, controller, setup_controller, client_password
    ):
        if (
            not self.ports
            or os_type != "Ubuntu"
            or Path(path_to_vm).absolute() != self.disk
            or not self.volume_size
            or volume_size != self.volume_size
        ):
            raise ValueError("Guest volume does not match its preparation")
        from desktop_env.providers.volume import expand_guest_volume

        # The release checks the mounted root filesystem via the guest API.
        # Never attempt to mount the disk or run partition commands on the host.
        expand_guest_volume(
            os_type=os_type,
            controller=controller,
            setup_controller=setup_controller,
            client_password=client_password,
            expected_size_gb=volume_size,
        )


@contextmanager
def provider_for_guest(root):
    """Use the upstream Docker disk manager and clean-boot semantics with a native emulator."""
    from desktop_env.providers.docker import provider

    original = provider.DockerProvider
    provider.DockerProvider = lambda region: IsolatedQemu(root)
    try:
        yield
    finally:
        provider.DockerProvider = original


if __name__ == "__main__":
    if sys.argv[1:] != ["--firmware"]:
        sys.exit("Usage: python benchmark/osworld_qemu.py --firmware")
    try:
        provision_firmware()
        print("Verified the release UEFI firmware. No guest launched.")
    except (OSError, RuntimeError, ValueError) as error:
        sys.exit(str(error))
