"""Shared safety gate for scripts that can write (ensure_indexes, backfill, refresh).

Every such script is dry-run by default. `--apply` additionally requires
HOMZ_ALLOW_WRITES=1 in the environment, so a stray flag can never write alone.
"""

from __future__ import annotations

import argparse
import os
import sys


def add_apply_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--apply", action="store_true", help="perform writes (also needs HOMZ_ALLOW_WRITES=1)")


def require_apply_allowed(args: argparse.Namespace) -> bool:
    """Return True when writes may proceed; exit(2) if --apply is set without the env gate."""
    if not getattr(args, "apply", False):
        return False
    if os.environ.get("HOMZ_ALLOW_WRITES") != "1":
        print("REFUSED: --apply requires HOMZ_ALLOW_WRITES=1 in the environment. Nothing was changed.", file=sys.stderr)
        raise SystemExit(2)
    return True


def is_local_uri(uri: str) -> bool:
    return uri.startswith("mongodb://") and any(h in uri for h in ("127.0.0.1", "localhost"))
