import json

import pandas as pd

from src import build_postgres
from src.rebuild_postgres_table import split_columns
from src.run_stats_engine import run_stats_pipeline


class _Cursor:
    def __init__(self, conn):
        self.conn = conn
        self.result = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def execute(self, query, params=()):
        text = query if isinstance(query, str) else query.as_string(None)
        if "to_regclass" in text:
            self.result = [("game_stats",)] if self.conn.columns else [(None,)]
        elif "information_schema.columns" in text:
            self.result = [(column, "text") for column in self.conn.columns]
        else:
            self.conn.statements.append(text)

    def fetchone(self):
        return self.result[0]

    def fetchall(self):
        return self.result


class _Conn:
    def __init__(self, columns=()):
        self.columns = list(columns)
        self.statements = []

    def cursor(self):
        return _Cursor(self)


def _game_stats(tmp_path, teams, phase="regular-season"):
    """Two rounds between the given teams, run through the real stats engine."""
    rows = []
    pairs = [(home, away) for home in teams for away in teams if home != away]
    for game_id, (home, away) in enumerate(pairs, start=1):
        rows.append({
            "game_id": game_id, "game_date": f"2026-10-{game_id:02d}", "home_team_name": home, "away_team_name": away,
            "period": 1, "attendance": 100, "event_type": "goal", "event_team": home, "home_goals": 1, "guest_goals": 0,
            "sortkey": "1-05:00", "goal_type": "goal", "penalty_type": None, "scorer_name": "Alice Forward",
            "assist_name": None, "penalty_player_name": None,
        })
    csv_path = tmp_path / f"data_{'_'.join(teams)}.csv"
    pd.DataFrame(rows).to_csv(csv_path, index=False)
    payload = run_stats_pipeline(input_csv_path=str(csv_path), output_dir=str(tmp_path), season="xx-26-27", phase=phase)
    return payload


def _columns(rows):
    frame = build_postgres._json_payload_frame(rows, source_key="k", season="xx-26-27", phase="regular-season")
    return build_postgres._prepare_frame(frame)


def test_new_opponents_add_no_columns(tmp_path):
    first = _columns(_game_stats(tmp_path, ["Alpha", "Beta"])["game_stats"])
    more_teams = _columns(_game_stats(tmp_path, ["Gamma", "Delta", "Epsilon"])["game_stats"])
    assert "home_pregame_stats_games" in first.columns  # the other stats keep their columns

    conn = _Conn(first.columns)
    build_postgres._ensure_table_schema(conn, "game_stats", more_teams)

    assert conn.statements == []


def test_an_unknown_stat_still_gets_a_column(tmp_path):
    frame = _columns(_game_stats(tmp_path, ["Alpha", "Beta"])["game_stats"])
    conn = _Conn(column for column in frame.columns if column != "home_stats_goals")

    build_postgres._ensure_table_schema(conn, "game_stats", frame)

    assert conn.statements == ['ALTER TABLE "game_stats" ADD COLUMN "home_stats_goals" TEXT']


def test_points_against_stays_in_payload_json(tmp_path):
    rows = _game_stats(tmp_path, ["Alpha", "Beta"])["game_stats"]

    frame = _columns(rows)

    assert not [column for column in frame.columns if "points_against" in column]
    assert [json.loads(value) for value in frame["payload_json"]] == json.loads(json.dumps(rows))
    assert json.loads(frame["payload_json"].iloc[0])["home_stats"]["points_against"] == {"Beta": 3}


def test_team_tables_leave_out_opponents_too():
    nested = [{"team": "Alpha", "stats": {"points": 3, "points_against": {"Beta": 3}}}]
    flat = [{"team": "Alpha", "points": 3, "points_against": {"Beta": 3}}]

    assert "stats_points" in _columns(nested).columns
    for rows in (nested, flat):
        assert not [column for column in _columns(rows).columns if "points_against" in column]


def test_rebuild_removes_only_the_per_opponent_columns():
    kept, removed = split_columns([
        "source_key", "home_stats_points", "home_stats_points_against_Alpha", "home_stats_goals_against",
        "away_pregame_stats_points_against_A_long_club_name_1a2b3c4d", "points_against_Beta", "payload_json",
    ])

    assert kept == ["source_key", "home_stats_points", "home_stats_goals_against", "payload_json"]
    assert len(removed) == 3
