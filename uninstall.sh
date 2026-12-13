#!/usr/bin/env bash
# Remove MONOLITH's services and code. Your data (~/monolith, models, music, books) is NOT touched.
set -euo pipefail
[ "$(id -u)" -ne 0 ] || { echo "Run as your normal user, not with sudo."; exit 1; }
read -r -p "Remove MONOLITH's services and /opt/monolith? Your data stays. [y/N] " a
[ "$a" = y ] || [ "$a" = Y ] || exit 0
for u in monolith-engines monolith-gate $(systemctl list-units --plain --no-legend 'monolith-strata@*' 2>/dev/null | awk '{print $1}') monolith-resume.timer monolith-selfdev-night.timer monolith-repos.timer monolith-update.timer monolith-memory monolith-browser monolith-comfyui monolith-term monolith-hermes monolith-harness monolith-brain monolith-dashboard monolith-selfdev monolith-agent monolith-files monolith-doctor; do
    sudo systemctl disable --now "$u" 2>/dev/null || true
done
systemctl --user disable --now hey-monolith monolith-bootcheck 2>/dev/null || true
rm -f "$HOME/.config/monolith/gate-on"
sudo rm -f /etc/systemd/system/monolith-*.service /etc/systemd/system/monolith-*.timer /etc/sudoers.d/monolith /usr/local/sbin/monolith-deploy /usr/local/sbin/monolith-update /usr/local/sbin/monolith-addons /usr/local/bin/monolith-memory /usr/local/bin/monolith-hands
command -v docker >/dev/null && sudo docker rm -f monolith-searxng >/dev/null 2>&1 || true
rm -f "$HOME/.config/systemd/user/hey-monolith.service" "$HOME/.config/systemd/user/monolith-bootcheck.service" "$HOME/bin/monolith" "$HOME/bin/monolith-brain"
for t in downloads kiwix-get kiwix-progress kiwix-promote kiwix-resume kiwix-status monolith-backup-status; do
    [ "$(readlink "/usr/local/bin/$t" 2>/dev/null)" = "/opt/monolith/tools/$t" ] && sudo rm -f "/usr/local/bin/$t"
done
[ -f /etc/caddy/Caddyfile.pre-monolith ] && sudo cp /etc/caddy/Caddyfile.pre-monolith /etc/caddy/Caddyfile && sudo systemctl restart caddy
sudo sed -i '/[[:space:]]monolith$/d' /etc/hosts
sudo rm -rf /opt/monolith
sudo systemctl daemon-reload
echo "MONOLITH removed. Kept: ~/monolith, ~/.config/monolith, ~/.dsh, ~/.hermes (Hermes itself: hermes uninstall), /etc/monolith (delete them by hand if you want them gone)."
