"""Men's national-team results outside the world championship pages, for the WFC power ranking.

The WFC hub only carries its own tournament, about seven games per team, which is too
little for a fair Elo rating. This module keeps every men's A-team game the IFF app has
since 2021 (earlier world championships, qualifiers, World Games, Euro Floorball Tour,
continental cups and friendlies) in ``data/national-team-games.csv``. The insights plugin
runs them through the same Elo chain ahead of the world championship games.

Refresh with ``make refresh-national-team-history`` (needs the IFF tokens from .env).
"""

from __future__ import annotations

import csv
import re
from dataclasses import dataclass
from pathlib import Path

HISTORY_FILE = Path(__file__).resolve().parents[1] / "data" / "national-team-games.csv"
FIELDS = ["date", "organizer_id", "event", "game_id", "home", "away", "home_goals", "away_goals", "decision"]

# IFF LeagueOrganizerIDs of men's national-team events (club events such as the Champions Cup
# are left out). The world championships with their own pages (wfc-2024: 187, wfc-2026: 217)
# come from the site content instead. Found by scanning the IDs; extend when new events appear.
EVENTS = {
    29: "Euro Floorball Tour 2022",
    53: "WFC 2022",
    73: "World Games 2022",
    91: "WFC 2020",
    105: "Friendly", 106: "Nord Sea Tournament 2023", 108: "Euroville Cup 2023",
    115: "SEA Games 2023", 129: "4-Nations Tournament 2023", 130: "EuroPower 2023",
    131: "Nordic Challenge 2023", 134: "Nations Cup 2023", 136: "Africa Floorball Cup 2023",
    137: "AOFC Cup 2023", 149: "WFCQ 2024 EUR1", 150: "WFCQ 2024 EUR2", 151: "WFCQ 2024 AOFC",
    152: "WFCQ 2024 AMER", 154: "WFCQ 2024 EUR3", 158: "EuroPower 2023", 159: "Friendly",
    174: "Friendly", 175: "Tri-Nations 2024", 176: "Friendly", 190: "Euro Floorball Tour 2024",
    197: "Nations Tournament 2024", 200: "Friendly", 204: "6 Nations Challenge 2024",
    205: "EuroPower 2024", 214: "Tri-Nation Friendly 2024", 228: "Africa Cup 2024",
    231: "Friendly", 233: "Friendly", 237: "Friendly", 238: "AOFC Cup 2025", 242: "Friendly",
    244: "Euro Floorball Cup 2025", 246: "Africa Cup 2025", 249: "Friendly",
    250: "WFCQ 2026 EUR1", 251: "WFCQ 2026 EUR2", 252: "WFCQ 2026 EUR3", 253: "WFCQ 2026 AOFC",
    262: "WFCQ 2026 AMER", 263: "EuroPower 2025", 265: "Friendly", 267: "Friendly",
    271: "SEA Games 2025",
}
SENIOR_TEAM = "Men"
# Mixed events also list clubs, named with their country code: "Slevik IBK (NOR)".
CLUB_TEAM = re.compile(r"\([A-Z]{3}\)$")


# World championships and the World Games count fully; qualifiers, regional cups and friendlies
# move a rating by half as much. Regional pools (Asia, Africa) mostly play among themselves,
# and their lopsided results would otherwise lift their best team close to the world's top.
MINOR_EVENT_WEIGHT = 0.5


# Nobody starts at an equal 1500: the chain begins with the final standing of the WFC 2020
# (played December 2021 in Helsinki, the first event in the data), read off its placement games.
# Places 1-8 were the A tree (groups A and B), 9-16 the B tree. Each place is worth SEED_STEP
# points, from SEED_TOP for the champion down; a nation that was not there starts at
# SEED_UNKNOWN, below the 16th place.
WFC_2020_STANDING = [
    "Sweden", "Finland", "Czechia", "Switzerland", "Latvia", "Norway", "Slovakia", "Estonia",
    "Germany", "Denmark", "Poland", "Canada", "Thailand", "Philippines", "USA", "Singapore",
]
SEED_TOP = 1750.0
SEED_STEP = 30.0
SEED_UNKNOWN = SEED_TOP - SEED_STEP * len(WFC_2020_STANDING)


# National teams change slowly, so each new year pulls ratings only 10% towards 1500 (the club
# leagues use 25%). With more, a B-tree team climbs back towards the A tree every winter
# without beating anybody.
SEASON_REGRESSION = 0.1


def seed_ratings() -> dict[str, float]:
    return {team: SEED_TOP - SEED_STEP * place for place, team in enumerate(WFC_2020_STANDING)}


def event_weight(event: str) -> float:
    return 1.0 if event.startswith(("WFC 20", "World Games")) else MINOR_EVENT_WEIGHT


@dataclass(frozen=True)
class HistoryGame:
    date: str
    event: str
    game_id: str
    home: str
    away: str
    home_goals: int
    away_goals: int
    decision: str  # REG, OT or PS


def among_wfc_nations(history: list["HistoryGame"], wfc_teams: set[str]) -> list["HistoryGame"]:
    """Only games between two teams that played a world championship (here or on a WFC page).

    Blowouts against nations far below that level (Laos, Benin, ...) would hand their opponents
    free rating points, and every new minnow would bring fresh points into the pool.
    """
    field = set(wfc_teams) | {team for game in history if game.event.startswith("WFC ") for team in (game.home, game.away)}
    return [game for game in history if game.home in field and game.away in field]


def rows_from_api_games(games: list[dict], organizer_id: int, event: str) -> list[dict]:
    """Played senior men's games of one event as CSV rows."""
    from src import scrape_wfc as w

    rows = []
    for game in games:
        if str(game.get("HomeTeamTeamName") or "").strip() != SENIOR_TEAM or str(game.get("AwayTeamTeamName") or "").strip() != SENIOR_TEAM:
            continue
        if game.get("Cancelled") or game.get("Postponed") or game.get("Interrupted"):
            continue
        home_goals, away_goals = w._game_scores(game)
        date, _ = w._parse_game_time(game.get("GameTime"))
        home = w._normalize_team_name(game.get("HomeTeamClubName"))
        away = w._normalize_team_name(game.get("AwayTeamClubName"))
        if home_goals is None or away_goals is None or not date or not home or not away or CLUB_TEAM.search(home) or CLUB_TEAM.search(away):
            continue
        rows.append({
            "date": date,
            "organizer_id": organizer_id,
            "event": event,
            "game_id": f"iff-{game.get('GameID')}",
            "home": home,
            "away": away,
            "home_goals": home_goals,
            "away_goals": away_goals,
            "decision": (w._result_suffix(game).strip() or "REG"),
        })
    return rows


def fetch(path: Path = HISTORY_FILE) -> int:
    """Download all EVENTS and write the CSV. Returns the number of games."""
    from src import scrape_wfc as w

    auth = w._load_auth_from_env()
    if auth is None:
        raise SystemExit("IFF_API_ACCESS_TOKEN / IFF_API_REFRESH_TOKEN missing")
    rows = []
    for organizer_id, event in EVENTS.items():
        games = w.fetch_previous_league_organizer_games(organizer_id, auth=auth)
        rows.extend(rows_from_api_games(games, organizer_id, event))
    rows.sort(key=lambda row: (row["date"], row["game_id"]))
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    return len(rows)


def load(path: Path = HISTORY_FILE) -> list[HistoryGame]:
    if not path.is_file():
        return []
    with path.open(encoding="utf-8") as handle:
        return [
            HistoryGame(
                date=row["date"], event=row["event"], game_id=row["game_id"], home=row["home"], away=row["away"],
                home_goals=int(row["home_goals"]), away_goals=int(row["away_goals"]), decision=row["decision"] or "REG",
            )
            for row in csv.DictReader(handle)
        ]


if __name__ == "__main__":
    print(f"{fetch()} games written to {HISTORY_FILE}")
