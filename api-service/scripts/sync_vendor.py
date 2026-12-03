"""Vendor the scraper's pure mapping code into api-service/app/vendor.

Why vendoring: the Vercel project's root directory is `api-service/`, so it
cannot import `../src/homz`. Why a script rather than hand copies: the feed
transformer must not drift (spec section 4.1), so the copies are generated
mechanically (only the import paths are rewritten, plus a header) and a test
(`tests/test_vendor_sync.py`) fails when the source and the vendored copy differ.

    python scripts/sync_vendor.py          # (re)write app/vendor/*
    python scripts/sync_vendor.py --check  # exit 1 if out of sync

No scraper file is modified; this only reads `src/homz/**`.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT.parent / "src" / "homz"
DEST = ROOT / "app" / "vendor"

# (source relative to src/homz, vendored module name)
FILES = [
    ("common/enums.py", "enums.py"),
    ("common/schema.py", "schema.py"),
    ("common/parsing.py", "parsing.py"),
    ("common/dedupe.py", "dedupe.py"),
    ("enrichment/rera_matching.py", "rera_matching.py"),
    ("services/freshness.py", "freshness.py"),
    ("services/feed.py", "feed.py"),
    ("services/listings_feed.py", "listings_feed.py"),
    ("db/codecs.py", "codecs.py"),
]

REWRITES = [
    (r"homz\.common\.(enums|schema|parsing|dedupe)\b", r"app.vendor.\1"),
    (r"homz\.common\.geo\b", "app.vendor.shim_geo"),
    (r"homz\.enrichment\.rera_matching\b", "app.vendor.rera_matching"),
    (r"homz\.services\.(freshness|feed|listings_feed)\b", r"app.vendor.\1"),
    (r"homz\.db\.codecs\b", "app.vendor.codecs"),
    (r"from homz\.db import documents as D", "from app.vendor import shim_documents as D"),
    (r"homz\.settings\b", "app.vendor.shim_settings"),
    (r"homz\.images\.blobstore\b", "app.vendor.shim_blobstore"),
]


def render(src_rel: str) -> str:
    text = (SRC / src_rel).read_text(encoding="utf-8")
    for pattern, repl in REWRITES:
        text = re.sub(pattern, repl, text)
    left = re.findall(r"homz\.[a-z_.]+", text)
    # Only prose mentions may remain (docstrings/comments); real imports must not.
    bad = [m for m in re.findall(r"^\s*(?:from|import)\s+(homz\S*)", text, re.M)]
    if bad:
        raise SystemExit(f"{src_rel}: unrewritten imports {bad}")
    header = (
        f'# VENDORED from src/homz/{src_rel} by scripts/sync_vendor.py.\n'
        "# DO NOT EDIT: change the original and re-run the script. Only import paths differ.\n"
    )
    del left
    # keep a module docstring first when present: put header after __future__-safe position
    return header + text


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    DEST.mkdir(parents=True, exist_ok=True)
    stale: list[str] = []
    for src_rel, name in FILES:
        expected = render(src_rel)
        target = DEST / name
        current = target.read_text(encoding="utf-8") if target.exists() else None
        if current != expected:
            stale.append(name)
            if not args.check:
                target.write_text(expected, encoding="utf-8", newline="\n")
    if args.check:
        if stale:
            print("OUT OF SYNC:", ", ".join(stale))
            return 1
        print(f"vendor in sync ({len(FILES)} files)")
        return 0
    print(f"wrote {len(stale)} file(s)" if stale else "already up to date")
    return 0


if __name__ == "__main__":
    sys.exit(main())
