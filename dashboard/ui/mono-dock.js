/* MONOLITH DOCK 1.1 + MANAGE REPOS. Served by monolith-selfdev from main:ui/mono-dock.js.
   Loaded by one <script> line in monolith-dashboard.py. Reads the active theme's colors at runtime. */
(function(){
  if (document.getElementById("mono-dock-css")) return;
  const st = document.createElement("style"); st.id = "mono-dock-css";
  st.textContent = `
:root{--dk-h:64px;--dk-acc:#ff9058;--dk-bg:#16100e;--dk-line:#3c3331;--dk-txt:#d7cdcb;--dk-cy:#00f0ff}
.topbar .tabs{display:none!important}
#viz{z-index:9500!important}
.pane{height:calc(100vh - 48px - var(--dk-h) - 10px)!important}
#mono-dock{position:fixed;left:50%;bottom:6px;transform:translateX(-50%);z-index:9000;display:flex;align-items:flex-end;gap:4px;
 height:var(--dk-h);padding:6px 14px 6px;box-sizing:border-box;max-width:calc(100vw - 16px);
 background:linear-gradient(180deg,color-mix(in srgb,var(--dk-bg) 82%,var(--dk-acc) 6%),color-mix(in srgb,var(--dk-bg) 96%,#000));
 border-radius:3px 3px 10px 10px;
 box-shadow:0 0 0 1px color-mix(in srgb,var(--dk-acc) 55%,transparent) inset,0 0 22px color-mix(in srgb,var(--dk-acc) 30%,transparent) inset}
#mono-dock::before{content:"";position:absolute;inset:0;pointer-events:none;opacity:.18;border-radius:inherit;
 background:repeating-linear-gradient(0deg,transparent 0 2px,rgba(255,255,255,.18) 2px 3px)}
#mono-dock::after{content:"";position:absolute;left:14px;right:14px;top:0;height:1px;pointer-events:none;
 background:linear-gradient(90deg,transparent,var(--dk-cy),var(--dk-acc),var(--dk-cy),transparent);opacity:.8}
#mono-dock .dk-sep{align-self:center;width:1px;height:60%;margin:0 6px;background:linear-gradient(180deg,transparent,var(--dk-line),transparent)}
#mono-dock .tab{all:unset;position:relative;box-sizing:border-box;width:46px;height:46px;display:flex;align-items:center;justify-content:center;
 cursor:pointer;font-size:24px;line-height:1;border-radius:calc(9px*var(--rk,1));transform-origin:50% 100%;transition:transform .14s ease-out,background .2s,box-shadow .2s;
 background:color-mix(in srgb,var(--dk-bg) 80%,var(--dk-line));box-shadow:0 0 0 1px var(--dk-line) inset}
#mono-dock .tab .dk-ico{filter:saturate(1.1);pointer-events:none}
#mono-dock .tab:hover{background:color-mix(in srgb,var(--dk-bg) 70%,var(--dk-acc) 14%);box-shadow:0 0 0 1px var(--dk-acc) inset,0 0 14px color-mix(in srgb,var(--dk-acc) 45%,transparent)}
#mono-dock .tab.act{background:color-mix(in srgb,var(--dk-bg) 60%,var(--dk-acc) 22%);
 box-shadow:0 0 0 1px var(--dk-acc) inset,0 0 18px color-mix(in srgb,var(--dk-acc) 60%,transparent)}
#mono-dock .tab.act::after{content:"";position:absolute;left:50%;bottom:-5px;width:18px;height:3px;transform:translateX(-50%);
 background:var(--dk-acc);box-shadow:0 0 8px var(--dk-acc),0 0 2px var(--dk-cy);animation:dkpulse 1.8s ease-in-out infinite}
@keyframes dkpulse{50%{opacity:.45}}
#mono-dock .tab .dk-lbl{position:absolute;bottom:calc(100% + 12px);left:50%;transform:translateX(-50%) skewX(-8deg);white-space:nowrap;pointer-events:none;
 font:600 11px/1 ui-monospace,Menlo,monospace;letter-spacing:.14em;text-transform:uppercase;color:var(--dk-txt);
 padding:6px 9px;background:var(--dk-bg);box-shadow:0 0 0 1px var(--dk-acc) inset,0 0 12px color-mix(in srgb,var(--dk-acc) 40%,transparent);
 text-shadow:1px 0 var(--dk-acc),-1px 0 var(--dk-cy);opacity:0;transition:opacity .12s}
#mono-dock .tab:hover .dk-lbl{opacity:1;animation:dkglitch .35s steps(2) 1}
@keyframes dkglitch{0%{text-shadow:2px 0 var(--dk-acc),-2px 0 var(--dk-cy)}50%{text-shadow:-2px 0 var(--dk-acc),2px 0 var(--dk-cy)}100%{text-shadow:1px 0 var(--dk-acc),-1px 0 var(--dk-cy)}}
#mono-dock .tab .pop{position:absolute;top:-3px;right:-3px;font-size:10px;line-height:1;padding:2px 3px;border-radius:calc(4px*var(--rk,1));
 background:var(--dk-bg);color:var(--dk-acc)!important;box-shadow:0 0 0 1px var(--dk-acc) inset;text-decoration:none}
#mono-dock .tab .dk-key{position:absolute;bottom:2px;right:4px;font:9px ui-monospace,monospace;color:color-mix(in srgb,var(--dk-txt) 45%,transparent);pointer-events:none}
#mono-dock .tab > span:not(.dk-ico):not(.dk-lbl):not(.dk-key){display:none}
#mono-dock #mini{margin:0 0 0 4px;align-self:center;max-width:300px;min-width:200px;flex:0 1 300px;height:44px;box-sizing:border-box;
 clip-path:polygon(8px 0,100% 0,100% calc(100% - 8px),calc(100% - 8px) 100%,0 100%,0 8px);border-radius:0;
 box-shadow:0 0 0 1px color-mix(in srgb,var(--dk-acc) 50%,transparent) inset}
#mono-dock .dk-corner{position:absolute;top:-1px;width:12px;height:12px;pointer-events:none;border-top:2px solid var(--dk-cy);filter:drop-shadow(0 0 4px var(--dk-cy))}
#mono-dock .dk-corner.l{left:-1px;border-left:2px solid var(--dk-cy)}
#mono-dock .dk-corner.r{right:-1px;border-right:2px solid var(--dk-cy)}
.left>.dials{flex:1 1 0!important;min-height:150px!important;height:auto!important}
.left>.store{flex:0 1 auto!important;min-height:110px!important}
.left>.box.gpubox{min-height:110px!important}
.left>.errrow{min-height:56px!important;flex:0 0 auto!important}
@media (max-width:900px){#mono-dock .tab{width:38px;height:38px;font-size:19px}#mono-dock #mini{min-width:140px}:root{--dk-h:54px}}
#pane-repos .rp-wrap{height:100%;display:flex;flex-direction:column;gap:8px;padding:10px 14px;box-sizing:border-box}
#pane-repos .rp-head{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
#pane-repos .rp-head b{letter-spacing:.12em;color:var(--dk-acc)}
#pane-repos #rp-filter{margin-left:auto;max-width:260px}
#pane-repos .rp-note{font-size:12px;opacity:.8}
#pane-repos .rp-tbl{flex:1;overflow:auto;border:var(--bw,1px) solid var(--dk-line);border-radius:calc(6px*var(--rk,1))}
#pane-repos table{width:100%;border-collapse:collapse;font:13px/1.35 ui-monospace,Menlo,monospace}
#pane-repos th{position:sticky;top:0;z-index:1;text-align:left;padding:7px 10px;font-size:11px;letter-spacing:.12em;text-transform:uppercase;
 background:var(--dk-bg);color:var(--dk-acc);border-bottom:1px solid var(--dk-acc)}
#pane-repos td{padding:6px 10px;border-bottom:1px solid color-mix(in srgb,var(--dk-line) 60%,transparent);white-space:nowrap}
#pane-repos tr:hover td{background:color-mix(in srgb,var(--dk-acc) 7%,transparent)}
#pane-repos tr.rp-w td{background:color-mix(in srgb,var(--dk-acc) 10%,transparent)}
#pane-repos .rp-n{font-weight:600}
#pane-repos .rp-r{text-align:right}
#pane-repos .rp-tag{font-size:10px;padding:1px 5px;border-radius:calc(3px*var(--rk,1));color:var(--dk-bg);background:var(--dk-acc);letter-spacing:.1em}
#pane-repos .rp-ok{color:#5fe39a}
#pane-repos .rp-bad{color:#ff5f6d}
#pane-repos .rp-live{color:var(--dk-cy);animation:dkpulse 1.4s infinite}
#pane-repos .rp-sw{min-width:84px;padding:3px 8px;border-radius:calc(4px*var(--rk,1));cursor:pointer;font:600 11px ui-monospace,monospace;letter-spacing:.1em;
 background:transparent;color:var(--dk-txt);border:var(--bw,1px) solid var(--dk-line)}
#pane-repos .rp-sw.on{background:var(--dk-acc);color:var(--dk-bg);border-color:var(--dk-acc);box-shadow:0 0 10px color-mix(in srgb,var(--dk-acc) 50%,transparent)}
#pane-repos .rp-sw.arm{background:#ff5f6d;color:#fff;border-color:#ff5f6d;animation:dkpulse .8s infinite}
`;
  document.head.appendChild(st);
})();
/* ---------- MANAGE REPOS pane ---------- */
(function(){
  if (window.__monoRepos) return; window.__monoRepos = 1;
  const API = "http://127.0.0.1:8831";
  const RP = {data:null, filter:"", arm:null, busy:false};
  const esc = s => String(s == null ? "" : s).replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
  const ago = iso => { if (!iso) return "-"; const d = (Date.now() - new Date(iso)) / 1000; if (isNaN(d)) return "-";
    return d < 90 ? "just now" : d < 5400 ? Math.round(d/60) + " min ago" : d < 129600 ? Math.round(d/3600) + " h ago" : Math.round(d/86400) + " days ago"; };

  function mount(){
    const tabs = document.querySelector(".topbar .tabs"); if (!tabs || document.getElementById("pane-repos")) return;
    const t = document.createElement("div"); t.className = "tab"; t.dataset.t = "repos"; t.setAttribute("onclick", "tab('repos')");
    t.textContent = "🗂 Manage Repos";
    const ref = tabs.querySelector('[onclick="tab(\'bk\')"]'); ref ? tabs.insertBefore(t, ref) : tabs.appendChild(t);
    const p = document.createElement("div"); p.className = "pane"; p.id = "pane-repos";
    p.innerHTML = `<div class="rp-wrap">
      <div class="rp-head"><b>🗂 MANAGE REPOS</b><span class="g" id="rp-sub">loading…</span>
        <input id="rp-filter" placeholder="filter repos…">
        <button onclick="rpLoad()">↻ refresh</button>
        <button class="go" id="rp-run" onclick="rpRun()">⟳ Back up all now</button></div>
      <div class="rp-note g">Every repo every GitHub account can see is mirrored here nightly at 1:47 AM, restore-tested, and snapshotted weekly (kept 8 weeks).
        MONOLITH can <b>read</b> all of them. It can only <b>write</b> where the switch is on.</div>
      <div class="rp-tbl" id="rp-tbl"></div></div>`;
    const panes = document.querySelectorAll(".pane"); (panes[panes.length - 1] || document.body).after(p);
    document.getElementById("rp-filter").addEventListener("input", e => { RP.filter = e.target.value.toLowerCase(); render(); });
    const orig = window.tab;
    if (typeof orig === "function" && !orig.__rp) {
      window.tab = function(x){ const r = orig.apply(this, arguments); if (x === "repos") rpLoad(); return r; };
      window.tab.__rp = 1;
    }
    let want = location.hash.slice(1); try { want = want || localStorage.getItem("mono-tab"); } catch(e) {}
    if (want === "repos") { window.tab("repos"); addEventListener("load", () => setTimeout(() => window.tab("repos"), 400)); }
  }

  async function rpLoad(){
    const sub = document.getElementById("rp-sub"); if (!sub) return;
    try {
      const r = await fetch(API + "/repos/status", {cache:"no-store"});
      RP.data = await r.json();
    } catch(e) { sub.textContent = "can't reach the self-dev service on port 8831 (is monolith-selfdev running?)"; return; }
    render();
    if (RP.data.running) setTimeout(rpLoad, 5000);
  }

  function render(){
    const d = RP.data; if (!d) return;
    const st = d.status || {}, sw = d.switches || {}, items = (st.items || []).slice();
    const sub = document.getElementById("rp-sub"), run = document.getElementById("rp-run");
    sub.innerHTML = d.running ? '<span class="rp-live">● backing up now…</span>'
      : st.finished ? `last backup ${esc(ago(st.finished))} · <b>${st.ok}/${st.total}</b> OK · ${esc(st.total_mb)} MB · accounts: ${esc((st.accounts||[]).join(", "))}`
        + (st.failed && st.failed.length ? ` · <span class="rp-bad">failed: ${esc(st.failed.join(", "))}</span>` : "")
      : "no backup has run yet";
    run.disabled = !!d.running; run.textContent = d.running ? "⟳ backing up…" : "⟳ Back up all now";
    items.sort((a,b) => (b.name === d.self) - (a.name === d.self) || (!!sw[b.name]) - (!!sw[a.name]) || a.name.localeCompare(b.name));
    const rows = items.filter(i => !RP.filter || i.name.toLowerCase().includes(RP.filter)).map(i => {
      const isGist = i.name.startsWith("gist:"), on = !!sw[i.name], self = i.name === d.self;
      const armed = RP.arm === i.name;
      const swb = isGist ? '<span class="g">-</span>'
        : `<button class="rp-sw ${on ? "on" : ""} ${armed ? "arm" : ""}" data-n="${esc(i.name)}">${armed ? (on ? "turn OFF?" : "turn ON?") : on ? "WRITE" : "read"}</button>`;
      return `<tr class="${on ? "rp-w" : ""}">
        <td class="rp-n">${esc(i.name)}${self ? ' <span class="rp-tag">MONOLITH</span>' : ""}</td>
        <td>${esc(i.via)}</td>
        <td class="rp-r">${i.size_mb != null ? esc(i.size_mb) + " MB" : "-"}</td>
        <td>${esc(ago(i.last_commit))}</td>
        <td>${i.ok ? '<span class="rp-ok">✔ backed up</span>' : `<span class="rp-bad" title="${esc(i.error)}">✖ failed</span>`}</td>
        <td>${i.restore_test === "pass" ? '<span class="rp-ok">✔ pass</span>' : i.restore_test ? '<span class="rp-bad">✖ ' + esc(i.restore_test) + "</span>" : "-"}</td>
        <td class="g" title="${esc(i.read_copy || "")}">${esc(i.read_copy_state || (isGist ? "gist" : "-"))}</td>
        <td>${swb}</td></tr>`;
    }).join("");
    document.getElementById("rp-tbl").innerHTML = `<table><thead><tr><th>Repo</th><th>Account</th><th>Size</th><th>Last commit</th>
      <th>Backup</th><th>Restore test</th><th>MONOLITH's copy</th><th>MONOLITH can</th></tr></thead><tbody>${rows ||
      '<tr><td colspan="8" class="g">nothing matches</td></tr>'}</tbody></table>`;
    document.querySelectorAll("#rp-tbl .rp-sw").forEach(b => b.onclick = () => flip(b.dataset.n));
  }

  async function flip(name){
    const on = !!(RP.data.switches || {})[name];
    if (RP.arm !== name) { RP.arm = name; render(); clearTimeout(RP.t); RP.t = setTimeout(() => { RP.arm = null; render(); }, 4000); return; }
    RP.arm = null;
    try {
      const r = await fetch(API + "/repos/write", {method:"POST", headers:{"Content-Type":"application/json"}, body:JSON.stringify({name, on:!on})});
      const j = await r.json(); if (!r.ok) throw new Error(j.error || r.status);
      RP.data.switches = j.switches;
    } catch(e) { document.getElementById("rp-sub").innerHTML = `<span class="rp-bad">switch failed: ${esc(e.message)}</span>`; }
    render();
  }

  async function rpRun(){
    try { const r = await fetch(API + "/repos/run", {method:"POST", headers:{"Content-Type":"application/json"}, body:"{}"}); await r.json(); } catch(e) {}
    setTimeout(rpLoad, 800);
  }

  window.rpLoad = rpLoad; window.rpRun = rpRun;
  document.readyState === "loading" ? addEventListener("DOMContentLoaded", mount) : mount();
})();

/* ---------- DOCK ---------- */
(function(){
  if (window.__monoDock) return; window.__monoDock = 1;
  const GROUPS = [["ai","neural","models"],["lib","art"],["dash","sys","repos","bk","dl","logs","add"],["music","games"]];
  const ICON = {ai:"🤖",neural:"🧠",models:"🧬",lib:"📚",art:"🧪",dash:"📊",sys:"🛰",repos:"🗂",bk:"💾",dl:"⬇",logs:"📜",add:"🧩",music:"🎵",games:"🕹"};
  function themeVars(){
    const r = document.documentElement.style, q = s => document.querySelector(s);
    const logo = q("#logo"), tb = q(".topbar");
    if (logo) r.setProperty("--dk-acc", getComputedStyle(logo).color);
    if (tb) { const c = getComputedStyle(tb); r.setProperty("--dk-bg", c.backgroundColor); r.setProperty("--dk-line", c.borderBottomColor); }
    r.setProperty("--dk-txt", getComputedStyle(document.body).color);
  }
  function keyOf(el){ const m = (el.getAttribute("onclick")||"").match(/tab\('([^']+)'\)/); return m ? m[1] : ""; }
  function label(el){ return (el.dataset.dkLabel = el.dataset.dkLabel || el.textContent.replace(/[↗]/g,"").replace(/^\W+/u,"").trim()); }
  function dress(el){
    if (el.dataset.dkDone) return; el.dataset.dkDone = 1;
    const k = keyOf(el), name = label(el);
    const first = [...el.childNodes].find(n => n.nodeType === 3 && n.textContent.trim());
    const emo = (el.textContent.trim().match(/^\p{Extended_Pictographic}️?/u) || [ICON[k] || "◆"])[0];
    [...el.childNodes].forEach(n => { if (n.nodeType === 3) n.remove(); });
    el.insertAdjacentHTML("afterbegin", `<span class="dk-ico">${emo}</span><span class="dk-lbl">${name}</span>`);
    el.title = "";
  }
  function build(){
    const tabs = document.querySelector(".topbar .tabs"); if (!tabs) return;
    let dock = document.getElementById("mono-dock");
    if (!dock) { dock = document.createElement("nav"); dock.id = "mono-dock"; dock.setAttribute("aria-label","MONOLITH"); dock.innerHTML = '<i class="dk-corner l"></i><i class="dk-corner r"></i>'; document.body.appendChild(dock); }
    const all = [...tabs.querySelectorAll(".tab"), ...dock.querySelectorAll(".tab")];
    const seen = new Set(), byKey = {}, extra = [];
    all.forEach(t => { const k = keyOf(t); if (seen.has(t)) return; seen.add(t); dress(t); (GROUPS.flat().includes(k) ? byKey[k] = t : extra.push(t)); });
    const mini = document.getElementById("mini");
    dock.querySelectorAll(".dk-sep").forEach(s => s.remove());
    let n = 0;
    GROUPS.forEach((g, gi) => {
      const items = g.map(k => byKey[k]).filter(Boolean);
      if (gi === GROUPS.length - 1) items.push(...extra);
      if (!items.length) return;
      if (dock.querySelector(".tab")) { const s = document.createElement("span"); s.className = "dk-sep"; dock.appendChild(s); }
      items.forEach(t => { dock.appendChild(t); n++; let kk = t.querySelector(".dk-key"); if (!kk) { kk = document.createElement("span"); kk.className = "dk-key"; t.appendChild(kk); } kk.textContent = n <= 9 ? n : ""; });
    });
    // the music player is its own small panel in the bottom-right corner, not part of the dock
    if (mini && mini.parentNode !== document.body) document.body.appendChild(mini);
    themeVars();
  }
  function magnify(e){
    document.querySelectorAll("#mono-dock .tab").forEach(t => {
      const b = t.getBoundingClientRect(), d = Math.abs(e.clientX - (b.left + b.width/2));
      t.style.transform = `scale(${1 + Math.max(0, 0.42 * (1 - d / 120))})`;
    });
  }
  function unmagnify(){ document.querySelectorAll("#mono-dock .tab").forEach(t => t.style.transform = ""); }
  function keys(e){
    if (!e.altKey || e.ctrlKey || e.metaKey) return;
    const i = parseInt(e.key, 10); if (!i) return;
    const t = document.querySelectorAll("#mono-dock .tab")[i - 1]; if (t) { e.preventDefault(); t.click(); }
  }
  function init(){
    build();
    const dock = document.getElementById("mono-dock"); if (!dock) return;
    dock.addEventListener("mousemove", magnify); dock.addEventListener("mouseleave", unmagnify);
    addEventListener("keydown", keys);
    const tabs = document.querySelector(".topbar .tabs");
    if (tabs) new MutationObserver(() => { if (tabs.querySelector(".tab")) build(); }).observe(tabs, {childList:true});
  }
  document.readyState === "loading" ? addEventListener("DOMContentLoaded", init) : init();
})();

/* ---------- MODEL LEDs: LOADED <-> UNLOADED toggle on the Models tab ---------- */
(function(){
  if (window.__monoLed) return; window.__monoLed = 1;
  var OL = "http://127.0.0.1:11434";
  var S = {loaded: {}, busy: {}};
  var css = document.createElement("style");
  css.textContent =
    "#pane-models .mled-wrap{display:inline-flex;align-items:center;gap:6px;margin-right:8px;vertical-align:middle}" +
    "#pane-models .mled{width:10px;height:10px;border-radius:50%;display:inline-block;background:#5a1a1f;box-shadow:0 0 0 1px #000 inset}" +
    "#pane-models .mled.on{background:#3cff7a;box-shadow:0 0 6px #3cff7a,0 0 12px #3cff7a88}" +
    "#pane-models .mled.off{background:#ff3b4a;box-shadow:0 0 5px #ff3b4a88}" +
    "#pane-models .mled.busy{background:#ffb020;box-shadow:0 0 8px #ffb020;animation:dkpulse .6s infinite}" +
    "#pane-models .mled-sw{all:unset;cursor:pointer;font:700 10px ui-monospace,monospace;letter-spacing:.12em;padding:2px 7px;border-radius:calc(3px*var(--rk,1));" +
    "border:var(--bw,1px) solid var(--dk-line,#444);color:var(--dk-txt,#ccc);min-width:72px;text-align:center}" +
    "#pane-models .mled-sw.on{border-color:#3cff7a;color:#3cff7a}" +
    "#pane-models .mled-sw.off{border-color:#ff3b4a88;color:#ff7a84}" +
    "#pane-models .mled-sw:hover{background:#ffffff12}";
  document.head.appendChild(css);

  function rowName(row){
    if (row.dataset.mdl) return row.dataset.mdl;
    var d = row.querySelector(".mdl-top > div"); if (!d) return null;
    for (var i = 0; i < d.childNodes.length; i++) {
      var n = d.childNodes[i];
      if (n.nodeType === 3 && n.textContent.trim()) { row.dataset.mdl = n.textContent.trim(); return row.dataset.mdl; }
    }
    return null;
  }
  function isLoaded(name){ return !!(S.loaded[name] || S.loaded[name + ":latest"]); }

  function paint(){
    var rows = document.querySelectorAll("#pane-models .mdl-row");
    for (var i = 0; i < rows.length; i++) {
      var row = rows[i], name = rowName(row); if (!name) continue;
      var top = row.querySelector(".mdl-top > div"); if (!top) continue;
      var w = top.querySelector(".mled-wrap");
      if (!w) {
        w = document.createElement("span"); w.className = "mled-wrap";
        w.innerHTML = '<i class="mled"></i><button class="mled-sw" type="button"></button>';
        w.querySelector("button").onclick = (function(n){ return function(e){ e.stopPropagation(); toggle(n); }; })(name);
        top.insertBefore(w, top.firstChild);
      }
      var led = w.querySelector(".mled"), sw = w.querySelector(".mled-sw");
      var st = S.busy[name] ? "busy" : (isLoaded(name) ? "on" : "off");
      var lc = "mled " + st, sc = "mled-sw " + (st === "busy" ? "" : st);
      var tx = st === "busy" ? S.busy[name] : (st === "on" ? "LOADED" : "UNLOADED");
      if (led.className !== lc) led.className = lc;
      if (sw.className !== sc) sw.className = sc;
      if (sw.textContent !== tx) sw.textContent = tx;
      sw.title = st === "on" ? "click to unload " + name + " from memory" : "click to load " + name + " into memory";
    }
  }

  function poll(){
    return fetch(OL + "/api/ps", {cache: "no-store"}).then(function(r){ return r.json(); }).then(function(j){
      var m = {}; (j.models || []).forEach(function(x){ m[x.name] = 1; m[x.model] = 1; });
      S.loaded = m; paint();
    }).catch(function(){});
  }

  function call(path, body){
    return fetch(OL + path, {method: "POST", body: JSON.stringify(body)}).then(function(r){
      return r.text().then(function(t){ if (!r.ok) throw new Error(t || r.status); return t; });
    });
  }

  function toggle(name){
    if (S.busy[name]) return;
    var unload = isLoaded(name);
    S.busy[name] = unload ? "UNLOADING" : "LOADING"; paint();
    var p;
    if (unload) {
      p = call("/api/generate", {model: name, keep_alive: 0}).catch(function(){ return call("/api/embed", {model: name, input: "", keep_alive: 0}); });
    } else {
      p = call("/api/generate", {model: name, keep_alive: -1}).catch(function(){ return call("/api/embed", {model: name, input: "x", keep_alive: -1}); });
    }
    p.catch(function(e){ console.warn("model toggle failed", name, e); })
     .then(function(){ delete S.busy[name]; return poll(); });
  }

  function start(){
    var pane = document.getElementById("pane-models");
    if (!pane) return setTimeout(start, 1000);
    new MutationObserver(function(){ paint(); }).observe(pane, {childList: true, subtree: true});
    poll();
    setInterval(function(){ if (pane.classList.contains("act") || document.visibilityState === "visible") poll(); }, 4000);
  }
  document.readyState === "loading" ? addEventListener("DOMContentLoaded", start) : start();
})();

/* ---------- SETTINGS MENU (Phase 1): one place for every MONOLITH setting ---------- */
(function(){
  if (window.__monoSettings) return; window.__monoSettings = 1;
  var KEY = "mono-settings", SD = "http://127.0.0.1:8831";
  function all(){ try { return JSON.parse(localStorage.getItem(KEY) || "{}"); } catch(e) { return {}; } }
  window.monoSet = {
    get: function(k, d){ var a = all(); return (k in a) ? a[k] : d; },
    set: function(k, v){ var a = all(); a[k] = v; try { localStorage.setItem(KEY, JSON.stringify(a)); } catch(e) {}
      document.dispatchEvent(new CustomEvent("mono-settings", {detail: {key: k, value: v}})); apply(); }
  };
  function apply(){
    var r = document.documentElement.classList;
    r.toggle("dk-nomag", !monoSet.get("dock.magnify", true));
    r.toggle("dk-nokeys", !monoSet.get("dock.keys", true));
    r.toggle("dk-nolabels", !monoSet.get("dock.labels", true));
  }
  var css = document.createElement("style");
  css.textContent =
    ".dk-nomag #mono-dock .tab{transform:none!important}.dk-nokeys #mono-dock .dk-key{display:none}.dk-nolabels #mono-dock .dk-lbl{display:none}" +
    "#setm{z-index:9400}#setm .mwin{width:min(940px,94vw);height:min(640px,86vh);padding:0;overflow:hidden}" +
    "#setm .st-head{display:flex;align-items:center;gap:.8em;padding:.9em 1.2em;border-bottom:1px solid var(--dk-line)}" +
    "#setm .st-head b{letter-spacing:.22em;color:var(--dk-acc)}#setm .st-head span{opacity:.6;font-size:.85em}" +
    "#setm .st-body{flex:1;min-height:0;display:flex}" +
    "#setm .st-nav{flex:0 0 190px;border-right:1px solid var(--dk-line);padding:.7em .5em;display:flex;flex-direction:column;gap:2px;overflow:auto}" +
    "#setm .st-nav button{all:unset;box-sizing:border-box;cursor:pointer;display:flex;gap:.7em;align-items:center;padding:.6em .8em;border-radius:calc(6px*var(--rk,1));letter-spacing:.08em;border-left:2px solid transparent}" +
    "#setm .st-nav button:hover{background:color-mix(in srgb,var(--dk-acc) 9%,transparent)}" +
    "#setm .st-nav button.act{background:color-mix(in srgb,var(--dk-acc) 16%,transparent);border-left-color:var(--dk-acc);color:var(--dk-acc)}" +
    "#setm .st-pane{flex:1;min-width:0;overflow:auto;padding:1.1em 1.5em 1.6em}" +
    "#setm h3{margin:0 0 .2em;letter-spacing:.2em;font-size:1em;color:var(--dk-acc)}#setm .st-sub{opacity:.65;margin:0 0 1.1em}" +
    "#setm .st-row{display:flex;align-items:center;gap:1em;padding:.75em 0;border-bottom:1px solid color-mix(in srgb,var(--dk-line) 55%,transparent)}" +
    "#setm .st-row .st-l{flex:1;min-width:0}#setm .st-row .st-l b{display:block}#setm .st-row .st-l span{opacity:.6;font-size:.9em}" +
    "#setm .st-sw{all:unset;cursor:pointer;flex:0 0 auto;width:38px;height:20px;border-radius:calc(11px*var(--rk,1));background:var(--dk-line);position:relative;transition:background .15s}" +
    "#setm .st-sw::after{content:'';position:absolute;left:2px;top:2px;width:16px;height:16px;border-radius:50%;background:var(--dk-txt);transition:left .15s}" +
    "#setm .st-sw.on{background:var(--dk-acc);box-shadow:0 0 8px color-mix(in srgb,var(--dk-acc) 55%,transparent)}#setm .st-sw.on::after{left:20px;background:var(--dk-bg)}" +
    "#setm .st-sw:focus-visible,#setm .st-nav button:focus-visible{outline:2px solid var(--dk-cy);outline-offset:2px}" +
    "#setm select{background:var(--dk-bg);color:var(--dk-txt);border:var(--bw,1px) solid var(--dk-line);border-radius:calc(6px*var(--rk,1));padding:3px 6px;font:inherit}" +
    "#setm .st-map{display:grid;grid-template-columns:auto 1fr 1fr;gap:6px;margin-top:.6em;align-items:stretch}" +
    "#setm .st-map .ax{opacity:.55;letter-spacing:.2em;font-size:.8em;display:flex;align-items:center;justify-content:center;padding:.3em .6em}" +
    "#setm .st-map .q{border:var(--bw,1px) solid var(--dk-line);border-radius:calc(8px*var(--rk,1));padding:.6em .8em;display:flex;flex-direction:column;gap:.35em}" +
    "#setm .st-chip{display:flex;align-items:center;gap:.5em;opacity:.55}#setm .st-chip i{width:7px;height:7px;border-radius:50%;background:var(--dk-line);flex:0 0 auto}" +
    "#setm .st-chip.cur{opacity:1;color:var(--dk-acc)}#setm .st-chip.cur i{background:var(--dk-acc);box-shadow:0 0 6px var(--dk-acc)}" +
    "#setm .st-led{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:.5em;background:#ff3b4a}" +
    "#setm .st-led.run{background:#3cff7a;box-shadow:0 0 7px #3cff7a}#setm .st-led.idle{background:#ffb020}" +
    "#setm pre{white-space:pre-wrap;margin:.6em 0 0;padding:.7em .9em;border:var(--bw,1px) solid var(--dk-line);border-radius:calc(8px*var(--rk,1));max-height:210px;overflow:auto;font:inherit;opacity:.85}" +
    "#set-gear{margin-left:0;padding:.1em .35em}#setm .st-nav button span:first-child{flex:0 0 1.5em;text-align:center}";
  document.head.appendChild(css);

  function el(tag, cls, html){ var e = document.createElement(tag); if (cls) e.className = cls; if (html != null) e.innerHTML = html; return e; }
  function esc(s){ return String(s == null ? "" : s).replace(/[&<>"]/g, function(c){ return {"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]; }); }
  function row(pane, title, sub, control){
    var r = el("div", "st-row"); r.appendChild(el("div", "st-l", "<b>" + esc(title) + "</b><span>" + esc(sub) + "</span>")); if (control) r.appendChild(control); pane.appendChild(r); return r;
  }
  function sw(key, def){
    var b = el("button", "st-sw" + (monoSet.get(key, def) ? " on" : "")); b.type = "button"; b.setAttribute("role", "switch");
    b.setAttribute("aria-checked", monoSet.get(key, def) ? "true" : "false");
    b.onclick = function(){ var v = !monoSet.get(key, def); monoSet.set(key, v); b.classList.toggle("on", v); b.setAttribute("aria-checked", v ? "true" : "false"); };
    return b;
  }
  function btn(text, fn, cls){ var b = el("button", cls || "", esc(text)); b.type = "button"; b.onclick = fn; return b; }
  function head(pane, title, sub){ pane.appendChild(el("h3", "", esc(title))); pane.appendChild(el("p", "st-sub", esc(sub))); }

  var SECTIONS = [];
  window.monoSettingsAdd = function(s){ SECTIONS = SECTIONS.filter(function(x){ return x.id !== s.id; }); SECTIONS.push(s); SECTIONS.sort(function(a, b){ return (a.order || 50) - (b.order || 50); }); if (M) nav(); };
  var M = null, CUR = null, TIMER = null;

  monoSettingsAdd({id: "look", order: 10, icon: "🎨", name: "APPEARANCE", render: function(p){
    head(p, "APPEARANCE", "Color scheme and style are two separate dials. Any style works with any color scheme.");
    row(p, "Color scheme", "The palette: every color on screen.", btn("Change colors", function(){ close(); if (window.themeOpen) themeOpen(); }));
    var r = row(p, "Style", "The look and feel: fonts, shapes, textures, gauges. Click a style to switch. Cyberpunk and Minimalist are ready; the other six arrive in Phase 5.");
    r.style.borderBottom = "0";
    var Q = [["DIGITAL", [["Minimalist"], ["Glass"]], [["Cyberpunk", 1], ["Retro Terminal"]]], ["ANALOG", [["Modern Art Deco"], ["Miami Sunset"]], [["Brutalist"], ["Blueprint"]]]];
    var m = el("div", "st-map"); m.appendChild(el("div", "ax", "")); m.appendChild(el("div", "ax", "SMOOTH")); m.appendChild(el("div", "ax", "COARSE"));
    Q.forEach(function(q){
      m.appendChild(el("div", "ax", q[0]));
      [q[1], q[2]].forEach(function(cell){
        var d = el("div", "q");
        cell.forEach(function(s){ var c = el("div", "st-chip", "<i></i>" + esc(s[0])); c.setAttribute("data-style", s[0]); d.appendChild(c); });
        m.appendChild(d);
      });
    });
    p.appendChild(m);
    if (window.monoStyleMark) monoStyleMark();
  }});

  monoSettingsAdd({id: "dock", order: 30, icon: "⌨", name: "DOCK", render: function(p){
    head(p, "DOCK", "The bar of icons at the bottom of the screen.");
    row(p, "Magnify on hover", "Icons grow as the mouse passes over them.", sw("dock.magnify", true));
    row(p, "Name labels", "Show each icon's name above it on hover.", sw("dock.labels", true));
    row(p, "Shortcut numbers", "Show the small Alt+number hint on the first nine icons.", sw("dock.keys", true));
  }});

  monoSettingsAdd({id: "screen", order: 40, icon: "⛶", name: "DISPLAY", render: function(p){
    head(p, "DISPLAY", "How MONOLITH fills your screen.");
    var on = !!document.fullscreenElement;
    row(p, "Full screen", "Put the whole dashboard full screen (Esc leaves).", btn(on ? "EXIT FULL SCREEN" : "FULL SCREEN", function(){
      try { if (document.fullscreenElement) document.exitFullscreen(); else document.documentElement.requestFullscreen(); } catch(e) {}
      setTimeout(function(){ show("screen"); }, 400);
    }));
  }});

  monoSettingsAdd({id: "monolith", order: 60, icon: "🤖", name: "MONOLITH", render: function(p){
    head(p, "SELF-IMPROVEMENT", "MONOLITH improves its own code in cycles. Each cycle is one small change: checked, deployed, health-checked, rolled back if it breaks.");
    var st = el("div", "st-l", "<b>checking…</b><span></span>"), r = el("div", "st-row"); r.appendChild(st);
    var sel = el("select"); [1, 2, 3, 4, 6].forEach(function(n){ var o = el("option", "", n + (n === 1 ? " cycle" : " cycles")); o.value = n; if (n === 2) o.selected = true; sel.appendChild(o); });
    var go = btn("Run now", function(){ post("/selfdev/start", {cycles: +sel.value}); }, "go");
    var stop = btn("Stop", function(){ post("/selfdev/stop", {}); }, "warn");
    r.appendChild(sel); r.appendChild(go); r.appendChild(stop); p.appendChild(r);

    var nb = el("input"); nb.type = "checkbox"; nb.style.transform = "scale(1.35)";
    var ncy = el("select"); [1, 2, 3, 4, 6, 8].forEach(function(n){ var o = el("option", "", n + (n === 1 ? " cycle" : " cycles")); o.value = n; ncy.appendChild(o); });
    var nctl = el("span"); nctl.style.display = "flex"; nctl.style.gap = ".6em"; nctl.style.alignItems = "center"; nctl.appendChild(ncy); nctl.appendChild(nb);
    var nrow = row(p, "Improve every night", "…", nctl), nsub = nrow.querySelector(".st-l span");
    nb.onchange = function(){ post("/selfdev/nightly", {enabled: nb.checked, cycles: +ncy.value}); };
    ncy.onchange = function(){ post("/selfdev/nightly", {enabled: nb.checked, cycles: +ncy.value}); };

    p.appendChild(el("b", "", "Waiting for your OK"));
    var wait = el("div", ""); wait.style.margin = ".4em 0 1em"; p.appendChild(wait);
    p.appendChild(el("b", "", "Latest results"));
    var pre = el("pre", "", "…"); p.appendChild(pre);

    function post(path, body){ return fetch(SD + path, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)}).then(function(x){ return x.json(); }).catch(function(){ return {}; }).then(function(d){ setTimeout(load, 900); return d; }); }
    function decide(it, ok){
      var what = it.kind === "pr" ? "the change \"" + it.title + "\"" : "this command:\n\n" + it.command;
      if (!confirm((ok ? "Approve " : "Reject ") + what + "?\n\nWhy it was held: " + (it.reasons || []).join("; "))) return;
      post("/selfdev/approve", {id: it.id, ok: ok}).then(function(d){ if (d && d.result) alert(String(d.result).slice(0, 1500)); });
    }
    function card(it){
      var c = el("div", ""); c.style.cssText = "border:1px solid var(--dk-line);border-radius:8px;padding:.6em .8em;margin:.4em 0";
      var title = it.kind === "pr" ? "🔧 " + esc(it.title) + (it.url ? " · <a href='" + esc(it.url) + "' target=_blank>view change</a>" : "") : "⌨ <code>" + esc(String(it.command).slice(0, 300)) + "</code>";
      c.appendChild(el("div", "", "<b>" + title + "</b><br><span style='opacity:.65;font-size:.9em'>" + esc((it.reasons || []).join("; ")) + " · " + esc(it.created) + "</span>"));
      var bar = el("div", ""); bar.style.cssText = "display:flex;gap:.5em;margin-top:.5em";
      bar.appendChild(btn("Approve", function(){ decide(it, true); }, "go"));
      bar.appendChild(btn("Reject", function(){ decide(it, false); }, "warn"));
      c.appendChild(bar);
      return c;
    }
    function load(){
      fetch(SD + "/selfdev/run", {cache: "no-store"}).then(function(x){ return x.json(); }).then(function(d){
        var s = d.running ? ["run", "WORKING", "A run is going right now on " + (d.brain || "the brain") + "."] : d.stopped ? ["", "STOPPED", "Switched off. Nothing runs until you press Run now."] : ["idle", "RESTING", "Ready. Brain: " + (d.brain || "not answering") + "."];
        st.innerHTML = "<b><i class='st-led " + s[0] + "'></i>" + s[1] + "</b><span>" + esc(s[2]) + "</span>";
        go.disabled = !!d.running; stop.disabled = !!d.stopped && !d.running;
        var n = d.nightly || {};
        if (document.activeElement !== nb) nb.checked = !!n.enabled;
        if (document.activeElement !== ncy) ncy.value = n.cycles || 3;
        nsub.textContent = "From " + (d.night_start || "2:37") + " to " + (d.night_end || "6:30") + ", once MONOLITH has been idle a while. Model tonight: " +
          (d.night_model ? d.night_model + " (" + d.night_model_gb + " GB, the most capable one that fits)" : "none found") + ". Your daytime model comes back before morning.";
        wait.innerHTML = "";
        (d.waiting || []).forEach(function(it){ wait.appendChild(card(it)); });
        if (!(d.waiting || []).length) wait.appendChild(el("div", "st-sub", "Nothing waiting. Changes that touch security or money stop here for you."));
        var h = String(d.history || "").split("\n").filter(Boolean).slice(-6).map(function(l){ return l.length > 260 ? l.slice(0, 260) + "…" : l; });
        pre.textContent = h.join("\n\n") || "No runs yet.";
      }).catch(function(){ st.innerHTML = "<b><i class='st-led'></i>CAN'T REACH MONOLITH</b><span>The self-improvement service on port 8831 did not answer.</span>"; go.disabled = stop.disabled = true; });
    }
    load(); TIMER = setInterval(load, 5000);
  }});

  monoSettingsAdd({id: "about", order: 90, icon: "⬛", name: "ABOUT", render: function(p){
    var t = (document.getElementById("logo") || {}).title || "MONOLITH";
    head(p, "ABOUT", t.split("·").slice(0, 3).join("·").trim());
    row(p, "What's in this version", "Release notes and credits.", btn("Open", function(){ close(); if (window.aboutOpen) aboutOpen(); }));
    row(p, "Where settings are kept", "In this browser. Another browser or profile starts with the defaults.", null);
  }});

  function build(){
    M = el("div", "mbg"); M.id = "setm";
    M.innerHTML = "<div class='mwin' role='dialog' aria-label='Settings'><div class='st-head'><b>⚙ SETTINGS</b><span>MONOLITH</span>" +
      "<button type='button' style='margin-left:auto' id='set-x' title='close (Esc)'>✕</button></div><div class='st-body'><div class='st-nav'></div><div class='st-pane'></div></div></div>";
    M.addEventListener("click", function(e){ if (e.target === M) close(); });
    document.body.appendChild(M);
    M.querySelector("#set-x").onclick = close;
    nav();
  }
  function nav(){
    var n = M.querySelector(".st-nav"); n.innerHTML = "";
    SECTIONS.forEach(function(s){ var b = el("button", s.id === CUR ? "act" : "", "<span>" + s.icon + "</span><span>" + esc(s.name) + "</span>"); b.type = "button"; b.onclick = function(){ show(s.id); }; n.appendChild(b); });
  }
  function show(id){
    if (TIMER) { clearInterval(TIMER); TIMER = null; }
    CUR = id; nav();
    var p = M.querySelector(".st-pane"); p.innerHTML = ""; p.scrollTop = 0;
    var s = SECTIONS.filter(function(x){ return x.id === id; })[0]; if (s) s.render(p);
  }
  function open(id){ if (!M) build(); M.classList.add("open"); show(id || CUR || SECTIONS[0].id); }
  function close(){ if (TIMER) { clearInterval(TIMER); TIMER = null; } if (M) M.classList.remove("open"); }
  window.monoSettingsOpen = open;
  addEventListener("keydown", function(e){
    if (e.key === "Escape" && M && M.classList.contains("open")) { close(); }
    else if (e.key === "," && (e.ctrlKey || e.metaKey)) { e.preventDefault(); open(); }
  });
  function gear(){
    if (document.getElementById("set-gear")) return;
    var t = document.querySelector('.topbar button[onclick="themeOpen()"]'); if (!t) return setTimeout(gear, 800);
    var g = el("button", "relb", "⚙"); g.id = "set-gear"; g.type = "button"; g.title = "settings (Ctrl+,)"; g.onclick = function(){ open(); };
    t.after(g);
  }
  apply();
  document.readyState === "loading" ? addEventListener("DOMContentLoaded", gear) : gear();
})();

/* ---------- TOP BAR (Phase 2): locked WEATHER box + scrolling ticker ---------- */
(function(){
  if (window.__monoTicker) return; window.__monoTicker = 1;
  var SD = "http://127.0.0.1:8831";
  var get = function(k, d){ return window.monoSet ? monoSet.get(k, d) : d; };
  var D = {wx: null, quotes: null, news: null, otd: null, sys: null, online: navigator.onLine, natI: 0};
  var NATION = [["New York", 40.71, -74.01], ["Chicago", 41.88, -87.63], ["Miami", 25.76, -80.19], ["Dallas", 32.78, -96.8], ["Denver", 39.74, -104.99], ["Seattle", 47.61, -122.33], ["Los Angeles", 34.05, -118.24]];
  var ZONES = [["New York", "America/New_York"], ["London", "Europe/London"], ["Paris", "Europe/Paris"], ["Dubai", "Asia/Dubai"], ["Mumbai", "Asia/Kolkata"], ["Tokyo", "Asia/Tokyo"], ["Sydney", "Australia/Sydney"], ["UTC", "UTC"]];
  var NICE = {"^GSPC": "S&P 500", "^IXIC": "NASDAQ", "^DJI": "DOW", "BTC-USD": "BTC", "ETH-USD": "ETH"};
  var FACTS = ["A day on Venus is longer than its year.", "Honey found in ancient Egyptian tombs was still edible.", "Octopuses have three hearts and blue blood.",
    "Light from the Sun takes about 8 minutes to reach Earth.", "The first computer bug on record was a real moth, found in 1947.", "Bananas are berries; strawberries are not.",
    "Sharks are older than trees.", "A bolt of lightning is about five times hotter than the surface of the Sun.", "The Eiffel Tower grows about 15 cm taller in summer heat.",
    "There are more possible chess games than atoms in the observable universe.", "Wombat droppings are cube-shaped.", "The word 'robot' comes from a 1920 Czech play.",
    "Saturn would float in water, if you could find a tub big enough.", "The first hard drive, in 1956, held about 5 megabytes and weighed over a ton.",
    "Hot water can freeze faster than cold water under some conditions (the Mpemba effect).", "A group of flamingos is called a flamboyance."];
  function esc(s){ return String(s == null ? "" : s).replace(/[&<>"]/g, function(c){ return {"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]; }); }
  function icon(c){ return c === 0 ? "☀" : c <= 2 ? "⛅" : c === 3 ? "☁" : c <= 48 ? "🌫" : c <= 57 ? "🌦" : c <= 67 ? "🌧" : c <= 77 ? "🌨" : c <= 82 ? "🌧" : c <= 86 ? "🌨" : "⛈"; }
  function J(url, ms){ var c = new AbortController(); setTimeout(function(){ c.abort(); }, ms || 9000); return fetch(url, {signal: c.signal, cache: "no-store"}).then(function(r){ if (!r.ok) throw new Error(r.status); return r.json(); }); }
  function unit(){ return get("ticker.unit", "F"); }

  var css = document.createElement("style");
  css.textContent =
    "#mt-wx{flex:0 0 auto;display:flex;align-items:center;gap:.7em;height:34px;padding:0 .9em;border:var(--bw,1px) solid var(--dk-line);border-left:2px solid var(--dk-acc);border-radius:calc(4px*var(--rk,1));white-space:nowrap;" +
    "background:color-mix(in srgb,var(--dk-bg) 86%,var(--dk-acc) 5%);max-width:38vw;overflow:hidden}" +
    "#mt-wx .lab{color:var(--dk-acc);letter-spacing:.2em;font-weight:700;font-size:.85em}#mt-wx .now{font-weight:700}#mt-wx .dim{opacity:.6}#mt-wx .ic{font-size:1.25em;line-height:1}" +
    "#mt-wx .day{opacity:.85;padding-left:.7em;border-left:1px solid var(--dk-line)}#mt-wx .nat{display:inline-flex;gap:.6em;align-items:center;transition:opacity .35s}" +
    "#mt-wx button{margin:0;padding:.15em .6em;font-size:.82em;letter-spacing:.12em;border-color:var(--dk-acc);color:var(--dk-acc);background:transparent}" +
    "#mt-wx button:hover{background:var(--dk-acc);color:var(--dk-bg)}#mt-wx .ed{all:unset;cursor:pointer;opacity:.5}#mt-wx .ed:hover{opacity:1;color:var(--dk-acc)}" +
    "#mt-tick{flex:1 1 0;min-width:0;height:34px;overflow:hidden;position:relative;display:flex;align-items:center;" +
    "}#mt-tick::before,#mt-tick::after{content:'';position:absolute;top:0;bottom:0;width:36px;z-index:1;pointer-events:none}#mt-tick::before{left:0;background:linear-gradient(90deg,var(--dk-bg),transparent)}#mt-tick::after{right:0;background:linear-gradient(270deg,var(--dk-bg),transparent)}" +
    "#mt-track{display:inline-flex;align-items:center;white-space:nowrap;will-change:transform}" +
    "" +
    "#mt-track .seg{display:inline-flex;align-items:center;gap:1.1em;padding-right:2.2em}" +
    "#mt-track .tag{font-size:.78em;font-weight:700;letter-spacing:.2em;padding:.15em .55em;border-radius:calc(3px*var(--rk,1));color:var(--dk-bg);background:var(--dk-acc)}" +
    "#mt-track .tag.off{background:#ffb020}#mt-track .it{display:inline-flex;gap:.45em;align-items:baseline}#mt-track .k{opacity:.6}#mt-track .v{font-weight:700}" +
    "#mt-track .up{color:#3cff7a}#mt-track .dn{color:#ff5f6d}#mt-track a{color:inherit;text-decoration:none}#mt-track a:hover{color:var(--dk-acc);text-decoration:underline}" +
    "#mt-track .sep{opacity:.3}" +
    "@media (prefers-reduced-motion:reduce){#mt-tick{overflow-x:auto}}" +
    "#setm .tk-city{display:flex;gap:.5em;align-items:center;flex:0 0 auto;justify-content:flex-end}#setm .tk-city button{margin:0}#setm .tk-city input{flex:0 1 220px}#setm .tk-res{display:flex;flex-direction:column;gap:3px;margin-top:.5em}" +
    "#setm .tk-res button{margin:0;text-align:left}#setm .tk-z{display:flex;flex-wrap:wrap;gap:.3em .9em;max-width:330px;justify-content:flex-end}#setm .tk-z label{display:inline-flex;gap:.35em;align-items:center;cursor:pointer}" +
    "#setm .tk-z input{flex:0 0 auto}";
  document.head.appendChild(css);

  var WX, TK, TR;
  function mount(){
    var tb = document.querySelector(".topbar"), after = tb && (tb.querySelector(".howrap") || tb.querySelector("#set-gear"));
    if (!after) return setTimeout(mount, 800);
    WX = document.createElement("div"); WX.id = "mt-wx";
    TK = document.createElement("div"); TK.id = "mt-tick"; TK.innerHTML = "<div id='mt-track'></div>"; TR = TK.firstChild;
    after.after(WX); WX.after(TK);
    WX.addEventListener("click", function(e){ if (e.target.closest("[data-city]")) window.monoSettingsOpen && monoSettingsOpen("ticker"); });
    applyVis(); refreshAll(); paintWx(); paintTick();
    TK.addEventListener('mouseenter', function(){ HOVER = true; }); TK.addEventListener('mouseleave', function(){ HOVER = false; });
    if (!(window.matchMedia && matchMedia('(prefers-reduced-motion:reduce)').matches)) requestAnimationFrame(frame);
    setInterval(tickClock, 1000);
    setInterval(function(){ if (!get("ticker.city", null) && D.wx && D.wx.nat) { D.natI++; paintWx(true); } }, 4500);
    setInterval(refreshAll, 120000);
    addEventListener("online", function(){ D.online = true; refreshAll(); }); addEventListener("offline", function(){ D.online = false; paintWx(); paintTick(); loadSys(); });
    document.addEventListener("mono-settings", function(e){ if (String(e.detail.key).indexOf("ticker.") === 0) { applyVis(); if (/city|unit|symbols/.test(e.detail.key)) { D.wxAt = 0; D.qAt = 0; refreshAll(); } paintWx(); paintTick.force = 1; paintTick(); } });
  }
  function applyVis(){ if (!WX) return; WX.style.display = get("ticker.weather", true) ? "" : "none"; TK.style.visibility = get("ticker.on", true) ? "" : "hidden"; }

  /* ----- data ----- */
  function loadWx(){
    var city = get("ticker.city", null), u = unit() === "C" ? "celsius" : "fahrenheit";
    var pts = city ? [[city.name, city.lat, city.lon]] : NATION;
    var url = "https://api.open-meteo.com/v1/forecast?latitude=" + pts.map(function(p){ return p[1]; }).join(",") + "&longitude=" + pts.map(function(p){ return p[2]; }).join(",") +
      "&current=temperature_2m,weather_code&daily=temperature_2m_max,temperature_2m_min,weather_code&forecast_days=3&timezone=auto&temperature_unit=" + u;
    return J(url).then(function(d){
      var arr = Array.isArray(d) ? d : [d];
      var rows = arr.map(function(x, i){ return {name: pts[i][0], t: Math.round(x.current.temperature_2m), c: x.current.weather_code,
        days: x.daily.time.map(function(t, k){ return {d: t, hi: Math.round(x.daily.temperature_2m_max[k]), lo: Math.round(x.daily.temperature_2m_min[k]), c: x.daily.weather_code[k]}; })}; });
      D.wx = {nat: !city, rows: rows, at: Date.now(), unit: unit()}; D.wxAt = Date.now(); D.online = true;
      try { localStorage.setItem("mono-wx", JSON.stringify(D.wx)); } catch(e) {}
    });
  }
  function loadQuotes(){ return J(SD + "/ticker/quotes?s=" + encodeURIComponent(get("ticker.symbols", "^GSPC,^IXIC,NVDA,BTC-USD")), 20000).then(function(d){ var ok = (d.quotes || []).filter(function(q){ return q.price != null; }); if (ok.length) { D.quotes = ok; D.qAt = Date.now(); } }); }
  function loadNews(){ var since = Math.floor(Date.now() / 1000) - 86400;
    return J("https://hn.algolia.com/api/v1/search?query=AI&tags=story&hitsPerPage=10&numericFilters=" + encodeURIComponent("created_at_i>" + since + ",points>40")).then(function(d){
      D.news = (d.hits || []).filter(function(h){ return h.title; }).slice(0, 6).map(function(h){ return {t: h.title, u: "https://news.ycombinator.com/item?id=" + h.objectID, p: h.points}; }); D.nAt = Date.now(); }); }
  function loadOtd(){ return J(SD + "/ticker/onthisday", 15000).then(function(d){ if ((d.events || []).length) { D.otd = d.events; D.oAt = Date.now(); } }); }
  function loadSys(){ return J("/api", 5000).then(function(d){ D.sys = d.extra || null; if (!D.online) paintTick(); }).catch(function(){}); }
  function refreshAll(){
    var now = Date.now(), jobs = [];
    if (!D.wx) { try { D.wx = JSON.parse(localStorage.getItem("mono-wx") || "null"); } catch(e) {} }
    if (navigator.onLine) {
      if (!D.wxAt || now - D.wxAt > 15 * 60000) jobs.push(loadWx());
      if (!D.qAt || now - D.qAt > 110000) jobs.push(loadQuotes());
      if (!D.nAt || now - D.nAt > 15 * 60000) jobs.push(loadNews());
      if (!D.oAt || now - D.oAt > 3 * 3600000) jobs.push(loadOtd());
    }
    jobs.push(loadSys());
    var fails = 0;
    Promise.all(jobs.map(function(j){ return j.catch(function(){ fails++; }); })).then(function(){
      if (!navigator.onLine || (jobs.length > 2 && fails >= jobs.length - 1)) D.online = false; else if (jobs.length > 1) D.online = true;
      paintWx(); paintTick();
    });
  }

  /* ----- weather box (locked, never scrolls) ----- */
  function dayName(s){ return ["SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT"][new Date(s + "T12:00:00").getDay()]; }
  function paintWx(rotOnly){
    if (!WX) return;
    var w = D.wx, city = get("ticker.city", null), h = "<span class='lab'>WEATHER ›</span>";
    if (!w || !w.rows || !w.rows.length) { WX.innerHTML = h + "<span class='dim'>" + (navigator.onLine ? "loading…" : "offline") + "</span>" + (city ? "" : "<button type='button' data-city='1'>SET CITY</button>"); return; }
    var stale = !D.online ? " <span class='dim'>· offline, last known</span>" : "";
    if (w.nat) {
      var r = w.rows[D.natI % w.rows.length];
      var inner = "<span class='dim'>U.S.</span><span class='now'>" + esc(r.name) + "</span><span class='ic'>" + icon(r.c) + "</span><span class='now'>" + r.t + "°</span><span class='dim'>" + r.days[0].hi + "° / " + r.days[0].lo + "°</span>";
      var nat = WX.querySelector(".nat");
      if (rotOnly && nat) { nat.style.opacity = 0; setTimeout(function(){ nat.innerHTML = inner; nat.style.opacity = 1; }, 350); return; }
      WX.innerHTML = h + "<span class='nat'>" + inner + "</span>" + stale + "<button type='button' data-city='1' title='show your own city instead'>SET CITY</button>";
    } else {
      var c = w.rows[0];
      WX.innerHTML = h + "<span class='now'>" + esc(c.name) + "</span><span class='ic'>" + icon(c.c) + "</span><span class='now'>" + c.t + "°" + esc(w.unit || unit()) + "</span><span class='dim'>H " + c.days[0].hi + "° · L " + c.days[0].lo + "°</span>" +
        c.days.slice(1).map(function(d){ return "<span class='day'>" + dayName(d.d) + " " + icon(d.c) + " " + d.hi + "°/" + d.lo + "°</span>"; }).join("") + stale +
        "<button type='button' class='ed' data-city='1' title='change city'>✎</button>";
    }
  }

  /* ----- ticker ----- */
  function seg(tag, items, off){ if (!items.length) return ""; return "<span class='seg'><span class='tag" + (off ? " off" : "") + "'>" + tag + "</span>" + items.join("<span class='sep'>◆</span>") + "</span>"; }
  function clockHtml(){
    var on = get("ticker.zones", ["New York", "London", "Tokyo"]);
    return ZONES.filter(function(z){ return on.indexOf(z[0]) >= 0; }).map(function(z){ return "<span class='it'><span class='k'>" + z[0] + "</span><span class='v' data-tz='" + z[1] + "'>" + fmt(z[1]) + "</span></span>"; });
  }
  function fmt(tz){ try { return new Date().toLocaleTimeString("en-US", {timeZone: tz, hour: "numeric", minute: "2-digit"}); } catch(e) { return "--:--"; } }
  function tickClock(force){ if (!TR || (force !== true && new Date().getSeconds() > 1)) return; var n = TR.querySelectorAll("[data-tz]"); for (var i = 0; i < n.length; i++) n[i].textContent = fmt(n[i].getAttribute("data-tz")); }
  function gb(n){ return (n / 1e9).toFixed(n > 2e10 ? 0 : 1) + " GB"; }
  function paintTick(){
    if (!TR) return;
    var online = D.online, parts = [];
    if (get("ticker.clocks", true)) parts.push(seg("WORLD CLOCK", clockHtml()));
    if (online) {
      if (get("ticker.markets", true) && D.quotes) parts.push(seg("MARKETS", D.quotes.map(function(q){
        var up = (q.pct || 0) >= 0, p = q.price >= 1000 ? q.price.toLocaleString("en-US", {maximumFractionDigits: 0}) : q.price.toFixed(2);
        return "<span class='it' title='" + esc(q.name) + "'><span class='k'>" + esc(NICE[q.s] || q.s) + "</span><span class='v'>" + p + "</span>" + (q.pct == null ? "" : "<span class='" + (up ? "up" : "dn") + "'>" + (up ? "▲" : "▼") + " " + Math.abs(q.pct).toFixed(2) + "%</span>") + "</span>"; })));
      if (get("ticker.news", true) && D.news) parts.push(seg("AI NEWS", D.news.map(function(n){ return "<span class='it'><a href='" + esc(n.u) + "' target='_blank' rel='noopener'>" + esc(n.t) + "</a></span>"; })));
      if (get("ticker.otd", true) && D.otd) { var k = Math.floor(Date.now() / 600000) % D.otd.length, ev = []; for (var i = 0; i < 4; i++) ev.push(D.otd[(k + i) % D.otd.length]);
        parts.push(seg("ON THIS DAY", ev.map(function(e){ return "<span class='it'><span class='k'>" + esc(e.year) + "</span><span>" + esc(e.text) + "</span></span>"; }))); }
    }
    if (!online || get("ticker.offlineAlways", false)) {
      var s = D.sys, items = [];
      if (s && s.sys) { var y = s.sys;
        items.push("<span class='it'><span class='k'>CPU</span><span class='v'>" + Math.round(y.cpu_pct) + "%</span></span>");
        items.push("<span class='it'><span class='k'>RAM</span><span class='v'>" + gb(y.ram_used) + " / " + gb(y.ram_total) + "</span></span>");
        if (y.gpu) items.push("<span class='it'><span class='k'>GPU</span><span class='v'>" + esc(y.gpu.temp) + "°C · " + esc(y.gpu.util) + "%</span></span>");
        items.push("<span class='it'><span class='k'>DISK FREE</span><span class='v'>" + gb(s.disk_free) + "</span></span>");
        items.push("<span class='it'><span class='k'>MODELS LOADED</span><span class='v'>" + ((y.loaded || []).length || "none") + "</span></span>"); }
      parts.push(seg(online ? "SYSTEM" : "OFFLINE · SYSTEM", items, !online));
      if (s && s.shelf != null) parts.push(seg("LIBRARY", ["<span class='it'><span class='k'>OFFLINE SHELF</span><span class='v'>" + s.shelf + " collections · " + gb(s.shelf_bytes) + "</span></span>"], !online));
      var f0 = Math.floor(Date.now() / 600000) % FACTS.length;
      parts.push(seg("FACTOIDS", [0, 1, 2].map(function(i){ return "<span class='it'>" + esc(FACTS[(f0 + i) % FACTS.length]) + "</span>"; }), !online));
    }
    var html = parts.join("");
    if (html === paintTick.last) return; paintTick.last = html;
    if (!TR.firstChild || paintTick.force) { paintTick.force = 0; PEND = null; setTrack(html); } else PEND = html;
  }
  /* smooth loop: the strip is moved frame by frame, and new data only swaps in at the loop point, so it never jumps */
  var OFF = 0, HALF = 0, PEND = null, LASTT = 0, HOVER = false;
  function setTrack(html){ TR.innerHTML = html; var n = Math.max(1, Math.ceil(TK.clientWidth / (TR.scrollWidth || 1))), one = ""; for (var i = 0; i < n; i++) one += html; TR.innerHTML = one + one; HALF = TR.scrollWidth / 2; if (OFF >= HALF) OFF = 0; tickClock(true); }
  function frame(t){
    requestAnimationFrame(frame);
    var dt = Math.min(100, t - (LASTT || t)); LASTT = t;
    if (HOVER || !HALF || !get("ticker.on", true)) return;
    OFF += ({slow: 35, normal: 60, fast: 100}[get("ticker.speed", "normal")] || 60) * dt / 1000;
    if (OFF >= HALF) { OFF -= HALF; if (PEND != null) { var h = PEND; PEND = null; setTrack(h); } }
    TR.style.transform = "translate3d(" + (-OFF).toFixed(1) + "px,0,0)";
  }

  /* ----- settings section ----- */
  function addSettings(){
    if (!window.monoSettingsAdd) return setTimeout(addSettings, 500);
    monoSettingsAdd({id: "ticker", order: 20, icon: "📡", name: "TOP BAR", render: function(p){
      function el(t, c, h){ var e = document.createElement(t); if (c) e.className = c; if (h != null) e.innerHTML = h; return e; }
      function row(title, sub, ctl){ var r = el("div", "st-row"); r.appendChild(el("div", "st-l", "<b>" + esc(title) + "</b><span>" + esc(sub) + "</span>")); if (ctl) r.appendChild(ctl); p.appendChild(r); return r; }
      function sw(key, def){ var b = el("button", "st-sw" + (get(key, def) ? " on" : "")); b.type = "button"; b.setAttribute("role", "switch"); b.onclick = function(){ var v = !get(key, def); monoSet.set(key, v); b.classList.toggle("on", v); }; return b; }
      function pick(key, def, opts){ var s = el("select"); opts.forEach(function(o){ var x = el("option", "", o[1]); x.value = o[0]; if (get(key, def) === o[0]) x.selected = true; s.appendChild(x); }); s.onchange = function(){ monoSet.set(key, s.value); }; return s; }
      p.appendChild(el("h3", "", "TOP BAR")); p.appendChild(el("p", "st-sub", "The WEATHER box and the scrolling ticker at the top of the screen."));
      /* weather */
      var city = get("ticker.city", null), box = el("div", "tk-city");
      var inp = el("input"); inp.placeholder = "type a city, e.g. San Diego"; inp.id = "tk-city-in";
      var find = el("button", "", "Find"); find.type = "button"; var res = el("div", "tk-res");
      box.appendChild(inp); box.appendChild(find);
      if (city) { var clr = el("button", "", "Back to nationwide"); clr.type = "button"; clr.onclick = function(){ monoSet.set("ticker.city", null); monoSettingsOpen("ticker"); }; box.appendChild(clr); }
      var wr = row("Weather city", city ? "Showing " + city.name + (city.region ? ", " + city.region : "") + "." : "No city set: showing a nationwide U.S. forecast.", box);
      wr.style.flexWrap = "wrap"; wr.appendChild(res); res.style.flexBasis = "100%";
      function search(){
        var q = inp.value.trim(); if (q.length < 2) return; res.innerHTML = "<span class='g'>searching…</span>";
        J("https://geocoding-api.open-meteo.com/v1/search?count=5&language=en&name=" + encodeURIComponent(q)).then(function(d){
          res.innerHTML = ""; var list = d.results || []; if (!list.length) { res.innerHTML = "<span class='g'>No city found with that name.</span>"; return; }
          list.forEach(function(c){ var b = el("button", "", esc(c.name + (c.admin1 ? ", " + c.admin1 : "") + " · " + (c.country || ""))); b.type = "button";
            b.onclick = function(){ monoSet.set("ticker.city", {name: c.name, region: c.admin1 || c.country || "", lat: c.latitude, lon: c.longitude}); monoSettingsOpen("ticker"); }; res.appendChild(b); });
        }).catch(function(){ res.innerHTML = "<span class='g'>Could not search right now (offline?).</span>"; });
      }
      find.onclick = search; inp.addEventListener("keydown", function(e){ if (e.key === "Enter") search(); });
      row("Temperature", "Fahrenheit or Celsius.", pick("ticker.unit", "F", [["F", "°F"], ["C", "°C"]]));
      row("Show WEATHER box", "The fixed box at the left of the bar.", sw("ticker.weather", true));
      /* ticker */
      row("Show ticker", "The scrolling strip. Hover over it to pause.", sw("ticker.on", true));
      row("Speed", "How fast it scrolls.", pick("ticker.speed", "normal", [["slow", "Slow"], ["normal", "Normal"], ["fast", "Fast"]]));
      var zs = el("div", "tk-z"), on = get("ticker.zones", ["New York", "London", "Tokyo"]);
      ZONES.forEach(function(z){ var l = el("label"), c = el("input"); c.type = "checkbox"; c.checked = on.indexOf(z[0]) >= 0;
        c.onchange = function(){ var cur = get("ticker.zones", ["New York", "London", "Tokyo"]).filter(function(x){ return x !== z[0]; }); if (c.checked) cur.push(z[0]); monoSet.set("ticker.zones", cur); };
        l.appendChild(c); l.appendChild(document.createTextNode(z[0])); zs.appendChild(l); });
      row("World clock", "Which cities to show.", sw("ticker.clocks", true)); row("Clock cities", "Tick the ones you want.", zs);
      row("Markets", "Stock and crypto prices (Yahoo Finance, may be delayed).", sw("ticker.markets", true));
      var sy = el("input"); sy.value = get("ticker.symbols", "^GSPC,^IXIC,NVDA,BTC-USD"); sy.style.flex = "0 1 300px"; sy.onchange = function(){ monoSet.set("ticker.symbols", sy.value.toUpperCase().replace(/\s+/g, "")); };
      row("Market symbols", "Yahoo symbols, comma-separated. ^GSPC is the S&P 500; BTC-USD is Bitcoin.", sy);
      row("AI news", "Top AI stories of the last day from Hacker News. Click a headline to open it.", sw("ticker.news", true));
      row("On this day", "History facts for today's date, from Wikipedia.", sw("ticker.otd", true));
      row("Offline items while online", "System stats, library and factoids normally show only when the internet is down.", sw("ticker.offlineAlways", false));
    }});
  }
  addSettings();
  document.readyState === "loading" ? addEventListener("DOMContentLoaded", mount) : mount();
})();

/* ---- themed scrollbars (design freeze): one look everywhere, follows the corner dial ---- */
(function(){if(window.__monoScroll)return;window.__monoScroll=1;var st=document.createElement('style');
st.textContent='*{scrollbar-width:thin;scrollbar-color:var(--dk-line,#3c3331) transparent}'+
'::-webkit-scrollbar{width:8px;height:8px}::-webkit-scrollbar-track{background:transparent}::-webkit-scrollbar-corner{background:transparent}'+
'::-webkit-scrollbar-thumb{background:var(--dk-line,#3c3331);border-radius:calc(4px*var(--rk,1))}'+
'::-webkit-scrollbar-thumb:hover{background:var(--dk-acc,#ff9058)}'+
'.tabs{scrollbar-width:none}';
document.head.appendChild(st)})();

/* ---- STYLE ENGINE (Phase 4): style and color scheme are separate. A style never moves information, it changes the look and feel. ---- */
(function(){
  if (window.__monoStyle) return; window.__monoStyle = 1;
  var root = document.documentElement, KEY = "style", DEF = "cyberpunk";
  var STYLES = {
    cyberpunk: {name: "Cyberpunk", vars: {}},
    minimal: {name: "Minimalist", vars: {"--rk": "1.5", "--bw": "1px", "--font": "Inter,'Helvetica Neue','Segoe UI',system-ui,sans-serif"}}
  };
  window.monoStyles = STYLES;
  window.monoStyleAdd = function(id, def, css){ STYLES[id] = def; if (css) sheet.textContent += css; apply(); };
  function get(){ var id = window.monoSet ? monoSet.get(KEY, DEF) : DEF; return STYLES[id] ? id : DEF; }
  function idOf(name){ for (var k in STYLES) if (STYLES[k].name === name) return k; return null; }
  function probe(){
    var b = getComputedStyle(document.body), s = root.style;
    function col(sel, prop, fb){ var e = document.querySelector(sel); return e ? getComputedStyle(e)[prop] : fb; }
    s.setProperty("--st-bg", b.backgroundColor); s.setProperty("--st-txt", b.color);
    s.setProperty("--st-panel", col(".box", "backgroundColor", b.backgroundColor));
    s.setProperty("--st-line", col(".box", "borderTopColor", "#444"));
    s.setProperty("--st-acc", col(".frame .edge", "backgroundColor", getComputedStyle(root).getPropertyValue("--dk-acc") || "#ff9058"));
  }
  var SET = [];
  function apply(){
    var id = get(), st = STYLES[id];
    SET.forEach(function(k){ root.style.removeProperty(k); }); SET = [];
    root.removeAttribute("data-style"); probe();
    root.setAttribute("data-style", id);
    for (var k in st.vars) { root.style.setProperty(k, st.vars[k]); SET.push(k); }
    mark();
  }
  function mark(){
    var cur = get();
    [].forEach.call(document.querySelectorAll(".st-chip[data-style]"), function(c){
      var name = c.getAttribute("data-style"), id = idOf(name);
      c.classList.toggle("cur", id === cur); c.classList.toggle("soon", !id);
      c.title = id ? (id === cur ? "Current style" : "Switch to " + name) : name + " arrives in Phase 5";
      c.innerHTML = "<i></i>" + name + (id === cur ? " · current" : (id ? "" : " · soon"));
    });
  }
  window.monoStyleMark = mark;
  document.addEventListener("click", function(e){
    var c = e.target.closest && e.target.closest(".st-chip[data-style]"); if (!c) return;
    var id = idOf(c.getAttribute("data-style")); if (!id || !window.monoSet) return;
    monoSet.set(KEY, id); apply();
  });
  document.addEventListener("mono-settings", function(e){ if (e.detail && e.detail.key === KEY) apply(); });

  var M = "html[data-style=minimal] ";
  var sheet = document.createElement("style"); sheet.id = "mono-style-css";
  sheet.textContent =
    ".st-chip[data-style]{cursor:pointer}.st-chip.soon{opacity:.45;cursor:default}.st-chip[data-style]:not(.soon):not(.cur):hover{border-color:var(--dk-acc)}" +
    /* ===== MINIMALIST: digital + smooth. Flat planes, hairlines, one accent, no glow. ===== */
    M + "*," + M + "*::before," + M + "*::after{text-shadow:none!important;box-shadow:none!important}" +
    M + "body," + M + "button," + M + "input," + M + "select," + M + "textarea{font-family:var(--font)!important;font-variant-numeric:tabular-nums;letter-spacing:0!important}" +
    M + "h3," + M + ".t1," + M + ".mhead{letter-spacing:.01em!important;font-weight:600}" +
    M + ".box," + M + ".sc," + M + ".tile," + M + ".dial," + M + ".gz," + M + ".ledm," + M + ".epill{background-image:none!important;background-color:var(--st-panel)!important;border-color:var(--st-line)!important}" +
    M + ".frame{border-color:var(--st-line)!important}" + M + ".frame .edge{display:none!important}" +
    M + "button," + M + ".tab," + M + ".relb," + M + ".hokey{background-image:none!important}" +
    M + "button:focus-visible{outline:2px solid var(--st-acc);outline-offset:2px}" +
    M + "#mono-dock," + M + ".topbar{background-image:none!important;backdrop-filter:none!important}" + M + "#mono-dock{background-color:var(--st-panel)!important;border:1px solid var(--st-line)!important}" +
    M + "#mono-dock::before," + M + "#mono-dock::after{display:none!important}" +
    M + ".st-grid-on body::after,html[data-style=minimal].st-grid-on body::after{content:'';position:fixed;inset:0;z-index:9400;pointer-events:none;background-image:linear-gradient(to bottom,color-mix(in srgb,var(--st-acc) 22%,transparent) 1px,transparent 1px),linear-gradient(to right,color-mix(in srgb,var(--st-acc) 10%,transparent) 1px,transparent 1px);background-size:100% 8px,80px 100%}" +
    /* ===== CYBERPUNK hidden gem: type NEO for a signal glitch ===== */
    "@keyframes st-neo{0%{opacity:0;transform:translateY(-100%)}15%{opacity:.9}100%{opacity:0;transform:translateY(100%)}}" +
    "@keyframes st-jit{0%,100%{filter:none;transform:none}20%{filter:hue-rotate(40deg) saturate(1.6);transform:translateX(2px)}40%{filter:hue-rotate(-30deg);transform:translateX(-3px)}60%{filter:saturate(2);transform:translateX(1px)}}" +
    "html[data-style=cyberpunk].st-neo body{animation:st-jit .5s steps(2) 2}" +
    "html[data-style=cyberpunk].st-neo body::after{content:'';position:fixed;inset:0;z-index:9400;pointer-events:none;background:repeating-linear-gradient(to bottom,transparent 0 3px,rgba(0,240,255,.10) 3px 4px),linear-gradient(to bottom,transparent,rgba(0,240,255,.25),transparent);animation:st-neo 1.1s linear 1}";
  document.head.appendChild(sheet);

  /* hidden gems */
  var buf = "";
  document.addEventListener("keydown", function(e){
    var t = e.target, typing = t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.isContentEditable);
    if (get() === "minimal" && e.key === "Alt") root.classList.add("st-grid-on");
    if (typing || e.key.length !== 1) return;
    buf = (buf + e.key.toLowerCase()).slice(-3);
    if (buf === "neo" && get() === "cyberpunk") { root.classList.add("st-neo"); setTimeout(function(){ root.classList.remove("st-neo"); }, 1200); }
  });
  document.addEventListener("keyup", function(e){ if (e.key === "Alt") root.classList.remove("st-grid-on"); });
  window.addEventListener("blur", function(){ root.classList.remove("st-grid-on"); });

  if (document.body) apply(); else document.addEventListener("DOMContentLoaded", apply);
  setTimeout(apply, 1500);
})();
