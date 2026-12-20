from datetime import date

from plugins.kickoff_time import tournament_kickoff_parts
from src import scrape_wfc
from src.scrape_wfc import _build_game_row, _game_scores, _matches_stage, _parse_game_time, fetch_league_organizer_games


def test_parse_game_time_reads_iso_and_dotnet_as_utc():
    assert _parse_game_time("2026-12-05T09:00:00.000Z") == ("2026-12-05", "09:00")
    assert _parse_game_time("/Date(1733907000000)/") == ("2024-12-11", "08:50")
    assert _parse_game_time("") == (None, None)


def test_ballot_pseudo_game_is_skipped():
    assert not _matches_stage({"LeagueName": "Group Ballot"}, "regular-season")
    assert not _matches_stage({"LeagueName": "WFC 2027 Ballot"}, None)
    assert _matches_stage({"LeagueName": "Group C"}, "regular-season")


def test_schedule_and_results_are_merged_played_copy_wins(monkeypatch):
    calls = []

    def fake_fetch(league_organizer_id, *, phase=None, auth=None, endpoint="getpreviousleagueorganizergames"):
        calls.append(endpoint)
        if endpoint == "getpreviousleagueorganizergames":
            return [{"GameID": 1, "HomeTeamScore": "5"}]
        return [{"GameID": 1, "HomeTeamScore": "0"}, {"GameID": 2, "HomeTeamScore": "0"}]

    monkeypatch.setattr(scrape_wfc, "fetch_previous_league_organizer_games", fake_fetch)
    games = fetch_league_organizer_games(217, auth=scrape_wfc.WfcAuth("a", "r"))
    assert calls == ["getpreviousleagueorganizergames", "getcomingleagueorganizergames"]
    assert {g["GameID"]: g["HomeTeamScore"] for g in games} == {1: "5", 2: "0"}


def test_wfc_2026_kickoff_in_tampere_time():
    parts = tournament_kickoff_parts(date(2026, 12, 5), "09:00", "wfc-2026-regular-season")
    assert parts is not None
    assert "11:00" in str(parts)


def test_scheduled_game_with_zero_score_is_not_a_result():
    scheduled = {"GameID": 8673, "GameStatusID": 1, "HomeTeamScore": "0", "AwayTeamScore": "0",
                 "HomeTeamDisplayName": "Finland Men", "AwayTeamDisplayName": "Switzerland Men",
                 "GameTime": "2026-12-05T15:00:00.000Z", "LeagueName": "Group A"}
    assert _game_scores(scheduled) == (None, None)
    row = _build_game_row(scheduled)
    assert row["game_status"] == "Scheduled"
    assert _game_scores({**scheduled, "GameStatusID": 3, "HomeTeamScore": "4", "AwayTeamScore": "2"}) == (4, 2)
    # 2024 feed: no status field, only played games
    assert _game_scores({"HomeTeamScore": "5", "AwayTeamScore": "1"}) == (5, 1)


def test_wfc_2026_playoff_league_is_elimination_stage():
    game = {"LeagueName": "Playoff A", "LeagueDisplayName": "Playoff A · Semi-final 1"}
    assert _matches_stage(game, "playoffs")
    assert not _matches_stage(game, "regular-season")
    meta = scrape_wfc._stage_metadata(game)
    assert meta["tournament_stage_type"] == "elimination"
    assert meta["tournament_round"] == "Semi-final 1"
    assert meta["tournament_round_order"] == 30
    assert scrape_wfc._stage_metadata({"LeagueName": "Playoff A", "LeagueDisplayName": "Playoff A · 3rd place"})["tournament_round_order"] == 41
    assert _matches_stage({"LeagueName": "Play-Offs"}, "playoffs")
