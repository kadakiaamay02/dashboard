#!/usr/bin/env bash
# Turns this Raspberry Pi into a wall frame for Laezy Dashboard: it starts straight into the frame page,
# full screen, and switches the screen off during the night hours set in Settings › Wall frame.
#
# Run it as your normal user (not with sudo) on Raspberry Pi OS with desktop, Bookworm or newer.
# The dashboard gives you the exact command; it looks like:
#   curl -fsSL -H "X-Frame-Key: fk_…" https://<dashboard>/api/frame/setup.sh | bash -s -- fk_… [1600x600]
# The optional size forces the screen's resolution, for screens that don't report it themselves
# (Waveshare's 9.3" 1600x600 is one). Plug the screen into the Pi's HDMI 0, the port next to USB-C.
# Safe to run again (for a new key, say). To undo:  … | bash -s -- --remove
set -euo pipefail

URL="__DASHBOARD_URL__"
CONF="$HOME/.config/laezy-frame"
LAUNCHER="$HOME/.local/bin/laezy-frame"
AUTOSTART="$HOME/.config/labwc/autostart"
MARK="# laezy-frame"

say()  { printf '==> %s\n' "$*"; }
ok()   { printf '  ✓ %s\n' "$*"; }
fail() { printf '  ✗ %s\n' "$*" >&2; exit 1; }

[[ $EUID -ne 0 ]] || fail "Run this as your normal user, not with sudo. It asks for sudo itself when it needs it."

if [[ "${1:-}" == "--remove" ]]; then
  say "Removing the wall frame"
  [[ -f "$AUTOSTART" ]] && sed -i "/$MARK/d" "$AUTOSTART"
  for f in /boot/firmware/cmdline.txt /boot/cmdline.txt; do
    [[ -f "$f" ]] && grep -q 'video=HDMI-A-1:' "$f" && sudo sed -i -E 's/ ?video=HDMI-A-1:[^ ]*//' "$f"
  done
  pkill -f "$LAUNCHER" 2>/dev/null || true
  rm -f "$LAUNCHER"
  rm -rf "$CONF"
  ok "Removed. The next restart opens the normal desktop."
  exit 0
fi

KEY="${1:-}"
MODE="${2:-}"
[[ "$KEY" =~ ^fk_[A-Za-z0-9_-]+$ ]] || fail "Give the frame key: … | bash -s -- fk_yourkey (Settings › Wall frame makes one)."
[[ -z "$MODE" || "$MODE" =~ ^[0-9]{3,4}x[0-9]{3,4}$ ]] || fail "The screen size should look like 1600x600."

say "Checking the key with $URL"
code="$(curl -s -o /dev/null -w '%{http_code}' -m 15 -H "X-Frame-Key: $KEY" "$URL/api/frame/screen" || true)"
case "$code" in
  200) ok "The dashboard knows this key" ;;
  403) fail "The dashboard doesn't accept this key. Make a new one in Settings › Wall frame." ;;
  *)   fail "Couldn't reach $URL (HTTP ${code:-none}). Is this Pi online?" ;;
esac

say "Checking the desktop"
if ! command -v labwc >/dev/null; then
  fail "This needs Raspberry Pi OS with desktop, using the labwc desktop (Bookworm or newer).
     If it's installed but on another desktop: sudo raspi-config › Advanced Options › Wayland › labwc."
fi
ok "labwc"

say "Installing what the frame needs"
need=()
BROWSER="$(command -v chromium || command -v chromium-browser || true)"
if [[ -z "$BROWSER" ]]; then
  if apt-cache show chromium >/dev/null 2>&1; then need+=(chromium); else need+=(chromium-browser); fi
fi
command -v wlr-randr >/dev/null || need+=(wlr-randr)
if ((${#need[@]})); then
  sudo apt-get update -qq
  sudo apt-get install -y "${need[@]}"
  BROWSER="$(command -v chromium || command -v chromium-browser)"
fi
ok "browser: $BROWSER"

say "Saving the key"
mkdir -p "$CONF"
chmod 700 "$CONF"
printf '%s\n' "$URL" > "$CONF/url"
( umask 077; printf '%s\n' "$KEY" > "$CONF/key" )
ok "$CONF"

say "Writing the launcher"
mkdir -p "$(dirname "$LAUNCHER")"
cat > "$LAUNCHER" <<'LAUNCH'
#!/usr/bin/env bash
# Laezy Dashboard wall frame. Started by the desktop when this Pi boots (see ~/.config/labwc/autostart).
# Keeps the frame page open full screen (opening it again if the browser closes, and once a day anyway),
# and every minute asks the dashboard whether the screen should be on or off.
CONF="$HOME/.config/laezy-frame"
URL="$(cat "$CONF/url")"
KEY="$(cat "$CONF/key")"
BROWSER="$(command -v chromium || command -v chromium-browser)"
LOG="$CONF/frame.log"
log() { printf '%s %s\n' "$(date '+%F %T')" "$*" >> "$LOG"; tail -n 300 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"; }

output() { wlr-randr 2>/dev/null | awk '/^[^ ]/ { print $1; exit }'; }

screen_loop() {
  local now=on want out
  while sleep 60; do
    want="$(curl -fsS -m 10 -H "X-Frame-Key: $KEY" "$URL/api/frame/screen" 2>/dev/null | tr -d '[:space:]')"
    [[ "$want" == on || "$want" == off ]] || continue      # dashboard not reachable: leave the screen as it is
    [[ "$want" == "$now" ]] && continue
    out="$(output)"
    [[ -n "$out" ]] || continue
    if wlr-randr --output "$out" "--$want"; then
      log "screen $want ($out)"
      now="$want"
    fi
  done
}

browser_loop() {
  while true; do
    rm -f "$CONF/profile/Singleton"* 2>/dev/null
    # A clean exit is never remembered as a crash, so no "restore pages?" bar after a power cut.
    sed -i 's/"exited_cleanly":false/"exited_cleanly":true/; s/"exit_type":"[^"]*"/"exit_type":"Normal"/' \
      "$CONF/profile/Default/Preferences" 2>/dev/null
    log "opening the frame"
    timeout 24h "$BROWSER" --kiosk --ozone-platform=wayland --user-data-dir="$CONF/profile" \
      --noerrdialogs --disable-infobars --no-first-run --disable-session-crashed-bubble \
      --disable-features=Translate,TranslateUI --password-store=basic --check-for-update-interval=31536000 \
      --autoplay-policy=no-user-gesture-required --overscroll-history-navigation=0 --disable-pinch \
      "$URL/frame#key=$KEY" >/dev/null 2>&1
    sleep 3
  done
}

screen_loop &
trap 'kill $(jobs -p) 2>/dev/null; exit' TERM INT
browser_loop
LAUNCH
chmod 755 "$LAUNCHER"
ok "$LAUNCHER"

say "Starting the frame when the desktop starts"
mkdir -p "$(dirname "$AUTOSTART")"
touch "$AUTOSTART"
sed -i "/$MARK/d" "$AUTOSTART"
printf '%s &  %s\n' "$LAUNCHER" "$MARK" >> "$AUTOSTART"
ok "$AUTOSTART"

say "Signing in to the desktop by itself, with screen blanking off"
if command -v raspi-config >/dev/null; then
  sudo raspi-config nonint do_boot_behaviour B4 && ok "signs in to the desktop at boot"
  sudo raspi-config nonint do_blanking 1 && ok "the screen doesn't blank by itself (night hours do that)"
else
  echo "  ! raspi-config isn't here. Set the Pi to sign in to the desktop by itself, and turn screen blanking off."
fi

if [[ -n "$MODE" ]]; then
  say "Setting the screen to $MODE"
  CMDLINE=/boot/firmware/cmdline.txt
  [[ -f "$CMDLINE" ]] || CMDLINE=/boot/cmdline.txt
  if [[ -f "$CMDLINE" ]]; then
    sudo sed -i -E 's/ ?video=HDMI-A-1:[^ ]*//' "$CMDLINE"
    sudo sed -i -E "1 s/\$/ video=HDMI-A-1:${MODE}@60D/" "$CMDLINE"
    ok "$CMDLINE (HDMI 0, the port next to USB-C)"
  else
    echo "  ! Couldn't find cmdline.txt. Add video=HDMI-A-1:${MODE}@60D to it by hand."
  fi
fi

say "Done"
echo "  Restart to open the frame:  sudo reboot"
echo "  To undo it later, run the same command with --remove in place of the key."
