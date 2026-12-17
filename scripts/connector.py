#!/usr/bin/env python3
"""Validate local credentials and work with one exact dot and computer."""

import base64
import hashlib
import getpass
import json
import math
import os
from pathlib import Path
import re
import selectors
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import warnings

REGISTRY = "https://codex-cloud-environments.chatgpt.com/api"
DEFAULT_CONFIG = "/etc/dots-headless-computer/config.json"
SLUG = re.compile(r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}~[a-fA-F0-9]{32}")


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def identifier(value):
    require(
        isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,200}", value),
        "Invalid environment identifier",
    )
    return value


def dot_slug(value):
    value = value.strip()
    prefix = "https://chatgpt.com/dots/"
    if value.startswith(prefix):
        value = value[len(prefix) :].removesuffix("/")
    require(SLUG.fullmatch(value), "Use the full https://chatgpt.com/dots/ link, without query or fragment")
    return value


def label(value):
    require(
        isinstance(value, str) and value == value.strip() and value.isprintable() and 0 < len(value) <= 100,
        "Use a short printable name with no outside spaces",
    )
    return value


def state_directory(home):
    current = Path(home)
    for component in ("", ".local", "state", "dots-headless-computer"):
        if component:
            current = current / component
            current.mkdir(mode=0o700, exist_ok=True)
        require(
            current.is_dir()
            and not current.is_symlink()
            and current.stat().st_uid == os.getuid()
            and current.stat().st_mode & 0o077 == 0,
            "State directories must be private and owned by this account",
        )
    return current


def record_once(path, record):
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_WRONLY, 0o600)
    except FileExistsError:
        raise RuntimeError("Prior attempt recorded. Inspect the result before any further changes.") from None
    with os.fdopen(fd, "w") as file:
        file.write(record if isinstance(record, str) else json.dumps(record))
        file.flush()
        os.fsync(file.fileno())
    directory = os.open(path.parent, os.O_DIRECTORY | os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def checksum(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as file:
        for chunk in iter(lambda: file.read(1048576), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_config(path):
    path = Path(path)
    require(not path.is_symlink() and path.is_file(), "Config symlinks are refused")
    stat = path.stat()
    require(
        stat.st_uid in (0, os.getuid()) and stat.st_mode & 0o022 == 0,
        "Config must be owned by root or this account and not writable by others",
    )
    config = json.loads(path.read_text())
    identifier(config["environment_id"])
    for key in ("binary", "home", "runtime"):
        require(isinstance(config[key], str) and Path(config[key]).is_absolute(), "Paths must be absolute")
    require(Path(config["binary"]).is_file(), "Native executor missing")
    require(checksum(config["binary"]) == config["binary_sha256"], "Native executor checksum changed")
    return config


def environment(config):
    home = Path(config["home"])
    runtime = Path(config["runtime"])
    runtime.mkdir(mode=0o700, parents=True, exist_ok=True)
    return dict(
        HOME=str(home),
        CODEX_HOME=str(home / ".codex"),
        PATH="/usr/bin:/bin",
        XDG_RUNTIME_DIR=str(runtime),
        RUST_LOG="off",
        LANG="C.UTF-8",
    )


def native_args(config):
    return [
        config["binary"],
        "-c",
        'cli_auth_credentials_store="file"',
        "-c",
        'forced_login_method="chatgpt"',
        "-c",
        "log_dir=" + json.dumps(config["runtime"]),
    ]


def check_credentials(config):
    directory = Path(config["home"]) / ".codex"
    path = directory / "auth.json"
    require(
        not directory.is_symlink()
        and not path.is_symlink()
        and path.is_file()
        and path.stat().st_size <= 1048576,
        "Missing credentials or unsafe path",
    )
    for target in (Path(config["home"]), directory, path):
        stat = target.stat()
        require(
            stat.st_uid == os.getuid() and stat.st_mode & 0o077 == 0,
            "Home and credentials must be private and owned by the service account",
        )
    auth = json.loads(path.read_text())
    require(auth.get("auth_mode") == "chatgpt", "ChatGPT credential mode required")
    tokens = auth.get("tokens") or {}
    require(
        all(
            isinstance(tokens.get(k), str) and tokens[k]
            for k in ("access_token", "refresh_token", "id_token")
        ),
        "A refresh-capable ChatGPT login is required",
    )
    return tokens


def claims_for(token):
    parts = token.split(".")
    require(
        len(parts) == 3
        and len(token) < 65535
        and token.isascii()
        and token.isprintable()
        and " " not in token,
        "Unexpected credential format",
    )
    encoded = parts[1]
    return json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))


def owner_hash(token):
    auth = claims_for(token).get("https://api.openai.com/auth") or {}
    account = auth.get("chatgpt_account_id")
    user = auth.get("chatgpt_user_id") or auth.get("user_id")
    require(
        all(isinstance(v, str) and v for v in (account, user)) and not auth.get("is_fedramp"),
        "Expected an identifiable, supported ChatGPT account",
    )
    return hashlib.sha256(json.dumps([account, user]).encode()).hexdigest()


def auth_status(config, *, refresh=False):
    """Ask the native auth provider; keep credentials in process memory only."""
    check_credentials(config)
    child = subprocess.Popen(
        native_args(config) + ["app-server", "--listen", "stdio://"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        env=environment(config),
    )
    selector = selectors.DefaultSelector()
    selector.register(child.stdout, selectors.EVENT_READ)
    pending = b""

    def rpc(number, method, params):
        nonlocal pending
        child.stdin.write((json.dumps(dict(id=number, method=method, params=params)) + "\n").encode())
        child.stdin.flush()
        deadline = time.monotonic() + (90 if refresh and method == "account/read" else 30)
        while time.monotonic() < deadline:
            while b"\n" in pending:
                line, pending = pending.split(b"\n", 1)
                message = json.loads(line)
                if message.get("id") == number:
                    if "error" in message:
                        # Categorize known failures without exposing the native error body.
                        raw_error = str(message["error"]).lower()
                        category = "request-rejected"
                        for text, label in (
                            ("refresh_token_reused", "refresh-token-reused"),
                            ("invalid_grant", "invalid-grant"),
                            ("invalid_client", "invalid-client"),
                            ("403", "http-403"),
                            ("429", "http-429"),
                            ("timed out", "timeout"),
                            ("error sending request", "network-error"),
                        ):
                            if text in raw_error:
                                category = label
                                break
                        raise RuntimeError("Native auth " + category)
                    return message.get("result") or {}
            if not selector.select(max(0, deadline - time.monotonic())):
                break
            chunk = os.read(child.stdout.fileno(), 65536)
            if not chunk:
                break
            pending += chunk
            require(len(pending) <= 1048576, "Native response exceeded limit")
        raise RuntimeError("Native auth request timed out")

    try:
        rpc(
            1,
            "initialize",
            {
                "clientInfo": {"name": "dots_headless_computer", "version": "1.0.0"},
                "capabilities": {"experimentalApi": True},
            },
        )
        child.stdin.write(b'{"method":"initialized"}\n')
        child.stdin.flush()
        account = rpc(2, "account/read", {"refreshToken": refresh})
        require((account.get("account") or {}).get("type") == "chatgpt", "ChatGPT account required")
        routing = dict(account.get("workspaceRouting") or {})
        routing["plan"] = account["account"].get("planType")
        requirements = rpc(3, "configRequirements/read", {})
        require(
            not (((requirements.get("requirements") or {}).get("application") or {}).get("network")),
            "Managed networking requires a separate review",
        )
        status = rpc(4, "getAuthStatus", {"includeToken": True, "refreshToken": False})
        token = status.get("authToken")
        require(isinstance(token, str) and token, "No native login available")
        claims = claims_for(token)
        auth = claims.get("https://api.openai.com/auth") or {}
        require(not auth.get("is_fedramp"), "This experiment does not implement FedRAMP routing")
        require(
            routing.get("chatgptAccountId") == auth.get("chatgpt_account_id")
            and auth.get("chatgpt_account_id"),
            "Workspace identity mismatch",
        )
        if config.get("owner_hash"):
            require(config["owner_hash"] == owner_hash(token), "Login differs from the enrolled owner")
        return token, routing
    finally:
        child.terminate()
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
        selector.close()
        for stream in (child.stdin, child.stdout):
            stream.close()


def credential_state(config):
    token = check_credentials(config)["access_token"]
    claims = claims_for(token)
    if config.get("owner_hash"):
        require(config["owner_hash"] == owner_hash(token), "Login differs from the enrolled owner")
    expiry = claims.get("exp")
    require(type(expiry) is int, "Credential expiry unavailable")
    return hashlib.sha256(token.encode()).hexdigest(), expiry


def refresh_credentials(config):
    before = credential_state(config)
    auth_status(config, refresh=True)
    after = credential_state(config)
    require(
        after[0] != before[0] and after[1] > time.time() + 86400,
        "Managed refresh did not persist a renewed credential",
    )
    return after


def native_busy(pid):
    """Conservative idle check before a credential rollover reconnect."""
    try:
        tasks = list(Path("/proc/%d/task" % pid).glob("*/children"))
        return not tasks or any(path.read_text().strip() for path in tasks)
    except OSError:
        return True


def refresh_deadline(config, deadline=None):
    """Retain the OAuth retry limit across service and server restarts."""
    path = Path(config["home"]) / ".codex/dots-headless-renewal.json"
    require(not path.is_symlink(), "Renewal state symlinks refused")
    if deadline is None:
        if not path.exists():
            return 0
        stat = path.stat()
        require(stat.st_uid == os.getuid() and stat.st_mode & 0o077 == 0, "Renewal state must be private")
        value = json.loads(path.read_text())["next_attempt"]
        require(
            type(value) in (float, int) and math.isfinite(value) and value >= 0, "Invalid renewal deadline"
        )
        return min(value, time.time() + 3600)
    write_private_json(path, {"next_attempt": deadline})
    return deadline


def write_private_json(path, data):
    fd, filename = tempfile.mkstemp(prefix=".dots-headless-", dir=path.parent)
    temporary = Path(filename)
    with os.fdopen(fd, "w") as file:
        json.dump(data, file)
        file.flush()
        os.fsync(file.fileno())
    temporary.chmod(0o600)
    temporary.replace(path)
    directory_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory_fd)
    finally:
        os.close(directory_fd)


def supervise(config, child):
    """Feed one access token through a private pipe, then watch the worker and expiry."""
    stopping = False
    current_child = None
    next_refresh = refresh_deadline(config)
    runtime = Path(config["runtime"])
    environment(config)

    def stop(_number, _frame):
        nonlocal stopping
        stopping = True

    def report(state):
        fd, filename = tempfile.mkstemp(prefix=".status-", dir=runtime)
        with os.fdopen(fd, "w") as file:
            json.dump({"state": state}, file)
        Path(filename).replace(runtime / "supervisor-status.json")

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    os.chdir(config["home"])
    try:
        while not stopping:
            if child.poll() is not None:
                report("native-exited")
                return 1
            current = credential_state(config)
            now = time.time()
            if current[1] - now < 86400 and now >= next_refresh:
                next_refresh = refresh_deadline(config, now + 3600)
                try:
                    current = refresh_credentials(config)
                    report("credentials-renewed")
                except Exception:
                    report("credential-renewal-failed")
                    current = credential_state(config)
            if current[1] <= now:
                report("credentials-expired")
                return 1
            if current_child is None:
                token = check_credentials(config)["access_token"]
                require(
                    hashlib.sha256(token.encode()).hexdigest() == current[0],
                    "Credential rotated during startup",
                )
                child.stdin.write(token.encode() + b"\n")
                child.stdin.flush()
                del token
                current_child = current
                report("native-starting")
            elif current[0] != current_child[0]:
                if current_child[1] <= now + 300 or not native_busy(child.pid):
                    report("restarting-after-renewal")
                    return 0
                report("renewal-waiting-for-idle")
            for _ in range(60):
                if stopping:
                    break
                try:
                    child.wait(timeout=1)
                    if stopping:
                        return 0
                    report("native-exited")
                    return 1
                except subprocess.TimeoutExpired:
                    pass
        return 0
    finally:
        # Allow a clean pipe shutdown before systemd reaps the rest of the cgroup.
        child.stdin.close()
        try:
            child.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class API:
    def __init__(self, config):
        token, routing = auth_status(config)
        origin = routing.get("backendOrigin", "")
        parsed = urllib.parse.urlsplit(origin)
        require(
            parsed.scheme == "https"
            and parsed.hostname in ("chatgpt.com", "codex-cloud-backend.chatgpt.com")
            and parsed.username is None
            and parsed.password is None
            and not parsed.query
            and not parsed.fragment
            and parsed.path in ("", "/")
            and parsed.port in (None, 443),
            "Unexpected backend origin",
        )
        self.origin = "https://" + parsed.hostname + "/backend-api"
        self.owner = owner_hash(token)
        self.plan = routing.get("plan")
        self.headers = {
            "Authorization": "Bearer " + token,
            "ChatGPT-Account-Id": routing["chatgptAccountId"],
            "Accept": "application/json",
            "originator": "dots_headless_computer",
            "User-Agent": "dots-headless-computer/1.0",
        }
        constraint = routing.get("accountRoutingOverride")
        require(constraint in ("NO_CONSTRAINT", "us", "us_cr"), "Unknown workspace routing")
        if constraint != "NO_CONSTRAINT":
            self.headers["X-OpenAI-Account-Routing-Override"] = constraint
        self.opener = urllib.request.build_opener(NoRedirect(), urllib.request.ProxyHandler({}))

    def check_local_access(self):
        require(
            isinstance(self.plan, str) and self.plan not in ("", "unknown"),
            "Could not verify the active account plan",
        )
        if self.plan in ("free", "go", "plus", "prolite", "pro", "promax"):
            return
        account = self.headers["ChatGPT-Account-Id"]
        settings = self.request("/accounts/" + quote(account) + "/settings")
        require(
            settings.get("admin_work_local_enabled") is True
            and (settings.get("beta_settings") or {}).get("wham_local_access") is True,
            "Workspace has not explicitly enabled local access",
        )

    def request(self, path, method="GET", body=None, registry=False, *, optional_listing=False):
        if optional_listing:
            require(
                method == "GET"
                and body is None
                and not registry
                and path in ("/tbo/primary", "/tbo?limit=10&include_room_preview=false"),
                "Only dot discovery can have an unavailable listing",
            )
        url = (REGISTRY if registry else self.origin) + path
        headers = dict(self.headers)
        data = None if body is None else json.dumps(body).encode()
        if data is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, headers=headers, method=method, data=data)
        try:
            response = self.opener.open(request, timeout=20)
        except urllib.error.HTTPError as error:
            with error:
                if optional_listing and error.code == 404 and not (error.headers or {}).get("cf-mitigated"):
                    return None
                raise RuntimeError("Backend request rejected (HTTP %d). No retry." % error.code) from None
        except (OSError, TimeoutError):
            raise RuntimeError(
                "Backend unreachable. Check networking and inspect any prior attempt."
            ) from None
        with response:
            require(
                200 <= response.status < 300
                and response.headers.get("cf-mitigated", "").lower() != "challenge",
                "Backend denied request. No retry.",
            )
            raw = response.read(524289)
            require(len(raw) <= 524288, "Backend response exceeded limit")
            result = json.loads(raw) if raw else {}
            require(isinstance(result, dict), "Unexpected backend response")
            return result


def quote(value):
    return urllib.parse.quote(value, safe="")


def computer_rows(listing, config, thread):
    require(listing.get("thread_id") == thread, "Computer list belongs to a different or unknown thread")
    require(
        listing.get("local_computer_access_disabled_by_admin") is False, "Computer access disabled or unknown"
    )
    rows = listing["computers"]
    require(
        isinstance(rows, list)
        and all(
            isinstance(r, dict)
            and isinstance(r.get("environment_id"), str)
            and r["environment_id"]
            and type(r.get("is_attached")) is bool
            for r in rows
        ),
        "Invalid computer list",
    )
    require(len({r["environment_id"] for r in rows}) == len(rows), "Duplicate computer in list")
    matches = [row for row in rows if row["environment_id"] == config["environment_id"]]
    require(len(matches) == 1 and matches[0].get("kind") == "user", "Exact computer not found")
    row = matches[0]
    if not row["is_attached"]:
        require(
            listing.get("add_device_blocked_reason") is None and row.get("add_device_blocked_reason") is None,
            "Adding a computer is blocked",
        )
    return rows, row


def dot_profile(api, dot, name=None):
    require(dot == dot_slug(dot), "Use the full dot identifier")
    profile = api.request("/tbo/" + quote(dot))
    actual = label(profile.get("display_name") or profile.get("name"))
    require(
        profile.get("id") == dot
        and profile.get("status") == "active"
        and (name is None or actual == label(name)),
        "Dot identity or active state mismatch",
    )
    thread = profile.get("active_root_thread_id")
    require(
        isinstance(thread, str)
        and re.fullmatch(r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}|[a-fA-F0-9]{32}", thread)
        and uuid.UUID(thread).int != 0,
        "Invalid active root thread",
    )
    return actual, thread


def target_computers(api, config, dot, name):
    label(name)
    _, thread = dot_profile(api, dot, name)
    path = "/tbo/" + quote(dot) + "/computers?expected_thread_id=" + quote(thread)
    rows, row = computer_rows(api.request(path), config, thread)
    return thread, path, rows, row


def grant(api, config, dot, name, *, expected_thread=None):
    thread, path, rows, row = target_computers(api, config, dot, name)
    require(expected_thread is None or thread == expected_thread, "Dot thread changed. Inspect again.")
    require(row.get("status") == "connected", "Computer is offline. Check the service.")
    if row.get("is_attached") is True:
        require(row.get("can_use_for_tasks") is True, "Existing attachment cannot run tasks")
        return {"attached": True, "changed": False}
    require(
        row.get("is_attached") is False
        and row.get("can_connect") is True
        and row.get("status") == "connected",
        "Backend does not allow this grant",
    )
    api.check_local_access()
    before = {r["environment_id"] for r in rows if r.get("is_attached")}
    marker = state_directory(config["home"]) / (hashlib.sha256(dot.encode()).hexdigest() + ".json")
    record_once(marker, {"attempted": True, "environment_id": config["environment_id"], "thread": thread})
    api.request(
        "/tbo/"
        + quote(dot)
        + "/computers/"
        + quote(config["environment_id"])
        + "/connect?expected_thread_id="
        + quote(thread),
        "POST",
    )
    after, target = computer_rows(api.request(path), config, thread)
    attached = {r["environment_id"] for r in after if r.get("is_attached")}
    require(attached == before | {config["environment_id"]}, "Attachment set needs manual review")
    require(
        target.get("status") == "connected"
        and target["is_attached"]
        and target.get("can_use_for_tasks") is True,
        "Grant returned but task permission is unverified",
    )
    return {"attached": True, "changed": True, "other_attachments_preserved": True}


def registry_status(api, config):
    result = api.request("/cloud/environment/" + quote(config["environment_id"]) + "/status", registry=True)
    state = result.get("status")
    require(
        state in ("connected", "disconnected", "offline", "connecting", "pending", "unavailable"),
        "Unexpected registry status",
    )
    return state


def read_target():
    require(sys.stdin.isatty() and sys.stderr.isatty(), "Use a private terminal for the dot link")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            dot = dot_slug(getpass.getpass("Full dot link from ChatGPT (hidden): "))
        except getpass.GetPassWarning:
            raise RuntimeError("Cannot hide the dot link. Use a private interactive terminal.") from None
    return dot
