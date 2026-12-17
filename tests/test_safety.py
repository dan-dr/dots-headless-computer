"""Offline regression checks. Synthetic identities, temporary files, no network."""

import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import warnings

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"


def module(name):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / (name + ".py"))
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


connector = module("connector")
THREAD = "00000000-0000-0000-0000-000000000001"
DOT = "00000000-0000-4000-8000-000000000002~" + "1" * 32


class FakeAPI:
    def __init__(self, row, *, admin=False, after=None, ambiguous=False, profile=None):
        self.row, self.admin, self.after = row, admin, after
        self.ambiguous, self.calls = ambiguous, []
        self.profile = profile or dict(
            id=DOT, status="active", display_name="Example", active_root_thread_id=THREAD
        )
        self.thread = THREAD
        self.blocked = None

    def check_local_access(self):
        pass

    def request(self, path, method="GET", body=None, registry=False):
        self.calls.append((method, path))
        if method == "POST":
            if self.ambiguous:
                raise TimeoutError("synthetic ambiguous response")
            return {}
        if path == "/tbo/" + DOT:
            return self.profile
        posted = any(method == "POST" for method, _ in self.calls)
        rows = (
            self.after
            if posted and self.after is not None
            else [self.row, dict(environment_id="other", is_attached=True)]
        )
        return dict(
            local_computer_access_disabled_by_admin=self.admin,
            thread_id=self.thread,
            add_device_blocked_reason=self.blocked,
            computers=rows,
        )

    @property
    def posts(self):
        return [call for call in self.calls if call[0] == "POST"]


class ConnectorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.home = Path(self.temp.name)
        self.config = dict(home=str(self.home), environment_id="env")
        self.row = dict(
            environment_id="env", kind="user", is_attached=False, can_connect=True, status="connected"
        )

    def grant(self, api):
        return connector.grant(api, self.config, DOT, "Example")

    def test_dot_link_never_falls_back_to_echoed_input(self):
        def fallback(prompt):
            warnings.warn("Cannot hide", connector.getpass.GetPassWarning, stacklevel=2)
            self.fail("echoed prompt")

        with (
            patch.object(connector.sys, "stdin") as stdin,
            patch.object(connector.sys, "stderr") as stderr,
            patch.object(connector.getpass, "getpass", side_effect=fallback),
            self.assertRaisesRegex(RuntimeError, "Cannot hide"),
        ):
            stdin.isatty.return_value = stderr.isatty.return_value = True
            connector.read_target()

    def test_attached_is_idempotent(self):
        api = FakeAPI(dict(self.row, is_attached=True, can_use_for_tasks=True))
        self.assertEqual(self.grant(api), dict(attached=True, changed=False))
        self.assertEqual(api.posts, [])

    def test_denials_never_post(self):
        cases = [
            (self.row, True),
            (self.row, None),
            (dict(self.row, can_connect=False), False),
            (dict(self.row, status="offline"), False),
            (dict(self.row, is_attached=True, can_use_for_tasks=False), False),
        ]
        for row, admin in cases:
            with self.subTest(row=row, admin=admin):
                api = FakeAPI(row, admin=admin)
                with self.assertRaises(RuntimeError):
                    self.grant(api)
                self.assertEqual(api.posts, [])

    def test_ambiguous_post_leaves_one_marker_and_prevents_retry(self):
        api = FakeAPI(self.row, ambiguous=True)
        with self.assertRaises(TimeoutError):
            self.grant(api)
        with self.assertRaisesRegex(RuntimeError, "Prior attempt"):
            self.grant(api)
        self.assertEqual(len(api.posts), 1)
        markers = list(self.home.glob(".local/state/dots-headless-computer/*.json"))
        self.assertEqual(len(markers), 1)
        self.assertEqual(
            json.loads(markers[0].read_text()), dict(attempted=True, environment_id="env", thread=THREAD)
        )

    def test_success_preserves_other_attachments(self):
        api = FakeAPI(
            self.row,
            after=[
                dict(self.row, is_attached=True, can_use_for_tasks=True),
                dict(environment_id="other", is_attached=True),
            ],
        )
        self.assertTrue(self.grant(api)["other_attachments_preserved"])
        self.assertEqual(len(api.posts), 1)
        self.assertIn("expected_thread_id=" + THREAD, api.posts[0][1])

    def test_changed_attachment_set_rejected(self):
        for other in [[], [dict(environment_id="unexpected", is_attached=True)]]:
            with self.subTest(other=other), tempfile.TemporaryDirectory() as home:
                self.config["home"] = home
                api = FakeAPI(
                    self.row, after=[dict(self.row, is_attached=True, can_use_for_tasks=True)] + other
                )
                with self.assertRaisesRegex(RuntimeError, "Attachment set"):
                    self.grant(api)

    def test_identity_mismatch_never_posts(self):
        for updates in [dict(id="different"), dict(status="paused"), dict(display_name="different")]:
            profile = dict(id=DOT, status="active", display_name="Example", active_root_thread_id=THREAD)
            profile.update(updates)
            api = FakeAPI(self.row, profile=profile)
            with self.assertRaises(RuntimeError):
                self.grant(api)
            self.assertEqual(api.posts, [])

    def test_config_checksum_modes_and_symlink(self):
        binary = self.home / "native"
        binary.write_bytes(b"synthetic binary")
        config = dict(
            self.config,
            binary=str(binary),
            binary_sha256=hashlib.sha256(binary.read_bytes()).hexdigest(),
            runtime=str(self.home / "run"),
        )
        path = self.home / "config.json"
        path.write_text(json.dumps(config))
        path.chmod(0o600)
        self.assertEqual(connector.load_config(path), config)
        path.chmod(0o622)
        with self.assertRaises(RuntimeError):
            connector.load_config(path)
        path.chmod(0o600)
        binary.write_bytes(b"changed")
        with self.assertRaisesRegex(RuntimeError, "checksum"):
            connector.load_config(path)
        link = self.home / "link"
        link.symlink_to(path)
        with self.assertRaisesRegex(RuntimeError, "symlinks"):
            connector.load_config(link)

    def test_credentials_require_refresh_tokens_and_private_modes(self):
        self.home.chmod(0o700)
        directory = self.home / ".codex"
        directory.mkdir(mode=0o700)
        auth = directory / "auth.json"
        auth.write_text(
            json.dumps(
                dict(
                    auth_mode="chatgpt",
                    tokens=dict(access_token="synthetic", refresh_token="synthetic", id_token="synthetic"),
                )
            )
        )
        auth.chmod(0o600)
        connector.check_credentials(self.config)
        auth.chmod(0o644)
        with self.assertRaisesRegex(RuntimeError, "private"):
            connector.check_credentials(self.config)
        auth.chmod(0o600)
        auth.write_text(json.dumps(dict(auth_mode="chatgpt", tokens=dict(access_token="synthetic"))))
        with self.assertRaisesRegex(RuntimeError, "refresh-capable"):
            connector.check_credentials(self.config)

    def test_native_auth_uses_file_store_and_chatgpt_mode(self):
        config = dict(self.config, binary="/synthetic/native", runtime="/synthetic/runtime")
        args = connector.native_args(config)
        self.assertIn('cli_auth_credentials_store="file"', args)
        self.assertIn('forced_login_method="chatgpt"', args)
        with patch.object(connector.Path, "mkdir"):
            env = connector.environment(config)
        self.assertEqual(env["CODEX_HOME"], str(self.home / ".codex"))
        self.assertNotIn("OPENAI_API_KEY", env)
        self.assertNotIn("CODEX_API_KEY", env)

    def test_backend_origin_and_routing_rejected_before_network(self):
        for origin, routing in [
            ("https://unrecognized.chatgpt.com", "NO_CONSTRAINT"),
            ("https://gov.chatgpt.com", "NO_CONSTRAINT"),
            ("https://chatgpt.com:8443", "NO_CONSTRAINT"),
            ("https://test@chatgpt.com/", "NO_CONSTRAINT"),
            ("https://chatgpt.com/?unexpected=1", "NO_CONSTRAINT"),
            ("https://chatgpt.com/not-an-origin", "NO_CONSTRAINT"),
            ("https://chatgpt.com.attacker.invalid", "NO_CONSTRAINT"),
            ("http://chatgpt.com", "NO_CONSTRAINT"),
            ("https://chatgpt.com", "unknown"),
        ]:
            with (
                self.subTest(origin=origin, routing=routing),
                patch.object(connector, "owner_hash"),
                patch.object(
                    connector,
                    "auth_status",
                    return_value=(
                        "synthetic",
                        dict(
                            backendOrigin=origin, chatgptAccountId="synthetic", accountRoutingOverride=routing
                        ),
                    ),
                ),
                patch.object(connector.urllib.request, "build_opener") as opener,
            ):
                with self.assertRaises(RuntimeError):
                    connector.API(self.config)
                opener.assert_not_called()

    def test_exact_url_only(self):
        for value in (DOT, "https://chatgpt.com/dots/" + DOT, "https://chatgpt.com/dots/" + DOT + "/"):
            self.assertEqual(connector.dot_slug(value), DOT)
        for value in (
            DOT[:36],
            "https://example.org/dots/" + DOT,
            DOT + "?q=1",
            "https://chatgpt.com@invalid.example/dots/" + DOT,
            DOT + "#part",
        ):
            with self.assertRaises(RuntimeError):
                connector.dot_slug(value)

    def test_wrong_thread_or_blocked_reason_never_posts(self):
        for key, value in [
            ("thread", None),
            ("thread", "different"),
            ("blocked", "limit"),
            ("blocked", False),
        ]:
            api = FakeAPI(self.row)
            setattr(api, key, value)
            with self.subTest(key=key, value=value), self.assertRaises(RuntimeError):
                self.grant(api)
            self.assertFalse(api.posts)

    def test_thread_changed_between_preview_and_grant(self):
        api = FakeAPI(self.row)
        with self.assertRaisesRegex(RuntimeError, "thread changed"):
            connector.grant(api, self.config, DOT, "Example", expected_thread="old")
        self.assertFalse(api.posts)

    def test_target_needs_task_permission_after_connect(self):
        api = FakeAPI(
            self.row,
            after=[
                dict(self.row, is_attached=True, can_use_for_tasks=False),
                dict(environment_id="other", is_attached=True),
            ],
        )
        with self.assertRaisesRegex(RuntimeError, "task permission"):
            self.grant(api)
        self.assertEqual(len(api.posts), 1)

    def test_malformed_other_computer_never_posts(self):
        api = FakeAPI(self.row)
        api.row = dict(self.row, is_attached=0)
        with self.assertRaises(RuntimeError):
            self.grant(api)
        self.assertFalse(api.posts)

    def test_marker_directory_may_not_be_a_link(self):
        with tempfile.TemporaryDirectory() as dest:
            (self.home / ".local").symlink_to(dest)
            api = FakeAPI(self.row)
            with self.assertRaises(RuntimeError):
                self.grant(api)
            self.assertFalse(api.posts)
            self.assertFalse(list(Path(dest).iterdir()))

    def test_managed_accounts_require_explicit_permission(self):
        api = connector.API.__new__(connector.API)
        api.headers = {"ChatGPT-Account-Id": "placeholder"}
        api.plan = "enterprise"
        valid = dict(admin_work_local_enabled=True, beta_settings=dict(wham_local_access=True))
        for settings in ({}, dict(valid, admin_work_local_enabled=False), dict(valid, beta_settings={})):
            with patch.object(api, "request", return_value=settings), self.assertRaises(RuntimeError):
                api.check_local_access()
        with patch.object(api, "request", return_value=valid) as get:
            api.check_local_access()
            get.assert_called_once_with("/accounts/placeholder/settings")

    def test_no_following_backend_redirects(self):
        self.assertIsNone(connector.NoRedirect().redirect_request(None, None, 301, "", {}, ""))


if __name__ == "__main__":
    unittest.main()
