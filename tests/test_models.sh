#!/usr/bin/env bash
# Models tab: slots reach the brain (router file), DSH (MONOLITH provider) and the launcher; paths are guarded.
set -uo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
T=$(mktemp -d); trap 'rm -rf "$T"' EXIT
export HOME="$T/home" MONO_HOME="$T/home" PATH="$T/bin:$PATH"
export MONOLITH_FAKE_HW='{"gpus":[{"name":"V100S","vram_gb":32},{"name":"V100S","vram_gb":32}],"vram_gb":64,"ram_gb":64,"cores":12}'
M="$ROOT/tools/monolith-models"
PASS=0; FAIL=0
check() { if eval "$2"; then echo "PASS  $1"; PASS=$((PASS+1)); else echo "FAIL  $1"; FAIL=$((FAIL+1)); fi; }

mkdir -p "$T/bin" "$HOME/.config/monolith" "$HOME/models/big/Q6" "$HOME/models/small" "$HOME/.dsh/profiles/web"
printf '#!/bin/sh\nexit 1\n' > "$T/bin/sudo"; chmod +x "$T/bin/sudo"   # no real service restarts in tests
printf 'MONOLITH_ALIAS="qwen4"\nMONOLITH_PORT=18997\nMONOLITH_ENGINE="/bin/echo"\nMONOLITH_MODEL="%s"\nMONOLITH_CTX=auto\nMONOLITH_THREADS=8\n' \
    "$HOME/models/big/Q6" > "$HOME/.config/monolith/monolith.env"
python3 - "$HOME/models" <<'EOF'
import struct, sys
def s(x): b = x.encode(); return struct.pack("<Q", len(b)) + b
def gguf(path, name, arch, ctx, mtp):
    kv = [("general.architecture", 8, arch), ("general.name", 8, name), (arch + ".context_length", 4, ctx),
          (arch + ".expert_count", 4, 128), (arch + ".nextn_predict_layers", 4, mtp), ("tokenizer.ggml.model", 8, "gpt2")]
    out = b"GGUF" + struct.pack("<IQQ", 3, 0, len(kv))
    for k, t, v in kv:
        out += s(k) + struct.pack("<I", t) + (s(v) if t == 8 else struct.pack("<I", v))
    open(path, "wb").write(out + b"\0" * 64)
r = sys.argv[1]
gguf(r + "/big/Q6/Big-Q6_K-00001-of-00002.gguf", "Big Model", "qwen4moe", 262144, 1)
gguf(r + "/big/Q6/Big-Q6_K-00002-of-00002.gguf", "Big Model", "qwen4moe", 262144, 1)
gguf(r + "/big/mmproj-F16.gguf", "vision", "clip", 0, 0)
gguf(r + "/small/Small-Q8_0.gguf", "Small Model", "llama", 32768, 0)
EOF
printf '{"name":"p","dependencies":{},"dsh":{"profile":{"bundles":["@deepseek-ai/dsh-base","@deepseek-ai/dsh-web-app"]}}}' > "$HOME/.dsh/profiles/web/package.json"
printf '[]\n' > "$HOME/.dsh/profiles/web/cordis.patch.yml"
ln -s "$ROOT/harness/monolith-harness" "$T/bin/monolith-harness"

S=$("$M" state)
check "split model counted once, with its vision file and MTP" 'printf "%s" "$S" | python3 -c "import json,sys;d=json.load(sys.stdin);b=[m for m in d[\"installed\"] if m[\"title\"]==\"Big Model\"];sys.exit(0 if len(b)==1 and b[0][\"parts\"]==2 and b[0][\"vision\"] and b[0][\"mtp\"] and b[0][\"ctx_max\"]==262144 else 1)"'
check "the vision file is not listed as a model" '! printf "%s" "$S" | grep -q "mmproj-F16.gguf\"," '
check "no slots: one-model mode" '[ ! -f "$HOME/.config/monolith/models.ini" ] && "$ROOT/bin/monolith-brain" | grep -q -- "-m $HOME/models/big/Q6/Big-Q6_K-00001-of-00002.gguf"'

"$M" assign ultra "$HOME/models/big/Q6" >/dev/null 2>&1
"$M" assign low "$HOME/models/small/Small-Q8_0.gguf" >/dev/null 2>&1
I="$HOME/.config/monolith/models.ini"
check "a section per filled slot" 'grep -q "^\[monolith-ultra\]" "$I" && grep -q "^\[monolith-low\]" "$I" && ! grep -q "^\[monolith-high\]" "$I"'
check "the default name follows the strongest slot" '[ "$(grep -c "^alias = qwen4" "$I")" = 1 ] && sed -n "/^\[monolith-ultra\]/,/^$/p" "$I" | grep -q "^alias = qwen4"'
check "automatic fitting is not blocked by pinned layers" '! grep -q "^n-gpu-layers" "$I" && ! grep -q "^n-cpu-moe" "$I"'
check "vision and MTP only where the model has them" 'sed -n "/^\[monolith-ultra\]/,/^$/p" "$I" | grep -q "^mmproj = " && ! sed -n "/^\[monolith-low\]/,/^$/p" "$I" | grep -q "spec-type"'
check "the launcher switches to slot mode" '"$ROOT/bin/monolith-brain" | grep -q -- "--models-preset $I"'
P="$HOME/.dsh/profiles/web/cordis.patch.yml"
check "DSH gets the MONOLITH provider with both slots, strongest first" 'grep -q "id: llm-pi-ai" "$P" && [ "$(grep -n "id: monolith-ultra" "$P" | cut -d: -f1)" -lt "$(grep -n "id: monolith-low" "$P" | cut -d: -f1)" ]'
check "only the vision model takes images in DSH" 'grep -A3 "id: monolith-ultra" "$P" | grep -q "input: \[text, image\]" && grep -A3 "id: monolith-low" "$P" | grep -q "input: \[text\]$"'
check "models outside the model folders are refused" '! "$M" assign high /etc/hostname 2>/dev/null && ! grep -q hostname "$HOME/.config/monolith/slots.json"'
check "unknown slots are refused" '! "$M" assign mega "$HOME/models/small/Small-Q8_0.gguf" 2>/dev/null'
"$M" assign apocalypse "$HOME/models/small/Small-Q8_0.gguf" >/dev/null 2>&1
check "APOCALYPSE is never the default and reads from disk" 'sed -n "/^\[monolith-apocalypse\]/,/^$/p" "$I" | grep -q "^fit = off" && ! sed -n "/^\[monolith-apocalypse\]/,/^$/p" "$I" | grep -q "^alias"'
"$M" assign apocalypse none >/dev/null 2>&1
mkdir -p "$HOME/models/loras" && printf 'GGUF' > "$HOME/models/loras/Big-uncensored-lora-F16.gguf"
"$M" assign uncensored "$HOME/models/big/Q6" >/dev/null 2>&1
check "a LoRA file is not listed as a model" '! "$M" state | grep -q "\"file\": \"Big-uncensored-lora"'
check "a LoRA needs a model in the slot" '! "$M" lora medium "$HOME/models/loras/Big-uncensored-lora-F16.gguf" 2>/dev/null'
"$M" lora uncensored "$HOME/models/loras/Big-uncensored-lora-F16.gguf" >/dev/null 2>&1
check "UNCENSORED gets the model plus its LoRA, never the default" 'sed -n "/^\[monolith-uncensored\]/,/^$/p" "$I" | grep -q "^lora = $HOME/models/loras/Big-uncensored-lora-F16.gguf" && ! sed -n "/^\[monolith-uncensored\]/,/^$/p" "$I" | grep -q "^alias" && sed -n "/^\[monolith-ultra\]/,/^$/p" "$I" | grep -q "^alias = qwen4"'
check "only that slot gets the LoRA" '[ "$(grep -c "^lora = " "$I")" = 1 ]'
check "the dashboard state shows the add-on" '"$M" state | python3 -c "import json,sys;d=json.load(sys.stdin);s=[x for x in d[\"slots\"] if x[\"slot\"]==\"uncensored\"][0];sys.exit(0 if s[\"lora\"].endswith(\"lora-F16.gguf\") else 1)"'
check "the harness does not take UNCENSORED as the strongest slot" 'grep -q "monolith-uncensored" "$P" && grep -q "id: monolith-ultra" "$P"'
"$M" assign uncensored "$HOME/models/small/Small-Q8_0.gguf" >/dev/null 2>&1
check "a new model in the slot drops the old LoRA" '! grep -q "^lora = " "$I"'
"$M" assign uncensored none >/dev/null 2>&1
"$M" assign ultra none >/dev/null 2>&1; "$M" assign low none >/dev/null 2>&1
check "clearing every slot goes back to one-model mode" '[ ! -f "$I" ] && ! grep -q "llm-pi-ai" "$P"'

python3 - "$HOME/models" <<'EOF2'
import struct, sys, os
os.makedirs(sys.argv[1] + "/low", exist_ok=True)
open(sys.argv[1] + "/low/Tiny-UD-IQ2_XXS.gguf", "wb").write(b"GGUF" + struct.pack("<IQQ", 3, 0, 0))
EOF2
check "the run floor keeps a 2-bit model out of every slot" '! "$M" assign low "$HOME/models/low/Tiny-UD-IQ2_XXS.gguf" 2>/dev/null'
check "the floor can be changed" 'echo "{\"min_run_bits\": 2}" > "$HOME/.config/monolith/model-rules.json" && "$M" assign low "$HOME/models/low/Tiny-UD-IQ2_XXS.gguf" >/dev/null 2>&1; r=$?; rm -f "$HOME/.config/monolith/model-rules.json"; "$M" assign low none >/dev/null 2>&1; [ $r = 0 ]'

echo; echo "passed $PASS, failed $FAIL"
[ "$FAIL" = 0 ]
