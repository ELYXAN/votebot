"""Prüft, zu welchen echten Sony-Trophäenlisten Tally einen Trophäen-Guide findet.

Quelle sind alle Listen aus den Community-Archiven (psn_archive/*.json im Datenordner):
das sind die Spielfassungen genau so, wie die PSN-App sie nennt („GTA IV“, „DIRT5™“ …).
Jede Liste wird wie in der Trophäenliste nachgeschlagen (Namensvarianten, Plattform,
Trophäenzahlen).

Aufruf:
  python tools/guide_coverage.py [Datenordner]               Bericht
  python tools/guide_coverage.py --save stand.json           Ergebnis merken
  python tools/guide_coverage.py --compare stand.json        Unterschiede zu einem gemerkten Stand

Der Bericht zeigt außerdem „Verdacht“: Listen ohne Guide, zu denen es einen Guide mit genau
denselben Trophäenzahlen und einem gemeinsamen Namenswort gibt. Das sind die Kandidaten
für übersehene Schreibweisen; sie gehören von Hand angeschaut.
"""
import argparse
import glob
import json
import os
import sys

from rapidfuzz import fuzz

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from votebot import igdb, psn, psnguides  # noqa: E402

TYPES = ("platinum", "gold", "silver", "bronze")
SUSPECT_MIN = 80      # Namensähnlichkeit (Wortmenge) für „Verdacht“


def load_titles(data_dir: str) -> list[dict]:
    """Alle Listen der Archive, je NP-ID einmal."""
    seen: dict[str, dict] = {}
    for path in sorted(glob.glob(os.path.join(data_dir, "psn_archive", "*.json"))):
        try:
            with open(path, encoding="utf-8") as fh:
                titles = json.load(fh).get("titles") or []
        except (OSError, ValueError):
            continue
        for t in titles:
            if t.get("np_id") and t.get("name"):
                seen.setdefault(t["np_id"], t)
    return list(seen.values())


def lookup(db: psnguides.GuideDB, t: dict) -> str | None:
    names = psnguides.name_variants([t["name"]])
    gg = db.find(names, set(psn.platforms(t.get("platform") or "")) or None,
                 [t["defined"]] if t.get("defined") else None)
    return gg.name if gg and not gg.dlc and gg.base else None


def suspects(db: psnguides.GuideDB, missing: list[dict]) -> list[tuple[dict, str]]:
    """Fehlende Listen, zu denen ein Guide mit genau denselben Trophäenzahlen und ähnlichem
    Namen (Wortmenge) existiert."""
    by_counts: dict[tuple, list[str]] = {}
    for gs in db._base.values():
        for g in gs:
            if len(g.trophies) == 4:
                by_counts.setdefault(tuple(int(x or 0) for x in g.trophies), []).append(g.name)
    out = []
    for t in missing:
        c = tuple(int((t.get("defined") or {}).get(k) or 0) for k in TYPES)
        key = igdb.list_key(t["name"])
        for name in dict.fromkeys(by_counts.get(c, [])):
            if fuzz.token_set_ratio(key, igdb.list_key(name)) >= SUSPECT_MIN:
                out.append((t, name))
                break
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("data_dir", nargs="?", default=ROOT)
    ap.add_argument("--save")
    ap.add_argument("--compare")
    args = ap.parse_args()

    db = psnguides.GuideDB(os.path.join(args.data_dir, "psn_guides.json"))
    if not db.ready:
        print("Keine Guide-Sammlung (psn_guides.json) im Datenordner.")
        return 1
    titles = load_titles(args.data_dir)
    result = {t["np_id"]: lookup(db, t) for t in titles}
    found = sum(1 for v in result.values() if v)
    print(f"{len(titles)} Sony-Listen, {found} mit Guide, {len(titles) - found} ohne")

    if args.save:
        with open(args.save, "w", encoding="utf-8") as fh:
            json.dump(result, fh, ensure_ascii=False, indent=0)
    if args.compare:
        with open(args.compare, encoding="utf-8") as fh:
            old = json.load(fh)
        by_id = {t["np_id"]: t for t in titles}
        for np_id, now in sorted(result.items(), key=lambda x: by_id[x[0]]["name"].lower()):
            before = old.get(np_id)
            if before != now:
                mark = "+" if not before else ("-" if not now else "~")
                print(f"  {mark} {by_id[np_id]['name']} ({by_id[np_id].get('platform')}): {before} -> {now}")

    sus = suspects(db, [t for t in titles if not result[t["np_id"]]])
    print(f"\nVerdacht (gleiche Trophäenzahlen, ähnlicher Name): {len(sus)}")
    for t, name in sorted(sus, key=lambda x: x[0]["name"].lower()):
        print(f"  ? {t['name']} ({t.get('platform')}) – vielleicht „{name}“")
    return 0


if __name__ == "__main__":
    sys.exit(main())
