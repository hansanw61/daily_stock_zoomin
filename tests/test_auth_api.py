# -*- coding: utf-8 -*-
"""Integration tests for Google OAuth auth API and approval middleware."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
from urllib.parse import parse_qs, urlparse

from fastapi.testclient import TestClient

import src.auth as auth
from api.app import create_app
from src.account_store import AccountStore, reset_account_store
from src.config import Config
from src.storage import DatabaseManager


class GoogleAuthApiTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmp.name)
        self.env_path = self.data_dir / ".env"
        self.accounts_file = self.data_dir / "auth_accounts.txt"
        self.db_path = self.data_dir / "test.db"
        self.env_path.write_text(
            "\n".join([
                "GOOGLE_AUTH_ENABLED=true",
                "GOOGLE_OAUTH_CLIENT_ID=test-client-id",
                "GOOGLE_OAUTH_CLIENT_SECRET=test-client-secret",
                "GOOGLE_OAUTH_REDIRECT_URI=http://testserver/api/v1/auth/google/callback",
                f"AUTH_ACCOUNTS_FILE={self.accounts_file}",
                "AUTH_DEFAULT_ADMINS=hans.anw61@gmail.com",
                f"DATABASE_PATH={self.db_path}",
            ]) + "\n",
            encoding="utf-8",
        )
        self.env_patch = patch.dict(
            os.environ,
            {
                "ENV_FILE": str(self.env_path),
                "GOOGLE_AUTH_ENABLED": "true",
                "GOOGLE_OAUTH_CLIENT_ID": "test-client-id",
                "GOOGLE_OAUTH_CLIENT_SECRET": "test-client-secret",
                "GOOGLE_OAUTH_REDIRECT_URI": "http://testserver/api/v1/auth/google/callback",
                "AUTH_ACCOUNTS_FILE": str(self.accounts_file),
                "AUTH_DEFAULT_ADMINS": "hans.anw61@gmail.com",
                "AUTH_SESSION_SECRET": "ef" * 32,
                "DATABASE_PATH": str(self.db_path),
            },
            clear=False,
        )
        self.env_patch.start()
        auth.refresh_auth_state()
        reset_account_store()
        Config.reset_instance()
        DatabaseManager.reset_instance()
        self.app = create_app(static_dir=self.data_dir / "empty-static")
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        self.env_patch.stop()
        auth.refresh_auth_state()
        reset_account_store()
        Config.reset_instance()
        DatabaseManager.reset_instance()
        self.tmp.cleanup()

    def _complete_mock_oauth(self, email: str, name: str, redirect: str = "/"):
        login_resp = self.client.get(
            f"/api/v1/auth/google/login?redirect={redirect}",
            follow_redirects=False,
        )
        self.assertEqual(login_resp.status_code, 302)
        location = login_resp.headers["location"]
        state = parse_qs(urlparse(location).query)["state"][0]

        fake_profile = {
            "email": email,
            "email_verified": True,
            "name": name,
        }
        with patch(
            "api.v1.endpoints.auth._exchange_code_for_google_profile",
            new=AsyncMock(return_value=fake_profile),
        ):
            cb_resp = self.client.get(
                f"/api/v1/auth/google/callback?code=fake-code&state={state}",
                follow_redirects=False,
            )
        return cb_resp

    def test_unauthenticated_api_returns_401(self) -> None:
        resp = self.client.get("/api/v1/history")
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(resp.json()["error"], "unauthorized")

    def test_new_google_user_lands_pending_and_can_submit_note(self) -> None:
        cb_resp = self._complete_mock_oauth("newuser@gmail.com", "New User", redirect="/portfolio")
        self.assertEqual(cb_resp.status_code, 302)
        self.assertEqual(cb_resp.headers["location"], "/login")

        status = self.client.get("/api/v1/auth/status").json()
        self.assertTrue(status["loggedIn"])
        self.assertEqual(status["user"]["email"], "newuser@gmail.com")
        self.assertEqual(status["user"]["status"], "pending")
        self.assertEqual(status["user"]["role"], "user")

        blocked = self.client.get("/api/v1/history")
        self.assertEqual(blocked.status_code, 403)
        self.assertEqual(blocked.json()["error"], "pending_approval")

        note_resp = self.client.post("/api/v1/auth/request-access", json={"note": "Please approve me"})
        self.assertEqual(note_resp.status_code, 200)
        self.assertEqual(note_resp.json()["user"]["note"], "Please approve me")

    def test_default_admin_enters_app_and_logout_does_not_invalidate_other_sessions(self) -> None:
        cb_resp = self._complete_mock_oauth("hans.anw61@gmail.com", "Hans", redirect="/settings")
        self.assertEqual(cb_resp.status_code, 302)
        self.assertEqual(cb_resp.headers["location"], "/settings")

        status = self.client.get("/api/v1/auth/status").json()
        self.assertEqual(status["user"]["role"], "admin")
        self.assertEqual(status["user"]["status"], "approved")

        other_session = auth.create_session("hans.anw61@gmail.com", "Hans")
        logout_resp = self.client.post("/api/v1/auth/logout")
        self.assertEqual(logout_resp.status_code, 204)
        # Other session token must stay valid!
        self.assertTrue(auth.verify_session(other_session))

    def test_oauth_callback_rejects_invalid_state(self) -> None:
        resp = self.client.get(
            "/api/v1/auth/google/callback?code=abc&state=forged",
            follow_redirects=False,
        )
        self.assertEqual(resp.status_code, 302)
        self.assertIn("error=invalid_state", resp.headers["location"])


if __name__ == "__main__":
    unittest.main()
