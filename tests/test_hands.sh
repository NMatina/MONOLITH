#!/usr/bin/env bash
# MONOLITH Hands: permissions, staged changes, MCP, Open WebUI tool code. No network, no root.
set -u
cd "$(dirname "$0")/.."
T=$(mktemp -d); export HOME="$T" MONO_DATA="$T/monolith"; mkdir -p "$T/p"; echo "hello world" > "$T/p/a.txt"
pass=0; fail=0
ok() { if eval "$2"; then pass=$((pass+1)); else fail=$((fail+1)); echo "FAIL: $1"; fi; }
A="python3 agent/monolith-agent.py"
v() { python3 -c "
import importlib.machinery as m,importlib.util as u,sys
l=m.SourceFileLoader('a','agent/monolith-agent.py');s=u.spec_from_loader('a',l);a=u.module_from_spec(s);l.exec_module(a)
print(a.command_verdict(sys.argv[1])[0])" "$1"; }
ok "read-only commands run" '[ "$(v "cd ~/p && git status && ls -la | grep a")" = allow ]'
ok "git -C <repo> reads run" '[ "$(v "git -C ~/p rev-list --count HEAD")" = allow ]'
ok "git -C <repo> push asks" '[ "$(v "git -C ~/p push")" = ask ]'
ok "rm asks" '[ "$(v "rm a.txt")" = ask ]'
ok "writes ask" '[ "$(v "echo hi > x")" = ask ]'
ok "find -delete asks" '[ "$(v "find . -delete")" = ask ]'
ok "sudo asks" '[ "$(v "sudo ls")" = ask ]'
ok "mkfs never runs" '[ "$(v "mkfs.ext4 /dev/sda")" = deny ]'
ok "list_dir sees home" '$A call list_dir "{\"path\":\"~/p\"}" | grep -q a.txt'
ok "search finds by name" '$A call search_files "{\"name\":\"a.tx\",\"path\":\"~\"}" | grep -q a.txt'
ok "edit is held by default" '$A call edit_file "{\"path\":\"~/p/a.txt\",\"old\":\"world\",\"new\":\"there\"}" | grep -q HELD'
ok "edit not done before approval" 'grep -q world "$T/p/a.txt"'
ok "approved change applies" 'id=$(ls "$MONO_DATA/state/agent/pending" | head -1 | cut -d. -f1); $A apply "$id" | grep -q edited && grep -q there "$T/p/a.txt"'
mkdir -p "$T/.config/monolith"; echo '{"delete":"allow","move":"allow"}' > "$T/.config/monolith/hands.json"
ok "allowed move runs" '$A call move_path "{\"src\":\"~/p/a.txt\",\"dst\":\"~/b.txt\"}" | grep -q moved'
ok "delete goes to the Trash" '$A call delete_path "{\"path\":\"~/b.txt\"}" | grep -q Trash && [ -e "$T/.local/share/Trash/files/b.txt" ]'
ok "MCP lists every tool" '[ "$(printf "%s\n" "{\"jsonrpc\":\"2.0\",\"id\":1,\"method\":\"initialize\",\"params\":{}}" "{\"jsonrpc\":\"2.0\",\"id\":2,\"method\":\"tools/list\"}" | $A mcp | tail -1 | python3 -c "import sys,json;print(len(json.load(sys.stdin)[\"result\"][\"tools\"]))")" -ge 30 ]'
ok "Open WebUI tool code compiles" 'python3 -c "
import importlib.machinery as m,importlib.util as u
l=m.SourceFileLoader(\"a\",\"agent/monolith-agent.py\");s=u.spec_from_loader(\"a\",l);a=u.module_from_spec(s);l.exec_module(a);compile(a.owui_code(),\"t\",\"exec\")"'
ok "browser service compiles" 'python3 -m py_compile tools/monolith-browser'
ok "swarm roles ship" '[ "$(python3 tools/monolith-swarm roles | wc -l)" -ge 5 ]'
ok "swarm tools are in Hands" '[ "$($A tools | grep -c "^swarm_start")" = 1 ]'
ok "your own role overrides a shipped one" 'mkdir -p "$T/.agents/agents" && printf -- "---\nname: coder\ndescription: mine\ntools: read_file\n---\nhi\n" > "$T/.agents/agents/coder.md" && python3 tools/monolith-swarm roles | grep -q "^coder: mine"'
mkdir -p "$T/models/comfyui/diffusion_models" "$T/models/comfyui/text_encoders" "$T/models/comfyui/vae"
E="python3 tools/monolith-engines"; export MONOLITH_COMFY_MODELS="$T/models/comfyui"
ok "picture recipe shows not downloaded" '$E state | grep -A2 "\"id\": \"z-image-turbo\"" | grep -q "\"ready\": false"'
touch "$T/models/comfyui/diffusion_models/z_image_turbo_bf16.safetensors" "$T/models/comfyui/text_encoders/qwen_3_4b.safetensors" "$T/models/comfyui/vae/ae.safetensors"
ok "picture recipe ready once its files are there" '$E state | grep -A2 "\"id\": \"z-image-turbo\"" | grep -q "\"ready\": true"'
ok "draw_image explains when the image engine is off" 'MONOLITH_ENGINES_URL=http://127.0.0.1:9 $A call draw_image "{\"prompt\":\"x\"}" | grep -q "not answering"'
echo "passed $pass, failed $fail"; [ "$fail" = 0 ]
