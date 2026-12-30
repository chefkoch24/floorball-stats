import pandas as pd
import pytest

from src import build_player_stats_postgres as builder
from src.build_player_stats import _canonical_player_uid, _finalize_rows, _merge_finalized_rows
from src.namesakes import load_namesakes, namesake_uid, split_stored_rows, unlisted_teams
from src.player_insights import decode_events, encode_events
from src.player_log import LogGame, build_game_logs
from src.run_stats_engine import _resolve_player_uid

NAME = "Oscar Magnusson"
STORVRETA = "player-9bf3fa25cae9e8ea"  # the address of the page before the split
VISBY = namesake_uid(NAME, "Visby IBK")


def _row(team, games, goals, assists, pim, player=NAME):
    return {"player": player, "team": team, "games": games, "goals": goals, "assists": assists,
            "points": goals + assists, "pim": pim, "penalties": pim // 2,
            "source_player_id": "", "source_person_id": ""}


def _stored(*rows, season="se-25-26", phase="regular-season"):
    return pd.DataFrame(
        [{**row, "player_uid": STORVRETA if row["player"] == NAME else "player-x", "source_system": "sweden",
          "title": row["player"], "slug": "", "category": "", "league": "Sweden", "season": season,
          "phase": phase, "rank": rank} for rank, row in enumerate(rows, 1)]
    )


def _by_uid(frame):
    return {row.player_uid: (row.team, row.games, row.goals, row.assists, row.pim) for row in frame.itertuples()}


def test_uid_depends_on_the_team_only_for_listed_names():
    assert _canonical_player_uid(NAME) == STORVRETA
    assert _canonical_player_uid(NAME, "Storvreta IBK") == STORVRETA
    assert _canonical_player_uid(NAME, "Sweden") == STORVRETA
    assert _canonical_player_uid("oscar  MAGNUSSON", "Visby IBK") == VISBY != STORVRETA
    # A real transfer stays one player.
    assert _canonical_player_uid("Yannis Wyss", "Visby IBK") == _canonical_player_uid("Yannis Wyss", "SV Wiler-Ersigen")


def test_season_rows_of_namesakes_stay_apart():
    totals = pd.DataFrame([_row("Storvreta IBK", 12, 4, 4, 4), _row("Visby IBK", 12, 2, 2, 0),
                           _row("A", 3, 1, 0, 0, "Kim Ek"), _row("B", 4, 1, 0, 0, "Kim Ek")])
    rows = _finalize_rows(totals, season="se-26-27", phase="regular-season", league="Sweden", source_system="sweden")
    result = _by_uid(rows)
    assert result[STORVRETA] == ("Storvreta IBK", 12, 4, 4, 4)
    assert result[VISBY] == ("Visby IBK", 12, 2, 2, 0)
    assert len(rows) == 3

    merged = _merge_finalized_rows([rows, rows], season="se-26-27", phase="regular-season", league="Sweden",
                                   source_system="sweden")
    assert _by_uid(merged)[VISBY] == ("Visby IBK", 12, 2, 2, 0)


def test_merged_stored_row_is_split_with_the_listed_numbers():
    stored = _stored(_row("Storvreta IBK / Visby IBK", 52, 12, 9, 10), _row("AIK IBF", 26, 10, 0, 0, "Kim Ek"))
    result = split_stored_rows(stored)
    assert _by_uid(result) == {
        "player-x": ("AIK IBF", 26, 10, 0, 0),
        STORVRETA: ("Storvreta IBK", 26, 6, 3, 4),
        VISBY: ("Visby IBK", 26, 6, 6, 6),
    }
    assert dict(zip(result["player_uid"], result["rank"])) == {VISBY: 1, "player-x": 2, STORVRETA: 3}
    # The next run reads the split rows back and changes nothing.
    assert _by_uid(split_stored_rows(result)) == _by_uid(result)


def test_stored_row_with_other_totals_stays_merged(capsys):
    stored = _stored(_row("Storvreta IBK / Visby IBK", 53, 12, 9, 10))
    assert _by_uid(split_stored_rows(stored)) == _by_uid(stored)
    assert "no matching stored_splits" in capsys.readouterr().out


def test_stored_row_of_one_team_only_gets_the_uid():
    assert list(_by_uid(split_stored_rows(_stored(_row("Visby IBK", 3, 1, 0, 0))))) == [VISBY]
    assert split_stored_rows(pd.DataFrame()).empty


def test_unlisted_team_is_reported():
    rows = pd.DataFrame([_row("Storvreta IBK", 1, 0, 0, 0), _row("AIK IBF", 1, 0, 0, 0), _row("X", 1, 0, 0, 0, "Kim Ek")])
    assert unlisted_teams(rows) == ["Oscar Magnusson (AIK IBF)"]


def test_events_point_to_the_right_player():
    assert _resolve_player_uid(NAME, "Visby IBK", {}, {}, {}, {("o", "magnusson"): STORVRETA}) == VISBY
    # Payloads stored before the split carry the shared uid.
    events = [{"event_kind": "goal", "side": side, "team": team, "title": NAME, "title_uid": STORVRETA,
               "assist": "Kim Ek", "assist_uid": "player-x"} for side, team in (("home", "Storvreta IBK"), ("away", "Visby IBK"))]
    decoded = decode_events(encode_events(events))
    assert [event["title_uid"] for event in decoded] == [STORVRETA, VISBY]
    assert {event["assist_uid"] for event in decoded} == {"player-x"}

    from datetime import date
    logs = build_game_logs([LogGame("c", "25/26", "regular-season", "SSL", date(2025, 9, 20), "g.html",
                                    "Storvreta IBK", "Visby IBK", 1, 1, False, tuple(decoded))])
    assert logs[STORVRETA][0]["team"] == "Storvreta IBK"
    assert logs[VISBY][0]["team"] == "Visby IBK"


def test_cup_rows_follow_the_club():
    def frame(phase):
        rows = pd.DataFrame([_row("Storvreta IBK", 2, 2, 0, 0), _row("Visby IBK", 2, 0, 1, 0)])
        return _finalize_rows(rows, season="se-26-27", phase=phase, league="Sweden", source_system="sweden")

    kept, dropped = builder.match_cup_rows(frame("cup"), frame("regular-season"))
    assert dropped == 0
    assert set(kept["player_uid"]) == {STORVRETA, VISBY}


@pytest.mark.parametrize("entry", load_namesakes().values(), ids=lambda entry: entry["player"])
def test_config_entries_are_consistent(entry):
    ids = [identity.get("id", "") for identity in entry["identities"]]
    teams = [team for identity in entry["identities"] for team in identity["teams"]]
    assert ids.count("") == 1 and len(set(ids)) == len(ids) > 1
    assert len(set(teams)) == len(teams)
    assert {part["team"] for part in entry.get("stored_splits", [])} <= set(teams)


class _FakeConnection:
    """Answers every SELECT with the given rows and records the inserted aliases."""

    def __init__(self, rows):
        self.rows, self.inserted = rows, []

    def cursor(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, *args):
        pass

    def fetchall(self):
        return self.rows

    def executemany(self, _sql, pairs):
        self.inserted += pairs


def test_zero_stat_namesake_is_not_merged_back():
    def aliases(second_name):
        rows = [("uid-a", "Max Muster", "switzerland", 3, 1, 4, 0, "ch-26-27"),
                ("uid-b", second_name, "switzerland", 0, 0, 0, 0, "ch-26-27")]
        connection = _FakeConnection(rows)
        builder._refresh_player_identity_aliases(connection)
        return connection.inserted

    assert aliases("M. Muster") == [("uid-b", "uid-a")]
    assert aliases("Max Muster") == []
