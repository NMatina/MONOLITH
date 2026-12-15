// MONOLITH harness update planner: is there a newer DSH, or newer plugins, that fit together?
//
//   node updates.mjs --dsh <dsh package dir> --profile <DSH profile dir> --out <updates.json>
//
// Rules
//  - DSH follows its "latest" npm tag (no alphas). It only moves up when every installed plugin (DSH loads them
//    all, switched on or not, GitHub ones too) has a version that supports the new DSH. Otherwise the plan says
//    which plugins it is waiting for.
//  - A DSH version whose trial start failed (state/harness/failed-dsh.json, written by monolith-update) is never
//    tried again; the next newer release is.
//  - Each plugin moves to its newest release (up to its "latest" tag) that fits the DSH we will run.
//  - Plugins installed from GitHub follow their newest vX.Y.Z tag (they declare no ranges; the trial start checks them).
// It only reads (npm registry, GitHub tags) and writes the plan. monolith-update applies it.
import fs from "node:fs";
import path from "node:path";
import { createRequire } from "node:module";

const args = Object.fromEntries(process.argv.slice(2).reduce((a, v, i, all) =>
  v.startsWith("--") ? [...a, [v.slice(2), all[i + 1]]] : a, []));
const nodeRoot = path.dirname(path.dirname(process.execPath));
const semver = createRequire(import.meta.url)(path.join(nodeRoot, "lib/node_modules/npm/node_modules/semver"));
const SAT = { includePrerelease: true };

async function get(url, headers = {}) {
  for (let i = 0; i < 3; i++) {
    try {
      const r = await fetch(url, { headers: { "user-agent": "monolith-updates", ...headers }, signal: AbortSignal.timeout(30000) });
      if (r.status === 404) return null;
      if (!r.ok) throw new Error("HTTP " + r.status);
      return await r.json();
    } catch (e) {
      if (i === 2) throw new Error(`${url}: ${e.message}`);
      await new Promise(s => setTimeout(s, 1500 * (i + 1)));
    }
  }
}
const packument = name => get(`https://registry.npmjs.org/${name.replace("/", "%2F")}`, { accept: "application/vnd.npm.install-v1+json" });

function installedEnv() {
  const pkg = JSON.parse(fs.readFileSync(path.join(args.dsh, "package.json"), "utf8"));
  const env = { "@deepseek-ai/dsh": pkg.version };
  const scope = path.join(args.dsh, "node_modules", "@deepseek-ai");
  for (const d of fs.existsSync(scope) ? fs.readdirSync(scope) : []) {
    try { env[`@deepseek-ai/${d}`] = JSON.parse(fs.readFileSync(path.join(scope, d, "package.json"), "utf8")).version; } catch {}
  }
  return env;
}

// the package versions a DSH release ships with (ranges are read as their lowest match)
function envFor(dshVersion, dshMeta) {
  const deps = dshMeta?.versions?.[dshVersion]?.dependencies || {};
  const env = { "@deepseek-ai/dsh": dshVersion };
  for (const [n, r] of Object.entries(deps)) {
    if (!n.startsWith("@deepseek-ai/")) continue;
    try { env[n] = semver.valid(r) || semver.minVersion(r)?.version; } catch {}
  }
  return env;
}

// does this plugin release fit that DSH? true / false / null (declares nothing to check)
function fits(man, env) {
  if (!man) return false;
  if (man.deprecated) return false;
  const checks = [];
  if (man.engines?.dsh) checks.push([man.engines.dsh, env["@deepseek-ai/dsh"]]);
  for (const [p, r] of Object.entries(man.peerDependencies || {})) {
    if (p.startsWith("@deepseek-ai/") && env[p] && !man.peerDependenciesMeta?.[p]?.optional) checks.push([r, env[p]]);
  }
  if (!checks.length) return null;
  return checks.every(([r, v]) => { try { return semver.satisfies(v, r, SAT); } catch { return false; } });
}

// stricter test for moving DSH: a DSH package the plugin needs that runs today but the new DSH no longer ships
// counts as a misfit (fits() skips peers that are not there, so this case would slip through)
function fitsMove(man, env, cur) {
  if (!man) return null;
  for (const [p, r] of Object.entries(man.peerDependencies || {})) {
    if (p.startsWith("@deepseek-ai/") && cur[p] && !env[p] && !man.peerDependenciesMeta?.[p]?.optional) return false;
  }
  return fits(man, env);
}

function newest(meta, current, env) {
  const latest = meta?.["dist-tags"]?.latest;
  if (!latest) return null;
  const vs = Object.keys(meta.versions || {}).filter(v => semver.valid(v) && semver.lte(v, latest) &&
    (!current || !semver.valid(current) || semver.gt(v, current))).sort(semver.rcompare);
  for (const v of vs) {
    const f = fits(meta.versions[v], env);
    if (f !== false) return { version: v, checked: f === true };
  }
  return null;
}

// what an installed plugin declares, read from the profile's node_modules (GitHub plugins have no registry entry)
function installedManifest(name) {
  try { return JSON.parse(fs.readFileSync(path.join(args.profile, "node_modules", name, "package.json"), "utf8")); }
  catch { return null; }
}

function failedTargets() {
  try { return new Set(JSON.parse(fs.readFileSync(path.join(path.dirname(args.out), "failed-dsh.json"), "utf8")).versions || []); }
  catch { return new Set(); }
}

async function main() {
  const prof = JSON.parse(fs.readFileSync(path.join(args.profile, "package.json"), "utf8"));
  const deps = prof.dependencies || {};
  const on = new Set(prof.dsh?.profile?.bundles || []);
  const cur = installedEnv();
  const curDsh = cur["@deepseek-ai/dsh"];
  const dshMeta = await packument("@deepseek-ai/dsh");
  const latestDsh = dshMeta?.["dist-tags"]?.latest || curDsh;
  const metas = {};
  const plugins = Object.entries(deps).map(([name, spec]) => ({ name, spec, git: /^(github:|git\+|https?:)/.test(spec) }));
  await Promise.all(plugins.filter(p => !p.git).map(async p => { metas[p.name] = await packument(p.name).catch(() => null); }));

  // can DSH move up?
  let target = curDsh;
  const blocked = [];
  const failed = failedTargets();
  if (semver.gt(latestDsh, curDsh) && failed.has(latestDsh)) {
    blocked.push({ name: "@deepseek-ai/dsh", why: `DSH ${latestDsh} did not start cleanly here before; waiting for a newer release` });
  } else if (semver.gt(latestDsh, curDsh)) {
    const env = envFor(latestDsh, dshMeta);
    for (const p of plugins) {
      const man = installedManifest(p.name);
      const curFits = man ? fitsMove(man, env, cur) : null;
      if (curFits !== false) continue;  // fits, or declares nothing (the trial start checks those)
      const up = !p.git && metas[p.name] && newest(metas[p.name], p.spec.replace(/^[\^~=]/, ""), env);
      if (!up || fitsMove(metas[p.name].versions?.[up.version], env, cur) === false)
        blocked.push({ name: p.name, why: `no release supports DSH ${latestDsh} yet` });
    }
    if (!blocked.length) target = latestDsh;
  }
  const env = target === curDsh ? cur : envFor(target, dshMeta);

  // plugin moves
  const moves = [];
  for (const p of plugins) {
    if (p.git) {
      const m = p.spec.match(/github:([\w.-]+\/[\w.-]+)#(v?[\d.]+[\w.-]*)$/);
      if (!m) continue;
      try {
        const tags = await get(`https://api.github.com/repos/${m[1]}/tags?per_page=100`);
        const best = (tags || []).map(t => t.name).filter(t => semver.valid(t.replace(/^v/, "")))
          .sort((a, b) => semver.rcompare(a.replace(/^v/, ""), b.replace(/^v/, "")))[0];
        if (best && semver.gt(best.replace(/^v/, ""), m[2].replace(/^v/, "")))
          moves.push({ name: p.name, current: m[2], target: best, spec: `github:${m[1]}#${best}`, checked: false });
      } catch {}
      continue;
    }
    const installed = p.spec.replace(/^[\^~=]/, "");
    const n = newest(metas[p.name], installed, env);
    if (n) moves.push({ name: p.name, current: installed, target: n.version, spec: `${p.name}@${n.version}`, checked: n.checked });
  }
  const out = {
    checked: Date.now() / 1000, ready: target !== curDsh || moves.length > 0,
    dsh: { current: curDsh, latest: latestDsh, target, blocked }, plugins: moves,
  };
  fs.writeFileSync(args.out + ".tmp", JSON.stringify(out, null, 1));
  fs.renameSync(args.out + ".tmp", args.out);
  console.log(JSON.stringify(out));
}
main().catch(e => { console.error("harness update check failed: " + e.message); process.exit(1); });
