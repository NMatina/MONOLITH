#!/usr/bin/env bash
# MONOLITH engines: the image door, swapping what sits behind it, fallback, the agent's draw_image, Open WebUI's link.
# Fake ComfyUI and a fake OpenAI-style image API; no GPU, no network.
set -u
cd "$(dirname "$0")/.."
T=$(mktemp -d); export HOME="$T" MONO_DATA="$T/monolith"
pass=0; fail=0
ok() { if eval "$2"; then pass=$((pass+1)); else fail=$((fail+1)); echo "FAIL: $1"; fi; }
free_port() { python3 -c 'import socket;s=socket.socket();s.bind(("127.0.0.1",0));print(s.getsockname()[1])'; }
PE=$(free_port); PC=$(free_port); PA=$(free_port)
export MONOLITH_ENGINES_PORT=$PE MONOLITH_COMFY_URL="http://127.0.0.1:$PC" MONOLITH_COMFY_MODELS="$T/cm" \
       MONOLITH_PICTURES="$T/pics" MONOLITH_RECIPES="$T/recipes" MONOLITH_ENGINES_URL="http://127.0.0.1:$PE" \
       MONOLITH_PUBLIC_URL="http://monolith" MONOLITH_PORT=9
mkdir -p "$T/cm/x" "$T/pics" "$T/recipes" "$T/.config/monolith" "$MONO_DATA/state"
touch "$T/cm/x/model.safetensors"
cat > "$T/recipes/fake-pic.json" <<'EOF'
{"_monolith": {"name": "fake-pic", "needs": ["x/model.safetensors"], "about": "test", "family": "fake", "version": 2, "rank": 5,
               "defaults": {"steps": 4}},
 "1": {"class_type": "SaveImage", "inputs": {"text": "{{prompt}}", "filename_prefix": "{{prefix}}", "w": "{{width}}"}}}
EOF
cat > "$T/fakes.py" <<'PY'
import base64, json, os, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
kind, port, pics = sys.argv[1], int(sys.argv[2]), sys.argv[3]
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
jobs = {}
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def j(self, o, c=200):
        b = json.dumps(o).encode(); self.send_response(c); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        if self.path == "/system_stats": return self.j({"ok": 1})
        if self.path.startswith("/history/"):
            pid = self.path.split("/")[-1]; return self.j({pid: jobs[pid]} if pid in jobs else {})
        if self.path.endswith("/models"): return self.j({"data": [{"id": "api-model"}]})
        self.j({}, 404)
    def do_POST(self):
        b = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        if kind == "comfy" and self.path == "/prompt":
            g = b["prompt"]; prefix = g["1"]["inputs"]["filename_prefix"]
            os.makedirs(os.path.join(pics, os.path.dirname(prefix)), exist_ok=True)
            name = os.path.basename(prefix) + "_00001_.png"; open(os.path.join(pics, os.path.dirname(prefix), name), "wb").write(PNG)
            pid = "p%d" % len(jobs); jobs[pid] = {"status": {"status_str": "success"}, "outputs": {"1": {"images": [
                {"filename": name, "subfolder": os.path.dirname(prefix), "type": "output"}]}}}
            open(os.path.join(pics, "last-graph.json"), "w").write(json.dumps(g))
            return self.j({"prompt_id": pid})
        if kind == "api" and self.path.endswith("/images/generations"):
            return self.j({"data": [{"b64_json": base64.b64encode(PNG).decode()}] * int(b.get("n", 1))})
        self.j({}, 404)
ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
PY
python3 "$T/fakes.py" comfy $PC "$T/pics" & FC=$!
python3 "$T/fakes.py" api $PA "$T/pics" & FA=$!
python3 tools/monolith-engines serve > "$T/eng.log" 2>&1 & FE=$!
for i in $(seq 50); do curl -s -o /dev/null "http://127.0.0.1:$PE/health" && break; sleep 0.2; done
gen() { curl -s "http://127.0.0.1:$PE/v1/images/generations" -H 'Content-Type: application/json' -d "$1"; }
field() { python3 -c "import json,sys;d=json.load(sys.stdin);print(eval(sys.argv[1]))" "$1"; }
S=$(curl -s "http://127.0.0.1:$PE/engines")
ok "the image door lists its providers" 'echo "$S" | field "[p[\"name\"] for p in d[\"image\"][\"providers\"]]" | grep -q "openai-compatible"'
ok "auto picks the ready model" '[ "$(echo "$S" | field "d[\"image\"][\"using\"][\"model\"]")" = fake-pic ]'
R=$(gen '{"prompt":"a white sport fishing boat","size":"768x512"}')
ok "monolith-image draws with the selected engine" '[ "$(echo "$R" | field "d[\"monolith\"][\"provider\"]")" = comfyui ]'
ok "the picture comes back as a real PNG" 'echo "$R" | field "__import__(\"base64\").b64decode(d[\"data\"][0][\"b64_json\"])[:4]" | grep -q PNG'
ok "the prompt and size reach the system behind the door" 'grep -q "white sport fishing boat" "$T/pics/last-graph.json" && grep -q "\"w\": 768" "$T/pics/last-graph.json"'
ok "it gives a link chats can show" 'echo "$R" | field "d[\"monolith\"][\"urls\"][0]" | grep -q "^http://monolith/pictures/monolith/"'
U=$(gen '{"prompt":"x","response_format":"url"}' | field 'd["data"][0]["url"]')
ok "url answers are served by the door" 'curl -s "$U" | head -c 4 | grep -q PNG'
ok "files outside the pictures folder are refused" '[ "$(curl -s -o /dev/null -w "%{http_code}" "http://127.0.0.1:$PE/files/..%2F..%2Fetc%2Fpasswd")" = 404 ]'
ok "/v1/models lists the doors and every model" 'curl -s "http://127.0.0.1:$PE/v1/models" | grep -q "monolith-image" && curl -s "http://127.0.0.1:$PE/v1/models" | grep -q "comfyui/fake-pic"'
python3 tools/monolith-engines set image openai-compatible base_url "http://127.0.0.1:$PA/v1" >/dev/null
python3 tools/monolith-engines select image openai-compatible >/dev/null
ok "switching the door to another system needs nothing else" '[ "$(gen "{\"prompt\":\"x\"}" | field "d[\"monolith\"][\"provider\"]")" = openai-compatible ]'
ok "pictures from an API land in the same folder" 'ls "$T/pics/monolith/" | grep -q "_api_0.png"'
python3 tools/monolith-engines select image comfyui >/dev/null
kill $FC; wait $FC 2>/dev/null
F=$(gen '{"prompt":"x"}')
ok "the selected system down: another ready engine answers" '[ "$(echo "$F" | field "d[\"monolith\"][\"provider\"]")" = openai-compatible ] && echo "$F" | field "d[\"monolith\"][\"fell_back\"]" | grep -q comfyui'
ok "asking for one system by name never falls back" 'gen "{\"prompt\":\"x\",\"model\":\"comfyui/fake-pic\"}" | grep -q "\"error\""'
python3 tools/monolith-engines set image '*' fallback false >/dev/null
ok "fallback can be switched off" 'gen "{\"prompt\":\"x\"}" | grep -q "\"error\""'
python3 tools/monolith-engines set image '*' fallback true >/dev/null
python3 "$T/fakes.py" comfy $PC "$T/pics" & FC=$!; sleep 0.5
D=$(python3 agent/monolith-agent.py call draw_image '{"prompt":"a yellowtail jumping"}')
ok "the agent draws through the door" 'echo "$D" | grep -q "^drew 1 picture(s) with comfyui/fake-pic"'
ok "the agent gets a Markdown image to show" 'echo "$D" | grep -q "!\[picture\](http://monolith/pictures/monolith/"'
ok "picture_models shows the selection and every engine" 'python3 agent/monolith-agent.py call picture_models | grep -q "selected: comfyui / auto"'
cat > "$T/config.py" <<'EOF'
ENABLE_IMAGE_GENERATION = PersistentConfig("ENABLE_IMAGE_GENERATION", "image_generation.enable", False)
IMAGE_GENERATION_ENGINE = PersistentConfig("IMAGE_GENERATION_ENGINE", "image_generation.engine", "")
IMAGES_OPENAI_API_BASE_URL = PersistentConfig( "IMAGES_OPENAI_API_BASE_URL", "image_generation.openai.api_base_url", "")
IMAGES_OPENAI_API_KEY = PersistentConfig("IMAGES_OPENAI_API_KEY", "image_generation.openai.api_key", "")
IMAGE_GENERATION_MODEL = PersistentConfig("IMAGE_GENERATION_MODEL", "image_generation.model", "")
EOF
python3 -c "import sqlite3,json;d=sqlite3.connect('$T/webui.db');d.execute('create table config (id integer primary key, data text, version int)');d.execute('insert into config (data,version) values (?,0)',(json.dumps({'ui':{'x':1},'image_generation':{'engine':'comfyui'}}),));d.commit()"
link() { python3 - "$T" <<'PY'
import importlib.machinery as m, importlib.util as u, json, subprocess, sys
T = sys.argv[1]
l = m.SourceFileLoader("e", "tools/monolith-engines"); s = u.spec_from_loader("e", l); e = u.module_from_spec(s); l.exec_module(e)
p = subprocess.run([sys.executable, "-c", e.WEBUI_LINK], input=json.dumps({"base": "http://127.0.0.1:8836/v1", "config_py": T + "/config.py",
                   "db": T + "/webui.db"}), capture_output=True, text=True)
print(p.stdout.strip() or p.stderr)
PY
}
L1=$(link); L2=$(link)
ok "Open WebUI's image generation is pointed at the door" 'echo "$L1" | grep -q "\"changed\": true" && python3 -c "
import sqlite3,json;d=json.loads(sqlite3.connect(\"$T/webui.db\").execute(\"select data from config\").fetchone()[0])
g=d[\"image_generation\"];assert g[\"engine\"]==\"openai\" and g[\"openai\"][\"api_base_url\"].endswith(\":8836/v1\") and g[\"model\"]==\"monolith-image\" and g[\"enable\"] is True and d[\"ui\"]==dict(x=1)"'
ok "linking again changes nothing" 'echo "$L2" | grep -q "\"changed\": false"'
mkdir -p "$T/new" && cat > "$T/new/config.py" <<'EOF'
DEFAULT_CONFIG = {
    'image_generation.enable': ENABLE_IMAGE_GENERATION,
    'image_generation.engine': IMAGE_GENERATION_ENGINE,
    'image_generation.model': IMAGE_GENERATION_MODEL,
    'image_generation.size': IMAGE_SIZE,
    'image_generation.steps': IMAGE_STEPS,
    'image_generation.openai.api_base_url': IMAGES_OPENAI_API_BASE_URL,
    'image_generation.openai.api_key': IMAGES_OPENAI_API_KEY,
}
EOF
python3 -c "import sqlite3,json;d=sqlite3.connect('$T/new/webui.db');d.execute('create table config (key text primary key, value json not null, updated_at bigint)');d.execute('insert into config values (?,?,0)',('image_generation.engine',json.dumps('comfyui')));d.execute('insert into config values (?,?,0)',('ui.x',json.dumps(1)));d.commit()"
N1=$(T="$T/new" link)
ok "Open WebUI 0.14 (one row per setting) is pointed at the door too" 'echo "$N1" | grep -q "\"restart\": false" && python3 -c "
import sqlite3,json;d=dict((k,json.loads(str(v))) for k,v in sqlite3.connect(\"$T/new/webui.db\").execute(\"select key,value from config\"))
assert d[\"image_generation.engine\"]==\"openai\" and d[\"image_generation.openai.api_base_url\"].endswith(\":8836/v1\") and d[\"image_generation.enable\"] is True and d[\"image_generation.steps\"]==8 and d[\"ui.x\"]==1"'
ok "update respects self-update off" 'python3 tools/monolith-engines set image "*" update off >/dev/null && python3 tools/monolith-engines update | grep -q "updates off"'
ok "the shipped Z-Image recipe can install and update itself" 'python3 -c "
import json;m=json.load(open(\"studio/workflows/z-image-turbo.json\"))[\"_monolith\"];assert m[\"family\"]==\"z-image\" and len(m[\"download\"])==3"'
ok "the dashboard has the engines panel and the pictures route" 'grep -q "🧩 ENGINES" dashboard/monolith-dashboard.py && grep -q "/pictures/" dashboard/monolith-dashboard.py && python3 -m py_compile dashboard/monolith-dashboard.py'
ok "the base prompt sends picture requests to draw_image" 'grep -q "== PICTURES ==" prompts/base.md'
kill $FE $FC $FA 2>/dev/null; wait 2>/dev/null
rm -rf "$T"
echo "engines: $pass passed, $fail failed"; [ $fail -eq 0 ]
