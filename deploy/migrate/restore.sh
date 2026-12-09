#!/usr/bin/env bash
# Step 2 of moving the web Pi to 64-bit Raspberry Pi OS. Run it ON the freshly flashed Pi, as the same
# user as before (laezy), with the file that backup.sh made:
#
#     bash restore.sh ~/webpi-backup-<host>-<time>.tar
#     bash restore.sh --check ~/webpi-backup-....tar      # only compare with how things were (after the reboot)
#
# What it does, in order (safe to run again if it stops halfway):
#   1. installs the programs the old Pi had (apache2, certbot, git, ...), skipping ones that no longer exist
#   2. puts back the web server config, HTTPS certificates, /var/www, SSH keys (so nothing complains about a
#      new fingerprint), sudo rules, cron jobs, firewall rules, your services and your home folder
#   3. rebuilds what was 32-bit: Python environments (same packages), Node via nvm (same versions)
#   4. starts everything and checks every site answers like it did before the move
{
set -euo pipefail

step() { echo; echo "==> $*"; }
ok()   { echo "  ✓ $*"; }
warn() { echo "  ! $*"; WARNINGS+=("$*"); }
die()  { echo "  ✗ $*"; exit 1; }
WARNINGS=()

# Long steps write to a log; this shows a line every 20 s so they don't look stuck.
#   logged <log file> <command...>   (returns the command's exit code)
logged() {
  local log="$1"; shift
  "$@" >> "$log" 2>&1 &
  local pid=$! secs=0
  while kill -0 "$pid" 2>/dev/null; do
    sleep 2; secs=$((secs + 2))
    if [ $((secs % 20)) -eq 0 ]; then
      printf '    … %3ds  %s\n' "$secs" "$(tail -n 1 "$log" 2>/dev/null | tr -d '\r' | cut -c1-90)"
    fi
  done
  wait "$pid"
}

CHECK_ONLY=0
if [ "${1:-}" = "--check" ]; then CHECK_ONLY=1; shift; fi
TAR="${1:-}"
[ -n "$TAR" ] && [ -f "$TAR" ] || die "Give the backup file: bash restore.sh ~/webpi-backup-....tar"
[ "$(id -u)" -ne 0 ] || die "Run as your normal user (not sudo); the script uses sudo itself."
if ! sudo -n true 2>/dev/null; then
  echo "  ✗ This user needs passwordless sudo, like on the old Pi (newer Raspberry Pi OS asks for a password). Turn it on with:"
  echo "    echo \"$(id -un) ALL=(ALL) NOPASSWD: ALL\" > /tmp/nopasswd && sudo visudo -cf /tmp/nopasswd && sudo install -m 440 /tmp/nopasswd /etc/sudoers.d/010_$(id -un)-nopasswd"
  echo "  then run this script again."
  exit 1
fi

ME="$(id -un)"
WORK="$HOME/pi-migration/restore"
mkdir -p "$WORK" && chmod 700 "$HOME/pi-migration"

# ------------------------------------------------------------------ open the backup
if [ -f "$TAR.sha256" ] && command -v sha256sum >/dev/null; then
  (cd "$(dirname "$TAR")" && sha256sum -c --quiet "$(basename "$TAR").sha256") || die "The backup file is damaged (checksum doesn't match). Copy it again."
fi
DIR="$(tar -tf "$TAR" | sed -n '1s#/.*##p')"          # sed reads to the end: no broken pipe
[ -d "$WORK/$DIR" ] || tar -xf "$TAR" -C "$WORK"
B="$WORK/$DIR"
INV="$B/inventory"
[ -f "$INV/system.env" ] || die "That file isn't a backup made by backup.sh."
old() { sed -n "0,/^$1=/s/^$1=//p" "$INV/system.env"; }
OLD_USER="$(old user)"; OLD_HOME="$(old home)"; OLD_HOST="$(old host)"; OLD_CODENAME="$(old codename)"
STAGE=/var/tmp/pi-migration-stage      # root-owned on purpose: it holds /etc and /root as they were

# ------------------------------------------------------------------ checks (also the end of a full run)
check() {
  step "Comparing with how the old Pi was"
  local bad=0
  printf '  %-34s %-8s %s\n' "SITE" "BEFORE" "NOW"
  while IFS=$'\t' read -r d before; do
    now=$(curl -sk -o /dev/null -m 10 -w '%{http_code}' --resolve "$d:443:127.0.0.1" "https://$d/" || echo 000)
    mark="✓"; [ "$now" = "$before" ] || { mark="✗"; bad=1; }
    printf '  %s %-32s %-8s %s\n' "$mark" "$d" "$before" "$now"
  done < "$INV/sites-before.tsv"

  local missing=()
  while read -r addr proc; do
    port="${addr##*:}"
    sudo -n ss -tlnH "sport = :$port" 2>/dev/null | grep -q . || missing+=("$port ($(sed -E 's/.*\(\("([^"]+)".*/\1/' <<<"$proc"))")
  done < <(awk '{n=split($1,a,":"); if (!seen[a[n]]++) print}' "$INV/listening.txt")
  if [ ${#missing[@]} -eq 0 ]; then ok "Every port that was open before is open again"
  else warn "Not listening any more: ${missing[*]}. If one of them is your API, start it (or reboot: @reboot cron jobs only run at boot)."; bad=1; fi

  local failed
  failed="$(systemctl --failed --no-legend --plain 2>/dev/null | awk '{print $1}' | paste -sd' ')"
  if [ -z "$failed" ]; then ok "No failed services"; else warn "Failed services: $failed (journalctl -u <name> -n 30)"; bad=1; fi

  if curl -fs -m 5 http://127.0.0.1:8765/api/health >/dev/null 2>&1; then ok "Dashboard API answers"
  else warn "The dashboard API isn't answering (journalctl -u pi-dashboard -n 30)"; bad=1; fi

  if [ -d /etc/letsencrypt/live ] && command -v certbot >/dev/null; then
    if sudo -n certbot renew --dry-run -q >/dev/null 2>&1; then ok "HTTPS certificates can renew"
    else warn "certbot renew --dry-run failed. Run it by hand to see why (DNS and ports 80/443 must reach this Pi)."; bad=1; fi
  fi
  return $bad
}

if [ "$CHECK_ONLY" = 1 ]; then
  check && ok "All good." || true
  [ ${#WARNINGS[@]} -eq 0 ] || { echo; printf '  ! %s\n' "${WARNINGS[@]}"; }
  exit 0
fi

# ------------------------------------------------------------------ preconditions
step "Checking this is the new 64-bit system"
ARCH="$(dpkg --print-architecture)"
case "$ARCH" in arm64|amd64) ok "64-bit ($ARCH), $(. /etc/os-release && echo "$PRETTY_NAME")" ;;
  *) die "This system is still $ARCH (32-bit). Flash the 64-bit Raspberry Pi OS and try again." ;; esac
[ "$ME" = "$OLD_USER" ] || die "The old Pi's user was $OLD_USER, you're $ME. Create $OLD_USER in Raspberry Pi Imager (settings) and log in as that user."
[ "$HOME" = "$OLD_HOME" ] || die "Your home folder is $HOME but was $OLD_HOME."
NEW_CODENAME="$(. /etc/os-release && echo "${VERSION_CODENAME:-}")"
[ "$NEW_CODENAME" = "$OLD_CODENAME" ] || warn "The old Pi ran Debian $OLD_CODENAME, this one runs $NEW_CODENAME. Most things carry over; the script skips packages that were renamed and tells you."
curl -fsI -m 10 https://github.com >/dev/null 2>&1 || die "No internet connection (needed for packages, nvm and Python packages)."
if [ "$(hostname)" != "$OLD_HOST" ]; then
  # /etc/hosts first, so sudo can still look the new name up
  if grep -q '^127\.0\.1\.1' /etc/hosts; then sudo -n sed -i "s/^127\.0\.1\.1.*/127.0.1.1\t$OLD_HOST/" /etc/hosts
  else echo "127.0.1.1	$OLD_HOST" | sudo -n tee -a /etc/hosts >/dev/null; fi
  sudo -n hostnamectl set-hostname "$OLD_HOST"
  ok "Hostname set to $OLD_HOST, like before"
fi

# ------------------------------------------------------------------ 1. programs
step "Installing the programs the old Pi had (10-30 minutes; full output: $WORK/apt.log)"
sudo -n apt-get update -qq || die "apt-get update failed. Check the internet connection and try again."
grep -vE ':armhf$|^raspberrypi-kernel|^linux-(image|headers)|^firmware-|^libraspberrypi|armhf|^raspi-copies-and-fills$' "$INV/packages-manual.txt" | sort -u > "$WORK/wanted.txt"
apt-cache pkgnames 2>/dev/null | sort -u > "$WORK/available.txt"
comm -12 "$WORK/wanted.txt" "$WORK/available.txt" > "$WORK/install.txt"
comm -23 "$WORK/wanted.txt" "$WORK/available.txt" > "$WORK/unavailable.txt"
APT=(sudo -n env DEBIAN_FRONTEND=noninteractive apt-get install -y -q -o Dpkg::Options::=--force-confold -o DPkg::Lock::Timeout=600)
if logged "$WORK/apt.log" xargs -a "$WORK/install.txt" "${APT[@]}"; then
  ok "$(wc -l < "$WORK/install.txt") packages in place"
else
  warn "Installing them all at once failed; trying one by one (slower)"
  : > "$WORK/apt-failed.txt"
  while read -r p; do "${APT[@]}" "$p" >> "$WORK/apt.log" 2>&1 || echo "$p" >> "$WORK/apt-failed.txt"; done < "$WORK/install.txt"
  [ -s "$WORK/apt-failed.txt" ] && warn "Couldn't install: $(paste -sd' ' "$WORK/apt-failed.txt") (see $WORK/apt.log)"
fi
[ -s "$WORK/unavailable.txt" ] && warn "Not available on this OS (renamed or 32-bit only), skipped: $(paste -sd' ' "$WORK/unavailable.txt")"
while read -r g; do
  [ "$g" = "$ME" ] && continue
  getent group "$g" >/dev/null && ! id -nG | grep -qw "$g" && sudo -n usermod -aG "$g" "$ME"
done < <(tr ' ' '\n' < "$INV/groups.txt")
ok "Group memberships restored ($(paste -sd' ' "$INV/groups.txt"))"
if grep -qs '^/usr/lib/arm-linux-gnueabihf/' /etc/ld.so.preload; then
  sudo -n sed -i 's|^/usr/lib/arm-linux-gnueabihf/|#&|' /etc/ld.so.preload
  ok "Turned off a 32-bit library in /etc/ld.so.preload (it only printed warnings on 64-bit)"
fi

# ------------------------------------------------------------------ 2. files
step "Unpacking the backup"
sudo -n mkdir -p "$STAGE"
[ -e "$STAGE/.unpacked" ] || { sudo -n tar --numeric-owner --acls --xattrs -xzf "$B/files.tar.gz" -C "$STAGE" && sudo -n touch "$STAGE/.unpacked"; }
ok "Unpacked"

has() { sudo -n test -e "$STAGE$1"; }
add_new() { [ -f "$1" ] && ! sudo -n test -e "$2/$(basename "$1")" && sudo -n cp "$1" "$2/"; return 0; }   # never overwrite
put_dir() {   # put_dir /etc/apache2  -> make it exactly like the old one
  has "$1" || return 0
  sudo -n mkdir -p "$1"
  sudo -n rsync -a --delete "$STAGE$1/" "$1/"
}

step "Web server, certificates and websites"
for s in apache2 nginx; do sudo -n systemctl stop "$s" 2>/dev/null || true; done
# Installing a web server starts it at boot. One the old Pi had installed but not running would grab
# ports 80/443 first and keep the real one from starting, so keep those off, like before.
for s in apache2 nginx; do
  if ! grep -qw "$s" "$INV/webserver.txt" && systemctl list-unit-files "$s.service" >/dev/null 2>&1; then
    sudo -n systemctl disable "$s" >/dev/null 2>&1 && ok "$s is installed but stays off, like on the old Pi"
  fi
done
if command -v apache2ctl >/dev/null; then
  put_dir /etc/apache2
  # a module whose package doesn't exist any more (e.g. a PHP version) would stop Apache from starting
  while read -r link; do
    warn "Apache module $(basename "$link") isn't available here; turned it off"
    sudo -n rm -f "$link"
  done < <(sudo -n find /etc/apache2/mods-enabled -xtype l 2>/dev/null)
  ok "/etc/apache2"
fi
command -v nginx >/dev/null && { put_dir /etc/nginx; ok "/etc/nginx"; }
put_dir /etc/letsencrypt && has /etc/letsencrypt && ok "HTTPS certificates ($(sudo -n ls /etc/letsencrypt/live 2>/dev/null | grep -vc README || true))"
put_dir /var/www && ok "/var/www ($(ls /var/www | paste -sd' '))"

step "SSH, sudo, cron, mail, firewall"
if has /etc/ssh; then
  for k in "$STAGE"/etc/ssh/ssh_host_*; do [ -e "$k" ] && sudo -n cp -a "$k" /etc/ssh/; done
  if [ -f /etc/ssh/sshd_config ] && has /etc/ssh/sshd_config && command -v sshd >/dev/null \
     && ! sudo -n cmp -s "$STAGE/etc/ssh/sshd_config" /etc/ssh/sshd_config; then
    sudo -n cp /etc/ssh/sshd_config /etc/ssh/sshd_config.new-os
    sudo -n cp "$STAGE/etc/ssh/sshd_config" /etc/ssh/sshd_config
    sudo -n sshd -t 2>/dev/null || { sudo -n cp /etc/ssh/sshd_config.new-os /etc/ssh/sshd_config; warn "Your old sshd_config doesn't work on this OS; kept the new default"; }
  fi
  if [ -d /etc/ssh/sshd_config.d ]; then
    for f in "$STAGE"/etc/ssh/sshd_config.d/*; do add_new "$f" /etc/ssh/sshd_config.d; done
  fi
  if command -v sshd >/dev/null; then sudo -n sshd -t && sudo -n systemctl reload ssh 2>/dev/null || true; fi
  ok "SSH host keys (your PC and the dashboard won't see a new fingerprint)"
fi
for f in "$STAGE"/etc/sudoers.d/*; do
  [ -f "$f" ] || continue
  n="$(basename "$f")"
  [ -e "/etc/sudoers.d/$n" ] && continue
  if sudo -n visudo -cqf "$f"; then sudo -n install -m 440 "$f" "/etc/sudoers.d/$n"; ok "sudo rule $n"
  else warn "sudo rule $n is invalid here; skipped"; fi
done
for f in "$STAGE"/etc/udev/rules.d/*; do add_new "$f" /etc/udev/rules.d; done
sudo -n udevadm control --reload 2>/dev/null || true
while read -r f; do [ -n "$f" ] && add_new "$STAGE/etc/cron.d/$f" /etc/cron.d; done < "$INV/custom-cron.d.txt"
grep -qvE '^\s*(#|$)' "$INV/cron-user.txt" && crontab "$INV/cron-user.txt" && ok "Your cron jobs"
grep -qvE '^\s*(#|$)' "$INV/cron-root.txt" && sudo -n crontab "$INV/cron-root.txt" && ok "root's cron jobs"
for f in /etc/msmtprc /etc/aliases /etc/mail.rc; do has "$f" && sudo -n cp -a "$STAGE$f" "$f" && ok "$f"; done
if has /etc/environment; then
  while IFS= read -r line; do
    [ -n "$line" ] && ! grep -qxF "$line" /etc/environment && echo "$line" | sudo -n tee -a /etc/environment >/dev/null
  done < <(sudo -n cat "$STAGE/etc/environment")
fi
while IFS= read -r line; do                          # custom /etc/hosts entries
  case "$line" in ''|\#*|127.0.0.1*|127.0.1.1*|::1*|ff02*|fe00*) continue ;; esac
  grep -qxF "$line" /etc/hosts || echo "$line" | sudo -n tee -a /etc/hosts >/dev/null
done < <(sudo -n cat "$STAGE/etc/hosts" 2>/dev/null)
for f in "$STAGE"/etc/logrotate.d/*; do add_new "$f" /etc/logrotate.d; done
if grep -q 'Status: active' "$INV/ufw.txt" && command -v ufw >/dev/null; then
  for r in "$STAGE"/etc/ufw/user*.rules; do [ -e "$r" ] && sudo -n cp "$r" /etc/ufw/; done
  if sudo -n grep -qE -- '--dport 22 |dport 22$|OpenSSH' /etc/ufw/user.rules; then
    sudo -n ufw --force enable >/dev/null && ok "Firewall on, with the same rules"
  else
    warn "Firewall rules copied but NOT turned on: they don't allow SSH, and turning them on could lock you out. Check: sudo ufw show added"
  fi
fi
extra_mounts="$(sudo -n grep -vE '^\s*(#|$)|\s/boot|\s/\s|proc' "$STAGE/etc/fstab" 2>/dev/null || true)"
[ -z "$extra_mounts" ] || warn "The old /etc/fstab mounted more drives (not restored): $extra_mounts"
for f in "$STAGE"/etc/apt/sources.list.d/*; do
  [ -f "$f" ] && [ ! -e "/etc/apt/sources.list.d/$(basename "$f")" ] && warn "The old Pi had the package source $(basename "$f") (not added; Node comes from nvm below)"
done

step "Apps with their own installers"
# Pi-hole and Tailscale don't come from Raspberry Pi OS: put their settings back, then their installers pick them up.
if has /etc/pihole; then
  sudo -n rsync -a "$STAGE/etc/pihole/" /etc/pihole/
  has /etc/dnsmasq.d && sudo -n rsync -a "$STAGE/etc/dnsmasq.d/" /etc/dnsmasq.d/
  if command -v pihole >/dev/null; then ok "Pi-hole settings"
  else warn "Pi-hole's settings are back in /etc/pihole. Install it with them: curl -sSL https://install.pi-hole.net -o /tmp/ph.sh && sudo bash /tmp/ph.sh --unattended"; fi
fi
if has /var/lib/tailscale; then
  command -v tailscaled >/dev/null && sudo -n systemctl stop tailscaled 2>/dev/null || true
  sudo -n rsync -a "$STAGE/var/lib/tailscale/" /var/lib/tailscale/
  if command -v tailscaled >/dev/null; then sudo -n systemctl start tailscaled 2>/dev/null || true; ok "Tailscale (same machine, no new sign-in)"
  else warn "Tailscale's state is back in /var/lib/tailscale. Install it and it rejoins as the same machine: curl -fsSL https://tailscale.com/install.sh | sh"; fi
fi
for f in /etc/webhook.conf /etc/default/webhook; do has "$f" && sudo -n cp -a "$STAGE$f" "$f" && ok "$f"; done
has /etc/webhook && sudo -n rsync -a "$STAGE/etc/webhook/" /etc/webhook/ && ok "/etc/webhook"

step "Your home folder"
sudo -n rsync -a "$STAGE$OLD_HOME/" "$HOME/"
sudo -n chown -R "$ME:$(id -gn)" "$HOME"
if [ -d "$B/sqlite" ]; then             # the consistent database copies win over the files copied live
  (cd "$B/sqlite" && find . -type f) | while read -r rel; do
    target="/${rel#./}"
    case "$target" in "$HOME"/*) cp "$B/sqlite/$rel" "$target" ;; esac
  done
fi
chmod 700 "$HOME/.ssh" 2>/dev/null || true
find "$HOME/.ssh" -type f -name 'id_*' ! -name '*.pub' -exec chmod 600 {} + 2>/dev/null || true
ok "$(du -sh "$HOME" 2>/dev/null | cut -f1) restored"
if has /root; then
  sudo -n rsync -a "$STAGE/root/" /root/
  ok "/root"
fi

step "Your services"
while read -r u; do
  [ -n "$u" ] || continue
  sudo -n cp "$STAGE/etc/systemd/system/$u" "/etc/systemd/system/$u"
  ok "$u"
done < "$INV/custom-units.txt"
while read -r d; do
  [ -n "$d" ] && sudo -n test -d "$STAGE/etc/systemd/system/$d" && sudo -n rsync -a "$STAGE/etc/systemd/system/$d/" "/etc/systemd/system/$d/"
done < "$INV/dropins.txt"
sudo -n systemctl daemon-reload

# ------------------------------------------------------------------ 3. rebuild what was 32-bit
step "Node"
if grep -q '^nvm=yes' "$INV/node.env"; then
  export NVM_DIR="$HOME/.nvm"
  if [ ! -s "$NVM_DIR/nvm.sh" ]; then
    git clone -q https://github.com/nvm-sh/nvm.git "$NVM_DIR"
    git -C "$NVM_DIR" -c advice.detachedHead=false checkout -q "$(git -C "$NVM_DIR" describe --abbrev=0 --tags --match 'v[0-9]*' "$(git -C "$NVM_DIR" rev-list --tags --max-count=1)")"
  fi
  # shellcheck disable=SC1091
  set +u; . "$NVM_DIR/nvm.sh"; set -u
  for v in $(sed -n 's/^nvm_versions=//p' "$INV/node.env"); do
    set +u; logged "$WORK/node.log" nvm install "$v" && ok "Node $v" || warn "Couldn't install Node $v with nvm (see $WORK/node.log)"; set -u
  done
  def="$(sed -n 's/^nvm_default=//p' "$INV/node.env")"
  [ -z "$def" ] || { set +u; nvm alias default "$def" >/dev/null; set -u; }
  set +u; nvm use default >/dev/null 2>&1 || true; set -u     # the installs ran in the background: switch this shell over
  grep -q 'NVM_DIR' "$HOME/.bashrc" 2>/dev/null || printf '\nexport NVM_DIR="$HOME/.nvm"\n[ -s "$NVM_DIR/nvm.sh" ] && . "$NVM_DIR/nvm.sh"\n' >> "$HOME/.bashrc"
elif grep -q '^node=' "$INV/node.env"; then
  command -v node >/dev/null || "${APT[@]}" nodejs npm >> "$WORK/apt.log" 2>&1 || true
  command -v node >/dev/null && ok "Node $(node -v) from Raspberry Pi OS" || warn "Node isn't installed"
else
  ok "The old Pi didn't use Node"
fi
if command -v npm >/dev/null && [ -s "$INV/npm-global.txt" ]; then
  timeout 900 xargs -a "$INV/npm-global.txt" npm install -g --no-fund --no-audit --loglevel=error >/dev/null 2>&1 \
    && ok "Global npm tools: $(paste -sd' ' "$INV/npm-global.txt")" || warn "Couldn't reinstall global npm tools: $(paste -sd' ' "$INV/npm-global.txt")"
fi

step "Python environments"
while IFS=$'\t' read -r v idx ver sysp; do
  req="$INV/venvs/$idx.txt"
  SUDO=(); case "$v" in "$HOME"/*) ;; *) SUDO=(sudo -n) ;; esac
  args=(); [ "$sysp" = "true" ] && args=(--system-site-packages)
  [ -x "$v/bin/python" ] && "$v/bin/python" -c 'import sys' 2>/dev/null || { "${SUDO[@]}" rm -rf "$v"; "${SUDO[@]}" python3 -m venv "${args[@]}" "$v"; }
  "${SUDO[@]}" "$v/bin/pip" install -q --disable-pip-version-check --upgrade pip >/dev/null 2>&1 || true
  echo "  ${v/#$HOME/\~}: installing $(grep -c . "$req" 2>/dev/null || true) packages"
  : > "$WORK/pip-$idx.log"
  if [ ! -s "$req" ] || logged "$WORK/pip-$idx.log" "${SUDO[@]}" "$v/bin/pip" install --disable-pip-version-check --progress-bar off -r "$req"; then
    ok "${v/#$HOME/\~} ($(grep -c . "$req" 2>/dev/null || true) packages, was Python $ver, now $("$v/bin/python" -V 2>&1 | awk '{print $2}'))"
  else
    # exact versions can be missing for 64-bit / a newer Python: install the same packages, newest that fit
    sed -E 's/[=<>~!]=.*$//; s/ @ .*$//' "$req" | grep -v '^-e ' > "$WORK/req-$idx-loose.txt"
    if logged "$WORK/pip-$idx.log" "${SUDO[@]}" "$v/bin/pip" install --disable-pip-version-check --progress-bar off -r "$WORK/req-$idx-loose.txt"; then
      warn "${v/#$HOME/\~}: some exact versions weren't available, installed the nearest ones (old list: $req)"
    else
      warn "${v/#$HOME/\~}: some packages didn't install (see $WORK/pip-$idx.log)"
    fi
  fi
done < "$INV/venvs.tsv"

step "Node modules for services that run from source"
while read -r u; do
  [ -n "$u" ] || continue
  wd="$(sed -n '0,/^WorkingDirectory=/s/^WorkingDirectory=//p' "/etc/systemd/system/$u")"
  [ -n "$wd" ] && [ -f "$wd/package.json" ] && [ ! -d "$wd/node_modules" ] || continue
  if (cd "$wd" && if [ -f package-lock.json ]; then timeout 1800 npm ci --no-audit --no-fund --loglevel=error; else npm install --no-audit --no-fund --loglevel=error; fi) >/dev/null 2>&1
  then ok "$u: npm packages installed in $wd"; else warn "$u: npm install failed in $wd"; fi
done < "$INV/custom-units.txt"
ok "Websites rebuild their own node_modules on their next deploy"

# ------------------------------------------------------------------ 4. start
step "Starting everything"
while read -r u; do
  [ -n "$u" ] || continue
  if grep -qx "$u" "$INV/enabled-units.txt"; then
    sudo -n systemctl enable --now "$u" >/dev/null 2>&1 && ok "$u running" || warn "$u didn't start (journalctl -u $u -n 30)"
  fi
done < "$INV/custom-units.txt"
for s in apache2 nginx; do
  grep -qw "$s" "$INV/webserver.txt" || continue
  if [ "$s" = apache2 ] && ! sudo -n apache2ctl configtest >/dev/null 2>&1; then
    warn "Apache's config has a problem here:"; sudo -n apache2ctl configtest 2>&1 | sed -n '1,6s/^/      /p' || true
  fi
  if [ "$s" = nginx ] && ! sudo -n nginx -t >/dev/null 2>&1; then
    warn "nginx's config has a problem here:"; sudo -n nginx -t 2>&1 | sed -n '1,6s/^/      /p' || true
  fi
  sudo -n systemctl enable --now "$s" >/dev/null 2>&1 && ok "$s running" || warn "$s didn't start"
done
sudo -n systemctl restart cron 2>/dev/null || true

check || true

echo
if [ ${#WARNINGS[@]} -gt 0 ]; then
  echo "  Things to look at:"
  printf '    - %s\n' "${WARNINGS[@]}"
  echo
fi
echo "  Next: sudo reboot. That starts anything launched by @reboot cron jobs (like your API). Then run:"
echo "    bash restore.sh --check $TAR"
echo "  When everything checks out, delete the copies that hold your keys:"
echo "    sudo rm -rf $STAGE ~/pi-migration $TAR"
echo "RESULT done"
}
