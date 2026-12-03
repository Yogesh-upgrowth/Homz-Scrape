"""Port of lib/listings/cityMarket.ts buildCityMarket(): the Gurgaon market block of /buy-property and
/rent-property (median by BHK / type / corridor, cheapest and dearest sectors, sentences, FAQs).

Input is what the page hands the TS function: the SORTED, sanitised segment rows (hidden dropped), in
sorted order (the first posting of a duplicate unit wins, so order matters). Output is the CityMarket
object as JSON. Parity-gated by scripts/check_aggregate_parity.py (city_market).
"""

from __future__ import annotations

import re
from typing import Any

from .comparison import bhk_key_of, format_inr, format_inr_exact, to_locale_en_in
from .location import GURGAON_CORRIDORS, listing_corridor_slug, listing_sector_token, sector_label_from_token
from .sanitize import is_project_record
from .textutil import is_finite_num, js_round, js_str, js_string

MIN_MEDIAN_SAMPLE = 3
MIN_SECTOR_COMPARABLES = 8
SECTORS_SHOWN = 10

COMMERCIAL_TYPES = {"office", "retail_shop", "showroom", "warehouse", "co_working", "shop"}
FLAT_TYPES = {"apartment", "penthouse", "studio", "serviced_apartment"}
PSF_TYPES = {"apartment", "penthouse", "studio", "serviced_apartment", "builder_floor"}
SECTOR_FLAT_TYPES = {"apartment", "penthouse", "serviced_apartment", "builder_floor"}
HOUSE_TYPES = {"independent_house", "villa"}
SALE_PSF_BAND = (1000, 150000)
RENT_PSF_BAND = (5, 300)
MAX_SALE_PRICE = 2_500_000_000
MIN_SQFT_PER_BEDROOM = 120
MAX_SQFT_PER_BEDROOM = 4000


def positive(v: Any):
    return v if is_finite_num(v) and v > 0 else None


def _truthy(v: Any) -> bool:
    if v is None or v is False:
        return False
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return v == v and v != 0
    if isinstance(v, str):
        return v != ""
    return True


def _implausible_size(bedrooms, sqft) -> bool:
    if not bedrooms or bedrooms < 1:
        return False
    per_bed = sqft / bedrooms
    return per_bed < MIN_SQFT_PER_BEDROOM or per_bed > MAX_SQFT_PER_BEDROOM


def _percentile(s: list, p: float) -> int:
    idx = (len(s) - 1) * p
    lo = int(idx // 1)
    hi = -int(-idx // 1)
    return js_round(s[lo] + (s[hi] - s[lo]) * (idx - lo))


def _summarize(values: list):
    if len(values) < MIN_MEDIAN_SAMPLE:
        return None
    s = sorted(values)
    return {"low": _percentile(s, 0.1), "median": _percentile(s, 0.5), "high": _percentile(s, 0.9)}


def _bhk_group(bhk: str):
    if bhk in ("5", "6"):
        return "5"
    if bhk in ("1", "2", "3", "4"):
        return bhk
    return None


def _is_residential_unit(p: dict) -> bool:
    if _truthy(p.get("isCommercial")):
        return False
    if js_string(p.get("propertyType")) in COMMERCIAL_TYPES:
        return False
    return not is_project_record(p)


def _implausible_entry(p: dict, category: str, price, area) -> bool:
    if area and _implausible_size(positive(p.get("bedrooms")), area):
        return True
    if category == "Sale":
        if price and price > MAX_SALE_PRICE:
            return True
        if price and area:
            psf = price / area
            return psf < SALE_PSF_BAND[0] or psf > SALE_PSF_BAND[1]
        return False
    if price and area:
        r = price / area
        return r < RENT_PSF_BAND[0] or r > RENT_PSF_BAND[1]
    return False


_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def _title_key(title: Any) -> str:
    return _NON_ALNUM.sub(" ", js_string(title).lower()).strip(" ")


def _units_of(listings: list[dict], category: str):
    ids: set = set()
    keys: set = set()
    out: list[dict] = []
    excluded = 0
    for p in listings:
        if not _is_residential_unit(p):
            continue
        pid = p.get("id") if isinstance(p.get("id"), str) and p.get("id") else None
        bhk = bhk_key_of(p)
        typ = "other" if p.get("propertyType") is None else js_str(p.get("propertyType"))
        price = positive(p.get("priceValue")) if category == "Sale" else positive(p.get("rentMonthly"))
        area = positive(p.get("areaValue"))
        key = "|".join([bhk, typ, "" if area is None else js_str(area), "" if price is None else js_str(price), _title_key(p.get("title"))])
        if (pid and pid in ids) or key in keys:
            continue
        if pid:
            ids.add(pid)
        keys.add(key)
        if _implausible_entry(p, category, price, area):
            excluded += 1
            continue
        psf = js_round(price / area) if category == "Sale" and price and area and typ in PSF_TYPES else None
        out.append({
            "id": pid, "bhk": bhk, "type": typ, "price": price, "area": area, "psf": psf,
            "sector": listing_sector_token(p), "corridor": listing_corridor_slug(p),
            "updatedAt": p["updatedAt"] if isinstance(p.get("updatedAt"), str) else None,
        })
    return out, excluded


def _newest(units: list[dict]):
    from .aggregates import parse_js_date_ms  # late import: aggregates imports this module

    best = None
    for u in units:
        if not u["updatedAt"]:
            continue
        t = parse_js_date_ms(u["updatedAt"])
        if t is None:
            continue
        if best is None or t > best[1]:
            best = (u["updatedAt"], t)
    return best[0] if best else None


def _vals(rows, key):
    return [u[key] for u in rows if u[key] is not None]


def _bhk_rows(units, category):
    out = []
    for key, label in (("1", "1 BHK"), ("2", "2 BHK"), ("3", "3 BHK"), ("4", "4 BHK"), ("5", "5+ BHK")):
        rows = [u for u in units if _bhk_group(u["bhk"]) == key]
        prices = _vals(rows, "price")
        psfs = _vals(rows, "psf") if category == "Sale" else []
        s, ps = _summarize(prices), _summarize(psfs)
        out.append({"key": key, "label": label, "units": len(rows), "priced": len(prices),
                    "low": s["low"] if s else None, "median": s["median"] if s else None, "high": s["high"] if s else None,
                    "medianPsf": ps["median"] if ps else None, "psfSample": len(psfs)})
    return out


def _type_rows(units, category):
    defs = [("flat", "Flats and apartments", lambda u: u["type"] in FLAT_TYPES),
            ("builder_floor", "Builder floors", lambda u: u["type"] == "builder_floor")]
    if category == "Sale":
        defs.append(("plot", "Plots", lambda u: u["type"] == "plot"))
    defs.append(("house", "Independent houses and villas", lambda u: u["type"] in HOUSE_TYPES))
    out = []
    for key, label, match in defs:
        rows = [u for u in units if match(u)]
        prices = _vals(rows, "price")
        psfs = _vals(rows, "psf") if category == "Sale" else []
        s = _summarize(prices)
        ps = _summarize(psfs)
        out.append({"key": key, "label": label, "units": len(rows), "priced": len(prices),
                    "low": s["low"] if s else None, "median": s["median"] if s else None, "high": s["high"] if s else None,
                    "medianPsf": ps["median"] if ps else None})
    return out


def _lc(s: str):
    return (s.lower(), s)


def _corridor_rows(units, category):
    out = []
    for c in GURGAON_CORRIDORS:
        rows = [u for u in units if u["corridor"] == c.slug]
        prices = _vals(rows, "price")
        psfs = _vals(rows, "psf") if category == "Sale" else []
        s, ps = _summarize(prices), _summarize(psfs)
        out.append({"slug": c.slug, "label": c.label, "units": len(rows), "priced": len(prices),
                    "median": s["median"] if s else None, "medianPsf": ps["median"] if ps else None, "psfSample": len(psfs)})
    out = [r for r in out if r["units"] > 0]
    out.sort(key=lambda r: (-r["units"], _lc(r["label"])))  # labels are plain ASCII: ICU order == this
    return out


def _sector_lists(units, category):
    by: dict[str, list] = {}
    for u in units:
        if not u["sector"]:
            continue
        value = None
        if category == "Sale":
            value = u["psf"]
        elif u["bhk"] in ("2", "3") and u["type"] in SECTOR_FLAT_TYPES:
            value = u["price"]
        if value is None:
            continue
        by.setdefault(u["sector"], []).append(value)
    ranked = []
    for token, values in by.items():
        if len(values) < MIN_SECTOR_COMPARABLES:
            continue
        s = _summarize(values)
        ranked.append({"token": token, "label": sector_label_from_token(token), "median": s["median"] if s else 0, "sample": len(values)})
    ranked.sort(key=lambda r: (r["median"], r["token"]))  # tokens are [0-9a-z]: ICU order == code point order
    n = len(ranked)
    cheap = min(SECTORS_SHOWN, -(-n // 2))
    cheapest = ranked[:cheap]
    dearest = list(reversed(ranked[max(cheap, n - SECTORS_SHOWN):]))
    return cheapest, dearest


def _join(names: list[str]) -> str:
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def _amount(n, category):
    text = format_inr(n) or ""
    return text if category == "Sale" else f"{text} a month"


def _psf_text(n):
    return f"{format_inr_exact(n) or ''} per sq ft"


def _sentences(m: dict, category: str) -> list[str]:
    sale = category == "Sale"
    out = []
    if m["total"] > 0:
        lead = "1 home is" if m["total"] == 1 else f"{to_locale_en_in(m['total'])} homes are"
        out.append(f"{lead} listed {'for sale' if sale else 'for rent'} in Gurgaon on HomzRealtor.")
    for k in (["2", "3"] if sale else ["1", "2", "3"]):
        row = next((r for r in m["byBhk"] if r["key"] == k), None)
        if not row or row["median"] is None or row["low"] is None or row["high"] is None:
            continue
        out.append(f"A {row['label']} asks a median {_amount(row['median'], category)}; most ask between {_amount(row['low'], category)} and {_amount(row['high'], category)}.")
    if m["psf"]:
        out.append(f"Across {to_locale_en_in(m['psf']['sample'])} apartments, penthouses and builder floors with a listed size, the median asking price is {_psf_text(m['psf']['median'])}.")
    if len(m["sectorsCheapest"]) >= 3 and len(m["sectorsDearest"]) >= 3:
        basis = "By price per sq ft" if sale else "By median rent a month for 2 and 3 BHK flats"
        dear = [s["label"] for s in m["sectorsDearest"][:3]]
        cheap = [s["label"] for s in m["sectorsCheapest"][:3]]
        out.append(f"{basis}, the dearest sectors listed are {_join(dear)}; the cheapest are {_join(cheap)}.")
    vk = "medianPsf" if sale else "median"
    corridors = [c for c in m["byCorridor"] if c[vk] is not None]
    if len(corridors) >= 2:
        ranked = sorted(corridors, key=lambda c: (-c[vk], _lc(c["label"])))
        hi, lo = ranked[0], ranked[-1]
        fig = (lambda c: _psf_text(c[vk])) if sale else (lambda c: _amount(c[vk], category))
        out.append(f"Among corridors, {hi['label']} has the highest median {'price per sq ft' if sale else 'rent'} ({fig(hi)}) and {lo['label']} the lowest ({fig(lo)}).")
    if sale:
        extra = [next((t for t in m["byType"] if t["key"] == "plot"), None), next((t for t in m["byType"] if t["key"] == "house"), None)]
    else:
        extra = [next((t for t in m["byType"] if t["key"] == "house"), None)]
    pick = [t for t in extra if t and t["median"] is not None and t["low"] is not None and t["high"] is not None]
    pick.sort(key=lambda t: -t["units"])
    if pick:
        p = pick[0]
        subject = "Plots" if p["key"] == "plot" else "Independent houses and villas"
        out.append(f"{subject} ask a median {_amount(p['median'], category)}; most ask between {_amount(p['low'], category)} and {_amount(p['high'], category)}.")
    return out[:7]


def _faqs(m: dict, category: str) -> list[dict]:
    sale = category == "Sale"
    faqs = []
    for k in (["2", "3"] if sale else ["1", "2", "3"]):
        row = next((r for r in m["byBhk"] if r["key"] == k), None)
        if not row or row["median"] is None or row["low"] is None or row["high"] is None:
            continue
        q = f"What is the price of a {k} BHK flat in Gurgaon?" if sale else f"What is the rent for a {k} BHK flat in Gurgaon?"
        faqs.append({"q": q, "a": f"A {k} BHK asks a median {_amount(row['median'], category)} across {to_locale_en_in(row['priced'])} listed units; most ask between {_amount(row['low'], category)} and {_amount(row['high'], category)}."})
    fmt = (lambda s: f"{s['label']} ({_psf_text(s['median'])})") if sale else (lambda s: f"{s['label']} ({_amount(s['median'], category)})")
    if len(m["sectorsCheapest"]) >= 3:
        names = [fmt(s) for s in m["sectorsCheapest"][:3]]
        faqs.append({
            "q": "Which sectors of Gurgaon have the cheapest flats?" if sale else "Which sectors have the lowest rent?",
            "a": (f"By median asking price per sq ft, with at least {MIN_SECTOR_COMPARABLES} priced listings in each sector, the cheapest are {_join(names)}."
                  if sale else f"By median rent for 2 and 3 BHK flats, with at least {MIN_SECTOR_COMPARABLES} listings in each sector, the lowest are {_join(names)}."),
        })
    if len(m["sectorsDearest"]) >= 3:
        names = [fmt(s) for s in m["sectorsDearest"][:3]]
        faqs.append({
            "q": "Which sectors of Gurgaon have the most expensive flats?" if sale else "Which sectors have the highest rent?",
            "a": (f"By median asking price per sq ft, with at least {MIN_SECTOR_COMPARABLES} priced listings in each sector, the dearest are {_join(names)}."
                  if sale else f"By median rent for 2 and 3 BHK flats, with at least {MIN_SECTOR_COMPARABLES} listings in each sector, the highest are {_join(names)}."),
        })
    if sale and m["psf"]:
        faqs.append({"q": "What is the price per sq ft in Gurgaon?",
                     "a": f"The median asking price across {to_locale_en_in(m['psf']['sample'])} apartments, penthouses and builder floors with a listed size is {_psf_text(m['psf']['median'])}."})
    if m["total"] > 0:
        parts = [f"{to_locale_en_in(t['units'])} {t['label'].lower()}" for t in m["byType"] if t["units"] > 0]
        breakdown = f" Of these, {_join(parts)}." if parts else ""
        faqs.append({
            "q": "How many flats are listed for sale in Gurgaon?" if sale else "How many flats are listed for rent in Gurgaon?",
            "a": f"{to_locale_en_in(m['total'])} residential units are listed {'for sale' if sale else 'for rent'} in Gurgaon on HomzRealtor, each counted once.{breakdown}",
        })
    return faqs[:7]


def build_city_market(listings: list[dict], category: str) -> dict:
    """listings: the sorted, sanitised segment rows (hidden ids dropped). category: "Sale" | "Rent"."""
    units, excluded = _units_of(listings, category)
    priced = sum(1 for u in units if u["price"] is not None)
    psfs = [u["psf"] for u in units if u["psf"] is not None] if category == "Sale" else []
    ps = _summarize(psfs)
    cheapest, dearest = _sector_lists(units, category)
    base = {
        "category": category, "total": len(units), "priced": priced,
        "byBhk": _bhk_rows(units, category), "byType": _type_rows(units, category), "byCorridor": _corridor_rows(units, category),
        "sectorsCheapest": cheapest, "sectorsDearest": dearest,
        "psf": {"median": ps["median"], "sample": len(psfs)} if ps else None,
        "excluded": excluded, "asOf": _newest(units),
    }
    return {**base, "sentences": _sentences(base, category), "faqs": _faqs(base, category)}
