// Runs the site's REAL ordering code (read-only) over a feed file and prints the resulting id order.
//
//   node scripts/ts_rank_oracle.js <feed.json> <path-to-Homzrealtor-main> > order.json
//
// It transpiles, with the site's own `typescript` package, the verbatim source of
//   lib/listings/filters.ts   (sortByImageFirst / sortByReraFirst / sortDemotedLast, hasValidImage, ...)
// and splices in the verbatim validImages() block (IMG_RE .. validImages) cut from
//   lib/intelligence/view-model.ts
// so nothing is re-implemented. Nothing under the site directory is written.
const fs = require("fs");
const path = require("path");
const Module = require("module");

const [feedPath, siteDir] = process.argv.slice(2);
if (!feedPath || !siteDir) {
  console.error("usage: node ts_rank_oracle.js <feed.json> <site dir>");
  process.exit(2);
}
const ts = require(path.join(siteDir, "node_modules", "typescript"));

function transpile(src, name) {
  return ts.transpileModule(src, {
    fileName: name,
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020, esModuleInterop: true },
  }).outputText;
}

// --- verbatim validImages block from view-model.ts -------------------------
const vm = fs.readFileSync(path.join(siteDir, "lib/intelligence/view-model.ts"), "utf8");
const start = vm.indexOf("const IMG_RE");
const endMarker = vm.indexOf("export function normalizeAmenities");
if (start < 0 || endMarker < 0) throw new Error("could not locate validImages block in view-model.ts");
const block = vm.slice(start, endMarker);
const viewModelJs = transpile(block, "view-model-slice.ts");

function load(code, filename, requireImpl) {
  const m = new Module(filename);
  m.filename = filename;
  m.paths = [];
  m.require = requireImpl;
  m._compile(code, filename);
  return m.exports;
}

const viewModel = load(viewModelJs, "view-model-slice.js", require);
const filtersSrc = fs.readFileSync(path.join(siteDir, "lib/listings/filters.ts"), "utf8");
const filtersJs = transpile(filtersSrc, "filters.ts");
const stubs = {
  "@/lib/intelligence/view-model": viewModel,
  "./listingLocation": { listingSectorToken() {}, listingCorridorSlug() {}, listingLocalitySlug() {} },
};
const filters = load(filtersJs, "filters.js", (id) => {
  if (id in stubs) return stubs[id];
  return require(id);
});

const rows = JSON.parse(fs.readFileSync(feedPath, "utf8")).results;
const ordered = filters.sortDemotedLast(filters.sortByReraFirst(filters.sortByImageFirst(rows)));
process.stdout.write(JSON.stringify(ordered.map((r) => r.id)));
