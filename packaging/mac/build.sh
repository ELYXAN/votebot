#!/usr/bin/env bash
# Baut die Mac-Version von Tally unter Linux: dist/Tally-<Version>-mac-<arm64|intel>.zip
#
# Inhalt der ZIP: Tally.app (eigenständiges Python von python-build-standalone +
# alle Abhängigkeiten als macOS-Wheels + der Programmcode) und eine Anleitung.
# Auf dem Mac muss nichts weiter installiert sein. Es werden KEINE Zugangsdaten
# (config.json, service_account.json, app_credentials.json) eingepackt.
#
# Die App ist nicht von Apple signiert (dafür bräuchte es ein Apple-Entwicklerkonto):
# Beim ersten Öffnen fragt macOS nach, siehe ANLEITUNG.txt.
#
# Aufruf: ./packaging/mac/build.sh [arm64|intel ...]   (ohne Angabe: beide)
# Voraussetzungen: python3 mit pip und Pillow, curl, tar, zip.
set -euo pipefail

PBS_TAG="20261215"
PY_VERSION="3.13.18"
# SHA-256 aus SHA256SUMS des Releases (github.com/astral-sh/python-build-standalone).
# Bei einem Versionswechsel neu eintragen.
SHA_arm64="d48c41b0e03bb060c3a87e18b00e4b1947671fb0286fa6c9066e1637f40c82c8"
SHA_intel="f42a1c210e73a27dcbecb5bafc0ef6733b5d9f2606c73fc714ecef3e3428cfc0"
# Älteste unterstützte macOS-Version (Wheels werden für diese oder ältere gewählt)
MACOS_MIN="12.0"

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
BUILD="$ROOT/build/mac"
CACHE="$BUILD/cache"
DIST="$ROOT/dist"
VERSION="$(sed -n 's/^__version__ = "\(.*\)"/\1/p' "$ROOT/votebot/__init__.py")"
PY="${PY:-python3}"
[ -x "$ROOT/.venv/bin/python" ] && PY="$ROOT/.venv/bin/python"
PIP="$PY -m pip"
ARCHES=("$@")
[ ${#ARCHES[@]} -eq 0 ] && ARCHES=(arm64 intel)
mkdir -p "$CACHE" "$DIST"

# Symbol: tally.ico (Windows) -> tally.icns
ICNS="$CACHE/tally.icns"
$PY - "$ROOT/packaging/windows/tally.ico" "$ICNS" <<'EOF'
import sys
from PIL import Image
src = Image.open(sys.argv[1])
sizes = sorted(src.info.get("sizes") or [src.size], key=lambda s: s[0])
src.size = sizes[-1]
img = src.convert("RGBA").resize((1024, 1024), Image.LANCZOS)
img.save(sys.argv[2], format="ICNS")
EOF

build_arch() {
  local arch="$1" pbs_arch plat sha req
  case "$arch" in
    arm64) pbs_arch="aarch64"; plat="arm64"; sha="$SHA_arm64" ;;
    intel) pbs_arch="x86_64"; plat="x86_64"; sha="$SHA_intel" ;;
    *) echo "Unbekannte Architektur: $arch (arm64 oder intel)" >&2; exit 1 ;;
  esac
  echo "== Tally $VERSION: Mac-Version ($arch) bauen =="
  local stage="$BUILD/stage-$arch"
  local app="$stage/Tally.app"
  local res="$app/Contents/Resources"
  rm -rf "$stage"
  mkdir -p "$app/Contents/MacOS" "$res/app"

  # 1) Eigenständiges Python für macOS
  local tgz="$CACHE/cpython-$PY_VERSION+$PBS_TAG-$pbs_arch-apple-darwin-install_only_stripped.tar.gz"
  if [ ! -f "$tgz" ]; then
    echo "-- Lade Python $PY_VERSION ($pbs_arch)"
    curl -fsSL --retry 3 -o "$tgz.part" \
      "https://github.com/astral-sh/python-build-standalone/releases/download/$PBS_TAG/$(basename "$tgz" | sed 's/+/%2B/')"
    mv "$tgz.part" "$tgz"
  fi
  echo "$sha  $tgz" | sha256sum -c - >/dev/null || { echo "FEHLER: Prüfsumme des Python-Archivs stimmt nicht." >&2; exit 1; }
  tar -xzf "$tgz" -C "$res"            # legt Resources/python an
  local site="$res/python/lib/python${PY_VERSION%.*}/site-packages"
  # Nicht gebraucht: Tests, Tk-Oberfläche, IDLE
  rm -rf "$res/python/lib/python${PY_VERSION%.*}/test" "$res/python/lib/python${PY_VERSION%.*}/idlelib" \
         "$res/python/lib/python${PY_VERSION%.*}/tkinter" "$res/python/lib/python${PY_VERSION%.*}/turtledemo"

  # 2) Abhängigkeiten als macOS-Wheels. Grundlage sind die gepinnten Windows-Versionen,
  #    ohne pystray (Infobereich gibt es auf dem Mac nicht). cryptography baut für Intel-Macs
  #    ab Version 49 keine Wheels mehr: dort die letzte Version mit Intel-Wheel.
  req="$BUILD/requirements-mac-$arch.txt"
  grep -v '^pystray' "$ROOT/packaging/windows/requirements-win.txt" > "$req"
  [ "$arch" = intel ] && sed -i 's/^cryptography==.*/cryptography==48.0.1/' "$req"
  echo "-- Installiere Abhängigkeiten (macosx_${MACOS_MIN/./_}_$plat)"
  $PIP install --quiet --disable-pip-version-check --no-deps --target "$site" \
    --platform "macosx_${MACOS_MIN/./_}_$plat" --python-version "${PY_VERSION%.*}" --implementation cp \
    --abi "cp$(echo "$PY_VERSION" | cut -d. -f1-2 | tr -d .)" --only-binary=:all: -r "$req"
  local pure="$CACHE/pure-wheels"
  rm -rf "$pure"; mkdir -p "$pure"
  $PIP wheel --quiet --disable-pip-version-check --no-deps --no-binary=:all: \
    -w "$pure" -r "$ROOT/packaging/windows/requirements-win-pure.txt"
  $PIP install --quiet --disable-pip-version-check --no-deps --target "$site" "$pure"/*.whl
  rm -rf "$site/bin"
  find "$res/python" -name '__pycache__' -type d -prune -exec rm -rf {} +

  # Nur Mac-Binärdateien der richtigen Architektur
  if find "$res" \( -name '*.so' -o -name '*.dylib' -o -name '*.pyd' -o -name '*.dll' \) -print0 \
      | xargs -0 -r file | grep -v "Mach-O" | grep -q .; then
    echo "FEHLER: Fremde Binärdateien (nicht Mach-O) im Paket:" >&2
    find "$res" \( -name '*.so' -o -name '*.pyd' -o -name '*.dll' \) -print0 | xargs -0 -r file | grep -v "Mach-O" >&2
    exit 1
  fi
  local want="$plat"
  if find "$res" -name '*.so' -print0 | xargs -0 -r file | grep "Mach-O" | grep -v "$want" | grep -v universal | grep -q .; then
    echo "FEHLER: Binärdateien für die falsche Architektur im Paket." >&2; exit 1
  fi

  # 3) Programmcode (ohne Zugangsdaten und Laufzeitdaten)
  cp "$ROOT/run.py" "$HERE/tally_mac.py" "$ROOT/README.md" "$res/app/"
  cp -r "$ROOT/votebot" "$res/app/votebot"
  find "$res/app" -name '__pycache__' -type d -prune -exec rm -rf {} +
  find "$res/app" \( -name '*.json' -o -name '*.csv' \) -print -delete | sed 's/^/   entfernt: /'

  # 4) App-Hülle
  install -m 755 "$HERE/Tally.sh" "$app/Contents/MacOS/Tally"
  cp "$ICNS" "$res/tally.icns"
  sed -e "s/@VERSION@/$VERSION/g" -e "s/@MACOS_MIN@/$MACOS_MIN/g" "$HERE/Info.plist" > "$app/Contents/Info.plist"
  printf 'APPL????' > "$app/Contents/PkgInfo"
  cp "$HERE/ANLEITUNG.txt" "$stage/ANLEITUNG.txt"

  # 5) ZIP (-y: Verknüpfungen im Python-Ordner bleiben Verknüpfungen; Rechte bleiben erhalten)
  local out="$DIST/Tally-$VERSION-mac-$arch.zip"
  rm -f "$out"
  ( cd "$stage" && zip -qry -X "$out" Tally.app ANLEITUNG.txt )
  echo "== Fertig: $out ($(du -h "$out" | cut -f1)) =="
}

for a in "${ARCHES[@]}"; do build_arch "$a"; done
