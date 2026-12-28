# -*- coding: utf-8 -*-
"""Tests for Vertex AI primary and fallback model derivation."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.config import Config, derive_default_litellm_fallback_models


class VertexFallbackConfigTestCase(unittest.TestCase):
    def test_derive_fallback_for_vertex_ai_prefix(self) -> None:
        result = derive_default_litellm_fallback_models(
            "vertex_ai/gemini-4-helium",
            [],
            gemini_model_fallback="gemini-3-flash",
        )
        self.assertEqual(result, ["vertex_ai/gemini-3-flash"])

    def test_derive_fallback_preserves_explicit_provider(self) -> None:
        result = derive_default_litellm_fallback_models(
            "vertex_ai/gemini-4-helium",
            [],
            gemini_model_fallback="gemini/gemini-3-flash",
        )
        self.assertEqual(result, ["gemini/gemini-3-flash"])

    def test_config_loads_vertex_ai_default_and_fallback_with_adc(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text(
                "STOCK_LIST=2330.TW\n"
                "LITELLM_MODEL=vertex_ai/gemini-4-helium\n"
                "GEMINI_MODEL_FALLBACK=gemini-3-flash\n"
                "VERTEXAI_PROJECT=demo-project-123\n"
                "VERTEXAI_LOCATION=global\n",
                encoding="utf-8",
            )
            with patch.dict(
                os.environ,
                {
                    "ENV_FILE": str(env_path),
                    "STOCK_LIST": "2330.TW",
                    "LITELLM_MODEL": "vertex_ai/gemini-4-helium",
                    "GEMINI_MODEL_FALLBACK": "gemini-3-flash",
                    "VERTEXAI_PROJECT": "demo-project-123",
                    "VERTEXAI_LOCATION": "global",
                },
                clear=True,
            ):
                Config.reset_instance()
                cfg = Config.get_instance()
                self.assertEqual(cfg.litellm_model, "vertex_ai/gemini-4-helium")
                self.assertEqual(cfg.litellm_fallback_models, ["vertex_ai/gemini-3-flash"])
                errors = [i for i in cfg.validate_structured() if i.severity == "error"]
                self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
