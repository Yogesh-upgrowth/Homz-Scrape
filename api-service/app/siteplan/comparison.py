r"""Port of lib/listings/unitComparison.ts buildUnitComparison + the glue of unitComparisonFor
(lib/intelligence/get-listing-record.ts): the per-listing "how this unit compares" block of a unit
page, precomputed for a whole segment (stored by backfill_site_aggregates.py --with-comparison as
`site.comparison`).

Inputs are the sanitised, hidden-dropped segments (segment order) of BOTH sides; formatting uses the
site's formatInr / formatInrExact semantics (Intl en-IN, toFixed with exact-decimal half-up).
"""

from __future__ import annotations

import math
import re
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Callable, Mapping, Sequence

from .location import WS, listing_sector_token
from .textutil import is_finite_num, js_round, js_string, text_key

MIN_SOCIETY_PEERS = 3
MIN_SECTOR_PEERS = 8
MIN_FLOOR_PEERS = 4
MIN_FLOOR_BAND = 3
MIN_MEDIAN = 3
WORDS = ["", "one", "two", "three", "four", "five"]
NOUNS = {
    "apartment": ("flat", "flats"),
    "builder_floor": ("builder floor", "builder floors"),
    "penthouse": ("penthouse", "penthouses"),
    "villa": ("villa", "villas"),
    "independent_house": ("house", "houses"),
    "plot": ("plot", "plots"),
}

_S = "[" + WS + "]"
_BHK_TEXT = re.compile(r"(\d)" + _S + r"*BHK", re.I | re.A)
_STUDIO = re.compile(r"\b(studio|1" + _S + r"*RK)\b", re.I | re.A)


# ---- JS number formatting ---------------------------------------------------------------------

def js_to_fixed(x: float, digits: int) -> str:
    """Number.prototype.toFixed: exact binary value, ties go to the larger magnitude."""
    d = Decimal(abs(x)).quantize(Decimal(1).scaleb(-digits), rounding=ROUND_HALF_UP)
    s = format(d, "f")
    return ("-" if x < 0 and d != 0 else "") + s


def _indian_group(digits: str) -> str:
    if len(digits) <= 3:
        return digits
    head, tail = digits[:-3], digits[-3:]
    parts = []
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    if head:
        parts.insert(0, head)
    return ",".join(parts) + "," + tail


def to_locale_en_in(n: float) -> str:
    """(Math.round(n)).toLocaleString("en-IN")"""
    r = js_round(n)
    return ("-" if r < 0 else "") + _indian_group(str(abs(r)))


def format_inr_exact(n: float | None) -> str | None:
    """new Intl.NumberFormat("en-IN", {style:"currency", currency:"INR", maximumFractionDigits:0})"""
    if n is None:
        return None
    d = Decimal(abs(n)).quantize(Decimal(1), rounding=ROUND_HALF_UP)  # halfExpand
    body = _indian_group(str(int(d)))
    return ("-" if n < 0 and d != 0 else "") + "₹" + body


def format_inr(n: float | None) -> str | None:
    if n is None:
        return None
    a = abs(n)
    if a >= 1e7:
        return "₹" + js_to_fixed(n / 1e7, 2) + " Cr"
    if a >= 1e5:
        l = n / 1e5
        return "₹" + (js_to_fixed(l, 0) if float(l).is_integer() else js_to_fixed(l, 2)) + " Lakh"
    return format_inr_exact(n)


# ---- helpers (unitComparison.ts) --------------------------------------------------------------

def positive(v: Any):
    return v if is_finite_num(v) and v > 0 else None


def price_of(p: Mapping, side: str):
    return positive(p.get("rentMonthly") if side == "rent" else p.get("priceValue"))


def area_of(p: Mapping):
    return positive(p.get("areaValue"))


def psf_of(p: Mapping, side: str):
    price, area = price_of(p, side), area_of(p)
    return price / area if price and area else None


def median(values: list):
    if len(values) < MIN_MEDIAN:
        return None
    s = sorted(values)
    mid = len(s) // 2
    return s[mid] if len(s) % 2 else (s[mid - 1] + s[mid]) / 2


def ordinal(n: int) -> str:
    suffix = ["th", "st", "nd", "rd"]
    v = n % 100
    k = math.fmod(v - 20, 10)  # JS remainder keeps the dividend's sign
    pick = None
    if 0 <= k < len(suffix):
        pick = suffix[int(k)]
    if pick is None and 0 <= v < len(suffix):
        pick = suffix[v]
    return "%d%s" % (n, pick or suffix[0])


def pct_diff(value: float, base: float) -> int:
    return js_round(((value - base) / base) * 100)


def gap_phrase(pct: int, base: str) -> str:
    if pct == 0:
        return "level with " + base
    return ("%d%% below %s" % (-pct, base)) if pct < 0 else ("%d%% above %s" % (pct, base))


def sqft(n: float) -> str:
    return to_locale_en_in(n) + " sq ft"


def capitalise(s: str) -> str:
    return s[:1].upper() + s[1:]


def bhk_words(bhk: str) -> str:
    n = float(bhk)
    if 1 <= n <= 5:
        return WORDS[int(n)] + "-bedroom"
    return ("6+" if bhk == "6" else bhk) + " BHK"


def bhk_numeric(bhk: str) -> str:
    return "6+ BHK" if bhk == "6" else bhk + " BHK"


def noun_of(p: Mapping, plural: bool) -> str:
    n = NOUNS.get(js_string(p.get("propertyType")))
    if not n:
        return "units" if plural else "unit"
    return n[1] if plural else n[0]


def rank_phrase(rank: int, total: int) -> str:
    if rank == 1:
        return "the lowest"
    if rank == total:
        return "the highest"
    return "the " + ordinal(rank) + " lowest"


def bhk_key_of(p: Mapping) -> str:
    beds = positive(p.get("bedrooms"))
    if beds:
        return str(min(js_round(beds), 6))
    text = js_string(p.get("configuration")) + " " + js_string(p.get("title"))
    m = _BHK_TEXT.search(text)
    if m:
        return m.group(1)
    if _STUDIO.search(text):
        return "studio"
    return "other"


class Rows:
    """The rows of one society or sector (segment order), with per-row caches."""

    def __init__(self, units: Sequence[dict], facts_of: Callable[[dict], dict], floor_label: Callable[[dict], str]):
        self.units = list(units)
        self._facts_of = facts_of
        self._floor_label = floor_label
        self._by_bhk: dict[str, list[dict]] | None = None

    def by_bhk(self, bhk: str, keyer: Callable[[dict], str]) -> list[dict]:
        if self._by_bhk is None:
            self._by_bhk = {}
            for p in self.units:
                self._by_bhk.setdefault(keyer(p), []).append(p)
        return self._by_bhk.get(bhk, [])


class Comparer:
    """buildUnitComparison with per-row caches shared across all subjects of a segment."""

    def __init__(self, facts_of: Callable[[dict], dict], floor_label: Callable[[dict], str]):
        self.facts_of = facts_of
        self.floor_label = floor_label
        self._bhk: dict[int, str] = {}
        self._fk: dict[tuple, str] = {}

    def bhk(self, p: dict) -> str:
        k = id(p)
        v = self._bhk.get(k)
        if v is None:
            v = self._bhk[k] = bhk_key_of(p)
        return v

    def fact_key(self, p: dict, side: str) -> str:
        k = (id(p), side)
        v = self._fk.get(k)
        if v is None:
            f = self.facts_of(p)
            fl = self.floor_label(f["floor"]) if f.get("floor") else ""
            v = "|".join(
                [
                    self.bhk(p),
                    js_string(p.get("propertyType")),
                    js_string(area_of(p)) if area_of(p) is not None else "",
                    js_string(price_of(p, side)) if price_of(p, side) is not None else "",
                    fl,
                    js_string(f.get("facing")),
                    js_string(f.get("furnishing")),
                ]
            )
            self._fk[k] = v
        return v

    def peers_of(self, units: Rows | None, subject: dict, bhk: str, side: str) -> list[dict]:
        if units is None:
            return []
        seen = {self.fact_key(subject, side)}
        out: list[dict] = []
        sid = subject.get("id")
        for p in units.by_bhk(bhk, self.bhk):
            if p is subject or (sid and p.get("id") == sid):
                continue
            key = self.fact_key(p, side)
            if key in seen:
                continue
            seen.add(key)
            out.append(p)
        return out

    def build(
        self,
        unit: dict,
        society_units: Rows | None,
        sector_units: Rows | None,
        other_society: Rows | None,
        other_sector: Rows | None,
        *,
        side: str,
        society_name: str | None,
        sector_label: str | None,
        sector_price: Mapping | None,
    ) -> dict:
        sentences: list[str] = []
        facts: list[dict] = []
        state = {"n": 0}

        def add(sentence, fact):
            if not sentence or not fact:
                return
            sentences.append(sentence)
            facts.append(fact)
            state["n"] += 1

        society, sector = society_name, sector_label
        bhk = self.bhk(unit)
        if not re.fullmatch(r"[0-9]+", bhk):
            return {"sentences": sentences, "facts": facts, "comparisons": 0}
        bhk_word, bhk_num = bhk_words(bhk), bhk_numeric(bhk)
        noun_plural, noun_singular = noun_of(unit, True), noun_of(unit, False)
        price, area = price_of(unit, side), area_of(unit)
        txt = lambda n: format_inr_exact(n) or ""  # noqa: E731
        lakh = lambda n: format_inr(n) or ""  # noqa: E731

        # 1. in its society
        subject_value = psf_of(unit, side) if side == "sale" else price
        if society and subject_value is not None:
            vals = [
                v
                for p in self.peers_of(society_units, unit, bhk, side)
                if (v := (psf_of(p, side) if side == "sale" else price_of(p, side))) is not None
            ]
            med = median(vals)
            if len(vals) >= MIN_SOCIETY_PEERS and med is not None:
                total = len(vals) + 1
                rank = 1 + sum(1 for v in vals if v < subject_value)
                pct = pct_diff(subject_value, med)
                gap = gap_phrase(pct, "the society median")
                if side == "sale":
                    sentence = "At %s per sq ft this is %s of the %d %s %s listed for sale in %s, %s of %s per sq ft." % (
                        txt(subject_value), rank_phrase(rank, total), total, bhk_word, noun_plural, society, gap, txt(med))
                else:
                    sentence = "At %s a month this is %s of the %d %s %s listed for rent in %s, %s of %s a month." % (
                        txt(subject_value), rank_phrase(rank, total), total, bhk_word, noun_plural, society, gap, txt(med))
                add(sentence, {
                    "label": "Against society median",
                    "value": "Level with median" if pct == 0 else "%d%% %s" % (abs(pct), "below" if pct < 0 else "above"),
                    "note": "Ranked %s of %d %s units in %s; median %s%s" % (
                        rank_phrase(rank, total), total, bhk_num, society, txt(med), " per sq ft" if side == "sale" else " a month"),
                })

        # 2. size
        if area:
            place, areas = None, []
            if society:
                found = [a for p in self.peers_of(society_units, unit, bhk, side) if (a := area_of(p)) is not None]
                if len(found) >= MIN_SOCIETY_PEERS:
                    place, areas = society, found
            if not place and sector:
                found = [a for p in self.peers_of(sector_units, unit, bhk, side) if (a := area_of(p)) is not None]
                if len(found) >= MIN_SECTOR_PEERS:
                    place, areas = sector, found
            med = median(areas) if place else None
            if place and med is not None:
                pct = pct_diff(area, med)
                if pct == 0:
                    sentence = "At %s this unit is the same size as the median %s %s listed in %s." % (sqft(area), bhk_word, noun_singular, place)
                else:
                    sentence = "At %s this unit is %d%% %s than the median %s %s listed in %s." % (
                        sqft(area), abs(pct), "larger" if pct > 0 else "smaller", bhk_word, noun_singular, place)
                add(sentence, {
                    "label": "Size against median",
                    "value": "Same size" if pct == 0 else "%d%% %s" % (abs(pct), "larger" if pct > 0 else "smaller"),
                    "note": "Median %s, %s in %s" % (sqft(med), bhk_num, place),
                })

        # 3. floor band
        own_psf = psf_of(unit, side)
        own_floor = self.facts_of(unit).get("floor")
        if society and own_floor and own_psf is not None:
            pool: dict[int, dict] = {id(unit): {"floor": own_floor["number"], "psf": own_psf, "self": True}}
            seen = {self.fact_key(unit, side)}
            uid = unit.get("id")
            for p in (society_units.units if society_units else []):
                if p is unit or (uid and p.get("id") == uid):
                    continue
                f = self.facts_of(p).get("floor")
                psf = psf_of(p, side)
                if not f or psf is None:
                    continue
                key = self.fact_key(p, side)
                if key in seen:
                    continue
                seen.add(key)
                pool[id(p)] = {"floor": f["number"], "psf": psf, "self": False}
            n = len(pool)
            if n - 1 >= MIN_FLOOR_PEERS:
                srt = sorted(pool.values(), key=lambda v: (v["floor"], v["psf"]))
                cut1, cut2 = n // 3, (2 * n) // 3
                band_of = lambda i: 0 if i < cut1 else (1 if i < cut2 else 2)  # noqa: E731
                own_index = next(i for i, v in enumerate(srt) if v["self"])
                band = band_of(own_index)
                in_band = [v for i, v in enumerate(srt) if band_of(i) == band]
                others = [v for i, v in enumerate(srt) if band_of(i) != band]
                thirds_ok = cut1 >= MIN_FLOOR_BAND and cut2 - cut1 >= MIN_FLOOR_BAND and n - cut2 >= MIN_FLOOR_BAND
                band_med = median([v["psf"] for v in in_band]) if thirds_ok else None
                other_med = median([v["psf"] for v in others]) if thirds_ok else None
                if band_med is not None and other_med is not None:
                    band_word = "lower" if band == 0 else ("middle" if band == 1 else "upper")
                    lo = min(v["floor"] for v in in_band)
                    hi = max(v["floor"] for v in in_band)
                    pct = pct_diff(band_med, other_med)
                    gap = "level with" if pct == 0 else "%d%% %s" % (abs(pct), "below" if pct < 0 else "above")
                    per = "per sq ft a month" if side == "rent" else "per sq ft"
                    what = "the median rent works out to" if side == "rent" else "the median asking price is"
                    sentence = "This unit is on the %s floors of %s (floors %s to %s), where %s %s %s, %s the median of %s %s on the other floors." % (
                        band_word, society, js_string(lo), js_string(hi), what, txt(band_med), per, gap, txt(other_med), per)
                    add(sentence, {
                        "label": "Floor band",
                        "value": ("%s floors level with others" % capitalise(band_word)) if pct == 0
                        else "%s floors, %d%% %s" % (capitalise(band_word), abs(pct), "below" if pct < 0 else "above"),
                        "note": "Floors %s to %s; %d units with a stated floor in this band" % (js_string(lo), js_string(hi), len(in_band)),
                    })

        # 4. sector
        sp = sector_price
        if sector and sp and sp["bedroomMatched"] and sp["sampleSize"] >= MIN_SECTOR_PEERS and is_finite_num(sp["medianInr"]):
            med_text = ("%s a month" % txt(sp["medianInr"])) if side == "rent" else lakh(sp["medianInr"])
            d = sp["deltaPct"]
            gap = "level with it" if d == 0 else "%s%% %s it" % (js_string(abs(d)), "below" if d < 0 else "above")
            sentence = "Across %s %s listings in %s, the median %s is %s, and this unit is %s." % (
                js_string(sp["sampleSize"]), bhk_word, sector, "asking rent" if side == "rent" else "asking price", med_text, gap)
            add(sentence, {
                "label": "Against sector median",
                "value": "Level with median" if d == 0 else "%s%% %s" % (js_string(abs(d)), "below" if d < 0 else "above"),
                "note": "Median %s, %s %s listings in %s" % (med_text, js_string(sp["sampleSize"]), bhk_num, sector),
            })

        # 5. the other side
        if price:
            other_kind = "rent" if side == "sale" else "sale"

            def need(units: Rows | None, mn: int):
                vals = [v for p in self.peers_of(units, unit, bhk, other_kind) if (v := price_of(p, other_kind)) is not None]
                return vals if len(vals) >= mn else None

            place, values = None, None
            if society:
                values = need(other_society, MIN_SOCIETY_PEERS)
                if values:
                    place = society
            if not values and sector:
                values = need(other_sector, MIN_SECTOR_PEERS)
                if values:
                    place = sector
            med = median(values) if values and place else None
            if values and place and med is not None:
                if side == "sale":
                    y = js_round(((med * 12) / price) * 1000) / 10
                    ys = js_string(y)
                    sentence = "%s %s in %s rent for a median %s a month, a gross yield of about %s%% a year on this asking price, before maintenance, tax and empty months." % (
                        capitalise(bhk_word), noun_plural, place, txt(med), ys)
                    add(sentence, {
                        "label": "Gross yield",
                        "value": "About %s%% a year" % ys,
                        "note": "Median rent %s a month from %d %s rentals; before maintenance, tax and empty months" % (txt(med), len(values), bhk_num),
                    })
                else:
                    yearly = price * 12
                    y = js_round((yearly / med) * 1000) / 10
                    ys = js_string(y)
                    sentence = "The median asking price for %s %s for sale in %s is %s, and the yearly rent here, %s, is %s%% of it, before maintenance, tax and empty months." % (
                        bhk_word, noun_plural, place, lakh(med), txt(yearly), ys)
                    add(sentence, {
                        "label": "Yearly rent against price",
                        "value": "%s%% of the median price" % ys,
                        "note": "Median asking price %s from %d %s units for sale" % (lakh(med), len(values), bhk_num),
                    })
        return {"sentences": sentences, "facts": facts, "comparisons": state["n"]}


def build_segment_comparisons(
    rows: Sequence[dict],
    other_rows: Sequence[dict],
    category: str,
    *,
    facts_of: Callable[[dict], dict],
    floor_label: Callable[[dict], str],
    society_of: Callable[[dict], str | None],
    price_contexts: Sequence[Mapping | None],
) -> list[dict | None]:
    """One comparison per row (None for Pg/Commercial). `rows`/`other_rows`: sanitised, hidden-dropped,
    segment order, of this category and of the opposite side (Sale <-> Rent); `price_contexts[i]` is
    sectorPriceContext for rows[i] (pricectx.price_contexts)."""
    if category not in ("Sale", "Rent"):
        return [None] * len(rows)
    side = "rent" if category == "Rent" else "sale"
    cmp = Comparer(facts_of, floor_label)

    def groups(lst: Sequence[dict]):
        soc: dict[str, list[dict]] = {}
        sec: dict[str, list[dict]] = {}
        keys: dict[int, tuple[str, str | None]] = {}
        for p in lst:
            s = text_key(society_of(p)) or ""
            t = listing_sector_token(p)
            keys[id(p)] = (s, t)
            if s:
                soc.setdefault(s, []).append(p)
            if t:
                sec.setdefault(t, []).append(p)
        return ({k: Rows(v, facts_of, floor_label) for k, v in soc.items()}, {k: Rows(v, facts_of, floor_label) for k, v in sec.items()}, keys)

    soc_g, sec_g, keys = groups(rows)
    osoc_g, osec_g, _ = groups(other_rows)
    out: list[dict | None] = []
    for i, p in enumerate(rows):
        s, t = keys[id(p)]
        ctx = price_contexts[i]
        out.append(
            cmp.build(
                p,
                soc_g.get(s) if s else None,
                sec_g.get(t) if t else None,
                osoc_g.get(s) if s else None,
                osec_g.get(t) if t else None,
                side=side,
                society_name=society_of(p) if s else None,
                sector_label=("Sector " + t.upper()) if t else None,
                sector_price=ctx,
            )
        )
    return out
