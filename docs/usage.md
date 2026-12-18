---
read_when:
  - Installing, checking or stopping a Linux computer for a dot.
---

# Set up a Linux server

Start with a clean VM you control. A dot can run real commands there. Pick a server without private files, credentials or sensitive network access that you would be unwilling to expose to that account.

## Requirements

- Linux x86-64 or ARM64 with a running systemd system manager, `systemd-analyze`, `useradd`, `nologin` and `/usr/bin/python3` 3.9 or later. [Tested distributions](verification.md) include Ubuntu and Debian.
- About 190 MiB to download and at least 650 MiB free while installing. The service has a 768 MiB memory limit and a 256-task limit. Leave room for the OS and your workload.
- Outbound HTTPS for GitHub release assets, ChatGPT sign-in, workspace and registry services, plus outbound WebSockets. The scripts use direct connections. A mandatory proxy or managed network policy needs separate review.
- A ChatGPT account eligible for [device sign-in](https://learn.chatgpt.com/docs/auth) and a dot with [computer access](https://learn.chatgpt.com/docs/dots/computers-and-apps). An API key, an SSH host or a Codex remote-control pairing alone cannot grant access to that dot.

A server behind Tailscale works like any other server with outbound internet access. Use your existing SSH alias or tailnet address to administer it. The installer does not change networking.

**Where will the server run?** Closing the SSH terminal after setup leaves the system service running. A local VM still depends on the laptop underneath it. For access while your laptop is asleep, choose an independent server with its own internet connection.

## Choose a setup path

Use **one** of these paths. Most owners can give [this prompt](../prompts/deploy.md) to an agent that runs on their laptop.

### From your laptop over SSH

The client requires macOS or Linux, Python 3.9+, `/usr/bin/ssh`, an existing trusted SSH host key and a route to the target. For automatic installation, the SSH account must already be root or authorized for noninteractive sudo. The server needs `tar` and `sha256sum`. Use a fresh Debian 13 VM if you have a choice.

Clone and review the repository on your laptop. Substitute your SSH alias for `my-server`.

```sh
git clone https://github.com/dan-dr/dots-headless-computer.git
cd dots-headless-computer
./deploy.sh my-server
```

The script checks the target before making changes. It transfers a fixed list of installer files over SSH, verifies their hashes, installs missing prerequisites and runs the local checks. The target needs no Git checkout. On a matching existing installation, the default command only checks status. Different installed files stop the process.

| Goal | Command on the laptop |
| --- | --- |
| Prepare a fresh host and leave it stopped before sign-in | `./deploy.sh --prepare-only my-server` |
| Finish a known preparation or check an existing grant privately | `./deploy.sh --resume my-server` |
| Verify the last selected dot again without prompting | `./deploy.sh --report my-server` |
| Use a terminal you opened yourself on a prepared host | `./connect.sh my-server` |

The helper disables SSH agent, X11 and port forwarding for these sessions. It does not edit SSH configuration or enroll a host key. If the SSH account needs a password for sudo, use the local instructions. Keep existing SSH restrictions.

### On the Linux server

Clone the same repository on the server and enter the directory. Inspect it before using sudo.

```sh
./setup.sh check
sudo ./setup.sh provision
```

`provision` checks for a clean systemd host and runs `deps` and `prepare`. The dependency helper uses apt, dnf or apk for missing packages. Package managers may add dependencies. On a compatible host where the packages are already installed, you can use `sudo ./setup.sh prepare` directly. Preparation creates the accounts, verifies the pinned release and leaves the unit inactive. To finish in the same private terminal use `sudo /opt/dots-headless-computer/setup.sh`. Omit sudo in a root shell.

To try the executor without installing a service, use `./setup.sh smoke` as a regular user. It needs an executable temporary filesystem. It downloads and checks the pinned package, starts a logged-out app-server and runs `uname -m` twice. The second command requests read-only files and restricted networking. The temporary home is discarded. Both `smoke` and `prepare` return exit code 3 if the executor rejects the restricted command. Setup stops before sign-in.

To use a cached release on Linux, pass `--archive /absolute/path/to/package.tar.gz` to `smoke`, `prepare`, `provision` or the private wizard. Use the architecture's `codex-package-*-unknown-linux-musl.tar.gz` from [Codex 0.179.0](https://github.com/openai/codex/releases/tag/rust-v0.179.0). Both paths use the same [size and SHA-256 checks](../scripts/release.py).

**Already connected?** Updating the checkout on your laptop does not update the server. Keep the checkout you deployed. If a newer one reports a mismatch, use your original checkout or run `sudo /opt/dots-headless-computer/setup.sh status` on the server. For a computer installed from the previous public pin, see [the 0.178.0 instructions](https://github.com/dan-dr/dots-headless-computer/tree/f75e652efd55f1cc9f3f1c3a51c8326b0f892d25). Do not register a replacement to resolve a version mismatch.

## Ubuntu 24.04

On a clean Ubuntu 24.04 VM, AppArmor can stop the Codex sandbox from creating its loopback interface. [OpenAI recommends the distro's Bubblewrap profile](https://learn.chatgpt.com/docs/sandboxing). If the restricted test fails, the wizard offers a separate `UBUNTU` confirmation before sign-in. You can also run just this step after preparation.

```sh
sudo /opt/dots-headless-computer/setup.sh ubuntu-sandbox
```

This affects **every user of `/usr/bin/bwrap`**. Use it on a dedicated VM. It can update APT indexes, install `bubblewrap` and download `apparmor-profiles`. It loads only the [hash-checked Ubuntu profile](../scripts/ubuntu_sandbox.py). It keeps the global namespace restriction enabled, refuses existing overrides and saves `/etc/apparmor.d/bwrap-userns-restrict` only after a successful retest. A failed retest unloads the new profile. The package stays installed.

If you decline, use a compatible VM such as Debian 13. For rollback after a successful change, stop the connector, check for other Bubblewrap users, then have the host administrator retire the added profile using the machine's AppArmor policy. The connector never removes a shared system package.

## Owner handoff

The desktop launcher requests a separate Terminal window on macOS, or an available graphical terminal on Linux. Use an unrecorded window you control. Sign-in codes belong only in the terminal and on the official OpenAI page. Keep them out of agent tools, shell arguments, CI, logs and chat. An agent with root on the server remains highly trusted.

1. **Sign in to ChatGPT.** When Codex displays the exact [device sign-in address](https://auth.openai.com/codex/device), the launcher asks the local default browser to open it. Enter the short code from the terminal. Use your dot’s account and workspace. Device login may require an account or administrator setting.
2. **Check the names and approve.** The server receives a name such as `Debian-a1b2c3d4`. The script registers it once, enables startup and waits for it to be online. If one dot can be selected, its name appears alongside the computer name. Type `y` only if both are correct. Pressing Enter declines. A verified existing grant needs no further consent.

Completing sign-in stores a renewable login on Linux. Declining dot access leaves the computer registered and online without a new grant. Use [stop](#take-it-offline) if you want it offline. Cancel with Ctrl-C. Completed steps persist.

**No private window appeared.** From a checkout on your laptop, run `./connect.sh my-server` yourself. Without a local checkout, use the following command and open the official device page manually.

```sh
ssh -t -a -x -o ClearAllForwardings=yes -o StrictHostKeyChecking=yes my-server sudo /opt/dots-headless-computer/setup.sh
```

**No unique dot.** Choose by number when offered. For a missing catalog, duplicate names or an incomplete list, paste the exact existing chat URL only at the terminal’s hidden prompt. It must have the form `https://chatgpt.com/dots/<uuid>~<32-hex-digits>` with no query or fragment. A name alone cannot identify the chat. To select a different existing dot explicitly, use `./connect.sh --link my-server` or `sudo /opt/dots-headless-computer/setup.sh setup-link` on the server. Stop on a denial or identity mismatch.

**The agent is waiting.** It checks for a new result for up to 20 minutes. The owner window remains private. A timeout does not retry enrollment or cancel a running setup. For an interrupted command, [inspect existing state](#troubleshooting) before resuming.

## Prove that the dot can use this host

The wizard prints a request and the expected result separately. It fills in a short computer name like `dev-01`. If you see `<computer>` or renamed it in ChatGPT, substitute its current name. Send **only the request** to the same dot. Look for `dots-run`, the server architecture and the random value shown privately on the server.

Generate a new check at any time with `sudo ./setup.sh verify`. This rotates a non-secret, read-only file in the service runtime. Other local users may read that file. A matching answer is a practical check against a stale reply or wrong machine. The value carries no authority.

**For agents with permission to send a test.** Run `./deploy.sh --request my-server` on the laptop. It generates a fresh file and prints the request without revealing the answer. Send only the request line to the intended dot. Pass its three plain output lines to `./deploy.sh --compare my-server` over standard input as data. Never execute a reply or substitute it into a shell command. The script compares the user and architecture, then the random file contents. It sends no messages. An agent working on the server can use `sudo ./setup.sh request` and `sudo ./setup.sh compare`.

**Optional write check.** Only if the owner authorizes a file write, use `./deploy.sh --request-write my-server` (on the server, `sudo ./setup.sh request-write`). The prompt asks the dot to copy the value into a new `reply-<random>.txt` file in the project folder if permitted. Use the same `--compare` command. It checks the file’s owner and contents separately from the dot’s answer. A missing file leaves writes unverified, even if the commands and read worked. Keep task restrictions in place.

Use `--compare` before restarting the service or generating another request. Either action expires the check. The small reply file stays in the project folder. The verifier never deletes project files.

On the server, run the commands below from the matching checkout or `/opt/dots-headless-computer`. They do not grant access or prove that a task ran.

| Command | What it checks |
| --- | --- |
| `sudo ./setup.sh status` | On a prepared host, checks the installation and local executor. After registration, returns a failure if the service is inactive or the registry reports anything except `connected`. |
| `sudo ./setup.sh report` | Fresh readback of the last verified dot and computer without printing names or links. Discovery must be available. |
| `sudo ./setup.sh inspect` | Private, interactive inspection of the selected dot. |
| `sudo ./setup.sh inspect-link` | Private inspection of a specific dot when discovery cannot identify it. |

## Where to put files

The executor starts in **`/var/lib/dots-run/workspace`**. The worker creates this private directory on its first start and reuses it on subsequent starts. Files here survive service restarts and reboots on a persistent disk. A task may select another directory, so ask for the full path when you need to find the result.

> On my Debian computer, create hello.txt in the default project folder if it doesn't exist. Put hello on one line. Tell me its full path. Stop if the task is read-only.

**Earlier installations** through [042cbec](https://github.com/dan-dr/dots-headless-computer/tree/042cbec3cc06565aabf3220f547d5fd7421d0260) start under `/run/dots-headless-computer/worker`, which clears on stop. For a persistent file on those versions, specify an absolute path under `/var/lib/dots-run`. Updating the client alone leaves your server unchanged.

**Why does a path under `/home` return `Permission denied`?** The service uses `ProtectHome=yes` to hide normal Linux home directories. Your dot runs as `dots-run`, even when you installed the connector over SSH as a different user. It cannot reach your SSH account's files there.

Use the [optional write test](#prove-that-the-dot-can-use-this-host) to check a write independently. A cloud task can impose a read-only filesystem even where the Linux account normally has write access.

To diagnose a failure, open the [original task](https://learn.chatgpt.com/docs/dots/tasks-and-memory) if available. Ask for the following checks there. Replace the directory with the exact parent of the file you tried to create.

> In this task, run `id -un` and `pwd`. Report the exit codes of `test -x /var/lib/dots-run/workspace` and `test -w /var/lib/dots-run/workspace`. Do not create files or change permissions.

Exit code 0 for `-x` and 1 for `-w` means the task can enter that directory but lacks write access there. A project subfolder can have different permissions from its parent. A separate read-only task can only tell you about its own access. Keep the restrictions in place. A new login or another grant will not change systemd's filesystem rules.

## What the dot can reach

| Location | Purpose |
| --- | --- |
| `/opt/dots-headless-computer` | Root-owned scripts and a pinned Codex package. No global CLI replacement. |
| `/etc/systemd/system/dots-headless-computer.service` | System service. Preparation leaves it disabled on a fresh install. |
| `/etc/dots-headless-computer/config.json` | Root-owned configuration readable by the login group. |
| `/var/lib/dots-auth` | Private home for the renewable login, registration and attempt records. The login is a plaintext file protected by Unix permissions. Protect disk images and backups too. |
| `/var/lib/dots-run/workspace` | Default project directory in the worker's private home. All tasks authorized on this computer use the same Linux account. Task permissions may still limit access. |
| `/run/dots-headless-computer` | Temporary service state and the verification file. Reset on service stop. |

The launcher starts as root to set up private runtime directories and switch identities. The supervisor runs as `dots-auth`. The native executor and command tasks run as `dots-run`, with a separate temporary Codex home. Neither service user gets sudo. The worker cannot open the saved login. It does receive a live ChatGPT access token through a pipe. Treat a compromise of the worker, the host or root as a risk to the account.

Systemd protects home directories, makes most of the filesystem read-only, provides private temporary storage and limits resources. The worker can still see readable system files and reach network services the host permits, potentially including cloud metadata or tailnet services. Command output and task files can reach ChatGPT. Review the VM and its network before granting access.

## Take it offline

1. Run `sudo ./setup.sh stop`. This disables boot startup and stops the local service. Confirm the unit is inactive. A task in progress may be interrupted.
2. In your dot's **Computers** panel, remove access for that computer. Repeat for any other dot you previously authorized. Verify each removal. Stopping the service leaves these grants in place.
3. If retiring the server, revoke its login using the account's security controls and review stored credentials, backups and local work before deleting anything. For a disposable VM, retire the VM after revocation.

To bring a stopped, still-authorized computer back online, use `sudo ./setup.sh start` and check `sudo ./setup.sh status`. Startup never issues a new grant. The installer does not remove other software, delete accounts or clear cloud registrations.

## Renew an expired login

Only the owner should do this. After confirming that a sign-in has expired or been revoked, run `sudo ./setup.sh stop` and then `sudo ./setup.sh relogin` in a private terminal. Sign in to the **original account and workspace**. The script checks the new login in a temporary private directory before asking for `REPLACE`. A canceled or mismatched login leaves the old file in place. The command keeps the computer registration and grants.

Run `sudo ./setup.sh start` and check `sudo ./setup.sh status`. If a token may have leaked, review account sessions and revoke the affected session. Updating the local file alone does not revoke the previous token.

## Troubleshooting

| Symptom | Action |
| --- | --- |
| No running systemd | Use `./setup.sh smoke` only. Move the service to a systemd host. |
| Host overrides systemd protections | Some containers change service settings globally. Leave the host policy in place and use a full VM. Check this before signing in. |
| Restricted task failed | On [Ubuntu 24.04](#ubuntu-2404), review the optional repair. Elsewhere check kernel, seccomp and user namespace support. Leave protections enabled. |
| Unknown installation, changed files, existing user or checksum mismatch | Stop. Check the original checkout and package version. This installer supports a fresh host or an identical installation. There is no automatic migration or in-place upgrade of older deployments. |
| Device sign-in unavailable or login rejected | Check device sign-in availability and account policy. Never copy browser cookies, pass tokens to an agent or substitute an API key. |
| Prior attempt, timeout or unexpected response | Inspect ChatGPT Computers and existing state before deciding what happened. Preserve the attempt file. A POST may have succeeded even if the response was lost. |
| Offline, disabled or restarting | Check the clock, disk space and outbound HTTPS and WebSockets. Use `systemctl show dots-headless-computer -p ActiveState -p SubState -p NRestarts -p Result`. Service output is suppressed to protect account data. |
| Local VM stopped answering after sleep | Wake the host and wait for the VM to resume. Check `./deploy.sh --report my-server` from the original checkout. If connected, use a fresh task to confirm recovery. Avoid registering another computer. |
| Online but “Open the app on this device” | Use `sudo ./setup.sh inspect` privately. If eligible and unattached, run the private wizard. Stop on a denial. |
| HTTP 404, challenge, changed thread or blocked grant | Verify the exact active chat in the same workspace. Retry only a read-only inspection after access recovers. Never create a replacement computer to work around an error. |
| Command or write denied | Check [where the file belongs](#where-to-put-files) and the task's permissions. Do not grant sudo, loosen permissions or disable the sandbox. |

Keep the checkout used for installation. Upstream changes can break the undocumented steps. [Protocol](protocol.md) explains what the client checks, and [verification](verification.md) distinguishes live results from local tests.
