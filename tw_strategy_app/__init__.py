# -*- coding: utf-8 -*-
"""Standalone Taiwan Stock Strategy FastAPI Web App."""

from __future__ import annotations

__version__ = "0.1.0"


def create_app(*args, **kwargs):
    """Lazily create and return the FastAPI application instance."""
    from tw_strategy_app.app import create_app as _create_app

    return _create_app(*args, **kwargs)


__all__ = ["__version__", "create_app"]
