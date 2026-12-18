"""Offline release and setup tests. No accounts, network, or writes outside temporary space."""

import contextlib
import hashlib
import io
import os
from pathlib import Path
import stat
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import install
import release


def digest(data):
    return hashlib.sha256(data).hexdigest()


def fake_archive(members):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:gz") as archive:
        for name, content in members:
            entry = tarfile.TarInfo(name)
            if content is None:
                entry.type = tarfile.SYMTYPE
                entry.linkname = "../../unexpected"
                archive.addfile(entry)
            else:
                entry.size = len(content)
                entry.mode = 0o6777
                archive.addfile(entry, io.BytesIO(content))
    return output.getvalue()


class InstallDocumentation(unittest.TestCase):
    def test_instructions_match_the_pinned_release(self):
        docs = Path(__file__).resolve().parents[1] / "docs"
        tag = "rust-v" + release.VERSION
        url = "https://github.com/openai/codex/releases/tag/" + tag
        for name in ("usage.md", "protocol.md", "verification.md"):
            with self.subTest(name=name):
                text = (docs / name).read_text(encoding="utf-8")
                if name == "verification.md":
                    # Preserve the dated results from earlier versions.
                    text = text.partition("## Current installer")[2].partition("\n## ")[0]
                self.assertIn(url + ")", text)
                if name == "protocol.md":
                    links = text.split("https://github.com/openai/codex/blob/")[1:]
                    self.assertTrue(links and all(link.startswith(tag + "/") for link in links))


class Releases(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name).resolve()
        self.target = self.directory / "package"
        self.archive = self.directory / "input.tar.gz"
        self.members = {"bin/codex": b"fake binary", "codex-path/rg": b"tool", "codex-package.json": b"{}"}
        self.contents = fake_archive([("../unexpected", b"never extract"), *self.members.items()])
        self.archive.write_bytes(self.contents)
        self.package = release.Package(
            len(self.contents),
            digest(self.contents),
            {k: (len(v), digest(v)) for k, v in self.members.items()},
        )

    def provide(self):
        with (
            patch.object(release, "machine", return_value="local"),
            patch.dict(release.PACKAGES, {"local": self.package}),
            patch.object(release.urllib.request, "build_opener", side_effect=AssertionError),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            release.provide(self.target, self.archive)

    def test_only_pinned_regular_files_and_fixed_modes(self):
        self.provide()
        for name, content in self.members.items():
            path = self.target / name
            self.assertEqual(path.read_bytes(), content)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o644 if name.endswith(".json") else 0o755)
        self.assertFalse((self.directory / "unexpected").exists())
        self.archive.unlink()
        self.provide()  # A valid existing package avoids the network entirely.

    def test_partial_oversize_or_tampered_download_never_installed(self):
        for content in [self.contents[:-1], self.contents + b"x", b"0" + self.contents[1:]]:
            self.archive.write_bytes(content)
            with self.assertRaises(RuntimeError):
                self.provide()
            self.assertFalse(self.target.exists())

    def test_invalid_tar_entries_rejected_even_for_verified_archive(self):
        members = list(self.members.items())
        for entries in [
            members[:-1],
            members + members,
            [("bin/codex", None), *members[1:]],
            [("bin/codex", b"X" * 11), *members[1:]],
        ]:
            with tempfile.TemporaryDirectory() as tmp, self.assertRaises(RuntimeError):
                release.unpack(io.BytesIO(fake_archive(entries)), Path(tmp), self.package)

    def test_never_replace_modified_or_untrusted_package(self):
        self.provide()
        target = self.target / "bin/codex"
        target.chmod(0o777)
        with self.assertRaises(RuntimeError):
            self.provide()
        target.chmod(0o755)
        target.parent.chmod(0o777)
        with self.assertRaises(RuntimeError):
            self.provide()
        target.parent.chmod(0o755)
        target.write_bytes(b"locally modified")
        with self.assertRaisesRegex(RuntimeError, "differs"):
            self.provide()
        self.assertEqual(target.read_bytes(), b"locally modified")

    def test_unexpected_on_path_executable_rejected(self):
        self.provide()
        (self.target / "codex-path/sh").write_bytes(b"unexpected")
        with self.assertRaisesRegex(RuntimeError, "Unexpected entry"):
            self.provide()

    def test_download_redirect_must_remain_on_release_hosts(self):
        for url in [
            "http://github.com/download",
            "https://github.com.bad.invalid/",
            "file:///tmp/nope",
            "https://example.invalid@github.com/",
        ]:
            with self.assertRaisesRegex(RuntimeError, "redirect"):
                release.ReleaseRedirect().redirect_request(None, None, 302, "", None, url)

    def test_unsupported_systems_fail_before_network(self):
        for system, machine in [("Darwin", "aarch64"), ("Linux", "armv7l")]:
            with (
                patch.object(release.platform, "system", return_value=system),
                patch.object(release.platform, "machine", return_value=machine),
                self.assertRaises(RuntimeError),
            ):
                release.machine()


class Setup(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        for name, file in (
            ("STAMP", "stamp"),
            ("UNIT_PATH", "service"),
            ("BASE", "opt"),
            ("CONFIG", "etc/config.json"),
            ("RUNTIME", "run"),
            ("HANDOFF", "handoff.json"),
            ("PACKAGE", "opt/package"),
        ):
            self.stack.enter_context(patch.object(install, name, self.root / file))

    def test_standalone_smoke_reports_restricted_failure_to_the_agent(self):
        with (
            patch.object(sys, "argv", ["setup.sh", "smoke"]),
            patch.object(install.os, "getuid", return_value=1000),
            patch.object(install.resource, "setrlimit"),
            patch.object(install.os, "umask"),
            patch.dict(install.os.environ),
            patch.object(install, "preflight"),
            patch.object(install, "check_space"),
            patch.object(install.release, "provide"),
            patch.object(install.smoke, "smoke", side_effect=[True, False]),
        ):
            install.main()
            with self.assertRaises(SystemExit) as failure:
                install.main()
            self.assertEqual(failure.exception.code, 3)

    def test_refuse_noninteractive_owner_step(self):
        for stream in ("stdin", "stdout", "stderr"):
            with contextlib.ExitStack() as stack:
                for name in ("stdin", "stdout", "stderr"):
                    fake = stack.enter_context(patch.object(install.sys, name))
                    fake.isatty.return_value = name != stream
                prepare = stack.enter_context(patch.object(install, "prepare"))
                with self.assertRaisesRegex(RuntimeError, "private terminal"):
                    install.wizard(None)
                prepare.assert_not_called()

    def test_conflicting_account_or_home_aborts_before_change(self):
        with (
            patch.object(install, "home", side_effect=lambda u: self.root / u),
            patch.object(install.subprocess, "run") as process,
        ):
            with (
                patch.object(install, "find_account", return_value=object()),
                self.assertRaisesRegex(RuntimeError, "name is in use"),
            ):
                install.create_layout()
            (self.root / install.AUTH).mkdir()
            with self.assertRaisesRegex(RuntimeError, "Refusing to take ownership"):
                install.create_layout()
            process.assert_not_called()
            self.assertFalse(install.BASE.exists())

    def test_mismatch_and_symlink_before_writes(self):
        install.BASE.mkdir()
        install.STAMP.touch()
        target = install.BASE / "enroll.py"
        target.write_text("private older version")
        with self.assertRaisesRegex(RuntimeError, "files differ"):
            install.validate_installation_files()
        self.assertEqual(target.read_text(), "private older version")
        target.unlink()
        target.symlink_to(install.HERE / "enroll.py")
        with self.assertRaisesRegex(RuntimeError, "files differ"):
            install.validate_installation_files()

    def test_existing_service_or_override_stops_setup(self):
        empty = "LoadState=not-found\nFragmentPath=\nActiveState=inactive\n"
        with patch.object(install.subprocess, "check_output", return_value=empty) as output:
            install.check_unit()
            for change in (
                "DropInPaths=/etc/override.conf",
                "UnitFileState=enabled",
                "LoadState=loaded",
                "FragmentPath=/usr/lib/service",
                "ActiveState=active",
            ):
                output.return_value = empty + change
                with self.assertRaises(RuntimeError):
                    install.check_unit()
            install.STAMP.touch()
            install.UNIT_PATH.touch()
            settings = "".join(f"{key}={value}\n" for key, value in install.PROTECTIONS.items())
            output.return_value = (
                f"LoadState=loaded\nFragmentPath={install.UNIT_PATH}\nNeedDaemonReload=no\n" + settings
            )
            install.check_unit()
            output.return_value += "DropInPaths=/usr/lib/systemd/system/service.d/defaults.conf\n"
            install.check_unit()
            output.return_value += "ProtectHome=no\n"
            with self.assertRaisesRegex(RuntimeError, "ProtectHome"):
                install.check_unit()

    def test_existing_group_is_a_conflict(self):
        with (
            patch.object(install.pwd, "getpwnam", side_effect=KeyError),
            patch.object(install.grp, "getgrnam", return_value=object()),
        ):
            self.assertTrue(install.find_account("fixture"))

    def test_bad_release_precedes_account_creation(self):
        with (
            patch.object(install, "check_new_layout"),
            patch.object(install, "create_layout") as create,
            patch.object(release, "provide", side_effect=RuntimeError("bad archive")),
            self.assertRaisesRegex(RuntimeError, "bad archive"),
        ):
            install.prepare(None)
        create.assert_not_called()
        self.assertFalse(install.BASE.exists())

    def test_incomplete_software_not_reported_as_prepared(self):
        with patch.object(install, "verify_layout"), self.assertRaisesRegex(RuntimeError, "Incomplete"):
            install.describe()

    def test_owner_handoff_needs_no_agent_checkout(self):
        pairs = list(install.installation_files())
        self.assertIn((install.HERE.parent / "setup.sh", install.BASE / "setup.sh", 0o755), pairs)
        with patch.object(install, "HERE", install.BASE):
            installed = list(install.installation_files())
            self.assertTrue(all(source.parent == install.BASE for source, _, _ in installed))
            self.assertEqual([(t, m) for _, t, m in pairs], [(t, m) for _, t, m in installed])
            with self.assertRaisesRegex(RuntimeError, "checkout"):
                install.install_example()

    def test_prepare_does_not_sign_in_start_or_grant(self):
        with (
            patch.object(install, "check_new_layout"),
            patch.object(install, "create_layout", side_effect=install.BASE.mkdir),
            patch.object(release, "provide", side_effect=lambda directory, archive: directory.mkdir()),
            patch.object(install, "write_system_file"),
            patch.object(install, "check_unit"),
            patch.object(install.subprocess, "run", return_value=Mock(returncode=0)) as process,
            patch.object(install, "run_as", return_value={}),
            patch.object(install, "as_login") as login,
            patch.object(install, "systemctl") as control,
        ):
            install.prepare(None)
            control.assert_not_called()
            login.assert_not_called()
            self.assertEqual(process.call_count, 2)

    def test_readonly_exec_probe_reports_host_policy_without_raw_output(self):
        for error, expected in (
            (b"SeccompInstall", "seccomp rejected"),
            (b"namespace", "namespace unavailable"),
            (b"RTM_NEWADDR", "loopback"),
            (b"", "host policy"),
        ):
            chunk = install.smoke.base64.b64encode(error + b" private detail").decode()
            req = Mock(
                side_effect=[
                    {"sandboxType": "linuxSeccomp"},
                    {
                        "chunks": [{"chunk": chunk, "stream": "stderr"}],
                        "exited": True,
                        "exitCode": 1,
                        "nextSeq": 1,
                    },
                ]
            )
            result = install.smoke.uname(req, "/", restricted=True)
            self.assertIn("WARN", result)
            self.assertIn(expected, result)
            self.assertNotIn("private detail", result)
            sandbox = req.call_args_list[0].args[2]["sandbox"]
            self.assertEqual(sandbox["permissions"]["network"], "restricted")
            self.assertEqual(sandbox["permissions"]["file_system"]["entries"][0]["access"], "read")

    def test_read_only_probe_rejects_unsandboxed_execution(self):
        for reply in [{}, {"sandboxType": "none"}]:
            req = Mock(return_value=reply)
            with self.assertRaisesRegex(RuntimeError, "sandbox selection"):
                install.smoke.uname(req, "/", restricted=True)

    def test_native_output_is_not_skipped_after_an_empty_or_partial_read(self):
        arch = release.platform.machine().encode() + b"\n"

        def chunk(n, data):
            return {"seq": n, "stream": "stdout", "chunk": install.smoke.base64.b64encode(data).decode()}

        calls = Mock(
            side_effect=[
                {"sandboxType": "linuxSeccomp"},
                {"chunks": [], "exited": False, "exitCode": None, "nextSeq": 1},
                {"chunks": [chunk(1, arch[:2])], "exited": False, "exitCode": None, "nextSeq": 2},
                {"chunks": [chunk(2, arch[2:])], "exited": True, "exitCode": 0, "nextSeq": 3},
            ]
        )
        self.assertIn("PASS", install.smoke.uname(calls, "/", restricted=True))
        cursors = [item.args[2]["afterSeq"] for item in calls.call_args_list[1:]]
        self.assertEqual(cursors, [None, 0, 1])

    def wizard(self, answers, existing=False, active=True):
        if existing:
            install.STAMP.touch()
            install.CONFIG.parent.mkdir()
            install.CONFIG.touch()
        for name in ("stdin", "stdout", "stderr"):
            self.stack.enter_context(patch.object(install.sys, name)).isatty.return_value = True
        self.stack.enter_context(patch("builtins.input", side_effect=answers))
        calls = Mock()
        for method in ["prepare", "as_login", "read_config", "stage_config", "start", "proof", "systemctl"]:
            self.stack.enter_context(patch.object(install, method, getattr(calls, method)))
        calls.stage_config.return_value = "my-server"
        calls.systemctl.return_value = active
        self.events = calls
        install.wizard(None)

    def test_no_reactivation_for_disabled_installation(self):
        with self.assertRaisesRegex(RuntimeError, "stopped or disabled"):
            self.wizard([], existing=True, active=False)
        self.events.as_login.assert_not_called()
        self.events.stage_config.assert_not_called()
        self.events.start.assert_not_called()

    def test_owner_sees_project_folder_after_connection(self):
        with patch("builtins.print") as announce:
            self.wizard([])
        folders = [
            call.args[0] for call in announce.call_args_list if "Default project folder" in call.args[0]
        ]
        self.assertEqual(
            folders,
            [
                "Default project folder: /var/lib/dots-run/workspace. The service hides /home. "
                "Tasks may be read-only."
            ],
        )

    def test_fresh_wizard_installs_then_connects_then_verifies(self):
        self.wizard([])
        names = [(name, args) for name, args, _ in self.events.mock_calls]
        self.assertEqual(
            names,
            [
                ("prepare", (None,)),
                ("as_login", ("login",)),
                ("stage_config", ()),
                ("start", ()),
                ("as_login", ("connect",)),
                ("proof", ("my-server",)),
            ],
        )

    def test_repeated_wizard_does_not_relogin_or_restart_active_service(self):
        self.wizard([], existing=True)
        self.events.start.assert_not_called()
        self.events.as_login.assert_called_once_with("connect")
        self.events.proof.assert_called_once_with("my-server")

    def test_request_can_be_copied_without_giving_away_the_answer(self):
        path = "/run/example/verification.txt"
        with contextlib.redirect_stdout(io.StringIO()) as output:
            install.task_proof.proof_request(path, "dev-01")
        lines = output.getvalue().strip().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertIn('computer "dev-01"', lines[1])
        self.assertIn("cat " + path, lines[1])
        self.assertNotIn("<computer>", lines[1])
        self.assertNotIn(install.WORKER, lines[1])

    def test_request_does_not_interpolate_free_form_text(self):
        for label in ('"another host"', "name\nextra", "name; another", "x" * 64, None):
            with contextlib.redirect_stdout(io.StringIO()) as output:
                install.task_proof.proof_request("/run/file", label)
            lines = output.getvalue().strip().splitlines()
            self.assertEqual(len(lines), 2)
            self.assertIn("computer <computer>", lines[1])
            self.assertNotIn(str(label), lines[1])

    def test_inactive_service_has_no_proof(self):
        with (
            patch.object(install, "systemctl", return_value=False),
            self.assertRaisesRegex(RuntimeError, "Start"),
        ):
            install.proof()
        self.assertFalse(install.RUNTIME.exists())

    def test_comparison_rejects_wrong_host_and_stale_result_independently(self):
        current = b"abc1234567890abc"
        path = self.root / "example.txt"
        path.write_bytes(current + b"\n")
        path.chmod(0o444)
        for reply, command, read in [
            (b"dots-run\nx86_64\n" + current, True, True),
            (b"dots-run\r\nx86_64\r\n" + current + b"\r\n", True, True),
            (b"other\nx86_64\n" + current, False, True),
            (b"dots-run\naarch64\n" + current, False, True),
            (b"dots-run\nx86_64\n0123456789abcdef", True, False),
            (b"other\naarch64\n0123456789abcdef", False, False),
        ]:
            with (
                self.subTest(command=command, read=read),
                patch.object(install.task_proof, "target", return_value=path),
                patch.object(release, "machine", return_value="x86_64"),
                contextlib.redirect_stdout(io.StringIO()) as output,
                contextlib.nullcontext()
                if command and read
                else self.assertRaisesRegex(RuntimeError, "mismatch"),
            ):
                install.task_proof.compare(install.RUNTIME, reply)
            report = output.getvalue()
            self.assertEqual("Command output matches." in report, command)
            self.assertEqual("File value matches." in report, read)
            self.assertIn("Write access untested.", report)
            self.assertNotIn(current.decode(), report)
            self.assertNotIn("0123456789abcdef", report)

    def test_root_verification_refuses_symlinks(self):
        install.RUNTIME.mkdir()
        (install.RUNTIME / "verification.txt").symlink_to(self.root / "unrelated")
        info = install.RUNTIME.stat()

        def info_as_root(path, *args, **kwargs):
            if path == install.RUNTIME:
                return os.stat_result((*info[:4], 0, *info[5:]))
            return original_stat(path, *args, **kwargs)

        original_stat = Path.stat
        with (
            patch.object(install, "systemctl", return_value=True),
            patch.object(Path, "stat", info_as_root),
            self.assertRaisesRegex(RuntimeError, "verification file"),
        ):
            install.proof()
        self.assertFalse((self.root / "unrelated").exists())


if __name__ == "__main__":
    unittest.main()
