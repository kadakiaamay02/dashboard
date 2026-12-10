#!/usr/bin/env bash
# Step 1 of moving the web Pi to a new OS (32-bit -> 64-bit Raspberry Pi OS). Run it ON the web Pi:
#
#     bash ~/dashboard/deploy/migrate/backup.sh
#
# It changes nothing on the Pi. It writes one file, ~/pi-migration/webpi-backup-<host>-<time>.tar, with:
#   - an inventory: packages, services, cron jobs, open ports, web sites, certificates, git repos,
#     Python environments, Node versions, and how each site answers right now (to compare afterwards)
#   - everything that can't be re-installed: web server config, HTTPS certificates, /var/www, your home
#     folder (code, .env files, databases), SSH keys, custom services, cron jobs, firewall rules
# Left out because they're tied to 32-bit and get rebuilt by restore.sh: Python venvs, node_modules,
# nvm's Node, caches, Ollama.
#
# The file holds secrets (private keys, .env files): keep it private and delete it when you're done.
#
# The dashboard's nightly backups use the same script, streamed over SSH, in two parts that it puts together
# on its backup drive into the same file this makes (so restore.sh works on those too):
#     backup.sh --part inventory   the inventory and database copies, as a tar on stdout
#     backup.sh --part files       the files, as files.tar.gz on stdout
# Nothing is written to this Pi's own card then, and the messages go to stderr.
{
set -euo pipefail
PART=""
if [ "${1:-}" = "--part" ]; then
  PART="${2:-}"
  case "$PART" in inventory|files) ;; *) echo "usage: backup.sh [--part inventory|files]" >&2; exit 2 ;; esac
  exec 3>&1 1>&2                       # stdout carries the data; every message goes to stderr
fi

step() { echo; echo "==> $*"; }
ok()   { echo "  ✓ $*"; }
warn() { echo "  ! $*"; WARNINGS+=("$*"); }
die()  { echo "  ✗ $*"; exit 1; }
WARNINGS=()
list() { if [ -s "$1" ]; then paste -sd' ' "$1"; else echo none; fi; }

[ "$(id -u)" -ne 0 ] || die "Run as your normal user (not sudo); the script uses sudo itself."
sudo -n true 2>/dev/null || die "This user needs passwordless sudo."
command -v dpkg >/dev/null || die "This only works on Raspberry Pi OS / Debian."

ME="$(id -un)"
HOST="$(hostname)"
STAMP="$(date '+%Y%m%d-%H%M')"
ROOT="$HOME/pi-migration"
if [ -n "$PART" ]; then
  ROOT="$(mktemp -d /var/tmp/pi-backup.XXXXXX)"     # small: inventory and database copies only
  trap 'rm -rf "$ROOT"' EXIT
fi
OUT="webpi-backup-$HOST-$STAMP"
W="$ROOT/$OUT"
INV="$W/inventory"
mkdir -p "$INV/venvs" "$W/sqlite"
chmod 700 "$ROOT"

if [ "$PART" != files ]; then
# ------------------------------------------------------------------ inventory
step "Taking stock of this Pi"
PRETTY_NAME="$(. /etc/os-release && echo "$PRETTY_NAME")"     # in a subshell: os-release sets NAME, VERSION...
CODENAME="$(. /etc/os-release && echo "${VERSION_CODENAME:-}")"
{
  echo "user=$ME"
  echo "uid=$(id -u)"
  echo "home=$HOME"
  echo "host=$HOST"
  echo "arch=$(dpkg --print-architecture)"
  echo "kernel=$(uname -r) ($(uname -m))"
  echo "os=$PRETTY_NAME"
  echo "codename=$CODENAME"
  echo "python=$(python3 -V 2>&1 | awk '{print $2}')"
  echo "ip=$(hostname -I 2>/dev/null | awk '{print $1}')"
  echo "made=$(date -Is)"
} > "$INV/system.env"
echo "  $PRETTY_NAME, $(dpkg --print-architecture), user $ME on $HOST"

apt-mark showmanual 2>/dev/null | sort > "$INV/packages-manual.txt"
dpkg-query -W -f='${Package}\t${Version}\n' > "$INV/packages-all.tsv"
ok "$(wc -l < "$INV/packages-manual.txt") packages you (or a setup script) installed"

id -nG > "$INV/groups.txt"

# Services: everything enabled, what's running, and which unit files aren't from a package (yours)
systemctl list-unit-files --type=service,timer --state=enabled --no-legend 2>/dev/null | awk '{print $1}' | sort > "$INV/enabled-units.txt"
systemctl list-units --type=service --state=running --no-legend --plain 2>/dev/null | awk '{print $1}' | sort > "$INV/running-units.txt"
: > "$INV/custom-units.txt"
for f in /etc/systemd/system/*.service /etc/systemd/system/*.timer /etc/systemd/system/*.path; do
  [ -f "$f" ] && [ ! -L "$f" ] || continue
  u="$(basename "$f")"
  [ "$u" = ollama.service ] && continue                 # set up fresh from the dashboard afterwards
  dpkg -S "$f" >/dev/null 2>&1 && continue               # belongs to a package: comes back with it
  echo "$u" >> "$INV/custom-units.txt"
done
: > "$INV/dropins.txt"
for d in /etc/systemd/system/*.d; do
  [ -d "$d" ] || continue
  case "$(basename "$d")" in ollama.service.d|*.wants|*.requires) continue ;; esac
  echo "$(basename "$d")" >> "$INV/dropins.txt"
done
ok "Your own services: $(list "$INV/custom-units.txt")"

crontab -l > "$INV/cron-user.txt" 2>/dev/null || : > "$INV/cron-user.txt"
# shellcheck disable=SC2024  # the output file is ours on purpose
sudo -n crontab -l > "$INV/cron-root.txt" 2>/dev/null || : > "$INV/cron-root.txt"
: > "$INV/custom-cron.d.txt"
for f in /etc/cron.d/*; do
  [ -f "$f" ] || continue
  dpkg -S "$f" >/dev/null 2>&1 || basename "$f" >> "$INV/custom-cron.d.txt"
done
n=$(cat "$INV/cron-user.txt" "$INV/cron-root.txt" | { grep -cvE '^\s*(#|$)' || true; })
ok "$n cron jobs$( [ -s "$INV/custom-cron.d.txt" ] && echo " plus /etc/cron.d: $(paste -sd' ' "$INV/custom-cron.d.txt")")"
grep -hE '^\s*@reboot' "$INV/cron-user.txt" "$INV/cron-root.txt" 2>/dev/null | sed 's/^/    starts at boot: /' || true

sudo -n ss -tlnpH 2>/dev/null | awk '{print $4, $6}' | sort -u > "$INV/listening.txt" || true
ok "Listening ports: $(awk '{n=split($1,a,":"); print a[n]}' "$INV/listening.txt" | sort -un | paste -sd' ')"

# Web server and sites
WEB=none
systemctl is-active --quiet apache2 2>/dev/null && WEB=apache2
systemctl is-active --quiet nginx 2>/dev/null && WEB="$WEB nginx"
echo "$WEB" > "$INV/webserver.txt"
if command -v apache2ctl >/dev/null; then
  # shellcheck disable=SC2024  # the output file is ours on purpose
  sudo -n apache2ctl -S > "$INV/apache-vhosts.txt" 2>&1 || true
  a2query -m 2>/dev/null | awk '{print $1}' | sort > "$INV/apache-mods.txt" || true
  ls /etc/apache2/sites-enabled > "$INV/apache-sites.txt" 2>/dev/null || true
fi
{
  grep -hoE '(namevhost|alias) [^ ]+' "$INV/apache-vhosts.txt" 2>/dev/null | awk '{print $2}' || true
  sudo -n grep -hsE '^\s*server_name\s' /etc/nginx/sites-enabled/* 2>/dev/null | sed 's/server_name//; s/;//' | tr ' ' '\n' || true
} | { grep -E '^[a-z0-9.-]+\.[a-z]{2,}$' || true; } | { grep -v '^www\.' || true; } | sort -u > "$INV/domains.txt"
: > "$INV/sites-before.tsv"
while read -r d; do
  code=$(curl -sk -o /dev/null -m 10 -w '%{http_code}' --resolve "$d:443:127.0.0.1" "https://$d/" || echo 000)
  printf '%s\t%s\n' "$d" "$code" >> "$INV/sites-before.tsv"
done < "$INV/domains.txt"
ok "Web server: $WEB · sites: $(awk '{printf "%s (%s) ", $1, $2}' "$INV/sites-before.tsv")"
# shellcheck disable=SC2024  # the output file is ours on purpose
sudo -n certbot certificates > "$INV/certs.txt" 2>&1 || true
ok "HTTPS certificates: $(grep -c 'Certificate Name' "$INV/certs.txt" || true)"

# shellcheck disable=SC2024  # the output file is ours on purpose
sudo -n ufw status verbose > "$INV/ufw.txt" 2>&1 || echo "ufw not installed" > "$INV/ufw.txt"
ok "Firewall: $(head -1 "$INV/ufw.txt")"

# Node
{
  if command -v node >/dev/null; then echo "node=$(node -v)"; echo "node_path=$(command -v node)"; fi
  if [ -d "$HOME/.nvm/versions/node" ]; then
    echo "nvm=yes"
    echo "nvm_versions=$(ls "$HOME/.nvm/versions/node" | paste -sd' ')"
    echo "nvm_default=$(cat "$HOME/.nvm/alias/default" 2>/dev/null || true)"
  fi
  if dpkg -S "$(command -v node 2>/dev/null || echo /nonexistent)" >/dev/null 2>&1; then echo "node_from=apt"; fi
} > "$INV/node.env"
if command -v npm >/dev/null; then
  npm ls -g --depth=0 --parseable 2>/dev/null | tail -n +2 | xargs -r -n1 basename | grep -vE '^(npm|corepack)$' > "$INV/npm-global.txt" || true
fi
ok "Node: $(grep -E '^(node|nvm_versions)=' "$INV/node.env" | paste -sd' ' || true)"

# Git repos (their files, including any uncommitted changes, are in the backup either way)
: > "$INV/repos.tsv"
while read -r g; do
  r="$(dirname "$g")"
  remote="$(git -C "$r" remote get-url origin 2>/dev/null | sed -E 's#://[^/@]+@#://#' || true)"
  branch="$(git -C "$r" rev-parse --abbrev-ref HEAD 2>/dev/null || echo '?')"
  dirty="$(git -C "$r" status --porcelain 2>/dev/null | wc -l)"
  ahead="$(git -C "$r" rev-list --count '@{u}..HEAD' 2>/dev/null || echo '?')"
  printf '%s\t%s\t%s\t%s\t%s\n' "$r" "$remote" "$branch" "$dirty" "$ahead" >> "$INV/repos.tsv"
  [ "$dirty" = 0 ] || warn "$r has $dirty changed files that aren't committed (they're in the backup, but consider committing them)"
  [ "$ahead" = 0 ] || [ "$ahead" = '?' ] || warn "$r has $ahead commits that aren't pushed to GitHub"
done < <(find "$HOME" -maxdepth 4 -name .git -type d -not -path '*/node_modules/*' 2>/dev/null | sort)
ok "Git repos: $(awk -F'\t' '{n=split($1,a,"/"); printf "%s ", a[n]}' "$INV/repos.tsv")"

fi   # inventory

# Python virtual environments: left out of the archive (32-bit), rebuilt from this list
EXCLUDES=()
: > "$INV/venvs.tsv"
i=0
while read -r cfg; do
  v="$(dirname "$cfg")"
  i=$((i + 1))
  ver="$(sed -n '0,/^version/s/^version[_info]* *= *//p' "$cfg")"
  sys="$(sed -n 's/^include-system-site-packages *= *//p' "$cfg")"
  if [ -x "$v/bin/python" ]; then
    "$v/bin/python" -m pip freeze --all 2>/dev/null | grep -vE '^(pip|setuptools|wheel|pkg[-_]resources)==' > "$INV/venvs/$i.txt" || true
  fi
  printf '%s\t%s\t%s\t%s\n' "$v" "$i" "${ver:-?}" "${sys:-false}" >> "$INV/venvs.tsv"
  EXCLUDES+=("--exclude=$v")
done < <(find "$HOME" /root -maxdepth 5 -name pyvenv.cfg -not -path '*/node_modules/*' 2>/dev/null | sort)
ok "Python environments to rebuild: $(cut -f1 "$INV/venvs.tsv" | sed "s#$HOME#~#" | paste -sd' ' || true)"

if [ "$PART" != files ]; then
# SQLite databases: a consistent copy even if an app is writing to it right now
dbs=0
while read -r db; do
  rel="${db#/}"
  mkdir -p "$W/sqlite/$(dirname "$rel")"
  if python3 - "$db" "$W/sqlite/$rel" <<'PY' 2>/dev/null; then dbs=$((dbs + 1)); fi
import sqlite3, sys
src = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
src.execute("select count(*) from sqlite_master")      # not a database -> error -> skipped
dst = sqlite3.connect(sys.argv[2]); src.backup(dst); dst.close(); src.close()
PY
done < <(find "$HOME" -maxdepth 4 -type f \( -name '*.db' -o -name '*.sqlite' -o -name '*.sqlite3' \) -size -500M -not -path '*/node_modules/*' 2>/dev/null)
ok "SQLite databases copied safely: $dbs"

du -xh --max-depth=2 "$HOME" 2>/dev/null | sort -h | tail -15 > "$INV/home-sizes.txt" || true
fi   # databases

if [ "$PART" = inventory ]; then
  tar -cf - -C "$ROOT" "$OUT" >&3
  ok "Inventory sent"
  exit 0
fi

# ------------------------------------------------------------------ archive
step "Packing the files (this takes a few minutes)"
PATHS=()
for p in /etc/apache2 /etc/nginx /etc/letsencrypt /var/www /etc/systemd/system /etc/sudoers.d /etc/udev/rules.d \
         /etc/cron.d /var/spool/cron/crontabs /etc/msmtprc /etc/aliases /etc/mail.rc /etc/hosts /etc/hostname \
         /etc/ufw /etc/fstab /etc/logrotate.d /etc/apt/sources.list.d /etc/environment /etc/ssh /root "$HOME" \
         /etc/pihole /etc/dnsmasq.d /var/lib/tailscale /etc/webhook.conf /etc/webhook /etc/default/webhook; do   # apps with their own installers
  sudo -n test -e "$p" && PATHS+=("$p")
done
EXCLUDES+=(--exclude=node_modules --exclude=.npm --exclude="$HOME/.nvm" --exclude=.cache --exclude=.angular
           --exclude=__pycache__ --exclude="$ROOT" --exclude="$HOME/.local/share/Trash" --exclude=.vscode-server
           --exclude="$HOME/.ollama" --exclude=/root/.ollama --exclude="$HOME/.local/lib" --exclude=/root/.local/lib
           --exclude=.rustup --exclude=.cargo --exclude=.bun --exclude=.local/share/uv --exclude=.gradle --exclude=go/pkg)
if [ "$PART" = files ]; then                     # straight to stdout, gently: this runs at night next to live sites
  set +e
  nice -n 19 ionice -c3 sudo -n tar --numeric-owner --acls --xattrs --warning=no-file-changed --ignore-failed-read \
    -czf - "${EXCLUDES[@]}" "${PATHS[@]}" 2> >(grep -v 'Removing leading' >&2) >&3
  rc=$?
  [ "$rc" -le 1 ] || die "Packing failed (tar exit $rc)"
  ok "Files sent"
  exit 0
fi
set +e
sudo -n tar --numeric-owner --acls --xattrs --warning=no-file-changed --ignore-failed-read \
  -czf "$W/files.tar.gz" "${EXCLUDES[@]}" "${PATHS[@]}" 2> "$INV/tar-warnings.txt"
rc=$?
set -e
[ "$rc" -le 1 ] || die "Packing failed (tar exit $rc). See $INV/tar-warnings.txt"
grep -v 'Removing leading' "$INV/tar-warnings.txt" | sed -n '1,5s/^/    /p' || true
sudo -n chown "$ME": "$W/files.tar.gz"
ok "Files packed: $(du -h "$W/files.tar.gz" | cut -f1)"
[ "$(du -m "$W/files.tar.gz" | cut -f1)" -lt 3000 ] || warn "The backup is over 3 GB. home-sizes.txt in it shows what's big; downloads or media can be copied separately."

cp "$0" "$W/backup.sh" 2>/dev/null || true
tar -cf "$ROOT/$OUT.tar" -C "$ROOT" "$OUT"
chmod 600 "$ROOT/$OUT.tar"
rm -rf "$W"
(cd "$ROOT" && sha256sum "$OUT.tar" > "$OUT.tar.sha256")

# ------------------------------------------------------------------ summary
step "Done"
ok "$ROOT/$OUT.tar ($(du -h "$ROOT/$OUT.tar" | cut -f1))"
if [ ${#WARNINGS[@]} -gt 0 ]; then
  echo
  echo "  Worth a look before you switch:"
  printf '    - %s\n' "${WARNINGS[@]}"
fi
IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
echo
echo "  Copy it to your PC (PowerShell):"
echo "    scp $ME@${IP:-<this-pi>}:$ROOT/$OUT.tar \$HOME\\Downloads\\"
echo
echo "  It contains private keys and passwords: keep it private, and delete it when the move is done."
echo "RESULT ok $ROOT/$OUT.tar"
}
