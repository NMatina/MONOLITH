/* MONOLITH: green/red LED next to every model in Open WebUI's model chooser.
   Click the LED to load/unload that model (the rest of the row still picks the model).
   Installed as Open WebUI's /static/loader.js (copied from ~/monolith/repo/ui/owui-led.js; re-copy after Open WebUI updates). */
(function(){
  if (window.__owuiLed) return; window.__owuiLed = 1;
  var S = {loaded: {}, busy: {}, map: {}, tags: null, polling: null};
  var st = document.createElement("style");
  st.textContent =
    ".oled{flex:0 0 auto;width:9px;height:9px;border-radius:50%;margin-right:7px;cursor:pointer;display:inline-block;" +
    "background:#ff3b4a;box-shadow:0 0 4px #ff3b4a99;transition:transform .1s}" +
    ".oled:hover{transform:scale(1.45)}" +
    ".oled.on{background:#3cff7a;box-shadow:0 0 6px #3cff7a,0 0 11px #3cff7a77}" +
    ".oled.busy{background:#ffb020;box-shadow:0 0 7px #ffb020;animation:oledp .6s infinite}" +
    "@keyframes oledp{50%{opacity:.35}}";
  document.head.appendChild(st);

  function H(){ var t = ""; try { t = localStorage.token || ""; } catch(e) {} return {Authorization: "Bearer " + t}; }
  function j(url, body){
    var o = {headers: H(), cache: "no-store"};
    if (body) { o.method = "POST"; o.headers["Content-Type"] = "application/json"; o.body = JSON.stringify(body); }
    return fetch(url, o).then(function(r){ return r.text().then(function(t){ if (!r.ok) throw new Error(t || r.status); try { return JSON.parse(t); } catch(e) { return t; } }); });
  }

  function loadMap(){
    if (S.tags) return Promise.resolve();
    return Promise.all([j("/ollama/api/tags").catch(function(){ return {models: []}; }), j("/api/models").catch(function(){ return {data: []}; })]).then(function(r){
      S.tags = {}; (r[0].models || []).forEach(function(m){ S.tags[m.name] = 1; });
      (r[1].data || r[1] || []).forEach(function(m){
        var base = m.info && m.info.base_model_id;
        var target = S.tags[m.id] ? m.id : (base && S.tags[base] ? base : null);
        if (target) S.map[m.id] = target;
      });
    });
  }

  function poll(){
    return j("/ollama/api/ps").then(function(p){
      var m = {}; (p.models || []).forEach(function(x){ m[x.name] = 1; m[x.model] = 1; }); S.loaded = m; paint();
    }).catch(function(){});
  }

  function paint(){
    var opts = document.querySelectorAll('#model-selector-list [role="option"][data-value]');
    for (var i = 0; i < opts.length; i++) {
      var b = opts[i], id = b.getAttribute("data-value"), target = S.map[id];
      var led = b.querySelector(".oled");
      if (!target) { if (led) led.remove(); continue; }
      if (!led) {
        led = document.createElement("span"); led.className = "oled"; led.setAttribute("role", "switch");
        var label = b.querySelector("div.items-center.gap-2") || b.querySelector("div") || b;
        label.insertBefore(led, label.firstChild);
      }
      if (led.dataset.t !== target) led.dataset.t = target;
      var on = !!S.loaded[target], busy = !!S.busy[target];
      var cls = "oled" + (busy ? " busy" : (on ? " on" : ""));
      if (led.className !== cls) led.className = cls;
      led.title = busy ? S.busy[target] + " " + target : (on ? "LOADED - click to unload " + target : "UNLOADED - click to load " + target);
      led.setAttribute("aria-checked", on ? "true" : "false");
    }
  }

  function toggle(t){
    if (S.busy[t]) return;
    var unload = !!S.loaded[t];
    S.busy[t] = unload ? "UNLOADING" : "LOADING"; paint();
    var ka = unload ? 0 : -1;
    j("/ollama/api/generate", {model: t, keep_alive: ka, stream: false})
      .catch(function(){ return j("/ollama/api/embed", {model: t, input: unload ? "" : "x", keep_alive: ka}); })
      .catch(function(e){ console.warn("model toggle failed", t, e); })
      .then(function(){ delete S.busy[t]; return poll(); });
  }

  var queued = false;
  function onChange(){
    if (queued) return; queued = true;
    requestAnimationFrame(function(){
      queued = false;
      var open = !!document.getElementById("model-selector-list");
      if (open) {
        loadMap().then(function(){ paint(); if (!S.polling) { poll(); S.polling = setInterval(function(){ if (document.getElementById("model-selector-list")) poll(); }, 3000); } });
      } else if (S.polling) { clearInterval(S.polling); S.polling = null; }
    });
  }
  /* Catch LED clicks at the window, before Open WebUI's own row handlers see them (so the row is not selected). */
  ["pointerdown", "pointerup", "mousedown", "mouseup", "click", "touchstart", "touchend", "keydown"].forEach(function(ev){
    window.addEventListener(ev, function(e){
      var l = e.target && e.target.closest ? e.target.closest(".oled") : null;
      if (!l) return;
      e.preventDefault(); e.stopPropagation(); e.stopImmediatePropagation();
      if ((ev === "pointerdown" || (ev === "touchstart" && !window.PointerEvent)) && l.dataset.t) toggle(l.dataset.t);
    }, true);
  });
  new MutationObserver(onChange).observe(document.documentElement, {childList: true, subtree: true});
  onChange();
})();
