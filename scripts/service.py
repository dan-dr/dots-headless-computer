#!/usr/bin/env python3
"""Start a worker and a login supervisor under different, unprivileged UIDs."""

import grp
import json
import os
from pathlib import Path
import pwd
import re
import resource
import stat
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import connector
import release
from connector import require

BASE = Path("/opt/dots-headless-computer")
PACKAGE = BASE / ("codex-" + release.VERSION)
BINARY = PACKAGE / "bin/codex"
AUTH = "dots-auth"
WORKER = "dots-run"
CONFIG = Path(connector.DEFAULT_CONFIG)
UNIT = "dots-headless-computer.service"
RUNTIME = Path("/run/dots-headless-computer")
PYTHON = ["/usr/bin/python3", "-ISB"]
CLEAN = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8"}


def home(user):
    return Path("/var/lib") / user


WORKSPACE = home(WORKER) / "workspace"


def enter_workspace(*, create=False):
    """Only call after dropping privileges. Never follow or repair a substituted directory."""
    require(os.getuid() == dedicated(WORKER).pw_uid, "Workspace requires the worker account")
    if create:
        WORKSPACE.mkdir(mode=0o700, exist_ok=True)
    fd = os.open(WORKSPACE, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        require(
            info.st_uid == os.getuid() and stat.S_IMODE(info.st_mode) == 0o700,
            "Expected a private worker workspace",
        )
        os.fchdir(fd)
        require(Path.cwd() == WORKSPACE, "Workspace changed during startup")
    finally:
        os.close(fd)


def dedicated(user):
    account = pwd.getpwnam(user)
    group = grp.getgrgid(account.pw_gid)
    require(
        account.pw_uid != 0
        and account.pw_gid != 0
        and group.gr_name == user
        and not set(group.gr_mem) - {user}
        and all(
            a.pw_name == user
            for a in pwd.getpwall()
            if a.pw_uid == account.pw_uid or a.pw_gid == account.pw_gid
        )
        and set(os.getgrouplist(user, account.pw_gid)) == {account.pw_gid}
        and Path(account.pw_dir) == home(user)
        and account.pw_shell in ("/usr/sbin/nologin", "/sbin/nologin", "/bin/false"),
        "Unexpected account or group privileges",
    )
    directory = home(user)
    require(
        not directory.is_symlink()
        and directory.is_dir()
        and directory.stat().st_uid == account.pw_uid
        and directory.stat().st_mode & 0o077 == 0,
        "Expected private service home",
    )
    return account


def run_as(user):
    profile = dedicated(user)
    return dict(
        user=profile.pw_uid,
        group=profile.pw_gid,
        extra_groups=[],
        env=dict(CLEAN, HOME=profile.pw_dir, USER=user, LOGNAME=user),
        cwd="/",
        umask=0o077,
    )


def read_config():
    require(
        CONFIG.is_file()
        and not CONFIG.is_symlink()
        and CONFIG.stat().st_uid == 0
        and CONFIG.stat().st_gid == pwd.getpwnam(AUTH).pw_gid
        and stat.S_IMODE(CONFIG.stat().st_mode) == 0o640
        and CONFIG.parent.stat().st_uid == 0
        and not CONFIG.parent.is_symlink()
        and not CONFIG.parent.stat().st_mode & 0o022,
        "Unsafe system configuration",
    )
    config = connector.load_config(CONFIG)
    require(
        config.get("home") == str(home(AUTH))
        and config.get("binary") == str(BINARY)
        and config.get("runtime") == str(RUNTIME / "auth")
        and config.get("binary_sha256") == release.PACKAGES[release.machine()].members["bin/codex"][1]
        and isinstance(config.get("owner_hash"), str)
        and re.fullmatch(r"[a-f0-9]{64}", config["owner_hash"]),
        "Unsupported system configuration. Leave existing installations intact.",
    )
    return config


def worker(identity):
    require(
        os.getuid() == dedicated(WORKER).pw_uid
        and not os.access(home(AUTH), os.X_OK)
        and not os.access(CONFIG, os.R_OK),
        "Worker has access to login storage",
    )
    # systemd clears the runtime at each stop. Codex disallows helper aliases in /tmp.
    runtime = RUNTIME / "worker"
    codex = runtime / ".codex"
    codex.mkdir(mode=0o700)
    env = dict(
        CLEAN,
        HOME=str(home(WORKER)),
        USER=WORKER,
        LOGNAME=WORKER,
        CODEX_HOME=str(codex),
        XDG_RUNTIME_DIR=str(runtime),
        RUST_LOG="off",
        PATH=str(PACKAGE / "codex-path") + ":/usr/bin:/bin",
    )
    # Advertise a persistent working directory. This does not grant writes to a task.
    enter_workspace(create=True)
    args = [
        str(BINARY),
        "-c",
        'forced_login_method="chatgpt"',
        "-c",
        "log_dir=" + json.dumps(str(runtime)),
        "exec-server",
        "--concurrent-requests",
        "1",
        "--remote",
        connector.REGISTRY,
        "--environment-id",
        connector.identifier(identity),
        "--chatgpt-token-stdin",
        "--exit-on-stdin-close",
    ]
    os.execve(BINARY, args, env)


def launch():
    require(os.getuid() == 0, "Start via the system service")
    require("NoNewPrivs:\t1" in Path("/proc/self/status").read_text(), "Missing service protections")
    config = read_config()
    release.verify(PACKAGE, release.PACKAGES[release.machine()])
    auth = dedicated(AUTH)
    require(auth.pw_uid != dedicated(WORKER).pw_uid, "Worker and login identities must differ")
    for subdir, user in (("auth", auth), ("worker", dedicated(WORKER))):
        directory = RUNTIME / subdir
        require(not directory.exists() and not directory.is_symlink(), "Expected a new service runtime")
        directory.mkdir(mode=0o700)
        os.chown(directory, user.pw_uid, user.pw_gid)
    child = subprocess.Popen(
        PYTHON + [str(BASE / "service.py"), "worker", config["environment_id"]],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        **run_as(WORKER),
    )
    os.setgroups([])
    os.setgid(auth.pw_gid)
    os.setuid(auth.pw_uid)
    require(
        os.getresuid() == (auth.pw_uid,) * 3 and os.getresgid() == (auth.pw_gid,) * 3,
        "Cannot drop privileges",
    )
    return connector.supervise(config, child)


if __name__ == "__main__":
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.umask(0o077)
    if len(sys.argv) == 3 and sys.argv[1] == "worker":
        worker(sys.argv[2])
    elif len(sys.argv) == 1:
        raise SystemExit(launch())
    else:
        raise SystemExit(2)
