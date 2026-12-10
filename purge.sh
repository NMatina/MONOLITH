#!/usr/bin/env bash
# Remove every installed piece of the old Ornith (v1) system AND the current MONOLITH install,
# so ./install.sh can put a clean copy back. Your data is NOT touched:
#   ~/ornith or ~/monolith (music, books, chats, memory), your models, ~/.config/monolith, ~/.dsh, Open WebUI.
# Everything removed from the system is saved first in ~/monolith-purge-backup-<time>.
#
#   ./purge.sh              then   ./install.sh
set -uo pipefail

ME=$(id -un)
say()  { printf '\n\033[1m== %s\033[0m\n' "$1"; }
ok()   { printf '   ok  %s\n' "$1"; }
warn() { printf '   !!  %s\n' "$1"; }

[ "$(id -u)" -ne 0 ] || { echo "Run this as your normal user, not with sudo."; exit 1; }
sudo -v || exit 1
timeout 20 systemctl list-units --no-pager >/dev/null 2>&1 || { echo "systemd is not answering (something is stuck). Reboot, then run ./purge.sh again."; exit 1; }

# ---------------------------------------------------------------- what is installed
SYS_UNITS=$( { ls /etc/systemd/system 2>/dev/null; timeout 20 systemctl list-unit-files --no-legend --plain 2>/dev/null | awk '{print $1}'; } \
             | grep -E '^(ornith|monolith)[-.@a-zA-Z0-9_]*\.(service|timer)$' | sort -u)
USER_UNITS=$( { ls "$HOME/.config/systemd/user" 2>/dev/null; timeout 20 systemctl --user list-unit-files --no-legend --plain 2>/dev/null | awk '{print $1}'; } \
             | grep -E '^(hey-ornith|hey-monolith|ornith|monolith)[-.@a-zA-Z0-9_]*\.(service|timer)$' | sort -u)
FILES=(/opt/monolith /opt/monolith-dashboard /etc/ornith-files /usr/local/sbin/ornith-deploy /usr/local/sbin/monolith-deploy /usr/local/sbin/monolith-update
       /usr/local/bin/ornith-files-agent /etc/sudoers.d/ornith-deploy /etc/sudoers.d/monolith)
for f in /etc/systemd/system/ornith-* /etc/systemd/system/monolith-*; do [ -e "$f" ] && FILES+=("$f"); done
UFILES=()
for f in "$HOME"/.config/systemd/user/hey-ornith* "$HOME"/.config/systemd/user/hey-monolith* "$HOME"/.config/systemd/user/monolith-* \
         "$HOME"/.config/systemd/user/ornith* "$HOME"/.config/autostart/ornith*.desktop "$HOME"/bin/monolith "$HOME"/bin/monolith-brain; do
    [ -e "$f" ] || [ -L "$f" ] && UFILES+=("$f")
done

# ---------------------------------------------------------------- 1. backup
say "Saving what will be removed"
TS=$(date +%Y%m%d-%H%M%S)
BK="$HOME/monolith-purge-backup-$TS"
mkdir -p "$BK"
sudo tar czf "$BK/system.tar.gz" --ignore-failed-read "${FILES[@]}" /etc/caddy/Caddyfile /etc/monolith 2>/dev/null || true
[ ${#UFILES[@]} -gt 0 ] && tar czf "$BK/user.tar.gz" --ignore-failed-read "${UFILES[@]}" 2>/dev/null || true
# shellcheck disable=SC2024  # the copies are meant to be owned by you
sudo crontab -l > "$BK/root-crontab.txt" 2>/dev/null || true
crontab -l > "$BK/my-crontab.txt" 2>/dev/null || true
sudo chown -R "$ME" "$BK"
ok "backup: $BK ($(du -sh "$BK" | cut -f1))"

# ---------------------------------------------------------------- 2. stop (never waits on a stuck service)
say "Stopping the old and current services"
for u in $SYS_UNITS; do
    sudo timeout 20 systemctl disable --now --no-block "$u" >/dev/null 2>&1; ok "stopping $u"
done
for u in $USER_UNITS; do
    timeout 20 systemctl --user disable --now --no-block "$u" >/dev/null 2>&1; ok "stopping $u (yours)"
done
sleep 4
# Only MONOLITH/Ornith programs. Downloads, Docker (Open WebUI, Kiwix) and anything else keep running.
# Each pattern starts with [x]x so it never matches the pkill (or sudo) running it.
for pat in '[o]rnith-selfdev' '[o]rnith-files-agent' '[o]rnith-doctor' '[o]rnith-repos' '[h]ey-ornith' '[h]ey-monolith' \
           '[/]opt/monolith-dashboard/' '[/]opt/monolith/' '[m]onolith-dl-web' '[l]lama-server'; do
    sudo pkill -f -- "$pat" 2>/dev/null && ok "ended ${pat//[][]/}"
done
sleep 2
for pat in '[/]opt/monolith-dashboard/' '[/]opt/monolith/' '[o]rnith-selfdev' '[l]lama-server'; do
    sudo pkill -9 -f -- "$pat" 2>/dev/null || true
done
stty sane 2>/dev/null || true
ok "stopped"

# ---------------------------------------------------------------- 3. remove
say "Removing the installed pieces"
# links that start old services at boot, and v1's Ollama tweak (Ollama is gone)
while IFS= read -r f; do FILES+=("$f"); done < <(find /etc/systemd/system /etc/systemd/user -mindepth 2 -maxdepth 2 \
    \( -iname '*ornith*' -o -iname 'monolith-*' -o -iname 'zz-monolith-*.conf' \) 2>/dev/null)
for f in "${FILES[@]}"; do
    [ -e "$f" ] || [ -L "$f" ] || continue
    sudo rm -rf -- "$f" && ok "removed $f"
done
for f in "${UFILES[@]}"; do
    rm -rf -- "$f" && ok "removed ${f/#$HOME/~}"
done
for t in downloads kiwix-get kiwix-progress kiwix-promote kiwix-resume kiwix-status monolith-backup-status; do
    case "$(readlink "/usr/local/bin/$t" 2>/dev/null)" in /opt/monolith/*|/opt/monolith-dashboard/*|*/ornith/*) sudo rm -f "/usr/local/bin/$t" && ok "removed /usr/local/bin/$t" ;; esac
done
# scheduled jobs that start Ornith programs (the backup above has the full lists)
if sudo crontab -l 2>/dev/null | grep -q ornith; then
    sudo crontab -l | grep -v ornith | sudo crontab - && ok "removed Ornith lines from the system schedule (root crontab)"
fi
if crontab -l 2>/dev/null | grep -q ornith; then
    crontab -l | grep -v ornith | crontab - && ok "removed Ornith lines from your schedule (crontab)"
fi
[ -f /etc/caddy/Caddyfile.pre-monolith ] && sudo cp /etc/caddy/Caddyfile.pre-monolith /etc/caddy/Caddyfile
sudo timeout 30 systemctl daemon-reload || warn "systemd reload timed out (a reboot fixes it)"
timeout 30 systemctl --user daemon-reload || true
sudo timeout 20 systemctl reset-failed >/dev/null 2>&1 || true

# ---------------------------------------------------------------- 4. check
say "Checking for leftovers"
LEFT=$( { find /etc/systemd/system "$HOME/.config/systemd/user" "$HOME/.config/autostart" -maxdepth 2 \( -iname '*ornith*' -o -iname '*monolith*' \) 2>/dev/null;
          sudo crontab -l 2>/dev/null | grep -i ornith; pgrep -af 'ornith|/opt/monolith' | grep -v -E 'purge\.sh|pgrep'; } || true)
if [ -n "$LEFT" ]; then warn "still found:"; echo "$LEFT" | sed 's/^/       /'; else ok "no Ornith or MONOLITH services or programs left"; fi
[ -d "$HOME/ornith" ] && ok "your data is safe in ~/ornith (./install.sh moves it to ~/monolith)"
[ -d "$HOME/monolith" ] && ok "your data is safe in ~/monolith"

say "Purged. Now run:  ./install.sh"
exit 0
