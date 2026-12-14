#!/usr/bin/env bash
# Turns this Raspberry Pi into a wall frame for Laezy Dashboard: it starts straight into the frame page,
# full screen, and switches the screen off during the night hours set in Settings › Wall frame.
#
# Run it as your normal user (not with sudo) on Raspberry Pi OS with desktop, Bookworm or newer.
# The dashboard gives you the exact command; it looks like:
#   curl -fsSL -H "X-Frame-Key: fk_…" https://<dashboard>/api/frame/setup.sh | bash -s -- fk_… [1600x600] [flip]
# The optional size forces the screen's resolution, for screens that don't report it themselves
# (Waveshare's 9.3" 1600x600 is one). "flip" turns the picture and touch upside down, for a screen
# that hangs the other way up. Plug the screen into the Pi's HDMI 0, the port next to USB-C.
# Safe to run again (for a new key, say). To get the newest version with the same key and options:
#   curl -fsSL -H "X-Frame-Key: $(cat ~/.config/laezy-frame/key)" https://<dashboard>/api/frame/setup.sh | bash -s -- --update
# To undo:  … | bash -s -- --remove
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
  sudo rm -f /etc/udev/rules.d/99-laezy-frame-touch.rules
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
MODE=""
FLIP=""
if [[ "$KEY" == "--update" ]]; then   # same key and options as last time, newest launcher
  KEY="$(cat "$CONF/key" 2>/dev/null || true)"
  [[ -n "$KEY" ]] || fail "This Pi isn't set up as a frame yet. Run the command from Settings › Wall frame."
  [[ -f "$CONF/rotate" ]] && FLIP=1
  set -- "$KEY"
fi
[[ "$KEY" =~ ^fk_[A-Za-z0-9_-]+$ ]] || fail "Give the frame key: … | bash -s -- fk_yourkey (Settings › Wall frame makes one)."
for arg in "${@:2}"; do
  if [[ "$arg" =~ ^[0-9]{3,4}x[0-9]{3,4}$ ]]; then MODE="$arg"
  elif [[ "$arg" == flip ]]; then FLIP=1
  else fail "Didn't understand \"$arg\". After the key: a screen size like 1600x600, and/or flip."
  fi
done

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
# wlopm switches only the backlight off at night; without it the screen is switched off altogether
command -v wlopm >/dev/null || ! apt-cache show wlopm >/dev/null 2>&1 || need+=(wlopm)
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
if [[ -n "$FLIP" ]]; then echo 180 > "$CONF/rotate"; else rm -f "$CONF/rotate"; fi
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

# The real screen: the first HDMI or DSI output. Never NOOP-/HEADLESS-, the virtual screen that
# Raspberry Pi Connect adds whenever no real screen is switched on.
output() { wlr-randr 2>/dev/null | awk '/^[^ ]/ && $1 !~ /^(NOOP|HEADLESS)-/ { print $1; exit }'; }
enabled() { wlr-randr 2>/dev/null | awk -v o="$1" '/^[^ ]/ { cur = $1 } cur == o && /Enabled:/ { print $2; exit }'; }
powered() { wlopm 2>/dev/null | awk -v o="$1" '$1 == o { print $2; exit }'; }
ROTATE="$(cat "$CONF/rotate" 2>/dev/null || echo normal)"   # 180 when the frame hangs the other way up

turn() {   # put the picture the right way round (the setup's "flip" option)
  local out
  out="$(output)"
  [[ -n "$out" && "$ROTATE" != normal ]] && wlr-randr --output "$out" --transform "$ROTATE"
}

state() {   # on or off, as the screen really is right now
  local out="$1"
  [[ "$(enabled "$out")" == yes ]] || { echo off; return; }
  command -v wlopm >/dev/null && [[ "$(powered "$out")" == off ]] && { echo off; return; }
  echo on
}

set_screen() {
  local out="$1" want="$2"
  if [[ "$want" == on ]]; then
    [[ "$(enabled "$out")" == yes ]] || wlr-randr --output "$out" --on --transform "$ROTATE" || return 1
    if command -v wlopm >/dev/null; then wlopm --on "$out" || return 1; fi
  elif command -v wlopm >/dev/null; then
    # Only the backlight goes off: the screen stays in the desktop, so nothing moves to a virtual one.
    wlopm --off "$out" || return 1
  else
    wlr-randr --output "$out" --off || return 1
  fi
}

screen_loop() {
  local want out
  while sleep 60; do
    want="$(curl -fsS -m 10 -H "X-Frame-Key: $KEY" "$URL/api/frame/screen" 2>/dev/null | tr -d '[:space:]')"
    [[ "$want" == on || "$want" == off ]] || continue      # dashboard not reachable: leave the screen as it is
    out="$(output)"
    [[ -n "$out" ]] || continue                            # no real screen plugged in
    # Compared with how the screen really is, every minute, so a screen that didn't wake is tried again.
    [[ "$(state "$out")" == "$want" ]] && continue
    if set_screen "$out" "$want" && [[ "$(state "$out")" == "$want" ]]; then
      log "screen $want ($out)"
    else
      log "screen $want ($out) didn't work, trying again in a minute"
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

turn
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

say "Turning the picture"
if [[ -n "$FLIP" ]]; then
  # touch has to turn with the picture: libinput's calibration matrix for 180 degrees
  echo 'ENV{ID_INPUT_TOUCHSCREEN}=="1", ENV{LIBINPUT_CALIBRATION_MATRIX}="-1 0 1 0 -1 1"' \
    | sudo tee /etc/udev/rules.d/99-laezy-frame-touch.rules >/dev/null
  ok "upside down (picture and touch)"
else
  sudo rm -f /etc/udev/rules.d/99-laezy-frame-touch.rules
  ok "the normal way up"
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
