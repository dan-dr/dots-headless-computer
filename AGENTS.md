# Working with this project

For deployment, follow [prompts/deploy.md](prompts/deploy.md). Use `./deploy.sh HOST` from a reviewed checkout on the owner’s computer when authorized. Never capture the private terminal or handle login codes. Completing sign-in registers the server and enables startup. Only the owner can approve access for the selected dot. For an existing installation, start with [prompts/troubleshoot.md](prompts/troubleshoot.md).

For development, read [the protocol](docs/protocol.md) and [the verification record](docs/verification.md). Use Python's standard library and POSIX shell. Run `./scripts/check.sh` before handoff. Run systemd tests only on a fresh disposable machine. Never include a real account, access code, login file, machine identifier, dot URL or private host in tests, screenshots, logs or commits.

Keep evidence separate for local commands, enrollment, connectivity, a specific dot's permission and a task returned by that dot. Document which checks used a simulated backend. Preserve existing identities and never repeat a registration or access request after an uncertain result.
