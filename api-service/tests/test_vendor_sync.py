import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(not (ROOT.parent / "src" / "homz").exists(), reason="scraper source not alongside")
def test_vendored_exporter_is_in_sync_with_scraper_source():
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "sync_vendor.py"), "--check"], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
