"""Zuordnung einer Chat-Eingabe zu einem Spiel der Liste.

Verglichen wird wortweise statt zeichenweise über den ganzen Titel: Jedes
bedeutungstragende Wort der Eingabe muss sich (mit Tippfehler-Toleranz) im
Spieltitel wiederfinden. So bleiben Kurzformen wie "uncharted", "gta" oder
"god of war" gültig, während Eingaben, die nur Füllwörter wie "of" mit einem
Titel teilen ("last of us" -> "Guardians of the Galaxy"), verworfen werden.
"""
from __future__ import annotations

import re
import unicodedata

from rapidfuzz import fuzz

# Füllwörter zählen weder für noch gegen einen Treffer.
STOPWORDS = frozenset({
    "of", "the", "a", "an", "and", "to", "in", "on", "for",
    "der", "die", "das", "und", "von", "des", "dem", "den",
})
# Ein einzelnes Wort gilt ab dieser Ähnlichkeit als wiedererkannt.
WORD_MIN_RATIO = 70.0
# Unter dieser Ähnlichkeit zu jedem Titelwort gilt ein Eingabewort als „fehlt im Titel“
# (kein Tippfehler mehr): "porsche" passt zu nichts in "Need for Speed Heat".
WORD_MISSING_RATIO = 65.0
# So hoch darf eine Eingabe mit fehlendem Wort höchstens kommen: unter jeder üblichen
# Grenze (Votes 80, PSN-Befehle 70), damit "need for speed porsche" nichts findet.
MISSING_WORD_CAP = 65.0
# Zusätze, die oft dazugeschrieben werden, ohne im Trophäen-/Listennamen zu stehen.
EXTRA_WORDS = frozenset({
    "remake", "remastered", "remaster", "edition", "goty", "collection", "definitive", "complete",
    "deluxe", "directors", "cut", "ultimate", "game", "year", "trilogy", "bundle", "ps3", "ps4", "ps5",
})

_APOSTROPHES = re.compile(r"[´`'’‘]")
_NON_WORD = re.compile(r"[^\w]+", re.UNICODE)
# Deutsche Wörter in Sonys Listennamen: „Killzone 3 – Mehrspieler“ = „Killzone 3 Multiplayer“.
_GERMAN = {"mehrspieler": "multiplayer"}
_SUPERSCRIPT = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789")   # „Geometry Wars³“ = „Geometry Wars 3“


_COMPAT = re.compile("[\u2160-\u217f\uff01-\uff5e]+")


def normalize(text: str) -> str:
    """Kleinbuchstaben, Apostrophe entfernt, Satzzeichen zu Leerzeichen."""
    # „DARK SOULS Ⅱ“, „Danganronpa １・２“: römische Zahlzeichen und Vollbreite wie normale Zeichen
    text = _COMPAT.sub(lambda m: unicodedata.normalize("NFKC", m.group()), text or "")
    text = _APOSTROPHES.sub("", text.lower())
    text = re.sub(r"([^\W\d_])([⁰¹²³⁴⁵⁶⁷⁸⁹])", r"\1 \2", text).translate(_SUPERSCRIPT)
    return " ".join(_GERMAN.get(w, w) for w in _NON_WORD.sub(" ", text).replace("_", " ").split())


_ROMAN = re.compile(r"^(?=[ivx]+$)(x{0,3})(ix|iv|v?i{0,3})$")
_ROMAN_VAL = {"i": 1, "v": 5, "x": 10}


def _roman_to_int(tok: str) -> int | None:
    if not tok or not _ROMAN.match(tok):
        return None
    total, prev = 0, 0
    for ch in reversed(tok):
        v = _ROMAN_VAL[ch]
        total += -v if v < prev else v
        prev = max(prev, v)
    return total or None


def _arabic(text: str) -> str:
    """Römische Zahlen als eigene Wörter in Ziffern: "hades ii" -> "hades 2",
    "final fantasy vii" -> "final fantasy 7". Beide Seiten werden gleich
    behandelt, damit "hades 2" auch "Hades II" findet."""
    return " ".join(str(n) if (n := _roman_to_int(w)) else w for w in text.split())


def _word_score(word: str, title_words: list[str]) -> float:
    """Beste Übereinstimmung eines Eingabeworts mit einem Wort des Titels."""
    if word in title_words:
        return 100.0
    # Zahlen, Wörter mit Ziffern und sehr kurze Wörter müssen exakt stimmen
    # ("2" != "3", "2k24" != "2k25", "us" != "use").
    if len(word) < 4 or any(c.isdigit() for c in word):
        return 0.0
    best = max((fuzz.ratio(word, t) for t in title_words if len(t) >= 3), default=0.0)
    return best if best >= WORD_MIN_RATIO else 0.0


def score(user_input: str, title: str) -> float:
    """Ähnlichkeit 0-100 zwischen Eingabe und Spieltitel."""
    q, t = _arabic(normalize(user_input)), _arabic(normalize(title))
    if not q or not t:
        return 0.0
    # Ganzer Text gegen ganzen Titel: fängt Tippfehler und fehlende Leerzeichen ab.
    full = fuzz.ratio(q, t)

    title_words = t.split()
    # Zusammen-/Getrenntschreibung abfangen: "south park" <-> "Southpark",
    # "reddead" <-> "Red Dead". Dazu Nachbarwörter des Titels auch verbunden
    # anbieten und Nachbarwörter der Eingabe verbinden, wenn das einen Treffer gibt.
    title_words = title_words + [a + b for a, b in zip(title_words, title_words[1:])]
    words = []
    for w in q.split():
        if (words and not w.isdigit() and not words[-1].isdigit()
                and len(words[-1] + w) >= 6
                and _word_score(words[-1] + w, title_words) >= 85.0
                and _word_score(words[-1] + w, title_words) > max(
                    _word_score(words[-1], title_words), _word_score(w, title_words))):
            words[-1] += w
        else:
            words.append(w)
    words = [w for w in words if w not in STOPWORDS]
    # Zu wenig Substanz für einen Wortvergleich (z. B. nur "3" oder "of the").
    if sum(len(w) for w in words) < 3:
        return full
    # Eine genannte Zahl muss im Titel stehen ("god of war 2" ist nicht "God of War 3").
    if any(w.isdigit() and w not in title_words for w in words):
        return min(full, 50.0)

    total = sum(len(w) for w in words)
    matched = sum(len(w) * _word_score(w, title_words) for w in words)
    # Steht ein bedeutungstragendes Wort gar nicht im Titel, darf der Vergleich über den
    # ganzen Text das nicht überstimmen: "need for speed porsche" ist nicht
    # "Need for Speed Heat", nur weil der Anfang gleich ist.
    if len(words) >= 2 and full < 90 and any(_missing(w, title_words) for w in words):
        return min(matched / total, MISSING_WORD_CAP)
    return max(full, matched / total)


def _missing(word: str, title_words: list[str]) -> bool:
    """Wort der Eingabe, das keinem Titelwort auch nur grob ähnelt ("run" fehlt in
    "Need for Speed Heat", "2k24" in "NBA 2K25")."""
    if len(word) < 3 or word.isdigit() or word in EXTRA_WORDS:
        return False
    if any(c.isdigit() for c in word):
        return word not in title_words
    return max((fuzz.ratio(word, t) for t in title_words), default=0.0) < WORD_MISSING_RATIO


def ambiguous(user_input: str, games: list[str], cutoff: float) -> list[str]:
    """Mehrere Spiele passen gleich gut, z. B. "uncharted" bei "Uncharted 2" und
    "Uncharted 4": Rückgabe dieser Spiele (ähnlichste zuerst, höchstens 3), sonst
    ``[]``. Trifft die Eingabe einen Titel genau, ist sie eindeutig."""
    q = _arabic(normalize(user_input))
    if not q:
        return []
    scored = [(score(user_input, g), g) for g in dict.fromkeys(games)]
    scored = [(s, g) for s, g in scored if s >= cutoff]
    if len(scored) < 2:
        return []
    top = max(s for s, _ in scored)
    tied = [g for s, g in scored if round(s, 1) >= round(top, 1)]
    if len(tied) < 2 or any(_arabic(normalize(g)) == q for g in tied):
        return []
    tied.sort(key=lambda g: (-fuzz.ratio(q, _arabic(normalize(g))), g))
    return tied[:3]


def suggestions(user_input: str, games: list[str], limit: int = 2,
                min_score: float = 55.0) -> list[str]:
    """Die ähnlichsten Spiele für eine Eingabe, die keinen Treffer ergab
    (für "Meintest du ...?"). Nur Kandidaten ab ``min_score``.

    Großzügiger als ``score``: Zusätzlich zählt der Wortmengen-Vergleich
    (leicht abgewertet), damit z. B. "god of war 5" noch "God of War 3"
    vorschlägt, obwohl die Zahl einen Treffer ausschließt."""
    q = normalize(user_input)

    def similarity(g: str) -> float:
        return max(score(user_input, g), fuzz.token_set_ratio(q, normalize(g)) * 0.9)

    scored = sorted(((similarity(g), g) for g in games), key=lambda x: -x[0])
    return [g for s, g in scored[:limit] if s >= min_score]


def best_match(user_input: str, games: list[str], cutoff: float) -> tuple[str, float] | None:
    """Bestes Spiel für die Eingabe oder ``None``, wenn nichts den Cutoff erreicht.
    Bei Gleichstand gewinnt der Titel, der der Eingabe insgesamt am ähnlichsten ist."""
    q = normalize(user_input)
    best: tuple[float, float, str] | None = None
    for game in games:
        s = score(user_input, game)
        if s < cutoff:
            continue
        key = (s, fuzz.ratio(q, normalize(game)), game)
        if best is None or key[:2] > best[:2]:
            best = key
    return (best[2], best[0]) if best else None
