import pandas as pd
import pytest

from src.scrape_switzerland_sportswik import build_game_row, merge_with_stored, scrape_league, team_key


def _game(game_id, home, away, *, time="2026-12-19T18:00:00.000Z", home_score="3", away_score="2", status=3, result_type=0, **extra):
    game = {
        "GameID": game_id,
        "GameStatusID": status,
        "HomeTeamClubName": home,
        "AwayTeamClubName": away,
        "HomeTeamScore": home_score,
        "AwayTeamScore": away_score,
        "FinalResultTypeID": result_type,
        "GameTime": time,
        "Spectators": 812,
        "ArenaName": "Halle",
        "Cancelled": False,
        "Postponed": False,
        "HideResult": False,
        "LeaguePlayoffStage": "",
    }
    game.update(extra)
    return game


def _stored(game_id, home, away, event_type, date="2026-11-21", **extra):
    row = {"event_type": event_type, "game_id": game_id, "home_team_name": home, "away_team_name": away, "game_date": date}
    row.update(extra)
    return row


def test_team_key_ignores_accents_case_and_punctuation():
    assert team_key("FBC Känerkinden 03") == team_key("fbc kanerkinden-03")


def test_finished_games_become_result_rows_in_swiss_time():
    row = build_game_row(_game(1, "Zug United", "UHC Uster"))
    assert (row["event_type"], row["home_goals"], row["guest_goals"], row["period"]) == ("result", 3, 2, 3)
    assert (row["game_date"], row["game_start_time"], row["result_string"]) == ("2026-12-19", "19:00", "3:2")
    assert (row["attendance"], row["venue"]) == (812, "Halle")


def test_overtime_and_shootout_set_period_and_swiss_suffix():
    overtime = build_game_row(_game(1, "A", "B", result_type=1))
    shootout = build_game_row(_game(2, "A", "B", home_score="3", away_score="4", result_type=2))
    assert (overtime["period"], overtime["result_string"]) == (4, "3:2 n.V.")
    assert (shootout["period"], shootout["result_string"]) == (5, "3:4 n.P.")


def test_unplayed_and_cancelled_games_are_scheduled_rows():
    scheduled = build_game_row(_game(1, "A", "B", status=1, home_score="0", away_score="0"))
    cancelled = build_game_row(_game(2, "A", "B", Cancelled=True))
    assert (scheduled["event_type"], scheduled["game_status"], scheduled["home_goals"]) == ("scheduled", "Scheduled", None)
    assert cancelled["game_status"] == "Cancelled"


def test_merge_keeps_events_fills_scheduled_twins_and_adds_new_games():
    stored = pd.DataFrame([
        _stored("1097123", "UHC Uster", "SV Wiler-Ersigen", "goal", home_goals=1, guest_goals=0),
        _stored("1097123", "UHC Uster", "SV Wiler-Ersigen", "penalty"),
        _stored("1097133", "Zug United", "WASA St. Gallen", "scheduled", date="2026-12-18", competition_name="Liga", game_status="Scheduled"),
    ])
    games = [
        _game(110001, "UHC Uster", "SV Wiler-Ersigen"),
        _game(110002, "Zug United", "WASA St. Gallen", home_score="5", away_score="5", result_type=2),
        _game(110003, "SV Wiler-Ersigen", "UHC Uster", status=1),
    ]
    merged, report = merge_with_stored(stored, games)
    assert (report["kept"], report["updated"], report["added"], report["unknown_teams"]) == (1, 1, 1, [])
    assert len(merged[merged.game_id == "1097123"]) == 2
    updated = merged[merged.game_id == "1097133"]
    assert updated["event_type"].tolist() == ["result"]
    assert updated.iloc[0]["result_string"] == "5:5 n.P."
    assert updated.iloc[0]["competition_name"] == "Liga"
    assert merged[merged.game_id == 110003]["event_type"].tolist() == ["scheduled"]


def test_second_teams_match_the_club_name_on_the_same_day():
    stored = pd.DataFrame([_stored("1096259", "UC Tramelan II", "UHC Genève", "scheduled", date="2026-05-31")])
    merged, report = merge_with_stored(stored, [_game(1, "UC Tramelan", "UHC Genève", time="2026-05-31T12:00:00.000Z")])
    assert report["updated"] == 1
    assert merged.iloc[0]["home_team_name"] == "UC Tramelan II"


def test_league_stops_on_unknown_team_names_but_cup_does_not(tmp_path):
    stored = pd.DataFrame([_stored("1", "Zug United", "UHC Uster", "goal")])
    games = [_game(9, "Zug Utd", "UHC Uster")]
    with pytest.raises(ValueError, match="Zug Utd"):
        scrape_league(9380, str(tmp_path / "league.csv"), stored=stored, games=games)
    scrape_league(9232, str(tmp_path / "cup.csv"), stored=stored, games=games, cup=True)
    assert (tmp_path / "cup.csv").exists()


def test_league_skips_playoff_games(tmp_path):
    games = [_game(1, "A", "B"), _game(2, "A", "B", LeaguePlayoffStage="Viertelfinal")]
    merged = scrape_league(9380, str(tmp_path / "league.csv"), stored=pd.DataFrame(), games=games)
    assert merged["game_id"].tolist() == [1]


def test_events_at_the_final_whistle_stay_in_regulation():
    stored = pd.DataFrame([
        _stored("1", "Tigers Langnau", "Floorball Köniz Bern", "goal", period=3, sortkey="3-10:50", result_string="4:3 (2:0, 1:2, 1:1)"),
        _stored("1", "Tigers Langnau", "Floorball Köniz Bern", "penalty", period=4, sortkey="4-00:00", result_string="4:3 (2:0, 1:2, 1:1)"),
        _stored("2", "A", "B", "goal", period=4, sortkey="4-00:00", result_string="4:3 (1:1, 1:1, 1:1, 1:0) n.V."),
    ])
    merged, report = merge_with_stored(stored, [])
    assert report["fixed_whistle"] == 1
    whistle = merged[merged.game_id == "1"].iloc[1]
    assert (whistle["period"], whistle["sortkey"]) == (3, "3-20:00")
    assert merged[merged.game_id == "2"].iloc[0]["period"] == 4
