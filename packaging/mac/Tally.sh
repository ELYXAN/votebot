#!/bin/bash
# Startprogramm in Tally.app/Contents/MacOS. Startet Tally im Hintergrund und
# beendet sich gleich wieder: So kennt macOS die App danach nicht mehr als
# „laufend“, und ein zweiter Doppelklick kommt bei Tally an (öffnet das Dashboard).
CONTENTS="$(cd "$(dirname "$0")/.." && pwd)"
RES="$CONTENTS/Resources"
nohup "$RES/python/bin/python3" -I -X utf8 "$RES/app/tally_mac.py" >/dev/null 2>&1 &
exit 0
