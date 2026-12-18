---
read_when:
  - Reviewing account access, registration, transport, permissions or renewal.
---

# How a dot reaches the server

The installer connects a Linux machine to an **existing dot**. It uses the official Codex binary for login and command execution. A small Python client handles the undocumented steps that associate the computer with the account and attach it to the selected dot.

```text
Agent on laptop   -> trusted SSH           -> installation and local probes
Owner's terminal  -> Codex device sign-in  -> private login held by dots-auth
                  -> registration          -> saved environment ID
                  -> workspace lookup      -> named dot and computer
                  -> explicit consent      -> verified permission for tasks

dots-auth         -> access token on pipe  -> exec-server as dots-run
exec-server       -> outbound connection   -> ChatGPT environment service
Authorized task   <-> native transport     <-> commands and files on Linux
```

OpenAI's [computer setup](https://learn.chatgpt.com/docs/dots/computers-and-apps#connect-your-computers) uses the desktop app. The enrollment and grant routes below are observations from desktop version `26.1212.41730`, checked in December 2026. They may change independently of the [Codex release](https://github.com/openai/codex/releases/tag/rust-v0.179.0). See [what was tested](verification.md) before relying on them.

## 1. Identify the owner

Before login the installer tests the pinned native executor over stdio. It runs `/usr/bin/uname -m` twice through `process/start` and `process/read`. The second request requires `linuxSeccomp`, read-only filesystem access and restricted networking. Registration cannot proceed if either command fails. [Ubuntu 24.04](usage.md#ubuntu-2404) may need an additional AppArmor profile.

[deploy.py](../scripts/deploy.py) sends a fixed list of files over a noninteractive SSH connection. The root setup checks their hashes in a private temporary directory. The agent checks the installed hashes before launching the owner’s session. SSH host key verification stays on and the client requests no port, X11 or agent forwarding.

[client.py](../scripts/client.py) runs on the browser owner’s machine. It opens a separate private terminal and uses another SSH session with a TTY. It recognizes the exact line `https://auth.openai.com/codex/device` in the pinned CLI’s output and passes that constant to the default browser. It never follows arbitrary terminal URLs or adds the code to a link. If the launcher cannot open a browser, the owner can still use the CLI’s instructions.

The owner completes [device sign-in](https://learn.chatgpt.com/docs/cli/reference#codex-login) in the selected workspace. Codex stores the renewable login in `/var/lib/dots-auth/.codex/auth.json`. The client requires private directories and files, ChatGPT credential mode, and a complete login.

[connector.py](../scripts/connector.py) starts a temporary [app-server](https://learn.chatgpt.com/docs/app-server) over private stdio. It initializes the experimental API, calls `account/read`, checks `configRequirements/read` and obtains a current access token through `getAuthStatus`. It checks the selected workspace against the login and derives a local fingerprint from both the user and workspace IDs. Reading token claims is a consistency check. OpenAI authenticates requests.

The Python client accepts only `https://chatgpt.com` or `https://codex-cloud-backend.chatgpt.com` for the workspace API. It uses a separate fixed [registry address](#3-bring-the-computer-online). It rejects redirects, challenges, unknown routing, managed networking it cannot enforce and FedRAMP accounts. For managed plans, it requires explicit [workspace permission for local access](https://learn.chatgpt.com/docs/enterprise/cloud-local-access). Account eligibility and actual backend authorization remain separate checks.

## 2. Register the Linux host once

[enroll.py](../scripts/enroll.py) generates a computer label using the distribution ID and eight random hex digits. It keeps the machine’s hostname private. Setup saves an attempt marker with a randomly generated installation UUID **before** sending this request.

```http
POST /backend-api/flora/cca/executor
Content-Type: application/json

{
  "displayName": "<generated computer label>",
  "installation_id": "<installation UUID>",
  "selected_capability_roots": []
}
```

The response's `executor_id` becomes the environment ID. Setup saves it with the owner fingerprint. It reuses that record on a later run. A recorded attempt without a valid result blocks another registration. An empty list of capability roots does not restrict filesystem access.

## 3. Bring the computer online

Systemd runs [service.py](../scripts/service.py). The launcher checks the installed files and service accounts, starts the worker as `dots-run`, drops its own privileges to `dots-auth` and sends one newline-terminated access token down a private pipe. The native process receives this command, with the token absent from arguments and environment.

```text
codex exec-server --concurrent-requests 1
  --remote https://codex-cloud-environments.chatgpt.com/api
  --environment-id <saved-id> --chatgpt-token-stdin --exit-on-stdin-close
```

[Native startup](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/exec-server-cli/src/config.rs) checks the token input. The [remote transport](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/exec-server/src/remote.rs) registers the executor's public key and opens an outbound rendezvous connection. Native code handles the [encrypted relay and authorization](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/exec-server/src/relay.rs), heartbeats and reconnects. There is no inbound executor listener and no periodic message to the dot.

The [loopback test](../tests/linux/transport.py) saw the first WebSocket ping about 30 seconds after reconnection on both supported architectures. The status check reads `GET /cloud/environment/{environment_id}/status` under the registry's `/api` base. A connected registry entry establishes transport availability. The next step checks whether a particular dot may use it.

## 4. Attach exactly one dot

[discovery.py](../scripts/discovery.py) reads the primary dot and up to ten catalog entries for the authenticated workspace. It does not create a dot. It checks `selection.available` and requires the selected `aeon_id`, when present, to agree with the profile. It rejects conflicting results. One unambiguous active personal dot can be selected automatically. Several distinct choices require a private selection. An incomplete list or duplicate names can require a hidden chat link.

An HTTP 404 on an optional discovery route can mean the listing is unavailable. The other route may still identify a single candidate. With no candidate the owner supplies the full chat link privately. Denials, challenges and failed exact profile lookups stop setup. The owner can also request explicit link selection. Every path checks the full profile and active thread, then verifies the computer. Selection never authorizes a grant.

| Request under `/backend-api` | Required result |
| --- | --- |
| `GET /tbo/primary` and `GET /tbo?limit=10&include_room_preview=false` | A consistent primary profile or list of candidates, when available. |
| `GET /tbo/{slug}` | Exact ID, matching display name, active status and a valid `active_root_thread_id`. |
| `GET /tbo/{slug}/computers?expected_thread_id={thread}` | Same thread, local access enabled, one match for the saved environment ID, user computer, connected. |
| `POST /tbo/{slug}/computers/{environment_id}/connect?expected_thread_id={thread}` | Only after owner confirmation, a second identity check, an eligible row and an on-disk attempt marker. No request body or automatic retry. |
| Repeat the computer list GET | The exact computer is attached, connected and usable for tasks. Every other attachment must be unchanged. |

An existing usable attachment needs no POST. The client refuses a blocked addition or a changed thread. It has no replace-all or remove-other-computers action. If verification fails after submission, the server may already have applied the change. Inspect first. Do not delete the marker to force another attempt.

The private wizard writes a digest of the owner, environment, dot and thread after verification. A later `report` compares fresh results with this digest and checks task permission again. It cannot confirm a missing or changed target. The waiting agent checks a root-owned progress file in `/run` for a new handoff, then tests that the service is enabled and running. That file contains only a monotonic start time and a state. Neither check sends chat messages.

The desktop can display an online remote computer with a disabled approval action because the displayed environment differs from its own local executor. That UI detail does not establish backend eligibility. An account restriction, authorization failure or failed challenge is a stop condition.

## 5. Run a task

After dropping privileges, the worker opens `/var/lib/dots-run/workspace` as a directory without following symlinks. It checks for the worker UID and mode `0700` and starts the executor there. Its Codex home and logs stay under the temporary service directory. The launcher leaves project trust and task policy unchanged.

The [executor handshake](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/exec-server/README.md#initialize) reports a starting directory in `environmentInfo.cwd`. The client supplies a directory for each command. Choosing the default folder gives relative paths a persistent destination when the task uses it. It grants no extra permissions.

The [native executor](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/exec-server/README.md) implements process and file operations. A task may face a more restrictive [process policy](https://github.com/openai/codex/blob/rust-v0.179.0/codex-rs/exec-server/src/process_sandbox.rs) than the service itself. A successful read does not predict write access. Output and readable data can reach the cloud. The worker has no login shell session or user systemd manager by default.

The desktop also tracks environment readiness and project metadata. This service implements neither a desktop workspace provider nor a GUI. A [live Debian test](verification.md#live-debian-test) confirmed that a dot can run commands and read a file without the desktop readiness loop. A fresh task from the intended dot is the end-to-end check.

[proof.py](../scripts/proof.py) creates a fresh read-only file and prints a task that omits its contents. The verifier checks the three returned lines against the local user, CPU architecture and file. With an explicit write test, a root-owned record binds a separate random filename to that challenge. A helper running as `dots-run` checks that the name is unused in the workspace before printing the prompt. Afterward it checks the file without printing its contents. It rejects symlinks, extra hard links, unexpected owners and mismatched data. These checks help catch a stale answer or a task on the wrong host. Another process with the same account could produce the file.

## Reconnect and login renewal

- The worker's Codex home is temporary. The supervisor retains the renewable login privately. Once a minute it checks the saved access-token fingerprint and expiry.
- With less than 24 hours left, it asks native `account/read` to refresh. It records an hourly retry deadline on disk first. RPC success alone is insufficient. The saved token must change and have more than 24 hours left.
- On a changed token the supervisor waits for a quiet moment or the last five minutes of the old token's lifetime, then closes the pipe. It estimates activity from child processes. This can miss file operations or race a new task. Rotation may interrupt work.
- Systemd restarts the pair after a normal rollover or an unexpected exit. A stopped service stays stopped. Invalid or expired credentials block the worker from receiving a new login.

The pipe carries a ChatGPT access token with broader scope than an executor-only credential. File permissions keep the refresh token out of the worker's home. They cannot guarantee the safety of a token in a compromised process. [Security and rollback](usage.md#what-the-dot-can-reach) cover the operating assumptions.
