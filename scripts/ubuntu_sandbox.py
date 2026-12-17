"""Opt-in Ubuntu 24.04 repair for the packaged Bubblewrap sandbox."""

import hashlib
import os
from pathlib import Path
import pwd
import shutil
import stat
import subprocess
import sys
import tempfile

from connector import require
from service import CLEAN

DIRECTORY = Path("/etc/apparmor.d")
PROFILE = "bwrap-userns-restrict"
EXTRA = Path("usr/share/apparmor/extra-profiles") / PROFILE
ACTIVE = Path("/sys/kernel/security/apparmor/profiles")
RESTRICTED = Path("/proc/sys/kernel/apparmor_restrict_unprivileged_userns")
# Ubuntu noble-updates, apparmor-profiles 4.0.1really4.0.1-0ubuntu0.24.04.9.
PROFILE_SHA256 = "11d39094f044f0cda0febb3ad517b830301da6b2ce929664af09ee9e4dd264f9"


def applicable():
    try:
        lines = Path("/etc/os-release").read_text().splitlines()
        values = {k: v.strip('"') for k, v in (s.split("=", 1) for s in lines if "=" in s)}
        return (
            values.get("ID") == "ubuntu"
            and values.get("VERSION_ID") == "24.04"
            and RESTRICTED.read_text().strip() == "1"
            and Path("/sys/module/apparmor/parameters/enabled").read_text().strip() == "Y"
        )
    except OSError:
        return False


def check_policy():
    require(
        applicable(), "The optional repair supports Ubuntu 24.04 with AppArmor user namespace restrictions."
    )
    require(
        DIRECTORY.resolve() == DIRECTORY
        and DIRECTORY.stat().st_uid == 0
        and not DIRECTORY.stat().st_mode & 0o022
        and shutil.which("apparmor_parser"),
        "Expected the system AppArmor parser and root-owned policy directory.",
    )
    for name in (
        PROFILE,
        "disable/" + PROFILE,
        "local/" + PROFILE,
        "local/unpriv_bwrap",
        "force-complain/" + PROFILE,
    ):
        path = DIRECTORY / name
        require(
            not path.exists() and not path.is_symlink(),
            "Existing Bubblewrap policy. Ask the administrator to review it.",
        )
    require(ACTIVE.is_file(), "Cannot check the active AppArmor profiles.")
    for line in ACTIVE.read_text().splitlines():
        require(
            line.partition(" ")[0] not in ("bwrap", "unpriv_bwrap", "/usr/bin/bwrap"),
            "Bubblewrap already has an active AppArmor policy.",
        )


def profile_bytes(path):
    require(
        path.is_file() and not path.is_symlink() and path.stat().st_size <= 8192,
        "Missing or unexpected Bubblewrap profile.",
    )
    data = path.read_bytes()
    require(
        hashlib.sha256(data).hexdigest() == PROFILE_SHA256,
        "Ubuntu profile changed. Review it before proceeding.",
    )
    return data


def fetch_profile():
    """Download a package as _apt without installing its unrelated profiles."""
    account = pwd.getpwnam("_apt")
    require(account.pw_uid != 0 and account.pw_gid != 0, "Expected an unprivileged APT user.")
    with tempfile.TemporaryDirectory(prefix="dots-apt-", dir="/var/tmp") as tmp:
        os.chown(tmp, account.pw_uid, account.pw_gid)
        opts = dict(
            cwd=tmp,
            user=account.pw_uid,
            group=account.pw_gid,
            extra_groups=[],
            env=CLEAN,
            check=True,
            stdin=subprocess.DEVNULL,
        )
        subprocess.run(["apt-get", "download", "apparmor-profiles"], **opts)
        files = list(Path(tmp).glob("apparmor-profiles_*_all.deb"))
        require(len(files) == 1, "Could not locate Ubuntu's apparmor-profiles package.")
        subprocess.run(["dpkg-deb", "--extract", str(files[0]), "package"], **opts)
        return profile_bytes(Path(tmp) / "package" / EXTRA)


def packages():
    binary = Path("/usr/bin/bwrap")
    local = Path("/") / EXTRA
    if not binary.is_file() or not local.is_file():
        subprocess.run(["apt-get", "update"], env=CLEAN, check=True, stdin=subprocess.DEVNULL)
    data = profile_bytes(local) if local.is_file() else fetch_profile()
    if not binary.is_file():
        subprocess.run(
            [
                "apt-get",
                "install",
                "-y",
                "--no-upgrade",
                "--no-remove",
                "--no-install-recommends",
                "bubblewrap",
            ],
            env=CLEAN,
            check=True,
            stdin=subprocess.DEVNULL,
        )
    info = binary.stat()
    require(
        not binary.is_symlink()
        and stat.S_ISREG(info.st_mode)
        and info.st_uid == 0
        and not info.st_mode & 0o6022
        and os.access(binary, os.X_OK)
        and subprocess.check_output(["dpkg-query", "-S", str(binary)], env=CLEAN, text=True).strip()
        == "bubblewrap: /usr/bin/bwrap",
        "Expected Ubuntu's ordinary /usr/bin/bwrap.",
    )
    return data


def activate(data, probe):
    check_policy()
    target = DIRECTORY / PROFILE
    # AppArmor ignores hidden files on boot. Publish the exact tested bytes only after success.
    with tempfile.NamedTemporaryFile(prefix=".dots-", dir=DIRECTORY) as staged:
        staged.write(data)
        staged.flush()
        os.fchmod(staged.fileno(), 0o644)
        os.fsync(staged.fileno())
        subprocess.run(["apparmor_parser", "-a", "-K", staged.name], env=CLEAN, check=True)
        try:
            require(probe(), "Sandbox still unavailable. Leaving the original policy in place.")
            os.link(staged.name, target)
        except BaseException:
            subprocess.run(["apparmor_parser", "-R", "-K", staged.name], env=CLEAN, check=True)
            raise
    print(f"Sandbox passed. Saved {target}. The global namespace restriction remains enabled.")


def repair(probe):
    require(
        all(s.isatty() for s in (sys.stdin, sys.stdout, sys.stderr)),
        "Use a private terminal for Ubuntu setup.",
    )
    check_policy()
    print(
        "Ubuntu 24.04 restricted the Codex sandbox. This optional change affects every user of /usr/bin/bwrap."
    )
    print("APT may refresh its indexes, download apparmor-profiles and install bubblewrap.")
    print("Only Ubuntu's verified Bubblewrap profile will be loaded and saved under /etc/apparmor.d.")
    print("The package stays installed if the test fails. To leave this host unchanged, cancel now.")
    require(
        input("Type UBUNTU to apply the host-wide Bubblewrap policy: ") == "UBUNTU", "Ubuntu setup canceled."
    )
    activate(packages(), probe)
