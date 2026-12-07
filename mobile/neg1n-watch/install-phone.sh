#!/bin/zsh
# Build the Neon Watch PHONE companion (module :phone) and install it on the
# phone over Wireless debugging. Same signing key as the watch half.
#
#   ./install-phone.sh                 # find the phone over Bonjour
#   ./install-phone.sh <ip:port>       # the phone's Wireless-debugging address
#   ./install-phone.sh pair <ip:pairport> <code>   # first time from this Mac
#
# Phone: Settings → Developer options → Wireless debugging ON, same Wi-Fi as
# this Mac. After install the app opens and asks for Health Connect access
# (VO2max, resting heart rate, background read): Allow all.
set -euo pipefail
cd "$(dirname "$0")"
export JAVA_HOME="${JAVA_HOME:-/opt/homebrew/opt/openjdk@17}"
export PATH="/opt/homebrew/share/android-commandlinetools/platform-tools:$PATH"

# Ix's adb server cannot open LAN connections (see install-wear.sh): relay.
RELAY_PID=""; RELAY_ADDR=""
trap '[[ -n "$RELAY_PID" ]] && kill "$RELAY_PID" 2>/dev/null; true' EXIT
via_relay() {
  local f; f=$(mktemp)
  python3 "$PWD/adb-relay.py" "${1%:*}" "${1##*:}" >"$f" 2>/dev/null &
  RELAY_PID=$!
  local i; for i in 1 2 3 4 5; do [[ -s "$f" ]] && break; sleep 0.5; done
  RELAY_ADDR="127.0.0.1:$(head -1 "$f")"; rm -f "$f"
  [[ "$RELAY_ADDR" != "127.0.0.1:" ]]
}

if [[ "${1:-}" == pair ]]; then
  [[ $# -eq 3 ]] || { echo "usage: $0 pair <ip:pairport> <code>"; exit 1; }
  out=$(adb pair "$2" "$3" 2>&1) || true
  if [[ "$out" != *Successfully* ]] && via_relay "$2"; then out=$(adb pair "$RELAY_ADDR" "$3" 2>&1) || true; fi
  echo "  $out"; [[ "$out" == *Successfully* ]] || exit 1
  exit 0
fi

# phone_addr: the first Wireless-debugging device on this Wi-Fi that is not
# a watch (Bonjour TXT name), as ip:port.
phone_addr() {
  local f inst p hp host ip; f=$(mktemp)
  dns-sd -B _adb-tls-connect._tcp local. >"$f" 2>&1 & p=$!; sleep 3; kill $p 2>/dev/null
  for inst in $(awk '$2=="Add"{print $NF}' "$f" | sort -u); do
    dns-sd -L "$inst" _adb-tls-connect._tcp local. >"$f.l" 2>&1 & p=$!; sleep 2; kill $p 2>/dev/null
    grep -qi 'watch' "$f.l" && continue
    hp=$(grep -o 'reached at [^ ]*' "$f.l" | head -1 | awk '{print $3}')
    [[ -n "$hp" ]] || continue
    host=${hp%:*}; host=${host%.}
    ip=$(dscacheutil -q host -a name "$host" | awk '/^ip_address:/{print $2; exit}')
    [[ -n "$ip" ]] && { rm -f "$f" "$f.l"; echo "$ip:${hp##*:}"; return 0; }
  done
  rm -f "$f" "$f.l"; return 1
}

addr="${1:-}"
[[ -n "$addr" ]] || addr=$(phone_addr) || { echo "✗ no phone with Wireless debugging on this Wi-Fi"; exit 1; }
echo "→ adb connect $addr"
out=$(adb connect "$addr" 2>&1) || true
if [[ "$out" != *connected* ]] && via_relay "$addr"; then
  out=$(adb connect "$RELAY_ADDR" 2>&1) || true
  [[ "$out" == *connected* ]] && addr="$RELAY_ADDR"; sleep 1
fi
[[ "$(adb -s "$addr" get-state 2>/dev/null)" == device ]] \
  || { echo "✗ could not connect ($out). First time from this Mac? ./install-phone.sh pair <ip:pairport> <code>"; exit 1; }
kind=$(adb -s "$addr" shell getprop ro.build.characteristics | tr -d '\r')
[[ "$kind" != *watch* ]] || { echo "✗ $addr is the watch; use install-wear.sh"; exit 1; }

echo "→ ./gradlew :phone:assembleDebug"
./gradlew :phone:assembleDebug -q 2>&1 | grep -v "SDK processing\|SDK XML" || true
apk=phone/build/outputs/apk/debug/phone-debug.apk
[[ -s "$apk" ]] || { echo "✗ build failed"; exit 1; }
adb -s "$addr" install -r "$apk"
adb -s "$addr" shell am start -n com.mckay.neg1n/com.mckay.neg1n.phone.MainActivity >/dev/null
echo "✓ phone app installed; on the phone: Allow all on the Health Connect sheet"
echo "  check: adb -s $addr logcat -d -s Neg1n | grep cardio"
