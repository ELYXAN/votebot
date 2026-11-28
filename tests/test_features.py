"""Spiel gespielt, Vote-Event, Meilensteine, !info."""
import asyncio
import time

import pytest
from conftest import run, vote_data

import votebot.bot as botmod
from votebot.bot import crossed_mark


# --- Spiel gespielt (echte Sheet-Logik) ---------------------------------------
def test_mark_played_and_restore(sheets):
    r = run(sheets.mark_played("Assassin´s Creed 2"))
    assert r == {"game": "Assassin´s Creed 2", "votes": 2053, "rank": 1, "new_leader": "GTA : San Andreas",
                 "sheet": "Gespielt"}
    main = sheets.worksheet._trim()
    assert [x[1] for x in main[1:]] == ["GTA : San Andreas", "Bayonetta", "God of War 3", "Uncharted"]
    assert [x[5] for x in main[1:]] == [1, 2, 3, 4], "Plätze neu durchgezählt"
    played = sheets.spreadsheet.worksheet("Gespielt")._trim()
    assert played[0][:4] == ["Gespielt am", "Platz", "Votes", "Game"]
    assert played[1][1:4] == [1, 2053, "Assassin´s Creed 2"] and played[1][4] == "PS3"
    assert "Assassin´s Creed 2" in sheets.played_names and "Assassin´s Creed 2" not in sheets.games_list
    lst = run(sheets.list_played())
    assert lst[0]["game"] == "Assassin´s Creed 2" and lst[0]["votes"] == 2053
    with pytest.raises(ValueError):
        run(sheets.mark_played("Gibt es nicht"))

    back = run(sheets.restore_played("Assassin´s Creed 2"))
    assert back["rank"] == 1 and back["votes"] == 2053
    row = next(x for x in sheets.worksheet._trim() if x[1] == "Assassin´s Creed 2")
    assert row[0] == 2053 and row[2] == "PS3", "Zusatzspalten kommen zurück"
    assert len(sheets.spreadsheet.worksheet("Gespielt")._trim()) == 1, "nur noch Kopfzeile"


def test_hall_of_fame_layout(sheets):
    """Blatt wie beim Streamer: Titelzeile, Kopfzeile in Zeile 2 mit Emojis,
    bisher nur Namen eingetragen, weitere Spalten zum selbst Pflegen."""
    from conftest import FakeWorksheet
    hof = FakeWorksheet([["📣 Nutze deine Kanalpunkte …"],
                         ["🏆 Nummer", "🎨 Cover", "🎮 Spiel", "💻 Plattform", "📊 Votes", "⏱️ Start am",
                          "⏱️ Platin am", "⏱️ 100% am", "⏱️ Dauer", "💀Difficulty", "🔁 Video Playlist"],
                         ["", "", "Returnal"], ["", "", "Bloodborne"]], title="Hall of Fame")
    sheets.spreadsheet.sheets.append(hof)
    # Hauptblatt wie "Daten" beim Streamer
    sheets.worksheet.grid = [["Votes", "Game", "Plattform", "Dauer", "Folgeprojekte", "Cover", "Schwierigkeitsgrad", "Guide"],
                             [4090, "Lego City Undercover", "PS4", "40h*", "Lego Batman", "https://img/lego.jpg", 2, "https://g/1"],
                             [3977, "Prince of Persia", "PS3", "25h", "", "https://img/pop.jpg", 4, "https://g/2"]]
    r = run(sheets.mark_played("Lego City Undercover"))
    assert r["sheet"] == "Hall of Fame" and r["rank"] == 1 and r["new_leader"] == "Prince of Persia"
    row = hof._trim()[4]
    assert row[0] == 3 and row[1] == '=IMAGE("https://img/lego.jpg")' and row[2] == "Lego City Undercover"
    assert row[3] == "PS4" and row[4] == 4090 and row[5] and row[6] == "" and row[8] == "40h*" and row[9] == 2
    assert len(hof._trim()) == 5, "nach dem letzten Eintrag, Titel/Kopf unverändert"
    assert [x["game"] for x in run(sheets.list_played())] == ["Lego City Undercover", "Bloodborne", "Returnal"]
    back = run(sheets.restore_played("Lego City Undercover"))
    assert back == {"game": "Lego City Undercover", "votes": 4090, "rank": 1}
    lego = next(x for x in sheets.worksheet._trim() if x[1] == "Lego City Undercover")
    assert lego == [4090, "Lego City Undercover", "PS4", "40h*", "Lego Batman", "https://img/lego.jpg", 2, "https://g/1"], \
        "alle Spalten zurück, auch Folgeprojekte und Guide (fehlen in der Hall of Fame)"
    assert len(hof._trim()) == 4, "Eintrag wieder entfernt"


def test_vote_for_played_game_gets_own_message(bot, fake_twitch):
    bot.sheets.played_list = ["Bloodborne"]
    bot.sheets.played_names = ["Bloodborne"]
    run(bot._handle_vote(None, vote_data("bloodborne")))
    assert fake_twitch["calls"] == ["CANCELED"]
    assert "wurde schon gespielt" in fake_twitch["chat"][0] and "erstattet" in fake_twitch["chat"][0]


def test_mark_played_announces(bot, fake_twitch, monkeypatch):
    async def mark(game):
        return {"game": game, "votes": 2053, "rank": 1, "new_leader": "GTA : San Andreas"}
    monkeypatch.setattr(bot.sheets, "mark_played", mark, raising=False)
    run(bot.mark_played("Assassin´s Creed 2"))
    assert "wurde gespielt" in fake_twitch["chat"][0] and "Neuer Spitzenreiter: GTA" in fake_twitch["chat"][0]


# --- Vote-Event ------------------------------------------------------------------
def test_event_multiplies_votes_and_ends(bot, fake_twitch):
    async def go():
        await bot.start_event(2, 30)
        assert "zählt jeder Vote doppelt" in fake_twitch["chat"][-1]
        reward = bot.cfg["rewards"][0]
        bot._enqueue_redemption(reward, {"id": "e1", "user_name": "A", "user_input": "god of war"})
        data = bot.queue.get_nowait()
        assert data["weight"] == 20 and data["boost"] == 2
        await bot._handle_vote(None, data)
        assert "(+20 🔥×2)" in fake_twitch["chat"][-1]
        assert bot.status()["event"]["multiplier"] == 2
        bot.event["ends_at"] = time.time() - 1  # abgelaufen
        assert bot.event_multiplier() == 1
        bot._enqueue_redemption(reward, {"id": "e2", "user_name": "A", "user_input": "god of war"})
        assert bot.queue.get_nowait()["weight"] == 10
        await bot.stop_event()
        assert "vorbei" in fake_twitch["chat"][-1] and bot.event is None
    run(go())


def test_event_timer_ends_itself(bot, fake_twitch):
    async def go():
        await bot.start_event(3, 5, announce=False)
        bot.event["ends_at"] = time.time() + 0.05
        bot._event_task.cancel()
        bot._event_task = asyncio.create_task(bot._event_timer())
        await asyncio.sleep(0.2)
        assert bot.event is None and "vorbei" in fake_twitch["chat"][-1]
    run(go())


def test_event_validation(bot):
    for m, mins in [(5, 30), (2, 1), (2, 999)]:
        with pytest.raises(ValueError):
            run(bot.start_event(m, mins, announce=False))


def test_manual_votes_not_boosted(bot):
    async def go():
        await bot.start_event(2, 30, announce=False)
        bot.enqueue_manual("god of war", 1)
        assert bot.queue.get_nowait()["weight"] == 1
    run(go())


# --- Meilensteine ----------------------------------------------------------------
def test_crossed_marks():
    assert crossed_mark(90, 105) == 100 and crossed_mark(499, 500) == 500
    assert crossed_mark(1290, 1510) == 1500 and crossed_mark(2490, 2510) == 2500
    assert crossed_mark(2040, 2060) is None and crossed_mark(1281, 1291) is None


def test_milestones_are_rate_limited(bot):
    t = 1_000_000.0
    leader = {"rank": 1, "old_rank": 2, "new_votes": 2100, "added": 60}
    mark = {"rank": 3, "old_rank": 3, "new_votes": 1505, "added": 10}
    assert "Neuer Spitzenreiter" in bot._milestone_message("GTA : San Andreas", leader, now=t)
    assert bot._milestone_message("Bayonetta", mark, now=t + 60) is None, "10 Minuten Pause zwischen Meldungen"
    assert bot._milestone_message("A", leader, now=t + 650) is None, "Spitzenreiter-Wechsel erst nach 15 Minuten"
    assert "Marke von 1.500" in bot._milestone_message("Bayonetta", mark, now=t + 700)
    assert bot._milestone_message("A", leader, now=t + 800) is None, "Pause nach der Marken-Meldung"
    assert "Neuer Spitzenreiter" in bot._milestone_message("A", leader, now=t + 1400)
    bot.cfg["milestones"] = False
    assert bot._milestone_message("X", leader, now=t + 99999) is None


def test_milestone_sent_after_vote(bot, fake_twitch):
    bot.sheets.v["Uncharted"] = 95
    run(bot._handle_vote(None, vote_data("uncharted", weight=10)))
    assert any("Marke von 100" in m for m in fake_twitch["chat"])


# --- !info -----------------------------------------------------------------------
def test_info_command(sheets, bot):
    run(sheets.update_games_cache())
    assert sheets.details["Bayonetta"] == {"System": "PS4", "Besonderheiten": "Doppelplatin möglich", "Gameplay": "x"}
    assert sheets.details["Assassin´s Creed 2"] == {"System": "PS3"}, "Platzhalter '-' und Platz-Spalte fehlen"
    bot.sheets.details = sheets.details
    ev = {"message": {"text": "!info bayonetta"}, "chatter_user_id": "1", "chatter_user_name": "V", "message_id": "m"}
    r = run(bot.commands.handle(ev))
    assert r == "ℹ️ Bayonetta · System: PS4 · Besonderheiten: Doppelplatin möglich · Gameplay: x · Platz #3 mit 1.308 Votes"
    bot.sheets.played_names = ["Bloodborne"]
    ev["message"]["text"], ev["chatter_user_id"] = "!info bloodborne", "2"
    assert "schon gespielt" in run(bot.commands.handle(ev))
