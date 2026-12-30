"""Different players who share one name.

A player's identity (``player_uid``, and with it the address of the player page) comes from the
name alone. ``config/player_namesakes.json`` lists the names that belong to several people and
says which teams each of them plays for:

- The identity without ``id`` keeps the uid of the plain name, so its page address stays. It also
  gets every team that is not listed.
- Every other identity has an ``id`` and gets a uid from the name plus that ``id``.

``stored_splits`` holds the numbers for rows stored before the name was listed. Seasons without a
working lineup source keep their stored rows, so a merged row would never come apart by itself.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

import pandas as pd

from src.utils import generate_player_uid, normalize_slug_fragment

NAMESAKES_PATH = Path(__file__).resolve().parents[1] / "config" / "player_namesakes.json"
SPLIT_COLUMNS = ("games", "goals", "assists", "points", "pim", "penalties")


@lru_cache(maxsize=1)
def load_namesakes() -> dict[str, dict]:
    """Name key -> entry of the config file."""
    entries = json.loads(NAMESAKES_PATH.read_text(encoding="utf-8"))
    return {normalize_slug_fragment(entry["player"]): entry for entry in entries}


def _entry(player: object) -> dict | None:
    return load_namesakes().get(normalize_slug_fragment(str(player or "")))


def _team_keys(team: object) -> list[str]:
    return [normalize_slug_fragment(part) for part in str(team or "").split(" / ") if part.strip()]


def _identity_ids(entry: dict, team: object) -> list[str | None]:
    """The ``id`` per team of a "A / B" label; None for a team that is not listed."""
    by_team = {
        normalize_slug_fragment(name): identity.get("id", "")
        for identity in entry["identities"]
        for name in identity["teams"]
    }
    return [by_team.get(key) for key in _team_keys(team)]


def namesake_uid(player: object, team: object) -> str | None:
    """The uid of a listed name for this team, None if the name is not listed."""
    entry = _entry(player)
    if entry is None:
        return None
    ids = set(_identity_ids(entry, team)) - {None}
    # Several identities in one label is a merged row (split_stored_rows); it stays with the plain name.
    identity = ids.pop() if len(ids) == 1 else ""
    parts = [normalize_slug_fragment(entry["player"]), *([identity] if identity else [])]
    return generate_player_uid("player", *parts)


def unlisted_teams(rows: pd.DataFrame) -> list[str]:
    """"Name (Team)" for listed names with a team nobody assigned yet, e.g. after a transfer."""
    if rows.empty:
        return []
    return sorted(
        {
            f"{player} ({team})"
            for player, team in rows[["player", "team"]].itertuples(index=False, name=None)
            if (entry := _entry(player)) and None in _identity_ids(entry, team)
        }
    )


def split_stored_rows(stored: pd.DataFrame) -> pd.DataFrame:
    """Give stored rows of listed names the right uid and take merged rows apart.

    A merged row is only split when the listed numbers add up to it; otherwise it stays as it is.
    """
    if stored.empty or not {"player", "team", "season", "phase"}.issubset(stored.columns):
        return stored
    listed = stored["player"].map(lambda name: _entry(name) is not None)
    if not listed.any():
        return stored
    rows: list[dict] = []
    split_groups: set[tuple[str, str]] = set()
    for row in stored[listed].to_dict("records"):
        entry = _entry(row["player"])
        if len(set(_identity_ids(entry, row["team"])) - {None}) < 2:
            rows.append({**row, "player_uid": namesake_uid(row["player"], row["team"])})
            continue
        label = f"{row['player']}, {row['season']} {row['phase']}"
        parts = [
            {**part, "points": part["goals"] + part["assists"], "penalties": part["pim"] // 2}
            for part in entry.get("stored_splits", [])
            if part["season"] == row["season"] and part["phase"] == row["phase"]
        ]
        if not parts or any(sum(part[c] for part in parts) != int(row[c] or 0) for c in SPLIT_COLUMNS):
            print(f"  [WARN] namesakes: no matching stored_splits for {label}; the row stays merged.")
            rows.append(row)
            continue
        rows += [{**row, **part, "player_uid": namesake_uid(row["player"], part["team"])} for part in parts]
        split_groups.add((row["season"], row["phase"]))
    result = pd.concat([stored[~listed], pd.DataFrame(rows, columns=stored.columns)], ignore_index=True)
    for season, phase in split_groups:
        group = result[(result["season"] == season) & (result["phase"] == phase)]
        ranked = group.sort_values(["points", "goals", "assists", "player"], ascending=[False, False, False, True])
        result.loc[ranked.index, "rank"] = range(1, len(ranked) + 1)
    return result
