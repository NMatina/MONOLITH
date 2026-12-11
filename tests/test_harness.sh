#!/usr/bin/env bash
# Harness manager: plugin switches reach the DSH profile, and the brain address appears only while its plugin is on.
set -uo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
H="$ROOT/harness/monolith-harness"
export HOME="$T/home"
PASS=0; FAIL=0
check() { if eval "$2"; then echo "PASS  $1"; PASS=$((PASS+1)); else echo "FAIL  $1"; FAIL=$((FAIL+1)); fi; }

P="$HOME/.dsh/profiles/web"; mkdir -p "$P" "$HOME/.config/monolith"
printf 'MONOLITH_ALIAS="qwen4"\nMONOLITH_PORT=18080\nMONOLITH_CTX=32768\n' > "$HOME/.config/monolith/monolith.env"
python3 - "$ROOT/harness/plugins.json" "$P/package.json" <<'EOF'
import json, sys
cat = json.load(open(sys.argv[1]))
deps = {p["package"]: "1.0.0" for p in cat["plugins"]}
json.dump({"name": "dsh-profile-web", "dependencies": dict(deps, **{"someone-elses-plugin": "1.0.0"}),
           "dsh": {"profile": {"bundles": ["@deepseek-ai/dsh-base", "@deepseek-ai/dsh-web-app", "someone-elses-plugin"]}}},
          open(sys.argv[2], "w"))
EOF
printf '# your patch layer\n[]\n' > "$P/cordis.patch.yml"
bundles() { python3 -c 'import json,sys;print(" ".join(json.load(open(sys.argv[1]))["dsh"]["profile"]["bundles"]))' "$P/package.json"; }

"$H" apply >/dev/null
check "all 12 plugins on by default" '[ "$(bundles | wc -w)" = 15 ]'
check "a plugin you added yourself is kept" 'bundles | grep -q someone-elses-plugin'
check "the brain (through the measuring relay) and context are written" 'grep -q "baseURL: http://127.0.0.1:18079/v1" "$P/cordis.patch.yml" && grep -q "contextWindow: 32768" "$P/cordis.patch.yml"'
check "the empty-list marker is gone once there are entries" '! grep -q "^\[\]" "$P/cordis.patch.yml"'
"$H" set rewriter off >/dev/null
check "switching one plugin off removes only that one" '! bundles | grep -q dsh-prompt-rewriter && [ "$(bundles | wc -w)" = 14 ]'
"$H" set qwen off >/dev/null
check "no brain rows while the Qwen plugin is off" '! grep -q "id: qwen38" "$P/cordis.patch.yml"'
check "MONOLITH Hands is wired in as an MCP server" 'grep -q "id: monolith-hands" "$P/cordis.patch.yml" && grep -q "monolith-agent.py\", mcp" "$P/cordis.patch.yml"'
"$H" set all on >/dev/null
check "all on brings everything back" '[ "$(bundles | wc -w)" = 15 ] && grep -q "id: qwen38" "$P/cordis.patch.yml"'
check "the managed block appears once" '[ "$(grep -c ">>> MONOLITH managed" "$P/cordis.patch.yml")" = 1 ]'
"$H" set harness off >/dev/null
check "the harness switch is saved" '"$H" state | grep -q "\"enabled\": false"'
check "unknown plugins are refused" '! "$H" set nosuch on 2>/dev/null'

"$H" rate dsh-pet up "nice one" >/dev/null 2>&1
check "your thumbs and note are saved" 'grep -q "nice one" "$HOME/monolith/state/harness/ratings.json"'
check "bad extension names are refused" '! "$H" add "x;rm -rf ~" 2>/dev/null'
export ADD_OUT; ADD_OUT=$("$H" add dsh-ops 2>&1 || true)
check "built-in plugins can't be added twice" 'printf "%s" "$ADD_OUT" | grep -q "built-in"'
python3 - "$H" "$HOME" <<'PY'
import importlib.machinery, importlib.util, json, os, sys
os.environ["HOME"] = sys.argv[2]
loader = importlib.machinery.SourceFileLoader("mh", sys.argv[1])
spec = importlib.util.spec_from_loader("mh", loader); m = importlib.util.module_from_spec(spec); loader.exec_module(m)
body = lambda n: json.dumps({"tools": [{"name": "x" * n}], "messages": [{"role": "system", "content": "s" * 400}]}).encode()
m.record_overhead("http://127.0.0.1:9", body(4000), ["a", "b"])
m.record_overhead("http://127.0.0.1:9", body(8000), ["a", "b", "c"])
c = json.load(open(m.COSTS))
sys.exit(0 if c["plugin"].get("c") == 1000 and c["current"] > 2000 else 1)
PY
check "the relay prices a plugin from two measurements" '[ $? = 0 ]'

echo; echo "passed $PASS, failed $FAIL"
[ "$FAIL" = 0 ]
