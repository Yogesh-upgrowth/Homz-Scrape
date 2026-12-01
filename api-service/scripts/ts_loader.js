// Generic read-only loader for the site's real TypeScript (used by the parity oracles).
//   const { loadSite } = require("./ts_loader"); const site = loadSite(siteDir);
//   const { indexPlanFor } = site.require("@/lib/listings/segmentIndexPlan");
// Transpiles any .ts/.tsx file under the site dir on demand with the site's own `typescript` package
// (no type checking), resolves "@/x" to <site>/x, and stubs modules that need Next/React/CSS/images.
// Nothing under the site directory is written.
const fs = require("fs");
const path = require("path");
const Module = require("module");

function loadSite(siteDir, extraStubs = {}, transform = null) {
  const ts = require(path.join(siteDir, "node_modules", "typescript"));
  const cache = new Map();
  const STUB_PREFIXES = ["next/", "server-only", "react", "lucide-react", "framer-motion"];
  const isAsset = (id) => /\.(svg|png|jpe?g|webp|css|json)$/i.test(id) && !id.endsWith(".json");

  function resolveFile(id, fromFile) {
    let base;
    if (id.startsWith("@/")) base = path.join(siteDir, id.slice(2));
    else if (id.startsWith(".")) base = path.resolve(path.dirname(fromFile), id);
    else return null;
    for (const ext of ["", ".ts", ".tsx", ".js", ".mjs", ".json"]) {
      if (fs.existsSync(base + ext) && fs.statSync(base + ext).isFile()) return base + ext;
    }
    for (const ext of [".ts", ".tsx", ".js"]) {
      const p = path.join(base, "index" + ext);
      if (fs.existsSync(p)) return p;
    }
    throw new Error(`cannot resolve ${id} from ${fromFile}`);
  }

  function requireFrom(fromFile) {
    return (id) => {
      if (id in extraStubs) return extraStubs[id];
      if (isAsset(id)) return { default: { src: "/stub", width: 1, height: 1 } };
      const file = resolveFile(id, fromFile);
      if (!file) {
        if (STUB_PREFIXES.some((p) => id === p || id.startsWith(p))) return new Proxy({}, { get: () => () => null });
        return require(id);
      }
      if (file in extraStubs) return extraStubs[file];
      if (cache.has(file)) return cache.get(file).exports;
      if (file.endsWith(".json")) return JSON.parse(fs.readFileSync(file, "utf8"));
      let src = fs.readFileSync(file, "utf8");
      if (transform) src = transform(file, src);
      const out = file.endsWith(".js") || file.endsWith(".mjs")
        ? src
        : ts.transpileModule(src, {
            fileName: file,
            compilerOptions: {
              module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, esModuleInterop: true,
              jsx: ts.JsxEmit.ReactJSX,
            },
          }).outputText;
      const m = new Module(file);
      m.filename = file; m.paths = [path.join(siteDir, "node_modules")];
      cache.set(file, m);
      m.require = requireFrom(file);
      m._compile(out, file);
      return m.exports;
    };
  }
  const entry = path.join(siteDir, "__oracle__.js");
  return { require: requireFrom(entry) };
}
module.exports = { loadSite };
