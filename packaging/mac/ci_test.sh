#!/usr/bin/env bash
# Prüft eine gebaute Mac-Version auf einem echten Mac (GitHub Actions):
# entpacken, Gatekeeper-Einschätzung zeigen, über die App starten, Dashboard,
# „Ohne Twitch weiter“ und Trophäenliste abfragen, über das Dashboard beenden.
#
# Aufruf: packaging/mac/ci_test.sh dist/Tally-<Version>-mac-<arch>.zip
set -uo pipefail

ZIP="$1"
WORK="$(mktemp -d)"
URL="http://localhost:17563"
DATA="$HOME/Library/Application Support/Tally"
fail() { echo "FEHLER: $*" >&2; echo "--- tally.log ---"; cat "$DATA/tally.log" 2>/dev/null; exit 1; }

echo "== Entpacken: $ZIP"
ditto -x -k "$ZIP" "$WORK" || fail "ZIP lässt sich nicht entpacken"
APP="$WORK/Tally.app"
[ -x "$APP/Contents/MacOS/Tally" ] || fail "Startprogramm fehlt oder ist nicht ausführbar"
file "$APP/Contents/Resources/python/bin/python3.13"
echo "Mac: $(sw_vers -productVersion) $(uname -m)"
plutil -lint "$APP/Contents/Info.plist" || fail "Info.plist ungültig"

echo "== Gatekeeper (nur zur Info: unsigniert wird abgelehnt, Nutzer bestätigt per Hand)"
xattr -w com.apple.quarantine "0081;$(printf %x "$(date +%s)");Safari;" "$APP"
spctl --assess --type execute -vv "$APP" 2>&1 || true
xattr -dr com.apple.quarantine "$APP"

echo "== Python-Pakete laden"
"$APP/Contents/Resources/python/bin/python3" -I -c "
import ssl, aiohttp, fastapi, uvicorn, rapidfuzz, PIL, cryptography, pydantic_core, google.auth, certifi
print('Pakete ok, OpenSSL', ssl.OPENSSL_VERSION)" || fail "Pakete lassen sich nicht laden"

echo "== Start über die App (wie ein Doppelklick)"
rm -rf "$DATA"
open --env VOTEBOT_NO_BROWSER=1 "$APP" || fail "open schlägt fehl"
for _ in $(seq 1 60); do curl -fs "$URL/api/state" >/dev/null && break; sleep 1; done
curl -fs "$URL/api/state" >/dev/null || fail "Dashboard antwortet nicht"
[ -f "$DATA/tally.log" ] || fail "kein Log in $DATA"
curl -fs "$URL/api/state" | python3 -c "
import json, sys
d = json.load(sys.stdin)
assert d['background'] and d['mac'], d
assert not d['status']['complete']
print('Zustand ok: Hintergrund, Mac, Einrichtung offen')" || fail "falscher Zustand"

echo "== HTTPS mit den mitgelieferten Zertifikaten"
"$APP/Contents/Resources/python/bin/python3" -I -c "
import os, sys, certifi, urllib.request
os.environ['SSL_CERT_FILE'] = certifi.where()
urllib.request.urlopen('https://api.github.com', timeout=20).read(1)
print('HTTPS ok')" || fail "HTTPS geht nicht"

echo "== Ohne Twitch weiter"
curl -fs -X POST -H 'Content-Type: application/json' -d '{"skip":true}' "$URL/api/setup/skip-twitch" \
  | grep -q '"complete":true' || fail "Twitch überspringen geht nicht"
code="$(curl -s -o /dev/null -w '%{http_code}' "$URL/")"
[ "$code" = 200 ] || fail "Dashboard nach dem Überspringen: HTTP $code"
curl -fs "$URL/static/trophylist.js" >/dev/null || fail "trophylist.js fehlt"
out="$(curl -s "$URL/api/trophylist/titles")"
echo "$out" | grep -q 'PSN' || fail "Trophäenliste ohne PSN-Anmeldung: unerwartete Antwort: $out"
curl -s -X POST "$URL/api/bot/start" | grep -q 'Twitch ist nicht verbunden' || fail "Bot-Start ohne Twitch nicht blockiert"
echo "Trophäenliste verlangt PSN-Anmeldung, Bot-Start blockiert: ok"

echo "== Zweiter Doppelklick, während Tally läuft"
open --env VOTEBOT_NO_BROWSER=1 "$APP"; sleep 5
[ "$(pgrep -f 'Resources/app/tally_mac.py' | wc -l | tr -d ' ')" = 1 ] || fail "zweiter Start hat einen zweiten Tally-Prozess erzeugt"
grep -q "läuft bereits" "$DATA/tally.log" || fail "zweiter Start nicht erkannt"

echo "== Beenden über das Dashboard"
curl -fs -X POST "$URL/api/app/quit" >/dev/null || fail "Beenden-Aufruf schlägt fehl"
for _ in $(seq 1 20); do pgrep -f 'Resources/app/tally_mac.py' >/dev/null || break; sleep 1; done
pgrep -f 'Resources/app/tally_mac.py' >/dev/null && fail "Tally läuft nach dem Beenden noch"
echo "--- tally.log ---"; cat "$DATA/tally.log"
echo "== Alles ok"
