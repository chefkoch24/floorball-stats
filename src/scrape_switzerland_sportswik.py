"""Swiss Unihockey results from its Sportswik web app (myapp.swissunihockey.ch).

Swiss Unihockey moved its game centre to Sportswik in November 2026. The old
renderengine pages that ``src/scrape_switzerland.py`` read answer 404 since then.

What the web app shows without a login, and what this module reads:
- every game of a league with date, kick-off, arena, spectators and final score,
  including overtime and shootout decisions.

What needs a login and is not read here: the goal and penalty events of a game.

The API behind the web app (api-hub.swissunihockey.ch) answers anonymous requests
only for the web app itself, so the games are read with a headless browser that
opens the league page and asks for the league's games from there, as the page does.

Merging: games before the move keep their stored events (and their old game ids)
in Postgres. A Sportswik game takes the id of the stored game with the same home
and away team; in a Swiss regular season every ordered pairing is played once.
Stored games that already have events are left alone; scheduled ones are replaced
by the Sportswik result. Games without a stored twin keep their Sportswik id.
"""

from __future__ import annotations

import json
import re
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable
from zoneinfo import ZoneInfo

import pandas as pd

from src.scheduled_games import EVENT_SCHEDULED, build_result_game_row, build_scheduled_game_row

APP_URL = "https://myapp.swissunihockey.ch"
API_ROOT = "https://api-hub.swissunihockey.ch/api"
SWISS_TZ = ZoneInfo("Europe/Zurich")
GAME_STATUS_FINISHED = 3
# FinalResultTypeID: 0 regulation, 1 overtime, 2 shootout (same as the IFF feed, src/scrape_wfc.py).
RESULT_TYPE_OVERTIME = 1
RESULT_TYPE_SHOOTOUT = 2
EVENT_TYPES_WITH_DETAIL = {"goal", "penalty", "result"}

FETCH_SCRIPT = """
async (url) => {
  const response = await fetch(url);
  if (!response.ok) { throw new Error(`HTTP ${response.status} for ${url}`); }
  return await response.json();
}
"""


def fetch_league_games(league_id: int, *, timeout_ms: int = 60000) -> list[dict[str, Any]]:
    """All games of a Sportswik league, read from inside the league page of the web app."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(headless=True, channel="chrome")
        except Exception:
            browser = playwright.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.route(
                "**/*",
                lambda route: route.abort()
                if route.request.resource_type in {"image", "media", "font"}
                else route.continue_(),
            )
            page.goto(f"{APP_URL}/league/{league_id}", wait_until="domcontentloaded", timeout=timeout_ms)
            payload = page.evaluate(FETCH_SCRIPT, f"{API_ROOT}/leagueapi/getleaguegames?LeagueID={int(league_id)}")
        finally:
            browser.close()
    if not isinstance(payload, list):
        raise RuntimeError(f"Sportswik league {league_id}: expected a list of games, got {type(payload).__name__}")
    return [game for game in payload if isinstance(game, dict) and game.get("GameID")]


def _parse_int(value: object) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _is_missing(value: object) -> bool:
    # Postgres hands missing CSV values back as the text "NaN".
    return value is None or (isinstance(value, float) and pd.isna(value)) or str(value).strip() in {"", "NaN", "nan", "None"}


def team_key(name: object) -> str:
    """Comparable team name: case, accents, punctuation and spacing ignored."""
    text = unicodedata.normalize("NFKD", str(name or "")).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def _local_kickoff(value: object) -> tuple[str | None, str | None]:
    """Kick-off date and time in Swiss time; the feed sends UTC ISO timestamps."""
    text = str(value or "").strip()
    if not text:
        return None, None
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None, None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    local = moment.astimezone(SWISS_TZ)
    return local.strftime("%Y-%m-%d"), local.strftime("%H:%M")


def _team_name(game: dict[str, Any], side: str) -> str:
    # ClubName is the club ("Zug United"); TeamName is the squad ("L-UPL Men").
    return str(game.get(f"{side}TeamClubName") or game.get(f"{side}TeamDisplayName") or "").strip()


def is_finished(game: dict[str, Any]) -> bool:
    if game.get("Cancelled") or game.get("Postponed") or game.get("HideResult"):
        return False
    return (
        _parse_int(game.get("GameStatusID")) == GAME_STATUS_FINISHED
        and _parse_int(game.get("HomeTeamScore")) is not None
        and _parse_int(game.get("AwayTeamScore")) is not None
    )


def build_game_row(game: dict[str, Any], *, game_id: object | None = None) -> dict[str, Any]:
    """One result row for a finished game, else one scheduled row."""
    game_date, start_time = _local_kickoff(game.get("GameTime"))
    home_team = _team_name(game, "Home")
    away_team = _team_name(game, "Away")
    attendance = _parse_int(game.get("Spectators"))
    row_id = game_id if game_id is not None else game.get("GameID")
    if is_finished(game):
        home_goals = _parse_int(game.get("HomeTeamScore"))
        away_goals = _parse_int(game.get("AwayTeamScore"))
        result_type = _parse_int(game.get("FinalResultTypeID")) or 0
        if result_type == RESULT_TYPE_SHOOTOUT:
            period, suffix = 5, " n.P."
        elif result_type == RESULT_TYPE_OVERTIME:
            period, suffix = 4, " n.V."
        else:
            period, suffix = 3, ""
        row = build_result_game_row(
            game_id=row_id,
            home_team=home_team,
            away_team=away_team,
            game_date=game_date,
            game_start_time=start_time,
            home_goals=home_goals,
            away_goals=away_goals,
            attendance=attendance,
            game_status="Final",
            result_string=f"{home_goals}:{away_goals}{suffix}",
            period=period,
            sortkey=f"{period}-{'00:00' if period == 5 else '20:00' if period == 3 else '10:00'}",
        )
    else:
        status = "Cancelled" if game.get("Cancelled") else "Postponed" if game.get("Postponed") else "Scheduled"
        row = build_scheduled_game_row(
            game_id=row_id,
            home_team=home_team,
            away_team=away_team,
            game_date=game_date,
            game_start_time=start_time,
            attendance=attendance,
            game_status=status,
        )
    row["venue"] = str(game.get("ArenaName") or "").strip() or None
    return row


def _stored_games(stored: pd.DataFrame) -> dict[tuple[str, str], dict[str, Any]]:
    """Stored games by (home, away) key: id, names, date, whether they carry events, and their first row."""
    games: dict[tuple[str, str], dict[str, Any]] = {}
    if stored.empty:
        return games
    for game_id, rows in stored.groupby("game_id", sort=False):
        first = rows.iloc[0]
        key = (team_key(first.get("home_team_name")), team_key(first.get("away_team_name")))
        detailed = bool(rows["event_type"].astype(str).str.lower().isin(EVENT_TYPES_WITH_DETAIL).any())
        games[key] = {
            "game_id": game_id,
            "detailed": detailed,
            "home": first.get("home_team_name"),
            "away": first.get("away_team_name"),
            "date": str(first.get("game_date") or "")[:10],
            "row": first.to_dict(),
        }
    return games


def _find_twin(
    by_pairing: dict[tuple[str, str], dict[str, Any]], home: str, away: str, game_date: str | None
) -> dict[str, Any] | None:
    """The stored game of this pairing.

    Sportswik names the club ("UC Tramelan"), the old pages the squad ("UC Tramelan II"):
    without an exact match, a stored game on the same day whose teams start with the two
    club names counts, if it is the only one.
    """
    home_key, away_key = team_key(home), team_key(away)
    twin = by_pairing.get((home_key, away_key))
    if twin is not None or not game_date:
        return twin
    candidates = [
        game
        for (stored_home, stored_away), game in by_pairing.items()
        if game["date"] == game_date and stored_home.startswith(home_key) and stored_away.startswith(away_key)
    ]
    return candidates[0] if len(candidates) == 1 else None


def fix_end_of_regulation(stored: pd.DataFrame) -> tuple[pd.DataFrame, int]:
    """Move events at exactly 60:00 back into the third period.

    The old Swiss scraper filed every event from minute 60 on as period 4 ("4-00:00"),
    also the penalty or goal at the final whistle of a game decided in regulation. The
    stats engine takes the highest event period as the decision and then scored such a
    game as an overtime win (2:1 points instead of 3:0). Games whose result says
    "n.V." or "n.P." keep their periods.
    """
    if stored.empty or "sortkey" not in stored.columns or "result_string" not in stored.columns:
        return stored, 0
    stored = stored.copy()
    decided_late = (
        stored.groupby("game_id")["result_string"]
        .transform(lambda values: values.astype(str).str.contains(r"n\.V\.|n\.P\.", regex=True).any())
        .astype(bool)
    )
    at_whistle = stored["sortkey"].astype(str).eq("4-00:00") & ~decided_late
    # Postgres hands the columns back as text; the raw CSV is re-read with types later.
    stored["period"] = stored["period"].astype(object)
    stored["sortkey"] = stored["sortkey"].astype(object)
    stored.loc[at_whistle, "period"] = 3
    stored.loc[at_whistle, "sortkey"] = "3-20:00"
    return stored, int(stored.loc[at_whistle, "game_id"].nunique())


def merge_with_stored(
    stored: pd.DataFrame,
    games: Iterable[dict[str, Any]],
    *,
    strict_teams: bool = True,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Stored events plus the Sportswik games they do not cover; see the module docstring.

    Returns the merged rows and a report (kept, updated, added, unknown teams).
    """
    stored, fixed_games = fix_end_of_regulation(stored if stored is not None else pd.DataFrame())
    by_pairing = _stored_games(stored)
    stored_teams = {team_key(name): name for pairing in by_pairing.values() for name in (pairing["home"], pairing["away"])}
    report: dict[str, Any] = {"kept": 0, "updated": 0, "added": 0, "unknown_teams": set(), "fixed_whistle": fixed_games}
    replace_ids: set[str] = set()
    new_rows: list[dict[str, Any]] = []
    for game in games:
        home, away = _team_name(game, "Home"), _team_name(game, "Away")
        if not home or not away:
            continue
        twin = _find_twin(by_pairing, home, away, _local_kickoff(game.get("GameTime"))[0])
        if twin is None:
            if stored_teams and strict_teams:
                report["unknown_teams"].update(name for name in (home, away) if team_key(name) not in stored_teams)
            new_rows.append(build_game_row(game))
            report["added"] += 1
            continue
        if twin["detailed"]:
            report["kept"] += 1
            continue
        row = build_game_row(game, game_id=twin["game_id"])
        # Keep the stored spelling so team pages and history stay on one name.
        row["home_team_name"], row["away_team_name"] = twin["home"], twin["away"]
        # Fields only the stored row knows (cup round, competition, venue address) carry over.
        for column, value in twin["row"].items():
            if row.get(column) is None and not _is_missing(value):
                row[column] = value
        new_rows.append(row)
        replace_ids.add(str(twin["game_id"]))
        report["updated"] += 1
    if replace_ids and not stored.empty:
        stored = stored[~stored["game_id"].astype(str).isin(replace_ids)]
    merged = pd.concat([stored, pd.DataFrame(new_rows)], ignore_index=True) if new_rows else stored
    report["unknown_teams"] = sorted(report["unknown_teams"])
    return merged, report


def scrape_league(
    league_id: int,
    output_path: str,
    *,
    stored: pd.DataFrame | None = None,
    games: list[dict[str, Any]] | None = None,
    cup: bool = False,
) -> pd.DataFrame:
    """Write the raw event CSV for one Swiss league or cup: stored events merged with Sportswik results.

    A cup gets new teams with every round, so unknown teams only stop a league.
    """
    games = games if games is not None else fetch_league_games(league_id)
    if not cup:
        # Playoff games carry their stage; they belong to the playoffs pipeline, not the table.
        games = [game for game in games if not str(game.get("LeaguePlayoffStage") or "").strip()]
    merged, report = merge_with_stored(stored if stored is not None else pd.DataFrame(), games, strict_teams=not cup)
    print(
        f"sportswik league {league_id}: {len(games)} games, kept {report['kept']} with events, "
        f"updated {report['updated']}, added {report['added']}, final-whistle events fixed in {report['fixed_whistle']}"
    )
    if report["unknown_teams"]:
        # A new spelling would split a club into two teams; stop instead of publishing that.
        raise ValueError(f"Sportswik league {league_id}: teams not in the stored season: {report['unknown_teams']}")
    if merged.empty:
        raise ValueError(f"Sportswik league {league_id}: no games")
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    merged.to_csv(out, index=False)
    return merged


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Dump the games of a Sportswik league as JSON.")
    parser.add_argument("--league_id", type=int, required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args()
    games = fetch_league_games(args.league_id)
    Path(args.output).write_text(json.dumps(games, ensure_ascii=False), encoding="utf-8")
    print(f"{len(games)} games -> {args.output}")


if __name__ == "__main__":
    main()
