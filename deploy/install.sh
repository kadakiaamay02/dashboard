#!/usr/bin/env bash
# One-time install of the Laezy Dashboard on the web Pi. Run it ON that Pi, in a terminal (it asks questions):
#
#   git clone https://github.com/<you>/dashboard.git ~/dashboard
#   cd ~/dashboard && bash deploy/install.sh --domain dash.example.com --email you@gmail.com
#
# It sets up, in order:
#   1. the Python environment for the API            (server/.venv)
#   2. your settings                                  (server/config.json)
#   3. your login: password + authenticator app       (server/auth.json)
#   4. an SSH key so this Pi can reach the other Pis  (asks each Pi's password once)
#   5. the API as a service that starts on boot       (pi-dashboard.service, localhost only)
#   6. the website: nginx + HTTPS, /api passed to the service
#   7. the first build and deploy
# Safe to run again: finished steps are skipped.
{
set -euo pipefail

DOMAIN=""; EMAIL=""; API_PORT=8765; SKIP_KEYS=0
while [ $# -gt 0 ]; do
  case "$1" in
    --domain) DOMAIN="$2"; shift 2 ;;
    --email) EMAIL="$2"; shift 2 ;;
    --port) API_PORT="$2"; shift 2 ;;
    --skip-keys) SKIP_KEYS=1; shift ;;
    -h|--help) sed -n '2,16p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "Unknown option: $1 (try --help)"; exit 2 ;;
  esac
done

step() { echo; echo "==> $*"; }
ok()   { echo "  ✓ $*"; }
warn() { echo "  ! $*"; }
die()  { echo "  ✗ $*"; exit 1; }

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SERVER="$REPO/server"
PY="$SERVER/.venv/bin/python"
CONFIG="$SERVER/config.json"

DOMAIN="$(echo "$DOMAIN" | tr '[:upper:]' '[:lower:]')"; DOMAIN="${DOMAIN#https://}"; DOMAIN="${DOMAIN%%/*}"
[ -n "$DOMAIN" ] || die "Give the dashboard's domain: --domain dash.example.com"
[ "$(id -u)" -ne 0 ] || die "Run as your normal user (not sudo)."
sudo -n true 2>/dev/null || die "Your user needs passwordless sudo (the Raspberry Pi OS default)."
[ -t 0 ] || die "Run this in an interactive terminal (ssh into the Pi first); it asks for your new password."
[ -d "$REPO/.git" ] || die "$REPO is not a git clone. Clone the repo first (see the top of this file)."
command -v npm >/dev/null || [ -s "$HOME/.nvm/nvm.sh" ] || die "Node.js/npm is needed to build the app: sudo apt install nodejs npm"

# ------------------------------------------------------------------ 1. python
step "Python environment"
if ! python3 -c 'import venv, ensurepip' 2>/dev/null; then
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3-venv </dev/null >/dev/null
fi
[ -x "$PY" ] || python3 -m venv "$SERVER/.venv"
"$PY" -m pip install --quiet --disable-pip-version-check -r "$SERVER/requirements.txt"
ok "server/.venv ready"

# ------------------------------------------------------------------ 2. settings
step "Settings"
[ -f "$CONFIG" ] || cp "$SERVER/config.example.json" "$CONFIG"
"$PY" - "$CONFIG" "$DOMAIN" "$EMAIL" <<'PYEOF'
import json, sys
path, domain, email = sys.argv[1:4]
c = json.load(open(path))
c["domain"] = domain
if email:
    c["letsencrypt_email"] = email
for pi in c["pis"]:                        # the dashboard runs on the web Pi, so reach it locally
    if pi["id"] == c.get("web_pi"):
        pi["host"] = "127.0.0.1"
if not any(s["domain"] == domain for s in c["sites"]):
    c["sites"].append({"domain": domain, "pi": c.get("web_pi", "server"), "deploy_command": "bash ~/dashboard/deploy.sh"})
json.dump(c, open(path, "w"), indent=2)
PYEOF
chmod 600 "$CONFIG"
ok "server/config.json (domain $DOMAIN)"
EMAIL="${EMAIL:-$("$PY" -c "import json;print(json.load(open('$CONFIG')).get('letsencrypt_email',''))")}"

# ------------------------------------------------------------------ 3. login
step "Your login"
if [ -f "$SERVER/auth.json" ]; then
  ok "Already set up (change it with: cd server && .venv/bin/python manage.py password)"
else
  (cd "$SERVER" && "$PY" manage.py setup) || die "Login setup didn't finish. Run bash deploy/install.sh again."
fi

# ------------------------------------------------------------------ 4. ssh keys
step "SSH access from this Pi to your Pis"
KEY="$HOME/.ssh/id_ed25519"
if [ ! -f "$KEY" ]; then
  ssh-keygen -q -t ed25519 -N "" -C "pi-dashboard@$(hostname)" -f "$KEY"
  ok "Created $KEY"
fi
mkdir -p ~/.ssh && chmod 700 ~/.ssh && touch ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys
grep -qF "$(cut -d' ' -f2 "$KEY.pub")" ~/.ssh/authorized_keys || cat "$KEY.pub" >> ~/.ssh/authorized_keys
if [ "$SKIP_KEYS" = 0 ]; then
  while IFS=$'\t' read -r name target port; do
    PORTARG=(); [ -n "$port" ] && PORTARG=(-p "$port")
    if ssh -n "${PORTARG[@]}" -o BatchMode=yes -o ConnectTimeout=5 -o StrictHostKeyChecking=accept-new "$target" true 2>/dev/null; then
      ok "$name ($target)"
    else
      echo "  $name ($target): enter that Pi's password once"
      if ssh-copy-id "${PORTARG[@]}" -i "$KEY.pub" -o ConnectTimeout=8 -o StrictHostKeyChecking=accept-new "$target" >/dev/null 2>&1 </dev/tty; then
        ok "$name ($target)"
      else
        warn "Couldn't reach $name ($target). Fix its host in the dashboard settings, then: ssh-copy-id $target"
      fi
    fi
  done < <("$PY" -c "
import json
for p in json.load(open('$CONFIG'))['pis']:
    print(p['name'], p['user'] + '@' + p['host'], p.get('port') or '', sep='\t')")
fi

# ------------------------------------------------------------------ 5. service
step "API service"
UNIT="/etc/systemd/system/pi-dashboard.service"
TMP="$(mktemp)"
cat > "$TMP" <<EOF
[Unit]
Description=Laezy Dashboard API
After=network-online.target
Wants=network-online.target

[Service]
User=$(id -un)
WorkingDirectory=$SERVER
# one worker on purpose: running jobs and status live in memory. Listens on localhost only;
# nginx is the only way in from outside.
ExecStart=$SERVER/.venv/bin/gunicorn --workers 1 --threads 16 --timeout 120 --graceful-timeout 5 --bind 127.0.0.1:$API_PORT --access-logfile - wsgi:app
Restart=on-failure
RestartSec=5
Environment=PYTHONUNBUFFERED=1

[Install]
WantedBy=multi-user.target
EOF
if ! sudo cmp -s "$TMP" "$UNIT" 2>/dev/null; then
  sudo install -m 644 "$TMP" "$UNIT"
  sudo systemctl daemon-reload
fi
rm -f "$TMP"
sudo systemctl enable --quiet pi-dashboard
sudo systemctl restart pi-dashboard
for _ in 1 2 3 4 5 6 7 8 9 10; do
  curl -fs "http://127.0.0.1:$API_PORT/api/health" >/dev/null 2>&1 && break; sleep 1
done
curl -fs "http://127.0.0.1:$API_PORT/api/health" >/dev/null || die "The API didn't start. See: journalctl -u pi-dashboard -n 50"
ok "pi-dashboard.service running on 127.0.0.1:$API_PORT"

# ------------------------------------------------------------------ 6. website
step "Website for $DOMAIN"
if [ -f "$HOME/.sites/$DOMAIN.env" ]; then
  ok "Already configured"
else
  PUBLIC_HOST="$("$PY" -c "import json;print(json.load(open('$CONFIG')).get('public_host',''))")"
  PUBLIC="$( (getent ahostsv4 "$PUBLIC_HOST" || true) | awk 'NR==1{print $1}')"
  POINTS="$( (getent ahostsv4 "$DOMAIN" || true) | awk 'NR==1{print $1}')"
  DNS_OK=0; [ -n "$PUBLIC" ] && [ "$PUBLIC" = "$POINTS" ] && DNS_OK=1
  [ "$DNS_OK" = 1 ] || warn "$DOMAIN doesn't point at your public IP (${PUBLIC:-unknown}) yet, so HTTPS is skipped for now."
  bash "$SERVER/remote/add-site.sh" --domain "$DOMAIN" --www 0 --kind angular --api-port "$API_PORT" \
    --src-dir "$REPO" --app-dir web --https 1 --email "$EMAIL" --dns-ok "$DNS_OK"
fi

# ------------------------------------------------------------------ 7. build + publish
step "Building and publishing the app"
DASHBOARD_NO_RESTART=1 bash "$REPO/deploy.sh"

echo
echo "✓ Done. Open https://$DOMAIN and sign in with your password and authenticator code."
echo "  To update later: push to GitHub, then press Deploy on the $DOMAIN row (or run: bash ~/dashboard/deploy.sh)."
}
