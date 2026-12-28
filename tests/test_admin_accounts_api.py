# -*- coding: utf-8 -*-
"""Integration tests for admin account management & raw file API endpoints."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import src.auth as auth
from api.app import create_app
from src.account_store import get_account_store, reset_account_store
from src.config import Config
from src.storage import DatabaseManager


class AdminAccountsApiTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self.tmp.name)
        self.env_path = self.data_dir / ".env"
        self.accounts_file = self.data_dir / "auth_accounts.txt"
        self.db_path = self.data_dir / "test.db"
        self.env_path.write_text(
            f"GOOGLE_AUTH_ENABLED=true\nAUTH_ACCOUNTS_FILE={self.accounts_file}\n"
            f"AUTH_DEFAULT_ADMINS=hans.anw61@gmail.com\nDATABASE_PATH={self.db_path}\n",
            encoding="utf-8",
        )
        self.env_patch = patch.dict(
            os.environ,
            {
                "ENV_FILE": str(self.env_path),
                "GOOGLE_AUTH_ENABLED": "true",
                "AUTH_ACCOUNTS_FILE": str(self.accounts_file),
                "AUTH_DEFAULT_ADMINS": "hans.anw61@gmail.com",
                "AUTH_SESSION_SECRET": "12" * 32,
                "DATABASE_PATH": str(self.db_path),
            },
            clear=False,
        )
        self.env_patch.start()
        auth.refresh_auth_state()
        reset_account_store()
        Config.reset_instance()
        DatabaseManager.reset_instance()

        store = get_account_store()
        store.ensure_initialized()
        store.upsert_account("member@gmail.com", role="user", status="approved", name="Member")
        store.register_or_touch_google_user("pending1@gmail.com", "Pending One")
        store.register_or_touch_google_user("pending2@gmail.com", "Pending Two")

        self.app = create_app(static_dir=self.data_dir / "empty-static")
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        self.env_patch.stop()
        auth.refresh_auth_state()
        reset_account_store()
        Config.reset_instance()
        DatabaseManager.reset_instance()
        self.tmp.cleanup()

    def _cookie_for(self, email: str, name: str = "") -> dict:
        return {auth.COOKIE_NAME: auth.create_session(email, name)}

    def test_regular_user_cannot_access_admin_endpoints(self) -> None:
        cookies = self._cookie_for("member@gmail.com", "Member")
        resp = self.client.get("/api/v1/admin/accounts", cookies=cookies)
        self.assertEqual(resp.status_code, 403)

    def test_admin_batch_approve_and_promote_multiple_admins(self) -> None:
        cookies = self._cookie_for("hans.anw61@gmail.com", "Hans")

        resp = self.client.post(
            "/api/v1/admin/accounts/batch-decision",
            json={"emails": ["pending1@gmail.com", "pending2@gmail.com"], "action": "approve"},
            cookies=cookies,
        )
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["updatedCount"], 2)
        self.assertEqual(resp.json()["counts"]["pending"], 0)

        promote = self.client.patch(
            "/api/v1/admin/accounts/member%40gmail.com",
            json={"role": "admin"},
            cookies=cookies,
        )
        self.assertEqual(promote.status_code, 200)
        self.assertEqual(promote.json()["counts"]["admins"], 2)

    def test_raw_editor_validation_and_conflict(self) -> None:
        cookies = self._cookie_for("hans.anw61@gmail.com", "Hans")
        raw_resp = self.client.get("/api/v1/admin/accounts/raw", cookies=cookies)
        self.assertEqual(raw_resp.status_code, 200)
        version = raw_resp.json()["version"]
        content = raw_resp.json()["content"]

        bad_resp = self.client.put(
            "/api/v1/admin/accounts/raw",
            json={"content": "broken-line | badrole | badstatus\n", "version": version},
            cookies=cookies,
        )
        self.assertEqual(bad_resp.status_code, 400)
        self.assertTrue(bad_resp.json()["errors"])

        ok_resp = self.client.put(
            "/api/v1/admin/accounts/raw",
            json={"content": content + "vip@gmail.com | user | approved | VIP | Invited |\n", "version": version},
            cookies=cookies,
        )
        self.assertEqual(ok_resp.status_code, 200)

        conflict = self.client.put(
            "/api/v1/admin/accounts/raw",
            json={"content": content, "version": version},
            cookies=cookies,
        )
        self.assertEqual(conflict.status_code, 409)


if __name__ == "__main__":
    unittest.main()
