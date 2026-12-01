// The unit page's comparison block for every listing of a category, from the site's REAL code:
// buildUnitComparison, sectorPriceContext, extractProjectName, listingSectorToken, formatInr/formatInrExact.
// Only the glue of get-listing-record.ts unitComparisonFor() is transcribed (the segment.filter calls are
// replaced by equivalent group lookups, because 25k filters over 25k rows would take hours).
//
//   node ts_comparison_oracle.js <feed dir> <Sale|Rent> <site dir> <out dir>
const fs = require("fs");
const path = require("path");
const { loadSite } = require("./ts_loader");

const [feedDir, category, siteDir, outDir] = process.argv.slice(2);
if (!outDir) { console.error("usage: node ts_comparison_oracle.js <feed dir> <Sale|Rent> <site dir> <out dir>"); process.exit(2); }
const site = loadSite(siteDir);
const dq = site.require("@/lib/intelligence/dataQuality");
const pv = site.require("@/lib/intelligence/property-view");
const sc = site.require("@/lib/listings/segmentCache");
const loc = site.require("@/lib/listings/listingLocation");
const uc = site.require("@/lib/listings/unitComparison");
const lc = site.require("@/lib/intelligence/listingContext");
const norm = site.require("@/lib/intelligence/normalize");

const FILE = { Sale: "ggnSaleProperties", Rent: "ggnRentProperties" };
const load = (cat) => dq.sanitizeSegment(JSON.parse(fs.readFileSync(path.join(feedDir, FILE[cat] + ".json"), "utf8")).results)
  .filter((p) => !sc.HIDDEN_LISTING_IDS.has(p.id ?? ""));
const other = category === "Rent" ? "Sale" : "Rent";
const segment = load(category);
const otherSeg = load(other);

const societyKey = (v) => (v ?? "").trim().toLowerCase().replace(/\s+/g, " ");
function group(list) {
  const soc = new Map(), sec = new Map();
  for (const p of list) {
    const s = societyKey(pv.extractProjectName(p));
    if (s) { if (!soc.has(s)) soc.set(s, []); soc.get(s).push(p); }
    const t = loc.listingSectorToken(p);
    if (t) { if (!sec.has(t)) sec.set(t, []); sec.get(t).push(p); }
  }
  return { soc, sec };
}
const g = group(segment), og = group(otherSeg);
const side = category === "Rent" ? "rent" : "sale";
const out = {};
for (const match of segment) {
  const society = societyKey(pv.extractProjectName(match));
  const token = loc.listingSectorToken(match);
  const sectorRows = token ? g.sec.get(token) : [];
  // sectorPriceContext filters by token itself, so the sector slice gives the whole-segment answer
  const price = lc.sectorPriceContext(match, sectorRows ?? []);
  const sectorLabel = token ? `Sector ${token.toUpperCase()}` : null;
  const res = uc.buildUnitComparison(
    match,
    society ? g.soc.get(society) ?? [] : [],
    token ? g.sec.get(token) ?? [] : [],
    { society: society ? og.soc.get(society) ?? [] : [], sector: token ? og.sec.get(token) ?? [] : [] },
    {
      side,
      societyName: society ? pv.extractProjectName(match) : null,
      sectorLabel,
      sectorPrice: price ? { medianInr: price.medianInr, deltaPct: price.deltaPct, sampleSize: price.sampleSize, bedroomMatched: price.bedroomMatched } : null,
      money: norm.formatInr,
      exact: norm.formatInrExact,
    }
  );
  out[match.id] = res;
}
fs.mkdirSync(outDir, { recursive: true });
fs.writeFileSync(path.join(outDir, `${category}.comparison.json`), JSON.stringify(out));
const nonEmpty = Object.values(out).filter((c) => c.comparisons > 0).length;
console.log(category, "listings", segment.length, "with >=1 comparison", nonEmpty);
