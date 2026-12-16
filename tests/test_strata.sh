#!/usr/bin/env bash
# Engine boost: the gate's routing (off / on / auto), passthrough, streaming, one engine on the card at a time,
# fallback when PolyStrata fails, the race, and which model files PolyStrata takes. Fake engines, no GPU, no network.
set -u
cd "$(dirname "$0")/.."
T=$(mktemp -d); export HOME="$T" MONO_DATA="$T/monolith" MONOLITH_STRATA_APP="$T/nostrata"
pass=0; fail=0
ok() { if eval "$2"; then pass=$((pass+1)); else fail=$((fail+1)); echo "FAIL: $1"; fi; }
free_port() { python3 -c 'import socket;s=socket.socket();s.bind(("127.0.0.1",0));print(s.getsockname()[1])'; }
PG=$(free_port); PL=$(free_port); PS=$(free_port)
export MONOLITH_GATE_PORT=$PG MONOLITH_ENGINE_PORT=$PL
mkdir -p "$T/.config/monolith" "$MONO_DATA/state" "$T/m"
echo "MONOLITH_PORT=$PG" > "$T/.config/monolith/monolith.env"
Q="$T/m/Qwen4-35B-A3B-UD-Q8_K_XL-00001-of-00002.gguf"; G="$T/m/gemma-4-31B-it-Q8_0.gguf"
printf '[*]\nctx-size = 65536\n[monolith-high]\nmodel = %s\n[monolith-low]\nmodel = %s\n' "$Q" "$G" > "$T/.config/monolith/models.ini"
cat > "$T/fake.py" <<'PY'
import json, sys, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
name, port, delay, answer, log = sys.argv[1], int(sys.argv[2]), float(sys.argv[3]), sys.argv[4], sys.argv[5]
class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a): pass
    def rec(self, what): open(log, "a").write(what + "\n")
    def j(self, obj, code=200):
        b = json.dumps(obj).encode(); self.send_response(code); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        self.rec("GET " + self.path)
        if self.path.startswith(("/models", "/v1/models")): return self.j({"data": [{"id": "monolith-high", "status": {"value": "loaded"}}]})
        return self.j({"engine": name, "path": self.path})
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0); body = json.loads(self.rfile.read(n) or b"{}")
        self.rec("POST " + self.path + " " + str(body.get("model")))
        if self.path.startswith("/unload") or self.path == "/models/unload": return self.j({"status": "unloaded"})
        if answer == "VRAMERR" and not body.get("stream"):
            return self.j({"error": {"message": "not enough VRAM to grow the attention cache to 16384 rows", "type": "server_error"}})
        if not body.get("stream"): return self.j({"choices": [{"message": {"content": name}}], "engine": name})
        self.send_response(200); self.send_header("Content-Type", "text/event-stream"); self.send_header("Transfer-Encoding", "chunked"); self.end_headers()
        def send(obj):
            b = ("data: " + json.dumps(obj) + "\n\n").encode(); self.wfile.write(b"%x\r\n%s\r\n" % (len(b), b)); self.wfile.flush()
        if answer == "VRAMERR":
            send({"choices": [{"delta": {"role": "assistant"}}]})
            send({"error": {"message": "not enough VRAM to grow the attention cache to 16384 rows"}})
            b = b"data: [DONE]\n\n"; self.wfile.write(b"%x\r\n%s\r\n0\r\n\r\n" % (len(b), b)); self.wfile.flush(); return
        time.sleep(delay * 3)
        words = (answer + " " + name).split()
        for w in words:
            send({"choices": [{"delta": {"content": w + " "}}]}); time.sleep(delay)
        send({"choices": [], "usage": {"prompt_tokens": 3000, "completion_tokens": len(words)}})
        b = b"data: [DONE]\n\n"; self.wfile.write(b"%x\r\n%s\r\n0\r\n\r\n" % (len(b), b)); self.wfile.flush()
ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
PY
python3 "$T/fake.py" llama $PL 0.03 "391 the boat went out" "$T/llama.log" & FL=$!
python3 "$T/fake.py" strata $PS 0.005 "391 the boat went out" "$T/strata.log" & FS=$!
cat > "$MONO_DATA/state/strata.json" <<EOF
{"models": {"monolith-high": {"port": $PS, "ready": true, "config": "x", "family": "qwen4"}}}
EOF
setmode() { echo "{\"mode\": \"$1\"}" > "$T/.config/monolith/strata.json"; touch -d "+$2 seconds" "$T/.config/monolith/strata.json"; }
setmode off 1
python3 tools/monolith-strata gate > "$T/gate.log" 2>&1 & FG=$!
for i in $(seq 50); do curl -s -o /dev/null "http://127.0.0.1:$PG/health" && break; sleep 0.2; done
ask() {  # model, [images] -> which engine answered (header) and the text
  local img=""; [ "${2:-}" = img ] && img=',{"type":"image_url","image_url":{"url":"data:x"}}'
  curl -s -D "$T/h" "http://127.0.0.1:$PG/v1/chat/completions" -H 'Content-Type: application/json' \
    -d "{\"model\":\"$1\",\"stream\":true,\"messages\":[{\"role\":\"user\",\"content\":[{\"type\":\"text\",\"text\":\"hi\"}$img]}]}" > "$T/body"
  grep -i '^x-monolith-engine' "$T/h" | awk '{print $2}' | tr -d '\r'
}
ok "off: everything goes to llama.cpp" '[ "$(ask monolith-high)" = llama ]'
ok "streaming arrives whole through the gate" 'grep -q "\[DONE\]" "$T/body" && [ "$(grep -c "data:" "$T/body")" -ge 6 ]'
ok "other routes pass straight through" 'curl -s "http://127.0.0.1:$PG/props?x=1" | grep -q "\"engine\": \"llama\""'
setmode on 2
ok "on: a slot PolyStrata serves goes to it" '[ "$(ask monolith-high)" = strata ]'
ok "on: a slot it cannot serve stays on llama.cpp" '[ "$(ask monolith-low)" = llama ]'
ok "on: images stay on llama.cpp" '[ "$(ask monolith-high img)" = llama ]'
before=$(grep -c "^POST /unload" "$T/strata.log")
ask monolith-high >/dev/null; ask monolith-low >/dev/null
ok "switching to llama.cpp first unloads PolyStrata (one engine on the card)" '[ "$(grep -c "^POST /unload" "$T/strata.log")" -gt "$before" ]'
setmode auto 3
ok "auto with no race: llama.cpp" '[ "$(ask monolith-high)" = llama ]'
FPR=$(python3 -c "
import importlib.machinery as m,importlib.util as u
l=m.SourceFileLoader('s','tools/monolith-strata');s=u.spec_from_loader('s',l);x=u.module_from_spec(s);l.exec_module(x);print(x.fingerprint('monolith-high'))")
racejson() { python3 - "$MONO_DATA/state/strata.json" "$1" "$2" <<'PY'
import json, sys, time
p, fp, w = sys.argv[1:]; st = json.load(open(p))
st["races"] = {"monolith-high": {"at": time.time(), "fingerprint": fp, "winner": w, "why": "test"}}
json.dump(st, open(p, "w"))
PY
}
racejson "$FPR" strata
ok "auto after a race PolyStrata won: PolyStrata" '[ "$(ask monolith-high)" = strata ]'
racejson "$FPR" llama
ok "auto after a race llama.cpp won: llama.cpp" '[ "$(ask monolith-high)" = llama ]'
racejson "other-hardware" strata
ok "auto ignores a race from other hardware or engines" '[ "$(ask monolith-high)" = llama ]'
setmode on 4
kill $FS; wait $FS 2>/dev/null
ok "PolyStrata down: llama.cpp answers instead (no failed turn)" '[ "$(ask monolith-high)" = llama ] && grep -q llama "$T/body"'
ok "the fallback is counted" 'sleep 6; python3 -c "import json;assert json.load(open(\"$MONO_DATA/state/strata-gate.json\"))[\"fallbacks\"]>=1"'
python3 "$T/fake.py" strata $PS 0.005 "391 the boat went out" "$T/strata.log" & FS=$!; sleep 0.5
python3 - <<PY
import json,time;p="$MONO_DATA/state/strata.json";st=json.load(open(p));st.pop("races",None);json.dump(st,open(p,"w"))
PY
setmode auto 5
R=$(python3 tools/monolith-strata race monolith-high)
ok "the race measures both engines" 'echo "$R" | grep -q "\"prefill\"" && echo "$R" | grep -q "\"decode\""'
ok "the faster engine with right answers wins" 'echo "$R" | grep -q "\"winner\": \"strata\""'
ok "after its win, auto sends the slot to PolyStrata" '[ "$(ask monolith-high)" = strata ]'
kill $FS; wait $FS 2>/dev/null
python3 "$T/fake.py" strata $PS 0.005 "392 wrong" "$T/strata.log" & FS=$!; sleep 0.5
R=$(python3 tools/monolith-strata race monolith-high)
ok "a fast engine with a wrong answer loses" 'echo "$R" | grep -q "\"winner\": \"llama\"" && echo "$R" | grep -q wrong'
ok "auto-race waits while the brain is in use" 'python3 tools/monolith-strata auto-race | grep -q "racing waits"'
plan() { python3 -c "
import importlib.machinery as m,importlib.util as u
l=m.SourceFileLoader('s','tools/monolith-strata');s=u.spec_from_loader('s',l);x=u.module_from_spec(s);l.exec_module(x);print(x.plan_for('$1'))"; }
ok "Unsloth's Qwen4 tier is used in place (--gguf-dir)" 'plan "$Q" | grep -q "gguf-dir.*UD-Q8_K_XL"'
ok "another Qwen4 build goes in as a custom GGUF" 'plan "$T/m/Qwen4-35B-A3B-Uncensored-Q8_0-00001-of-00002.gguf" | grep -q custom-gguf'
ok "Inkling 2 Mini is recognised" 'plan "$T/m/Inkling-2-Mini-UD-Q8_K_XL.gguf" | grep -q inkling'
ok "models PolyStrata does not run stay on llama.cpp" '[ "$(plan "$G")" = None ]'
ok "status lists every slot and what can serve it" 'python3 tools/monolith-strata status | python3 -c "import json,sys;d=json.load(sys.stdin);assert d[\"slots\"][\"monolith-high\"][\"polystrata\"] and not d[\"slots\"][\"monolith-low\"][\"polystrata\"]"'
ok "the brain moves behind the gate only while it is on" 'grep -q "gate-on" bin/monolith-brain && grep -q "MONOLITH_ENGINE_PORT:-18081" bin/monolith-brain && sh -n bin/monolith-brain'
FIT=$(python3 - "$T" <<'PY'
import importlib.machinery as m, importlib.util as u, json, sys
T = sys.argv[1]
l = m.SourceFileLoader("s", "tools/monolith-strata"); sp = u.spec_from_loader("s", l); s = u.module_from_spec(sp); l.exec_module(s)
p = T + "/fit.json"
json.dump({"args": ["--foo"]}, open(p, "w"))
s.nvidia = lambda: "NVIDIA GeForce RTX 3050, 595.112.07, 6144 MiB"
a = s.fit_card(p); b = s.fit_card(p)
json.dump({"args": []}, open(p + "2", "w"))
s.nvidia = lambda: "Tesla V100S-PCIE-32GB, 595.112.07, 32768 MiB\nTesla V100S-PCIE-32GB, 595.112.07, 32768 MiB"
c = s.fit_card(p + "2")
d = json.load(open(p))
print(a == {"reserve": 1800, "mtp": False}, b, c, d["args"], d["mtp"])
e = s.fit_card(p); f = json.load(open(p))
open(T + "/fit-big", "w").write("%s %s %s" % (e == {"reserve": None, "mtp": True}, f["args"], "mtp" in f))
PY
)
ok "when the V100s arrive, the small-card limits come off again (MTP back)" '[ "$(cat "$T/fit-big")" = "True ['"'"'--foo'"'"'] False" ]'
ok "a small card keeps room for long prompts (once, big cards untouched)" '[ "$FIT" = "True None None ['"'"'--foo'"'"', '"'"'--vram-reserve-mib'"'"', '"'"'1800'"'"'] False" ]'
ok "the add-on manager has the switch" 'python3 -m py_compile tools/monolith-addons && grep -q "strata on|off|auto" tools/monolith-addons'
ok "the dashboard has the panel" 'grep -q "ENGINE BOOST" dashboard/monolith-dashboard.py && python3 -m py_compile dashboard/monolith-dashboard.py'
# 8.4: PolyStrata out of card memory, reported inside a normal 200 reply
setmode on 6; kill $FS; wait $FS 2>/dev/null
python3 "$T/fake.py" strata $PS 0.005 "VRAMERR" "$T/strata.log" & FS=$!; sleep 0.5
LONG=$(python3 -c "print('long chat ' * 3000)")
askl() { curl -s -D "$T/h" "http://127.0.0.1:$PG/v1/chat/completions" -H 'Content-Type: application/json' \
  -d "{\"model\":\"monolith-high\",\"stream\":$1,\"messages\":[{\"role\":\"user\",\"content\":\"$2\"}]}" > "$T/body"
  grep -i '^x-monolith-engine' "$T/h" | awk '{print $2}' | tr -d '\r'; }
ok "a card-memory error inside a streamed 200 reply falls back to llama.cpp" '[ "$(askl true "$LONG")" = llama ] && grep -q llama "$T/body" && ! grep -q VRAM "$T/body"'
ok "the same inside a plain JSON 200 reply" '[ "$(askl false "$LONG x")" = llama ] && grep -q "\"engine\": \"llama\"" "$T/body"'
ok "the gate remembers how long a chat this card fits" 'python3 -c "import json;c=json.load(open(\"$MONO_DATA/state/strata-caps.json\"));assert 20000<c[\"monolith-high\"]<30000"'
kill $FS; wait $FS 2>/dev/null
python3 "$T/fake.py" strata $PS 0.005 "391 the boat went out" "$T/strata.log" & FS=$!; sleep 0.5
ok "long chats then go straight to llama.cpp" '[ "$(askl true "$LONG")" = llama ]'
ok "short chats keep the faster engine" '[ "$(askl true hi)" = strata ] && grep -q "\[DONE\]" "$T/body"'
kill $FS; wait $FS 2>/dev/null
python3 "$T/fake.py" strata $PS 0.005 "VRAMERR" "$T/strata.log" & FS=$!; sleep 0.5
ok "a short chat that hits a busy card falls back without teaching a limit" '[ "$(askl true hi)" = llama ] && python3 -c "import json;c=json.load(open(\"$MONO_DATA/state/strata-caps.json\"));assert c[\"monolith-high\"]>20000"'
# 8.5: the outside brain
PO=$(free_port); python3 "$T/fake.py" outside $PO 0.005 "outside answer" "$T/outside.log" & FO=$!; sleep 0.5
echo "sk-test" > "$T/key"
ok "an outside brain is set from the command line (key kept in its own file)" 'python3 tools/monolith-strata outside "http://127.0.0.1:$PO/v1" big-model "$T/key" | grep -q big-model && [ "$(stat -c %a "$T/key")" = 600 ] && ! grep -q sk-test "$T/.config/monolith/outside.json"'
ok "monolith-outside goes to the outside brain under its own model name" '[ "$(ask monolith-outside)" = outside ] && grep -q "POST /v1/chat/completions big-model" "$T/outside.log"'
ok "the model list shows monolith-outside" 'curl -s "http://127.0.0.1:$PG/v1/models" | grep -q monolith-outside'
kill $FL; wait $FL 2>/dev/null
ok "without backup, a dead local brain is an error, not the outside" '[ "$(ask monolith-low)" != outside ]'
python3 tools/monolith-strata outside "http://127.0.0.1:$PO/v1" big-model "$T/key" backup >/dev/null
ok "with backup, the outside brain answers when the local one cannot" '[ "$(ask monolith-low)" = outside ] && grep -q outside "$T/body"'
ok "outside off removes it" 'python3 tools/monolith-strata outside off >/dev/null && ! curl -s "http://127.0.0.1:$PG/v1/models" | grep -q monolith-outside'
kill $FO 2>/dev/null
kill $FG $FL $FS 2>/dev/null; wait 2>/dev/null
rm -rf "$T"
echo "strata: $pass passed, $fail failed"; [ $fail -eq 0 ]
