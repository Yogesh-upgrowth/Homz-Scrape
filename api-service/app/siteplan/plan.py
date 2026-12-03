"""Port of lib/listings/indexPlan.ts (buildIndexPlan) wired as lib/listings/segmentIndexPlan.ts wires it.

Input rows are SANITIZED feed rows in segment order. Rows are addressed by position, never by id, to
reproduce the TS's object-identity semantics (duplicate ids included).
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence
from urllib.parse import urlsplit

from .identity import completeness, unit_fingerprint
from .location import listing_sector_token
from .review import review_indexable
from .sanitize import is_project_record
from .slug import extract_project_name, slug_for_property
from .textutil import is_finite_num, is_num, js_round, js_str, js_string, parse_date_ms, text_key
from .unitfacts import floor_label, has_distinguishing_facts, unit_facts
from .textutil import jsre

COMING_SOON_IMAGE_HASH = "3d29ea7b7e9fbe0da72051ceca0477f2f2fb6f8125aaa5408cce43eacdf7877d"
MIN_AREA_BY_BHK = {1: 300, 2: 450, 3: 600, 4: 900, 5: 1200}
SIZED_TYPES = {"apartment", "builder_floor", "penthouse", "independent_house", "villa"}
MIN_COMPARABLES = 8
BAND = 3
FRESH_DAYS = 30
SOURCE_MAX_AGE_DAYS = 180
RUN_SHARE = 0.05
DAY_MS = 86_400_000
DUPLICATE_PRICE_TOLERANCE = 0.05
MIN_SOCIETY_COMPARABLES = 3
MIN_SECTOR_COMPARABLES = 8

_OWNED_HOST = ".public.blob.vercel-storage.com"
_IMAGE_EXT = jsre(r"\.(jpe?g|png|webp|avif)(\?|$)", True)


def source_of(p: Mapping[str, Any]) -> str:
    i = p.get("id")
    i = i if isinstance(i, str) else ""
    k = i.find(":")
    return i[:k] if k > 0 else "unknown"


def price_of(p: Mapping[str, Any], category: str) -> float | int | None:
    v = p.get("rentMonthly") if category in ("Rent", "Pg") else p.get("priceValue")
    return v if is_finite_num(v) and v > 0 else None


def median(values: Sequence[float]) -> float | None:
    if not values:
        return None
    s = sorted(values)
    mid = len(s) // 2
    return s[mid] if len(s) % 2 else (s[mid - 1] + s[mid]) / 2


def has_owned_photo(images: Any, placeholder: str) -> bool:
    for u in images or []:
        if not isinstance(u, str) or not _IMAGE_EXT.search(u) or placeholder in u:
            continue
        try:
            sp = urlsplit(u)
            if sp.scheme == "https" and (sp.hostname or "").endswith(_OWNED_HOST):
                return True
        except ValueError:
            continue
    return False


def listing_index_gate(p: Mapping[str, Any], placeholder: str) -> list[str]:
    missing = []
    price = any(is_finite_num(p.get(k)) and p.get(k) > 0 for k in ("priceValue", "rentMonthly"))
    if not price:
        missing.append("price")
    av = p.get("areaValue")
    if not (is_finite_num(av) and av > 0):
        missing.append("size")
    if not has_owned_photo(p.get("images"), placeholder):
        missing.append("photo")
    return missing


def source_runs(rows: Sequence[Mapping[str, Any]], now_ms: int) -> dict[str, dict[str, Any]]:
    seen: dict[str, list[int]] = {}
    count: dict[str, int] = {}
    for p in rows:
        src = source_of(p)
        count[src] = count.get(src, 0) + 1
        d = parse_date_ms(p.get("lastSeenAt"))
        if d is None:
            continue
        seen.setdefault(src, []).append(d)
    out: dict[str, dict[str, Any]] = {}
    for source, n in count.items():
        times = sorted(seen.get(source, []))
        if not times:
            out[source] = {"source": source, "rows": n, "lastRun": None, "ageDays": None, "notRefreshed": False, "expired": False}
            continue
        at = times[math.floor((1 - RUN_SHARE) * (len(times) - 1))]
        age = math.floor((now_ms - at) / DAY_MS)
        out[source] = {"source": source, "rows": n, "lastRun": at, "ageDays": age, "notRefreshed": age > FRESH_DAYS, "expired": age > SOURCE_MAX_AGE_DAYS}
    return out


def _distinguishing_score(p: Mapping[str, Any]) -> int:
    f = unit_facts(p)
    keys = ("floor", "furnishing", "facing", "carpetAreaSqft", "superAreaSqft", "builtUpAreaSqft", "bathrooms",
            "view", "age", "ownership", "parking", "deposit", "transaction", "society", "developer")
    return sum(1 for k in keys if f[k] is not None) + (1 if len(f["extraRooms"]) > 0 else 0)


def _beds_of(p: Mapping[str, Any]) -> int | None:
    b = p.get("bedrooms")
    return min(js_round(b), 6) if is_num(b) and b > 0 else None


def build_index_plan(rows: Sequence[dict[str, Any]], category: str, now_ms: int, year: int,
                     facts: dict[int, Any] | None = None) -> dict[str, dict[str, Any]]:
    """`rows`: sanitized rows in segment order. Returns {id: {indexable, reasons, canonicalSlug, [postingIds]}}."""
    n = len(rows)
    plan: dict[str, dict[str, Any]] = {}
    slugs = [slug_for_property(p) for p in rows]
    first_with_slug: dict[str, int] = {}
    for i, s in enumerate(slugs):
        first_with_slug.setdefault(s, i)

    by_fp: dict[str, list[int]] = {}
    for i, p in enumerate(rows):
        fp = unit_fingerprint(p) if p.get("id") else None
        if not fp or not price_of(p, category):
            continue
        by_fp.setdefault(fp, []).append(i)

    clusters: list[list[int]] = []
    clustered: set[int] = set()
    for group in by_fp.values():
        if len(group) < 2:
            continue
        by_price = sorted(group, key=lambda i: price_of(rows[i], category) or 0)
        cluster: list[int] = []

        def flush() -> None:
            nonlocal cluster
            if len(cluster) > 1:
                clusters.append(cluster)
            cluster = []

        for i in by_price:
            anchor = cluster[0] if cluster else None
            a = price_of(rows[anchor], category) if anchor is not None else None
            b = price_of(rows[i], category)
            if anchor is not None and a and b and abs(b - a) / max(a, b) > DUPLICATE_PRICE_TOLERANCE:
                flush()
            cluster.append(i)
        flush()
    for c in clusters:
        clustered.update(c)
    cluster_of_rep: dict[int, list[int]] = {}

    image_use: dict[str, int] = {}

    def count_unit(members: Sequence[int]) -> None:
        own: set[str] = set()
        for i in members:
            for u in rows[i].get("images") or []:
                own.add(u)
        for u in own:
            image_use[u] = image_use.get(u, 0) + 1

    for c in clusters:
        count_unit(c)
    for i in range(n):
        if i not in clustered:
            count_unit([i])

    sectors = [listing_sector_token(p) for p in rows]
    per_sector: dict[str, list[float]] = {}
    for i, p in enumerate(rows):
        price = price_of(p, category)
        area = p.get("areaValue")
        sector = sectors[i]
        if not price or not is_num(area) or area <= 0 or not sector:
            continue
        if p.get("propertyType") not in ("apartment", "builder_floor"):
            continue
        per_sector.setdefault(sector, []).append(price / area)
    sector_median = {s: median(v) for s, v in per_sector.items() if len(v) >= MIN_COMPARABLES}

    unit_key: dict[int, str] = {}
    for i, p in enumerate(rows):
        unit_key[i] = p["id"] if p.get("id") is not None else f"#{i}"
    for c in clusters:
        key = min(rows[i]["id"] for i in c)
        for i in c:
            unit_key[i] = key
    society_groups: dict[str, set[str]] = {}
    sector_groups: dict[str, set[str]] = {}
    societies = [extract_project_name(p) for p in rows]
    society_keys = [text_key(s) for s in societies]
    for i, p in enumerate(rows):
        beds = _beds_of(p)
        if beds is None or not price_of(p, category):
            continue
        key = unit_key[i]
        if society_keys[i]:
            society_groups.setdefault(f"{society_keys[i]}|{beds}", set()).add(key)
        if sectors[i]:
            sector_groups.setdefault(f"{sectors[i]}|{beds}", set()).add(key)

    def others_in(group: set[str] | None, self_priced: bool) -> int:
        return len(group) - (1 if self_priced else 0) if group else 0

    runs = source_runs(rows, now_ms)
    ph = COMING_SOON_IMAGE_HASH

    for i, p in enumerate(rows):
        reasons: list[str] = []
        if not review_indexable(p, year):
            reasons.append("review")
        if is_project_record(p):
            reasons.append("project-record")
        if p.get("reclassified"):
            reasons.append("type-conflict")
        reasons.extend(listing_index_gate(p, ph))

        area = p.get("areaValue") if is_num(p.get("areaValue")) else None
        beds = p.get("bedrooms") if is_num(p.get("bedrooms")) else None
        if area and beds and js_string(p.get("propertyType")) in SIZED_TYPES:
            need = MIN_AREA_BY_BHK.get(min(beds, 5))
            if need is not None and need > area:
                reasons.append("implausible-size")
        sector = sectors[i]
        price = price_of(p, category)
        med = sector_median.get(sector) if sector else None
        if med and price and area and p.get("propertyType") in ("apartment", "builder_floor"):
            psf = price / area
            if psf < med / BAND or psf > med * BAND:
                reasons.append("implausible-price")

        if not sector and not societies[i]:
            reasons.append("location")

        bhk = _beds_of(p)
        soc = society_keys[i]
        self_priced = price_of(p, category) is not None
        society_peers = others_in(society_groups.get(f"{soc}|{bhk}"), self_priced) if bhk is not None and soc else 0
        sector_peers = others_in(sector_groups.get(f"{sector}|{bhk}"), self_priced) if bhk is not None and sector else 0
        if society_peers < MIN_SOCIETY_COMPARABLES and sector_peers < MIN_SECTOR_COMPARABLES:
            reasons.append("no-comparison")
        f = _facts(facts, i, p)
        if not has_distinguishing_facts(f):
            reasons.append("facts")
        if not any(image_use.get(u) == 1 and ph not in u for u in (p.get("images") or [])):
            reasons.append("stock-photos")

        if parse_date_ms(p.get("removedAt")) is not None:
            reasons.append("removed")
        last_seen = parse_date_ms(p.get("lastSeenAt"))
        run = runs.get(source_of(p))
        if last_seen is not None and run and run["lastRun"] is not None:
            missed_by = run["lastRun"] - last_seen
            if run["expired"] or missed_by > FRESH_DAYS * DAY_MS:
                reasons.append("stale")

        if p.get("id"):
            plan[p["id"]] = {"indexable": len(reasons) == 0, "reasons": reasons, "canonicalSlug": None}

    for cluster in clusters:
        def rank(i: int) -> int:
            return 1 if plan.get(rows[i]["id"], {}).get("indexable") else 0

        rep = cluster[0]
        for i in cluster[1:]:
            if rank(i) != rank(rep):
                rep = i if rank(i) > rank(rep) else rep
                continue
            cp, cb = completeness(rows[i]), completeness(rows[rep])
            if cp != cb:
                rep = i if cp > cb else rep
                continue
            rep = i if i < rep else rep
        rep_slug = slugs[rep]
        if first_with_slug.get(rep_slug) != rep:
            continue
        rep_decision = plan.get(rows[rep]["id"])
        if rep_decision is not None:
            rep_decision["postingIds"] = [rows[i]["id"] for i in cluster]
        for i in cluster:
            if i == rep:
                continue
            plan[rows[i]["id"]] = {"indexable": False, "reasons": ["duplicate"], "canonicalSlug": rep_slug}
        cluster_of_rep[rep] = cluster

    _mark_near_copies(rows, plan, category, cluster_of_rep, society_keys, facts)
    return plan


def _facts(cache: dict[int, Any] | None, i: int, p: Mapping[str, Any]) -> dict[str, Any]:
    if cache is None:
        return unit_facts(p)
    f = cache.get(i)
    if f is None:
        f = cache[i] = unit_facts(p)
    return f


def _mark_near_copies(rows, plan, category, cluster_of_rep, society_keys, facts) -> None:
    groups: dict[str, list[int]] = {}
    for i, p in enumerate(rows):
        if not p.get("id") or not plan.get(p["id"], {}).get("indexable"):
            continue
        b = p.get("bedrooms")
        beds = js_round(b) if is_num(b) and b > 0 else None
        society = society_keys[i]
        av = p.get("areaValue")
        area = js_round(av) if is_num(av) and av > 0 else None
        price = price_of(p, category)
        if beds is None or not society or area is None or price is None:
            continue
        groups.setdefault(f"{society}|{js_str(beds)}|{js_str(area)}|{js_str(price)}", []).append(i)

    def last_seen_ms(p: Mapping[str, Any]) -> int:
        d = parse_date_ms(p.get("lastSeenAt"))
        return d if d is not None else 0

    for group in groups.values():
        if len(group) < 2:
            continue
        ranked = sorted(
            group,
            key=lambda i: (-_distinguishing_score(rows[i]), -last_seen_ms(rows[i]), rows[i]["id"]),
        )
        kept: list[tuple[int, str | None]] = []
        for c in ranked:
            f = _facts(facts, c, rows[c])["floor"]
            floor = floor_label(f) if f else None
            if any(kf is None or floor is None or kf == floor for _, kf in kept):
                for m in cluster_of_rep.get(c, [c]):
                    prev = plan.get(rows[m]["id"])
                    dec = {"indexable": False, "reasons": ["near-copy"], "canonicalSlug": None}
                    if m == c and prev and prev.get("postingIds"):
                        dec["postingIds"] = prev["postingIds"]
                    plan[rows[m]["id"]] = dec
            else:
                kept.append((c, floor))
