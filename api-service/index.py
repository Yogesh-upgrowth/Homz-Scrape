"""Vercel entrypoint: Vercel looks for a FastAPI instance named `app`."""

from app.main import app  # noqa: F401
