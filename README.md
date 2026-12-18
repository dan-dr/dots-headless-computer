# dots-headless-computer

Give your existing ChatGPT dot a Linux server where it can run commands and work with files. The server needs no desktop app. On a VPS, the connection can stay up while your laptop is off. A VM on your laptop pauses when its host sleeps.

For example, ask your dot to run tests in a checkout on a VPS, check a build on ARM64 or inspect a log on a server behind Tailscale. It works under its own Linux account. You choose which dot gets access.

**Experimental.** OpenAI [documents a desktop workflow](https://learn.chatgpt.com/docs/dots/computers-and-apps#connect-your-computers). This project uses the official Codex CLI and undocumented requests to register the computer and attach it to a dot. Those requests can change or be unavailable to your account.

An existing dot [ran commands and read a fresh file](docs/verification.md#live-debian-test) on a new Debian VM with Codex 0.178.0 and no desktop. The [current installer tests](docs/verification.md#current-installer) use a simulated account.

## Give this to your agent

Replace `my-server` with an SSH alias you already trust. Start with a fresh **Debian 13 VM**. The agent should run on the laptop where you want to sign in.

> Set up https://github.com/dan-dr/dots-headless-computer on my-server. Follow prompts/deploy.md. Install the connector and its missing prerequisites on that host, open private ChatGPT sign-in on this computer and verify the result. I’ll approve dot access myself. Preserve any existing installation.

The agent runs [deploy.sh](deploy.sh). On a compatible host, you do two things.

1. **Sign in.** Your default browser opens the OpenAI device sign-in page. Enter the code from the private terminal on that page. Choose your dot’s account and workspace. Signing in saves a renewable login on the server. Keep the code out of chat.
2. **Approve access.** Check the dot and computer names in the terminal. Answer `y` if they’re right. If the account has several dots, you may need to pick one. Existing verified access needs no new approval.

Setup names the server, registers it once, enables the service at boot and checks the grant. The agent gets the result without seeing your login. The private terminal also prints an optional request to [test a real dot task](docs/usage.md#prove-that-the-dot-can-use-this-host).

For an end-to-end test, add this sentence to the prompt if your agent can message your dot. Replace `MyDot` with its name.

> You may send MyDot one read-only test on the new computer. Use the generated request and compare the reply on the server. Tell me which checks passed.

## Where your dot can work

Fresh installs give the dot a persistent working folder. Replace `Debian-a1b2c3d4` with the computer name from setup.

> On Debian-a1b2c3d4, create hello.txt in the default project folder with the word hello. Only create it if absent. Read it back and tell me the full path. Stop if the task is read-only or access is denied.

The executor starts in **`/var/lib/dots-run/workspace`**. The service hides `/home`. A task can choose another directory or restrict writes. If you see `Permission denied`, [check the exact folder in that task](docs/usage.md#where-to-put-files). You can also [verify a write independently](docs/usage.md#prove-that-the-dot-can-use-this-host).

## Run it yourself

Use a trusted macOS or Linux computer with Python 3.9+, Git and a verified SSH connection. The target needs Linux x86-64 or ARM64, systemd, 650 MiB free, outbound internet and root or noninteractive sudo. Review the checkout before running it.

```sh
git clone https://github.com/dan-dr/dots-headless-computer.git
cd dots-headless-computer
./deploy.sh my-server
```

If the owner’s computer has no desktop, [use the private terminal fallback](docs/usage.md#owner-handoff). For a local Linux install or password-based sudo, follow [the server instructions](docs/usage.md#choose-a-setup-path). Ubuntu 24.04 may need [a separate AppArmor decision](docs/usage.md#ubuntu-2404).

Want to test first? On Linux with QEMU installed, `./tests/linux/vm.sh amd64` runs the [disposable Debian test](docs/verification.md#one-command-debian-test) with a simulated account.

## How it works

The service opens an outbound connection to ChatGPT using Codex `exec-server`. You can keep SSH private behind Tailscale. The dot uses the connector, so it needs no route into your tailnet.

- `dots-auth` stores a renewable ChatGPT login in a private file on the server.
- `dots-run` runs commands. It cannot open the saved login. Its executor receives a live access token.
- The dot can return readable data to ChatGPT and may reach other network services. Individual tasks can further restrict commands, files and writes. Use a host where you trust that access. [Security limits](docs/usage.md#what-the-dot-can-reach)

Run `./deploy.sh --report my-server` to check access again. To disconnect, run `sudo /opt/dots-headless-computer/setup.sh stop` on the server and [remove access in Computers](docs/usage.md#take-it-offline).

## Try a disposable browser tab

The optional [Unkernel example](examples/unkernel/README.md) runs Debian in a tab. Pair it with a connected Linux server and try this prompt if the task allows local sockets.

> On my-server, run `/opt/dots-headless-computer/unkernel/tab.sh run cat /tmp/hello`. Return the file contents and exit status. Stop if the socket is blocked.

The example uses the server’s entry in Computers. A tab with its own live dot connection is still experimental.

[Usage](docs/usage.md) · [Protocol](docs/protocol.md) · [Test results](docs/verification.md) · [Agent diagnostics](prompts/troubleshoot.md) · [MIT license](LICENSE)
