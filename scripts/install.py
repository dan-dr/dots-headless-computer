#!/usr/bin/env python3
"""Check a Linux machine, prepare the software, then connect one existing dot."""

import argparse
import fcntl
import grp
import json
import os
from pathlib import Path
import pwd
import re
import resource
import shutil
import ssl
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error

sys.path.insert(0, str(Path(__file__).resolve().parent))
import connector
import proof as task_proof
import release
import smoke
import ubuntu_sandbox
from connector import require
from service import (
    AUTH,
    BASE,
    BINARY,
    CLEAN,
    CONFIG,
    PACKAGE,
    PYTHON,
    RUNTIME,
    UNIT,
    WORKER,
    WORKSPACE,
    dedicated,
    home,
    read_config,
    run_as,
)

HERE = Path(__file__).resolve().parent
UNIT_PATH = Path("/etc/systemd/system") / UNIT
SOURCES = (
    "connector.py",
    "discovery.py",
    "proof.py",
    "release.py",
    "service.py",
    "enroll.py",
    "smoke.py",
    "ubuntu_sandbox.py",
    "install.py",
)
STAMP = BASE / "installation.json"
HANDOFF = Path("/run/dots-headless-handoff.json")
SETUP = "sudo /opt/dots-headless-computer/setup.sh" if HERE == BASE else "sudo ./setup.sh"
ACCOUNT_NAMES = (AUTH, WORKER)


def preflight(persistent):
    arch = release.machine()
    require(sys.version_info >= (3, 9), "Python 3.9+ required")
    require(Path("/usr/bin/uname").is_file(), "Missing /usr/bin/uname")
    systemd = Path("/run/systemd/system").is_dir() and shutil.which("systemctl") is not None
    existing = BASE.exists() or CONFIG.parent.exists() or UNIT_PATH.exists()
    print(f"Linux {arch}, Python {sys.version.split()[0]}, Codex pin {release.VERSION}.", flush=True)
    print(
        "Systemd available." if systemd else "No running systemd. The local smoke test still works.",
        flush=True,
    )
    if existing:
        print("Existing installation detected. Setup will refuse a different layout or version.")
    if systemd and Path("/run/systemd/container").exists():
        print("Container detected. Setup requires effective systemd protections and a working sandbox.")
    if ubuntu_sandbox.applicable() and not (ubuntu_sandbox.DIRECTORY / ubuntu_sandbox.PROFILE).is_file():
        print("Ubuntu 24.04 may need its Bubblewrap profile. Setup tests this before sign-in.")
    missing = []
    if systemd:
        missing.extend(x for x in ("systemd-analyze", "useradd", "nologin") if not shutil.which(x))
    roots = ssl.get_default_verify_paths()
    if not roots.cafile and not roots.capath:
        missing.append("ca-certificates")
    if missing:
        print("Missing prerequisites: " + ", ".join(missing) + ". Try sudo ./setup.sh deps.")
    if persistent:
        require(systemd, "Persistence requires a systemd Linux host.")
        require(not missing, "Install the missing prerequisites first.")
    if not existing:
        check_space(Path("/opt") if Path("/opt").exists() else Path("/"))
    return systemd, missing


def check_space(path):
    require(
        shutil.disk_usage(path).free >= 650 * 1024**2,
        "Allow 650 MiB free for the verified download and extraction",
    )


def root_directory(path, mode):
    require(not path.is_symlink() and path.absolute() == path.resolve(), "Installation path is a symlink")
    path.mkdir(mode=mode, exist_ok=True)
    require(
        path.is_dir() and path.stat().st_uid == 0 and not path.stat().st_mode & 0o022,
        "Expected a trusted root-owned directory",
    )
    path.chmod(mode)


def write_system_file(path, data, mode, group=0):
    """Use a private temporary file and never replace an existing, different file."""
    require(not path.is_symlink(), "Refusing system file symlink")
    if path.exists():
        info = path.stat()
        require(
            path.is_file()
            and info.st_uid == 0
            and info.st_gid == group
            and stat.S_IMODE(info.st_mode) == mode
            and path.read_bytes() == data,
            "Installed files differ. Review the existing installation before making changes.",
        )
        return
    with tempfile.NamedTemporaryFile(dir=path.parent) as stage:
        stage.write(data)
        stage.flush()
        os.fchown(stage.fileno(), 0, group)
        os.fchmod(stage.fileno(), mode)
        os.fsync(stage.fileno())
        os.link(stage.name, path)


def find_account(name):
    try:
        pwd.getpwnam(name)
    except KeyError:
        try:
            grp.getgrnam(name)
        except KeyError:
            return False
    return True


PROTECTIONS = {
    "NoNewPrivileges": "yes",
    "PrivateTmp": "yes",
    "PrivateDevices": "yes",
    "ProtectHome": "yes",
    "ProtectSystem": "strict",
    "ProtectControlGroups": "yes",
    "ProtectKernelModules": "yes",
    "ProtectKernelTunables": "yes",
    "LockPersonality": "yes",
    "RestrictSUIDSGID": "yes",
    "KillMode": "mixed",
}


def check_unit():
    """Reject name collisions and confirm the protections the host actually applies."""
    properties = [
        "LoadState",
        "FragmentPath",
        "DropInPaths",
        "ActiveState",
        "UnitFileState",
        "NeedDaemonReload",
        *PROTECTIONS,
    ]
    data = subprocess.check_output(
        ["systemctl", "show", UNIT, "-p", ",".join(properties)],
        text=True,
        env=CLEAN,
    )
    fields = dict(line.split("=", 1) for line in data.splitlines() if "=" in line)
    for path in fields.get("DropInPaths", "").split():
        require(Path(path).parent.name == "service.d", "Review local service overrides before installing.")
    if STAMP.is_file() and UNIT_PATH.is_file():
        require(
            fields.get("FragmentPath") == str(UNIT_PATH)
            and fields.get("LoadState") == "loaded"
            and fields.get("NeedDaemonReload") == "no",
            "The installed systemd unit is unavailable or has been replaced.",
        )
        changed = [field for field, value in PROTECTIONS.items() if fields.get(field) != value]
        require(
            not changed,
            "Host overrides systemd protections: "
            + ", ".join(changed)
            + ". Use a full VM. Do not weaken the unit.",
        )
    else:
        require(
            fields.get("LoadState") == "not-found"
            and fields.get("ActiveState") == "inactive"
            and not fields.get("FragmentPath")
            and not fields.get("UnitFileState"),
            "An existing service uses this name. Refusing to replace it.",
        )


def verify_layout():
    require(
        BASE.parent.is_dir()
        and not BASE.parent.is_symlink()
        and BASE.parent.stat().st_uid == 0
        and not BASE.parent.stat().st_mode & 0o022,
        "Expected a root-owned /opt directory",
    )
    require(
        BASE.is_dir()
        and not BASE.is_symlink()
        and BASE.stat().st_uid == 0
        and not BASE.stat().st_mode & 0o022
        and STAMP.is_file()
        and not STAMP.is_symlink()
        and STAMP.stat().st_uid == 0
        and not STAMP.stat().st_mode & 0o022,
        "Unknown installation. Check docs/usage.md before changing it.",
    )
    record = json.loads(STAMP.read_text())
    require(
        record.get("layout") == 2 and record.get("version") == release.VERSION,
        "Existing layout or Codex pin differs. Do not enroll again.",
    )
    for name in ACCOUNT_NAMES:
        profile = dedicated(name)
        require(record.get(name) == profile.pw_uid, "Service account changed")
    require(record[AUTH] != record[WORKER], "Service UIDs must differ")


def check_new_layout():
    for target in (BASE, CONFIG.parent, UNIT_PATH, *(home(u) for u in ACCOUNT_NAMES)):
        require(
            not target.exists() and not target.is_symlink(),
            "Existing files or installation found. Refusing to take ownership.",
        )
    require(
        not any(find_account(name) for name in ACCOUNT_NAMES),
        "An expected account or group name is in use. Choose a clean machine.",
    )
    if not BASE.parent.exists():
        BASE.parent.mkdir(mode=0o755)
        BASE.parent.chmod(0o755)
    require(
        BASE.parent.is_dir()
        and not BASE.parent.is_symlink()
        and BASE.parent.stat().st_uid == 0
        and not BASE.parent.stat().st_mode & 0o022,
        "Expected a root-owned /opt directory",
    )


def create_layout():
    if STAMP.exists():
        verify_layout()
        return
    check_new_layout()
    root_directory(BASE, 0o755)
    record = {"layout": 2, "version": release.VERSION}
    for name in ACCOUNT_NAMES:
        subprocess.run(
            [
                "useradd",
                "--system",
                "--user-group",
                "--no-create-home",
                "--home-dir",
                str(home(name)),
                "--shell",
                shutil.which("nologin"),
                name,
            ],
            check=True,
            env=CLEAN,
        )
        profile = pwd.getpwnam(name)
        home(name).mkdir(mode=0o700)
        os.chown(home(name), profile.pw_uid, profile.pw_gid)
        record[name] = dedicated(name).pw_uid
    write_system_file(STAMP, json.dumps(record).encode(), 0o600)
    verify_layout()


def as_login(step, *, capture=False):
    result = subprocess.run(
        PYTHON + [str(BASE / "enroll.py"), step],
        **run_as(AUTH),
        stdout=subprocess.PIPE if capture else None,
        stdin=subprocess.DEVNULL if capture else None,
    )
    if result.returncode:
        raise SystemExit(1)
    if capture:
        require(len(result.stdout) < 1024, "Unexpected private identity record")
        return json.loads(result.stdout)


def stage_config():
    record = as_login("identity", capture=True)
    env_id = connector.identifier(record["environment_id"])
    fingerprint = record["owner_hash"]
    require(
        isinstance(fingerprint, str) and re.fullmatch(r"[a-f0-9]{64}", fingerprint),
        "Unexpected registration owner",
    )
    profile = dedicated(AUTH)
    root_directory(CONFIG.parent, 0o750)
    os.chown(CONFIG.parent, 0, profile.pw_gid)
    data = {
        "home": str(home(AUTH)),
        "runtime": str(RUNTIME / "auth"),
        "binary": str(BINARY),
        "binary_sha256": release.PACKAGES[release.machine()].members["bin/codex"][1],
        "environment_id": env_id,
        "owner_hash": fingerprint,
    }
    write_system_file(CONFIG, json.dumps(data).encode(), 0o640, profile.pw_gid)
    read_config()
    return record.get("label")


def systemctl(*args, check=True, quiet=False):
    return (
        subprocess.run(
            ["systemctl", *args, UNIT], env=CLEAN, check=check, stdout=subprocess.DEVNULL if quiet else None
        ).returncode
        == 0
    )


def prepare(archive):
    if archive:
        require(archive.is_file() and not archive.is_symlink(), "Use a regular package file")
    validate_installation_files()
    if STAMP.exists():
        verify_layout()
        release.provide(PACKAGE, archive)
    else:
        check_new_layout()
        with tempfile.TemporaryDirectory(dir=BASE.parent) as tmp:
            staged = Path(tmp) / "package"
            release.provide(staged, archive)
            create_layout()
            staged.rename(PACKAGE)
    for source, target, mode in installation_files():
        write_system_file(target, source.read_bytes(), mode)
    subprocess.run(["systemd-analyze", "verify", str(UNIT_PATH)], env=CLEAN, check=True)
    check_unit()
    ready = probe()
    if ready:
        print("Software ready.", flush=True)
    return ready


def probe():
    result = subprocess.run(
        PYTHON
        + [
            "-c",
            "import sys; sys.path.insert(0, '/opt/dots-headless-computer'); "
            "from service import BINARY; from smoke import smoke; raise SystemExit(0 if smoke(BINARY) else 3)",
        ],
        **run_as(WORKER),
    )
    require(result.returncode in (0, 3), "Could not run the local executor test.")
    return result.returncode == 0


def repair_allowed():
    return (
        ubuntu_sandbox.applicable()
        and not CONFIG.exists()
        and not (home(AUTH) / ".codex/auth.json").exists()
        and not systemctl("is-active", check=False, quiet=True)
        and not systemctl("is-enabled", check=False, quiet=True)
    )


def explain_sandbox():
    print("Software installed. Restricted task check failed. Stop before sign-in.")
    if repair_allowed():
        print("Owner option for Ubuntu 24.04: run " + SETUP + " ubuntu-sandbox in a private terminal.")
    else:
        print("Use a compatible Linux VM. See docs/usage.md for sandbox requirements.")
    raise SystemExit(3)


def repair_sandbox():
    if not repair_allowed():
        explain_sandbox()
    ubuntu_sandbox.repair(probe)


def installation_files():
    for name in SOURCES:
        yield HERE / name, BASE / name, 0o644
    unit = UNIT + ".example"
    local = HERE == BASE
    script = HERE / "setup.sh" if local else HERE.parent / "setup.sh"
    template = HERE / unit if local else HERE.parent / "systemd" / unit
    yield script, BASE / "setup.sh", 0o755
    yield template, BASE / unit, 0o644
    yield template, UNIT_PATH, 0o644


def validate_installation_files():
    """Detect missing checkout files or changed installed files before preparation."""
    for source, target, mode in installation_files():
        require(source.is_file() and not source.is_symlink(), "Incomplete checkout or unsafe source file")
        if target.exists() or target.is_symlink():
            require(
                STAMP.is_file()
                and not target.is_symlink()
                and target.is_file()
                and target.stat().st_uid == 0
                and target.stat().st_gid == 0
                and stat.S_IMODE(target.stat().st_mode) == mode
                and target.read_bytes() == source.read_bytes(),
                "Installed files differ. Review the existing installation before making changes.",
            )


def install_example():
    require(HERE != BASE, "Use sudo ./setup.sh unkernel from a reviewed repository checkout.")
    verify_layout()
    example = BASE / "unkernel"
    root_directory(example, 0o755)
    for name in ("tab.sh", "tab.py", "assets.py", "tab.css", "tab.mjs", "index.html"):
        write_system_file(
            example / name,
            (HERE.parent / "examples/unkernel" / name).read_bytes(),
            0o755 if name == "tab.sh" else 0o644,
        )
    print("Unkernel helper ready. No server started. See examples/unkernel/README.md.")


def start():
    subprocess.run(["systemctl", "daemon-reload"], check=True, env=CLEAN)
    check_unit()
    systemctl("enable", "--now")
    require(systemctl("is-active", check=False), "The service did not start")


def describe(*, attachment=False):
    verify_layout()
    require(
        all(target.is_file() for _, target, _ in installation_files()) and PACKAGE.is_dir(),
        "Incomplete installation. Inspect the original checkout before resuming preparation.",
    )
    validate_installation_files()
    release.verify(PACKAGE, release.PACKAGES[release.machine()])
    check_unit()
    if not CONFIG.exists():
        require(not attachment, "Setup is incomplete. Finish in the owner's private terminal.")
        if not probe():
            explain_sandbox()
        print("Prepared. No persistent connector configuration yet.")
        return
    read_config()
    enabled = systemctl("is-enabled", check=False, quiet=True)
    active = systemctl("is-active", check=False, quiet=True)
    print(f"Service enabled={enabled} active={active}", flush=True)
    require(active, f"Service inactive. Review the unit or use {SETUP} start.")
    if attachment:
        require(enabled, "Service is not enabled for startup.")
        as_login("report")
    else:
        as_login("status")
        print(f"Use {SETUP} report to verify the last approved dot.")


def proof(name=None, *, reveal=True, write=False):
    require(systemctl("is-active", check=False, quiet=True), "Start the connector first.")
    task_proof.generate(RUNTIME, name, reveal=reveal, write=write)


def handoff_state(started, state):
    require(not HANDOFF.is_symlink(), "Unexpected setup progress file")
    connector.write_private_json(HANDOFF, {"started": started, "state": state})


def wait_for_owner(after, timeout=1200):
    """Wait outside the setup lock. Only the root wizard can publish this result."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if HANDOFF.exists():
            info = HANDOFF.lstat()
            require(
                stat.S_ISREG(info.st_mode)
                and info.st_uid == 0
                and not info.st_mode & 0o077
                and info.st_size < 200,
                "Unexpected setup progress file",
            )
            result = json.loads(HANDOFF.read_text())
            if result["started"] >= after:
                require(
                    result["state"] in ("running", "verified"),
                    "Owner setup stopped. Inspect before resuming.",
                )
                if result["state"] == "verified":
                    require(
                        systemctl("is-active", check=False, quiet=True)
                        and systemctl("is-enabled", check=False, quiet=True),
                        "Service not running or enabled after setup.",
                    )
                    print(
                        "Verified during setup: registered, enabled, connected, dot attached and task access allowed."
                    )
                    print("Run a real task separately to verify execution.")
                    return
        time.sleep(2)
    raise RuntimeError("Private setup still unconfirmed. Use setup.sh report after approval.")


def wizard(archive, *, private_link=False):
    require(
        sys.stdin.isatty() and sys.stdout.isatty() and sys.stderr.isatty(),
        "Use a private terminal. An agent can run sudo ./setup.sh prepare first.",
    )
    started = time.monotonic_ns()
    handoff_state(started, "running")
    try:
        setup_owner(archive, private_link=private_link)
    except BaseException:
        handoff_state(started, "stopped")
        raise
    handoff_state(started, "verified")


def setup_owner(archive, *, private_link):
    if not STAMP.exists():
        print("Setup creates two no-login users and installs a pinned Codex under /opt.")
        print("The service uses outbound connections. No inbound port is opened.")
    if not prepare(archive):
        repair_sandbox()
    if not CONFIG.exists():
        as_login("login")
        name = stage_config()
        start()
    else:
        read_config()
        require(
            systemctl("is-enabled", check=False, quiet=True)
            and systemctl("is-active", check=False, quiet=True),
            f"An existing connector is stopped or disabled. Review it before using {SETUP} start.",
        )
        name = stage_config()
    as_login("connect-link" if private_link else "connect")
    print(f"Default project folder: {WORKSPACE}. The service hides /home. Tasks may be read-only.")
    proof(name)


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="Default: private interactive setup. 'deps' installs prerequisites on supported distros.",
    )
    parser.add_argument(
        "action",
        nargs="?",
        default="setup",
        choices=(
            "check",
            "smoke",
            "prepare",
            "ubuntu-sandbox",
            "setup",
            "setup-link",
            "handoff-time",
            "wait",
            "status",
            "report",
            "inspect",
            "inspect-link",
            "verify",
            "request",
            "request-write",
            "compare",
            "start",
            "stop",
            "relogin",
            "unkernel",
        ),
    )
    parser.add_argument("--archive", type=Path, help="Cached official Linux package (same SHA-256 checks)")
    parser.add_argument("--after", type=int, help=argparse.SUPPRESS)
    args = parser.parse_args()
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.umask(0o077)
    os.environ.clear()
    os.environ.update(CLEAN)
    if args.action == "check":
        systemd, missing = preflight(False)
        print("Local check only. No account or network changes.")
        if not systemd:
            print("Persistent installation unavailable. Try ./setup.sh smoke as a non-root user.")
        if missing:
            raise SystemExit(1)
        return
    if args.action == "smoke":
        require(os.getuid() != 0, "Run ./setup.sh smoke without sudo")
        preflight(False)
        with tempfile.TemporaryDirectory(prefix="dots-") as tmp:
            check_space(Path(tmp))
            directory = Path(tmp) / "package"
            release.provide(directory, args.archive)
            if not smoke.smoke(directory / "bin/codex"):
                raise SystemExit(3)
        return
    require(os.getuid() == 0, "Run " + SETUP + " " + args.action)
    if args.action == "handoff-time":
        print(time.monotonic_ns())
        return
    if args.action == "wait":
        require(
            args.after and 0 < args.after <= time.monotonic_ns(), "Use deploy.sh to start a fresh handoff."
        )
        wait_for_owner(args.after)
        return
    if args.action in ("prepare", "setup", "setup-link", "ubuntu-sandbox", "unkernel"):
        preflight(True)
    fd = os.open("/run/dots-headless-setup.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "r+b") as lock:
        require(os.fstat(fd).st_uid == 0 and stat.S_ISREG(os.fstat(fd).st_mode), "Unsafe setup lock")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.action in ("prepare", "setup", "setup-link", "ubuntu-sandbox", "start"):
            check_unit()
        if args.action == "prepare":
            if not prepare(args.archive):
                explain_sandbox()
            print("Ready for the owner's private terminal. Run ./connect.sh from the owner's computer.")
        elif args.action == "ubuntu-sandbox":
            verify_layout()
            validate_installation_files()
            release.verify(PACKAGE, release.PACKAGES[release.machine()])
            if not probe():
                repair_sandbox()
            print("No further sandbox changes needed. Run " + SETUP + " privately to finish.")
        elif args.action in ("setup", "setup-link"):
            wizard(args.archive, private_link=args.action == "setup-link")
        elif args.action in ("status", "report"):
            describe(attachment=args.action == "report")
        elif args.action == "unkernel":
            install_example()
        else:
            verify_layout()
            if args.action == "stop":
                systemctl("disable", "--now")
                print("Stopped and disabled. Login, computer and dot permissions remain.")
            elif args.action == "start":
                read_config()
                start()
            elif args.action in ("inspect", "inspect-link"):
                read_config()
                as_login(args.action)
            elif args.action == "compare":
                require(systemctl("is-active", check=False, quiet=True), "Start the connector first.")
                require(not sys.stdin.isatty(), "Pipe only the three reply lines over stdin.")
                task_proof.compare(RUNTIME, sys.stdin.buffer.read(129))
            elif args.action in ("verify", "request", "request-write"):
                config = read_config()
                record = as_login("identity", capture=True)
                require(
                    all(record[k] == config[k] for k in ("environment_id", "owner_hash")),
                    "Registration does not match the installed connector",
                )
                proof(
                    record.get("label"), reveal=args.action == "verify", write=args.action == "request-write"
                )
            elif args.action == "relogin":
                read_config()
                for prop, expected in (("ActiveState", "inactive"), ("UnitFileState", "disabled")):
                    value = subprocess.check_output(
                        ["systemctl", "show", UNIT, "-p", prop, "--value"], env=CLEAN, text=True
                    ).strip()
                    require(value == expected, f"Run {SETUP} stop before replacing the saved login.")
                as_login("relogin")
                print(f"Run {SETUP} start when ready.")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        raise SystemExit("Stopped. Inspect current state before continuing.") from None
    except BlockingIOError:
        raise SystemExit("Another setup is running.") from None
    except urllib.error.URLError:
        raise SystemExit(
            "Release download failed. Check HTTPS or supply the official package via --archive."
        ) from None
    except Exception as error:
        safe = str(error) if type(error) is RuntimeError else type(error).__name__ + ". See docs/usage.md."
        raise SystemExit("Stopped: " + safe) from None
