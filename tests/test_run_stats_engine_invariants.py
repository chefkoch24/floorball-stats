import json
from pathlib import Path

import pandas as pd

from src.run_stats_engine import run_stats_pipeline


def _event(
    game_id: int,
    game_date: str,
    event_type: str,
    event_team: str,
    home: str,
    away: str,
    home_goals: int,
    guest_goals: int,
    period: int,
    sortkey: str,
    result_string: str,
    penalty_type: str | None = None,
):
    return {
        "game_id": game_id,
        "game_date": game_date,
        "game_start_time": "18:30:00",
        "event_type": event_type,
        "event_team": event_team,
        "home_team_name": home,
        "away_team_name": away,
        "home_goals": home_goals,
        "guest_goals": guest_goals,
        "period": period,
        "sortkey": sortkey,
        "goal_type": "goal",
        "penalty_type": penalty_type,
        "result_string": result_string,
        "ingame_status": None,
    }


def _sample_events() -> pd.DataFrame:
    return pd.DataFrame(
        [
            _event(1, "2026-03-10", "goal", "Team A", "Team A", "Team B", 1, 0, 1, "1-01:00", "2-1"),
            _event(1, "2026-03-10", "penalty", "Team B", "Team A", "Team B", 1, 0, 1, "1-02:00", "2-1", "penalty_2"),
            _event(1, "2026-03-10", "goal", "Team A", "Team A", "Team B", 2, 0, 1, "1-02:30", "2-1"),
            _event(1, "2026-03-10", "goal", "Team B", "Team A", "Team B", 2, 1, 3, "3-19:00", "2-1"),
            _event(2, "2026-03-11", "goal", "Team A", "Team B", "Team A", 0, 1, 2, "2-05:00", "1-2"),
            _event(2, "2026-03-11", "goal", "Team B", "Team B", "Team A", 1, 1, 3, "3-10:00", "1-2"),
            _event(2, "2026-03-11", "penalty", "Team B", "Team B", "Team A", 1, 1, 3, "3-11:00", "1-2", "penalty_2"),
            _event(2, "2026-03-11", "goal", "Team A", "Team B", "Team A", 1, 2, 3, "3-15:00", "1-2"),
        ]
    )


def _parse_result_string(value: str) -> tuple[int, int]:
    left, right = value.replace(":", "-").split("-")
    return int(left.strip()), int(right.strip())


def test_efficiency_and_stat_invariants_are_bounded(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    events_csv = data_dir / "events.csv"
    _sample_events().to_csv(events_csv, index=False)

    result = run_stats_pipeline(input_csv_path=str(events_csv), output_dir=str(data_dir))
    team_stats = result["team_stats_enhanced"]

    percent_fields = [
        "powerplay_efficiency",
        "boxplay_efficiency",
        "percent_goals_first_period",
        "percent_goals_second_period",
        "percent_goals_third_period",
        "percent_goals_overtime",
        "percent_goals_first_period_against",
        "percent_goals_second_period_against",
        "percent_goals_third_period_against",
        "percent_goals_overtime_against",
    ]

    non_negative_fields = [
        "goals",
        "goals_against",
        "powerplay",
        "boxplay",
        "penalty_2",
        "penalty_2and2",
        "penalty_10",
        "penalty_ms",
        "wins",
        "over_time_wins",
        "penalty_shootout_wins",
        "draws",
        "losses",
        "over_time_losses",
        "penalty_shootout_losses",
    ]

    for stats in team_stats.values():
        assert 0 <= stats["points_per_game"] <= 3

        for key in percent_fields:
            value = stats[key]
            if value == "n.a.":
                continue
            assert 0 <= value <= 100, f"{key} out of range: {value}"

        for key in non_negative_fields:
            assert stats[key] >= 0, f"{key} should be >= 0"

        assert stats["goals"] == stats["goals_home"] + stats["goals_away"]
        assert stats["goals_against"] == stats["goals_against_home"] + stats["goals_against_away"]


def test_game_score_and_timeline_consistency(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    events_csv = data_dir / "events.csv"
    _sample_events().to_csv(events_csv, index=False)

    run_stats_pipeline(input_csv_path=str(events_csv), output_dir=str(data_dir))

    game_stats = json.loads((data_dir / "game_stats.json").read_text(encoding="utf-8"))

    for game in game_stats:
        if game.get("result_string"):
            home_final, away_final = _parse_result_string(str(game["result_string"]))
            assert game["home_stats"]["goals"] == home_final
            assert game["away_stats"]["goals"] == away_final

        home_timeline = [int(v) for v in str(game.get("timeline_home_goals_csv", "")).split(",") if v]
        away_timeline = [int(v) for v in str(game.get("timeline_away_goals_csv", "")).split(",") if v]

        assert home_timeline == sorted(home_timeline)
        assert away_timeline == sorted(away_timeline)


def test_playoff_split_respects_configured_playoff_cut_from_regular_season(tmp_path: Path):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    regular_csv = data_dir / "regular.csv"
    playoffs_csv = data_dir / "playoffs.csv"

    regular_events = pd.DataFrame(
        [
            _event(1, "2026-02-01", "goal", "Team 1", "Team 1", "Team 7", 3, 0, 3, "3-19:00", "3-0"),
            _event(2, "2026-02-02", "goal", "Team 2", "Team 2", "Team 8", 3, 0, 3, "3-19:00", "3-0"),
            _event(3, "2026-02-03", "goal", "Team 3", "Team 3", "Team 9", 3, 0, 3, "3-19:00", "3-0"),
            _event(4, "2026-02-04", "goal", "Team 4", "Team 4", "Team 10", 3, 0, 3, "3-19:00", "3-0"),
            _event(5, "2026-02-05", "goal", "Team 5", "Team 5", "Team 7", 3, 0, 3, "3-19:00", "3-0"),
            _event(6, "2026-02-06", "goal", "Team 6", "Team 6", "Team 8", 3, 0, 3, "3-19:00", "3-0"),
        ]
    )
    regular_events.to_csv(regular_csv, index=False)

    playoffs_events = pd.DataFrame(
        [
            _event(101, "2026-03-10", "goal", "Team 5", "Team 5", "Team 6", 2, 1, 3, "3-19:00", "2-1"),
            _event(102, "2026-03-11", "goal", "Team 9", "Team 9", "Team 10", 2, 1, 3, "3-19:00", "2-1"),
        ]
    )
    playoffs_events.to_csv(playoffs_csv, index=False)

    result = run_stats_pipeline(
        input_csv_path=str(playoffs_csv),
        output_dir=str(data_dir),
        phase="playoffs",
        pregame_history_csv_paths=[str(regular_csv)],
        playoff_cut=6,
    )

    playoff_teams = {team["team"] for team in result["playoff_stats"]}
    playdown_teams = {team["team"] for team in result["playdown_stats"]}

    assert "Team 9" not in playoff_teams
    assert "Team 10" not in playoff_teams
    assert "Team 9" not in playdown_teams
    assert "Team 10" not in playdown_teams

    playoff_ranks = [team["stats"].get("rank") for team in result["playoff_stats"]]
    assert playoff_ranks == list(range(1, len(playoff_ranks) + 1))

    playoff_game_ids = {game["game_id"] for game in result["game_stats"]}
    assert playoff_game_ids == {101}


def _result_only(game_id: int, day: str, home: str, away: str, result: str):
    home_goals, guest_goals = _parse_result_string(result)
    return _event(game_id, day, "result", "", home, away, home_goals, guest_goals, 3, "3-60:00", result)


def test_games_without_events_have_no_event_stats_and_do_not_lower_averages(tmp_path: Path):
    events_csv = tmp_path / "events.csv"
    extra = pd.DataFrame([_result_only(3, "2026-03-12", "Team A", "Team B", "7-4"), _result_only(4, "2026-03-13", "Team C", "Team D", "5-3")])
    pd.concat([_sample_events(), extra], ignore_index=True).to_csv(events_csv, index=False)
    result = run_stats_pipeline(input_csv_path=str(events_csv), output_dir=str(tmp_path))

    game = next(game for game in result["game_stats"] if str(game["game_id"]) == "3")
    assert (game["home_stats"]["goals"], game["home_stats"]["points"], game["home_stats"]["wins"]) == (7, 3, 1)
    assert game["home_stats"]["points_against"] == {"Team B": 3}
    for key in ("penalties", "powerplay", "goals_in_first_period", "first_goal_of_match", "powerplay_efficiency"):
        assert key not in game["home_stats"]

    # The game_stats table is close to Postgres' 1600 columns: no new keys per game.
    for entry in result["game_stats"]:
        for key in ("home_stats", "away_stats", "home_pregame_stats", "away_pregame_stats"):
            assert not [name for name in entry[key] if name.startswith("event_")]

    team_a, team_b, team_c = (result["team_stats_enhanced"][team] for team in ("Team A", "Team B", "Team C"))
    assert (team_a["games"], team_a["event_games"], team_a["goals"]) == (3, 2, 11)
    assert team_a["points"] == 9 and team_a["points_against"] == {"Team B": 9}
    assert team_b["penalties_per_game"] == 1.0  # two penalties in the two games with events
    assert team_a["percent_goals_first_period"] == 50.0  # 2 of the 4 goals with a time

    assert team_c["points_per_game"] == 3 and team_c["event_games"] == 0
    assert team_c["penalties_per_game"] == team_c["powerplay_per_game"] == team_c["percent_goals_first_period"] == "n.a."
    assert "penalties" not in team_c and "goal_difference_first_period" not in team_c


def test_first_pregame_comparison_of_a_season_has_no_zero_averages(tmp_path: Path):
    events_csv = tmp_path / "events.csv"
    _sample_events().to_csv(events_csv, index=False)
    first, second = run_stats_pipeline(input_csv_path=str(events_csv), output_dir=str(tmp_path))["game_stats"]
    assert first["pregame_h2h_form5_home_points_per_game"] == "n.a."
    assert second["pregame_h2h_form5_home_points_per_game"] == 0.0  # Team B lost its first game
