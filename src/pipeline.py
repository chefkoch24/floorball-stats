import argparse
import os
from pathlib import Path

import pandas as pd

from src.build_postgres import sync_pipeline_outputs as sync_pipeline_outputs_postgres
from src.competitions import is_cup_phase, tag_cup_csv
from src.generate_markdown import generate_markdown_files
from src.league_config import apply_league_config, load_league_config
from src.run_stats_engine import run_stats_pipeline
from src.season_guard import ForeignSeasonError, assert_games_in_season
from src.scrape import scrape_events
from src.scrape_sweden import (
    expand_competition_ids_by_category,
    fetch_cup_competition_ids,
    scrape_competition_events,
    scrape_competitions_events,
)
from src.scrape_finland import scrape_matches as scrape_finland_matches
from src.scrape_czech import scrape_competition as scrape_czech_competition
from src.scrape_latvia import scrape_competition as scrape_latvia_competition
from src.scrape_slovakia import scrape_competition as scrape_slovakia_competition
from src.scrape_torneopal import scrape_cup as scrape_torneopal_cup
from src.scrape_wfc import scrape_league_organizer_games as scrape_wfc_league_organizer_games
from src.scrape_champions_cup import scrape_competition as scrape_champions_cup_competition
from src.scrape_switzerland_sportswik import scrape_league as scrape_sportswik_league
from src.scrape_sweden_ssl import scrape_series as scrape_ssl_series
from src.scrape_switzerland import (
    fetch_cup_game_ids,
    fetch_game_ids_by_rounds,
    fetch_game_ids_from_renderengine,
    fetch_game_ids_from_url,
    scrape_games,
)


def _load_wfc_events_from_db(database_url: str, season: str, phase: str) -> pd.DataFrame:
    import psycopg  # type: ignore

    columns = [
        "event_type", "event_team", "period", "sortkey", "game_id",
        "home_team_name", "away_team_name", "home_goals", "guest_goals",
        "goal_type", "penalty_type", "game_date", "game_start_time", "attendance",
        "game_status", "ingame_status", "result_string", "scorer_name", "assist_name",
        "scorer_number", "assist_number", "penalty_player_name", "venue", "venue_address",
        "competition_name", "league_name", "tournament_stage_type", "tournament_stage_label",
        "tournament_group", "tournament_round", "tournament_round_order",
    ]
    numeric_columns = {"period", "home_goals", "guest_goals", "attendance", "tournament_round_order"}
    col_sql = ", ".join(columns)
    with psycopg.connect(database_url) as conn, conn.cursor() as cur:
        cur.execute(
            f"SELECT {col_sql} FROM events WHERE season = %s AND phase = %s",
            (season, phase),
        )
        rows = cur.fetchall()
    df = pd.DataFrame(rows, columns=columns)
    for col in columns:
        if col in numeric_columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
        else:
            df[col] = df[col].fillna("")
    return df


def _load_events_from_db(database_url: str, season: str, phase: str) -> pd.DataFrame:
    """The events stored in Postgres for one season and phase, in the raw CSV's columns."""
    import psycopg  # type: ignore

    with psycopg.connect(database_url) as conn, conn.cursor() as cur:
        cur.execute("SELECT * FROM events WHERE season = %s AND phase = %s", (season, phase))
        columns = [desc.name for desc in cur.description]
        rows = cur.fetchall()
    frame = pd.DataFrame(rows, columns=columns).drop(columns=["source_key", "season", "phase"], errors="ignore")
    # The events table holds the union of all backends' columns; keep this backend's.
    return frame.dropna(axis=1, how="all")


def _ssl_series_kwargs(ssl_series: dict) -> dict[str, str]:
    """The ``ssl`` block of a league config as arguments of ``scrape_ssl_series``."""
    missing = [key for key in ("season_uuid", "series_uuid", "game_type_uuid") if not ssl_series.get(key)]
    if missing:
        raise ValueError(f"ssl config block is missing {missing}")
    kwargs = {key: str(ssl_series[key]) for key in ("season_uuid", "series_uuid", "game_type_uuid")}
    if ssl_series.get("season_start"):
        kwargs["season_start"] = str(ssl_series["season_start"])
    return kwargs


def _write_events_from_db(database_url: str, season: str, phase: str, output_path: Path) -> int:
    """Materialize the events stored in Postgres as the raw CSV the scrapers would write."""
    frame = _load_events_from_db(database_url, season, phase)
    if frame.empty:
        raise ValueError(f"No {phase} events stored in Postgres for season {season}; nothing to build yet.")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    frame.to_csv(output_path, index=False)
    return len(frame)


def _has_data_rows(csv_path: Path) -> bool:
    with csv_path.open("r", encoding="utf-8") as handle:
        handle.readline()
        return bool(handle.readline().strip())


def _reject_foreign_season(raw_csv: Path, season: str, phase: str, *, scraped: bool) -> None:
    """Stop before anything is built or stored if the CSV holds games of another season.

    A scraped file is set aside: ``smart_refresh`` in the Makefile takes a filled
    playoffs CSV as proof that the playoffs have started.
    """
    frame = pd.read_csv(raw_csv, dtype=str)
    if "game_date" not in frame.columns:
        return
    try:
        assert_games_in_season(frame["game_date"], season, phase)
    except ForeignSeasonError:
        if scraped:
            raw_csv.replace(raw_csv.with_name(f"{raw_csv.name}.rejected"))
        raise


def _scrape_cup(
    *,
    backend: str,
    league_id: int | None,
    raw_csv: Path,
    cup_name: str | None,
    cup_sweden_category_id: int | None,
    cup_swiss_tournament_ids: list[int] | None,
    czech_schedule_urls: list[str] | None,
    czech_season_start_year: int | None,
    cup_torneopal_category_id: int | None = None,
    cup_torneopal_competition_id: str | None = None,
    cup_sportswik_league_id: int | None = None,
    season: str | None = None,
    database_url: str | None = None,
    ssl_series: dict | None = None,
) -> None:
    """Scrape one national cup into ``raw_csv``. Backends without a cup source raise."""
    if backend == "sweden" and ssl_series:
        stored = _load_events_from_db(database_url, season, "cup") if database_url and season else None
        scrape_ssl_series(str(raw_csv), stored=stored, cup=True, **_ssl_series_kwargs(ssl_series))
    elif backend == "sweden":
        if not cup_sweden_category_id:
            raise ValueError("cup.sweden_category_id is required for the Sweden cup (Svenska Cupen Herrar 7012, Damer 7013)")
        cup_competition_ids = fetch_cup_competition_ids(cup_sweden_category_id)
        if not cup_competition_ids:
            raise ValueError("No Svenska Cupen competitions published yet for the current season.")
        scrape_competitions_events(
            competition_ids=cup_competition_ids,
            output_path=str(raw_csv),
            include_unplayed=True,
            cup_name=cup_name,
            cup=True,
        )
    elif backend == "switzerland" and cup_sportswik_league_id:
        stored = _load_events_from_db(database_url, season, "cup") if database_url and season else None
        scrape_sportswik_league(int(cup_sportswik_league_id), str(raw_csv), stored=stored, cup=True)
    elif backend == "switzerland":
        if not cup_swiss_tournament_ids:
            raise ValueError("cup.swiss_tournament_ids is required for the Swiss cup (for example 406200)")
        game_ids = sorted({game_id for tid in cup_swiss_tournament_ids for game_id in fetch_cup_game_ids(int(tid))})
        scrape_games(game_ids=game_ids, output_path=str(raw_csv), phase_filter="cup", cup=True, cup_name=cup_name)
    elif backend == "czech":
        if not czech_schedule_urls or not czech_season_start_year:
            raise ValueError("czech.schedule_urls and czech.season_start_year are required for the Czech cup")
        scrape_czech_competition(
            schedule_urls=czech_schedule_urls,
            output_path=str(raw_csv),
            season_start_year=czech_season_start_year,
            include_unplayed=True,
            phase="cup",
            cup_name=cup_name,
        )
    elif backend == "finland":
        if not cup_torneopal_category_id:
            raise ValueError("cup.torneopal_category_id is required for the Suomen Cup (miehet 366, naiset 365)")
        scrape_torneopal_cup(
            category_id=int(cup_torneopal_category_id),
            competition_id=cup_torneopal_competition_id or "sb2026",
            output_path=str(raw_csv),
        )
    elif backend == "saisonmanager":
        if not league_id:
            raise ValueError("league_id is required for the FD-Pokal (Saisonmanager league 2451 Herren, 2452 Damen)")
        scrape_events(
            input_path=f"leagues/{league_id}/schedule.json",
            output_path=str(raw_csv),
            cup=True,
            cup_name=cup_name,
        )
    else:
        raise ValueError(f"No cup source for backend {backend!r} (see README, section Cups)")


def run_pipeline(
    league_id: int | None,
    season: str,
    phase: str,
    backend: str = "saisonmanager",
    competition_id: int | None = None,
    competition_ids: list[int] | None = None,
    swiss_game_ids: list[int] | None = None,
    swiss_schedule_urls: list[str] | None = None,
    swiss_league: int | None = None,
    swiss_season: int | None = None,
    swiss_game_class: int | None = None,
    swiss_mode: str = "list",
    swiss_group: str | None = None,
    swiss_start_round: int | None = None,
    czech_schedule_urls: list[str] | None = None,
    czech_season_start_year: int | None = None,
    finland_schedule_urls: list[str] | None = None,
    finland_playoff_start_date: str | None = None,
    slovakia_schedule_urls: list[str] | None = None,
    slovakia_regular_season_end: str | None = None,
    slovakia_regular_season_games_per_team: int | None = None,
    latvia_calendar_urls: list[str] | None = None,
    latvia_season_start_year: int | None = None,
    wfc_league_organizer_id: int | None = None,
    wfc_db_first: bool = False,
    cup_name: str | None = None,
    cup_sweden_category_id: int | None = None,
    cup_swiss_tournament_ids: list[int] | None = None,
    cup_sportswik_league_id: int | None = None,
    swiss_sportswik_league_id: int | None = None,
    ssl_series: dict | None = None,
    cup_torneopal_category_id: int | None = None,
    cup_torneopal_competition_id: str | None = None,
    champions_cup_league_organizer_id: int | None = None,
    champions_cup_division: str | None = None,
    champions_cup_team_aliases: dict[str, str] | None = None,
    playoff_rounds: list[dict] | None = None,
    playoff_teams_count: int = 8,
    data_dir: str = "data",
    content_dir: str = "content",
    database_url: str | None = None,
    skip_scrape: bool = False,
    events_source: str = "scrape",
) -> dict:
    data_path = Path(data_dir)
    content_path = Path(content_dir)
    cup = is_cup_phase(phase)
    data_path.mkdir(parents=True, exist_ok=True)
    (content_path / f"{season}-{phase}" / "games").mkdir(parents=True, exist_ok=True)
    if not cup:
        # A cup only publishes its game pages: no table, league report or team pages.
        (content_path / f"{season}-{phase}" / "teams").mkdir(parents=True, exist_ok=True)
        (content_path / f"{season}-{phase}" / "liga").mkdir(parents=True, exist_ok=True)

    raw_csv = data_path / f"data_{season}_{phase.replace('-', '_')}.csv"

    if events_source == "db" and not skip_scrape:
        # Build from events another machine already synced (e.g. ceskyflorbal.cz
        # blocks GitHub runners, see `make refresh-czech-local`).
        if not database_url:
            raise ValueError("events_source=db needs a database URL (NEON_DATABASE_URL or --database_url)")
        rows = _write_events_from_db(database_url, season, phase, raw_csv)
        print(f"[pipeline] built {season} {phase} from {rows} events stored in Postgres (no scrape).")
        skip_scrape = True

    if not skip_scrape:
        if cup:
            _scrape_cup(
                backend=backend,
                league_id=league_id,
                raw_csv=raw_csv,
                cup_name=cup_name,
                cup_sweden_category_id=cup_sweden_category_id,
                cup_swiss_tournament_ids=cup_swiss_tournament_ids,
                czech_schedule_urls=czech_schedule_urls,
                czech_season_start_year=czech_season_start_year,
                cup_torneopal_category_id=cup_torneopal_category_id,
                cup_torneopal_competition_id=cup_torneopal_competition_id,
                cup_sportswik_league_id=cup_sportswik_league_id,
                season=season,
                database_url=database_url,
                ssl_series=ssl_series,
            )
            tag_cup_csv(raw_csv, cup_name)
        elif backend == "sweden" and ssl_series:
            # Since November 2026 the games come from the ssl.se API (src/scrape_sweden_ssl.py).
            stored = _load_events_from_db(database_url, season, phase) if database_url else None
            scrape_ssl_series(str(raw_csv), stored=stored, **_ssl_series_kwargs(ssl_series))
        elif backend == "sweden":
            sweden_competition_ids = competition_ids or ([competition_id] if competition_id is not None else [])
            if not sweden_competition_ids:
                raise ValueError("competition_id or competition_ids is required when backend=sweden")
            if phase == "playoffs":
                sweden_competition_ids = expand_competition_ids_by_category(sweden_competition_ids)
                if not sweden_competition_ids:
                    raise ValueError("No Sweden playoff competitions published yet for the configured season.")
            if len(sweden_competition_ids) == 1:
                scrape_competition_events(
                    competition_id=sweden_competition_ids[0],
                    output_path=str(raw_csv),
                    include_unplayed=True,
                )
            else:
                scrape_competitions_events(
                    competition_ids=sweden_competition_ids,
                    output_path=str(raw_csv),
                    include_unplayed=True,
                )
        elif backend == "switzerland" and swiss_sportswik_league_id:
            # Since November 2026 the games come from the Sportswik web app (src/scrape_switzerland_sportswik.py).
            stored = _load_events_from_db(database_url, season, phase) if database_url else None
            scrape_sportswik_league(int(swiss_sportswik_league_id), str(raw_csv), stored=stored)
        elif backend == "switzerland":
            game_ids = set(swiss_game_ids or [])
            for url in swiss_schedule_urls or []:
                game_ids.update(fetch_game_ids_from_url(url))
            if swiss_league and swiss_season and swiss_game_class:
                game_ids.update(
                    fetch_game_ids_from_renderengine(
                        league=swiss_league,
                        season=swiss_season,
                        game_class=swiss_game_class,
                        mode=swiss_mode,
                    )
                )
            # For playoffs, traverse available rounds to avoid only scraping the
            # currently listed stage.
            if swiss_league and swiss_season and swiss_game_class and (swiss_group or phase == "playoffs"):
                game_ids.update(
                    fetch_game_ids_by_rounds(
                        league=swiss_league,
                        season=swiss_season,
                        game_class=swiss_game_class,
                        group=swiss_group,
                        start_round=swiss_start_round,
                        phase_filter=phase,
                    )
                )
            if not game_ids:
                raise ValueError(
                    "swiss_game_ids, swiss_schedule_urls, or swiss_league/season/game_class are required when backend=switzerland"
                )
            scrape_games(game_ids=sorted(game_ids), output_path=str(raw_csv), phase_filter=phase)
        elif backend == "czech":
            if not czech_schedule_urls:
                raise ValueError("czech_schedule_urls are required when backend=czech")
            if not czech_season_start_year:
                raise ValueError("czech_season_start_year is required when backend=czech")
            scrape_czech_competition(
                schedule_urls=czech_schedule_urls,
                output_path=str(raw_csv),
                season_start_year=czech_season_start_year,
                include_unplayed=True,
                phase=phase,
            )
        elif backend == "finland":
            if not finland_schedule_urls:
                raise ValueError("finland_schedule_urls are required when backend=finland")
            scrape_finland_matches(
                schedule_urls=finland_schedule_urls,
                output_path=str(raw_csv),
                include_unplayed=True,
                phase=phase,
                playoff_start_date=finland_playoff_start_date,
                season=season,
            )
        elif backend == "slovakia":
            if not slovakia_schedule_urls:
                raise ValueError("slovakia_schedule_urls are required when backend=slovakia")
            scrape_slovakia_competition(
                schedule_urls=slovakia_schedule_urls,
                output_path=str(raw_csv),
                phase=phase,
                regular_season_end_date=slovakia_regular_season_end,
                regular_season_games_per_team=slovakia_regular_season_games_per_team,
                playoff_teams_count=playoff_teams_count,
            )
        elif backend == "latvia":
            if not latvia_calendar_urls:
                raise ValueError("latvia_calendar_urls are required when backend=latvia")
            if not latvia_season_start_year:
                raise ValueError("latvia_season_start_year is required when backend=latvia")
            scrape_latvia_competition(
                calendar_urls=latvia_calendar_urls,
                output_path=str(raw_csv),
                season_start_year=latvia_season_start_year,
                phase=phase,
            )
        elif backend == "wfc":
            if database_url and wfc_db_first:
                pass  # DB-first (finished WFC 2024): events loaded below, no scrape needed
            else:
                if not wfc_league_organizer_id:
                    raise ValueError("wfc_league_organizer_id is required when backend=wfc without --database-url")
                scrape_wfc_league_organizer_games(
                    league_organizer_id=wfc_league_organizer_id,
                    output_path=str(raw_csv),
                    phase=phase,
                )
        elif backend == "champions_cup":
            if not champions_cup_league_organizer_id:
                raise ValueError("champions_cup_league_organizer_id is required when backend=champions_cup")
            scrape_champions_cup_competition(
                league_organizer_id=champions_cup_league_organizer_id,
                output_path=str(raw_csv),
                division=champions_cup_division,
                team_aliases=champions_cup_team_aliases,
            )
        else:
            if not league_id:
                raise ValueError(
                    "league_id is required when backend=saisonmanager "
                    "(for playoffs: set it once the playoff league is published)"
                )
            scrape_events(
                input_path=f"leagues/{league_id}/schedule.json",
                output_path=str(raw_csv),
            )

    # For WFC with a database URL, load events from DB directly (no CSV needed).
    wfc_db_frame: pd.DataFrame | None = None
    if backend == "wfc" and database_url and wfc_db_first:
        wfc_db_frame = _load_wfc_events_from_db(database_url, season, phase)
    elif not raw_csv.exists():
        raise FileNotFoundError(f"Expected input CSV at {raw_csv} but file does not exist.")
    elif not _has_data_rows(raw_csv):
        raise ValueError(f"No {phase} games found for season {season} ({raw_csv}); nothing to build yet.")
    else:
        _reject_foreign_season(raw_csv, season, phase, scraped=not skip_scrape)

    pregame_history_csv_paths: list[str] = []
    if phase == "playoffs":
        regular_phase = "regular-season"
        regular_csv = data_path / f"data_{season}_{regular_phase.replace('-', '_')}.csv"
        if regular_csv.exists():
            pregame_history_csv_paths.append(str(regular_csv))

    stats_payload = run_stats_pipeline(
        input_csv_path=str(raw_csv),
        output_dir=str(data_path),
        season=season,
        phase=phase,
        pregame_history_csv_paths=pregame_history_csv_paths,
        playoff_rounds=playoff_rounds,
        playoff_cut=playoff_teams_count,
        input_df=wfc_db_frame,
    )
    postgres_counts = None
    if database_url:
        postgres_counts = sync_pipeline_outputs_postgres(
            database_url=database_url,
            input_csv_path=str(raw_csv),
            season=season,
            phase=phase,
            stats_payload=stats_payload,
            input_df=wfc_db_frame,
        )
    team_stats_markdown_path = data_path / "team_stats_enhanced.json"
    if phase == "playoffs":
        playoff_stats_path = data_path / "playoff_stats.json"
        if playoff_stats_path.exists():
            team_stats_markdown_path = playoff_stats_path

    games_written, teams_written, league_written = generate_markdown_files(
        game_stats_path=str(data_path / "game_stats.json"),
        team_stats_path=str(team_stats_markdown_path),
        league_stats_path=str(data_path / "league_averages.json"),
        playoff_averages_path=str(data_path / "playoff_averages.json"),
        playdown_averages_path=str(data_path / "playdown_averages.json"),
        top4_averages_path=str(data_path / "top4_averages.json"),
        output_games_dir=str(content_path / f"{season}-{phase}" / "games"),
        output_teams_dir=str(content_path / f"{season}-{phase}" / "teams"),
        output_liga_dir=str(content_path / f"{season}-{phase}" / "liga"),
        season=season,
        phase=phase,
        database_url=database_url,
        playoff_rounds=playoff_rounds,
    )
    return {
        "raw_csv": str(raw_csv),
        "postgres_counts": postgres_counts,
        "games_written": games_written,
        "teams_written": teams_written,
        "league_written": league_written,
    }


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--backend",
        default="saisonmanager",
        choices=["saisonmanager", "sweden", "switzerland", "czech", "finland", "slovakia", "latvia", "wfc", "champions_cup"],
    )
    parser.add_argument("--league_id", type=int, default=None)
    parser.add_argument("--competition_id", type=int, default=None)
    parser.add_argument("--competition_ids", type=str, default=None)
    parser.add_argument("--league_config", type=str, default=None)
    parser.add_argument("--swiss_game_ids", type=str, default=None)
    parser.add_argument("--swiss_schedule_url", action="append", default=None)
    parser.add_argument("--swiss_league", type=int, default=None)
    parser.add_argument("--swiss_season", type=int, default=None)
    parser.add_argument("--swiss_game_class", type=int, default=None)
    parser.add_argument("--swiss_mode", type=str, default="list")
    parser.add_argument("--swiss_group", type=str, default=None)
    parser.add_argument("--swiss_start_round", type=int, default=None)
    parser.add_argument("--czech_schedule_url", action="append", default=None)
    parser.add_argument("--czech_season_start_year", type=int, default=None)
    parser.add_argument("--finland_schedule_url", action="append", default=None)
    parser.add_argument("--finland_playoff_start_date", type=str, default=None)
    parser.add_argument("--slovakia_schedule_url", action="append", default=None)
    parser.add_argument("--slovakia_regular_season_end", type=str, default=None)
    parser.add_argument("--slovakia_regular_season_games_per_team", type=int, default=None)
    parser.add_argument("--latvia_calendar_url", action="append", default=None)
    parser.add_argument("--latvia_season_start_year", type=int, default=None)
    parser.add_argument("--wfc_league_organizer_id", type=int, default=None)
    parser.add_argument("--cup_name", type=str, default=None)
    parser.add_argument("--cup_sweden_category_id", type=int, default=None)
    parser.add_argument("--cup_swiss_tournament_ids", type=str, default=None)
    parser.add_argument("--cup_sportswik_league_id", type=int, default=None)
    parser.add_argument("--swiss_sportswik_league_id", type=int, default=None)
    parser.add_argument("--cup_torneopal_category_id", type=int, default=None)
    parser.add_argument("--cup_torneopal_competition_id", type=str, default=None)
    parser.add_argument("--champions_cup_league_organizer_id", type=int, default=None)
    parser.add_argument("--champions_cup_division", choices=["men", "women"], default=None)
    parser.add_argument("--playoff_rounds", type=str, default=None)
    parser.add_argument("--playoff_teams_count", type=int, default=8)
    parser.add_argument("--season", default=None)
    parser.add_argument("--phase", default="regular-season")
    parser.add_argument("--data_dir", default="data")
    parser.add_argument("--content_dir", default="content")
    parser.add_argument("--database_url", default=None)
    parser.add_argument("--skip_scrape", action="store_true")
    parser.add_argument(
        "--events_source",
        choices=["scrape", "db"],
        default="scrape",
        help="db: read this season/phase from the Postgres events table instead of scraping",
    )
    return parser.parse_args()


def main():
    args = parse_args()
    if args.league_config:
        cfg = load_league_config(args.league_config)
        apply_league_config(args, cfg)
    if not args.season:
        raise SystemExit("--season is required (or pass a --league_config that sets it)")
    swiss_game_ids = None
    if args.swiss_game_ids:
        swiss_game_ids = []
        if isinstance(args.swiss_game_ids, list):
            swiss_game_ids = [int(v) for v in args.swiss_game_ids]
        else:
            for part in str(args.swiss_game_ids).split(","):
                part = part.strip()
                if part.isdigit():
                    swiss_game_ids.append(int(part))
    sweden_competition_ids = None
    if args.competition_ids:
        sweden_competition_ids = []
        if isinstance(args.competition_ids, list):
            sweden_competition_ids = [int(v) for v in args.competition_ids]
        else:
            for part in str(args.competition_ids).split(","):
                part = part.strip()
                if part.isdigit():
                    sweden_competition_ids.append(int(part))
    cup_swiss_tournament_ids = None
    if args.cup_swiss_tournament_ids:
        raw_ids = args.cup_swiss_tournament_ids
        parts = raw_ids if isinstance(raw_ids, list) else str(raw_ids).split(",")
        cup_swiss_tournament_ids = [int(part) for part in parts if str(part).strip().isdigit()]
    run_pipeline(
        league_id=args.league_id,
        season=args.season,
        phase=args.phase,
        backend=args.backend,
        competition_id=args.competition_id,
        competition_ids=sweden_competition_ids,
        swiss_game_ids=swiss_game_ids,
        swiss_schedule_urls=args.swiss_schedule_url,
        swiss_league=args.swiss_league,
        swiss_season=args.swiss_season,
        swiss_game_class=args.swiss_game_class,
        swiss_mode=args.swiss_mode,
        swiss_group=args.swiss_group,
        swiss_start_round=args.swiss_start_round,
        czech_schedule_urls=args.czech_schedule_url,
        czech_season_start_year=args.czech_season_start_year,
        finland_schedule_urls=args.finland_schedule_url,
        finland_playoff_start_date=args.finland_playoff_start_date,
        slovakia_schedule_urls=args.slovakia_schedule_url,
        slovakia_regular_season_end=args.slovakia_regular_season_end,
        slovakia_regular_season_games_per_team=args.slovakia_regular_season_games_per_team,
        latvia_calendar_urls=args.latvia_calendar_url,
        latvia_season_start_year=args.latvia_season_start_year,
        wfc_league_organizer_id=args.wfc_league_organizer_id,
        wfc_db_first=bool(getattr(args, "wfc_db_first", False)),
        cup_name=args.cup_name,
        cup_sweden_category_id=args.cup_sweden_category_id,
        cup_swiss_tournament_ids=cup_swiss_tournament_ids,
        cup_sportswik_league_id=args.cup_sportswik_league_id,
        swiss_sportswik_league_id=args.swiss_sportswik_league_id,
        ssl_series=getattr(args, "ssl_series", None),
        cup_torneopal_category_id=args.cup_torneopal_category_id,
        cup_torneopal_competition_id=args.cup_torneopal_competition_id,
        champions_cup_league_organizer_id=args.champions_cup_league_organizer_id,
        champions_cup_division=args.champions_cup_division,
        champions_cup_team_aliases=getattr(args, "champions_cup_team_aliases", None),
        playoff_rounds=args.playoff_rounds,
        playoff_teams_count=args.playoff_teams_count,
        data_dir=args.data_dir,
        content_dir=args.content_dir,
        database_url=args.database_url or os.environ.get("NEON_DATABASE_URL") or os.environ.get("DATABASE_URL"),
        skip_scrape=args.skip_scrape,
        events_source=args.events_source,
    )


if __name__ == "__main__":
    main()
