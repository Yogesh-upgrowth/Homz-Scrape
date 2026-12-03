"""Stand-in for `homz.common.geo` (only reached from scraper-side helpers we never call)."""


def detect_city(text):  # pragma: no cover
    raise NotImplementedError("geo detection is scraper-side; not available in homz-api")
