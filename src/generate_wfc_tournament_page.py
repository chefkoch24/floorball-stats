from __future__ import annotations

import argparse
import html
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from plugins.kickoff_time import kickoff_label, tournament_kickoff_parts
from pelicanconf import national_flag


ROUND_LABELS = {
    "Play-Off 1": "Qualification 1",
    "Play-Off 2": "Qualification 2",
    "Play-Off 3": "Qualification 3",
    "Play-Off 4": "Qualification 4",
    "5th-8th:1": "5th-8th Semifinal 1",
    "5th-8th:2": "5th-8th Semifinal 2",
    "9th-12th:1": "9th-12th Semifinal 1",
    "9th-12th:2": "9th-12th Semifinal 2",
    "13th-16th:1": "13th-16th Semifinal 1",
    "13th-16th:2": "13th-16th Semifinal 2",
}
GROUP_LABELS = ["Group A", "Group B", "Group C", "Group D"]
# Games that decide a final place: "Final" (1st and 2nd) and "3rd place" ... "15th place".
PLACEMENT_ROUND_RE = re.compile(r"^(?:final|(?P<place>\d+)(?:st|nd|rd|th)\s+place)$", re.IGNORECASE)


@dataclass
class TeamRow:
    title: str
    slug: str
    team: str
    games: str
    points: str
    goals: str
    goals_against: str
    goal_difference: str
    rank: int
    group: str


@dataclass
class GameRow:
    title: str
    slug: str
    home_team: str
    away_team: str
    home_goals: str
    away_goals: str
    date: str
    start_time: str
    group: str
    round_label: str
    result_string: str
    ingame_status: str
    home_ot_goals: str
    away_ot_goals: str
    home_ps_goals: str
    away_ps_goals: str
    season: str = "wfc-2024"
    game_state: str = ""


def _parse_metadata(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        values[key.strip()] = value.strip()
    return values


def _strip_men(value: str) -> str:
    return (value or "").replace(" Men", "").strip()


def _load_team_rows(directory: Path) -> list[TeamRow]:
    rows: list[TeamRow] = []
    for path in sorted(directory.glob("*.md")):
        meta = _parse_metadata(path)
        rows.append(
            TeamRow(
                title=meta.get("Title", ""),
                slug=meta.get("Slug", ""),
                team=_strip_men(meta.get("team", meta.get("Title", ""))),
                games=meta.get("games", "–"),
                points=meta.get("points", "–"),
                goals=meta.get("goals", "–"),
                goals_against=meta.get("goals_against", "–"),
                goal_difference=meta.get("goal_difference", "–"),
                rank=int(meta.get("rank", "999") or 999),
                group=meta.get("tournament_group", ""),
            )
        )
    return rows


def _load_game_rows(directory: Path, *, group_key: str, round_key: str, season: str = "wfc-2024") -> list[GameRow]:
    rows: list[GameRow] = []
    if not directory.exists():
        return rows
    for path in sorted(directory.glob("*.md")):
        meta = _parse_metadata(path)
        rows.append(
            GameRow(
                title=meta.get("Title", ""),
                slug=meta.get("Slug", ""),
                home_team=_strip_men(meta.get("home_team", "")),
                away_team=_strip_men(meta.get("away_team", "")),
                home_goals=meta.get("home_goals", "–"),
                away_goals=meta.get("away_goals", "–"),
                date=meta.get("Date", ""),
                start_time=meta.get("start_time", "–"),
                group=meta.get(group_key, ""),
                round_label=meta.get(round_key, ""),
                result_string=meta.get("result_string", ""),
                ingame_status=meta.get("ingame_status", ""),
                home_ot_goals=meta.get("home_ot_goals", "0"),
                away_ot_goals=meta.get("away_ot_goals", "0"),
                home_ps_goals=meta.get("home_penalty_shootout_goals", "0"),
                away_ps_goals=meta.get("away_penalty_shootout_goals", "0"),
                season=season,
                game_state=meta.get("game_state", ""),
            )
        )
    return rows


def _to_int(value: str) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return 0


def _to_int_optional(value: str) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None



def _scheduled_team_rows(teams: list[TeamRow], regular_games: list[GameRow]) -> list[TeamRow]:
    """Before the first result the pipeline writes no team pages; list each group's teams from the schedule."""
    groups_with_tables = {team.group for team in teams}
    placeholders: dict[tuple[str, str], TeamRow] = {}
    for game in regular_games:
        if not game.group or game.group in groups_with_tables:
            continue
        for name in (game.home_team, game.away_team):
            if name and (game.group, name) not in placeholders:
                placeholders[(game.group, name)] = TeamRow(
                    title=name, slug="", team=name, games="0", points="0", goals="0",
                    goals_against="0", goal_difference="0", rank=999, group=game.group,
                )
    ordered = sorted(placeholders.values(), key=lambda team: (team.group, team.team))
    return teams + ordered


def _flag_html(team: str, season: str, *, margin: bool = True) -> str:
    flag = national_flag(team, f"{season}-regular-season")
    if not flag:
        return ""
    spacing = "margin-right:6px;" if margin else "flex:none;"
    return (
        f'<img src="/{html.escape(flag)}" alt="" width="20" height="13" loading="lazy" '
        f'style="display:inline-block;vertical-align:-2px;{spacing}border-radius:2px;'
        'box-shadow:0 0 0 1px rgba(0,0,0,.08)">'
    )


def _team_row_html(team: TeamRow, *, rank: int, season: str = "wfc-2024") -> str:
    name_html = (
        f"<a href=\"/{html.escape(team.slug)}.html\">{html.escape(team.team)}</a>" if team.slug else html.escape(team.team)
    )
    return (
        "<tr>"
        f"<td>{rank}</td>"
        f"<td>{_flag_html(team.team, season)}{name_html}</td>"
        f"<td>{html.escape(team.games)}</td>"
        f"<td>{html.escape(team.points)}</td>"
        f"<td>{html.escape(team.goals)}</td>"
        f"<td>{html.escape(team.goals_against)}</td>"
        f"<td>{html.escape(team.goal_difference)}</td>"
        "</tr>"
    )


def _empty_team_row_html(rank: int) -> str:
    return (
        "<tr>"
        f"<td>{rank}</td>"
        "<td>–</td>"
        "<td>–</td>"
        "<td>–</td>"
        "<td>–</td>"
        "<td>–</td>"
        "<td>–</td>"
        "</tr>"
    )



def _decision(game: GameRow) -> str:
    """'PS' or 'OT' when the game went past regulation, else ''."""
    result_string = game.result_string or ""
    status = (game.ingame_status or "").strip().lower()
    if (_to_int(game.home_ps_goals) + _to_int(game.away_ps_goals)) > 0 or "n.P." in result_string or "penalty" in status:
        return "PS"
    if (
        (_to_int(game.home_ot_goals) + _to_int(game.away_ot_goals)) > 0
        or "n.V." in result_string
        or status in {"extratime", "overtime"}
        or "OT" in result_string
    ):
        return "OT"
    return ""


def _game_card_html(game: GameRow, *, label: str = "") -> str:
    """One game as the theme's match card (.fs-match), the same card the league pages use."""
    home_goals = _to_int_optional(game.home_goals)
    away_goals = _to_int_optional(game.away_goals)
    # A scheduled game carries 0:0 in the feed; only its game_state tells it apart.
    played = game.game_state.strip().lower() != "scheduled" and home_goals is not None and away_goals is not None
    home_loser = played and home_goals < away_goals
    away_loser = played and away_goals < home_goals
    try:
        day_text = date.fromisoformat(game.date[:10]).strftime("%a %d %b")
    except ValueError:
        day_text = game.date or "–"
    left = html.escape(day_text)
    left = f'<span class="fs-match__date">{left}</span>'
    if label:
        left += f'<span class="fs-match__group">{html.escape(label)}</span>'
    if played:
        extra = _decision(game)
        status = f'<span class="fs-status fs-status--final">Final{" · " + extra if extra else ""}</span>'
    else:
        status = f'<span class="fs-status">{html.escape(_kickoff_text(game) or "TBD")}</span>'

    def team(name: str, loser: bool) -> str:
        css = ' class="fs-match__loser"' if loser else ""
        return (
            f'<span{css}><span class="fs-team">{_flag_html(name, game.season, margin=False)}'
            f"<span>{html.escape(name)}</span></span></span>"
        )

    def score(value: int | None, loser: bool) -> str:
        css = ' class="fs-match__loser"' if (loser or not played) else ""
        return f"<span{css}>{value if played else '–'}</span>"

    return (
        f'<a class="fs-match" href="/{html.escape(game.slug)}.html">'
        f'<div class="fs-match__meta"><span>{left}</span>{status}</div>'
        f'<div class="fs-match__teams">{team(game.home_team, home_loser)}{team(game.away_team, away_loser)}</div>'
        f'<div class="fs-match__scores">{score(home_goals, home_loser)}{score(away_goals, away_loser)}</div>'
        "</a>"
    )


def _day_heading(value: str) -> str:
    try:
        return date.fromisoformat(value[:10]).strftime("%A %d %B %Y")
    except ValueError:
        return value or "Date to be announced"


def _normalized_time_value(value: str) -> str:
    raw = (value or "").strip()
    if not raw or ":" not in raw:
        return "99:99"
    hours_raw, minutes_raw = raw.split(":", 1)
    try:
        hours = int(hours_raw)
        minutes = int(minutes_raw)
    except ValueError:
        return "99:99"
    return f"{hours:02d}:{minutes:02d}"


def _kickoff_text(game: GameRow) -> str:
    """Start time in the host city's time with its zone; the feed stores UTC (plugins/kickoff_time.py)."""
    try:
        day = date.fromisoformat(game.date[:10])
    except ValueError:
        return game.start_time
    return kickoff_label(tournament_kickoff_parts(day, game.start_time, game.season)) or game.start_time


def _game_sort_key(game: GameRow) -> tuple[str, str, str]:
    return ((game.date or "9999-12-31"), _normalized_time_value(game.start_time), game.title)


def _placement_place(round_label: str) -> int | None:
    """Better of the two places a placement game decides, or None for any other round."""
    match = PLACEMENT_ROUND_RE.match((round_label or "").strip())
    if not match:
        return None
    return int(match["place"]) if match["place"] else 1


def _winner_and_loser(game: GameRow) -> tuple[str, str] | None:
    home_goals = _to_int_optional(game.home_goals)
    away_goals = _to_int_optional(game.away_goals)
    if game.game_state.strip().lower() == "scheduled" or home_goals is None or away_goals is None:
        return None
    if home_goals == away_goals:
        # A shootout winner can be missing from the goal count; the shootout goals decide.
        home_goals, away_goals = _to_int(game.home_ps_goals), _to_int(game.away_ps_goals)
    if home_goals == away_goals:
        return None
    return (game.home_team, game.away_team) if home_goals > away_goals else (game.away_team, game.home_team)


def final_standings(playoff_games: list[GameRow]) -> list[tuple[int, str]]:
    """Final places from the placement games, once the final is played; empty before that."""
    places: dict[int, str] = {}
    for game in playoff_games:
        place = _placement_place(game.round_label)
        result = _winner_and_loser(game) if place is not None else None
        if result is None:
            continue
        places[place], places[place + 1] = result
    if 1 not in places:
        return []
    return sorted(places.items())


def _final_standings_html(standings: list[tuple[int, str]], teams: list[TeamRow], *, season: str) -> list[str]:
    slugs = {team.team: team.slug for team in teams}
    parts = ['<section id="final-standings" class="panel">']
    parts.append('  <h2 class="panel-title">Final standings</h2>')
    parts.append('  <div class="table-wrapper"><table class="data-table"><thead><tr><th>Place</th><th>Team</th></tr></thead><tbody>')
    for place, name in standings:
        slug = slugs.get(name)
        name_html = f'<a href="/{html.escape(slug)}.html">{html.escape(name)}</a>' if slug else html.escape(name)
        parts.append(f"<tr><td>{place}</td><td>{_flag_html(name, season)}{name_html}</td></tr>")
    parts.append('  </tbody></table></div>')
    parts.append('</section>')
    return parts


def _build_page_content(
    teams: list[TeamRow],
    regular_games: list[GameRow],
    playoff_games: list[GameRow],
    *,
    title: str = "IFF WFC 2024",
    season: str = "wfc-2024",
) -> str:
    parts: list[str] = []
    parts.append('<section class="hero">')
    parts.append(f'  <div class="hero-top"><div><h1 class="hero-title">{html.escape(title)}</h1><p class="hero-subtitle">Group tables, game reports, and the full elimination path in one place.</p></div></div>')
    parts.append('  <div class="chip-row">')
    parts.append(f'    <span class="chip">Teams: {len({team.team for team in teams})}</span>')
    parts.append(f'    <span class="chip">Group games: {len(regular_games)}</span>')
    parts.append(f'    <span class="chip">Elimination games: {len(playoff_games)}</span>')
    parts.append('  </div>')
    parts.append('</section>')

    standings = final_standings(playoff_games)
    if standings:
        parts.extend(_final_standings_html(standings, teams, season=season))

    parts.append('<section class="section-grid">')
    for group_label in GROUP_LABELS:
        group_teams = sorted((team for team in teams if team.group == group_label), key=lambda item: item.rank)
        parts.append('<article class="panel">')
        parts.append(f'  <h2 class="panel-title">{html.escape(group_label)}</h2>')
        parts.append('  <div class="table-wrapper"><table class="data-table"><thead><tr><th>Rank</th><th>Team</th><th>GP</th><th>Pts</th><th>GF</th><th>GA</th><th>GD</th></tr></thead><tbody>')
        for rank in range(1, 5):
            idx = rank - 1
            if idx < len(group_teams):
                parts.append(_team_row_html(group_teams[idx], rank=rank, season=season))
            else:
                parts.append(_empty_team_row_html(rank))
        parts.append('  </tbody></table></div>')
        parts.append('</article>')
    parts.append('</section>')

    # Group stage games as match cards, one block per day (the league pages' game list).
    parts.append('<details class="panel" open>')
    parts.append('  <summary class="panel-title" style="cursor: pointer;">Group Stage Games</summary>')
    parts.append('  <div class="grid gap-6">')
    games_by_day: dict[str, list[GameRow]] = {}
    for game in sorted(regular_games, key=_game_sort_key):
        games_by_day.setdefault(game.date[:10], []).append(game)
    for day, day_games in games_by_day.items():
        parts.append('  <div class="grid gap-2">')
        parts.append(f'    <h3 class="fs-label m-0">{html.escape(_day_heading(day))}</h3>')
        parts.append('    <div class="fs-match-list fs-match-list--by-day grid gap-0 sm:gap-3 sm:grid-cols-2 xl:grid-cols-3">')
        for game in day_games:
            parts.append(_game_card_html(game, label=game.group))
        parts.append('    </div>')
        parts.append('  </div>')
    parts.append('  </div>')
    parts.append('</details>')

    # Group elimination games by round label, ordered by earliest game date
    games_by_round: dict[str, list[GameRow]] = {}
    for game in playoff_games:
        round_name = ROUND_LABELS.get(game.round_label, game.round_label or "Other")
        games_by_round.setdefault(round_name, []).append(game)
    sorted_rounds = sorted(
        games_by_round,
        key=lambda r: min(
            (_game_sort_key(g) for g in games_by_round[r]),
            default=("9999-12-31", "99:99", ""),
        ),
    )

    parts.append('<section class="panel">')
    parts.append('  <h2 class="panel-title">Elimination</h2>')
    if not sorted_rounds:
        parts.append('  <p class="text-ink-muted">The elimination games are listed here once the group stage is over.</p>')
    parts.append('  <div class="grid gap-6">')
    for round_name in sorted_rounds:
        parts.append('  <div class="grid gap-2">')
        parts.append(f'    <h3 class="fs-label m-0">{html.escape(round_name)}</h3>')
        parts.append('    <div class="fs-match-list grid gap-0 sm:gap-3 sm:grid-cols-2 xl:grid-cols-3">')
        for game in sorted(games_by_round[round_name], key=_game_sort_key):
            parts.append(_game_card_html(game))
        parts.append('    </div>')
        parts.append('  </div>')
    parts.append('  </div>')
    parts.append('</section>')
    return "\n".join(parts)


def generate_wfc_tournament_page(
    *,
    regular_teams_dir: Path,
    regular_games_dir: Path,
    playoffs_games_dir: Path,
    output_path: Path,
    season: str = "wfc-2024",
) -> None:
    year = season.split("-", 1)[1]
    title = f"IFF WFC {year}"
    teams = _load_team_rows(regular_teams_dir)
    regular_games = _load_game_rows(regular_games_dir, group_key="tournament_group", round_key="tournament_round", season=season)
    playoff_games = _load_game_rows(playoffs_games_dir, group_key="tournament_group", round_key="tournament_round", season=season)

    content = _build_page_content(_scheduled_team_rows(teams, regular_games), regular_games, playoff_games, title=title, season=season)
    all_dates = [game.date for game in playoff_games + regular_games if game.date]
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        "\n".join(
            [
                f"Title: {title}",
                f"Slug: {season}",
                f"Date: {max(all_dates or [f'{year}-12-15'])}",
                "",
                content,
                "",
            ]
        ),
        encoding="utf-8",
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--season", default="wfc-2024", help="Tournament season slug, e.g. wfc-2026")
    parser.add_argument("--regular-teams-dir")
    parser.add_argument("--regular-games-dir")
    parser.add_argument("--playoffs-games-dir")
    parser.add_argument("--output-path")
    args = parser.parse_args()
    season = args.season
    generate_wfc_tournament_page(
        regular_teams_dir=Path(args.regular_teams_dir or f"content/{season}-regular-season/teams"),
        regular_games_dir=Path(args.regular_games_dir or f"content/{season}-regular-season/games"),
        playoffs_games_dir=Path(args.playoffs_games_dir or f"content/{season}-playoffs/games"),
        output_path=Path(args.output_path or f"content/pages/{season}.md"),
        season=season,
    )


if __name__ == "__main__":
    main()
