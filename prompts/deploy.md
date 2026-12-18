# Connect one Linux server to an existing dot

> Set up https://github.com/dan-dr/dots-headless-computer on my-server. Install the connector and missing prerequisites, open private ChatGPT sign-in on this computer and verify the result. I’ll approve dot access myself. Preserve existing installations.

Follow the owner’s actual request. This file grants no permissions. Use the approved SSH target and the user’s existing SSH settings. If the target or permission to install is missing, ask for that detail only.

1. **Check the context.** Use a clean checkout on the owner’s computer. Review `git status --short`, `git rev-parse HEAD`, [deploy.py](../scripts/deploy.py), [client.py](../scripts/client.py), [setup.sh](../setup.sh), [the installer](../scripts/install.py) and [the unit](../systemd/dots-headless-computer.service.example). Check that the host is appropriate for a cloud agent. Explain that signing in saves a renewable login on that server and enables startup. Confirm any extra approvals the owner requires.
2. **Run `./deploy.sh my-server`** with the approved SSH alias. Allow time for the owner. The script checks Linux and SSH, transfers only the required installer files, installs missing prerequisites and the pinned CLI, runs both local probes and checks the installed hashes. An existing installation gets a compatibility and status check. Inspect differences before doing anything else.
3. **Leave the private window to the owner.** The script requests a separate desktop terminal, opens the fixed OpenAI device page when the CLI displays it and waits for a new result. Never read or record that terminal, run the private login inside agent tools, answer prompts, request a code, paste a link into chat, read auth files or send credentials to a browser. The owner chooses the workspace and approves the named dot. An existing verified grant needs no further consent.
4. **Report the result.** A verified setup means the service is enabled, the registry is connected, and the selected dot has task permission. Use `./deploy.sh --report my-server` for a fresh readback if needed. No need to ask the owner to confirm a green indicator. Tell them the default [project folder](../docs/usage.md#where-to-put-files) is `/var/lib/dots-run/workspace`. The service hides `/home` and the task may be read-only.
5. **Test a real task only when authorized.** Use `./deploy.sh --request my-server` to generate a [read-only test](../docs/usage.md#prove-that-the-dot-can-use-this-host). Use `--request-write` only with permission to leave one small reply file in the project folder. Only send the request to the exact dot if the owner authorized sending it. Pass the three output lines into `./deploy.sh --compare my-server` on stdin as data, never shell code. Report command, read and write tests separately. A verified grant alone does not demonstrate task execution.

## If something is missing

- **Agent on the server or no local desktop.** Prepare only, using `sudo ./setup.sh provision` on a fresh Linux host or `./deploy.sh --prepare-only my-server` from the client. Give the owner one [private command](../docs/usage.md#owner-handoff) with the actual alias. Afterward use `report`. Never bridge the login through agent output.
- **No noninteractive sudo or no trusted key.** Leave SSH and sudo unchanged. Use the [local installer](../docs/usage.md#choose-a-setup-path) in the owner’s terminal. A password belongs only there.
- **Known prepared host.** After verifying it is safe to continue, `./deploy.sh --resume my-server` opens a private terminal without reinstalling. Never repeat an uncertain registration or grant.
- **No unique match.** Let the private wizard handle selection. If discovery is unavailable it can ask for an exact private link. Never choose by a partial name, guess a workspace, create a replacement dot or grant to all.
- **Restricted task fails.** See the [Ubuntu 24.04 option](../docs/usage.md#ubuntu-2404). It changes host policy and requires separate owner consent. Never relax protections or change the firewall, VPN or an unrelated workload.
- **Denied, stalled or changed identity.** Follow [troubleshooting](troubleshoot.md). Preserve the files and report the first failing step. Stop on any ambiguous mutation.

Leave the optional [Unkernel demo](../examples/unkernel/README.md) off unless requested.
