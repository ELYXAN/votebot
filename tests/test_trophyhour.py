"""Trophy Hour: Buchen per Kanalpunkte, Warteschlange, Abhaken, besprochene Spiele."""
import gspread
import pytest
from conftest import run

from votebot import trophyhour as th

HEADER = ["Einlöser", "PSN ID", "Folgennummer", "Datum der Folge", "zuletzt besprochenes Game"]


def sample():
    """Ausschnitt wie im echten Blatt: Daten als Seriennummer, offene Buchungen ohne Datum."""
    return [HEADER,
            ["nachteule", "nachteule", 1, 46199, "Harry Potter und der Halbblutprinz"],
            ["Lumi", "lumi_ps", 1, 46208, "Harry Potter und der Halbblutprinz"],
            ["retro_rob", "Robert_0815", 1, 46213, "Prince of Persia 2008"],
            ["kaffeekanne", "kaffeekanne", 1, 46220, "Far Cry 3 / Far Cry 4?"],
            ["Bergziege", "Bergziege", 1, 46229, "Demon's Souls (PS3)"],
            ["retro_robb", "Robert_0815", 2, 46247, "Socom Confrontation"],
            ["Lumi", "lumi_ps", 2],
            ["Streamfan", "Fan_PSN", 4],
            ["Hasenoma", "Hasenoma21", 1, 46336, "Lost Planet 2"],
            ["Moosbart", "moosbart_ps", 1]]


class FakeTHSheet:
    def __init__(self, values, title="Trophy Hour Liste"):
        self.values = [list(r) for r in values]
        self.title = title
        self.row_count = 1000

    def get_all_values(self, value_render_option=None):
        rows = [list(r) for r in self.values]
        while rows and not any(str(c) for c in rows[-1]):
            rows.pop()
        return rows

    def batch_update(self, data, raw=True):
        for d in data:
            r, c = gspread.utils.a1_to_rowcol(d["range"])
            while len(self.values) < r:
                self.values.append([])
            row = self.values[r - 1]
            while len(row) < c:
                row.append("")
            row[c - 1] = d["values"][0][0]

    def add_rows(self, n):
        self.row_count += n

    def format(self, rng, fmt):
        self.formats = getattr(self, "formats", []) + [(rng, fmt)]

    def delete_rows(self, index):
        del self.values[index - 1]


class FakeSS:
    def __init__(self, *sheets):
        self.sheets = list(sheets)

    def worksheets(self):
        return self.sheets


class Holder:
    def __init__(self, ss):
        self.spreadsheet = ss
        self.ready = True


@pytest.fixture
def ws():
    return FakeTHSheet(sample())


@pytest.fixture
def trophy(ws):
    return th.TrophyHour(Holder(FakeSS(FakeTHSheet([["Votes", "Game"]], "Daten"), ws)))


# --- reine Funktionen --------------------------------------------------------------
def test_header_detection():
    h_idx, cols = th.layout(sample())
    assert h_idx == 0
    assert cols == {"user": 0, "psn": 1, "number": 2, "date": 3, "games": 4}


def test_parse_dates_and_games():
    _h, _c, entries = th.parse_entries(sample())
    first = entries[0]
    assert first["row"] == 2 and first["date"] == "2026-06-26"
    far = next(e for e in entries if e["user"] == "kaffeekanne")
    assert far["games"] == ["Far Cry 3", "Far Cry 4"], "Trenner / und Fragezeichen"
    assert th.split_games("Far Cry 3, Dirt 2;Bloodborne") == ["Far Cry 3", "Dirt 2", "Bloodborne"]
    assert th.split_games("Warhammer 40,000, Fate/Stay Night") == ["Warhammer 40,000", "Fate/Stay Night"]
    assert th.parse_date("12.06.2026") == "2026-06-12"
    assert th.parse_date("") is None


def test_queue_in_sheet_order():
    entries = th.parse_entries(sample())[2]
    assert [e["user"] for e in th.queue_of(entries)] == ["Lumi", "Streamfan", "Moosbart"]


def test_next_number_by_name_or_psn():
    entries = th.parse_entries(sample())[2]
    assert th.next_number(entries, "retro_rob", "Robert_0815") == 3, "retro_rob/retro_robb über die PSN-ID erkannt"
    assert th.next_number(entries, "STREAMFAN", "") == 5
    assert th.next_number(entries, "Neuling", "neu_123") == 1


def test_discussed_games_and_duplicates():
    entries = th.parse_entries(sample())[2]
    games = th.discussed_games(entries)
    hp = next(g for g in games if g["name"].startswith("Harry Potter"))
    assert hp["count"] == 2 and hp["episodes"][0]["user"] == "Lumi"
    assert games[0]["name"] == "Lost Planet 2", "zuletzt besprochen zuerst"


def test_check_games_ignores_platform_and_finds_similar():
    entries = th.parse_entries(sample())[2]
    res = {r["name"]: r for r in th.check_games(entries, ["demons souls", "Far Cry 5", "Bloodborne"])}
    assert res["demons souls"]["discussed"]["name"] == "Demon's Souls (PS3)"
    assert not res["Far Cry 5"]["discussed"] and res["Far Cry 5"]["similar"]
    assert not res["Bloodborne"]["discussed"] and not res["Bloodborne"]["similar"]


def test_valid_psn():
    assert th.valid_psn(" @Fan_PSN ") == "Fan_PSN"
    assert th.valid_psn("Xx_Test-Name-1_") == "Xx_Test-Name-1_"
    assert th.valid_psn("meine psn ist abc") is None
    assert th.valid_psn("ab") is None
    assert th.valid_psn("1abc") is None


# --- Blatt lesen/schreiben ------------------------------------------------------------
def test_overview(trophy):
    ov = run(trophy.overview())
    assert ov["available"] and [e["position"] for e in ov["queue"]] == [1, 2, 3]
    assert ov["last_date"] == "2026-11-10" and ov["episode_count"] == 7


def test_book_appends_row(trophy, ws):
    r = run(trophy.book("NeuerUser", "neu_psn"))
    assert r == {"row": 12, "number": 1, "position": 4}
    assert ws.values[11][:3] == ["NeuerUser", "neu_psn", 1]
    r = run(trophy.book("Bergziege", "Bergziege"))
    assert r["number"] == 2 and r["position"] == 5
    assert trophy.version == 2


def test_complete_reopen_remove(trophy, ws):
    run(trophy.complete(8, "Lumi", "lumi_ps", "2026-11-28", ["Far Cry 3", "Dirt 2"]))
    assert ws.values[7][3:5] == ["2026-11-28", "Far Cry 3, Dirt 2"]
    assert ws.formats == [("D8", {"numberFormat": {"type": "DATE", "pattern": "dd.mm.yyyy"}})]
    ov = run(trophy.overview(fresh=True))
    assert [e["user"] for e in ov["queue"]] == ["Streamfan", "Moosbart"]
    with pytest.raises(ValueError, match="schon als abgedreht"):
        run(trophy.complete(8, "Lumi", "lumi_ps", "2026-11-28", []))
    run(trophy.reopen(8, "Lumi", "lumi_ps"))
    assert ws.values[7][3:5] == ["", ""]
    run(trophy.remove(9, "Streamfan", "Fan_PSN"))
    assert [r[0] for r in ws.values].count("Streamfan") == 0


def test_changed_sheet_is_detected(trophy):
    with pytest.raises(ValueError, match="geändert"):
        run(trophy.complete(8, "Jemand", "anders", "2026-11-28", []))
    with pytest.raises(ValueError, match="Datum"):
        run(trophy.complete(8, "Lumi", "lumi_ps", "28.11.", []))


def test_missing_sheet():
    t = th.TrophyHour(Holder(FakeSS(FakeTHSheet([["Votes", "Game"]], "Daten"))))
    assert run(t.overview()) == {"available": False, "sheet": "Trophy Hour Liste"}
    with pytest.raises(LookupError):
        run(t.book("a", "abc"))


# --- Bot und Chat -------------------------------------------------------------------
def _redeem(bot, text, user="NeuerUser"):
    data = {"entry": {"id": "r1", "user_name": user, "user_input": text},
            "kind": "trophy_hour", "reward_id": "th", "reward_title": "Trophy Hour"}
    run(bot._handle_vote(None, data))


@pytest.fixture
def th_bot(bot, trophy):
    bot.trophy = trophy
    bot.cfg["rewards"].append({"reward_id": "th", "title": "Trophy Hour", "kind": "trophy_hour"})
    return bot


def test_redemption_books_and_confirms(th_bot, fake_twitch, ws):
    _redeem(th_bot, "@neu_psn")
    assert fake_twitch["calls"] == ["FULFILLED"]
    assert "deine 1. Folge" in fake_twitch["chat"][-1] and "Platz 4" in fake_twitch["chat"][-1]
    assert ws.values[11][:2] == ["NeuerUser", "neu_psn"]
    assert th_bot.stats["votes_processed"] == 0, "zählt nicht als Vote"


def test_invalid_psn_is_refunded(th_bot, fake_twitch, ws):
    _redeem(th_bot, "meine psn ist abc")
    assert fake_twitch["calls"] == ["CANCELED"]
    assert "Kanalpunkte wurden erstattet" in fake_twitch["chat"][-1]
    assert len(ws.get_all_values()) == 11


def test_th_command(th_bot):
    ev = {"message": {"text": "!th"}, "chatter_user_id": "1", "chatter_user_name": "Streamfan",
          "chatter_user_login": "streamfan", "message_id": "m"}
    r = run(th_bot.commands.handle(ev))
    assert "Platz 2 von 3" in r and "10.11.2026" in r
    ev.update(chatter_user_id="2", chatter_user_name="Fremd", chatter_user_login="fremd")
    assert "3 Buchungen in der Warteschlange" in run(th_bot.commands.handle(ev))
    assert "!th" in run(th_bot.commands.handle({**ev, "message": {"text": "!tally"}, "chatter_user_id": "3"}))


def test_create_sheet_only_when_missing(trophy, ws):
    """Vorhandenes Blatt bleibt unangetastet; fehlt es, legt Tally es mit Kopfzeile an."""
    before = [list(r) for r in ws.values]
    assert run(trophy.create_sheet()) == {"created": False, "sheet": "Trophy Hour Liste"}
    assert ws.values == before

    class NewSS(FakeSS):
        def add_worksheet(self, title, rows, cols):
            new = FakeTHSheet([], title)
            new.update = lambda values, range_name, raw=True: new.values.extend(values)
            new.freeze = lambda rows: None
            self.sheets.append(new)
            return new

    empty = th.TrophyHour(Holder(NewSS(FakeTHSheet([["Votes", "Game"]], "Daten"))))
    assert run(empty.create_sheet()) == {"created": True, "sheet": "Trophy Hour Liste"}
    ov = run(empty.overview(fresh=True))
    assert ov["available"] and ov["queue"] == [], "frisches Blatt wird sofort erkannt"
