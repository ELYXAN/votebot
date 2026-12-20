"""Englische Oberfläche: Wörterbuch tools/i18n/en.tsv und die daraus gebaute i18n-en.js."""
import json
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import build_i18n  # noqa: E402

SLOT = re.compile(r"\{(\d*)\}")


def test_every_translation_keeps_its_placeholders():
    pairs = build_i18n.load()
    assert len(pairs) > 1500
    for de, en in pairs.items():
        de_slots = SLOT.findall(de)
        en_slots = SLOT.findall(en)
        assert all(s == "" for s in de_slots), f"Deutscher Text nutzt nur {{}}: {de!r}"
        if any(en_slots):   # {0} {1} …: jede Stelle genau einmal
            assert sorted(int(s) for s in en_slots) == list(range(len(de_slots))), (de, en)
        else:
            assert len(en_slots) == len(de_slots), f"Platzhalter passen nicht: {de!r} → {en!r}"


def test_generated_file_is_up_to_date():
    with open(build_i18n.OUT, encoding="utf-8") as fh:
        text = fh.read()
    body = text[text.index("window.TALLY_EN = ") + len("window.TALLY_EN = "):].rstrip().rstrip(";")
    assert json.loads(body) == build_i18n.load(), "tools/build_i18n.py ausführen"


def test_pages_load_the_translation_first():
    for page in ("index.html", "setup.html"):
        with open(os.path.join(ROOT, "votebot", "web", "templates", page), encoding="utf-8") as fh:
            html = fh.read()
        head = html[:html.index("</head>")]
        assert head.index("/static/i18n-en.js") < head.index("/static/i18n.js"), page
        assert "/static/common.js" not in head, page   # Übersetzung muss vor allen anderen Skripten stehen
