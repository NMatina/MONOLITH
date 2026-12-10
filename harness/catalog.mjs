// MONOLITH extension catalog builder.
// Merges the public DeepSeek Harness plugin directories, then reads each plugin's own npm
// manifest and checks it against the DSH that is actually installed here.
//
//   node catalog.mjs --dsh <dsh package dir> --out <catalog.json> --cache <npm-cache.json> [--limit N]
//
// Sources (all public, open data):
//   dshworks/awesome-dsh-plugins  data/plugins.json   spam-filtered registry, stars, tags, last push
//   whyihaveyou/dsh-suite         data/plugins.json   daily compatibility test, risk scan, English text
//   LivXue/dsh-plugin-shop        registry/*.yml      categories, deny list
import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";

const args = Object.fromEntries(process.argv.slice(2).reduce((a, v, i, all) =>
  v.startsWith("--") ? [...a, [v.slice(2), all[i + 1] && !all[i + 1].startsWith("--") ? all[i + 1] : "1"]] : a, []));
const DSH_DIR = args.dsh;
const OUT = args.out;
const CACHE = args.cache;
const LIMIT = Number(args.limit || 0);
const RAW = "https://raw.githubusercontent.com";
const SOURCES = {
  works: `${RAW}/dshworks/awesome-dsh-plugins/main/data/plugins.json`,
  suite: `${RAW}/whyihaveyou/dsh-suite/main/data/plugins.json`,
  shopCats: `${RAW}/LivXue/dsh-plugin-shop/main/registry/categories.yml`,
  shopDeny: `${RAW}/LivXue/dsh-plugin-shop/main/registry/denied.yml`,
};

// semver comes with npm, which comes with the Node.js MONOLITH installs
const nodeRoot = path.dirname(path.dirname(process.execPath));
const semver = createRequire(import.meta.url)(path.join(nodeRoot, "lib/node_modules/npm/node_modules/semver"));

function log(...m) { process.stderr.write(m.join(" ") + "\n"); }

async function get(url, type = "json", tries = 3) {
  for (let i = 0; i < tries; i++) {
    try {
      const r = await fetch(url, { headers: { "user-agent": "monolith-catalog" }, signal: AbortSignal.timeout(60000) });
      if (r.status === 404) return null;
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      return type === "json" ? await r.json() : await r.text();
    } catch (e) {
      if (i === tries - 1) { log(`  could not read ${url}: ${e.message}`); return null; }
      await new Promise(s => setTimeout(s, 1500 * (i + 1)));
    }
  }
}

// What is installed: the DSH version, and every @deepseek-ai package version (plugins declare peers on them).
function installedVersions() {
  const pkg = JSON.parse(fs.readFileSync(path.join(DSH_DIR, "package.json"), "utf8"));
  const v = { "@deepseek-ai/dsh": pkg.version };
  const scope = path.join(DSH_DIR, "node_modules", "@deepseek-ai");
  for (const d of fs.existsSync(scope) ? fs.readdirSync(scope) : []) {
    try { v[`@deepseek-ai/${d}`] = JSON.parse(fs.readFileSync(path.join(scope, d, "package.json"), "utf8")).version; } catch {}
  }
  return v;
}

// tiny reader for the two-line YAML lists the plugin shop publishes
function yamlPairs(text, key) {
  const out = {};
  if (!text) return out;
  let name = null;
  for (const line of text.split("\n")) {
    let m = line.match(/^- name:\s*"?([^"]+)"?\s*$/);
    if (m) { name = m[1]; continue; }
    m = line.match(new RegExp(`^\\s+${key}:\\s*"?([^"]*)"?\\s*$`));
    if (m && name) out[name] = m[1];
  }
  return out;
}

function sat(version, range) {
  try { return semver.satisfies(version, range, { includePrerelease: true }); } catch { return null; }
}

// Decide compatibility from the plugin's own manifest.
//   yes: it declares the DSH range or @deepseek-ai peers, and every declared range fits what is installed
//   no: a declared range does not fit (DSH would refuse to install it)
//   untested: it declares nothing to check against
function judge(man, inst) {
  if (!man) return { compat: "unknown", why: "not on npm" };
  if (man.deprecated) return { compat: "no", why: "deprecated: " + String(man.deprecated).slice(0, 120) };
  if (!man.dsh || !man.dsh.bundle) return { compat: "no", why: "not a DSH plugin bundle" };
  const checks = [];
  const dshRange = man.engines && man.engines.dsh;
  if (dshRange) checks.push(["DSH", dshRange, inst["@deepseek-ai/dsh"]]);
  for (const [p, r] of Object.entries(man.peerDependencies || {})) {
    if (p.startsWith("@deepseek-ai/") && inst[p] && !(man.peerDependenciesMeta?.[p]?.optional)) checks.push([p.slice(13), r, inst[p]]);
  }
  if (!checks.length) return { compat: "untested", why: "declares no DSH version range" };
  const bad = checks.filter(([, r, v]) => sat(v, r) === false);
  if (bad.length) return { compat: "no", why: bad.map(([n, r, v]) => `${n} needs ${r}, you have ${v}`).join("; ") };
  return { compat: "yes", why: checks.map(([n, r]) => `${n} ${r}`).join("; ") };
}

function slim(man) {
  if (!man) return null;
  const s = man.scripts || {};
  return {
    version: man.version, dsh: man.dsh ? { bundle: !!man.dsh.bundle } : null, engines: man.engines || null,
    peerDependencies: man.peerDependencies || null, peerDependenciesMeta: man.peerDependenciesMeta || null,
    deprecated: man.deprecated || null, license: man.license || null, description: man.description || "",
    installScript: !!(s.preinstall || s.install || s.postinstall), homepage: man.homepage || null,
    deps: Object.keys(man.dependencies || {}).length,
  };
}

async function pool(items, n, fn) {
  let i = 0, done = 0;
  await Promise.all(Array.from({ length: n }, async () => {
    while (i < items.length) {
      const it = items[i++];
      await fn(it);
      if (++done % 500 === 0) log(`  checked ${done} of ${items.length}`);
    }
  }));
}

async function main() {
  const inst = installedVersions();
  const dshV = inst["@deepseek-ai/dsh"];
  log(`MONOLITH catalog: checking plugins against DSH ${dshV}`);
  const [works, suite, cats, deny] = await Promise.all([get(SOURCES.works), get(SOURCES.suite),
    get(SOURCES.shopCats, "text"), get(SOURCES.shopDeny, "text")]);
  if (!works && !suite) throw new Error("none of the plugin directories could be read (no internet?)");
  const category = yamlPairs(cats, "category");
  const denied = yamlPairs(deny, "reason");

  const byName = new Map();
  for (const p of (works && works.plugins) || []) {
    if (!p.npm || !["plugin", "bundle"].includes(p.category) || p.status === "broken") continue;
    byName.set(p.npm, {
      name: p.npm, title: p.name || p.npm, repo: p.repo || "", desc: p.description || "", tags: p.tags || [],
      stars: p.stars || 0, pushed: p.pushedAt || "", official: !!p.official, sources: ["dshworks"],
    });
  }
  for (const p of (suite && suite.plugins) || []) {
    const name = p.npm;
    const hit = name ? byName.get(name) : [...byName.values()].find(x => x.repo && x.repo === p.repo);
    if (!hit && !name) continue;
    const e = hit || { name, title: p.name, repo: p.repo || "", desc: "", tags: p.tags || [], stars: p.stars || 0,
      pushed: p.last_push || "", official: false, sources: [] };
    e.sources.push("dsh-suite");
    if (p.description && p.description.en) e.desc_en = p.description.en;
    if (!e.desc && p.description) e.desc = p.description.zh || p.description.en || "";
    e.suite = { compat: p.compat?.status, on: p.compat?.dshVersion || "", featured: !!p.featured, risk: p.risk || {}, category: p.category };
    if (!hit) byName.set(name, e);
  }

  // npm manifests, cached for a week (a changed last-push date refreshes sooner)
  let cache = {};
  try { cache = JSON.parse(fs.readFileSync(CACHE, "utf8")); } catch {}
  const now = Date.now(), WEEK = 7 * 864e5;
  let todo = [...byName.values()].filter(e => {
    const c = cache[e.name];
    return !c || now - c.at > WEEK || (e.pushed && c.pushed !== e.pushed && now - c.at > 864e5);
  });
  if (LIMIT) todo = todo.slice(0, LIMIT);
  log(`  ${byName.size} plugins listed, reading ${todo.length} npm manifests (the rest are cached)`);
  await pool(todo, 16, async e => {
    const man = await get(`https://registry.npmjs.org/${e.name.replace("/", "%2F")}/latest`, "json", 2);
    cache[e.name] = { at: now, pushed: e.pushed, man: slim(man) };
  });
  fs.writeFileSync(CACHE + ".tmp", JSON.stringify(cache));
  fs.renameSync(CACHE + ".tmp", CACHE);

  const items = [];
  for (const e of byName.values()) {
    if (inst[e.name]) continue;  // part of DSH itself
    const man = cache[e.name] && cache[e.name].man;
    const j = judge(man, inst);
    if (j.compat === "untested" && e.suite?.compat === "ok" && e.suite.on === dshV) j.compat = "yes", j.why = "tested on your DSH by dsh-suite";
    // dsh-suite's daily test may have used an older release of the plugin, so a failure there is a warning, not a verdict
    if (e.suite?.compat === "broken" && e.suite.on === dshV && j.compat !== "no") j.compat = "warn", j.why = "dsh-suite reports it failing on your DSH (" + j.why + ")";
    const risk = [];
    if (man?.installScript || e.suite?.risk?.installScript) risk.push("runs code while installing");
    if (e.suite?.risk?.networkEgress) risk.push("talks to the internet");
    if (e.suite?.risk?.shellAccess) risk.push("runs shell commands");
    if (denied[e.name]) risk.push("BANNED: " + denied[e.name]);
    items.push({
      name: e.name, title: e.title, repo: e.repo, owner: (e.repo || "").split("/")[0], desc: e.desc_en || man?.description || e.desc,
      desc_other: e.desc_en && e.desc !== e.desc_en ? e.desc : "", tags: e.tags.slice(0, 6),
      cat: category[e.name] || e.suite?.category || e.tags[0] || "other", stars: e.stars, pushed: e.pushed,
      version: man?.version || "", license: man?.license || "", official: e.official, featured: !!e.suite?.featured,
      compat: j.compat, compat_why: j.why, risk, banned: !!denied[e.name], sources: e.sources,
    });
  }
  items.sort((a, b) => b.stars - a.stars);
  const out = { updated: new Date().toISOString(), dsh: dshV, count: items.length,
    counts: items.reduce((c, i) => (c[i.compat] = (c[i.compat] || 0) + 1, c), {}), items };
  fs.writeFileSync(OUT + ".tmp", JSON.stringify(out));
  fs.renameSync(OUT + ".tmp", OUT);
  log(`  done: ${items.length} plugins, ${out.counts.yes || 0} compatible with DSH ${dshV}`);
}

main().catch(e => { log("catalog failed: " + e.message); process.exit(1); });
