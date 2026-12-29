"""Run a clean Git revision under QEMU without sharing the host network, accounts or files."""

import argparse
import base64
import hashlib
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import release

ROOT = Path(__file__).resolve().parents[2]
BUILD = "20261209-2687"
DEBIAN = "https://cloud.debian.org/images/cloud/trixie/" + BUILD
# The official SHA512SUMS in the dated directory lists both genericcloud images.
IMAGES = {
    "amd64": (
        343736320,
        "5edd7292735159fc16780bd3a4316e35a3efd1cfd0bf4f8696ebb59142c764d7"
        "93a4b274bbae704c7cf63b8de8dc8bff03ac8ec2c4f6e1d5e7bd0d13607afb9b",
    ),
    "arm64": (
        337117184,
        "ecb250c842fa90a6053f0c7c6967e114337b49cd293d5cca2bf2ae2944de706b"
        "18d7f2f32f7b8ed54fb73357c14609c8dea4314f5a0c79b5cf6835bcf72a4911",
    ),
}
# Loopback has no device link. Only wait for a network if there is an actual
# NIC in this guest. Use a drop-in so the distribution's unit remains intact.
NETWORK_CONDITION = b"[Unit]\nConditionPathExistsGlob=/sys/class/net/*/device\n"
OFFLINE_NETWORK = (
    "-nic",
    "none",
    "-smbios",
    "type=11,value=io.systemd.credential.binary:"
    "systemd.unit-dropin.systemd-networkd-wait-online.service="
    + base64.b64encode(NETWORK_CONDITION).decode("ascii"),
)
CLOUD = """#cloud-config
power_state:
  mode: poweroff
  delay: now
  timeout: 1800
ssh_genkeytypes: [ed25519]
ssh_quiet_keygen: true
ssh: {emit_keys_to_console: false}
disable_root: true
runcmd:
  - |
    set -eu
    trap 'rc=$?; echo ===TEST-DONE:$rc===' EXIT
    echo ===TEST-BEGIN===
    read -r uptime idle < /proc/uptime
    unit=systemd-networkd-wait-online.service
    state=$(systemctl show -p LoadState --value "$unit")
    condition=$(systemctl show -p ConditionResult --value "$unit")
    echo "===TEST-BOOT: uptime=$uptime wait-online=$state condition=$condition==="
    test "$state" != bad-setting
    mkdir /srv/media /srv/release
    mount -o ro LABEL=cidata /srv/media
    cd /srv/release
    tar xf /srv/media/source.tar
    runuser -u debian -- ./scripts/check.sh
    runuser -u debian -- ./setup.sh check
    if ./setup.sh prepare --archive README.md >/run/negative-check 2>&1; then exit 1; fi
    grep -q 'Pinned size or SHA-256 mismatch' /run/negative-check
    test ! -e /opt/dots-headless-computer
    if getent passwd dots-auth; then exit 1; fi
    echo "PASS  Invalid download creates no accounts or installation."
    ./tests/linux/ssh.sh --disposable /srv/media/package.tar.gz
    ./setup.sh prepare
    ./setup.sh status
    /opt/dots-headless-computer/setup.sh status
    /opt/dots-headless-computer/setup.sh prepare
    if /opt/dots-headless-computer/setup.sh >/run/negative-check 2>&1; then exit 1; fi
    grep -q 'Use a private terminal' /run/negative-check
    echo "PASS  The owner handoff refused noninteractive input."
    ./setup.sh unkernel
    ./setup.sh unkernel
    test "$(systemctl is-enabled dots-headless-computer.service)" = disabled
    test "$(systemctl is-active dots-headless-computer.service)" = inactive
    /usr/bin/python3 -uISB tests/linux/verify.py --disposable
    runuser -u debian -- ./tests/linux/transport.sh
    test ! -f /var/lib/dots-auth/.codex/auth.json
    test ! -f /etc/dots-headless-computer/config.json
    echo "PASS  Owner login remains absent."
"""


def fetch(path, url, size, wanted, cache):
    name = url.rsplit("/", 1)[1]
    if cache:
        source = cache / name
        if not source.is_file() or source.is_symlink() or source.stat().st_size != size:
            raise SystemExit("Missing or invalid cached file " + name)
        shutil.copyfile(source, path)
    else:
        print("Downloading", name, flush=True)
        subprocess.run(
            [
                "curl",
                "-q",
                "--fail",
                "--silent",
                "--show-error",
                "--location",
                "--proto",
                "=https",
                "--proto-redir",
                "=https",
                "--max-time",
                "600",
                "--max-filesize",
                str(size),
                "--output",
                str(path),
                url,
            ],
            check=True,
        )
    hashed = hashlib.sha512() if len(wanted) == 128 else hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            hashed.update(chunk)
    if path.stat().st_size != size or hashed.hexdigest() != wanted:
        raise SystemExit("Unexpected size or checksum for " + name)


def image_directory():
    """Large snapshots can exhaust a memory-limited runner when /tmp is tmpfs."""
    location = Path(os.environ.get("TMPDIR") or "/var/tmp").resolve()
    if not location.is_dir() or not os.access(location, os.W_OK | os.X_OK):
        raise SystemExit("Set TMPDIR to a writable disk directory for the VM images.")
    if shutil.disk_usage(location).free < 2 * 1024**3:
        raise SystemExit("Set TMPDIR to a disk directory with at least 2 GiB free.")
    return location


def machine_options(arch, kvm):
    if kvm:
        if arch != "amd64" or platform.machine() != "x86_64":
            raise SystemExit("--kvm requires an AMD64 guest and x86-64 Linux host.")
        if not Path("/dev/kvm").is_char_device() or not os.access("/dev/kvm", os.R_OK | os.W_OK):
            raise SystemExit("No access to /dev/kvm. Omit --kvm to use software emulation.")
        return ["-machine", "pc", "-cpu", "host", "-accel", "kvm"]
    args = ["-machine", "pc", "-cpu", "max"]
    if arch == "arm64":
        bios = Path("/usr/share/qemu-efi-aarch64/QEMU_EFI.fd")
        if not bios.is_file():
            raise SystemExit("Install qemu-efi-aarch64 before the ARM64 test.")
        args = ["-machine", "virt", "-cpu", "cortex-a72", "-bios", str(bios)]
    return [*args, "-accel", "tcg,tb-size=96"]


def test_vm(tmp, arch, cache, kvm=False):
    cpu = "x86_64" if arch == "amd64" else "aarch64"
    qemu = "qemu-system-" + cpu
    for tool in [qemu, "genisoimage", "git", *([] if cache else ["curl"])]:
        if not shutil.which(tool):
            raise SystemExit(f"Missing {tool}. See docs/verification.md.")
    args = machine_options(arch, kvm)
    if subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT):
        raise SystemExit("Use a clean checkout. Only committed files enter the test VM.")
    if (
        Path(
            subprocess.check_output(["git", "rev-parse", "--show-toplevel"], cwd=ROOT, text=True).strip()
        ).resolve()
        != ROOT
    ):
        raise SystemExit("Use the project's own Git repository.")
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    print("Testing", commit, "on Debian", arch, flush=True)
    media = tmp / "cidata"
    media.mkdir()
    subprocess.run(
        ["git", "archive", "--format=tar", "-o", str(media / "source.tar"), commit], cwd=ROOT, check=True
    )
    image = f"debian-13-genericcloud-{arch}-{BUILD}.qcow2"
    fetch(tmp / "base.qcow2", DEBIAN + "/" + image, *IMAGES[arch], cache)
    package = release.PACKAGES[cpu]
    url = f"{release.RELEASE}/codex-package-{cpu}-unknown-linux-musl.tar.gz"
    fetch(media / "package.tar.gz", url, package.size, package.digest, cache)
    (media / "user-data").write_text(CLOUD)
    (media / "meta-data").write_text("instance-id: dots-vm-test\nlocal-hostname: dots-test\n")
    (media / "network-config").write_text("version: 2\nethernets: {}\n")
    subprocess.run(
        ["genisoimage", "-quiet", "-output", "disk.iso", "-volid", "cidata", "-joliet", "-rock", "cidata"],
        cwd=tmp,
        check=True,
    )
    print("Starting the disposable guest with", "KVM" if kvm else "TCG", flush=True)
    print("After the VM shuts down, the results will appear here.", flush=True)
    result = subprocess.run(
        [
            qemu,
            *args,
            "-smp",
            "2",
            "-m",
            "976",
            "-snapshot",
            "-drive",
            "file=base.qcow2,if=virtio,format=qcow2",
            "-drive",
            "file=disk.iso,if=virtio,format=raw,readonly=on",
            *OFFLINE_NETWORK,
            "-display",
            "none",
            "-monitor",
            "none",
            "-serial",
            "file:serial.log",
            "-no-reboot",
        ],
        env={"PATH": os.environ["PATH"], "TMPDIR": str(tmp)},
        stdin=subprocess.DEVNULL,
        cwd=tmp,
        timeout=2100,
    )
    if result.returncode == -9:
        print("QEMU was killed. Check the memory limit and use a disk-backed TMPDIR.", flush=True)
    log = (tmp / "serial.log").read_text(errors="replace").splitlines()
    output = [line.partition("]: ")[2] for line in log if "cloud-init[" in line and "]: " in line]
    success = result.returncode == 0 and [s for s in output if s.startswith("===TEST-DONE:")] == [
        "===TEST-DONE:0==="
    ]
    for i, line in enumerate(output):
        if line.startswith(("PASS  ", "Ran ", "FAIL", "ERROR", "SKIP  ", "Stopped:", "===TEST-")) or (
            not success and i >= len(output) - 18
        ):
            print("".join(c for c in line if c.isprintable())[:220])
    if not success:
        raise SystemExit("The guest did not complete successfully. See docs/verification.md.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("arch", nargs="?", choices=tuple(IMAGES), default="amd64")
    parser.add_argument("--cache", type=Path, help="Local directory with both pinned assets. No download.")
    parser.add_argument("--kvm", action="store_true", help="Use hardware acceleration on x86-64 Linux.")
    options = parser.parse_args()
    if os.getuid() == 0 or platform.system() != "Linux":
        raise SystemExit("Run as a regular Linux user, outside the test VM.")
    with tempfile.TemporaryDirectory(prefix="dots-vm-", dir=image_directory()) as work:
        test_vm(Path(work), options.arch, options.cache, options.kvm)
