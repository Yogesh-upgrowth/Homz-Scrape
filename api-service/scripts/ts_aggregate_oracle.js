// Runs the site's REAL code (read-only, via ts_loader.js) over a feed segment and writes
//   <out>/<segment>.rows.json      sanitized rows (before hidden-drop / title filter; feed order), with flags
//   <out>/<segment>.side.json      per-id values Python can take as injected dependencies
//   <out>/<segment>.expected.json  the aggregates, computed by the site's own functions
//
//   node ts_aggregate_oracle.js <feed.json> <Sale|Rent|Pg|Commercial> <site dir> <out dir>
const fs = require("fs");
const path = require("path");
const { loadSite } = require("./ts_loader");

const [feedPath, category, siteDir, outDir] = process.argv.slice(2);
if (!outDir) { console.error("usage: node ts_aggregate_oracle.js <feed.json> <category> <site dir> <out dir>"); process.exit(2); }
const site = loadSite(siteDir);
const dq = site.require("@/lib/intelligence/dataQuality");
const pv = site.require("@/lib/intelligence/property-view");
const gate = site.require("@/lib/intelligence/publishGate");
const sc = site.require("@/lib/listings/segmentCache");
const filters = site.require("@/lib/listings/filters");
const facets = site.require("@/lib/listings/facets");
const plan = site.require("@/lib/listings/segmentIndexPlan");
const uf = site.require("@/lib/listings/unitFacts");
const hubReport = site.require("@/lib/listings/hubReport");
const sm = site.require("@/lib/seo/sitemapSegments");
const loc = site.require("@/lib/listings/listingLocation");
const cityMarket = site.require("@/lib/listings/cityMarket");

const segment = path.basename(feedPath, ".json");
const raw = JSON.parse(fs.readFileSync(feedPath, "utf8")).results;

// ---- what getSegment() hands to pages ----
const S = dq.sanitizeSegment(raw);
const hidden = (p) => sc.HIDDEN_LISTING_IDS.has(p.id ?? "");
const pageRows = S.filter((p) => !hidden(p));
const sorted = filters.sortDemotedLast(filters.sortByReraFirst(filters.sortByImageFirst(pageRows)));

// ---- what app/sitemap.ts fetchPropertyEntries() builds (transcribed from it) ----
const titled = raw.filter((p) => !!p?.title);
const corrected = dq.sanitizeSegment(titled);
const sitemapPlan = plan.indexPlanFor(titled, category);
const properties = corrected.filter((p) => gate.reviewListing(p).indexable);
const allRows = corrected.filter((p) => !hidden(p));
const unitKey = (p) => (p.id ? sitemapPlan.get(p.id)?.canonicalSlug : null) ?? pv.slugForProperty(p);
const pagePlan = plan.indexPlanFor(pageRows, category);

const toDate = (v) => { if (!v) return undefined; const d = new Date(v); return Number.isNaN(d.getTime()) ? undefined : d; };
const maxDate = (vals) => { const ds = vals.map(toDate).filter((d) => d !== undefined); return ds.length ? new Date(Math.max(...ds.map((d) => d.getTime()))) : undefined; };
const iso = (d) => (d ? d.toISOString() : null);

const staticFacets = Object.values(facets.staticFacetsFor(category));
const hasHubRoutes = category === "Sale" || category === "Rent";
const hubsLoc = hasHubRoutes ? facets.buildLocationHubs(properties, category) : [];
const hubsBhk = hasHubRoutes ? facets.buildSectorBhkHubs(properties, category) : [];
const hubsFloor = hasHubRoutes ? facets.buildLocalityFloorHubs(properties, category) : [];
const locationHubs = [...hubsLoc, ...hubsBhk, ...hubsFloor].map((h) => h.facet);
const sitemapFacets = [];
for (const facet of [...staticFacets, ...locationHubs]) {
  const filtered = filters.filterProperties(properties, facet.filters, category);
  if (filtered.length === 0) continue;
  const seen = new Set();
  const pageable = filters.filterProperties(allRows, facet.filters, category).filter((p) => {
    const k = unitKey(p); if (seen.has(k)) return false; seen.add(k); return true;
  });
  const pages = Math.min(sm.SITEMAP_MAX_PAGE, Math.max(1, Math.ceil(pageable.length / facets.LISTING_PAGE_SIZE)));
  sitemapFacets.push({ slug: facet.slug, location: Boolean(facet.location), pages, lastmod: iso(maxDate(pageable.map((p) => p.updatedAt))) });
}
// vsCity of buildHubReport, extracted by calling the REAL function (cut listings = the city's own cut)
const norm = site.require("@/lib/intelligence/normalize");
const cityCuts = {};
if (category === "Sale" || category === "Rent") {
  const cuts = [1, 2, 3, 4].map((n) => ({ key: `bhk:${n}`, cut: { bhk: n, propertyType: null } }))
    .concat([{ key: "type:builder_floor", cut: { bhk: null, propertyType: "builder_floor" } }]);
  for (const { key, cut } of cuts) {
    const inCut = sorted.filter((p) => hubReport.inCut(p, cut));
    const rep = hubReport.buildHubReport({
      listings: inCut, category, place: "Gurgaon", cut, sectorListings: sorted, cityListings: sorted,
      otherSideListings: [], societyOf: pv.extractProjectName, formatInr: norm.formatInr,
    });
    cityCuts[key] = rep && rep.vsCity ? { cityValue: rep.vsCity.cityValue, cityCount: rep.vsCity.cityCount } : null;
  }
}
const cnt =(fn, rows) => { const m = {}; for (const p of rows) { const k = fn(p); if (k) m[k] = (m[k] || 0) + 1; } return Object.fromEntries(Object.entries(m)); };

const expected = {
  facets: filters.computeFacets(sorted),
  meta: { total: sorted.length, newest_updated_at: iso(maxDate(sorted.map((p) => p.updatedAt))) },
  sector_counts: cnt(loc.listingSectorToken, pageRows),
  corridor_counts: cnt(loc.listingCorridorSlug, pageRows),
  locality_counts: cnt(loc.listingLocalitySlug, pageRows),
  city_cuts: hasHubRoutes ? cityCuts : null,
  city_market: hasHubRoutes ? cityMarket.buildCityMarket(sorted, category) : null,
  location_hubs: hasHubRoutes ? facets.buildLocationHubs(pageRows, category).map((h) => ({ slug: h.facet.slug, count: h.count })) : [],
  sitemap: {
    index_lastmod: iso(maxDate(properties.map((p) => p.updatedAt))),
    facets: sitemapFacets,
    hubs: {
      location: hubsLoc.map((h) => ({ slug: h.facet.slug, count: h.count })),
      sector_bhk: hubsBhk.map((h) => ({ slug: h.facet.slug, count: h.count })),
      locality_floor: hubsFloor.map((h) => ({ slug: h.facet.slug, count: h.count })),
    },
    reviewable: properties.length,
  },
};

// ---- injected dependencies for the Python side (so this gate does not depend on the other port) ----
const side = {};
for (const p of S) {
  if (!p.id) continue;
  const f = uf.unitFacts(p);
  side[p.id] = {
    slug: pv.slugForProperty(p),
    review: gate.reviewListing(p).indexable,
    projectRecord: dq.isProjectRecord(p),
    furnishing: f.furnishing ?? null,
    floor: f.floor ?? null,
    society: pv.extractProjectName(p) ?? null,
    pageCanonical: pagePlan.get(p.id)?.canonicalSlug ?? null,
    pageIndexable: pagePlan.get(p.id)?.indexable ?? null,
    sitemapCanonical: sitemapPlan.get(p.id)?.canonicalSlug ?? null,
  };
}
fs.mkdirSync(outDir, { recursive: true });
fs.writeFileSync(path.join(outDir, `${segment}.rows.json`), JSON.stringify({ rows: S, hidden: S.map(hidden), titled: S.map((p, i) => !!raw[i]?.title) }));
fs.writeFileSync(path.join(outDir, `${segment}.side.json`), JSON.stringify(side));
fs.writeFileSync(path.join(outDir, `${segment}.expected.json`), JSON.stringify(expected));
console.log(segment, "rows", S.length, "sorted", sorted.length, "sitemap facets", sitemapFacets.length);
