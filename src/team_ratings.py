"""Offense and defense ratings: goals for and against, adjusted for the opponents.

Raw goals per game flatter a team that has played the weak defenses of a league and punish one
that has met the strong ones. The ratings take the schedule out with a multiplicative goal model
(Maher 1982, the base of most football and hockey team strength models):

    expected home goals = home average * attack(home) * defense(away)
    expected away goals = away average * attack(away) * defense(home)

``attack`` above 1 means a team scores more than an average team would against the same
opponents, ``defense`` below 1 that it concedes less. Both are fitted by iterating the
maximum-likelihood equations of the Poisson model; each team starts with ``PRIOR_GAMES`` average
games so a few early results do not swing it far from the league average.

The ratings are shown in goals per game against an average opponent on neutral ice:
``offense = league average * attack``, ``defense = league average * defense`` (lower is better)
and ``net = offense - defense``. Shootout goals are left out: they decide the winner, not how
well a team scores in play.
"""
from __future__ import annotations

from dataclasses import dataclass

PRIOR_GAMES = 2.0
ITERATIONS = 100
TOLERANCE = 1e-9
MIN_GAMES = 10
MIN_TEAM_GAMES = 3
SCATTER_PADDING = 0.12
SCATTER_MIN_SPAN = 1.0


@dataclass(frozen=True)
class Game:
    home: str
    away: str
    home_goals: int
    away_goals: int


def fit(games: list[Game]) -> tuple[dict[str, float], dict[str, float], float, float] | None:
    """(attack, defense, home average, away average); None without games or goals."""
    if not games:
        return None
    home_avg = sum(game.home_goals for game in games) / len(games)
    away_avg = sum(game.away_goals for game in games) / len(games)
    if home_avg <= 0 or away_avg <= 0:
        return None
    teams = sorted({game.home for game in games} | {game.away for game in games})
    scored = {team: 0.0 for team in teams}
    conceded = {team: 0.0 for team in teams}
    for game in games:
        scored[game.home] += game.home_goals
        scored[game.away] += game.away_goals
        conceded[game.home] += game.away_goals
        conceded[game.away] += game.home_goals
    prior = PRIOR_GAMES * (home_avg + away_avg) / 2
    attack = {team: 1.0 for team in teams}
    defense = {team: 1.0 for team in teams}
    for _ in range(ITERATIONS):
        expected_for = {team: 0.0 for team in teams}
        for game in games:
            expected_for[game.home] += home_avg * defense[game.away]
            expected_for[game.away] += away_avg * defense[game.home]
        new_attack = {team: (scored[team] + prior) / (expected_for[team] + prior) for team in teams}
        expected_against = {team: 0.0 for team in teams}
        for game in games:
            expected_against[game.home] += away_avg * new_attack[game.away]
            expected_against[game.away] += home_avg * new_attack[game.home]
        new_defense = {team: (conceded[team] + prior) / (expected_against[team] + prior) for team in teams}
        # Average team = 1 on both sides; the averages carry the scale.
        mean_attack = sum(new_attack.values()) / len(teams)
        mean_defense = sum(new_defense.values()) / len(teams)
        new_attack = {team: value / mean_attack for team, value in new_attack.items()}
        new_defense = {team: value / mean_defense for team, value in new_defense.items()}
        change = max(abs(new_attack[t] - attack[t]) + abs(new_defense[t] - defense[t]) for t in teams)
        attack, defense = new_attack, new_defense
        if change < TOLERANCE:
            break
    return attack, defense, home_avg, away_avg


def _axis(values: list[float]) -> tuple[float, float]:
    low, high = min(values), max(values)
    pad = max((high - low) * SCATTER_PADDING, (SCATTER_MIN_SPAN - (high - low)) / 2, 0.0)
    return max(low - pad, 0.0), high + pad


def _position(value: float, low: float, high: float) -> float:
    return round((value - low) / (high - low) * 100, 1) if high > low else 50.0


def league_ratings(games: list[Game], urls: dict[str, str] | None = None) -> dict | None:
    """Rows (best net rating first), league average and scatter positions; None for small samples.

    ``x`` runs from weak to strong offense, ``y`` from weak to strong defense (fewer goals
    conceded is higher up), both as percentages of the plot box; the cross is the league average.
    """
    if len(games) < MIN_GAMES:
        return None
    fitted = fit(games)
    if fitted is None:
        return None
    attack, defense, home_avg, away_avg = fitted
    average = (home_avg + away_avg) / 2
    played: dict[str, int] = {}
    goals_for: dict[str, int] = {}
    goals_against: dict[str, int] = {}
    for game in games:
        for team, own, other in ((game.home, game.home_goals, game.away_goals), (game.away, game.away_goals, game.home_goals)):
            played[team] = played.get(team, 0) + 1
            goals_for[team] = goals_for.get(team, 0) + own
            goals_against[team] = goals_against.get(team, 0) + other
    rows = []
    for team in attack:
        if played[team] < MIN_TEAM_GAMES:
            continue
        offense = average * attack[team]
        defense_rating = average * defense[team]
        rows.append({
            "team": team,
            "url": (urls or {}).get(team, ""),
            "games": played[team],
            "goals_for_per_game": goals_for[team] / played[team],
            "goals_against_per_game": goals_against[team] / played[team],
            "offense": offense,
            "defense": defense_rating,
            "net": offense - defense_rating,
        })
    if len(rows) < 2:
        return None
    for rank, row in enumerate(sorted(rows, key=lambda row: (-row["offense"], row["team"])), start=1):
        row["offense_rank"] = rank
    for rank, row in enumerate(sorted(rows, key=lambda row: (row["defense"], row["team"])), start=1):
        row["defense_rank"] = rank
    rows.sort(key=lambda row: (-row["net"], row["team"]))
    for rank, row in enumerate(rows, start=1):
        row["net_rank"] = rank
    x_low, x_high = _axis([row["offense"] for row in rows] + [average])
    y_low, y_high = _axis([row["defense"] for row in rows] + [average])
    for row in rows:
        row["x"] = _position(row["offense"], x_low, x_high)
        row["y"] = round(100 - _position(row["defense"], y_low, y_high), 1)
    return {
        "rows": rows,
        "average": average,
        "teams": len(rows),
        "scatter": {
            "x_range": (round(x_low, 1), round(x_high, 1)),
            "y_range": (round(y_high, 1), round(y_low, 1)),
            "mid_x": _position(average, x_low, x_high),
            "mid_y": round(100 - _position(average, y_low, y_high), 1),
        },
    }


def model_parameters() -> dict:
    return {"prior_games": PRIOR_GAMES, "min_games": MIN_GAMES, "min_team_games": MIN_TEAM_GAMES}
