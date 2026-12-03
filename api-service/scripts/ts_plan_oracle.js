// Runs the site's REAL per-listing whole-segment code (read-only) over a feed segment file and dumps what the
// Python port must reproduce exactly.
//
//   node ts_plan_oracle.js <feed.json> <site dir> <Sale|Rent|Pg|Commercial> <now ISO> [limit]  > out.json
//
// Pinned `now`: `new Date()` (freshness in indexPlan, the publish gate's year) is replaced by a fixed instant and
// TZ is UTC, so Python and TS see the same clock. `limit` keeps only the first N feed rows (boundary tests).
process.env.TZ = "UTC";
const fs = require("fs");
const path = require("path");
const [feedPath, siteDir, category, nowIso, limitArg] = process.argv.slice(2);
const STRIDE = parseInt(process.env.ORACLE_HEAVY_STRIDE || "1", 10); // price_ctx/similar are O(N) per listing in the TS: sample every STRIDE-th
if (!feedPath || !siteDir || !category || !nowIso) {
  console.error("usage: node ts_plan_oracle.js <feed.json> <site dir> <category> <now ISO> [limit]");
  process.exit(2);
}
const RealDate = Date;
const PINNED = RealDate.parse(nowIso);
class PinnedDate extends RealDate {
  constructor(...a) { if (a.length === 0) super(PINNED); else super(...a); }
  static now() { return PINNED; }
}
global.Date = PinnedDate;

const { loadSite } = require("./ts_loader");
// similarListings (get-listing-record.ts) and sectorPriceContext (listingContext.ts) are not all exported; expose the
// real functions by appending an export line to their source (nothing is re-implemented).
const transform = (file, src) => {
  const f = file.replace(/\\/g, "/");
  if (f.endsWith("lib/intelligence/get-listing-record.ts")) {
    // Early-return the candidate ids where the real function has built `out` (the filter loop above is
    // untouched); the sort and slice are the real function's own two lines.
    const marker = "const seenSlugs = new Set<string>();";
    if (!src.includes(marker)) throw new Error("similarListings marker not found");
    return (
      src.replace(marker, "return out.sort((a, b) => a.gap - b.gap).slice(0, 12).map((x) => x.p.id) as any;\n  " + marker) +
      "\nexport { similarListings };\n"
    );
  }
  return src;
};
const site = loadSite(siteDir, {}, transform);
// Speed only: sectorPriceContext / similarListings call these pure per-row functions O(N) times per subject, so
// memoise them per row object (same inputs, same outputs; the functions themselves are the site's).
const memo = (mod, name) => {
  const fn = mod[name], cache = new WeakMap();
  mod[name] = (p) => { let v = cache.get(p); if (v === undefined) { v = fn(p); cache.set(p, v === undefined ? null : v); } return v === null ? (fn(p) ?? null) : v; };
};
const locMod = site.require("@/lib/listings/listingLocation");
const dqMod = site.require("@/lib/intelligence/dataQuality");
const memo2 = (mod, name) => {
  const fn = mod[name], cache = new WeakMap();
  mod[name] = (p) => { if (cache.has(p)) return cache.get(p); const v = fn(p); cache.set(p, v); return v; };
};
memo2(locMod, "listingSectorToken");
memo2(dqMod, "isProjectRecord");
const { sanitizeSegment, isProjectRecord } = site.require("@/lib/intelligence/dataQuality");
const { indexPlanFor } = site.require("@/lib/listings/segmentIndexPlan");
const { reviewListing } = site.require("@/lib/intelligence/publishGate");
const { slugForProperty, extractProjectName } = site.require("@/lib/intelligence/property-view");
const { slugify } = site.require("@/components/utils/slugify");
const { listingSectorToken } = site.require("@/lib/listings/listingLocation");
const { sectorPriceContext } = site.require("@/lib/intelligence/listingContext");
const { similarListings } = site.require("@/lib/intelligence/get-listing-record");
const { sortByImageFirst, sortByReraFirst, sortDemotedLast } = site.require("@/lib/listings/filters");
const { HIDDEN_LISTING_IDS } = site.require("@/lib/listings/segmentCache");

let raw = JSON.parse(fs.readFileSync(feedPath, "utf8")).results;
if (limitArg) raw = raw.slice(0, parseInt(limitArg, 10));

// ---- the unit page / hub read boundary: getSegment() = sanitize + drop hidden
const segment = sanitizeSegment(raw).filter((p) => !HIDDEN_LISTING_IDS.has(p.id ?? ""));
const plan = indexPlanFor(segment, category);
const sorted = sortDemotedLast(sortByReraFirst(sortByImageFirst(segment)));
const spos = new Map();
sorted.forEach((p, i) => spos.set(p, i));

// ---- the sitemap read boundary (app/sitemap.ts fetchPropertyEntries): title filter, hidden NOT dropped
const smRaw = raw.filter((p) => !!p?.title);
const corrected = sanitizeSegment(smRaw);
const smPlan = indexPlanFor(smRaw, category);
const inSitemap = new Map();
for (const p of corrected) {
  if (!reviewListing(p).indexable) continue;
  const member = !isProjectRecord(p) && Boolean(p.id && smPlan.get(p.id)?.indexable);
  inSitemap.set(p.id, member);
}

const out = {};
segment.forEach((p, i) => {
  if (!p.id) return;
  const d = plan.get(p.id);
  const token = listingSectorToken(p);
  const site = {
    pos: i,
    spos: spos.get(p),
    slug: slugForProperty(p),
    tail: (p.id || "").split(":").pop()?.slice(-8) || "",
    sector: token,
    society: (() => {
      const v = extractProjectName(p);
      const t = (v ?? "").trim().toLowerCase().replace(/\s+/g, " ");
      return t || null;
    })(),
    indexable: d.indexable,
    reasons: d.reasons,
    canonical_slug: d.canonicalSlug,
    project_record: isProjectRecord(p),
    in_sitemap: inSitemap.get(p.id) === true,
  };
  { const nm = extractProjectName(p); const ss = nm ? slugify(nm) : ""; if (ss.length >= 4) site.society_slug = ss; }
  if (i % STRIDE === 0) {
    site.price_ctx = sectorPriceContext(p, segment);
    site.similar = similarListings(p, token, segment, category, "gurgaon");
  }
  if (d.postingIds && d.postingIds.length) site.posting_ids = d.postingIds;
  out[p.id] = site;
});
// hidden rows that the sitemap still lists
const hidden = {};
for (const p of corrected) {
  if (HIDDEN_LISTING_IDS.has(p.id ?? "")) hidden[p.id] = { slug: slugForProperty(p), in_sitemap: inSitemap.get(p.id) === true };
}
process.stdout.write(JSON.stringify({ rows: out, hidden, order: segment.map((p) => p.id), count: segment.length }));
