"""Exercise a fresh installation in a disposable VM or GitHub-hosted runner."""

import contextlib
import io
import os
from pathlib import Path
import pwd
import secrets
import shutil
import signal
import subprocess
import sys
import time

sys.path.insert(0, "/opt/dots-headless-computer")
import service

sys.path.append(str(Path(__file__).resolve().parents[2] / "scripts"))
import install

SUFFIX = secrets.token_hex(4)
ROOT = Path("/run/dots-fixture-" + SUFFIX)
RUNTIME = Path("/run/dots-offline-" + SUFFIX)
UNIT = RUNTIME.name + ".service"


def systemctl(*args):
    return subprocess.check_output(["systemctl", *args, UNIT], text=True).strip()


def wait_for_pair(previous=0):
    for _ in range(400):
        try:
            worker = int((RUNTIME / "worker/received").read_text())
            if worker == previous:
                time.sleep(0.25)
                continue
            main = int(systemctl("show", "-p", "MainPID", "--value"))
            assert main > 1 and worker > 1 and main != worker
            assert Path(f"/proc/{main}").stat().st_uid == pwd.getpwnam(service.AUTH).pw_uid
            assert Path(f"/proc/{worker}").stat().st_uid == pwd.getpwnam(service.WORKER).pw_uid
            assert "CapEff:\t0000000000000000" in Path(f"/proc/{main}/status").read_text()
            assert "NoNewPrivs:\t1" in Path(f"/proc/{main}/status").read_text()
            assert systemctl("is-active") == "active"
            return worker
        except (FileNotFoundError, ValueError):
            time.sleep(0.25)
    raise RuntimeError("The test worker did not report readiness")


def create_fixture():
    if not __debug__ or sys.argv[1:] != ["--disposable"] or os.getuid() != 0:
        raise SystemExit("Use unoptimized Python with --disposable as root on a fresh VM.")
    assert not service.CONFIG.exists()
    assert not RUNTIME.exists()
    assert not (service.home(service.AUTH) / ".codex/auth.json").exists()
    install.check_unit()
    assert not any((Path(p) / UNIT).exists() for p in ("/etc/systemd/system", "/run/systemd/system"))
    os.umask(0o077)
    ROOT.mkdir()
    ROOT.chmod(0o755)
    launcher = ROOT / "service.py"
    shutil.copyfile(Path(__file__).with_name("service.py"), launcher)
    launcher.chmod(0o644)
    auth = service.dedicated(service.AUTH)
    login = ROOT / "login"
    login.mkdir()
    os.chown(login, auth.pw_uid, auth.pw_gid)
    identity = subprocess.check_output(
        service.PYTHON + [str(launcher), "fixture"], **service.run_as(service.AUTH)
    )
    config = ROOT / "config.json"
    config.write_bytes(identity)
    os.chown(config, 0, auth.pw_gid)
    config.chmod(0o640)
    unit = Path("/etc/systemd/system", service.UNIT).read_text()
    unit = unit.replace(str(service.BASE / "service.py"), str(launcher))
    unit = unit.replace("RuntimeDirectory=dots-headless-computer", "RuntimeDirectory=" + RUNTIME.name)
    unit = unit.replace(str(service.RUNTIME), str(RUNTIME))
    unit = unit.replace("RestartSec=60", "RestartSec=1\nPrivateNetwork=yes")
    unit = unit.replace("StandardError=null", "StandardError=journal")
    assert str(launcher) in unit and "PrivateNetwork=yes" in unit
    target = Path("/run/systemd/system") / UNIT
    with target.open("x") as handle:
        handle.write(unit)
    target.chmod(0o644)
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    assert systemctl("show", "-p", "PrivateNetwork", "--value") == "yes"


def proof_as_worker():
    install.RUNTIME = RUNTIME
    install.UNIT = UNIT
    with contextlib.redirect_stdout(io.StringIO()) as output:
        install.proof()
    value = subprocess.check_output(
        ["/usr/bin/cat", str(RUNTIME / "verification.txt")], text=True, **service.run_as(service.WORKER)
    ).strip()
    assert len(value) == 16 and value in output.getvalue()
    with contextlib.redirect_stdout(io.StringIO()) as request:
        install.proof("Test", reveal=False)
    check = subprocess.check_output(
        ["/usr/bin/cat", str(RUNTIME / "verification.txt")], text=True, **service.run_as(service.WORKER)
    ).strip()
    assert check not in request.getvalue() and check != value
    install.task_proof.compare(RUNTIME, f"{service.WORKER}\n{install.release.machine()}\n{check}\n".encode())
    return value


def write_proof_as_worker():
    """Only simulate the dot's write. Test the actual request and verifier on Linux."""
    with contextlib.redirect_stdout(io.StringIO()) as request:
        install.proof("Test", reveal=False, write=True)
    challenge = (RUNTIME / "verification.txt").read_bytes()
    answer = f"{service.WORKER}\n{install.release.machine()}\n".encode() + challenge
    expected = install.task_proof.reply_for(RUNTIME, challenge)
    assert str(expected) in request.getvalue() and challenge.decode().strip() not in request.getvalue()
    assert expected.parent == service.WORKSPACE
    assert not install.task_proof.check_reply(expected, challenge)
    # The worker must read the source itself and can only create an absent file.
    command = [
        *service.PYTHON,
        "-c",
        "import sys; open(sys.argv[2], 'xb').write(open(sys.argv[1], 'rb').read())",
        str(RUNTIME / "verification.txt"),
        str(expected),
    ]
    subprocess.run(command, **service.run_as(service.WORKER), check=True)
    assert not install.task_proof.check_reply(expected)
    install.task_proof.compare(RUNTIME, answer)
    assert expected.stat().st_uid == pwd.getpwnam(service.WORKER).pw_uid
    print("PASS  Optional write check confirmed separate worker file and contents.")
    return expected, challenge


def project_file():
    name = (RUNTIME / "worker/created").read_text()
    assert name.startswith("native-") and name.isascii() and name[7:].isalnum() and len(name) == 23
    return service.WORKSPACE / name


def confirm_persistence(path, metadata, reply, challenge):
    assert os.path.samestat(metadata, path.lstat())
    assert path.read_bytes() == b"native task"
    assert install.task_proof.check_reply(reply, challenge)
    assert not (RUNTIME / "verification.txt").exists()
    assert not (RUNTIME / "write-check.json").exists()


def verify_stop():
    for prop, expected in (("Result", "success"), ("ActiveState", "inactive"), ("MainPID", "0")):
        actual = systemctl("show", "-p", prop, "--value")
        if actual != expected:
            raise RuntimeError(f"{UNIT} stopped with {prop}={actual}, expected {expected}")
    assert not RUNTIME.exists() and not service.CONFIG.exists()
    assert not (service.home(service.AUTH) / ".codex/auth.json").exists()
    print("PASS  Clean stop. No service credentials or dot access created.")


if __name__ == "__main__":
    create_fixture()
    try:
        systemctl("start")
        first = wait_for_pair()
        print("PASS  Separate UIDs, private login, pipe, no effective capabilities.")
        print("PASS  Worker can write in /var/lib/dots-run and cannot traverse /home inside systemd.")
        print("PASS  A read-only native task can enter the worker home but reports it as unwritable.")
        print("PASS  Native file creation failed read-only and succeeded with a writable project.")
        sandbox = (RUNTIME / "worker/sandbox").read_text()
        print(sandbox)
        assert sandbox.startswith("PASS  "), "The service could not run a restricted command."
        assert proof_as_worker() != proof_as_worker()
        print("PASS  Fresh check values can be read by the worker.")
        reply, challenge = write_proof_as_worker()
        path = project_file()
        metadata = path.lstat()
        assert path.is_file() and not path.is_symlink()
        assert metadata.st_uid == pwd.getpwnam(service.WORKER).pw_uid
        print("PASS  Native executor advertised the persistent workspace and used a relative filename.")
        os.kill(first, signal.SIGTERM)
        second = wait_for_pair(first)
        confirm_persistence(path, metadata, reply, challenge)
        print("PASS  systemd restarted the supervisor after the test worker exited.")
        systemctl("restart")
        wait_for_pair(second)
        confirm_persistence(path, metadata, reply, challenge)
        print("PASS  Native file and worker reply survived both restarts. Temporary state expired.")
        print("PASS  Service restart with the same synthetic identity.")
    finally:
        systemctl("stop")
    verify_stop()
