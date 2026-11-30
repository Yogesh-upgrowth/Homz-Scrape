"""Local-verification helpers: load the Atlas URI from the scraper's .env and mask it.

Only used by scripts and opt-in tests. The URI is read into the process
environment at runtime and is never printed, copied or committed.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

DEFAULT_ENV_FILE = Path(
    r"C:\Users\MD INTEKHAB ALAM\Desktop\Yogesh\homz-scrape\Homz-Scrape\.env"
)
# HOMZ_PLACEHOLDER_PATH is deliberately NOT loaded: the exported feed we compare against carries no
# placeholder image (3,308 sale rows have images: []), so loading it would break feed parity.
_WANTED = ("HOMZ_MONGODB_URI", "HOMZ_MONGODB_DATABASE")


def mask_uri(text: str) -> str:
    """Hide credentials and host in any mongodb URI found in `text`."""
    return re.sub(r"mongodb(?:\+srv)?://[^\s'\"]+", "mongodb://<masked>", str(text))


def load_env_file(path: str | os.PathLike[str] | None = None, *, override: bool = False) -> bool:
    """Load only the HOMZ_* keys this service needs. Returns True if the file was read."""
    from dotenv import dotenv_values

    env_path = Path(path or os.environ.get("HOMZ_ENV_FILE") or DEFAULT_ENV_FILE)
    if not env_path.is_file():
        return False
    values = dotenv_values(env_path)
    for key in _WANTED:
        val = values.get(key)
        if val and (override or key not in os.environ):
            os.environ[key] = val
    return True
