# Diagnose an existing connector

> Use read-only checks on the named host. Identify the first failing step. Preserve the existing registration and grants. Redact personal data and stop before making changes.

On the owner’s laptop, use `./deploy.sh --report my-server` with the approved alias. On the server, use the matching checkout or `/opt/dots-headless-computer`. Check `./setup.sh check`, then `sudo ./setup.sh status` if authorized. An unknown layout needs its original instructions. Never run a fresh installer over it.

| Observation | Next check |
| --- | --- |
| Prepared only | With owner approval, use `./deploy.sh --resume my-server` on the laptop. For a [private fallback](../docs/usage.md#owner-handoff), use `./connect.sh my-server` in the owner’s terminal. |
| Restricted command failed | Explain the [Ubuntu 24.04 option](../docs/usage.md#ubuntu-2404) only if the installer offers it. Otherwise use a compatible VM. Leave host restrictions enabled. |
| Inactive or restarting | Check `systemctl show dots-headless-computer -p ActiveState -p SubState -p NRestarts -p Result`, disk space and clock. Ask before starting or changing anything. |
| Active but offline | Check outbound HTTPS, WebSocket restrictions and the [login diagnostics](../docs/usage.md#troubleshooting). Keep SSH and network rules intact. |
| Online | Check `sudo ./setup.sh report`. If discovery is unavailable, the owner can run `sudo ./setup.sh inspect-link` privately. |
| Attached | If the owner permits a real task, use `./deploy.sh --request my-server`, send only the request line to the intended dot and check the returned lines with `./deploy.sh --compare my-server`. If you cannot message it, give the owner the request. [Details](../docs/usage.md#prove-that-the-dot-can-use-this-host) |
| Permission denied under `/home` | The service hides home directories. Check `pwd` in the same task. New installs use [the worker workspace](../docs/usage.md#where-to-put-files) at `/var/lib/dots-run/workspace`. Older versions started in a temporary folder. Ask before changing a requested destination. A task may still prohibit writes. |
| Commands work but one operation fails | Record the specific task error and required access. Never add sudo, disable a sandbox, change file modes or assume a login shell exists. |

Keep secrets, raw HTTP responses, process arguments, dot URLs and private state files out of the report. Stop on an access denial, workspace mismatch, stale thread, failed exact lookup, challenge or uncertain POST. Only the optional discovery routes handle an unavailable listing. Preserve attempt records. Never impersonate a desktop, replace other grants or repeat enrollment to clear an error.
