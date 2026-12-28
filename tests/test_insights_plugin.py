import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugins"))

import insights  # noqa: E402


def test_playoff_format_comes_from_the_league_configs():
    places, rounds = insights._playoff_format("cz-", "26-27")
    assert places == 10
    assert [round_.teams for round_ in rounds] == [4, 8, 4, 2]
    places, rounds = insights._playoff_format("", "26-27")
    assert places == 8 and rounds[0].wins_to_advance == 2
    assert insights._playoff_format("lvw-", "26-27") == (None, [])


def test_percent_labels_never_round_to_certainty():
    assert insights._percent(0.997) == ">99%"
    assert insights._percent(1.0) == "100%"
    assert insights._percent(0.001) == "<1%"
    assert insights._percent(0.0) == "0%"
    assert insights._percent(0.426) == "43%"
    assert insights._percent(None) == "–"


def test_category_pattern_covers_germany_and_prefixed_leagues():
    assert insights.CATEGORY_PATTERN.match("26-27-regular-season")["prefix"] == ""
    assert insights.CATEGORY_PATTERN.match("sew-26-27-playoffs")["prefix"] == "sew-"
    assert insights.CATEGORY_PATTERN.match("wfc-2024-playoffs") is None


def test_sparkline_scales_points_into_the_box():
    points = insights._sparkline([1500, 1550, 1450]).split()
    assert points[0].startswith("0.0,") and points[-1].startswith("240.0,")
    assert insights._sparkline([1500]) == ""


def test_bump_chart_puts_first_place_on_top_and_draws_each_team():
    history = insights.sh.StandingsHistory(
        rounds=[insights.sh.Round(1, date(2026, 9, 5), date(2026, 9, 6)), insights.sh.Round(2, date(2026, 9, 12), date(2026, 9, 12))],
        positions={"A": [2, 1], "B": [1, 2]},
    )
    chart = insights._bump_chart(history, {}, lambda team: 1)
    assert [row["position"] for row in chart["rows"]] == [1, 2]
    assert chart["rows"][0]["y"] < chart["rows"][1]["y"]
    lines = {line["team"]: line for line in chart["lines"]}
    assert lines["A"]["now"] == 1 and lines["A"]["end_y"] == chart["rows"][0]["y"]
    assert [line["team"] for line in chart["labels"]] == ["A", "B"]
    assert [tick["left"] for tick in chart["ticks"]] == [0, 100]
    focused = insights._bump_chart(history, {}, lambda team: 1, highlight="B")
    # The followed team is drawn last, on top of the others.
    assert focused["lines"][-1]["team"] == "B" and focused["lines"][-1]["active"]


def _wfc_game(game_id, season, day, home, away, home_goals=None, away_goals=None):
    from types import SimpleNamespace
    played = home_goals is not None
    return SimpleNamespace(
        slug=f"g{game_id}", url=f"g{game_id}.html", date=date(int(season), 12, day),
        category=SimpleNamespace(slug=f"wfc-{season}-regular-season"),
        game_id=str(game_id), home_team=home, away_team=away, start_time="12:00",
        game_state="played" if played else "scheduled",
        home_goals=str(home_goals or 0), away_goals=str(away_goals or 0), result_string="",
    )


def test_world_championship_power_carries_the_last_edition_into_the_next():
    from collections import defaultdict
    games = defaultdict(list)
    games["wfc-2024-regular-season"] = [
        _wfc_game(1, "2024", 7, "Sweden", "Latvia", 9, 1),
        _wfc_game(2, "2024", 8, "Latvia", "Finland", 2, 6),
    ]
    games["wfc-2026-regular-season"] = [
        _wfc_game(3, "2026", 5, "Latvia", "Sweden"),
        _wfc_game(4, "2026", 5, "Japan", "Finland"),
    ]
    context = defaultdict(dict)
    insights._attach_tournament_power(games, {}, context, history=[])
    upcoming = context["wfc-2026-regular-season"]["tournament_power"]
    assert not upcoming["started"]
    rows = {row["team"]: row for row in upcoming["rows"]}
    assert rows["Sweden"]["rating"] > rows["Finland"]["rating"] > rows["Latvia"]["rating"]
    assert rows["Japan"]["rating"] == round(insights.nth.SEED_UNKNOWN)  # not at the WFC 2020: below its 16th place
    assert rows["Japan"]["trend"] is None and rows["Japan"]["url"] is None
    assert [row["power_rank"] for row in upcoming["rows"]] == [1, 2, 3, 4]
    past = context["wfc-2024-regular-season"]["tournament_power"]
    assert past["started"] and {row["team"] for row in past["rows"]} == {"Sweden", "Latvia", "Finland"}


def test_world_championship_power_starts_from_the_national_team_history():
    from collections import defaultdict
    from src.national_team_history import HistoryGame
    history = [HistoryGame("2022-11-05", "WFC 2022", "iff-1", "Switzerland", "Japan", 12, 0, "REG")]
    games = defaultdict(list)
    games["wfc-2026-regular-season"] = [_wfc_game(3, "2026", 5, "Japan", "Switzerland")]
    context = defaultdict(dict)
    insights._attach_tournament_power(games, {}, context, history=history)
    rows = {row["team"]: row for row in context["wfc-2026-regular-season"]["tournament_power"]["rows"]}
    assert rows["Switzerland"]["power_rank"] == 1 and rows["Japan"]["rating"] < 1500
    assert "wfc-2022-regular-season" not in context  # history is input only, no ranking of its own


def test_history_rows_skip_clubs_youth_teams_and_open_games():
    from src.national_team_history import rows_from_api_games
    base = {"GameStatusID": 3, "GameTime": "2025-06-07T16:00:00.000Z", "HomeTeamScore": "5", "AwayTeamScore": "4",
            "HomeTeamTeamName": "Men", "AwayTeamTeamName": "Men", "HomeTeamClubName": "Czechia", "AwayTeamClubName": "Sweden",
            "FinalResultTypeID": 1, "GameID": 9}
    rows = rows_from_api_games([
        base,
        {**base, "AwayTeamTeamName": "Men U19"},
        {**base, "AwayTeamClubName": "Slevik IBK (NOR)"},
        {**base, "GameStatusID": 1},
    ], 237, "Friendly")
    assert len(rows) == 1
    assert rows[0]["decision"] == "OT" and rows[0]["home"] == "Czechia" and rows[0]["game_id"] == "iff-9"


def test_seeds_follow_the_wfc_2020_standing():
    from src import national_team_history as nth
    seeds = nth.seed_ratings()
    assert seeds["Sweden"] > seeds["Estonia"] > seeds["Germany"] > seeds["Thailand"] > nth.SEED_UNKNOWN


def _league_game(day, events, home="A", away="B", state="played"):
    from types import SimpleNamespace
    return SimpleNamespace(
        type="game", slug=f"g{day}", url=f"g{day}.html", date=date(2026, 10, day), category=SimpleNamespace(slug="se-26-27-regular-season"),
        home_team=home, away_team=away, game_state=state, game_events_count=str(events),
    )


def test_event_coverage_names_the_games_with_details_and_is_none_when_complete():
    complete = [_league_game(1, 12), _league_game(20, 0, state="scheduled")]
    assert insights._event_coverage(complete) is None
    assert insights._event_coverage([*complete, _league_game(9, 0)]) == {"covered": 1, "games": 2, "latest": "1 October 2026"}
    assert insights._event_coverage([_league_game(9, 0)]) == {"covered": 0, "games": 1, "latest": ""}


def test_event_coverage_reaches_league_team_and_player_pages():
    from collections import defaultdict
    from types import SimpleNamespace
    category = "se-26-27-regular-season"
    games = {category: [_league_game(1, 12), _league_game(9, 0), _league_game(10, 8, home="C", away="D")]}
    teams = {category: [SimpleNamespace(type="team", team="A"), SimpleNamespace(type="team", team="C")]}
    players = [SimpleNamespace(type="player", current_season="se-26-27", team=team) for team in ("A", "C")]
    context = defaultdict(dict)
    insights._attach_event_coverage(players, games, teams, context)
    assert context[category]["event_coverage"]["covered"] == 2
    assert teams[category][0].event_coverage["games"] == 2 and teams[category][1].event_coverage is None
    assert players[0].event_coverage["covered"] == 1 and players[1].event_coverage is None
    assert players[0].event_coverage_figures.startswith("PP and SH goals")


def test_season_label_matches_the_game_log():
    assert [insights._season_label(season) for season in ("se-26-27", "26-27", "wfc-2024")] == ["26/27", "26/27", "2024"]
