#!/usr/bin/env bash
# Runs ON the web Pi (streamed over SSH by the dashboard). Deploys one website:
#   git pull -> build (Angular) -> copy to the web root in one swap -> health check
#
#   site-deploy.sh example.com [--force-install]
#
# Settings come from ~/.sites/<domain>.env (written by add-site). Without that file it assumes
# the layout your existing sites use: code in ~/<domain>, files served from /var/www/<domain>/public_html.
# The old version stays live until the new build has fully succeeded.
{
set -euo pipefail

DOMAIN="${1:-}"; FORCE_INSTALL=0
[ "${2:-}" = "--force-install" ] && FORCE_INSTALL=1
[ -n "$DOMAIN" ] || { echo "Usage: site-deploy.sh <domain>"; exit 2; }

step() { echo "==> $*"; }
ok()   { echo "  ✓ $*"; }
warn() { echo "  ! $*"; }
die()  { echo "  ✗ $*"; echo "$(date '+%Y-%m-%d %H:%M:%S') deploy $DOMAIN FAILED: $*" >> "$HOME/.site_deploy.log"; exit 1; }

KIND="angular"; SRC_DIR="$HOME/$DOMAIN"; APP_DIR=""; BRANCH=""; WEBROOT="/var/www/$DOMAIN/public_html"; NOTIFY=""; BUILD_CMD=""; OUT_DIR=""
META="$HOME/.sites/$DOMAIN.env"
# shellcheck disable=SC1090
[ -f "$META" ] && . "$META"

[ "$KIND" = proxy ] && die "$DOMAIN is a proxy site; deploy the app behind it instead."
[ -d "$SRC_DIR/.git" ] || die "No git checkout at $SRC_DIR. Clone the site there first (or add it again with a repo URL)."
sudo -n true 2>/dev/null || die "This user needs passwordless sudo to update $WEBROOT."
cd "$SRC_DIR"

# ------------------------------------------------------------------ pull
step "Pulling the latest code"
if ! git -c core.fileMode=false diff --quiet || ! git diff --cached --quiet; then
  git status --short --untracked-files=no | sed 's/^/      /'
  die "Files were edited directly on the Pi. Commit or discard them (git stash) first."
fi
[ -n "$BRANCH" ] || BRANCH="$(git rev-parse --abbrev-ref HEAD)"
OLD="$(git rev-parse --short HEAD)"
git fetch --quiet origin "$BRANCH" </dev/null || die "git fetch failed (no network, or no access to the repo)."
if ! git merge --ff-only --quiet "origin/$BRANCH" 2>/dev/null; then
  die "GitHub's history doesn't follow on from the Pi's copy (force-push?). Fix with: cd $SRC_DIR && git reset --hard origin/$BRANCH"
fi
NEW="$(git rev-parse --short HEAD)"
if [ "$OLD" = "$NEW" ]; then ok "Already at $NEW ($(git log -1 --format=%s)); rebuilding anyway"
else
  ok "$OLD → $NEW"
  git log --format='      %h  %s' "$OLD..$NEW" | head -15
fi
CHANGED="$(git diff --name-only "$OLD" "$NEW" 2>/dev/null || true)"

# ------------------------------------------------------------------ build
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
if [ -n "$APP_DIR" ]; then
  cd "$SRC_DIR/$APP_DIR" || die "No folder $APP_DIR in $SRC_DIR."
  CHANGED="$(sed -n "s#^$APP_DIR/##p" <<<"$CHANGED")"     # package.json changes inside the app folder
fi
if [ "$KIND" = angular ]; then
  # SSH sessions don't load ~/.bashrc, so pick up nvm-installed Node if that's how it was installed
  if ! command -v npm >/dev/null && [ -s "$HOME/.nvm/nvm.sh" ]; then
    # shellcheck disable=SC1091
    . "$HOME/.nvm/nvm.sh" >/dev/null
  fi
  command -v npm >/dev/null || die "npm isn't installed on this Pi."
  # never stop to ask questions (Angular's analytics prompt) and keep logs free of spinners
  export NG_CLI_ANALYTICS=false npm_config_progress=false npm_config_update_notifier=false CI=1
  if [ ! -d node_modules ] || [ "$FORCE_INSTALL" = 1 ] || grep -qE '^package(-lock)?\.json$' <<<"$CHANGED"; then
    step "Installing packages (package.json changed)"
    if [ -f package-lock.json ]; then npm ci --no-audit --no-fund --loglevel=error </dev/null
    else npm install --no-audit --no-fund --loglevel=error </dev/null; fi
    ok "Packages installed"
  fi
  step "Building"
  rm -rf dist
  if [ -n "$BUILD_CMD" ]; then bash -c "$BUILD_CMD" </dev/null
  else npx --no-install ng build --configuration production </dev/null; fi || die "Build failed (see above). The live site was not touched."
  if [ -z "$OUT_DIR" ]; then
    OUT_DIR="$(find dist -name index.html -not -path '*/server/*' -printf '%h\n' 2>/dev/null | awk '{ print length, $0 }' | sort -n | head -1 | cut -d' ' -f2-)"
  fi
  [ -n "$OUT_DIR" ] && [ -f "$OUT_DIR/index.html" ] || die "Build finished but no index.html was found under dist/."
  ok "Built into $OUT_DIR"
  cp -a "$OUT_DIR/." "$STAGE/"
else
  OUT_DIR="${OUT_DIR:-.}"
  step "Copying static files from $OUT_DIR"
  rsync -a --exclude .git --exclude node_modules --exclude README.md "$OUT_DIR/" "$STAGE/"
fi
[ -f "$STAGE/index.html" ] || die "No index.html in the new version; refusing to publish it."

# ------------------------------------------------------------------ version
# Every deploy gets the next number: 0.0.1, 0.0.2, ... The count is kept next to the site (outside the web
# root) and only saved once the deploy has worked, so a failed deploy doesn't use up a number. To jump ahead,
# put a number there yourself: echo 1.0.0 | sudo tee /var/www/<domain>/.version  (the next deploy is 1.0.1).
PARENT="$(dirname "$WEBROOT")"
LAST="$(sudo cat "$PARENT/.version" 2>/dev/null | tr -d '[:space:]' || true)"
[[ "$LAST" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || LAST="0.0.0"
VERSION="${LAST%.*}.$(( ${LAST##*.} + 1 ))"
WHEN_ISO="$(date -Iseconds)"; WHEN="$(date '+%a %-d %b %Y, %H:%M %Z')"
[ -e "$STAGE/version.html" ] && warn "The site has its own version.html; it's replaced by the deploy's."
cat > "$STAGE/version.html" <<HTML
<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>$DOMAIN · version $VERSION</title>
<style>
  :root { color-scheme: light dark; }
  body { margin: 0; min-height: 100vh; display: grid; place-items: center; font: 16px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif;
         background: Canvas; color: CanvasText; }
  main { padding: 32px; text-align: center; }
  .site { margin: 0; font-size: 15px; opacity: .7; }
  h1 { margin: 4px 0 10px; font: 700 64px/1.1 ui-monospace, "SF Mono", Consolas, monospace; letter-spacing: -.02em; }
  p { margin: 2px 0; opacity: .75; }
  code { font: 14px ui-monospace, "SF Mono", Consolas, monospace; }
</style>
</head>
<body>
<main>
  <p class="site">$DOMAIN</p>
  <h1>$VERSION</h1>
  <p>Deployed <time datetime="$WHEN_ISO">$WHEN</time></p>
  <p>Commit <code>$NEW</code></p>
</main>
</body>
</html>
HTML
printf '{"version": "%s", "deployed": "%s", "commit": "%s"}\n' "$VERSION" "$WHEN_ISO" "$NEW" > "$STAGE/version.json"
ok "Version $VERSION"

# ------------------------------------------------------------------ publish (swap)
LIVE="$WEBROOT"; MAINT=0
if [ -d "$WEBROOT.live" ]; then LIVE="$WEBROOT.live"; MAINT=1; fi     # maintenance page is up: update the real site behind it
step "Publishing to $LIVE"
sudo mkdir -p "$PARENT"
sudo rm -rf "$LIVE.new" "$LIVE.old"
sudo cp -a "$STAGE" "$LIVE.new"
sudo chown -R www-data:www-data "$LIVE.new"
sudo chmod 755 "$LIVE.new"
[ -d "$LIVE" ] && sudo mv "$LIVE" "$LIVE.old"
sudo mv "$LIVE.new" "$LIVE"
ok "New version is live ($(find "$STAGE" -type f | wc -l) files)"

# Keep the previous 3 versions next to the site (not inside the web root) so the dashboard can roll back.
keep_release() {
  if [ -d "$LIVE.old" ]; then
    PREV="$(sudo cat "$PARENT/.current-release" 2>/dev/null || true)"; PREV="${PREV:-$OLD}"
    sudo mkdir -p "$PARENT/.releases"
    sudo mv "$LIVE.old" "$PARENT/.releases/$(date '+%Y%m%d-%H%M%S')-$PREV"
    sudo ls -1t "$PARENT/.releases" | tail -n +4 | while read -r old; do sudo rm -rf "${PARENT:?}/.releases/$old"; done
  fi
  echo "$NEW" | sudo tee "$PARENT/.current-release" >/dev/null
  echo "$VERSION" | sudo tee "$PARENT/.version" >/dev/null       # this number is used up now
}

# ------------------------------------------------------------------ health check
if [ "$MAINT" = 1 ]; then
  keep_release
  warn "The maintenance page is still on, so visitors see it until you turn it off."
else
  step "Checking the site answers"
  CODE="$(curl -s -o /dev/null -w '%{http_code}' -H "Host: $DOMAIN" --max-time 10 http://127.0.0.1/ || true)"; CODE="${CODE:-000}"
  case "$CODE" in
    200|301|302|308) ok "http://$DOMAIN → $CODE"; keep_release ;;
    *)
      if [ -d "$LIVE.old" ]; then
        sudo rm -rf "$LIVE"; sudo mv "$LIVE.old" "$LIVE"
        die "The site answered $CODE, so the previous version was put back."
      fi
      die "The site answered $CODE."
      ;;
  esac
fi

echo "$(date '+%Y-%m-%d %H:%M:%S') deploy $DOMAIN $NEW $VERSION ok" >> "$HOME/.site_deploy.log"
if [ -n "$NOTIFY" ] && command -v mail >/dev/null; then
  echo "$DOMAIN version $VERSION was deployed ($NEW: $(git log -1 --format=%s)) at $(date). This is an automated notification." \
    | mail -s "Deploy successful - $DOMAIN" "$NOTIFY" 2>/dev/null && ok "Emailed $NOTIFY" || warn "Couldn't send the email"
fi
echo "RESULT ok $DOMAIN $NEW $VERSION"
exit 0
}
