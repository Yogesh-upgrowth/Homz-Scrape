// Oracle for the sector_psf aggregate: the site's real buildProjectMarket applied to each sector's sale rows.
//   node ts_sector_psf_oracle.js <ggnSaleProperties.json> <site dir>  -> {token: {sampleSize, medianPsf}|null}
const fs = require("fs");
const { loadSite } = require("./ts_loader");
const [feed, siteDir] = process.argv.slice(2);
const site = loadSite(siteDir);
const { sanitizeSegment } = site.require("@/lib/intelligence/dataQuality");
const { HIDDEN_LISTING_IDS } = site.require("@/lib/listings/segmentCache");
const { listingSectorToken } = site.require("@/lib/listings/listingLocation");
const { buildProjectMarket } = site.require("@/lib/listings/projectMarket");
const rows = sanitizeSegment(JSON.parse(fs.readFileSync(feed, "utf8")).results).filter((p) => !HIDDEN_LISTING_IDS.has(p.id ?? ""));
const by = new Map();
for (const p of rows) { const t = listingSectorToken(p); if (t) (by.get(t) ?? by.set(t, []).get(t)).push(p); }
const out = {};
for (const [t, list] of by) {
  const m = buildProjectMarket({ sale: [], rent: [], sectorSale: list, hrefOf: () => "", indexableOf: () => false });
  out[t] = m.sector ? { sampleSize: m.sector.sampleSize, medianPsf: m.sector.medianPsf } : null;
}
process.stdout.write(JSON.stringify(out));
