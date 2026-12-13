#!/usr/bin/env bash
# MONOLITH installer. Run as your normal user from the repo folder:  ./install.sh
# It asks for your password (sudo) for the system parts. Safe to run again after updates.
#
#   ./install.sh            install or update
#   ./install.sh --voice    also set up the "Hey MONOLITH" voice assistant
#   ./install.sh --no-harness   skip the DSH coding harness (Node.js and plugins)
#   ./install.sh --no-addons    skip the add-ons: private web search (SearXNG) and the Hermes agent
#   ./install.sh --no-model     don't download a model (bring your own: edit ~/.config/monolith/monolith.env)
#
# On a fresh machine it builds the brain engine (llama.cpp, with CUDA when there is an NVIDIA card), picks the
# biggest Qwen4 that fits your graphics card + RAM, downloads it (resumable: just run it again if it stops),
# and writes speed settings tuned for this machine.
#
# Upgrading from the old "Ornith" setup? This script notices it, backs everything up first,
# then moves ~/ornith to ~/monolith and swaps the old services for the new ones.
set -euo pipefail

ROOT=$(cd "$(dirname "$0")" && pwd)
VERSION=$(cat "$ROOT/VERSION")
PREFIX=/opt/monolith
ME=$(id -un)
DATA="$HOME/monolith"
CFG_DIR="$HOME/.config/monolith"
CONF=/etc/monolith/monolith.conf
WANT_VOICE=0
WANT_HARNESS=1
WANT_ADDONS=1
WANT_MODEL=1
for a in "$@"; do
    [ "$a" = --no-model ] && WANT_MODEL=0
    [ "$a" = --voice ] && WANT_VOICE=1
    [ "$a" = --no-harness ] && WANT_HARNESS=0
    [ "$a" = --no-addons ] && WANT_ADDONS=0
done

say()  { printf '\n\033[1m== %s\033[0m\n' "$1"; }
ok()   { printf '   ok  %s\n' "$1"; }
warn() { printf '   !!  %s\n' "$1"; }

[ "$(id -u)" -ne 0 ] || { echo "Run this as your normal user, not with sudo. It asks for your password when it needs it."; exit 1; }
command -v systemctl >/dev/null || { echo "MONOLITH needs a Linux system with systemd."; exit 1; }
sudo -v

say "MONOLITH $VERSION for $ME"
NEED=""
for c in curl git python3 xz:xz-utils; do command -v "${c%%:*}" >/dev/null || NEED="$NEED ${c##*:}"; done
if [ -n "$NEED" ]; then sudo apt-get update -qq && sudo apt-get install -y -qq $NEED >/dev/null && ok "installed:$NEED"; fi
timeout 20 systemctl list-units --no-pager >/dev/null 2>&1 || { echo "systemd is not answering (something is stuck). Reboot, then run ./install.sh again."; exit 1; }

# ---------------------------------------------------------------- 1. upgrade from Ornith
LEGACY=0
if [ -d "$HOME/ornith" ] && [ ! -e "$DATA" ]; then LEGACY=1; fi
if [ "$LEGACY" = 1 ]; then
    say "Found the old Ornith setup: backing it up first"
    TS=$(date +%Y%m%d-%H%M%S)
    BK="$HOME/monolith-upgrade-backup-$TS"
    mkdir -p "$BK"
    # symlinks (music, books, code) are saved as links, not copied
    tar czf "$BK/ornith-home.tar.gz" -C "$HOME" ornith
    sudo tar czf "$BK/system.tar.gz" --ignore-failed-read \
        /opt/monolith-dashboard /etc/systemd/system/ornith-* /etc/systemd/system/monolith-dl-web.service \
        /etc/systemd/system/monolith-mcp.service /etc/systemd/system/monolith-brain.service \
        /usr/local/sbin/ornith-deploy /usr/local/bin/ornith-files-agent /etc/sudoers.d/ornith-deploy \
        /etc/ornith-files /etc/caddy/Caddyfile 2>/dev/null || true
    tar czf "$BK/user-config.tar.gz" --ignore-failed-read -C "$HOME" .config/systemd/user .config/autostart .config/monolith bin 2>/dev/null || true
    # shellcheck disable=SC2024  # the copy is meant to be owned by you
    sudo crontab -l > "$BK/root-crontab.txt" 2>/dev/null || true
    sudo chown -R "$ME" "$BK"
    ok "backup: $BK ($(du -sh "$BK" | cut -f1))"

    say "Stopping the old services"
    # never wait on a slow service: ask it to stop, give it a moment, then end its processes
    for u in ornith-selfdev-loop.timer ornith-repos.timer ornith-selfdev ornith-files ornith-doctor monolith-dl-web monolith-brain; do
        sudo timeout 20 systemctl disable --now --no-block "$u" >/dev/null 2>&1 && ok "stopping $u" || true
    done
    for u in hey-ornith monolith-bootcheck; do
        timeout 20 systemctl --user disable --now --no-block "$u" >/dev/null 2>&1 && ok "stopping $u (user)" || true
    done
    sleep 3
    sudo pkill -f '[o]rnith-selfdev|[o]rnith-files-agent|[o]rnith-doctor|[h]ey-ornith|[/]opt/monolith-dashboard/|[m]onolith-repos|[l]lama-server' 2>/dev/null || true
    ok "old services stopped"
    sudo rm -f /etc/systemd/system/ornith-*.service /etc/systemd/system/ornith-*.timer /etc/systemd/system/monolith-dl-web.service
    rm -f "$HOME/.config/systemd/user/hey-ornith.service" "$HOME/.config/autostart/ornith.desktop"
    sudo rm -f /usr/local/sbin/ornith-deploy /usr/local/bin/ornith-files-agent /etc/sudoers.d/ornith-deploy
    sudo systemctl daemon-reload; systemctl --user daemon-reload || true

    say "Moving ~/ornith to ~/monolith"
    mv "$HOME/ornith" "$DATA"
    ok "moved"
    # your own helper scripts in ~/bin follow the move (they are in the backup above)
    for f in "$HOME"/bin/*; do
        [ -f "$f" ] && [ ! -L "$f" ] && grep -qE "(/home/$ME|~|\\\$HOME)/ornith" "$f" 2>/dev/null && \
            sed -i -e "s#/home/$ME/ornith#/home/$ME/monolith#g" -e 's#~/ornith#~/monolith#g' -e 's#\$HOME/ornith#$HOME/monolith#g' "$f" && ok "updated ${f#$HOME/}"
    done
    [ -d /etc/ornith-files ] && sudo mv /etc/ornith-files /etc/monolith-files && ok "moved the files agent key"
    if [ -d "$DATA/repo/.git" ]; then mv "$DATA/repo" "$DATA/repo-ornith-old" && ok "kept the old self-improvement repo as ~/monolith/repo-ornith-old"; fi
    # old copies of the code now live in the repo; the backup above has them if you ever need one
    rm -rf "$DATA/scripts" "$DATA/setup.sh" "$DATA/README.txt"
    find "$DATA/apps" -maxdepth 1 -type f -name '*.py' -delete 2>/dev/null || true
    rm -f "$DATA/apps/voice/hey-ornith.py"
    sudo rm -rf /opt/monolith-dashboard
    ok "cleared the old scattered copies (~/monolith/scripts, /opt/monolith-dashboard)"
    if [ -f "$DATA/repo-ornith-old/WISHLIST.md" ] && [ ! -f "$DATA/WISHLIST.md" ]; then
        cp "$DATA/repo-ornith-old/WISHLIST.md" "$DATA/WISHLIST.md" && ok "your wishlist is now private, in ~/monolith/WISHLIST.md"
    fi
fi
mkdir -p "$DATA/state" "$DATA/logs"

# ---------------------------------------------------------------- 1b. big-drive folders named "ornith"
# Music and books live on another drive and are linked into ~/monolith. Rename their "ornith" folder too,
# unless something (a download) is using it right now; then this waits for the next ./install.sh.
rename_bulk() {
    local link tgt bulk_old bulk_new
    find "$DATA" -maxdepth 3 -type l 2>/dev/null | while read -r link; do
        tgt=$(readlink "$link")
        case "$tgt" in */ornith/*|*/ornith) ;; *) continue ;; esac
        bulk_old="${tgt%%/ornith*}/ornith"; bulk_new="${tgt%%/ornith*}/monolith"
        if [ -d "$bulk_old" ] && [ ! -e "$bulk_new" ]; then
            if pgrep -af -- "$bulk_old" >/dev/null; then
                warn "$bulk_old is busy (a download is writing there). Left as is; run ./install.sh again once it finishes."
                continue
            fi
            sudo mv "$bulk_old" "$bulk_new" && ok "renamed $bulk_old -> $bulk_new"
            for f in "$HOME"/bin/*; do
                [ -f "$f" ] && [ ! -L "$f" ] && grep -qF "$bulk_old" "$f" && sed -i "s#$bulk_old#$bulk_new#g" "$f" && ok "updated ${f#$HOME/}"
            done
            if command -v docker >/dev/null; then
                for c in $(sudo docker ps -a --format '{{.Names}}' | grep -i kiwix || true); do
                    cf=$(sudo docker inspect "$c" --format '{{ index .Config.Labels "com.docker.compose.project.config_files" }}' 2>/dev/null || true)
                    if [ -n "$cf" ] && [ -f "$cf" ] && grep -qF "$bulk_old" "$cf"; then
                        sudo cp "$cf" "$cf.pre-monolith"
                        sudo sed -i "s#$bulk_old#$bulk_new#g" "$cf"
                        (cd "$(dirname "$cf")" && sudo docker compose up -d >/dev/null 2>&1) && ok "Kiwix now reads the books from $bulk_new" \
                            || warn "update Kiwix by hand: $cf (backup at $cf.pre-monolith)"
                    fi
                done
            fi
        fi
        if [ -e "$bulk_new" ] && [ ! -e "$bulk_old" ]; then
            ln -sfn "${tgt/\/ornith/\/monolith}" "$link" && ok "relinked ${link#$HOME/}"
        fi
    done
    return 0
}
rename_bulk || true

# ---------------------------------------------------------------- 2. system settings
say "Settings"
GH_LOGIN=""
command -v gh >/dev/null && GH_LOGIN=$(gh api user -q .login 2>/dev/null || true)
# the repo this copy was cloned from (owner/name), the natural home for self-improvement
SRC_REPO=$(git -C "$ROOT" remote get-url origin 2>/dev/null | sed -nE 's#.*github\.com[:/]([^/]+/[^/.]+)(\.git)?$#\1#p')
# only if you can push there (your own repo or fork); otherwise self-improvement uses your own fork
if [ -n "$SRC_REPO" ] && [ "$(gh api "repos/$SRC_REPO" -q .permissions.push 2>/dev/null)" != true ]; then SRC_REPO=""; fi
if [ ! -f "$CONF" ]; then
    sudo mkdir -p /etc/monolith
    sed -e "s#^MONO_USER=.*#MONO_USER=$ME#" -e "s#^MONO_HOME=.*#MONO_HOME=$HOME#" -e "s#^MONO_DATA=.*#MONO_DATA=$DATA#" \
        -e "s#^MONOLITH_GH_REPO=.*#MONOLITH_GH_REPO=${MONOLITH_GH_REPO:-${SRC_REPO:-${GH_LOGIN:-you}/monolith}}#" \
        -e "s#^MONOLITH_GIT_EMAIL=.*#MONOLITH_GIT_EMAIL=${GH_LOGIN:-monolith}@users.noreply.github.com#" \
        "$ROOT/config/monolith.conf.example" | sudo tee "$CONF" >/dev/null
    OWNER_NAME=$(getent passwd "$ME" | cut -d: -f5 | cut -d, -f1 | awk '{print $1}')
    grep -q '^MONOLITH_OWNER=' "$CONF" || echo "MONOLITH_OWNER=${OWNER_NAME:-$ME}" | sudo tee -a "$CONF" >/dev/null
    ok "created $CONF"
else
    ok "keeping $CONF"
fi
sudo chmod 644 "$CONF"
# shellcheck source=config/monolith.conf.example
. "$CONF"

mkdir -p "$CFG_DIR/models"

# ---------------------------------------------------------------- 2b. the brain: engine, model, settings
say "Brain"
SETUP="$ROOT/tools/monolith-setup-brain"
ENGINE="$HOME/engines/llama.cpp/build/bin/llama-server"
if [ -f "$CFG_DIR/monolith.env" ]; then
    E=$( (set +u; . "$CFG_DIR/monolith.env" >/dev/null 2>&1; echo "${MONOLITH_ENGINE:-}") ); [ -n "$E" ] && ENGINE="$E"
fi
if [ -x "$ENGINE" ]; then
    ok "engine: $ENGINE"
else
    say "Building the brain engine (llama.cpp). About 10 to 20 minutes, once."
    sudo apt-get update -qq
    sudo apt-get install -y -qq build-essential cmake git libcurl4-openssl-dev >/dev/null
    CUDA=OFF; ARCHS=""
    if command -v nvidia-smi >/dev/null && nvidia-smi >/dev/null 2>&1; then
        command -v nvcc >/dev/null || [ -x /usr/local/cuda/bin/nvcc ] || sudo apt-get install -y -qq nvidia-cuda-toolkit >/dev/null
        [ -x /usr/local/cuda/bin/nvcc ] && export PATH="/usr/local/cuda/bin:$PATH"
        ARCHS=$(nvidia-smi --query-gpu=compute_cap --format=csv,noheader | tr -d '.' | sort -u | paste -sd';')
        CUDA=ON
        ok "NVIDIA card(s) found, building for compute $ARCHS"
    else
        warn "no NVIDIA driver answering (nvidia-smi). Building for CPU only; it works, slowly."
        warn "to use an NVIDIA card: sudo ubuntu-drivers install, reboot, then run ./install.sh again"
    fi
    TAG=$(git ls-remote --tags --refs https://github.com/ggml-org/llama.cpp.git 'b*' 2>/dev/null | sed 's#.*refs/tags/##' | grep -E '^b[0-9]+$' | sort -V | tail -1)
    mkdir -p "$HOME/engines"
    if [ -d "$HOME/engines/llama.cpp/.git" ]; then
        git -C "$HOME/engines/llama.cpp" fetch -q --depth 1 origin tag "$TAG" && git -C "$HOME/engines/llama.cpp" checkout -q "$TAG"
    else
        git clone -q --depth 1 --branch "$TAG" https://github.com/ggml-org/llama.cpp.git "$HOME/engines/llama.cpp"
    fi
    (cd "$HOME/engines/llama.cpp" && cmake -B build -DGGML_CUDA=$CUDA ${ARCHS:+-DCMAKE_CUDA_ARCHITECTURES="$ARCHS"} -DCMAKE_BUILD_TYPE=Release >/dev/null \
        && cmake --build build -j "$(nproc)" --target llama-server llama-bench 2>&1 | grep -E "error|warning: .*deprecated" | tail -5 || true)
    [ -x "$ENGINE" ] && ok "llama.cpp $TAG built" || { warn "llama.cpp did not build. Send the output above to whoever helps you."; exit 1; }
    [ -n "$ARCHS" ] && echo "$ARCHS" > "$HOME/engines/llama.cpp/build/.monolith-archs"
fi
# a card added since the engine was built (a V100 next to the old card) needs a rebuild, or the engine cannot use it
if [ -x "$ENGINE" ] && command -v nvidia-smi >/dev/null && nvidia-smi >/dev/null 2>&1; then
    NOW=$(nvidia-smi --query-gpu=compute_cap --format=csv,noheader | tr -d '. ' | sort -u | paste -sd';')
    WAS=$(cat "$HOME/engines/llama.cpp/build/.monolith-archs" 2>/dev/null || echo unknown)
    [ "$NOW" = "$WAS" ] || warn "the brain engine was built for compute $WAS, the cards are $NOW: run  monolith engine build"
fi

MODEL_OK=0
if [ -f "$CFG_DIR/monolith.env" ]; then
    M=$( (set +u; . "$CFG_DIR/monolith.env" >/dev/null 2>&1; echo "${MONOLITH_MODEL:-}") )
    if [ -e "$M" ]; then MODEL_OK=1; ok "model: $M"; fi
fi
if [ "$MODEL_OK" = 0 ] && [ "$WANT_MODEL" = 1 ]; then
    PLAN=$(python3 "$SETUP" plan "$HOME") || PLAN='{}'
    PICK=$(echo "$PLAN" | python3 -c 'import json,sys;print(json.load(sys.stdin).get("pick") or "")')
    if [ -z "$PICK" ]; then
        warn "this machine is too small for Qwen4 (or Hugging Face did not answer). Put a .gguf model path in $CFG_DIR/monolith.env"
    else
        GB=$(echo "$PLAN" | python3 -c 'import json,sys;d=json.load(sys.stdin);print(d["sizes"][d["pick"]])')
        FITS=$(echo "$PLAN" | python3 -c 'import json,sys;print(json.load(sys.stdin)["fits_disk"])')
        [ "$FITS" = True ] || { warn "not enough free disk for Qwen4 $PICK ($GB GB). Free some space and run ./install.sh again."; exit 1; }
        say "Downloading Qwen4-35B-A3B $PICK ($GB GB) to ~/models. If it stops, run ./install.sh again: it picks up where it left off."
        python3 "$SETUP" download "$PICK" "$HOME/models/qwen4-35b-a3b" || { warn "download stopped. Run ./install.sh again to resume."; exit 1; }
        mkdir -p "$CFG_DIR"
        [ -f "$CFG_DIR/monolith.env" ] && cp "$CFG_DIR/monolith.env" "$CFG_DIR/monolith.env.before-model"
        python3 "$SETUP" env "$HOME/models/qwen4-35b-a3b/$PICK" "$ENGINE" > "$CFG_DIR/monolith.env"
        ok "settings tuned for this machine: $CFG_DIR/monolith.env"
        MODEL_OK=1
    fi
fi
[ -f "$CFG_DIR/monolith.env" ] || { cp "$ROOT/config/monolith.env.example" "$CFG_DIR/monolith.env"; ok "created $CFG_DIR/monolith.env"; }
# vision file for the model you already have (lets the brain read images; small download)
M=$( (set +u; . "$CFG_DIR/monolith.env" >/dev/null 2>&1; echo "${MONOLITH_MODEL:-}") )
if [ -n "$M" ] && [ -e "$M" ] && [ "$WANT_MODEL" = 1 ]; then
    MD=$M; [ -d "$MD" ] || MD=$(dirname "$MD")
    if ! ls "$MD"/mmproj*.gguf "$(dirname "$MD")"/mmproj*.gguf >/dev/null 2>&1 && case "$M" in *[Qq]wen4*) true ;; *) false ;; esac; then
        python3 "$SETUP" vision "$(dirname "$MD")" && ok "vision file added (the brain can read images)"
    fi
fi
for p in "$ROOT"/config/models/*.env; do
    [ -f "$p" ] || continue
    [ -f "$CFG_DIR/models/$(basename "$p")" ] || cp "$p" "$CFG_DIR/models/"
done
ok "model profiles: $(ls "$CFG_DIR/models" | tr '\n' ' ')"

# where this copy lives: the nightly updater pulls here
if grep -q '^MONOLITH_SRC=' "$CONF"; then sudo sed -i "s#^MONOLITH_SRC=.*#MONOLITH_SRC=$ROOT#" "$CONF"; else echo "MONOLITH_SRC=$ROOT" | sudo tee -a "$CONF" >/dev/null; fi
grep -q '^MONOLITH_UPDATE_AT=' "$CONF" || echo "MONOLITH_UPDATE_AT=06:47" | sudo tee -a "$CONF" >/dev/null
# shellcheck source=/dev/null
. "$CONF"

# ---------------------------------------------------------------- 3. code
say "Installing the code into $PREFIX"
sudo mkdir -p "$PREFIX"
for d in bin dashboard selfdev agent tools voice harness skills swarm studio prompts; do
    sudo rm -rf "${PREFIX:?}/$d.new"
    sudo cp -r "$ROOT/$d" "$PREFIX/$d.new"
    sudo find "$PREFIX/$d.new" -name __pycache__ -prune -exec rm -rf {} +
    if [ "$d" = dashboard ] && [ -d "$PREFIX/dashboard/backups" ]; then sudo mv "$PREFIX/dashboard/backups" "$PREFIX/$d.new/backups"; fi
    sudo rm -rf "${PREFIX:?}/$d"; sudo mv "$PREFIX/$d.new" "$PREFIX/$d"
done
sudo cp "$ROOT/VERSION" "$PREFIX/VERSION"
sudo chown -R root:root "$PREFIX"; sudo chmod -R go-w "$PREFIX"
sudo chmod 755 "$PREFIX"/bin/* "$PREFIX"/tools/* "$PREFIX"/selfdev/*.py "$PREFIX"/agent/*.py "$PREFIX"/dashboard/*.py "$PREFIX"/harness/monolith-harness "$PREFIX"/harness/dsh-want
sudo install -o root -g root -m 755 "$ROOT/bin/monolith-deploy" /usr/local/sbin/monolith-deploy
sudo install -o root -g root -m 755 "$ROOT/bin/monolith-update" /usr/local/sbin/monolith-update
sudo ln -sf "$PREFIX/tools/monolith-addons" /usr/local/sbin/monolith-addons
for t in downloads kiwix-get kiwix-progress kiwix-promote kiwix-resume kiwix-status monolith-backup-status monolith-models; do
    sudo ln -sfn "$PREFIX/tools/$t" "/usr/local/bin/$t"
done
mkdir -p "$HOME/bin"
ln -sfn "$PREFIX/bin/monolith" "$HOME/bin/monolith"
ln -sfn "$PREFIX/bin/monolith-brain" "$HOME/bin/monolith-brain"
ok "code installed (root-owned, so MONOLITH cannot rewrite its own guardrails)"

# files agent key (the Open WebUI files tool uses it)
if [ ! -f /etc/monolith-files/agent.key ]; then
    sudo mkdir -p /etc/monolith-files
    head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n' | sudo tee /etc/monolith-files/agent.key >/dev/null
    ok "created a files agent key"
fi
sudo chown -R "root:$ME" /etc/monolith-files; sudo chmod 750 /etc/monolith-files; sudo chmod 640 /etc/monolith-files/agent.key

# ---------------------------------------------------------------- 3b. harness (DSH)
if [ "$WANT_HARNESS" = 1 ]; then
    say "Harness: DeepSeek Harness with plugins"
    NODE_V=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["node_version"])' "$ROOT/harness/plugins.json")
    DSH_V=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["dsh_version"])' "$ROOT/harness/plugins.json")
    PNPM_V=$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["pnpm_version"])' "$ROOT/harness/plugins.json")
    case "$(uname -m)" in x86_64) NARCH=x64 ;; aarch64|arm64) NARCH=arm64 ;; *) NARCH="" ;; esac
    if [ -z "$NARCH" ]; then
        warn "no Node.js build for $(uname -m), so the harness is skipped"
    else
        if [ "$(cat "$PREFIX/node/.monolith-node" 2>/dev/null)" != "$NODE_V" ]; then
            T=$(mktemp -d)
            F="node-v$NODE_V-linux-$NARCH.tar.xz"
            if curl -fsSL -o "$T/$F" "https://nodejs.org/dist/v$NODE_V/$F" && curl -fsSL -o "$T/SHASUMS256.txt" "https://nodejs.org/dist/v$NODE_V/SHASUMS256.txt" \
               && (cd "$T" && grep " $F\$" SHASUMS256.txt | sha256sum -c --status); then
                sudo rm -rf "$PREFIX/node.new"; sudo mkdir -p "$PREFIX/node.new"
                sudo tar -xJf "$T/$F" -C "$PREFIX/node.new" --strip-components=1
                echo "$NODE_V" | sudo tee "$PREFIX/node.new/.monolith-node" >/dev/null
                sudo rm -rf "$PREFIX/node"; sudo mv "$PREFIX/node.new" "$PREFIX/node"
                ok "Node.js $NODE_V (private to MONOLITH, in $PREFIX/node)"
            else
                warn "could not download Node.js $NODE_V (checksum or network). The harness is skipped; run ./install.sh again later."
            fi
            rm -rf "$T"
        fi
        if [ -x "$PREFIX/node/bin/node" ]; then
            # DSH's terminal and process helpers need their install steps (newer npm skips them unless allowed)
            DSH_SCRIPTS="@deepseek-ai/dsh-subprocess-local,koffi,node-pty,protobufjs"
            # never moves DSH backwards (the harness updater may have moved it past the pinned version)
            WANT=$(python3 "$PREFIX/harness/dsh-want" "$PREFIX")
            if [ -n "$WANT" ] || [ "$("$PREFIX/node/bin/pnpm" -v 2>/dev/null)" != "$PNPM_V" ]; then
                WANT=${WANT:-$(python3 -c 'import json,sys;print(json.load(open(sys.argv[1]))["version"])' "$PREFIX/node/lib/node_modules/@deepseek-ai/dsh/package.json" 2>/dev/null || echo "$DSH_V")}
                sudo env PATH="$PREFIX/node/bin:/usr/bin:/bin" NO_UPDATE_NOTIFIER=1 npm_config_fund=false npm_config_audit=false \
                    npm_config_update_notifier=false "$PREFIX/node/bin/npm" install -g --prefix "$PREFIX/node" --loglevel=error \
                    --allow-scripts="$DSH_SCRIPTS" "@deepseek-ai/dsh@$WANT" "pnpm@$PNPM_V" >/dev/null \
                    && echo "$WANT built" | sudo tee "$PREFIX/node/.monolith-dsh" >/dev/null \
                    && ok "DSH $WANT and pnpm $PNPM_V" || warn "DSH did not install (see the error above)"
            fi
            sudo chown -R root:root "$PREFIX/node"; sudo chmod -R go-w "$PREFIX/node"
            mkdir -p "$DATA/state/harness"
            if [ -x "$PREFIX/node/bin/dsh" ]; then
                "$PREFIX/harness/monolith-harness" setup && ok "harness plugins ready (switch them in the Harness tab)" \
                    || warn "some harness plugins did not install: run  monolith harness setup  to retry"
                # the extension store's catalog (all public DSH plugin directories); builds in the background
                nohup "$PREFIX/harness/monolith-harness" catalog >/dev/null 2>&1 &
                ok "building the extension catalog in the background (2 to 4 minutes)"
            fi
        fi
    fi
fi

# ---------------------------------------------------------------- 4. permissions
say "Permissions"
cat > /tmp/monolith.sudoers <<EOF
# MONOLITH: $ME may run exactly these as root, without a password.
# monolith-deploy is root-owned and health-checks + rolls back. The brain restart lets the night run swap models.
$ME ALL=(root) NOPASSWD: /usr/local/sbin/monolith-deploy, /usr/bin/systemctl restart monolith-brain, /usr/bin/systemctl restart monolith-harness
EOF
sudo visudo -cf /tmp/monolith.sudoers >/dev/null
sudo install -o root -g root -m 440 /tmp/monolith.sudoers /etc/sudoers.d/monolith
rm -f /tmp/monolith.sudoers
ok "deploy and brain restart allowed without a password (nothing else)"

# ---------------------------------------------------------------- 5. self-improvement repo
say "Self-improvement repo"
if [ ! -d "$DATA/repo/.git" ]; then
    if command -v gh >/dev/null && gh repo view "$MONOLITH_GH_REPO" >/dev/null 2>&1; then
        gh repo clone "$MONOLITH_GH_REPO" "$DATA/repo" -- -q && ok "cloned $MONOLITH_GH_REPO into ~/monolith/repo"
    else
        warn "GitHub repo $MONOLITH_GH_REPO not found yet. Self-improvement stays off until it exists; then run ./install.sh again."
    fi
fi
if [ -d "$DATA/repo/.git" ] && command -v gh >/dev/null; then
    gh auth setup-git >/dev/null 2>&1 || true
    ok "self-improvement can push branches and open pull requests (through gh)"
fi

# ---------------------------------------------------------------- 6. services
say "Services"
render() { sed -e "s#@USER@#$ME#g" -e "s#@HOME@#$HOME#g" -e "s#@PREFIX@#$PREFIX#g" -e "s#@DATA@#$DATA#g" \
               -e "s#@NIGHT_START@#${MONOLITH_NIGHT_START:-02:37}#g" -e "s#@UPDATE_AT@#${MONOLITH_UPDATE_AT:-06:47}#g" "$1"; }
for f in "$ROOT"/services/*.service "$ROOT"/services/*.timer; do
    render "$f" | sudo tee "/etc/systemd/system/$(basename "$f")" >/dev/null
done
mkdir -p "$HOME/.config/systemd/user"
render "$ROOT/services/user/monolith-bootcheck.service" > "$HOME/.config/systemd/user/monolith-bootcheck.service"
sudo systemctl daemon-reload
for u in monolith-brain monolith-dashboard monolith-selfdev monolith-agent monolith-files monolith-doctor monolith-engines; do
    sudo systemctl enable "$u" >/dev/null 2>&1; sudo systemctl restart "$u" && ok "$u running" || warn "$u did not start: journalctl -u $u -n 30"
done
# chat app: Open WebUI if you have it, otherwise DeepSeek Harness (asked only once; switch any time in the Harness tab)
if [ -x "$PREFIX/node/bin/dsh" ] && ! python3 -c 'import json,sys; sys.exit(0 if "chat" in json.load(open(sys.argv[1])) else 1)' "$DATA/state/harness/state.json" 2>/dev/null; then
    if command -v docker >/dev/null && sudo docker ps -a --format '{{.Image}}' 2>/dev/null | grep -q open-webui; then
        "$PREFIX/harness/monolith-harness" chat openwebui >/dev/null && ok "chat app: Open WebUI (switch in the Harness tab)"
    else
        "$PREFIX/harness/monolith-harness" chat dsh >/dev/null && ok "chat app: DeepSeek Harness (switch in the Harness tab)"
    fi
fi
if [ -x "$PREFIX/node/bin/dsh" ] && [ "$(python3 -c 'import json,sys
try: print(json.load(open(sys.argv[1])).get("enabled", True))
except Exception: print(True)' "$DATA/state/harness/state.json")" = True ]; then
    sudo systemctl enable monolith-harness >/dev/null 2>&1; sudo systemctl restart monolith-harness && ok "monolith-harness running (DSH)"
else
    sudo systemctl disable --now monolith-harness >/dev/null 2>&1 || true
fi
for t in monolith-selfdev-night.timer monolith-repos.timer monolith-update.timer monolith-resume.timer; do
    sudo systemctl enable --now "$t" >/dev/null 2>&1 && ok "$t scheduled"
done
systemctl --user daemon-reload; systemctl --user enable monolith-bootcheck >/dev/null 2>&1 || true

if [ "$WANT_VOICE" = 1 ] || [ -x "$DATA/apps/voice/venv/bin/python" ]; then
    if [ -x "$DATA/apps/voice/venv/bin/python" ]; then
        install -m 755 "$ROOT/voice/hey-monolith.py" "$DATA/apps/voice/hey-monolith.py"
        render "$ROOT/services/user/hey-monolith.service" > "$HOME/.config/systemd/user/hey-monolith.service"
        systemctl --user daemon-reload; systemctl --user enable --now hey-monolith >/dev/null 2>&1 && ok "Hey MONOLITH voice running"
    else
        warn "voice: run once to set it up:  sudo python3 $PREFIX/voice/hey-monolith.py --install"
    fi
fi

# ---------------------------------------------------------------- 7. http://monolith
say "Setting up http://monolith"
grep -q "^127.0.0.1[[:space:]]\+monolith" /etc/hosts || sudo sed -i '1i 127.0.0.1 monolith' /etc/hosts
grep -q "^::1[[:space:]]\+monolith" /etc/hosts || sudo sed -i '1i ::1 monolith' /etc/hosts
BUSY=$(sudo ss -ltnpH 'sport = :80' | grep -v caddy || true)
if [ -n "$BUSY" ]; then
    warn "port 80 is used by another program, so http://monolith is skipped. The dashboard is at http://127.0.0.1:8820"
else
    command -v caddy >/dev/null || sudo apt-get install -y caddy >/dev/null
    [ -f /etc/caddy/Caddyfile.pre-monolith ] || sudo cp /etc/caddy/Caddyfile /etc/caddy/Caddyfile.pre-monolith 2>/dev/null || true
    sudo mkdir -p /etc/caddy
    sudo cp "$ROOT/caddy/Caddyfile" /etc/caddy/Caddyfile
    sudo systemctl enable caddy >/dev/null 2>&1; sudo systemctl restart caddy
    ok "http://monolith opens the dashboard"
fi

sudo env PREFIX="$PREFIX" "$PREFIX/tools/monolith-browser-setup" >/dev/null 2>&1 && ok "browser for the agents (127.0.0.1:8835)" || warn "agent browser did not install (later: sudo $PREFIX/tools/monolith-browser-setup)"
printf '#!/bin/sh\nexec python3 %s/agent/monolith-agent.py "$@"\n' "$PREFIX" | sudo tee /usr/local/bin/monolith-hands >/dev/null && sudo chmod 755 /usr/local/bin/monolith-hands
sudo "$PREFIX/tools/monolith-term-setup" >/dev/null 2>&1 && ok "terminal in the dashboard (Terminal tab)" || warn "no terminal tab (ttyd did not install)"
sudo ln -sf "$PREFIX/tools/monolith-memory" /usr/local/bin/monolith-memory
sudo MONO_USER="$ME" MONO_HOME="$HOME" "$PREFIX/tools/monolith-memory" setup >/dev/null 2>&1 && ok "memory for every harness on 127.0.0.1:8834 (skill: monolith-memory)" \
    || warn "memory service did not start (later: sudo monolith-memory setup)"

# ---------------------------------------------------------------- 7b. add-ons
if [ "${WANT_ADDONS:-1}" = 1 ]; then
    say "Add-ons"
    ADD="$PREFIX/tools/monolith-addons"
    if command -v docker >/dev/null; then
        sudo MONO_USER="$ME" MONO_HOME="$HOME" "$ADD" searxng on >/dev/null 2>&1 && ok "private web search (SearXNG) on 127.0.0.1:8888" \
            || warn "web search did not start (try later: sudo monolith-addons searxng on)"
    else
        warn "no Docker, so no web search add-on (the agent keeps using DuckDuckGo)"
    fi
    sudo MONO_USER="$ME" MONO_HOME="$HOME" "$ADD" hermes on >/dev/null 2>&1 && ok "Hermes agent on 127.0.0.1:8642 (thinks with your brain)" \
        || warn "Hermes did not install (try later in the Harness tab, ADD-ONS)"
fi

# ---------------------------------------------------------------- 8. check
say "Checking"
sleep 4
chk() { curl -s -o /dev/null -m 5 -w '%{http_code}' "$2" | grep -qE '^(200|401|404)$' && ok "$1" || warn "$1 is not answering yet ($2)"; }
chk "dashboard" http://127.0.0.1:8820/
chk "self-improvement service" http://127.0.0.1:8831/health
chk "agent tools" http://127.0.0.1:8832/health
[ -x "$PREFIX/node/bin/dsh" ] && chk "harness (DSH, about 30 seconds to start)" http://127.0.0.1:3080/
chk "brain (can take a minute or two to load the model)" http://127.0.0.1:18080/health
[ -f /etc/systemd/system/monolith-hermes.service ] && chk "Hermes agent" http://127.0.0.1:8642/health

say "Done: MONOLITH $VERSION"
echo "Open it:          type  monolith  in a terminal, or go to  monolith/  in your browser"
echo "Agent tools:      in Open WebUI, Admin > Settings > Tools: add http://127.0.0.1:8832 with the key from:  monolith agent-token"
echo "Night improving:  Settings > MONOLITH > tick \"Improve every night\""
echo "Coding harness:   the Harness tab at http://monolith (or: monolith harness)"
echo "Add-ons:          Harness tab, ADD-ONS: web search and Hermes, with the two settings to paste into Open WebUI"
echo "Updates:          click the version badge next to MONOLITH (nightly at ${MONOLITH_UPDATE_AT:-06:47}, switch it off there)"
if [ "$LEGACY" = 1 ]; then
    echo "Old setup saved:  $BK  (delete it once you're happy)"
    echo "Wake word:        retrain it for the new name:  python3 ~/monolith/apps/voice/hey-monolith.py --train-wake \"Hey Monolith\""
fi
exit 0
