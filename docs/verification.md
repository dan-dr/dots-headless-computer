---
read_when:
  - Evaluating compatibility or deciding whether a test proves a working dot connection.
---

# What has actually run

## Current installer

New installations pin [Codex 0.179.0](https://github.com/openai/codex/releases/tag/rust-v0.179.0) for Linux x86-64 and ARM64. The [package manifest](../scripts/release.py) checks the archive and each installed file. The [live dot test](#live-debian-test) used 0.178.0.

On December 18, 2026 the [Debian 13 VM tests](#one-command-debian-test) passed on both architectures. They used the real CLI and systemd with a simulated account, workspace and registry. OpenSSH setup ran twice with one consent. The service restarted with the same test identity. Separate tests verified login renewal, reconnect after a dropped connection and a heartbeat after 30 seconds.

The [file test](../tests/linux/service.py) reads the starting directory from the native handshake. It asks for the same relative filename twice. The read-only task must fail to create it. A task with permission to write in `/var/lib/dots-run/workspace` must succeed. Both tasks must lack access to `/home`. The [service test](../tests/linux/verify.py) checks the file after worker exit and a service restart. Only the test sets these permissions. For a live dot, [check the actual task](usage.md#where-to-put-files).

## December 17, 2026

These tests used [Codex 0.178.0](https://github.com/openai/codex/releases/tag/rust-v0.178.0). The inspected desktop package was `26.1212.41730`. The desktop and Linux CLI are separate builds.

| Environment | Result | What it establishes |
| --- | --- | --- |
| Debian 13.8 full VMs, x86-64 and ARM64 | Passed | Fresh and repeated preparation, ordinary and restricted `uname -m` with the real executor. Both probes also passed with the service protections. |
| Ubuntu 24.04.5 full VMs, x86-64 and ARM64 | Passed with the optional [Ubuntu profile](usage.md#ubuntu-2404) | Both images initially blocked Bubblewrap. Declining left the system unchanged. Accepting installed the distro binary and profile. Both probes then passed with the service protections and the global namespace restriction still enabled. |
| OrbStack containers | Local test only | Verified the official download on ARM64 and dependency installation on x86-64. Global unit settings weakened service protections. Setup stops before login on such hosts. |
| Disposable systemd fixture | Passed with a synthetic login | Separate service UIDs, private credential storage, access-token pipe, no effective capabilities, restart after worker exit and a clean stop. The fixture replaces the remote executor and has no network. It uses a local worker to exercise the optional reply file check. |
| Local device sign-in and renewal | Passed with a synthetic login | The real Codex CLI signed in with a local test issuer, rotated a test refresh token and confirmed the same owner after restarting its app-server. |
| Fresh Debian 13.8 x86-64 VM with a live account | [Commands and read passed](#live-debian-test) | The owner signed in, registered the computer and approved access. An existing dot returned the correct Linux user, architecture and random file contents. |
| Owner terminal on Linux ARM64 and x86-64 | Passed with a synthetic login | The shorter wizard ran twice. It named the machine, discovered the dot, requested one consent and verified the result. The simulated backend received one registration and one grant. An independent report succeeded. A separate hidden-link inspection kept the URL out of output. |
| OpenSSH on fresh Debian 13 x86-64 and ARM64 VMs | Passed with a synthetic login | On loopback, the installer verified a temporary host key, transferred the fixed file list, used a cached copy of the pinned package, checked installed hashes, ran twice and cleaned up staging. An interactive SSH terminal triggered a mock browser opener once. The native login client and shorter wizard ran inside this terminal with a test issuer and a simulated workspace. |
| macOS Terminal, system Python 3.9 | Passed with a simulated browser opener | A private terminal started from a checkout path containing spaces, recognized the exact sign-in address, then closed the child session without an extra keypress. The test did not sign in. |
| Isolated HTTPS and WebSocket registry, both CPU architectures | Passed with a synthetic login | The real executor submitted a public key, reconnected after a dropped socket, sent a ping after 30.1 seconds and exited on pipe closure. It left no worker login file. |
| [Unkernel](https://unkernel.dev/) hosted terminal | Passed | The Linux ARM64 binary ran a local executor and returned `aarch64` from the guest. PID 1 was `kw-init`. |
| [Unkernel SDK](https://github.com/pithings/unkernel/releases/tag/v0.3.0-261211-8c60aa6), Debian ARM64 | Passed | Installed Python, refused persistent installation without systemd, then completed both logged-out command probes from the pinned archive. |
| Separate Chrome experiment, executor inside the Unkernel guest | Passed with a synthetic login | The guest verified TLS to the public sign-in and connector hosts via a local transport. With a loopback test issuer and registry, the native CLI signed in, renewed a test credential, reconnected and sent a heartbeat after 30 seconds. No real dot was connected to the tab. |
| [Optional Unkernel tab](../examples/unkernel/README.md) in Chrome | Passed from the host CLI | Paired one tab, read a file created inside it, appended from the CLI, compared the hash in both places, received exit code 17 and verified rejection after unpairing. |
| Interactive Unkernel example in the ChatGPT in-app browser | Passed from the host CLI | The documented commands returned `aarch64` and `hello-from-debian`. Only the loopback interface was present. Stopping the demo removed the socket. |
| SSH helper in a private VM network | Passed with a simulated tab | The OpenSSH client verified a temporary host key, forwarded the port, started the helper, paired one tab and passed a command and result back and forth. Both listening ports closed on exit. |
| Native executor to demo socket on ARM64 | Task-dependent | An ordinary `process/start` returned a simulated tab's file. The same command with read-only files and restricted networking received `Operation not permitted`. |

### Live Debian test

The VM ran Codex 0.178.0 as a system service without a desktop. The owner signed in through the official device page and used an earlier wizard that asked for a computer name and a private dot link. The registry reported connected. The selected dot’s computer list confirmed task permission. Other attachments stayed in place.

After approval, the installer wrote 16 random hex digits to `/run/dots-headless-computer/verification.txt`. We sent the existing dot the computer name, the path and three commands. The request omitted the expected value. We checked the reply against the VM through a separate management channel.

| Check | Result |
| --- | --- |
| `id -un` and `uname -m` | The dot returned `dots-run` and `x86_64`. |
| File read | All 16 digits matched the guest file. |
| Home directories | A later request to create a file under `/home` returned `Permission denied`. The service hides that directory. |
| Worker directory | On this earlier build, the dot started in `/run/dots-headless-computer/worker`. It could enter the worker's home but `test -w` returned 1. That read-only task attempted no write. The [new default folder](usage.md#where-to-put-files) has yet to be tested by a live dot. |

**Open checks.** Automatic discovery and the shorter desktop handoff have been tested with a simulated account. We have yet to run them together on a live account. The host CLI can control an Unkernel tab, but a cloud dot task may be unable to reach the socket.

## Reproduce the checks

Run `./scripts/check.sh` in a clean checkout for tests that require no login. On a Linux host run `./setup.sh smoke` as a regular user. It runs the actual pinned CLI, with no ChatGPT credentials.

### One-command Debian test

From a clean Git clone on Linux, run this as a regular user. Choose `arm64` instead of `amd64` to test ARM64.

```sh
./tests/linux/vm.sh amd64
```

For hardware acceleration on an x86-64 Linux host where your regular user already
has read and write access to `/dev/kvm`, add `--kvm`. The default remains software
emulation. The hosted AMD64 job selects KVM when available. If necessary it
grants the runner user temporary access to the device on the disposable runner
and removes that entry on exit. The ARM64 job still uses software emulation. Both paths
boot the same pinned images with the same checks, snapshot mode and no guest NIC.
An explicit KVM request fails if the device or architecture is unsuitable.

This boots a fresh [Debian 13 cloud image](https://cloud.debian.org/images/cloud/trixie/20261209-2687/) in QEMU and runs the SSH, owner, systemd and transport tests below. It uses the committed files from `git archive`. The guest has no network adapter, shared folders or real account. The runner passes a [boot-only systemd drop-in](https://manpages.debian.org/trixie/systemd/systemd-debug-generator.8.en.html) through [SMBIOS](https://systemd.io/CREDENTIALS/) to wait only if the guest has a network device other than loopback. The TEST-BOOT marker reports guest uptime at the first check along with the network wait unit’s load state and condition result. On firmware that ignores this setting, the guest may still wait two minutes. Expect several more minutes for the checks. The test removes its temporary disk when it exits. Look for `===TEST-DONE:0===`.

Allow about 540 MB of downloads, 2 GiB of temporary disk and 2 GiB of RAM. The host needs Python 3.9+, Git, curl, `genisoimage` and `qemu-system-x86` or `qemu-system-arm`. For ARM64 it also needs `qemu-efi-aarch64`. The [CI workflow](../.github/workflows/checks.yml) installs the runner tools on a disposable host. You can avoid downloads by adding `--cache /path/to/dir` with both dated Debian and Codex files under their upstream filenames. The [runner](../tests/linux/vm.py) checks file sizes and digests before boot.

The runner uses `/var/tmp` unless you set `TMPDIR`. Choose a disk-backed directory. On a host with a 2 GiB memory limit and a RAM-backed `/tmp`, the kernel killed QEMU during package verification. This affects the VM test only.

### Run individual tests

For the service test use only a **fresh disposable systemd VM** with no previous connector. These commands create two service accounts, install software under `/opt` and run a network-isolated test unit. Discard the VM afterward.

```sh
sudo ./setup.sh prepare
sudo ./setup.sh prepare
sudo ./setup.sh status
sudo /usr/bin/python3 -ISB tests/linux/verify.py --disposable
./tests/linux/transport.sh
```

Use Debian 13 for the shortest path. If Ubuntu preparation exits with code 3, review [the optional profile](usage.md#ubuntu-2404) before proceeding. Run the last command as a regular user with sudo access. It needs `unshare`, `runuser`, `ip` and OpenSSL. Its temporary network namespace has only loopback. The test issues a local certificate for its own process. It leaves the host's trust store unchanged.

For the real account check, follow the [private wizard](usage.md#owner-handoff). Send the generated task to the exact dot. A fresh matching result after a planned service restart is stronger evidence than an online indicator. Never reboot a shared machine just to run a test.

### Test SSH without a ChatGPT account

Use a **second fresh Debian 13 cloud VM** with a `debian` user that already has passwordless sudo. It needs OpenSSH client and server, Python 3, `unshare`, `ip`, the [prerequisites](usage.md#requirements) and a checkout readable by `debian`. Stage the matching [Codex Linux package](https://github.com/openai/codex/releases/tag/rust-v0.179.0) at an absolute path without spaces. Run from the repository root.

```sh
sudo ./tests/linux/ssh.sh --disposable /srv/media/package.tar.gz
```

This installs the connector and two local accounts. The test starts a temporary SSH server in a loopback-only network namespace, checks a temporary host key, runs preparation twice and tests the owner dialogue over SSH. It substitutes a cached package, a local login issuer, a simulated workspace, service controls and a mock browser opener. It never uses an owner's keys or changes the existing SSH service. Discard the VM afterward.

## Earlier live installation

In November 2026 an older installation using `0.167.0-alpha.4.1` and a desktop-derived login connected an existing dot. That dot ran commands, created a disposable file and updated it in a later message. Independent server reads matched the reported contents and checksums. Some other tasks had read-only mounts or could not access a systemd user bus.

The same installation reconnected after a reboot, native process failure and credential rotation. A profile lookup intermittently returned HTTP 404. These observations motivated the current identity checks, restart policy and verification command. They do not prove compatibility for a new account, long-term unattended renewal or GUI control.
