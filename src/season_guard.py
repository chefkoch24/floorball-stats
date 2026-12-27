"""Keep games of another season out of a season's data.

Some sources have one address that always shows the current season (fliiga.com
does). A run of an old season config would then store the new schedule under the
old season key and overwrite the finished games. Every write checks the game
dates against the season label first.
"""
from __future__ import annotations

import re
from datetime import date
from typing import Any, Iterable

import pandas as pd

from src.competitions import is_cup_phase

_SEASON_YEARS = re.compile(r"(?:^|-)(\d{2})-(\d{2})$")


class ForeignSeasonError(ValueError):
    """The data holds games that were not played in the requested season."""


def season_window(season: Any, phase: Any = None) -> tuple[date, date] | None:
    """First and last possible game day of ``fi-25-26``: 1 July to 30 June.

    Early cup rounds are played from May on (Swiss Cup), so a cup starts on 1 May.
    Tournament labels without two season years (``wfc-2026``) have no window.
    """
    match = _SEASON_YEARS.search(str(season or "").strip())
    if not match:
        return None
    start_year, end_year = (2000 + int(part) for part in match.groups())
    if end_year != start_year + 1:
        return None
    return date(start_year, 5 if is_cup_phase(phase) else 7, 1), date(end_year, 6, 30)


def assert_games_in_season(game_dates: Iterable[Any], season: Any, phase: Any = None) -> None:
    """Raise ``ForeignSeasonError`` if a dated game lies outside the season. Games without a date pass."""
    window = season_window(season, phase)
    if window is None:
        return
    parsed = pd.to_datetime(pd.Series(list(game_dates), dtype="object"), errors="coerce", format="%Y-%m-%d")
    days = sorted({value.date() for value in parsed.dropna()})
    foreign = [day for day in days if not window[0] <= day <= window[1]]
    if foreign:
        raise ForeignSeasonError(
            f"{season} {phase or ''}".strip()
            + f": {len(foreign)} of {len(days)} game days are outside the season ({window[0]} to {window[1]}), "
            f"found {foreign[0]} to {foreign[-1]}. The source probably shows another season; nothing was stored."
        )
