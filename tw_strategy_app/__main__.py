# -*- coding: utf-8 -*-
"""CLI entrypoint for the standalone Taiwan Stock Strategy Web App (`python -m tw_strategy_app`)."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import List, Optional


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tw_strategy_app",
        description="Standalone Taiwan Stock Strategy FastAPI Web App",
    )
    subparsers = parser.add_subparsers(dest="command")

    def _add_serve_args(p: argparse.ArgumentParser) -> None:
        p.add_argument("--host", default=None, help="Override bind host from settings.yaml")
        p.add_argument("--port", type=int, default=None, help="Override bind port from settings.yaml")
        p.add_argument(
            "--provider",
            default=None,
            choices=("yfinance", "yahoo", "yuanta", "yuanta_spark"),
            help="Override Taiwan data source provider (default from settings.yaml: yfinance)",
        )
        p.add_argument("--config", default=None, help="Path to custom settings.yaml")

    _add_serve_args(parser)
    serve_parser = subparsers.add_parser("serve", help="Start the local Taiwan strategy web app server")
    _add_serve_args(serve_parser)
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    import uvicorn

    from src.config import setup_env
    from src.logging_config import setup_logging
    from tw_strategy_app.app import create_app
    from tw_strategy_app.config import load_settings

    setup_env()
    setup_logging(log_prefix="tw_strategy_app")

    config_path = Path(args.config) if args.config else None
    settings = load_settings(
        config_path=config_path,
        provider_override=args.provider,
        host_override=args.host,
        port_override=args.port,
    )
    app = create_app(settings)
    uvicorn.run(app, host=settings.host, port=settings.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
