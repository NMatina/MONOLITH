#!/usr/bin/env bash
# monolith-bakeoff: the checks grade answers right, the run finishes and writes a report. Fake model, no network.
set -u
cd "$(dirname "$0")/.."
T=$(mktemp -d); export HOME="$T" MONO_DATA="$T/monolith"
pass=0; fail=0
ok() { if eval "$2"; then pass=$((pass+1)); else fail=$((fail+1)); echo "FAIL: $1"; fi; }
P=$(python3 -c 'import socket;s=socket.socket();s.bind(("127.0.0.1",0));print(s.getsockname()[1])')
mkdir -p "$T/.config/monolith"; echo "MONOLITH_PORT=$P" > "$T/.config/monolith/monolith.env"
cat > "$T/fake.py" <<'PY'
import json, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
A = {"charter": "1230", "17%": "408", "youngest": "Cruz", "gold": "Au",
     "is_prime": "```python\ndef is_prime(n):\n    return n > 1 and all(n % d for d in range(2, int(n**0.5) + 1))\n```",
     "JSON": '{"name": "monolith", "port": 8080}'}
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        b = json.dumps({"data": [{"id": "monolith-high"}, {"id": "monolith-apocalypse"}]}).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_POST(self):
        d = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/unload"):
            open(sys.argv[2], "a").write(d["model"] + "\n"); b = b"{}"
        else:
            q = d["messages"][0]["content"]
            ans = next((v for k, v in A.items() if k in q), "no idea")
            if d["model"] == "monolith-dumb": ans = "no idea"
            b = json.dumps({"choices": [{"message": {"content": ans}}], "usage": {"completion_tokens": 10}}).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
PY
python3 "$T/fake.py" $P "$T/unloads" & F=$!; sleep 0.5
OUT=$(python3 tools/monolith-bakeoff --quick 2>&1)
ok "with no names it tests the filled slots (not APOCALYPSE)" 'echo "$OUT" | grep -q "== monolith-high" && ! echo "$OUT" | grep -q "== monolith-apocalypse"'
ok "right answers score, including code that is run" 'echo "$OUT" | grep -qE "monolith-high +6/6"'
OUT2=$(python3 tools/monolith-bakeoff --quick monolith-high monolith-dumb 2>&1)
ok "a wrong model scores low and ranks last" 'echo "$OUT2" | tail -2 | head -1 | grep -qE "monolith-dumb +0/6"'
ok "the report is saved" 'ls "$MONO_DATA/state/bakeoff/"*.json >/dev/null 2>&1'
ok "local brains are unloaded after" 'grep -q monolith-high "$T/unloads"'
kill $F 2>/dev/null; wait 2>/dev/null; rm -rf "$T"
echo "bakeoff: $pass passed, $fail failed"; [ $fail -eq 0 ]
