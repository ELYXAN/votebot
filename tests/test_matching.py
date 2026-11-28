"""Spielnamen-Zuordnung und Vorschläge."""
from votebot import matching

GAMES = ["God of War 3", "GTA : San Andreas", "Marvel´s Guardians of the Galaxy", "Red Dead Redemption 2", "South Park"]


def best(text):
    r = matching.best_match(text, GAMES, 80)
    return r[0] if r else None


def test_typos_and_short_forms():
    assert best("god of war") == "God of War 3"
    assert best("gto of war") == "God of War 3"
    assert best("reddead") == "Red Dead Redemption 2"
    assert best("southpark") == "South Park"


def test_filler_words_do_not_match():
    assert best("last of us") is None, "nur 'of' gemeinsam darf kein Treffer sein"


def test_numbers_must_match():
    assert best("god of war 5") is None


def test_suggestions_are_generous():
    assert matching.suggestions("god of war 5", GAMES) == ["God of War 3"]
    assert matching.suggestions("xyzzy", GAMES) == []
