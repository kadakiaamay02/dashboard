#!/usr/bin/env bash
# Runs ON the web Pi (streamed over SSH by the dashboard). Installs Ollama, a local LLM server, so that
# it can't get in the way of the websites, then downloads a model and measures how fast it runs.
#
#   ai-setup.sh [model] [memory limit]        e.g.  ai-setup.sh qwen3.5:2b 4G
#   ai-setup.sh remove                        stops Ollama and deletes its models (keeps nothing running)
#
# The limits (systemd drop-in, re-applied on every run):
#   - listens on 127.0.0.1 only: nothing on your network or the internet can reach it
#   - at most 3 of the 4 CPU cores, lowest disk priority, and nice 10, so Apache and your API stay quick
#   - a hard memory cap, and the model is unloaded after 5 idle minutes to give the RAM back
#   - one request at a time
{
set -euo pipefail

step() { echo "==> $*"; }
ok()   { echo "  ✓ $*"; }
warn() { echo "  ! $*"; }
die()  { echo "  ✗ $*"; exit 1; }

MODEL="${1:-qwen3.5:2b}"
MEM_MAX="${2:-4G}"
API="http://127.0.0.1:11434"
DROPIN=/etc/systemd/system/ollama.service.d/dashboard-limits.conf

[ "$(id -u)" -ne 0 ] || die "Run as your normal user; the script uses sudo itself."
sudo -n true 2>/dev/null || die "This user needs passwordless sudo to install the AI service."

# ------------------------------------------------------------------ remove
if [ "$MODEL" = "remove" ]; then
  step "Removing the AI service"
  if systemctl list-unit-files ollama.service >/dev/null 2>&1; then
    sudo -n systemctl disable --now ollama >/dev/null 2>&1 || true
    ok "Ollama stopped and won't start at boot"
  fi
  for d in /usr/share/ollama/.ollama/models "$HOME/.ollama/models"; do
    if sudo -n test -d "$d"; then sudo -n rm -rf "$d"; ok "Deleted the models in $d"; fi
  done
  echo "  The ollama program itself is left in /usr/local/bin; run the setup again to turn it back on."
  echo "RESULT ok removed"
  exit 0
fi

[[ "$MODEL" =~ ^[a-z0-9][a-z0-9._/-]*(:[A-Za-z0-9._-]+)?$ ]] || die "That doesn't look like an Ollama model name: $MODEL"
[[ "$MEM_MAX" =~ ^[0-9]+[MG]$ ]] || die "Memory limit should look like 4G or 3500M."

# ------------------------------------------------------------------ room?
step "Checking this Pi has room"
# The kernel can be 64-bit while the programs are 32-bit (32-bit Raspberry Pi OS on a Pi 4/5 reports
# aarch64 from uname), so ask the package manager what the programs themselves are.
USERLAND="$(dpkg --print-architecture 2>/dev/null || uname -m)"
case "$USERLAND" in
  arm64|amd64|aarch64|x86_64) ;;
  armhf|armel|i386)
    die "This Pi runs 32-bit Raspberry Pi OS ($USERLAND, kernel $(uname -m)). Ollama only comes as a 64-bit program, so it can't run on this Pi as it is." ;;
  *) die "Ollama needs a 64-bit OS (this one is $USERLAND)." ;;
esac
MEM_MB=$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo)
FREE_GB=$(df -BG --output=avail / | tail -1 | tr -dc '0-9')
echo "  RAM ${MEM_MB} MB, ${FREE_GB} GB free on disk"
[ "$MEM_MB" -ge 3500 ] || die "This Pi has under 4 GB of RAM; a model would push the websites out of memory."
CAP_MB=$(( ${MEM_MAX%[MG]} * $([[ "$MEM_MAX" == *G ]] && echo 1024 || echo 1) ))
[ "$CAP_MB" -le $(( MEM_MB - 2048 )) ] || die "A ${MEM_MAX} cap leaves under 2 GB for everything else on this ${MEM_MB} MB Pi. Pick a smaller model."
[ "$FREE_GB" -ge 6 ] || die "Less than 6 GB free on disk. Free some space first (the model alone is a few GB)."
[ "$MEM_MB" -ge 7000 ] || warn "Only ${MEM_MB} MB of RAM: stick to the smallest models (qwen3.5:0.8b)."

# ------------------------------------------------------------------ install
if command -v ollama >/dev/null 2>&1; then
  ok "Ollama is installed ($(ollama --version 2>/dev/null | grep -oE '[0-9]+\.[0-9]+\.[0-9]+' | head -1 || echo '?'))"
else
  step "Installing Ollama (official installer from ollama.com)"
  command -v curl >/dev/null || sudo -n apt-get install -y -q curl >/dev/null
  tmp="$(mktemp)"
  curl -fsSL https://ollama.com/install.sh -o "$tmp" || die "Couldn't download the installer. Is the Pi online?"
  # The installer prints progress bars; keep the console readable.
  if ! sh "$tmp" 2>&1 | tr '\r' '\n' | grep -vE '^\s*#|^\s*$|%' | sed 's/^/  /'; then
    rm -f "$tmp"; die "The Ollama installer failed (see above)."
  fi
  rm -f "$tmp"
  command -v ollama >/dev/null || die "Ollama didn't install (see above)."
  ok "Installed"
fi
# The file being there isn't enough: make sure this Pi can actually run it.
if ! ollama --version >/dev/null 2>&1; then
  die "Ollama is installed but won't run on this Pi: $(ollama --version 2>&1 | head -1)"
fi

# ------------------------------------------------------------------ limits
step "Applying the limits that protect your websites"
sudo -n mkdir -p "$(dirname "$DROPIN")"
sudo -n tee "$DROPIN" >/dev/null <<EOF
# Written by the Laezy Dashboard (server/remote/ai-setup.sh). Re-written on every AI setup.
[Service]
Environment="OLLAMA_HOST=127.0.0.1:11434"
Environment="OLLAMA_KEEP_ALIVE=5m"
Environment="OLLAMA_NUM_PARALLEL=1"
Environment="OLLAMA_MAX_LOADED_MODELS=1"
Environment="OLLAMA_MAX_QUEUE=4"
CPUQuota=300%
MemoryMax=$MEM_MAX
Nice=10
IOSchedulingClass=idle
EOF
sudo -n systemctl daemon-reload
sudo -n systemctl enable ollama >/dev/null 2>&1 || true
sudo -n systemctl restart ollama
ok "Local only (127.0.0.1), at most 3 cores, memory capped at $MEM_MAX, unloads after 5 idle minutes"

for _ in $(seq 1 30); do curl -fs "$API/api/version" >/dev/null 2>&1 && break; sleep 1; done
if ! curl -fs "$API/api/version" >/dev/null 2>&1; then
  warn "Ollama didn't start. Its log says:"
  sudo -n journalctl -u ollama -n 8 --no-pager -o cat 2>/dev/null | sed 's/^/    /' || true
  die "Ollama didn't start (see above)."
fi

# ------------------------------------------------------------------ model
step "Downloading $MODEL (only the first time; a few GB)"
curl -sN "$API/api/pull" -d "{\"model\": \"$MODEL\"}" | python3 -c '
import json, sys
last = -1
for line in sys.stdin:
    try: m = json.loads(line)
    except ValueError: continue
    if m.get("error"):
        print("  ✗ " + m["error"]); sys.exit(1)
    total, done = m.get("total"), m.get("completed")
    if total and done is not None and total > 200_000_000:          # the big layer: show every 10%
        pct = int(done * 100 / total) // 10 * 10
        if pct != last:
            last = pct
            print(f"  {pct:3d}%  {done/1e9:.1f} of {total/1e9:.1f} GB", flush=True)
    elif m.get("status") in ("verifying sha256 digest", "writing manifest", "success"):
        print("  " + m["status"], flush=True)
' || die "Couldn't download $MODEL. Check the name on ollama.com/library."
ok "$MODEL is ready"

# Other models take room on disk; list them so you can decide.
OTHERS=$(curl -fs "$API/api/tags" | python3 -c '
import json, sys
want = sys.argv[1]
for m in json.load(sys.stdin).get("models", []):
    name, size = m["name"], m["size"] / 1e9
    if name not in (want, want + ":latest"):
        print(f"{name} ({size:.1f} GB)")' "$MODEL" || true)
[ -z "$OTHERS" ] || warn "Also on disk: $(echo "$OTHERS" | paste -sd, -). Remove with: ollama rm <name>"

# ------------------------------------------------------------------ speed test
step "Trying it out"
curl -fs "$API/api/generate" -d "{\"model\": \"$MODEL\", \"prompt\": \"In one short sentence, say hello to a Raspberry Pi.\", \"stream\": false, \"think\": false, \"options\": {\"num_predict\": 40, \"num_thread\": 3}}" \
  | python3 -c '
import json, sys
r = json.load(sys.stdin)
text = (r.get("response") or "").strip().replace("\n", " ")
load = r.get("load_duration", 0) / 1e9
n, d = r.get("eval_count", 0), r.get("eval_duration", 1) / 1e9
pn, pd = r.get("prompt_eval_count", 0), max(r.get("prompt_eval_duration", 1), 1) / 1e9
print(f"  “{text[:160]}”")
print(f"  Loaded in {load:.0f}s · reads {pn/pd:.0f} tokens/s · writes {n/d:.1f} tokens/s")
' || die "The model didn't answer. Check: journalctl -u ollama -n 30"

FREE_MB=$(awk '/MemAvailable/ {print int($2/1024)}' /proc/meminfo)
ok "Memory still available with the model loaded: ${FREE_MB} MB"
[ "$FREE_MB" -ge 800 ] || warn "That's tight. Try a smaller model, or lower the memory limit."
echo "RESULT ok $MODEL"
}
