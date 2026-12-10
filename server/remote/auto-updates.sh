#!/bin/bash
# Runs ON a Pi (streamed over SSH by the dashboard): turns automatic security updates on or off.
#   auto-updates.sh on    install unattended-upgrades and let it install security updates every day
#   auto-updates.sh off   stop installing by itself (the package stays, so turning it back on is quick)
# Only security updates, never a restart by itself (the dashboard shows when one is due), and never
# "autoremove": on Raspberry Pi OS that can take desktop parts with it.
set -uo pipefail
export DEBIAN_FRONTEND=noninteractive
say() { echo "==> $*"; }
die() { echo "✗ $*"; exit 1; }
sudo -n true 2>/dev/null || die "This user needs passwordless sudo."

PERIODIC=/etc/apt/apt.conf.d/20auto-upgrades
OURS=/etc/apt/apt.conf.d/52laezy-dashboard

case "${1:-}" in
on)
    if ! dpkg -s unattended-upgrades >/dev/null 2>&1; then
        say "Installing unattended-upgrades"
        sudo -n apt-get update -qq || true
        sudo -n apt-get install -y -qq unattended-upgrades || die "Couldn't install unattended-upgrades"
    fi
    say "Turning on daily security updates"
    printf 'APT::Periodic::Update-Package-Lists "1";\nAPT::Periodic::Unattended-Upgrade "1";\nAPT::Periodic::AutocleanInterval "7";\n' \
        | sudo -n tee "$PERIODIC" >/dev/null
    printf '// Written by Laezy Dashboard. Security updates only, no restarts, no autoremove.\nUnattended-Upgrade::Automatic-Reboot "false";\nUnattended-Upgrade::Remove-Unused-Dependencies "false";\nUnattended-Upgrade::Remove-New-Unused-Dependencies "false";\nUnattended-Upgrade::MinimalSteps "true";\n' \
        | sudo -n tee "$OURS" >/dev/null
    sudo -n systemctl enable --now apt-daily.timer apt-daily-upgrade.timer >/dev/null 2>&1 || true
    say "Checking the setup (dry run)"
    sudo -n unattended-upgrade --dry-run 2>&1 | tail -n 5
    next=$(systemctl show apt-daily-upgrade.timer -p NextElapseUSecRealtime --value 2>/dev/null)
    say "✓ On. Security updates install by themselves every day${next:+ (next: $next)}."
    ;;
off)
    say "Turning off automatic updates"
    printf 'APT::Periodic::Update-Package-Lists "1";\nAPT::Periodic::Unattended-Upgrade "0";\n' | sudo -n tee "$PERIODIC" >/dev/null
    say "✓ Off. Updates now install only when you press Install updates."
    ;;
*)
    die "usage: auto-updates.sh on|off" ;;
esac
