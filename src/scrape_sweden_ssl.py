"""Swedish results from the public JSON API of ssl.se, the Svenska Superligan site.

The federation's StatsAppApi (api.innebandy.se) answers 503 since November 2026, and
its successor stats.innebandy.se signs every request after a Cloudflare Turnstile check.
ssl.se runs its own API without either, which its pages read directly:

- ``/api/sports-v2/game-schedule``: every game of a series (SSL Herr, SSL Dam, the
  Svenska Cupen rounds with SSL clubs) with kick-off, arena, score and the overtime and
  shootout flags.
- ``/api/sports-v2/game-info/<uuid>``: per game the ``extId``, which is the game id of
  the federation system and so the ``game_id`` our stored games already use.

There are no goal or penalty events for finished games, so new games get a result row.

``/api/statistics-v2/stats-info/players_summary`` has the season totals per player (games, goals,
assists, penalty minutes). ``src/build_player_stats_postgres.py`` builds the player stats from
them (``fetch_player_totals``), because the stored goal events stop in November 2026.

Merging: stored games with goal or penalty events stay as they are. A stored game
without them (a scheduled row) is replaced by the ssl.se result under its id, with the
stored team names. Games not stored yet are added under their ``extId``.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Iterable

import pandas as pd
import requests

from src.scheduled_games import build_result_game_row, build_scheduled_game_row
from src.scrape_switzerland_sportswik import EVENT_TYPES_WITH_DETAIL, _is_missing, team_key

API_ROOT = "https://www.ssl.se/api"
USER_AGENT = "floorball-stats/1.0 (+https://stats.floorballconnect.com)"
STATE_FINISHED = "post-game"
EXT_ID_CACHE = Path(".cache/ssl/ext_ids.json")
# Season totals must cover this share of the goals in the finished games. A few goals belong to
# no player (970 of 975 were covered on 2026-12-27); far fewer means an incomplete answer.
MIN_GOAL_COVERAGE = 0.9
# Players ssl.se spells differently than the federation data stored so far, by team and name.
# Player pages hang on the name, so a second spelling would give a player a second page.
PLAYER_NAME_ALIASES = {
    ("ibf falun", "Emil Johansson"): "Emil Hallqvist Johansson",
    ("ibf falun", "Karl Bending"): "Karl Bending-Sörling",
    ("fbc kalmarsund", "Michal Dodovic"): "Michal Dudovic",
    ("ibk lund", "Mathias Mortenssen"): "Mathias Mortensen",
    ("ibk lund", "Fiona Semler"): "Fiona Stemmler",
    ("ibk lockerud mariestad", "Fannie Söderström"): "Fannie Granath",
}


def _get_json(session: requests.Session, path: str, **params: Any) -> Any:
    response = session.get(f"{API_ROOT}/{path}", params=params or None, timeout=30)
    response.raise_for_status()
    return response.json()


def _fetch_schedule(
    session: requests.Session, *, season_uuid: str, series_uuid: str, game_type_uuid: str
) -> list[dict[str, Any]]:
    payload = _get_json(
        session,
        "sports-v2/game-schedule",
        seasonUuid=season_uuid,
        seriesUuid=series_uuid,
        gameTypeUuid=game_type_uuid,
        gamePlace="all",
        played="all",
    )
    return [game for game in (payload or {}).get("gameInfo", []) if isinstance(game, dict) and game.get("uuid")]


def fetch_series_games(
    *,
    season_uuid: str,
    series_uuid: str,
    game_type_uuid: str,
    session: requests.Session | None = None,
    cache_path: Path = EXT_ID_CACHE,
    pause_seconds: float = 0.15,
) -> list[dict[str, Any]]:
    """All games of one ssl.se series and game type, each with its federation ``extId``.

    The extId of a game never changes, so it is cached and asked for once per game.
    """
    session = session or requests.Session()
    session.headers.setdefault("User-Agent", USER_AGENT)
    games = _fetch_schedule(
        session, season_uuid=season_uuid, series_uuid=series_uuid, game_type_uuid=game_type_uuid
    )
    cache: dict[str, Any] = json.loads(cache_path.read_text()) if cache_path.exists() else {}
    for game in games:
        uuid = game["uuid"]
        if not cache.get(uuid):
            info = _get_json(session, f"sports-v2/game-info/{uuid}")
            cache[uuid] = ((info or {}).get("gameInfo") or {}).get("extId")
            time.sleep(pause_seconds)
        game["extId"] = cache.get(uuid)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(cache, indent=0, sort_keys=True))
    return games


def _parse_int(value: object) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _game_id(game: dict[str, Any]) -> object:
    ext_id = _parse_int(game.get("extId"))
    return ext_id if ext_id is not None else game.get("uuid")


def _team_name(game: dict[str, Any], side: str) -> str:
    names = (game.get(f"{side}TeamInfo") or {}).get("names") or {}
    return str(names.get("long") or names.get("full") or names.get("short") or "").strip()


def _team_aliases(game: dict[str, Any], side: str) -> set[str]:
    names = (game.get(f"{side}TeamInfo") or {}).get("names") or {}
    return {team_key(names.get(key)) for key in ("full", "long", "short", "fullSite", "longSite") if names.get(key)}


def _kickoff(game: dict[str, Any]) -> tuple[str | None, str | None]:
    # startDateTime is Swedish local time ("2026-09-18 19:00:00"); rawStartDateTime is UTC.
    text = str(game.get("startDateTime") or "").strip()
    if len(text) < 16:
        return (text[:10] or None), None
    return text[:10], text[11:16]


def is_finished(game: dict[str, Any]) -> bool:
    return (
        game.get("state") == STATE_FINISHED
        and _parse_int((game.get("homeTeamInfo") or {}).get("score")) is not None
        and _parse_int((game.get("awayTeamInfo") or {}).get("score")) is not None
    )


def build_game_row(game: dict[str, Any], *, home: str | None = None, away: str | None = None) -> dict[str, Any]:
    """One result row for a finished game, else one scheduled row.

    The ssl.se score includes the deciding shootout goal, as the stored federation data does.
    """
    game_date, start_time = _kickoff(game)
    home_team = home or _team_name(game, "home")
    away_team = away or _team_name(game, "away")
    if is_finished(game):
        home_goals = _parse_int(game["homeTeamInfo"]["score"])
        away_goals = _parse_int(game["awayTeamInfo"]["score"])
        if game.get("shootout"):
            period, suffix, sortkey = 5, " (penalty shootout)", "5-00:00"
        elif game.get("overtime"):
            period, suffix, sortkey = 4, " (overtime)", "4-10:00"
        else:
            period, suffix, sortkey = 3, "", "3-20:00"
        row = build_result_game_row(
            game_id=_game_id(game),
            home_team=home_team,
            away_team=away_team,
            game_date=game_date,
            game_start_time=start_time,
            home_goals=home_goals,
            away_goals=away_goals,
            game_status="Final",
            result_string=f"{home_goals}-{away_goals}{suffix}",
            period=period,
            sortkey=sortkey,
        )
    else:
        row = build_scheduled_game_row(
            game_id=_game_id(game),
            home_team=home_team,
            away_team=away_team,
            game_date=game_date,
            game_start_time=start_time,
            game_status="Scheduled",
        )
    row["venue"] = str((game.get("venueInfo") or {}).get("name") or "").strip() or None
    return row


def merge_with_stored(
    stored: pd.DataFrame,
    games: Iterable[dict[str, Any]],
    *,
    strict_teams: bool = True,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Stored events plus the ssl.se games they do not cover; see the module docstring."""
    stored = stored if stored is not None else pd.DataFrame()
    by_id: dict[str, dict[str, Any]] = {}
    stored_names: dict[str, str] = {}
    if not stored.empty:
        for game_id, rows in stored.groupby(stored["game_id"].astype(str), sort=False):
            first = rows.iloc[0]
            by_id[game_id] = {
                "detailed": bool(rows["event_type"].astype(str).str.lower().isin(EVENT_TYPES_WITH_DETAIL).any()),
                "home": first.get("home_team_name"),
                "away": first.get("away_team_name"),
                "row": first.to_dict(),
            }
            for name in (first.get("home_team_name"), first.get("away_team_name")):
                if not _is_missing(name):
                    stored_names[team_key(name)] = name

    def stored_spelling(game: dict[str, Any], side: str) -> str | None:
        for alias in _team_aliases(game, side):
            if alias in stored_names:
                return stored_names[alias]
        return None

    report: dict[str, Any] = {"kept": 0, "updated": 0, "added": 0, "unknown_teams": set()}
    replace_ids: set[str] = set()
    new_rows: list[dict[str, Any]] = []
    for game in games:
        twin = by_id.get(str(_game_id(game)))
        if twin is None:
            home, away = stored_spelling(game, "home"), stored_spelling(game, "away")
            if stored_names and strict_teams:
                report["unknown_teams"].update(
                    _team_name(game, side) for side, name in (("home", home), ("away", away)) if name is None
                )
            new_rows.append(build_game_row(game, home=home, away=away))
            report["added"] += 1
            continue
        if twin["detailed"]:
            report["kept"] += 1
            continue
        row = build_game_row(game, home=twin["home"], away=twin["away"])
        row["game_id"] = twin["row"].get("game_id", row["game_id"])
        # Fields only the stored row knows (cup round, competition) carry over.
        for column, value in twin["row"].items():
            if row.get(column) is None and not _is_missing(value):
                row[column] = value
        new_rows.append(row)
        replace_ids.add(str(_game_id(game)))
        report["updated"] += 1
    if replace_ids and not stored.empty:
        stored = stored[~stored["game_id"].astype(str).isin(replace_ids)]
    merged = pd.concat([stored, pd.DataFrame(new_rows)], ignore_index=True) if new_rows else stored
    report["unknown_teams"] = sorted(report["unknown_teams"])
    return merged, report


def scrape_series(
    output_path: str,
    *,
    season_uuid: str,
    series_uuid: str,
    game_type_uuid: str,
    stored: pd.DataFrame | None = None,
    games: list[dict[str, Any]] | None = None,
    cup: bool = False,
    season_start: str | None = None,
) -> pd.DataFrame:
    """Write the raw event CSV for one Swedish league or cup: stored events merged with ssl.se results.

    A cup gets new teams with every round, so unknown teams only stop a league. ``season_start``
    (YYYY-MM-DD) drops games filed under the wrong season: the 2026/27 women's cup lists a
    Division 2 game from 2017.
    """
    if games is None:
        games = fetch_series_games(season_uuid=season_uuid, series_uuid=series_uuid, game_type_uuid=game_type_uuid)
    if season_start:
        games = [game for game in games if (_kickoff(game)[0] or "") >= season_start]
    merged, report = merge_with_stored(stored if stored is not None else pd.DataFrame(), games, strict_teams=not cup)
    print(
        f"ssl.se series {series_uuid}: {len(games)} games, kept {report['kept']} with events, "
        f"updated {report['updated']}, added {report['added']}"
    )
    if report["unknown_teams"]:
        # A new spelling would split a club into two teams; stop instead of publishing that.
        raise ValueError(f"ssl.se series {series_uuid}: teams not in the stored season: {report['unknown_teams']}")
    if merged.empty:
        raise ValueError(f"ssl.se series {series_uuid}: no games")
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    merged.to_csv(out, index=False)
    return merged


def player_total_rows(
    stats: Iterable[dict[str, Any]], games: Iterable[dict[str, Any]], stored_teams: Iterable[str]
) -> list[dict[str, Any]]:
    """Season totals of ssl.se as player-stat records, with the stored team and player names.

    Raises if a team is unknown or the totals miss too many goals of the finished games, so the
    caller keeps its stored rows instead of publishing half a ranking.
    """
    stored_by_key = {team_key(name): name for name in stored_teams if not _is_missing(name)}

    def stored_team(ssl_name: str) -> str | None:
        """ssl.se shortens some names: "Täby FC" is stored as "Täby FC IBK"."""
        key = team_key(ssl_name)
        if key in stored_by_key:
            return stored_by_key[key]
        longer = [name for stored_key, name in stored_by_key.items() if key and stored_key.startswith(f"{key} ")]
        return longer[0] if len(longer) == 1 else None

    rows: list[dict[str, Any]] = []
    unknown_teams: set[str] = set()
    for entry in stats:
        info = entry.get("info") or {}
        player = " ".join(str(info.get("fullName") or "").split())
        if not player:
            continue
        ssl_name = str((info.get("team") or {}).get("name") or "").strip()
        team = stored_team(ssl_name)
        if not team:
            unknown_teams.add(ssl_name)
            continue
        goals, assists, pim = (_parse_int(entry.get(key)) or 0 for key in ("G", "A", "PIM"))
        rows.append(
            {
                "player": PLAYER_NAME_ALIASES.get((team_key(ssl_name), player), player),
                "team": team,
                "games": _parse_int(entry.get("GP")) or 0,
                "goals": goals,
                "assists": assists,
                "points": goals + assists,
                "pim": pim,
                "penalties": pim // 2,
                "source_player_id": "",
                "source_person_id": "",
            }
        )
    if unknown_teams:
        raise ValueError(f"ssl.se player totals: teams not in the stored season: {sorted(unknown_teams)}")
    scored = sum(
        _parse_int(game[f"{side}TeamInfo"]["score"]) or 0
        for game in games if is_finished(game) for side in ("home", "away")
    )
    covered = sum(row["goals"] for row in rows)
    if not rows or covered < MIN_GOAL_COVERAGE * scored:
        raise ValueError(f"ssl.se player totals: {covered} goals for {scored} in the finished games")
    return rows


def fetch_player_totals(
    *,
    season_uuid: str,
    series_uuid: str,
    game_type_uuid: str,
    stored_teams: Iterable[str],
    session: requests.Session | None = None,
) -> list[dict[str, Any]]:
    """Season totals of every player in one ssl.se series and game type; see ``player_total_rows``."""
    session = session or requests.Session()
    session.headers.setdefault("User-Agent", USER_AGENT)
    games = _fetch_schedule(
        session, season_uuid=season_uuid, series_uuid=series_uuid, game_type_uuid=game_type_uuid
    )
    # The statistics hang on one id for season + series + game type, which every game carries.
    ssgt_uuids = {game["ssgtUuid"] for game in games if game.get("ssgtUuid")}
    if len(ssgt_uuids) != 1:
        raise ValueError(f"ssl.se series {series_uuid}: expected one ssgtUuid, got {sorted(ssgt_uuids)}")
    payload = _get_json(
        session,
        "statistics-v2/stats-info/players_summary",
        ssgtUuid=ssgt_uuids.pop(),
        count=2000,
        provider="ibis",
    )
    table = payload[0] if isinstance(payload, list) and payload else payload
    return player_total_rows((table or {}).get("stats") or [], games, stored_teams)
