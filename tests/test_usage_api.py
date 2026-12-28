# -*- coding: utf-8 -*-
"""Tests for LLM usage dashboard API, trends, user attribution, and admin-only access."""

import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import src.auth as auth
from api.app import create_app
from api.deps import get_database_manager
from src.account_store import get_account_store, reset_account_store
from src.storage import DatabaseManager, persist_llm_usage
from src.utils.request_context import reset_current_user_email, set_current_user_email


class FakeUsageDbManager:
    def __init__(self):
        self.last_filters = None

    def get_llm_usage_summary(self, from_dt, to_dt):
        return {
            "total_calls": 2,
            "total_prompt_tokens": 30,
            "total_completion_tokens": 70,
            "total_tokens": 100,
            "by_call_type": [
                {
                    "call_type": "analysis",
                    "calls": 2,
                    "prompt_tokens": 30,
                    "completion_tokens": 70,
                    "total_tokens": 100,
                }
            ],
            "by_model": [
                {
                    "model": "openai/gpt-test",
                    "calls": 2,
                    "prompt_tokens": 30,
                    "completion_tokens": 70,
                    "total_tokens": 100,
                    "max_total_tokens": 60,
                }
            ],
            "by_user": [
                {
                    "user_email": "hans.anw61@gmail.com",
                    "calls": 2,
                    "prompt_tokens": 30,
                    "completion_tokens": 70,
                    "total_tokens": 100,
                }
            ],
        }

    def get_llm_usage_trends(self, from_dt, to_dt):
        return [
            {
                "date": "2026-06-11",
                "calls": 2,
                "prompt_tokens": 30,
                "completion_tokens": 70,
                "total_tokens": 100,
            }
        ]

    def get_llm_usage_records(self, from_dt, to_dt, limit=50, user_email=None, model=None, call_type=None):
        self.last_filters = {"user_email": user_email, "model": model, "call_type": call_type}
        return [
            {
                "id": 7,
                "called_at": datetime(2026, 6, 11, 9, 30, 0),
                "call_type": "analysis",
                "model": "openai/gpt-test",
                "stock_code": "600519",
                "user_email": "hans.anw61@gmail.com",
                "provider": "openai",
                "language": "zh",
                "market_group": "cn",
                "analysis_mode": "stock_analysis",
                "legacy_prompt_mode": "skill_aware",
                "skill_config_hmac": "a" * 64,
                "transport": "litellm",
                "message_count": 2,
                "estimated_total_prompt_tokens": 2000,
                "approx_common_prefix_chars": 120,
                "approx_common_prefix_tokens": 40,
                "known_dynamic_marker_positions": '[{"marker_name":"stock_code","message_role":"user","char_offset":12}]',
                "prompt_tokens": 10,
                "completion_tokens": 50,
                "total_tokens": 60,
            }
        ]


class UsageDashboardApiTestCase(unittest.TestCase):
    def test_dashboard_returns_token_summary_trends_by_user_and_recent_calls(self):
        fake_db = FakeUsageDbManager()
        with tempfile.TemporaryDirectory() as temp_dir:
            app = create_app(static_dir=Path(temp_dir))
            app.dependency_overrides[get_database_manager] = lambda: fake_db
            client = TestClient(app)

            response = client.get("/api/v1/usage/dashboard?period=today&limit=10&user_email=hans.anw61@gmail.com")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["period"], "today")
        self.assertEqual(body["total_tokens"], 100)
        self.assertEqual(body["by_model"][0]["model"], "openai/gpt-test")
        self.assertEqual(body["by_model"][0]["max_total_tokens"], 60)
        self.assertEqual(body["by_user"][0]["user_email"], "hans.anw61@gmail.com")
        self.assertEqual(body["trends"][0]["date"], "2026-06-11")
        self.assertEqual(body["recent_calls"][0]["user_email"], "hans.anw61@gmail.com")
        self.assertEqual(fake_db.last_filters["user_email"], "hans.anw61@gmail.com")
        self.assertNotIn("provider", body["by_model"][0])
        self.assertNotIn("context_window", body["by_model"][0])
        self.assertNotIn("context_usage_ratio", body["by_model"][0])
        self.assertEqual(body["recent_calls"][0]["stock_code"], "600519")
        p05a_internal_fields = {
            "provider",
            "language",
            "market_group",
            "analysis_mode",
            "legacy_prompt_mode",
            "skill_config_hmac",
            "transport",
            "message_count",
            "estimated_total_prompt_tokens",
            "approx_common_prefix_chars",
            "approx_common_prefix_tokens",
            "known_dynamic_marker_positions",
        }
        self.assertTrue(p05a_internal_fields.isdisjoint(body["recent_calls"][0]))

    def test_usage_endpoints_require_admin_when_auth_enabled(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            data_dir = Path(temp_dir)
            accounts_file = data_dir / "auth_accounts.txt"
            db_path = data_dir / "usage_auth.db"
            with patch.dict(
                os.environ,
                {
                    "GOOGLE_AUTH_ENABLED": "true",
                    "AUTH_ACCOUNTS_FILE": str(accounts_file),
                    "AUTH_DEFAULT_ADMINS": "hans.anw61@gmail.com",
                    "AUTH_SESSION_SECRET": "99" * 32,
                    "DATABASE_PATH": str(db_path),
                },
                clear=False,
            ):
                auth.refresh_auth_state()
                reset_account_store()
                store = get_account_store()
                store.ensure_initialized()
                store.upsert_account("user@gmail.com", role="user", status="approved", name="User")

                app = create_app(static_dir=data_dir / "empty")
                app.dependency_overrides[get_database_manager] = lambda: FakeUsageDbManager()
                client = TestClient(app)

                user_cookie = {auth.COOKIE_NAME: auth.create_session("user@gmail.com", "User")}
                admin_cookie = {auth.COOKIE_NAME: auth.create_session("hans.anw61@gmail.com", "Hans")}

                self.assertEqual(client.get("/api/v1/usage/dashboard", cookies=user_cookie).status_code, 403)
                self.assertEqual(client.get("/api/v1/usage/summary", cookies=user_cookie).status_code, 403)
                self.assertEqual(client.get("/api/v1/usage/dashboard", cookies=admin_cookie).status_code, 200)
                self.assertEqual(client.get("/api/v1/usage/summary", cookies=admin_cookie).status_code, 200)

    def test_persist_llm_usage_captures_contextvar_across_threadpool_and_aggregates_trends(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "usage_real.db"
            with patch.dict(os.environ, {"DATABASE_PATH": str(db_path)}, clear=False):
                DatabaseManager.reset_instance()
                db = DatabaseManager.get_instance()

                token = set_current_user_email("analyst@gmail.com")
                try:
                    ctx = copy_context()
                    with ThreadPoolExecutor(max_workers=1) as executor:
                        executor.submit(
                            ctx.run,
                            persist_llm_usage,
                            {"prompt_tokens": 120, "completion_tokens": 80, "total_tokens": 200},
                            "vertex_ai/gemini-4-helium",
                            "analysis",
                            "2330.TW",
                        ).result()
                finally:
                    reset_current_user_email(token)

                from_dt = datetime(2000, 1, 1)
                to_dt = datetime(2099, 1, 1)
                summary = db.get_llm_usage_summary(from_dt, to_dt)
                self.assertEqual(summary["by_user"][0]["user_email"], "analyst@gmail.com")
                self.assertEqual(summary["by_user"][0]["total_tokens"], 200)

                trends = db.get_llm_usage_trends(from_dt, to_dt)
                self.assertEqual(len(trends), 1)
                self.assertEqual(trends[0]["total_tokens"], 200)

                filtered = db.get_llm_usage_records(from_dt, to_dt, user_email="analyst@gmail.com")
                self.assertEqual(len(filtered), 1)
                self.assertEqual(filtered[0]["user_email"], "analyst@gmail.com")
                DatabaseManager.reset_instance()


if __name__ == "__main__":
    unittest.main()
