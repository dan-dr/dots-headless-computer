"""Verify identity, discovery, consent, denial and readback using synthetic responses."""

import contextlib
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import connector
import discovery

RealAPI = connector.API

DOT = "00000000-0000-4000-8000-000000000001~" + "1" * 32
OTHER = "00000000-0000-4000-8000-000000000002~" + "2" * 32
THREAD = "00000000000040008000000000000003"
PROFILE = dict(
    id=DOT,
    status="active",
    display_name="Example",
    active_root_thread_id=THREAD,
    is_primary=True,
    is_managed_dot=False,
)
ALTERNATE = dict(PROFILE, id=OTHER, display_name="Second", is_primary=False)


class Workspace:
    def __init__(self):
        self.primary = dict(selection={"available": True, "aeon_id": DOT}, profile=PROFILE.copy())
        self.catalog = dict(items=[PROFILE.copy()], cursor=None)
        self.profiles = {DOT: PROFILE.copy(), OTHER: ALTERNATE.copy()}
        self.denied = False
        self.attached = False
        self.task_permission = True
        self.actions = []

    def check_local_access(self):
        if self.denied:
            raise RuntimeError("Denied by workspace")

    def request(self, path, method="GET", body=None, registry=False, *, optional_listing=False):
        self.actions.append((method, path))
        if registry:
            assert path == "/cloud/environment/vm/status" and method == "GET"
            return {"status": "connected"}
        if optional_listing:
            assert method == "GET" and body is None and path in (discovery.PRIMARY, discovery.LIST)
            return self.primary if path == discovery.PRIMARY else self.catalog
        for key in self.profiles:
            base = "/tbo/" + key
            if path == base and method == "GET":
                return self.profiles[key]
            if path == base + "/computers?expected_thread_id=" + THREAD and method == "GET":
                row = dict(
                    environment_id="vm",
                    kind="user",
                    is_attached=self.attached,
                    status="connected",
                    can_connect=not self.attached,
                    can_use_for_tasks=self.attached and self.task_permission,
                )
                return dict(thread_id=THREAD, local_computer_access_disabled_by_admin=False, computers=[row])
            if path == base + "/computers/vm/connect?expected_thread_id=" + THREAD:
                assert method == "POST" and body is None and not self.attached
                self.attached = True
                return {}
        raise AssertionError("Unexpected call")

    def posts(self):
        return [p for m, p in self.actions if m == "POST"]


class Discovery(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.home = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.config = dict(
            home=str(self.home), owner_hash="1" * 64, environment_id="vm", label="Linux-example"
        )
        self.api = Workspace()
        stack.enter_context(patch.object(connector, "API", return_value=self.api))
        self.output = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.prompt = stack.enter_context(patch("builtins.input", side_effect=AssertionError))
        self.link = stack.enter_context(patch.object(connector, "read_target", side_effect=AssertionError))

    def grant(self, **kw):
        discovery.inspect_or_grant(self.config, allow_change=True, **kw)

    def test_primary_selection_no_private_url_or_name(self):
        self.assertEqual(discovery.select(self.api), (DOT, "Example", THREAD))
        self.assertFalse(self.api.posts())
        self.link.assert_not_called()
        self.prompt.assert_not_called()

    def test_primary_unavailable_can_use_a_unique_personal_catalog_result(self):
        self.api.primary = None
        self.assertEqual(discovery.select(self.api)[0], DOT)
        self.api.catalog = None
        self.link.side_effect = lambda: OTHER
        self.assertEqual(discovery.select(self.api)[0], OTHER)
        self.link.assert_called_once()

    def test_primary_fallback_if_catalog_route_unavailable(self):
        self.api.catalog = None
        self.assertEqual(discovery.select(self.api)[0], DOT)
        self.api.primary["selection"]["aeon_id"] = OTHER
        with self.assertRaises(RuntimeError):
            discovery.select(self.api)

    def test_user_chooses_by_number_only_if_ambiguous(self):
        self.api.catalog["items"].append(ALTERNATE)
        self.prompt.side_effect = ["2"]
        self.assertEqual(discovery.select(self.api)[0], OTHER)
        self.assertFalse(self.api.posts())
        self.prompt.assert_called_once()
        self.link.assert_not_called()
        self.assertNotIn(OTHER, self.output.getvalue())

    def test_invalid_menu_answer_does_not_choose_for_user(self):
        self.api.catalog["items"].append(ALTERNATE)
        self.prompt.side_effect = ["0", "-1", "yes", "3", "2;echo"]
        for _ in range(5):
            with self.assertRaisesRegex(RuntimeError, "Invalid choice"):
                self.grant()
        self.assertFalse(self.api.posts())

    def test_incomplete_managed_or_duplicate_name_requires_private_input(self):
        self.link.side_effect = lambda: DOT
        for catalog in [
            dict(items=[PROFILE], cursor="more"),
            dict(items=[PROFILE], has_more=True),
            dict(items=[dict(PROFILE, is_managed_dot=True)]),
            dict(items=[PROFILE, dict(ALTERNATE, display_name="EXAMPLE")]),
        ]:
            with self.subTest(catalog=catalog):
                self.api.catalog = catalog
                self.link.reset_mock()
                self.assertEqual(discovery.select(self.api)[0], DOT)
                self.link.assert_called_once()
        self.assertFalse(self.api.posts())

    def test_no_primary_selection_never_creates_a_dot(self):
        self.api.primary = dict(selection={"available": False})
        self.link.side_effect = lambda: DOT
        self.assertEqual(discovery.select(self.api)[0], DOT)
        self.link.assert_called_once()
        self.assertFalse(self.api.posts())

    def test_inconsistent_target_never_requests_consent(self):
        for catalog in [
            dict(items=[PROFILE, PROFILE]),
            dict(items=[dict(PROFILE, id=OTHER)]),
            dict(items=[dict(PROFILE, display_name="Different")]),
            dict(items=[dict(PROFILE, active_root_thread_id="stale")]),
            dict(items=[dict(PROFILE, is_primary=False)]),
            dict(items=[dict(PROFILE, display_name="Invalid\n")]),
            dict(items=[dict(PROFILE, id="untrusted")]),
            dict(items=[dict(PROFILE), dict(ALTERNATE, is_primary=True)]),
        ]:
            with self.subTest(catalog=catalog), self.assertRaises(RuntimeError):
                self.api.catalog = catalog
                self.grant()
        self.prompt.assert_not_called()
        self.assertFalse(self.api.posts())

    def test_manual_link_is_used_only_on_explicit_selection(self):
        self.link.side_effect = lambda: OTHER
        self.assertEqual(discovery.select(self.api, private_link=True)[0], OTHER)
        self.assertEqual(self.api.actions, [("GET", "/tbo/" + OTHER)])
        self.assertFalse(self.api.posts())

    def test_disabled_workspace_stops_even_manual_and_existing_target(self):
        self.api.denied = self.api.attached = True
        with self.assertRaisesRegex(RuntimeError, "Denied"):
            self.grant(private_link=True)
        self.assertFalse(self.api.actions)
        self.link.assert_not_called()

    def test_decline_default_and_inspect_never_grant(self):
        self.prompt.side_effect = ["", "no", "grant all"]
        for _ in range(3):
            with self.assertRaisesRegex(RuntimeError, "Grant canceled"):
                self.grant()
        with self.assertRaisesRegex(RuntimeError, "no grant"):
            discovery.inspect_or_grant(self.config, allow_change=False)
        self.assertFalse(self.api.posts())
        self.assertFalse(discovery.receipt_path(self.config).exists())

    def test_grant_rechecks_name_and_permission_after_consent(self):
        def switch(prompt):
            self.api.profiles[DOT]["display_name"] = "Changed"
            return "y"

        self.prompt.side_effect = switch
        with self.assertRaisesRegex(RuntimeError, "identity"):
            self.grant()
        self.assertFalse(self.api.posts())

    def test_single_consent_and_private_reusable_verification(self):
        self.prompt.side_effect = ["y"]
        self.grant()
        self.grant()
        self.assertEqual(len(self.api.posts()), 1)
        self.prompt.assert_called_once()
        self.link.assert_not_called()
        output = self.output.getvalue()
        self.assertIn("Linux-example", output)
        self.assertIn("Example", output)
        self.assertNotIn(DOT, output)
        record = discovery.receipt_path(self.config)
        self.assertEqual(record.stat().st_mode & 0o777, 0o600)
        self.assertEqual(set(json.loads(record.read_text())), {"target", "at"})
        self.assertNotIn(DOT, record.read_text())
        self.assertNotIn(THREAD, record.read_text())
        with contextlib.redirect_stdout(io.StringIO()) as log:
            discovery.report(self.config)
        self.assertIn("Verified the same dot", log.getvalue())
        for field in [DOT, THREAD, "Example", "Linux-example"]:
            self.assertNotIn(field, log.getvalue())

    def test_old_receipt_cannot_claim_live_grant(self):
        self.api.attached = True
        self.grant()
        self.api.task_permission = False
        with self.assertRaisesRegex(RuntimeError, "Task access"):
            discovery.report(self.config)
        self.api.task_permission = True
        self.api.catalog["items"][0]["active_root_thread_id"] = "changed"
        with self.assertRaisesRegex(RuntimeError, "rediscover"):
            discovery.report(self.config)
        self.assertFalse(self.api.posts())

    def test_discovery_404_only_does_not_mask_denial_or_challenge(self):
        api = RealAPI.__new__(RealAPI)
        api.origin = "https://chatgpt.com/backend-api"
        api.headers = {}
        api.opener = Mock()
        for code, headers in [
            (401, {}),
            (403, {}),
            (429, {}),
            (503, {}),
            (404, {"cf-mitigated": "challenge"}),
        ]:
            body = io.BytesIO(b"private information")
            api.opener.open.side_effect = HTTPError("private", code, "private", headers, body)
            with self.assertRaisesRegex(RuntimeError, rf"HTTP {code}"):
                api.request(discovery.PRIMARY, optional_listing=True)
            self.assertTrue(body.closed)
        api.opener.open.side_effect = HTTPError("private", 404, "private", {}, io.BytesIO())
        self.assertIsNone(api.request(discovery.LIST, optional_listing=True))
        api.opener.open.side_effect = HTTPError("private", 404, "private", {}, io.BytesIO())
        with self.assertRaisesRegex(RuntimeError, "HTTP 404"):
            api.request("/tbo/" + DOT)
        with self.assertRaisesRegex(RuntimeError, "Only dot discovery"):
            api.request(discovery.PRIMARY, "POST", optional_listing=True)
