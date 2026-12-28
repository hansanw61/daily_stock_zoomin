# -*- coding: utf-8 -*-
"""Unit tests for Google OAuth session signing & env configuration helpers."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import src.auth as auth


class AuthModuleTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmp.name)
        self.env_path = self.data_dir / ".env"
        auth.refresh_auth_state()

    def tearDown(self) -> None:
        auth.refresh_auth_state()
        self.tmp.cleanup()

    def test_auth_enabled_precedence_and_default(self) -> None:
        self.env_path.write_text("", encoding="utf-8")
        with patch.dict(os.environ, {"ENV_FILE": str(self.env_path)}, clear=False):
            os.environ.pop("GOOGLE_AUTH_ENABLED", None)
            os.environ.pop("ADMIN_AUTH_ENABLED", None)
            auth.refresh_auth_state()
            self.assertTrue(auth.is_auth_enabled())

        with patch.dict(
            os.environ,
            {"ENV_FILE": str(self.env_path), "GOOGLE_AUTH_ENABLED": "false"},
            clear=False,
        ):
            auth.refresh_auth_state()
            self.assertFalse(auth.is_auth_enabled())

        with patch.dict(
            os.environ,
            {"ENV_FILE": str(self.env_path), "ADMIN_AUTH_ENABLED": "false"},
            clear=False,
        ):
            os.environ.pop("GOOGLE_AUTH_ENABLED", None)
            auth.refresh_auth_state()
            self.assertFalse(auth.is_auth_enabled())

    def test_session_secret_from_env_and_roundtrip(self) -> None:
        secret_hex = "ab" * 32
        with patch.dict(
            os.environ,
            {
                "GOOGLE_AUTH_ENABLED": "true",
                "AUTH_SESSION_SECRET": secret_hex,
                "DATABASE_PATH": str(self.data_dir / "test.db"),
            },
            clear=False,
        ):
            auth.refresh_auth_state()
            token = auth.create_session("hans.anw61@gmail.com", "Hans")
            self.assertTrue(token)
            parsed = auth.parse_session(token)
            self.assertIsNotNone(parsed)
            self.assertEqual(parsed["email"], "hans.anw61@gmail.com")
            self.assertEqual(parsed["name"], "Hans")
            self.assertTrue(auth.verify_session(token))
            self.assertFalse(auth.verify_session(token + "tamper"))

    def test_oauth_state_roundtrip_and_redirect_sanitization(self) -> None:
        with patch.dict(
            os.environ,
            {
                "GOOGLE_AUTH_ENABLED": "true",
                "AUTH_SESSION_SECRET": "cd" * 32,
                "DATABASE_PATH": str(self.data_dir / "test.db"),
            },
            clear=False,
        ):
            auth.refresh_auth_state()
            state = auth.create_oauth_state("/settings?tab=ai")
            self.assertEqual(auth.verify_oauth_state(state, state), "/settings?tab=ai")
            self.assertIsNone(auth.verify_oauth_state(state, "wrong-cookie"))

            evil = auth.create_oauth_state("https://evil.example/phish")
            self.assertEqual(auth.verify_oauth_state(evil, evil), "/")


if __name__ == "__main__":
    unittest.main()
