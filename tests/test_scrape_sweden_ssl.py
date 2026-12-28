import json

import pandas as pd
import pytest

from src.scrape_sweden_ssl import (
    build_game_row,
    fetch_player_totals,
    fetch_series_games,
    merge_with_stored,
    player_total_rows,
    scrape_series,
)


def _team(full, long, score=None):
    return {"names": {"full": full, "long": long, "short": long.split()[0]}, "score": score}


def _game(ext_id, home=("IBK Lund Elit", "IBK Lund"), away=("Mullsjö Allmänna Innebandysällskap ", "Mullsjö AIS"),
          *, state="post-game", home_score=4, away_score=9, overtime=False, shootout=False, uuid=None):
    return {
        "uuid": uuid or f"u{ext_id}",
        "extId": str(ext_id),
        "startDateTime": "2026-12-19 13:00:00",
        "state": state,
        "overtime": overtime,
        "shootout": shootout,
        "homeTeamInfo": _team(*home, home_score),
        "awayTeamInfo": _team(*away, away_score),
        "venueInfo": {"name": "Lunds Idrottshall "},
    }


def _stored(game_id, event_type, home="IBK Lund Elit", away="Mullsjö AIS", **extra):
    row = {"event_type": event_type, "game_id": game_id, "home_team_name": home, "away_team_name": away, "game_date": "2026-12-19"}
    row.update(extra)
    return row


def test_finished_game_becomes_a_result_row_under_its_federation_id():
    row = build_game_row(_game(1693476))
    assert (row["event_type"], row["game_id"], row["home_goals"], row["guest_goals"], row["period"]) == ("result", 1693476, 4, 9, 3)
    assert (row["game_date"], row["game_start_time"], row["result_string"], row["venue"]) == ("2026-12-19", "13:00", "4-9", "Lunds Idrottshall")


def test_overtime_and_shootout_set_the_deciding_period():
    overtime = build_game_row(_game(1, overtime=True, home_score=5, away_score=4))
    shootout = build_game_row(_game(2, overtime=True, shootout=True, home_score=5, away_score=4))
    assert (overtime["period"], overtime["result_string"]) == (4, "5-4 (overtime)")
    assert (shootout["period"], shootout["result_string"]) == (5, "5-4 (penalty shootout)")


def test_upcoming_game_is_a_scheduled_row():
    row = build_game_row(_game(3, state="pre-game", home_score=None, away_score=None))
    assert (row["event_type"], row["game_status"], row["home_goals"]) == ("scheduled", "Scheduled", None)


def test_merge_keeps_events_fills_scheduled_games_and_keeps_stored_names():
    stored = pd.DataFrame([
        _stored("1693404", "goal", home_goals=0, guest_goals=1),
        _stored("1693404", "penalty"),
        _stored("1693476", "scheduled", competition_name="SSL"),
    ])
    games = [_game(1693404), _game(1693476), _game(1693500, state="pre-game", home_score=None, away_score=None)]
    merged, report = merge_with_stored(stored, games)
    assert (report["kept"], report["updated"], report["added"], report["unknown_teams"]) == (1, 1, 1, [])
    assert len(merged[merged.game_id.astype(str) == "1693404"]) == 2
    updated = merged[merged.game_id.astype(str) == "1693476"].iloc[0]
    assert (updated["event_type"], updated["home_team_name"], updated["away_team_name"]) == ("result", "IBK Lund Elit", "Mullsjö AIS")
    assert updated["competition_name"] == "SSL"
    added = merged[merged.game_id.astype(str) == "1693500"].iloc[0]
    assert (added["home_team_name"], added["away_team_name"]) == ("IBK Lund Elit", "Mullsjö AIS")


def test_league_stops_on_unknown_teams_but_cup_does_not(tmp_path):
    stored = pd.DataFrame([_stored("1", "goal")])
    games = [_game(9, home=("IK Sirius IBK", "IK Sirius"))]
    kwargs = {"season_uuid": "s", "series_uuid": "x", "game_type_uuid": "g", "stored": stored, "games": games}
    with pytest.raises(ValueError, match="IK Sirius"):
        scrape_series(str(tmp_path / "league.csv"), **kwargs)
    scrape_series(str(tmp_path / "cup.csv"), cup=True, **kwargs)
    assert (tmp_path / "cup.csv").exists()


class _Response:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload


class _Session:
    def __init__(self):
        self.headers = {}
        self.calls = []

    def get(self, url, params=None, timeout=None):
        self.calls.append(url)
        if url.endswith("game-schedule"):
            return _Response({"gameInfo": [{"uuid": "a1"}, {"uuid": "b2"}]})
        return _Response({"gameInfo": {"extId": "1693" + url[-1]}})


def test_fetch_asks_each_game_once_for_its_federation_id(tmp_path):
    cache = tmp_path / "ext_ids.json"
    cache.write_text(json.dumps({"a1": "1693400"}))
    session = _Session()
    games = fetch_series_games(season_uuid="s", series_uuid="x", game_type_uuid="g", session=session, cache_path=cache, pause_seconds=0)
    assert [game["extId"] for game in games] == ["1693400", "16932"]
    assert [url.rsplit("/", 1)[-1] for url in session.calls] == ["game-schedule", "b2"]
    assert json.loads(cache.read_text()) == {"a1": "1693400", "b2": "16932"}


def test_games_before_the_season_start_are_dropped(tmp_path):
    old = _game(297765)
    old["startDateTime"] = "2017-03-18 15:00:00"
    merged = scrape_series(
        str(tmp_path / "cup.csv"), season_uuid="s", series_uuid="x", game_type_uuid="g",
        stored=pd.DataFrame(), games=[old, _game(1)], cup=True, season_start="2026-07-01",
    )
    assert merged["game_id"].tolist() == [1]


def _total(name, team="IBK Lund", gp=12, goals=0, assists=0, pim=0):
    return {"GP": gp, "G": goals, "A": assists, "PIM": pim,
            "info": {"fullName": name, "team": {"name": team}}}


def _series():
    game = _game(1693476, home_score=4, away_score=9)
    game["ssgtUuid"] = "ssgt1"
    return [game]


STORED_TEAMS = ["IBK Lund Elit", "Mullsjö AIS"]


def test_player_totals_use_the_stored_team_and_player_names():
    rows = player_total_rows(
        [_total("Mathias Mortenssen", goals=4, assists=1, pim=4),
         _total("Mathias Mortenssen", team="Mullsjö AIS", goals=9)],
        _series(), STORED_TEAMS,
    )
    assert [(row["player"], row["team"]) for row in rows] == [
        ("Mathias Mortensen", "IBK Lund Elit"),  # the alias only holds for IBK Lund
        ("Mathias Mortenssen", "Mullsjö AIS"),
    ]
    first = rows[0]
    assert (first["games"], first["goals"], first["assists"], first["points"], first["pim"], first["penalties"]) == (12, 4, 1, 5, 4, 2)


def test_incomplete_or_empty_player_totals_are_refused():
    with pytest.raises(ValueError, match="5 goals for 13"):
        player_total_rows([_total("Anna Andersson", goals=5)], _series(), STORED_TEAMS)
    with pytest.raises(ValueError, match="0 goals"):
        player_total_rows([], _series(), STORED_TEAMS)


def test_player_totals_with_an_unknown_team_are_refused():
    with pytest.raises(ValueError, match="Ny Klubb"):
        player_total_rows([_total("A B", team="Ny Klubb", goals=13)], _series(), STORED_TEAMS)


def test_fetch_player_totals_asks_for_the_statistics_id_of_the_games(monkeypatch):
    calls = []

    def fake(session, path, **params):
        calls.append((path, params))
        return {"gameInfo": _series()} if "schedule" in path else [{"stats": [_total("Anna Andersson", goals=13)]}]

    monkeypatch.setattr("src.scrape_sweden_ssl._get_json", fake)
    rows = fetch_player_totals(season_uuid="s", series_uuid="r", game_type_uuid="g", stored_teams=STORED_TEAMS)
    assert [row["goals"] for row in rows] == [13]
    assert calls[1][1]["ssgtUuid"] == "ssgt1"


def test_a_shortened_team_name_must_fit_exactly_one_stored_team():
    totals = [_total("Anna Andersson", team="Täby FC", goals=13)]
    assert player_total_rows(totals, _series(), ["Täby FC IBK", "Mullsjö AIS"])[0]["team"] == "Täby FC IBK"
    with pytest.raises(ValueError, match="Täby FC"):
        player_total_rows(totals, _series(), ["Täby FC IBK", "Täby FC Ungdom"])
