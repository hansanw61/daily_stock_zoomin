# -*- coding: utf-8 -*-
"""CLI entrypoint for Research Studio (`python -m research_studio`)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import List, Optional, Tuple


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m research_studio",
        description="Research Studio standalone report generator",
    )
    subparsers = parser.add_subparsers(dest="command")

    serve_parser = subparsers.add_parser("serve", help="Start the local single-page form server")
    serve_parser.add_argument("--host", default=None, help="Override bind host from targets.yaml")
    serve_parser.add_argument("--port", type=int, default=None, help="Override bind port from targets.yaml")

    gen_parser = subparsers.add_parser("generate", help="Generate one report from CLI")
    gen_parser.add_argument("--target", required=True, help="Target id from targets.yaml")
    gen_parser.add_argument("--pdf", action="append", default=[], help="Path to a PDF file (repeatable)")
    gen_parser.add_argument("--url", action="append", default=[], help="Extra public URL (repeatable)")

    return parser


def _cmd_serve(host: Optional[str], port: Optional[int]) -> int:
    import uvicorn

    from research_studio.app import create_app
    from research_studio.config import load_config
    from src.config import setup_env
    from src.logging_config import setup_logging

    setup_env()
    setup_logging(log_prefix="research_studio")
    cfg = load_config()
    bind_host = host if host is not None else cfg.settings.host
    bind_port = port if port is not None else cfg.settings.port
    app = create_app(cfg)
    uvicorn.run(app, host=bind_host, port=bind_port)
    return 0


def _cmd_generate(target_id: str, pdf_paths: List[str], urls: List[str]) -> int:
    from research_studio.pipeline import generate_report
    from src.config import setup_env
    from src.logging_config import setup_logging

    setup_env()
    setup_logging(log_prefix="research_studio")

    pdfs: List[Tuple[str, bytes]] = []
    for raw_path in pdf_paths:
        path = Path(raw_path)
        pdfs.append((path.name, path.read_bytes()))

    result = generate_report(target_id, pdfs=pdfs, extra_urls=urls)
    if result.warnings:
        for warn in result.warnings:
            print(f"WARNING: {warn}", file=sys.stderr)
    print(str(result.path))
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command in (None, "serve"):
        return _cmd_serve(getattr(args, "host", None), getattr(args, "port", None))
    if args.command == "generate":
        return _cmd_generate(args.target, list(args.pdf or []), list(args.url or []))
    parser.error(f"Unknown command: {args.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
