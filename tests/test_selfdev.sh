#!/usr/bin/env bash
# End-to-end checks for selfdev v2 + agent in a throwaway sandbox (fake brain, fake repo, fake models).
set -u
M=$(cd "$(dirname "$0")/.." && pwd)
T=/tmp/mono-e2e; rm -rf $T; mkdir -p $T/home
export HOME=$T/home MONO_DATA=$T/home/monolith MONOLITH_BRAIN_URL=http://127.0.0.1:19080 SELFDEV_PORT=19831 \
       MONOLITH_AGENT_PORT=19832 MONOLITH_SELFDEV_URL=http://127.0.0.1:19831 MONOLITH_NIGHT_MAX_GB=50 \
       MONOLITH_CONFIG_DIR=$T/home/.config/monolith MONOLITH_OWNER=Tester
PASS=0; FAIL=0
t() { if eval "$2"; then echo "PASS  $1"; PASS=$((PASS+1)); else echo "FAIL  $1"; FAIL=$((FAIL+1)); fi; }

# --- fake repo: main + a branch that touches a password and one that does not
R=$MONO_DATA/repo; mkdir -p $R/dashboard && cd $R && git init -q -b main && git config user.email t@t && git config user.name t
echo "print('hi')" > dashboard/monolith-dashboard.py && git add -A && git commit -qm init
git checkout -q -b selfdev/risky && echo "password = input()" >> dashboard/monolith-dashboard.py && git commit -qam risky
git checkout -q main && git checkout -q -b selfdev/safe && echo "x = 1  # tokens per second" >> dashboard/monolith-dashboard.py && git commit -qam safe
git checkout -q main
cd /tmp

# --- fake models: sizes via sparse files
mkdir -p $HOME/models/small $HOME/models/big/x $HOME/models/huge $MONOLITH_CONFIG_DIR/models
truncate -s 20G $HOME/models/small/a.gguf
truncate -s 15G $HOME/models/big/x/m-00001-of-00002.gguf; truncate -s 15G $HOME/models/big/x/m-00002-of-00002.gguf
truncate -s 80G $HOME/models/huge/h.gguf
printf 'MONOLITH_MODEL="$HOME/models/small"\nMONOLITH_RANK=60\n' > $MONOLITH_CONFIG_DIR/models/small.env
printf 'MONOLITH_MODEL="$HOME/models/big/x"\nMONOLITH_RANK=90\n' > $MONOLITH_CONFIG_DIR/models/big.env
printf 'MONOLITH_MODEL="$HOME/models/huge"\nMONOLITH_RANK=99\n' > $MONOLITH_CONFIG_DIR/models/huge.env
printf 'MONOLITH_MODEL="$HOME/models/missing"\nMONOLITH_RANK=100\n' > $MONOLITH_CONFIG_DIR/models/missing.env

PY="import sys; sys.argv=['x']; sys.path.insert(0,'$M/selfdev'); import importlib.util as u; s=u.spec_from_file_location('sd','$M/selfdev/monolith-selfdev.py'); sd=u.module_from_spec(s); s.loader.exec_module(sd)"
cd $R
t "gate holds a password change" "python3 -c \"$PY; r=sd.gate_check('main...selfdev/risky'); print(r); assert r\" "
t "gate lets a harmless change through" "python3 -c \"$PY; r=sd.gate_check('main...selfdev/safe'); print(r); assert not r\" "
cd /tmp
t "night picks the most capable model that fits (big, 30 GB)" "python3 -c \"$PY; b=sd.biggest_profile(); print(b); assert b['name']=='big' and b['gb']==32.2\" "
t "split model sizes add up and missing models are skipped" "python3 -c \"$PY; p={x['name']:x for x in sd.profiles()}; assert p['missing']['ok'] is False and p['huge']['gb']>80\" "
t "nightly switch saves" "python3 -c \"$PY; sd.nightly_set(True, 4); n=sd.nightly(); assert n=={'enabled':True,'cycles':4}\" "
t "approve runs a held command" "python3 -c \"$PY; i=sd.approval_add({'kind':'command','command':'echo approved-ok','reasons':['x']}); out=sd.approval_decide(i, True); assert 'approved-ok' in out, out\" "
t "reject does not run it" "python3 -c \"$PY; i=sd.approval_add({'kind':'command','command':'touch $T/should-not-exist','reasons':['x']}); sd.approval_decide(i, False); import os; assert not os.path.exists('$T/should-not-exist')\" "

# --- fake brain: OpenAI chat with tool calls (status, then finish)
cat > $T/fakebrain.py <<'EOF'
import json, http.server
N = {"n": 0}
class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _j(self, o):
        b = json.dumps(o).encode(); self.send_response(200); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        if self.path == "/v1/models": return self._j({"data": [{"id": "fake-brain"}]})
        if self.path == "/health": return self._j({"status": "ok"})
        if self.path == "/slots": return self._j([{"is_processing": False}])
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        msgs = body["messages"]; N["n"] += 1
        assert msgs[0]["role"] == "system" and "Tester" in msgs[1]["content"] + msgs[0]["content"]
        tools = [t["function"]["name"] for t in body["tools"]]; assert "status" in tools and "finish" in tools
        if not any(m["role"] == "tool" for m in msgs):
            call = {"id": "c1", "type": "function", "function": {"name": "status", "arguments": "{}"}}
        else:
            tm = [m for m in msgs if m["role"] == "tool"][0]; assert tm["tool_call_id"] == "c1"
            call = {"id": "c2", "type": "function", "function": {"name": "finish", "arguments": json.dumps({"summary": "fake cycle done"})}}
        self._j({"choices": [{"message": {"role": "assistant", "content": "", "tool_calls": [call]}}]})
http.server.ThreadingHTTPServer(("127.0.0.1", 19080), H).serve_forever()
EOF
python3 $T/fakebrain.py & FB=$!
sleep 1
cd $R
t "a full cycle runs against an OpenAI-style brain (tool call ids round-trip)" "python3 $M/selfdev/monolith-selfdev.py loop --cycles 1 >/dev/null 2>&1; grep -q 'fake cycle done' $MONO_DATA/state/selfdev/history.md"
cd /tmp

# --- services: selfdev + agent, held command end to end
python3 $M/selfdev/monolith-selfdev.py serve >/dev/null 2>&1 & SD=$!
python3 $M/agent/monolith-agent.py serve >/dev/null 2>&1 & AG=$!
sleep 1.5
AT=$(cat $MONO_DATA/state/agent/token)
H=$(curl -s -X POST 127.0.0.1:19832/run_command -H "Authorization: Bearer $AT" -H 'Content-Type: application/json' -d '{"command":"sudo echo hi"}')
echo "      agent said: $H"
t "agent holds a sudo command for approval" "echo '$H' | grep -q 'HELD FOR' "
RUN=$(curl -s 127.0.0.1:19831/selfdev/run -H 'Origin: http://127.0.0.1:8820')
t "dashboard sees it waiting, plus nightly + tonight's model" "echo '$RUN' | python3 -c \"import json,sys; d=json.load(sys.stdin); assert d['waiting'][0]['command']=='sudo echo hi' and d['nightly']['enabled'] and d['night_model']=='big' and d['brain']=='fake-brain'\" "
t "nightly switch needs the dashboard origin" "[ \"\$(curl -s -o /dev/null -w '%{http_code}' -X POST 127.0.0.1:19831/selfdev/nightly -d '{}')\" = 403 ]"
t "nightly switch works from the dashboard" "curl -s -X POST 127.0.0.1:19831/selfdev/nightly -H 'Origin: http://127.0.0.1:8820' -H 'Content-Type: application/json' -d '{\"enabled\":false}' | grep -q '\"enabled\": false'"
t "dock UI is served (falls back to the installed copy)" "curl -s 127.0.0.1:19831/ui/mono-dock.js | head -c 400 | grep -q MONOLITH"
kill $SD $AG $FB 2>/dev/null
echo; echo "passed $PASS, failed $FAIL"
[ "$FAIL" = 0 ]
