// Runs the site's REAL filterProperties over a feed segment for a battery of filter sets and writes, per set, the ids
// it keeps (in the site's sorted order).
//
//   node ts_filter_oracle.js <feed.json> <Sale|Rent|Pg|Commercial> <site dir> <out.json>
const fs = require("fs");
const { loadSite } = require("./ts_loader");

const [feedPath, category, siteDir, outPath] = process.argv.slice(2);
if (!outPath) { console.error("usage: node ts_filter_oracle.js <feed.json> <category> <site dir> <out.json>"); process.exit(2); }
const site = loadSite(siteDir);
const dq = site.require("@/lib/intelligence/dataQuality");
const sc = site.require("@/lib/listings/segmentCache");
const filters = site.require("@/lib/listings/filters");

const raw = JSON.parse(fs.readFileSync(feedPath, "utf8")).results;
const S = dq.sanitizeSegment(raw).filter((p) => !sc.HIDDEN_LISTING_IDS.has(p.id ?? ""));
const sorted = filters.sortDemotedLast(filters.sortByReraFirst(filters.sortByImageFirst(S)));

const sets = [
  {},
  { bedrooms: "3" }, { bedrooms: "1" }, { bedrooms: "4+" }, { bedrooms: "2+" }, { bedrooms: "1rk" }, { bedrooms: "2.5" }, { bedrooms: "03" }, { bedrooms: "x4+" }, { bedrooms: "5" },
  { propertyType: "apartment" }, { propertyType: "builder_floor" }, { propertyType: "plot" }, { propertyType: "villa" }, { propertyType: "office" }, { propertyType: "nothing" },
  { budget: "under-50l" }, { budget: "50l-1cr" }, { budget: "1cr-2cr" }, { budget: "above-2cr" }, { budget: "under-1cr" }, { budget: "above-5cr" },
  { budget: "under-15k" }, { budget: "under-25k" }, { budget: "25k-50k" }, { budget: "50k-1l" }, { budget: "1l-3l" }, { budget: "above-3l" }, { budget: "bogus" },
  { possession: "ready-to-move" }, { possession: "under-construction" }, { possession: "new-launch" }, { possession: "bogus" },
  { saleType: "resale" }, { saleType: "new_launch" }, { saleType: "sale" },
  { golf: true }, { investmentGrade: true }, { golf: true, bedrooms: "3" },
  { q: "dlf" }, { q: "golf course" }, { q: "sector 65" }, { q: "DLF" }, { q: "gurgaon" }, { q: "zzzzqq" }, { q: "a" }, { q: "dl" }, { q: "m3m", propertyType: "apartment" },
  { bedrooms: "3", budget: "1cr-2cr" }, { bedrooms: "2", budget: "25k-50k" }, { propertyType: "apartment", bedrooms: "3", possession: "ready-to-move" },
  { propertyType: "builder_floor", budget: "50l-1cr", bedrooms: "3" }, { saleType: "resale", bedrooms: "2", budget: "under-1cr" },
  { sector: "65" }, { sector: "65", bedrooms: "3" }, { sector: "82a" }, { corridor: "golf-course-road" }, { corridor: "sohna-road", propertyType: "apartment" },
  { locality: "dlf-phase-2" }, { locality: "dlf-phase-1", bedrooms: "4+" },
  { furnishing: "Furnished" }, { furnishing: "Semi-furnished" }, { furnishing: "Unfurnished" }, { furnishing: "Furnished", budget: "25k-50k" },
];
const out = sets.map((f) => ({ filters: f, ids: filters.filterProperties(sorted, f, category).map((p) => p.id) }));
fs.writeFileSync(outPath, JSON.stringify({ category, total: sorted.length, sets: out }));
console.log(category, "sorted", sorted.length, "sets", sets.length);
