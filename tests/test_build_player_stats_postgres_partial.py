import pandas as pd

from src import build_player_stats_postgres as builder


def test_partial_rebuild_keeps_other_leagues_and_recomputes_selected(monkeypatch):
    events = pd.DataFrame(
        [
            {"season": "se-26-27", "phase": "regular-season", "event_type": "goal", "event_team": "A", "game_id": 1,
             "home_team_name": "A", "away_team_name": "B", "scorer_name": "Sven Svensson", "assist_name": "", "penalty_player_name": ""},
            {"season": "cz-26-27", "phase": "regular-season", "event_type": "goal", "event_team": "C", "game_id": 2,
             "home_team_name": "C", "away_team_name": "D", "scorer_name": "Jan Novák", "assist_name": "", "penalty_player_name": ""},
        ]
    )
    stored = pd.DataFrame(
        [{"player_uid": "stored-se", "source_system": "sweden", "source_player_id": "", "source_person_id": "",
          "player": "Sven Svensson", "title": "", "slug": "", "category": "", "team": "A", "league": "Sweden",
          "season": "se-26-27", "phase": "regular-season", "rank": 1, "games": 9, "goals": 9, "assists": 0,
          "points": 9, "pim": 0, "penalties": 0}]
    )
    lineup_calls = []
    written = {}
    monkeypatch.setattr(builder, "_load_events", lambda url: events)
    monkeypatch.setattr(builder, "_load_all_game_rosters", lambda url: pd.DataFrame())
    monkeypatch.setattr(builder, "_load_stored_player_stats", lambda url: stored)
    monkeypatch.setattr(
        builder,
        "_lineup_rows_for_prefix",
        lambda prefix, matches, season, phase, game_rosters=None: lineup_calls.append(prefix) or pd.DataFrame(),
    )
    monkeypatch.setattr(builder, "_replace_player_stats_table", lambda url, frame: written.setdefault("frame", frame) is not None and len(frame))

    builder.build_player_stats_from_postgres(database_url="postgresql://test", only_prefixes={"cz"})

    frame = written["frame"]
    assert lineup_calls == ["cz"]
    assert frame[frame["season"] == "se-26-27"]["player_uid"].tolist() == ["stored-se"]
    assert frame[frame["season"] == "cz-26-27"]["player"].tolist() == ["Jan Novák"]


def test_identity_key_keeps_men_and_women_apart():
    from src.build_player_stats_postgres import _identity_key

    assert _identity_key("Noah Siegenthaler", "ch-26-27") != _identity_key("Nicole Siegenthaler", "chw-26-27")
    assert _identity_key("L. Von Arx", "chw-26-27") == _identity_key("Lisa Von Arx", "chw-26-27")
    assert _identity_key("Max Muster", "26-27")[0] == "men"


def test_same_person_name_needs_abbreviation_or_equal_first_name():
    from src.build_player_stats_postgres import _same_person_name

    assert _same_person_name("L. Von Arx", "Lisa Von Arx")
    assert _same_person_name("Andri Füllemann", "Andri Jann Füllemann")
    assert not _same_person_name("Jeanine Bieri", "Jasmin Bieri")
    assert not _same_person_name("Mateo Viturin Christen", "Maurus Christen")


def _run_sweden(monkeypatch, fetch):
    event = {"season": "se-26-27", "phase": "regular-season", "event_team": "A", "home_team_name": "A",
             "away_team_name": "B", "assist_name": "", "penalty_player_name": ""}
    events = pd.DataFrame([
        {**event, "event_type": "goal", "game_id": 1, "scorer_name": "Sven Svensson"},
        {**event, "event_type": "goal", "game_id": 1, "scorer_name": "Självmål"},
        {**event, "event_type": "result", "game_id": 2, "scorer_name": ""},
    ])
    stored = pd.DataFrame([{"player_uid": "stored-se", "player": "Old Name", "team": "A",
                            "season": "se-26-27", "phase": "regular-season", "points": 9, "goals": 9, "assists": 0,
                            "league": "Sweden"}])
    written = {}
    ids = {"season_uuid": "s", "series_uuid": "r", "game_type_uuid": "g"}
    monkeypatch.setattr(builder, "_load_events", lambda url: events)
    monkeypatch.setattr(builder, "_load_all_game_rosters", lambda url: pd.DataFrame())
    monkeypatch.setattr(builder, "_load_stored_player_stats", lambda url: stored)
    monkeypatch.setattr(builder, "_ssl_totals_configs", lambda: {("se-26-27", "regular-season"): ids})
    monkeypatch.setattr(builder, "fetch_player_totals", fetch)
    monkeypatch.setattr(builder, "_replace_player_stats_table", lambda url, frame: written.update(frame=frame) or len(frame))
    builder.build_player_stats_from_postgres(database_url="postgresql://test")
    return written["frame"]


def test_sweden_takes_the_season_totals_of_ssl_se(monkeypatch, capsys):
    def fetch(*, stored_teams, **ids):
        assert stored_teams == {"A", "B"}
        return [{"player": "Sven Svensson", "team": "A", "games": 12, "goals": 7, "assists": 3, "points": 10,
                 "pim": 2, "penalties": 1, "source_player_id": "", "source_person_id": ""}]

    frame = _run_sweden(monkeypatch, fetch)
    # The own-goal marker of the federation events is not a player.
    assert frame[["player", "games", "goals", "points"]].values.tolist() == [["Sven Svensson", 12, 7, 10]]
    assert "Old Name (A)" in capsys.readouterr().out


def test_sweden_keeps_stored_rows_when_the_totals_fail(monkeypatch):
    def fetch(**kwargs):
        raise ValueError("ssl.se player totals: 0 goals")

    assert _run_sweden(monkeypatch, fetch)["player_uid"].tolist() == ["stored-se"]


def test_ssl_totals_cover_the_swedish_leagues_but_not_the_cups():
    keys = set(builder._ssl_totals_configs())
    assert {("se-26-27", "regular-season"), ("sew-26-27", "regular-season")} <= keys
    assert not any(phase == "cup" for _, phase in keys)
