"""Stand-in for `homz.images.blobstore.url_for` (same constant, same logic)."""

PUBLIC_BASE = "https://gnunxcv3vxg0q9wy.public.blob.vercel-storage.com/"


def url_for(path: str) -> str:
    return path if path.startswith("http") else PUBLIC_BASE + path.lstrip("/")
