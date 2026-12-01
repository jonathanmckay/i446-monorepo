#!/bin/zsh
# Build the watch APK (Neon Watch, module :wear) and push it to the watch.
#
#   ./install-wear.sh <ip:port>     # the watch's Wireless-debugging address
#   ./install-wear.sh               # reuse a watch `adb devices` already lists
#   ./install-wear.sh pair <ip:pairport> <code> <ip:port>   # first run on a Mac
#   ./install-wear.sh pair-auto <code>   # first run, pair port found over mDNS
#   (with no ip:port and nothing attached, the watch is found over mDNS)
#   ./install-wear.sh test [HH:MM] [ip:port]   # no build: buzz the watch at
#                                 HH:MM today (default: 2 minutes from now)
#
# On the watch: Settings → Developer options → Wireless debugging. The port
# changes whenever the toggle flips, and the first time this Mac must be
# paired (`adb pair ip:pairport` with the on-screen code). The watch and
# this Mac must be on the same Wi-Fi. Only the watch is reinstalled: the
# 30-minute nudge needs nothing new on the phone.
set -euo pipefail
cd "$(dirname "$0")"
export JAVA_HOME="${JAVA_HOME:-/opt/homebrew/opt/openjdk@17}"
# Use the SDK's own adb (sdkmanager "platform-tools"). The Homebrew cask copy
# is quarantined and hangs on a Gatekeeper prompt in a headless session.
export PATH="/opt/homebrew/share/android-commandlinetools/platform-tools:$PATH"

# Ix's adb server cannot open LAN connections (macOS Local Network privacy:
# a bare CLI binary never prompts and has no System Settings entry; python3
# from the same shell can). via_relay starts adb-relay.py in front of a
# watch address; the trap is top-level because zsh fires a function's EXIT
# trap when the function returns (2026-11-30).
RELAY_PID=""; RELAY_ADDR=""
trap '[[ -n "$RELAY_PID" ]] && kill "$RELAY_PID" 2>/dev/null; true' EXIT
via_relay() {  # via_relay <ip:port> → sets RELAY_ADDR=127.0.0.1:<port>
  local f; f=$(mktemp)
  [[ -n "$RELAY_PID" ]] && kill "$RELAY_PID" 2>/dev/null
  python3 "$PWD/adb-relay.py" "${1%:*}" "${1##*:}" >"$f" 2>/dev/null &
  RELAY_PID=$!
  local i; for i in 1 2 3 4 5; do [[ -s "$f" ]] && break; sleep 0.5; done
  RELAY_ADDR="127.0.0.1:$(head -1 "$f")"; rm -f "$f"
  [[ "$RELAY_ADDR" != "127.0.0.1:" ]]
}

# First time from a given Mac: ./install-wear.sh pair <ip:pairport> <code> <ip:port>
# (watch: Wireless debugging → Pair new device shows the pair port and code;
# the main Wireless debugging screen shows the connect port).
if [[ "${1:-}" == pair ]]; then
  [[ $# -eq 4 ]] || { echo "usage: $0 pair <ip:pairport> <code> <ip:port>"; exit 1; }
  echo "→ adb pair $2"
  out=$(adb pair "$2" "$3" 2>&1) || true; echo "  $out"
  [[ "$out" == *Successfully* ]] || { echo "✗ pairing failed (code expired? pair port changed?)"; exit 1; }
  shift 3
fi

# test [HH:MM] [ip:port]: schedule a test nudge on the installed app.
test_at=""
if [[ "${1:-}" == test ]]; then
  shift
  if [[ "${1:-}" =~ '^[0-9]{1,2}:[0-9]{2}$' ]]; then
    test_at=$(date -j -f "%Y-%m-%d %H:%M:%S" "$(date +%F) $1:00" +%s)
    shift
  else
    test_at=$(( $(date +%s) + 120 ))
  fi
  (( test_at > $(date +%s) + 20 )) || { echo "✗ $(date -r $test_at +%H:%M) is not in the future"; exit 1; }
fi

# mdns_addr <service>: the first ip:port adb's mDNS browser lists for that
# service (_adb-tls-connect = Wireless debugging on, _adb-tls-pairing = the
# Pair new device screen is open). Retries: a fresh adb server lists nothing
# for the first second or two.
mdns_addr() {
  local i a
  for i in 1 2 3 4 5 6; do
    a=$(adb mdns services 2>/dev/null | awk -v s="$1" 'index($2, s) {print $3; exit}')
    [[ -n "$a" ]] && { echo "$a"; return 0; }
    sleep 2
  done
  return 1
}

# bonjour_addr <service>: same as mdns_addr through macOS Bonjour (dns-sd),
# which sees the watch when adb's own browser lists nothing (Ix, 2026-11-30).
# dns-sd never exits, so it runs 3s in the background; the watch shows up
# once per interface, so take the first instance.
bonjour_addr() {
  local f inst hp host ip; f=$(mktemp)
  dns-sd -B "$1._tcp" local. >"$f" 2>&1 & local p=$!; sleep 3; kill $p 2>/dev/null
  inst=$(awk '$2=="Add"{print $NF; exit}' "$f")
  [[ -n "$inst" ]] || { rm -f "$f"; return 1; }
  dns-sd -L "$inst" "$1._tcp" local. >"$f" 2>&1 & p=$!; sleep 3; kill $p 2>/dev/null
  hp=$(grep -o 'reached at [^ ]*' "$f" | head -1 | awk '{print $3}'); rm -f "$f"
  [[ -n "$hp" ]] || return 1
  host=${hp%:*}; host=${host%.}
  ip=$(dscacheutil -q host -a name "$host" | awk '/^ip_address:/{print $2; exit}')
  [[ -n "$ip" ]] || return 1
  echo "$ip:${hp##*:}"
}

# pair-auto <code>: pair with the watch whose Pair new device screen is open,
# found over mDNS, so only the 6-digit code has to be read off the watch.
if [[ "${1:-}" == pair-auto ]]; then
  [[ $# -eq 2 || $# -eq 3 ]] || { echo "usage: $0 pair-auto <code> [ip:pairport]"; exit 1; }
  adb start-server >/dev/null 2>&1 || true
  # Optional explicit pair address (2026-11-22): adb's own mDNS browser can
  # list nothing while Bonjour (dns-sd -B _adb-tls-pairing._tcp) sees the watch.
  pa="${3:-}"
  [[ -n "$pa" ]] || pa=$(mdns_addr _adb-tls-pairing) || pa=$(bonjour_addr _adb-tls-pairing) \
    || { echo "✗ no watch is showing Pair new device on this Wi-Fi"; exit 1; }
  echo "→ adb pair $pa"
  out=$(adb pair "$pa" "$2" 2>&1) || true; echo "  $out"
  # The pairing connection is opened by the adb server too: relay on failure.
  if [[ "$out" != *Successfully* ]] && via_relay "$pa"; then
    echo "→ adb pair $pa via relay $RELAY_ADDR"
    out=$(adb pair "$RELAY_ADDR" "$2" 2>&1) || true; echo "  $out"
  fi
  [[ "$out" == *Successfully* ]] || { echo "✗ pairing failed (code expired?)"; exit 1; }
  exit 0
fi

addr="${1:-}"
# No address and nothing attached: find the watch's Wireless debugging port
# over mDNS instead of having it typed in.
if [[ -z "$addr" ]] && ! adb devices | awk 'NR>1 && $2=="device"{f=1} END{exit !f}'; then
  addr=$(mdns_addr _adb-tls-connect) || addr=$(bonjour_addr _adb-tls-connect) \
    || { echo "✗ no watch found on this Wi-Fi (Wireless debugging on? same network?)"; exit 1; }
  echo "→ found $addr over mDNS"
fi
if [[ -n "$addr" ]]; then
  echo "→ adb connect $addr"
  out=$(adb connect "$addr" 2>&1) || true; echo "  $out"
  if [[ "$out" != *connected* && "$addr" != 127.0.0.1:* ]] && via_relay "$addr"; then
    echo "→ adb connect $addr via relay $RELAY_ADDR"
    out=$(adb connect "$RELAY_ADDR" 2>&1) || true; echo "  $out"
    [[ "$out" == *connected* ]] && addr="$RELAY_ADDR"
    sleep 1
  fi
  [[ "$out" == *connected* && "$(adb -s "$addr" get-state 2>/dev/null)" == device ]] \
    || { echo "✗ could not connect (Wireless debugging on? current port? this Mac paired?)"; exit 1; }
fi
serial="${addr:-$(adb devices | awk 'NR>1 && $2=="device"{print $1; exit}')}"
[[ -n "$serial" ]] || { echo "✗ no device attached — pass the watch's ip:port"; exit 1; }
kind=$(adb -s "$serial" shell getprop ro.build.characteristics | tr -d '\r')
[[ "$kind" == *watch* ]] || { echo "✗ $serial is not a watch ($kind) — this APK is the wear module"; exit 1; }

if [[ -n "$test_at" ]]; then
  # --activity-clear-task: without it a second launch only brings the old
  # task forward and the extra never reaches onCreate.
  out=$(adb -s "$serial" shell am start --activity-clear-task \
    -n com.mckay.neg1n/com.mckay.neg1n.wear.MainActivity --el test_nudge_at "${test_at}000" 2>&1)
  [[ "$out" != *Warning* && "$out" != *Error* ]] || { echo "✗ $out"; exit 1; }
  echo "  $out"
  # Tag-filtered dump, polled: a 200-line tail of the whole log misses the
  # line on a chatty watch, and a cold start can take a few seconds.
  armed=""
  for i in 1 2 3 4 5 6; do
    sleep 2
    adb -s "$serial" logcat -d -s Neg1n 2>/dev/null | grep -q "Nudge: test armed for ${test_at}000" && { armed=1; break; }
  done
  if [[ -z "$armed" ]]; then
    echo "✗ the app did not arm the test (is this build installed? run without 'test' first)"
    echo "  last Neg1n log lines:"; adb -s "$serial" logcat -d -s Neg1n 2>/dev/null | tail -8
    exit 1
  fi
  # Back to the watch face: a notification can stay silent under its own app.
  adb -s "$serial" shell input keyevent KEYCODE_HOME
  echo "✓ test nudge armed for $(date -r $test_at +%H:%M:%S); keep the watch on your wrist, DND/Bedtime off"
  echo "  after: adb -s $serial logcat -d | grep 'Nudge: test'"
  exit 0
fi

echo "→ ./gradlew :wear:testDebugUnitTest :wear:assembleDebug"
./gradlew :wear:testDebugUnitTest :wear:assembleDebug -q 2>&1 | grep -v "SDK processing\|SDK XML" || true
apk=wear/build/outputs/apk/debug/wear-debug.apk
[[ -s "$apk" && "$apk" -nt wear/src/main/AndroidManifest.xml ]] || { echo "✗ build failed or APK is stale: $apk"; exit 1; }
echo "→ adb install -r $apk"
adb -s "$serial" install -r "$apk"
# Notifications are a runtime permission from Wear OS 4; grant it here so the
# first nudge does not depend on a tap. Harmless on older watches.
adb -s "$serial" shell pm grant com.mckay.neg1n android.permission.POST_NOTIFICATIONS 2>/dev/null || true
# Opening the app arms the alarm (a fresh install has none until first run).
adb -s "$serial" shell am start -n com.mckay.neg1n/com.mckay.neg1n.wear.MainActivity >/dev/null
echo "✓ Neon Watch installed ($(du -h "$apk" | cut -f1)); nudge armed"
echo "  check: adb -s $serial logcat -d | grep Neg1n"
