"""Test deployment and an interactive mock account over real, loopback-only OpenSSH."""

import contextlib
import errno
import os
from pathlib import Path
import pty
import pwd
import re
import select
import shlex
import signal
import socket
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import client
import deploy

HERE = Path(__file__).resolve().parent
ALIAS = "linux-test"
PORT = 49830
SSHD = "/usr/sbin/sshd"


def preflight():
    if not __debug__ or os.getuid() != 0 or len(sys.argv) != 3 or sys.argv[1] != "--disposable":
        raise SystemExit("Use ssh.sh on a disposable VM.")
    if {n for _, n in socket.if_nameindex()} != {"lo"}:
        raise SystemExit("Use an isolated network namespace with only loopback.")
    assert Path("/etc/debian_version").is_file() and pwd.getpwnam("debian").pw_uid > 0
    assert Path(SSHD).is_file() and Path("/usr/bin/ssh").is_file()
    assert not any(Path("/run").glob("dots-install.*"))
    for item in [deploy.BASE, "/var/lib/dots-auth", "/var/lib/dots-run", "/etc/dots-headless-computer"]:
        assert not os.path.lexists(item)
    archive = Path(sys.argv[2])
    if not (
        archive.is_absolute()
        and archive.resolve() == archive
        and archive.is_file()
        and re.fullmatch(r"/[A-Za-z0-9._/-]+", str(archive))
    ):
        raise SystemExit("Use an absolute, regular package path without spaces.")
    return archive


@contextlib.contextmanager
def local_server(root):
    root.chmod(0o755)
    for key in ["client", "host"]:
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-f", str(root / key), "-N", ""], check=True)
    (root / "client.pub").chmod(0o644)
    (root / "hosts").write_text(f"[127.0.0.1]:{PORT} " + (root / "host.pub").read_text())
    (root / "options").write_text(f"""Host {ALIAS}
    HostName 127.0.0.1
    Port {PORT}
    User debian
    IdentityFile {root}/client
    UserKnownHostsFile {root}/hosts
    GlobalKnownHostsFile /dev/null
    IdentitiesOnly yes
    IdentityAgent none
    BatchMode yes
    LogLevel ERROR
""")
    (root / "config").write_text(f"""ListenAddress 127.0.0.1
Port {PORT}
HostKey {root}/host
PidFile {root}/pid
UsePAM yes
PermitRootLogin no
AllowUsers debian
AuthenticationMethods publickey
PasswordAuthentication no
KbdInteractiveAuthentication no
AuthorizedKeysFile {root}/client.pub
DisableForwarding yes
PermitUserEnvironment no
PrintMotd no
PrintLastLog no
LogLevel ERROR
""")
    runtime = Path("/run/sshd")
    if not runtime.exists():
        runtime.mkdir()
        runtime.chmod(0o755)
    assert not runtime.is_symlink() and runtime.is_dir() and runtime.stat().st_uid == 0
    process = subprocess.Popen([SSHD, "-De", "-f", str(root / "config")])
    try:
        for _ in range(60):
            if (root / "pid").is_file():
                break
            assert process.poll() is None
            time.sleep(0.15)
        assert (root / "pid").is_file()
        yield
    finally:
        process.terminate()
        process.wait(timeout=10)


def test_dialogue():
    """Only this fake session can receive the automated answer."""
    pid, fd = pty.fork()
    if pid == 0:

        def opener():
            print("OPENER_OBSERVED", flush=True)
            return True

        # Real login uses a loopback test issuer here, so only the fixture's
        # exact official-looking line can trigger the mock browser.
        client.open_device = opener
        prompt = "printf '\\n   \\033[34mhttps://auth.openai.com/codex/device\\033[0m\\n\\n'; "
        script = shlex.quote(str(HERE / "private_terminal.py"))
        command = prompt + f"exec /usr/bin/python3 -ISB {script} --ssh-owner"
        os._exit(client.private_session(client.ssh(ALIAS, tty=True) + [command]))

    transcript = b""
    deadline = time.monotonic() + 180
    sent = False
    try:
        while time.monotonic() < deadline:
            if not select.select([fd], [], [], 1)[0]:
                continue
            try:
                chunk = os.read(fd, 4096)
            except OSError as err:
                if err.errno == errno.EIO:
                    break
                raise
            if not chunk:
                break
            transcript += chunk
            assert len(transcript) < 262144
            if b"Allow this dot to use this computer? [y/N] " in transcript and not sent:
                assert b"SAMPLE" in transcript and b"OPENER_OBSERVED" in transcript
                os.write(fd, b"y\n")
                sent = True
        else:
            raise TimeoutError("Synthetic owner handoff did not finish")
        _, status = os.waitpid(pid, 0)
        pid = None
        assert status == 0 and sent, "Fixture failed in the remote terminal"
        assert transcript.count(b"Allow this dot") == transcript.count(b"OPENER_OBSERVED") == 1
        for line in (b"Private handoff fixture complete.", b"Already attached.", b"Verified the same dot"):
            assert line in transcript
        assert b"Full dot link" not in transcript and b"test-only" not in transcript
        print(
            "PASS  OpenSSH terminal, simulated opener, native test login and one consent across two setups."
        )
    finally:
        if pid:
            with contextlib.suppress(ProcessLookupError):
                os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
        os.close(fd)


def run():
    archive = preflight()
    os.umask(0o077)
    original_ssh = client.ssh
    original_stage = deploy.stage

    with tempfile.TemporaryDirectory(dir="/run", prefix="dots-ssh-test-") as folder:
        root = Path(folder)

        def ssh(host, *, tty=False):
            assert host == ALIAS
            args = original_ssh(host, tty=tty)
            return [args[0], "-F", str(root / "options"), *args[1:]]

        def cached_stage(payload):
            body = original_stage(payload)
            assert body.count("provision </dev/null") == 2
            return body.replace("provision </dev/null", f"provision --archive {archive} </dev/null")

        with (
            local_server(root),
            patch.object(client, "ssh", side_effect=ssh),
            patch.object(deploy, "stage", side_effect=cached_stage),
        ):
            deploy.deploy(ALIAS, prepare_only=True)
            assert not any(Path("/run").glob("dots-install.*"))
            deploy.deploy(ALIAS, prepare_only=True)
            assert deploy.checkpoint(ALIAS) > 0
            print(
                "PASS  OpenSSH fresh and repeated preparation, verified host key, clean staging.", flush=True
            )
            test_dialogue()
    assert not Path("/var/lib/dots-auth/.codex/auth.json").exists()
    assert not Path("/etc/dots-headless-computer/config.json").exists()


if __name__ == "__main__":
    run()
