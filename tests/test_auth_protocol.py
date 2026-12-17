"""Regress the managed-refresh RPC choice without invoking a real executor."""

import base64
import importlib.util
import io
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

spec = importlib.util.spec_from_file_location(
    "auth_connector", Path(__file__).resolve().parents[1] / "scripts/connector.py"
)
connector = importlib.util.module_from_spec(spec)
spec.loader.exec_module(connector)


class AuthProtocolTests(unittest.TestCase):
    def invoke(self, error=None):
        claims = {"https://api.openai.com/auth": {"chatgpt_account_id": "synthetic"}}
        encoded = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
        token = "synthetic." + encoded + ".synthetic"
        routing = dict(
            chatgptAccountId="synthetic",
            backendOrigin="https://chatgpt.com",
            accountRoutingOverride="NO_CONSTRAINT",
        )
        frames = [
            dict(id=1, result={}),
            dict(id=2, result={"account": {"type": "chatgpt"}, "workspaceRouting": routing}),
            dict(id=3, result={}),
            dict(id=4, result={"authToken": token}),
        ]
        if error:
            frames[1] = dict(id=2, error={"code": -32603, "message": error})
        child = Mock()
        child.stdin = io.BytesIO()
        child.stdin.close = Mock()
        child.stdout.fileno.return_value = 42
        selector = Mock()
        selector.select.return_value = [("synthetic", "readable")]
        config = dict(binary="/synthetic/native", runtime="/synthetic/runtime")
        with (
            patch.object(connector, "check_credentials"),
            patch.object(connector, "environment", return_value={}),
            patch.object(connector.subprocess, "Popen", return_value=child),
            patch.object(connector.selectors, "DefaultSelector", return_value=selector),
            patch.object(
                connector.os, "read", return_value=b"".join((json.dumps(f) + "\n").encode() for f in frames)
            ),
        ):
            result = connector.auth_status(config, refresh=True)
        return result, [json.loads(line) for line in child.stdin.getvalue().splitlines()]

    def test_refresh_uses_managed_account_read_then_cached_token_read(self):
        result, requests = self.invoke()
        account = next(r for r in requests if r.get("method") == "account/read")
        status = next(r for r in requests if r.get("method") == "getAuthStatus")
        self.assertTrue(account["params"]["refreshToken"])
        self.assertFalse(status["params"]["refreshToken"])
        self.assertTrue(status["params"]["includeToken"])
        self.assertEqual(result[1]["chatgptAccountId"], "synthetic")

    def test_native_error_body_never_enters_public_diagnostic(self):
        with self.assertRaisesRegex(RuntimeError, "^Native auth invalid-grant$"):
            self.invoke("invalid_grant: synthetic-sensitive-content")


if __name__ == "__main__":
    unittest.main()
