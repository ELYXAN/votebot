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


NFS = ["Need for Speed™ Heat", "Need for Speed™ The Run", "Need for Speed™", "Demon's Souls", "God of War"]


def test_missing_word_is_not_rescued_by_similar_start():
    """Gleicher Anfang reicht nicht, wenn ein ganzes Wort im Titel fehlt."""
    assert matching.best_match("need for speed porsche", NFS, 70) is None
    assert matching.best_match("need for speed porsche unleashed", NFS, 70) is None
    assert matching.best_match("need for sped heat", NFS, 70)[0] == "Need for Speed™ Heat"


def test_typos_and_extra_words_still_match():
    assert matching.best_match("gofn of wat", NFS, 70)[0] == "God of War"
    assert matching.best_match("Demon's Souls Remake", NFS, 70)[0] == "Demon's Souls"


def test_short_missing_words_and_vintages():
    games = ["Need for Speed™ Heat", "Middle-earth™: Shadow of Mordor™", "NBA 2K25", "Call of Duty®: Black Ops II"]
    assert matching.best_match("need for speed the run", games, 70) is None
    assert matching.best_match("shadow of war", games, 70) is None
    assert matching.best_match("nba 2k24", games, 70) is None
    assert matching.best_match("nba 2k25", games, 70)[0] == "NBA 2K25"
    assert matching.best_match("black ops 2 ps4", games, 70)[0] == "Call of Duty®: Black Ops II"


def test_superscript_numbers_and_german_list_words():
    from votebot import igdb
    assert matching.normalize("Geometry Wars³: Dimensions") == "geometry wars 3 dimensions"
    assert igdb.same_game("Geometry Wars 3: Dimensions", "Geometry Wars³: Dimensions")
    assert igdb.list_key("Killzone 3 – Mehrspieler") == igdb.list_key("Killzone 3 Multiplayer")
