#!/usr/bin/env bash
# Runs ON the web Pi (streamed by the dashboard). Changes to one website:
#   site-action.sh maintenance-on  <domain>          show a "back soon" page (the site itself is kept aside)
#   site-action.sh maintenance-off <domain>          put the site back
#   site-action.sh rollback <domain> <release>       switch to a kept earlier version
#   site-action.sh renew <domain>                    renew the HTTPS certificate if it's due
#   site-action.sh www <domain> <email>              add www.<domain> to HTTPS and redirect it to <domain>
#   site-action.sh delete <domain>                   remove the site from the web server (backed up first)
# Web server configs are always tested before reloading; a rejected change is undone.
{
set -euo pipefail
ACTION="${1:-}"; DOMAIN="${2:-}"; ARG="${3:-}"

step() { echo "==> $*"; }
ok()   { echo "  ✓ $*"; }
warn() { echo "  ! $*"; }
die()  { echo "  ✗ $*"; exit 1; }

[[ "$DOMAIN" =~ ^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}$ ]] || die "Bad domain"
[ "$(id -u)" -ne 0 ] || die "Run as your normal user; the script uses sudo itself."
sudo -n true 2>/dev/null || die "This user needs passwordless sudo."

WEB=""
for s in nginx apache2 caddy; do systemctl is-active --quiet "$s" 2>/dev/null && { WEB="$s"; break; }; done

META="$HOME/.sites/$DOMAIN.env"
KIND="angular"; WEBROOT=""
# shellcheck disable=SC1090
[ -f "$META" ] && . "$META"
if [ -z "$WEBROOT" ]; then
  if [ "$WEB" = apache2 ]; then
    WEBROOT="$(grep -lE "^\s*Server(Name|Alias)\s+.*\b$DOMAIN\b" /etc/apache2/sites-available/*.conf 2>/dev/null \
      | head -1 | xargs -r grep -hoP '^\s*DocumentRoot\s+"?\K[^\s"]+' | head -1 || true)"
  elif [ "$WEB" = nginx ]; then
    WEBROOT="$(grep -lE "^\s*server_name\s+.*\b$DOMAIN\b" /etc/nginx/sites-available/* 2>/dev/null \
      | head -1 | xargs -r grep -hoP '^\s*root\s+\K[^;]+' | head -1 || true)"
  fi
  WEBROOT="${WEBROOT:-/var/www/$DOMAIN/public_html}"
fi
PARENT="$(dirname "$WEBROOT")"
RELEASES="$PARENT/.releases"

reload_web() {
  case "$WEB" in
    apache2) sudo apachectl configtest >/dev/null 2>&1 || return 1; sudo systemctl reload apache2 ;;
    nginx)   sudo nginx -t >/dev/null 2>&1 || return 1; sudo systemctl reload nginx ;;
    caddy)   sudo systemctl reload caddy ;;
  esac
}

case "$ACTION" in
# ------------------------------------------------------------------ maintenance
maintenance-on)
  [ "$KIND" != proxy ] || die "$DOMAIN is an app behind a proxy; stop the app's service instead."
  [ -d "$WEBROOT.live" ] && { ok "Maintenance page is already on"; exit 0; }
  [ -d "$WEBROOT" ] || die "Web root $WEBROOT not found."
  step "Showing the maintenance page"
  TMP="$(mktemp -d)"
  cat > "$TMP/index.html" <<HTML
<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="robots" content="noindex"><title>$DOMAIN · Back soon</title>
<style>body{margin:0;min-height:100vh;display:grid;place-items:center;font-family:system-ui,-apple-system,"Segoe UI",sans-serif;background:#0f1115;color:#e8e8e8;text-align:center}
main{padding:24px}h1{font-size:28px;margin:0 0 8px}p{color:#9aa1ad;margin:0}</style></head>
<body><main><h1>Back soon</h1><p>$DOMAIN is getting a quick update. Please check back in a few minutes.</p></main></body></html>
HTML
  sudo mv "$WEBROOT" "$WEBROOT.live"
  sudo mkdir -p "$WEBROOT"
  sudo cp "$TMP/index.html" "$WEBROOT/index.html"
  sudo chown -R www-data:www-data "$WEBROOT"; sudo chmod 755 "$WEBROOT"
  rm -rf "$TMP"
  ok "Visitors now see the "Back soon" page. Your site is kept safe and deploys still update it."
  echo "$(date '+%Y-%m-%d %H:%M:%S') maintenance $DOMAIN on" >> "$HOME/.site_deploy.log"
  ;;
maintenance-off)
  [ -d "$WEBROOT.live" ] || { ok "Maintenance page is already off"; exit 0; }
  step "Putting the site back"
  sudo rm -rf "$WEBROOT"
  sudo mv "$WEBROOT.live" "$WEBROOT"
  ok "$DOMAIN is back to normal"
  echo "$(date '+%Y-%m-%d %H:%M:%S') maintenance $DOMAIN off" >> "$HOME/.site_deploy.log"
  ;;
# ------------------------------------------------------------------ rollback
rollback)
  [[ "$ARG" =~ ^[A-Za-z0-9._-]+$ ]] || die "Pick a version to go back to."
  [ -d "$RELEASES/$ARG" ] || die "That version is no longer kept."
  LIVE="$WEBROOT"; [ -d "$WEBROOT.live" ] && LIVE="$WEBROOT.live"
  CUR="$(sudo cat "$PARENT/.current-release" 2>/dev/null || echo unknown)"
  step "Going back to $ARG"
  STAMP="$(date '+%Y%m%d-%H%M%S')"
  sudo mv "$LIVE" "$RELEASES/$STAMP-$CUR-replaced"
  sudo mv "$RELEASES/$ARG" "$LIVE"
  echo "${ARG#*-*-}" | sed 's/-replaced$//' | sudo tee "$PARENT/.current-release" >/dev/null
  ok "Now serving $ARG. The version you replaced is kept as $STAMP-$CUR-replaced."
  # keep the newest 4 kept versions
  sudo ls -1t "$RELEASES" | tail -n +5 | while read -r old; do sudo rm -rf "${RELEASES:?}/$old"; done
  if [ -n "$WEB" ]; then
    CODE="$(curl -s -o /dev/null -w '%{http_code}' -H "Host: $DOMAIN" --max-time 10 http://127.0.0.1/ || echo 000)"
    case "$CODE" in 200|301|302|308) ok "http://$DOMAIN → $CODE" ;; *) warn "The site answered $CODE" ;; esac
  fi
  echo "$(date '+%Y-%m-%d %H:%M:%S') rollback $DOMAIN to $ARG" >> "$HOME/.site_deploy.log"
  ;;
# ------------------------------------------------------------------ HTTPS
renew)
  command -v certbot >/dev/null || die "certbot isn't installed. Use Get HTTPS first."
  step "Checking the certificate for $DOMAIN"
  sudo certbot renew --cert-name "$DOMAIN" --no-random-sleep-on-renew 2>&1 | grep -vE '^\s*$|^Saving debug|^- - -' | sed 's/^/  /'
  sudo certbot certificates --cert-name "$DOMAIN" 2>/dev/null | grep -E 'Domains:|Expiry' | sed 's/^ */  /'
  ;;
www)
  [ -n "$ARG" ] || die "An email address is needed for Let's Encrypt."
  case "$WEB" in apache2) PLUGIN=apache ;; nginx) PLUGIN=nginx ;; *) die "Adding www automatically works with Apache or nginx." ;; esac
  step "Adding www.$DOMAIN"
  if [ "$WEB" = apache2 ]; then
    CONFS="$(grep -lE "^\s*ServerName\s+$DOMAIN\s*$" /etc/apache2/sites-available/*.conf || true)"
    [ -n "$CONFS" ] || die "No Apache site with ServerName $DOMAIN found."
    for F in $CONFS; do
      sudo cp "$F" "$F.pidash-bak"
      grep -qE "^\s*ServerAlias\s+.*\bwww\.$DOMAIN\b" "$F" || sudo sed -i "0,/^\(\s*\)ServerName $DOMAIN\s*$/s//&\n\1ServerAlias www.$DOMAIN/" "$F"
    done
  else
    CONFS="$(grep -lE "^\s*server_name\s+[^;]*\b$DOMAIN\b" /etc/nginx/sites-available/* || true)"
    [ -n "$CONFS" ] || die "No nginx site with server_name $DOMAIN found."
    for F in $CONFS; do
      sudo cp "$F" "$F.pidash-bak"
      grep -qE "server_name[^;]*\bwww\.$DOMAIN\b" "$F" || sudo sed -i -E "s/^(\s*server_name\s+)$DOMAIN;/\1$DOMAIN www.$DOMAIN;/" "$F"
    done
  fi
  if ! reload_web; then
    for F in $CONFS; do sudo mv "$F.pidash-bak" "$F"; done; reload_web || true
    die "The web server rejected the change, so it was undone."
  fi
  ok "The site now answers for www.$DOMAIN"
  step "Getting a certificate that covers both names"
  if ! sudo certbot "--$PLUGIN" -d "$DOMAIN" -d "www.$DOMAIN" --expand --non-interactive --agree-tos -m "$ARG" --redirect </dev/null 2>&1 \
       | grep -vE '^\s*$|^Saving debug' | sed 's/^/  /'; then
    warn "certbot failed. Check that www.$DOMAIN points at this Pi (an A record for www)."
  fi
  step "Sending www visitors to $DOMAIN"
  REDIRECTED=0
  if [ "$WEB" = apache2 ]; then
    SSL="$(grep -lE "^\s*ServerName\s+$DOMAIN\s*$" /etc/apache2/sites-available/*-le-ssl.conf 2>/dev/null | head -1 || true)"
    if [ -n "$SSL" ] && ! grep -q 'RewriteCond %{HTTP_HOST} ^www' "$SSL"; then
      sudo cp "$SSL" "$SSL.pidash-bak"
      sudo sed -i "0,/^\(\s*\)ServerName $DOMAIN\s*$/s##&\n\1RewriteEngine On\n\1RewriteCond %{HTTP_HOST} ^www\\\\. [NC]\n\1RewriteRule ^ https://$DOMAIN%{REQUEST_URI} [R=301,L]#" "$SSL"
      sudo a2enmod -q rewrite >/dev/null
      if ! reload_web; then sudo mv "$SSL.pidash-bak" "$SSL"; reload_web || true; die "Apache rejected the redirect, so it was undone."; fi
    fi
    [ -n "$SSL" ] && REDIRECTED=1
  else
    for F in $CONFS; do
      if grep -q 'listen 443' "$F" && ! grep -q "if (\$host = www.$DOMAIN)" "$F"; then
        sudo cp "$F" "$F.pidash-bak"
        sudo awk -v d="$DOMAIN" '/listen 443/ && !done { print; print "    if ($host = www." d ") { return 301 https://" d "$request_uri; }"; done=1; next } 1' "$F" | sudo tee "$F.new" >/dev/null
        sudo mv "$F.new" "$F"
        if ! reload_web; then sudo mv "$F.pidash-bak" "$F"; reload_web || true; die "nginx rejected the redirect, so it was undone."; fi
      fi
      grep -q "if (\$host = www.$DOMAIN)" "$F" && REDIRECTED=1
    done
  fi
  for F in /etc/apache2/sites-available/*.pidash-bak /etc/nginx/sites-available/*.pidash-bak; do [ -e "$F" ] && sudo rm -f "$F"; done
  if [ "$REDIRECTED" = 1 ]; then
    ok "www.$DOMAIN now redirects to https://$DOMAIN"
  else
    warn "www.$DOMAIN works, but the redirect needs HTTPS first. Once the www DNS record points here, run this again."
  fi
  ;;
# ------------------------------------------------------------------ delete
delete)
  STAMP="$(date '+%Y%m%d-%H%M%S')"
  KEEP="$HOME/.pi-dashboard-backups/deleted-sites/$DOMAIN-$STAMP"
  mkdir -p "$KEEP"; chmod 700 "$HOME/.pi-dashboard-backups" 2>/dev/null || true
  step "Removing $DOMAIN from $WEB (everything is backed up to $KEEP)"
  if [ "$WEB" = apache2 ]; then
    for F in $(grep -lE "^\s*Server(Name|Alias)\s+.*\b$DOMAIN\b" /etc/apache2/sites-available/*.conf 2>/dev/null || true); do
      N="$(basename "$F" .conf)"
      sudo a2dissite -q "$N" >/dev/null 2>&1 || true
      sudo cp "$F" "$KEEP/" && sudo rm -f "$F"
      ok "Removed $F"
    done
  elif [ "$WEB" = nginx ]; then
    for F in $(grep -lE "^\s*server_name\s+[^;]*\b$DOMAIN\b" /etc/nginx/sites-available/* 2>/dev/null || true); do
      sudo rm -f "/etc/nginx/sites-enabled/$(basename "$F")"
      sudo cp "$F" "$KEEP/" && sudo rm -f "$F"
      ok "Removed $F"
    done
  elif [ "$WEB" = caddy ] && [ -f "/etc/caddy/sites/$DOMAIN.caddy" ]; then
    sudo cp "/etc/caddy/sites/$DOMAIN.caddy" "$KEEP/" && sudo rm -f "/etc/caddy/sites/$DOMAIN.caddy"
  fi
  reload_web || warn "The web server didn't reload cleanly; check its config."
  if command -v certbot >/dev/null && sudo test -d "/etc/letsencrypt/live/$DOMAIN"; then
    sudo certbot delete --cert-name "$DOMAIN" --non-interactive >/dev/null 2>&1 && ok "Removed the HTTPS certificate"
  fi
  if [ -d "$PARENT" ] && [ "$PARENT" != "/var/www" ] && [ "$PARENT" != "/" ]; then
    sudo mv "$PARENT" "$KEEP/www" && sudo chown -R "$(id -u):$(id -g)" "$KEEP/www" && ok "Moved the site's files to $KEEP/www"
  fi
  [ -f "$META" ] && mv "$META" "$KEEP/" && ok "Removed its dashboard settings"
  [ -n "${SRC_DIR:-}" ] && [ -d "$SRC_DIR" ] && echo "  · The source code in $SRC_DIR was left alone."
  ok "$DOMAIN is no longer served from this Pi"
  echo "$(date '+%Y-%m-%d %H:%M:%S') deleted $DOMAIN (backup in $KEEP)" >> "$HOME/.site_deploy.log"
  ;;
*) die "Unknown action: $ACTION" ;;
esac
echo "RESULT ok $ACTION"
exit 0
}
