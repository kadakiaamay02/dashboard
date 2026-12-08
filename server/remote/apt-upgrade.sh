#!/usr/bin/env bash
# Runs ON a Pi (streamed over SSH by the dashboard). Installs the pending system updates:
#   apt update -> show what will change -> apt full-upgrade -> tidy up -> say if a restart is needed
#
# It never stops to ask questions, and it keeps every config file you've changed: if an update ships a
# new default for a file you edited (an Apache site, sshd_config...), yours stays and the new one is
# saved next to it as <file>.dpkg-dist.
{
set -euo pipefail

step() { echo "==> $*"; }
ok()   { echo "  ✓ $*"; }
warn() { echo "  ! $*"; }
die()  { echo "  ✗ $*"; exit 1; }

[ "$(id -u)" -ne 0 ] || die "Run as your normal user; the script uses sudo itself."
sudo -n true 2>/dev/null || die "This user needs passwordless sudo to install updates."
command -v apt-get >/dev/null || die "apt-get not found; this only works on Raspberry Pi OS / Debian."

CACHE="$HOME/.cache"
mkdir -p "$CACHE"
APT=(sudo -n env DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=a apt-get -q
     -o DPkg::Lock::Timeout=600                    # if the Pi is already updating itself, wait for it
     -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold)   # keep your config files

# A previous update that was cut off (power loss, closed SSH) leaves dpkg half-done; finish it first.
sudo -n env DEBIAN_FRONTEND=noninteractive dpkg --configure -a --force-confdef --force-confold </dev/null >/dev/null 2>&1 || true

# ------------------------------------------------------------------ what's new?
step "Refreshing the package lists"
if ! out="$("${APT[@]}" update </dev/null 2>&1)"; then
  echo "$out" | tail -5 | sed 's/^/      /'
  die "apt update failed (no internet, or a broken package source)."
fi
echo "$out" | grep -E '^(W|E):' | sed 's/^/      /' || true
ok "Up to date with the package servers"

PLAN="$(apt-get -s -o Debug::NoLocking=1 full-upgrade 2>/dev/null)"
UPGRADES="$(grep '^Inst ' <<<"$PLAN" | awk '{print $2}' || true)"
REMOVALS="$(grep '^Remv ' <<<"$PLAN" | awk '{print $2}' || true)"
N="$(grep -c . <<<"$UPGRADES" || true)"

if [ "$N" = 0 ]; then
  rm -f "$CACHE/pi-dashboard-updates"
  ok "Nothing to install. This Pi is fully up to date."
  echo "RESULT ok 0"
  exit 0
fi

step "$N packages will be updated"
head -n 40 <<<"$UPGRADES" | paste -sd ' ' | fold -s -w 100 | sed 's/^/      /'
[ "$N" -gt 40 ] && echo "      … and $((N - 40)) more"
if [ -n "$REMOVALS" ]; then
  warn "These will be removed because the updates replace them:"
  paste -sd ' ' <<<"$REMOVALS" | fold -s -w 100 | sed 's/^/      /'
fi

# ------------------------------------------------------------------ install
step "Installing (this can take a while, especially on a Pi Zero)"
START=$(date +%s)
if ! "${APT[@]}" -y full-upgrade </dev/null 2>&1 \
     | { grep --line-buffered -E '^(Setting up|Removing|E:|W:|dpkg:|Errors were)' || true; } \
     | sed -u 's/^Setting up /  · /; s/^Removing /  - /'; then
  rm -f "$CACHE/pi-dashboard-updates"
  die "The update stopped with an error (see above). Run it again; if it keeps failing, run 'sudo apt full-upgrade' on the Pi to see the details."
fi
ok "Installed $N updates in $(( ($(date +%s) - START + 59) / 60 )) min"

step "Tidying up"
"${APT[@]}" clean </dev/null >/dev/null 2>&1 || true
ok "Downloaded package files removed"
rm -f "$CACHE/pi-dashboard-updates"     # the dashboard recounts pending updates on its next check

# ------------------------------------------------------------------ restart needed?
if [ -f /var/run/reboot-required ] || grep -qE '^(linux-image|linux-headers|raspberrypi-kernel|raspi-firmware|raspberrypi-bootloader|rpi-eeprom|libc6|systemd)$' <<<"$UPGRADES"; then
  touch "$CACHE/pi-dashboard-reboot"
  warn "A restart is needed to finish (kernel, firmware or core system updates). Use ⋯ → Reboot when convenient."
else
  ok "No restart needed"
fi

echo "$(date '+%Y-%m-%d %H:%M:%S') installed $N updates" >> "$HOME/.pi-updates.log"
echo "RESULT ok $N"
exit 0
}
