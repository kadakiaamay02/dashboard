#!/usr/bin/env bash
# Updates the dashboard itself, on the web Pi:  bash ~/dashboard/deploy.sh
#   1. pulls from GitHub, builds the Angular app (web/) and publishes it   (server/remote/site-deploy.sh)
#   2. updates the API's Python packages if requirements.txt changed
#   3. restarts the API if anything in server/ changed (or with --restart)
# Pressing Deploy on the dashboard's own row runs this too. Then the API restarts a couple of
# seconds after the deploy finishes, and the page reconnects by itself.
{
set -euo pipefail
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SERVER="$REPO/server"
FORCE_RESTART=0; [ "${1:-}" = "--restart" ] && FORCE_RESTART=1

DOMAIN="$(python3 -c "import json;print(json.load(open('$SERVER/config.json')).get('domain',''))" 2>/dev/null || true)"
[ -n "$DOMAIN" ] || { echo "  ✗ No domain in server/config.json. Run: bash deploy/install.sh --domain <your domain>"; exit 1; }

OLD="$(git -C "$REPO" rev-parse HEAD)"
bash "$SERVER/remote/site-deploy.sh" "$DOMAIN"
NEW="$(git -C "$REPO" rev-parse HEAD)"
CHANGED="$(git -C "$REPO" diff --name-only "$OLD" "$NEW")"

# Older installs ran the API with 16 threads; open terminals and live logs each keep one busy.
UNIT=/etc/systemd/system/pi-dashboard.service
if [ -f "$UNIT" ] && grep -q -- '--threads 16 ' "$UNIT"; then
  echo "==> Giving the API more threads (for terminals and live logs)"
  sudo sed -i 's/--threads 16 /--threads 32 /' "$UNIT" && sudo systemctl daemon-reload && FORCE_RESTART=1
  echo "  ✓ Done"
fi

if grep -q '^server/requirements.txt$' <<<"$CHANGED"; then
  echo "==> Updating the API's Python packages"
  "$SERVER/.venv/bin/python" -m pip install --quiet --disable-pip-version-check -r "$SERVER/requirements.txt"
  echo "  ✓ Done"
fi

if [ "${DASHBOARD_NO_RESTART:-0}" = 1 ]; then
  sudo systemctl restart pi-dashboard
elif [ "$FORCE_RESTART" = 1 ] || grep -q '^server/' <<<"$CHANGED"; then
  echo "==> Restarting the API"
  if [ -t 1 ]; then
    sudo systemctl restart pi-dashboard
    for _ in 1 2 3 4 5 6 7 8 9 10; do curl -fs http://127.0.0.1:8765/api/health >/dev/null 2>&1 && break; sleep 1; done
    curl -fs http://127.0.0.1:8765/api/health >/dev/null && echo "  ✓ API is back" \
      || { echo "  ✗ The API didn't come back. See: journalctl -u pi-dashboard -n 50"; exit 1; }
  else
    # Started from the dashboard itself: restart after this job has reported back.
    nohup bash -c 'sleep 3; sudo systemctl restart pi-dashboard' >/dev/null 2>&1 &
    echo "  ✓ The dashboard restarts in a few seconds; this page reconnects by itself."
  fi
else
  echo "  ✓ API code unchanged, no restart needed"
fi
}
