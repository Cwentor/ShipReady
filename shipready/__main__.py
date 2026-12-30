"""Module CLI entry point: ``python -m shipready verify-evidence <zip> [--strict]``."""
from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from .evidence_verify import verify_evidence_package


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m shipready", description="ShipReady command line tools.")
    sub = parser.add_subparsers(dest="command", required=True)
    verify = sub.add_parser("verify-evidence", help="校验离线证据包 ZIP 的文件完整性与用例结论一致性")
    verify.add_argument("zip_path", metavar="zip路径", help="待校验的 <run_id>-evidence.zip 文件路径")
    verify.add_argument("--strict", action="store_true", help="将未在 manifest.json 登记的文件视为校验失败")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "verify-evidence":
        result = verify_evidence_package(args.zip_path, strict=args.strict)
        for warning in result.warnings:
            print(f"警告（WARNING）：{warning}")
        for error in result.errors:
            print(f"错误：{error}", file=sys.stderr)
        if result.ok:
            print(result.summary_line)
            return 0
        print(f"校验失败：共 {len(result.errors)} 个问题（strict={args.strict}）", file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
