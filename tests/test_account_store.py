# -*- coding: utf-8 -*-
"""Unit tests for plain-text AccountStore."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from src.account_store import (
    AccountStore,
    AccountVersionConflictError,
    parse_accounts_text,
)


class AccountStoreTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.file_path = Path(self.tmp.name) / "auth_accounts.txt"
        self.store = AccountStore(file_path=self.file_path, gcs_uri="")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_seeds_default_admin_when_missing(self) -> None:
        with patch.dict(os.environ, {"AUTH_DEFAULT_ADMINS": "hans.anw61@gmail.com"}, clear=False):
            accounts = self.store.list_accounts()

        self.assertTrue(self.file_path.exists())
        self.assertEqual(len(accounts), 1)
        self.assertEqual(accounts[0].email, "hans.anw61@gmail.com")
        self.assertEqual(accounts[0].role, "admin")
        self.assertEqual(accounts[0].status, "approved")

    def test_parse_comments_and_shorthand_lines(self) -> None:
        text = """
        # comment line

        admin@example.com | admin | approved
        alice@example.com
        bob@example.com | user | pending | Bob | Want to try TW stocks | 2026-12-28T10:00:00+08:00
        """
        records, errors = parse_accounts_text(text)
        self.assertEqual(errors, [])
        self.assertEqual(len(records), 3)
        self.assertEqual(records[1].email, "alice@example.com")
        self.assertEqual(records[1].role, "user")
        self.assertEqual(records[1].status, "pending")
        self.assertEqual(records[2].note, "Want to try TW stocks")

    def test_parse_reports_line_numbered_errors(self) -> None:
        text = (
            "admin@example.com | admin | approved\n"
            "not-an-email | user | pending\n"
            "bob@example.com | superuser | pending\n"
            "carol@example.com | user | unknown\n"
            "admin@example.com | user | approved\n"
        )
        records, errors = parse_accounts_text(text)
        self.assertEqual(len(records), 1)
        self.assertEqual(len(errors), 4)
        self.assertTrue(errors[0].startswith("Line 2:"))
        self.assertTrue(errors[1].startswith("Line 3:"))
        self.assertTrue(errors[2].startswith("Line 4:"))
        self.assertTrue(errors[3].startswith("Line 5:"))

    def test_batch_approve_and_reject(self) -> None:
        self.store.ensure_initialized()
        self.store.register_or_touch_google_user("a@example.com", "Alice")
        self.store.register_or_touch_google_user("b@example.com", "Bob")

        updated = self.store.batch_update_status(["a@example.com"], "approved")
        self.assertEqual(len(updated), 1)
        self.assertEqual(self.store.get_account("a@example.com").status, "approved")
        self.assertEqual(self.store.get_account("b@example.com").status, "pending")

        self.store.batch_update_status(["b@example.com"], "rejected")
        self.assertEqual(self.store.get_account("b@example.com").status, "rejected")

    def test_prevents_removing_or_demoting_last_admin(self) -> None:
        self.store.ensure_initialized()
        with self.assertRaises(ValueError):
            self.store.delete_account("hans.anw61@gmail.com")
        with self.assertRaises(ValueError):
            self.store.upsert_account("hans.anw61@gmail.com", role="user", status="approved")
        with self.assertRaises(ValueError):
            self.store.batch_update_status(["hans.anw61@gmail.com"], "disabled")

    def test_hot_reloads_external_disk_edits(self) -> None:
        self.store.ensure_initialized()
        raw, _, _ = self.store.read_raw_text()
        self.file_path.write_text(
            raw + "external@example.com | user | approved | Ext User | Added manually |\n",
            encoding="utf-8",
        )
        # Ensure mtime_ns/size change triggers reload
        acc = self.store.get_account("external@example.com")
        self.assertIsNotNone(acc)
        self.assertEqual(acc.status, "approved")

    def test_raw_write_version_conflict(self) -> None:
        raw, version, _ = self.store.read_raw_text()
        updated_text = raw + "new@example.com | user | approved\n"
        self.store.write_raw_text(updated_text, expected_version=version)

        with self.assertRaises(AccountVersionConflictError):
            self.store.write_raw_text(updated_text, expected_version=version)

    def test_gcs_pull_and_push_sync(self) -> None:
        store = AccountStore(file_path=self.file_path, gcs_uri="gs://my-bucket/auth_accounts.txt")
        fake_get_resp = MagicMock(status_code=200, text="hans.anw61@gmail.com | admin | approved | Hans | GCS |\n")
        fake_get_resp.raise_for_status = MagicMock()
        fake_post_resp = MagicMock(status_code=200)
        fake_post_resp.raise_for_status = MagicMock()

        fake_client = MagicMock()
        fake_client.__enter__.return_value = fake_client
        fake_client.__exit__.return_value = False
        fake_client.get.return_value = fake_get_resp
        fake_client.post.return_value = fake_post_resp

        with patch("src.account_store._get_gcs_access_token", return_value="fake-token"), \
             patch("src.account_store.httpx.Client", return_value=fake_client):
            accounts = store.list_accounts()
            self.assertEqual(accounts[0].note, "GCS")
            store.upsert_account("friend@example.com", role="user", status="approved")

        self.assertTrue(fake_client.get.called)
        self.assertTrue(fake_client.post.called)


if __name__ == "__main__":
    unittest.main()
