#!/usr/bin/env bash
# Runs ON the web Pi (the dashboard streams it over SSH; nothing needs installing first).
# Creates everything a new website needs, in one go:
#   web root  ->  web server config (nginx, Apache or Caddy, whichever is running)  ->
#   optional git clone  ->  optional HTTPS certificate from Let's Encrypt
#
#   add-site.sh --domain example.com [--www 1] [--kind angular|static|proxy] [--port 3000]
#               [--repo https://github.com/you/site.git] [--branch main]
#               [--https 1 --email you@example.com] [--notify a@b.com,c@d.com]
#               [--api-port 8765]          also pass /api/ through to an app on that local port
#               [--src-dir DIR --app-dir web]   code already on the Pi / Angular app in a subfolder
#
# Every step is checked; if the web server rejects the new config it is removed again,
# so a typo can never take the other sites down.
{
set -euo pipefail

DOMAIN=""; WWW=1; KIND="angular"; PORT=""; REPO=""; BRANCH="main"
HTTPS=0; EMAIL=""; NOTIFY=""; DNS_OK=1; API_PORT=""; SRC_DIR=""; APP_DIR=""
while [ $# -gt 0 ]; do
  case "$1" in
    --domain) DOMAIN="$2"; shift 2 ;;
    --www) WWW="$2"; shift 2 ;;
    --kind) KIND="$2"; shift 2 ;;
    --port) PORT="$2"; shift 2 ;;
    --repo) REPO="$2"; shift 2 ;;
    --branch) BRANCH="$2"; shift 2 ;;
    --https) HTTPS="$2"; shift 2 ;;
    --email) EMAIL="$2"; shift 2 ;;
    --notify) NOTIFY="$2"; shift 2 ;;
    --dns-ok) DNS_OK="$2"; shift 2 ;;
    --api-port) API_PORT="$2"; shift 2 ;;
    --src-dir) SRC_DIR="$2"; shift 2 ;;
    --app-dir) APP_DIR="$2"; shift 2 ;;
    *) echo "Unknown option: $1"; exit 2 ;;
  esac
done

step() { echo "==> $*"; }
ok()   { echo "  ✓ $*"; }
warn() { echo "  ! $*"; }
die()  { echo "  ✗ $*"; exit 1; }

# ------------------------------------------------------------------ checks
DOMAIN="$(echo "$DOMAIN" | tr '[:upper:]' '[:lower:]')"
DOMAIN="${DOMAIN#http://}"; DOMAIN="${DOMAIN#https://}"; DOMAIN="${DOMAIN#www.}"; DOMAIN="${DOMAIN%%/*}"
[[ "$DOMAIN" =~ ^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}$ ]] || die "\"$DOMAIN\" doesn't look like a domain name."
case "$KIND" in angular|static|proxy) ;; *) die "--kind must be angular, static or proxy" ;; esac
if [ "$KIND" = proxy ]; then [[ "$PORT" =~ ^[0-9]{2,5}$ ]] || die "A proxy site needs --port (the local port your app listens on)."; fi
if [ -n "$API_PORT" ]; then [[ "$API_PORT" =~ ^[0-9]{2,5}$ ]] || die "--api-port must be a port number."; fi
[[ "$APP_DIR" =~ ^[A-Za-z0-9._/-]*$ ]] && [[ "$APP_DIR" != *..* ]] || die "--app-dir must be a plain subfolder name."
[ "$(id -u)" -ne 0 ] || die "Run as your normal user; the script uses sudo itself."
sudo -n true 2>/dev/null || die "This user needs passwordless sudo (the Raspberry Pi OS default). Run 'sudo visudo' to allow it."

NAMES="$DOMAIN"; [ "$WWW" = 1 ] && NAMES="$DOMAIN www.$DOMAIN"
WEBROOT="/var/www/$DOMAIN/public_html"
SRC_DIR="${SRC_DIR:-$HOME/$DOMAIN}"
META_DIR="$HOME/.sites"; META="$META_DIR/$DOMAIN.env"

WEB=""
for s in nginx apache2 caddy; do
  if systemctl is-active --quiet "$s" 2>/dev/null; then WEB="$s"; break; fi
done
[ -n "$WEB" ] || die "No running web server found (looked for nginx, apache2 and caddy)."
ok "Web server: $WEB"

case "$WEB" in
  nginx)   CONF="/etc/nginx/sites-available/$DOMAIN" ;;
  apache2) CONF="/etc/apache2/sites-available/$DOMAIN.conf" ;;
  caddy)   CONF="/etc/caddy/sites/$DOMAIN.caddy" ;;
esac
[ -e "$CONF" ] && die "$DOMAIN is already set up ($CONF exists). Nothing was changed."

reload_web() {
  if command -v systemctl >/dev/null && systemctl is-active --quiet "$WEB" 2>/dev/null; then
    sudo systemctl reload "$WEB"
  else
    case "$WEB" in nginx) sudo nginx -s reload ;; apache2) sudo apachectl graceful ;; caddy) sudo caddy reload --config /etc/caddy/Caddyfile ;; esac
  fi
}

# ------------------------------------------------------------------ source code
if [ -n "$REPO" ]; then
  step "Getting the code"
  if [ -d "$SRC_DIR/.git" ]; then
    ok "$SRC_DIR already exists, leaving it as is"
  else
    git clone --quiet --branch "$BRANCH" "$REPO" "$SRC_DIR" </dev/null \
      || die "git clone failed. If the repo is private, this Pi needs a deploy key or a GitHub token."
    ok "Cloned into $SRC_DIR"
  fi
fi

# ------------------------------------------------------------------ web root
step "Creating the web root"
if [ "$KIND" != proxy ]; then
  sudo mkdir -p "$WEBROOT"
  if [ -z "$(sudo ls -A "$WEBROOT")" ]; then
    sudo tee "$WEBROOT/index.html" >/dev/null <<HTML
<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>$DOMAIN</title><style>body{font-family:system-ui,sans-serif;display:grid;place-items:center;min-height:100vh;margin:0;background:#0f1115;color:#e8e8e8}p{color:#8b93a1}</style></head>
<body><main style="text-align:center"><h1>$DOMAIN</h1><p>Coming soon.</p></main></body></html>
HTML
    ok "Placeholder page added"
  fi
  sudo chown -R www-data:www-data "/var/www/$DOMAIN"
  ok "$WEBROOT"
else
  ok "Proxy site: forwarding to 127.0.0.1:$PORT (no web root needed)"
fi

mkdir -p "$META_DIR"
cat > "$META" <<EOF
# Written by the dashboard's add-site. Read by site-deploy.sh.
DOMAIN="$DOMAIN"
KIND="$KIND"
SRC_DIR="$SRC_DIR"
BRANCH="$BRANCH"
WEBROOT="$WEBROOT"
PORT="$PORT"
APP_DIR="$APP_DIR"
NOTIFY="$NOTIFY"
EOF
ok "Site settings saved to $META"

# ------------------------------------------------------------------ web server config
step "Configuring $WEB"
TMP="$(mktemp)"
case "$WEB" in
nginx)
  if [ "$KIND" = proxy ]; then
    BODY="    location / {
        proxy_pass http://127.0.0.1:$PORT;
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_set_header Upgrade \$http_upgrade;
        proxy_set_header Connection \"upgrade\";
    }"
  else
    BODY="    root $WEBROOT;
    index index.html;

    location / {
        try_files \$uri \$uri/ /index.html;
    }

    # never serve hidden files like .git or .env (but allow Let's Encrypt's .well-known)
    location ~ /\.(?!well-known) {
        deny all;
    }

    location ~* \.(?:js|css|woff2?|png|jpe?g|gif|svg|webp|ico)\$ {
        expires 30d;
        access_log off;
    }"
  fi
  if [ -n "$API_PORT" ]; then
    BODY="$BODY

    # the app's backend; buffering off so live output streams straight through
    location /api/ {
        proxy_pass http://127.0.0.1:$API_PORT;
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_buffering off;
        proxy_read_timeout 1h;
    }

    add_header X-Frame-Options DENY always;
    add_header Referrer-Policy same-origin always;"
  fi
  # Listen on IPv6 only if your other sites already do (otherwise nginx could refuse to start)
  LISTEN6=""
  grep -rqsE '^[[:space:]]*listen[[:space:]]+\[::\]' /etc/nginx/sites-enabled/ && LISTEN6="    listen [::]:80;"
  cat > "$TMP" <<EOF
# $DOMAIN - created by the Laezy Dashboard on $(date '+%Y-%m-%d')
server {
    listen 80;
$LISTEN6
    server_name $NAMES;

$BODY
}
EOF
  sudo install -m 644 "$TMP" "$CONF"
  sudo ln -sf "$CONF" "/etc/nginx/sites-enabled/$DOMAIN"
  if ! out="$(sudo nginx -t 2>&1)"; then
    sudo rm -f "/etc/nginx/sites-enabled/$DOMAIN" "$CONF"
    echo "$out" | sed 's/^/      /'
    die "nginx rejected the config, so it was removed again. Your other sites were not affected."
  fi
  ;;
apache2)
  if [ "$KIND" = proxy ]; then
    sudo a2enmod -q proxy proxy_http headers >/dev/null
    BODY="    ProxyPreserveHost On
    ProxyPass / http://127.0.0.1:$PORT/
    ProxyPassReverse / http://127.0.0.1:$PORT/"
  else
    BODY="    DocumentRoot $WEBROOT
    <Directory $WEBROOT>
        Options -Indexes
        AllowOverride All
        Require all granted
        FallbackResource /index.html
    </Directory>"
  fi
  if [ -n "$API_PORT" ]; then
    sudo a2enmod -q proxy proxy_http headers >/dev/null
    BODY="$BODY
    ProxyPreserveHost On
    ProxyPass /api/ http://127.0.0.1:$API_PORT/api/ flushpackets=on timeout=3600
    ProxyPassReverse /api/ http://127.0.0.1:$API_PORT/api/
    Header always set X-Frame-Options DENY"
  fi
  ALIAS=""; [ "$WWW" = 1 ] && ALIAS="    ServerAlias www.$DOMAIN"
  cat > "$TMP" <<EOF
# $DOMAIN - created by the Laezy Dashboard on $(date '+%Y-%m-%d')
<VirtualHost *:80>
    ServerName $DOMAIN
$ALIAS
$BODY
    ErrorLog \${APACHE_LOG_DIR}/$DOMAIN-error.log
    CustomLog \${APACHE_LOG_DIR}/$DOMAIN-access.log combined
</VirtualHost>
EOF
  sudo install -m 644 "$TMP" "$CONF"
  sudo a2ensite -q "$DOMAIN" >/dev/null
  if ! out="$(sudo apachectl configtest 2>&1)"; then
    sudo a2dissite -q "$DOMAIN" >/dev/null || true; sudo rm -f "$CONF"
    echo "$out" | sed 's/^/      /'
    die "Apache rejected the config, so it was removed again. Your other sites were not affected."
  fi
  ;;
caddy)
  sudo mkdir -p /etc/caddy/sites
  grep -q 'import /etc/caddy/sites/\*' /etc/caddy/Caddyfile 2>/dev/null \
    || echo 'import /etc/caddy/sites/*.caddy' | sudo tee -a /etc/caddy/Caddyfile >/dev/null
  ADDR="$DOMAIN"; [ "$WWW" = 1 ] && ADDR="$DOMAIN, www.$DOMAIN"
  if [ "$KIND" = proxy ]; then
    printf '%s {\n    reverse_proxy 127.0.0.1:%s\n}\n' "$ADDR" "$PORT" > "$TMP"
  else
    API_BLOCK=""
    [ -n "$API_PORT" ] && API_BLOCK="    handle /api/* {\n        reverse_proxy 127.0.0.1:$API_PORT {\n            flush_interval -1\n        }\n    }\n"
    printf "%s {\n${API_BLOCK}    root * %s\n    try_files {path} /index.html\n    file_server\n    encode gzip\n}\n" "$ADDR" "$WEBROOT" > "$TMP"
  fi
  sudo install -m 644 "$TMP" "$CONF"
  if ! out="$(sudo caddy validate --config /etc/caddy/Caddyfile 2>&1)"; then
    sudo rm -f "$CONF"; echo "$out" | tail -5 | sed 's/^/      /'
    die "Caddy rejected the config, so it was removed again."
  fi
  ;;
esac
rm -f "$TMP"
reload_web
ok "$DOMAIN is live on http://$DOMAIN"

# ------------------------------------------------------------------ HTTPS
if [ "$WEB" = caddy ]; then
  ok "Caddy gets the HTTPS certificate by itself once DNS points here"
elif [ "$HTTPS" = 1 ]; then
  step "Getting an HTTPS certificate"
  if [ "$DNS_OK" != 1 ]; then
    warn "Skipped: $DOMAIN doesn't point at this Pi yet. Fix the DNS record, then use 'Get HTTPS' in the dashboard."
  elif [ -z "$EMAIL" ]; then
    warn "Skipped: no email given (Let's Encrypt needs one for expiry notices)."
  else
    PLUGIN="nginx"; [ "$WEB" = apache2 ] && PLUGIN="apache"
    if ! command -v certbot >/dev/null || ! dpkg -s "python3-certbot-$PLUGIN" >/dev/null 2>&1; then
      echo "    Installing certbot (one time)..."
      sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq certbot "python3-certbot-$PLUGIN" </dev/null >/dev/null \
        || die "Couldn't install certbot. Run: sudo apt install certbot python3-certbot-$PLUGIN"
    fi
    DARGS=(-d "$DOMAIN"); [ "$WWW" = 1 ] && DARGS+=(-d "www.$DOMAIN")
    if sudo certbot "--$PLUGIN" "${DARGS[@]}" --non-interactive --agree-tos -m "$EMAIL" --redirect </dev/null 2>&1 | sed 's/^/      /'; then
      ok "HTTPS is on, and http:// now redirects to https://"
    else
      warn "certbot failed (see above). The site still works on http://. Common causes: ports 80/443 not forwarded to this Pi, or the www record missing."
    fi
  fi
fi

echo "$(date '+%Y-%m-%d %H:%M:%S') add-site $DOMAIN ($KIND, $WEB)" >> "$HOME/.site_deploy.log"
echo "RESULT ok webserver=$WEB"
exit 0
}
