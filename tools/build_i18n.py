"""Baut votebot/web/static/i18n-en.js aus tools/i18n/en.tsv.

en.tsv: eine Zeile je Text, deutsch<TAB>englisch. {} steht für einen eingesetzten Wert
(Zahl, Name …), {0} {1} … wenn sich die Reihenfolge im Englischen ändert. \\n = Zeilenumbruch.
Aufruf: python tools/build_i18n.py
"""
import json
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "tools", "i18n", "en.tsv")
OUT = os.path.join(ROOT, "votebot", "web", "static", "i18n-en.js")


def load(path=SRC):
    pairs = {}
    with open(path, encoding="utf-8") as fh:
        for no, line in enumerate(fh, 1):
            line = line.rstrip("\n")
            if not line.strip() or line.startswith("#"):
                continue
            de, sep, en = line.partition("\t")
            if not sep or not en.strip():
                raise SystemExit(f"{path}:{no}: erwartet deutsch<TAB>englisch")
            pairs[de] = en
    return pairs


def main():
    pairs = load()
    body = json.dumps(pairs, ensure_ascii=False, indent=0, sort_keys=True)
    with open(OUT, "w", encoding="utf-8") as fh:
        fh.write("/* Erzeugt von tools/build_i18n.py aus tools/i18n/en.tsv – nicht von Hand ändern. */\n")
        fh.write("window.TALLY_EN = " + body + ";\n")
    print(f"{len(pairs)} Texte → {os.path.relpath(OUT, ROOT)}")


if __name__ == "__main__":
    main()
