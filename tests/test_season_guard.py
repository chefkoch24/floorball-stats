from datetime import date

import pytest

from src import build_postgres, pipeline, scrape_finland
from src.season_guard import ForeignSeasonError, assert_games_in_season, season_window


def _card(slug: str, game_date: str) -> str:
    return (
        f'<div class="match-card match-Fixture" data-match-id="{slug}" data-match-date="{game_date}" data-match-time="18:30">'
        f'<a class="match-link" href="https://fliiga.com/en/matches/men/{slug}/"></a>'
        '<div class="match-team"><span class="team-name">Classic</span></div>'
        '<div class="match-team"><span class="team-name">Oilers</span></div></div>'
    )


def test_season_window():
    assert season_window("fi-25-26", "playoffs") == (date(2025, 7, 1), date(2026, 6, 30))
    assert season_window("26-27", "regular-season") == (date(2026, 7, 1), date(2027, 6, 30))
    assert season_window("ch-26-27", "cup") == (date(2026, 5, 1), date(2027, 6, 30))
    assert season_window("wfc-2026", "playoffs") is None


def test_games_of_the_season_and_undated_games_pass():
    assert_games_in_season(["2025-09-10", "2026-05-31", None, "NaN", ""], "fi-25-26", "playoffs")
    assert_games_in_season(["2026-12-05"], "wfc-2026", "playoffs")


@pytest.mark.parametrize("foreign", ["2025-05-01", "2026-09-09"])
def test_a_single_foreign_game_is_rejected(foreign):
    with pytest.raises(ForeignSeasonError, match=f"found {foreign}"):
        assert_games_in_season(["2026-04-01", foreign], "fi-25-26", "playoffs")


def test_finland_run_of_an_old_season_keeps_the_stored_csv(monkeypatch, tmp_path):
    """fliiga.com showed the 26/27 schedule while the 25/26 playoffs config still ran every night."""
    requested = []

    def fake_get(url):
        requested.append(url)
        return _card("classic-oilers-9-9-2026", "2026-09-09")

    monkeypatch.setattr(scrape_finland, "_get", fake_get)
    monkeypatch.setattr(pipeline, "sync_pipeline_outputs_postgres", lambda **kwargs: pytest.fail("must not sync"))
    stored = tmp_path / "data" / "data_fi-25-26_playoffs.csv"
    stored.parent.mkdir()
    stored.write_text("game_id,game_date\nfinal,2026-05-07\n", encoding="utf-8")

    with pytest.raises(ForeignSeasonError):
        pipeline.run_pipeline(
            league_id=None,
            season="fi-25-26",
            phase="playoffs",
            backend="finland",
            finland_schedule_urls=["https://fliiga.com/en/matches/men/"],
            finland_playoff_start_date="2026-03-23",
            data_dir=str(tmp_path / "data"),
            content_dir=str(tmp_path / "content"),
            database_url="postgresql://test",
        )

    assert stored.read_text(encoding="utf-8") == "game_id,game_date\nfinal,2026-05-07\n"
    assert requested == ["https://fliiga.com/en/matches/men/"]


def test_finland_accepts_its_own_season(monkeypatch, tmp_path):
    monkeypatch.setattr(scrape_finland, "_get", lambda url: _card("classic-oilers-9-9-2026", "2026-09-09"))
    frame = scrape_finland.scrape_matches(
        ["https://fliiga.com/en/matches/men/"],
        str(tmp_path / "out.csv"),
        include_unplayed=True,
        playoff_start_date="2027-03-18",
        season="fi-26-27",
    )
    assert frame["game_date"].tolist() == ["2026-09-09"]


def test_pipeline_sets_a_foreign_scrape_of_any_backend_aside(monkeypatch, tmp_path):
    def fake_scrape(output_path, **kwargs):
        with open(output_path, "w", encoding="utf-8") as handle:
            handle.write("game_id,game_date\n1,2026-10-01\n")

    monkeypatch.setattr(pipeline, "scrape_latvia_competition", fake_scrape)
    monkeypatch.setattr(pipeline, "run_stats_pipeline", lambda **kwargs: pytest.fail("must not build"))

    with pytest.raises(ForeignSeasonError):
        pipeline.run_pipeline(
            league_id=None,
            season="lv-25-26",
            phase="playoffs",
            backend="latvia",
            latvia_calendar_urls=["https://example.org"],
            latvia_season_start_year=2025,
            data_dir=str(tmp_path / "data"),
            content_dir=str(tmp_path / "content"),
        )

    assert not (tmp_path / "data" / "data_lv-25-26_playoffs.csv").exists()
    assert (tmp_path / "data" / "data_lv-25-26_playoffs.csv.rejected").exists()


def test_postgres_sync_rejects_before_connecting(monkeypatch, tmp_path):
    monkeypatch.setattr(build_postgres.psycopg, "connect", lambda *a, **k: pytest.fail("must not connect"))
    csv_path = tmp_path / "data_fi-25-26_playoffs.csv"
    csv_path.write_text("game_id,game_date\n1,2026-09-09\n", encoding="utf-8")

    with pytest.raises(ForeignSeasonError):
        build_postgres.sync_pipeline_outputs(
            database_url="postgresql://test",
            input_csv_path=str(csv_path),
            season="fi-25-26",
            phase="playoffs",
            stats_payload={},
        )
