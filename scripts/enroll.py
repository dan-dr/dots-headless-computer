#!/usr/bin/env python3
"""Private-terminal setup steps for the login account. Never run these as root."""

import argparse
import json
import os
from pathlib import Path
import re
import resource
import secrets
import subprocess
import sys
import tempfile
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
import connector
import discovery
import release
from connector import require
from service import AUTH, BINARY, CONFIG, dedicated, home


def load_record(state):
    result = state / "registration.json"
    old_id = state / "environment-id"
    marker = state / "enrollment-attempt.json"
    for path in (result, old_id, marker):
        require(not path.is_symlink(), "State symlinks refused")
        if path.exists():
            require(
                path.is_file() and path.stat().st_uid == os.getuid() and path.stat().st_mode & 0o077 == 0,
                "Registration must be private",
            )
    if result.exists():
        record = json.loads(result.read_text())
        identity = connector.identifier(record["environment_id"])
        require(
            re.fullmatch(r"[a-f0-9]{64}", record.get("owner_hash", "")),
            "Legacy registration found. Do not enroll again.",
        )
        if old_id.exists():
            require(identity == old_id.read_text().strip(), "Registration and saved identity disagree")
        saved = {"environment_id": identity, "owner_hash": record["owner_hash"]}
        if "label" in record:
            saved["label"] = connector.label(record["label"])
        return saved
    require(not old_id.exists(), "Existing identity without registration. Reconcile before setup.")
    require(not marker.exists(), "Prior enrollment attempt. Inspect Computers first. Do not retry.")
    return None


def enroll(config, api, display_name):
    state = connector.state_directory(config["home"])
    record = load_record(state)
    if record:
        require(record["owner_hash"] == api.owner, "Registration belongs to a different login")
        return record
    connector.label(display_name)
    api.check_local_access()
    installation = str(uuid.uuid4())
    connector.record_once(
        state / "enrollment-attempt.json", {"installation_id": installation, "attempted": True}
    )
    try:
        reply = api.request(
            "/flora/cca/executor",
            "POST",
            {
                "displayName": display_name,
                "installation_id": installation,
                "selected_capability_roots": [],
            },
        )
        identity = connector.identifier(reply.get("executor_id"))
        record = {"environment_id": identity, "owner_hash": api.owner, "label": display_name}
        connector.record_once(state / "registration.json", dict(record, installation_id=installation))
        return record
    except Exception:
        print("Enrollment sent. Result uncertain. Inspect Computers before any action.", file=sys.stderr)
        raise


def computer_name():
    """Avoid sending a hostname or username to another service."""
    distro = "Linux"
    try:
        for line in Path("/etc/os-release").read_text().splitlines():
            match = re.fullmatch(r'ID="?([a-z0-9][a-z0-9_-]{0,20})"?', line)
            if match:
                distro = match[1].capitalize()
                break
    except (OSError, UnicodeError):
        pass
    return distro + "-" + secrets.token_hex(4)


def login(config):
    state = connector.state_directory(config["home"])
    saved = load_record(state)
    require(saved or not CONFIG.exists(), "Existing installation lacks its registration. Stop and inspect.")
    auth = Path(config["home"]) / ".codex/auth.json"
    require(not auth.is_symlink() and not auth.parent.is_symlink(), "Unsafe login path")
    display = saved.get("label") if saved else computer_name()
    if not saved:
        print(f'Computer name: "{display}". Setup registers it and starts the service now and on boot.')
        print("You choose whether to give your dot access after sign-in. Ctrl-C cancels setup.")
    if not auth.exists():
        require(not saved, "Missing saved login. Recover the original account before proceeding.")
        print("Signing in saves a renewable ChatGPT login in a private file owned by dots-auth.")
        print("Enter the code only at the official OpenAI page. Never send it to an agent.", flush=True)
        auth.parent.mkdir(mode=0o700, exist_ok=True)
        result = subprocess.run(
            connector.native_args(config) + ["login", "--device-auth"],
            env=connector.environment(config),
            cwd=config["home"],
        )
        require(result.returncode == 0, "Login failed. Check device authentication availability.")
    api = connector.API(config)
    if saved:
        require(saved["owner_hash"] == api.owner, "Existing registration has a different owner")
        print("Login verified. Reusing the saved computer.")
        return
    print("Login verified. Registering the computer.", flush=True)
    enroll(config, api, display)
    print("Registered once. Saved the computer identity.")


def wait_connected(api, config):
    for attempt in range(10):
        state = connector.registry_status(api, config)
        if state == "connected":
            print("Registry connected.")
            return
        if attempt != 9:
            time.sleep(3)
    raise RuntimeError("Still offline. Use setup.sh status to inspect this installation.")


def status(config):
    """A reachable registry can still report an offline executor."""
    state = connector.registry_status(connector.API(config), config)
    print("Registry " + state)
    require(state == "connected", "Connector is not online. Check the service and outbound network.")


def relogin(config):
    """Validate a new device login against the enrolled owner before replacing the old one."""
    home_dir = Path(config["home"])
    state = connector.state_directory(home_dir)
    record = load_record(state)
    require(
        record
        and record["environment_id"] == config["environment_id"]
        and record["owner_hash"] == config["owner_hash"],
        "Registration does not match this computer",
    )
    destination = home_dir / ".codex/auth.json"
    require(
        not destination.is_symlink()
        and not destination.parent.is_symlink()
        and destination.parent.is_dir()
        and destination.parent.stat().st_uid == os.getuid()
        and not destination.parent.stat().st_mode & 0o077,
        "Unsafe credential directory",
    )
    if destination.exists():
        require(
            destination.is_file()
            and destination.stat().st_uid == os.getuid()
            and not destination.stat().st_mode & 0o077,
            "Unsafe login file",
        )
    print("Use the original account and workspace. Keep the sign-in code private.")
    require(input("Type LOGIN to sign in again: ") == "LOGIN", "Login canceled")
    with tempfile.TemporaryDirectory(dir=state) as temporary:
        candidate = dict(config, home=temporary, runtime=str(Path(temporary) / "cli"))
        (Path(temporary) / ".codex").mkdir(mode=0o700)
        result = subprocess.run(
            connector.native_args(candidate) + ["login", "--device-auth"],
            env=connector.environment(candidate),
            cwd=temporary,
        )
        require(result.returncode == 0, "Sign-in failed. Saved login unchanged.")
        api = connector.API(candidate)
        require(api.owner == config["owner_hash"], "Login differs from the original owner")
        api.check_local_access()
        token, expiry = connector.credential_state(candidate)
        require(token and expiry > time.time(), "New login already expired")
        require(
            input("Verified the same owner. Type REPLACE to save this login: ") == "REPLACE",
            "Canceled. Saved login unchanged.",
        )
        (Path(temporary) / ".codex/auth.json").replace(destination)
        print("Saved the new login. Computer identity and grants unchanged.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "step",
        choices=(
            "login",
            "identity",
            "connect",
            "connect-link",
            "inspect",
            "inspect-link",
            "status",
            "report",
            "relogin",
        ),
    )
    args = parser.parse_args()
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.umask(0o077)
    require(
        os.getuid() != 0 and os.getuid() == dedicated(AUTH).pw_uid,
        "Use setup.sh with the dedicated login account",
    )
    if args.step in ("login", "inspect", "inspect-link", "connect", "connect-link", "relogin"):
        require(
            sys.stdin.isatty() and sys.stdout.isatty() and sys.stderr.isatty(),
            "Use a private interactive terminal",
        )
    os.chdir(home(AUTH))
    state = connector.state_directory(home(AUTH))
    if args.step == "identity":
        record = load_record(state)
        require(record and not sys.stdout.isatty(), "Private configuration pipe required")
        print(json.dumps(record, ensure_ascii=False))
        return
    digest = release.PACKAGES[release.machine()].members["bin/codex"][1]
    require(connector.checksum(BINARY) == digest, "Codex checksum mismatch")
    if args.step == "login":
        login({"home": str(home(AUTH)), "binary": str(BINARY), "runtime": str(state / "cli")})
        return
    config = connector.load_config(CONFIG)
    runtime = Path(config["runtime"]) / "supervisor-status.json"
    config["runtime"] = str(state / "cli")
    if args.step == "relogin":
        relogin(config)
    elif args.step == "status":
        if runtime.is_file() and not runtime.is_symlink() and runtime.stat().st_size <= 256:
            latest = json.loads(runtime.read_text()).get("state")
            if latest in (
                "credential-renewal-failed",
                "credentials-expired",
                "renewal-waiting-for-idle",
                "credentials-renewed",
                "restarting-after-renewal",
            ):
                print("Login supervisor: " + latest)
        status(config)
    else:
        record = load_record(state)
        require(
            record and all(record[k] == config[k] for k in ("owner_hash", "environment_id")),
            "Registration does not match the connector",
        )
        if args.step == "report":
            discovery.report(config)
            return
        config["label"] = record.get("label")
        connecting = args.step in ("connect", "connect-link")
        if connecting:
            wait_connected(connector.API(config), config)
        discovery.inspect_or_grant(config, allow_change=connecting, private_link=args.step.endswith("-link"))


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        safe = (
            str(error)
            if type(error) is RuntimeError
            else "Login or local validation failed. See docs/usage.md."
        )
        print("Stopped: " + safe, file=sys.stderr)
        raise SystemExit(1) from None
