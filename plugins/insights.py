"""Clutch stats, scoring duos, Elo power ratings and season projections.

Runs at build time on the published game articles, like ``share_assets``: every
game article already carries its full event payload (``game_events_b64``) and
result, so no extra pipeline step or league refresh is needed and all leagues
stay in sync with their pages. The calculations live in ``src/player_insights.py``
and ``src/power_rankings.py`` so a pipeline step can reuse them later.

Attaches to articles:
- player: ``clutch`` (this season and all tracked games), ``partners``, ``game_log`` (games with a
  goal or assist) and ``special_goals`` (powerplay / shorthanded goals)
- team (current season): ``power`` (rating, rank, trend, projection, sparkline),
  ``duos`` and ``clutch_players``; every regular-season team: ``table_history``
- game: ``win_probability`` (pre-game, from the ratings before that game),
  ``game_story`` (live win chance line, lead changes, key moments, excitement) and
  moment labels (game winner, clutch, overtime) and ``situation`` (``pp`` / ``sh``) on
  powerplay and shorthanded goals inside ``game_events_b64``

and ``LEAGUE_INSIGHTS[category slug]`` (with ``table_history`` for every regular
season) to the template context for league pages.
"""

from __future__ import annotations

import json
import re
import sys
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

from pelican import signals

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src import player_insights as pi  # noqa: E402
from src import player_log as plog  # noqa: E402
from src import special_teams as sp  # noqa: E402
from src import crowd_stats as cs  # noqa: E402
from src import power_rankings as pr  # noqa: E402
from src import standings_history as sh  # noqa: E402
from src import game_flow as gf  # noqa: E402
from src import stakes as st  # noqa: E402
from src.competitions import is_cup_phase  # noqa: E402
from src import team_trends as tt  # noqa: E402
from src import team_ratings as tr  # noqa: E402
from src import national_team_history as nth  # noqa: E402

CONFIG_DIR = ROOT / "config" / "leagues"
# Cup games have no ratings (a cup brings teams from outside the league), so their story starts level.
EVEN_CHANCE = 0.5
CATEGORY_PATTERN = re.compile(r"^(?P<prefix>[a-z]*-?)(?P<season>\d{2}-\d{2})-(?P<phase>regular-season|playoffs)$")
# National-team tournaments: one category pair per edition, e.g. wfc-2026-regular-season.
TOURNAMENT_PATTERN = re.compile(r"^(?P<prefix>wfc-)(?P<season>\d{4})-(?P<phase>regular-season|playoffs)$")
# "Game of the week" is picked among the games of the next round (days from the first upcoming game).
NEXT_ROUND_DAYS = 6
# Leaders boards need a sample: team goals for the goal share, home games for the crowds.
SHARE_MIN_TEAM_GOALS, SHARE_MIN_POINTS = 15, 5
CROWD_MIN_GAMES = 2
# A probability is only shown once both teams have this many rated games behind them.
MIN_RATED_GAMES = 3
UPSET_THRESHOLD = 0.35
TREND_DAYS = 7
SIMULATIONS = 4000
SPARK_WIDTH, SPARK_HEIGHT = 240, 48
# Table history chart: rows in CSS pixels (one per table place), rounds spread over a
# 0..BUMP_WIDTH viewBox that the page stretches to the column width.
BUMP_ROW, BUMP_PAD, BUMP_WIDTH = 24, 10, 1000
# Game story chart: win chance from top (home 100%) to bottom (away 100%).
STORY_WIDTH, STORY_HEIGHT = 1000, 180


def _meta(article, key: str, default: str = "") -> str:
    value = getattr(article, key, default)
    if isinstance(value, list):
        value = value[0] if value else default
    text = str(value if value is not None else default).strip()
    return "" if text in {"None", "nan", "n.a."} else text


def _int(article, key: str) -> int | None:
    try:
        return int(float(_meta(article, key)))
    except ValueError:
        return None


def _category(article) -> str:
    return article.category.slug if article.category else ""


def _decision(article) -> str:
    result = _meta(article, "result_string")
    if (_int(article, "home_goals_in_penalty_shootout") or 0) + (_int(article, "away_goals_in_penalty_shootout") or 0) or "n.P" in result:
        return pr.SHOOTOUT
    if (_int(article, "home_goals_in_overtime") or 0) + (_int(article, "away_goals_in_overtime") or 0) or "n.V" in result:
        return pr.OVERTIME
    return pr.REGULATION


def _player_link(player: pi.PlayerRef, player_slugs: set[str]) -> dict:
    return {"name": player.name, "url": f"{player.uid}.html" if player.uid in player_slugs else ""}


def _percent(value: float | None) -> str:
    if value is None:
        return "–"
    if value >= 0.995 and value < 1:
        return ">99%"
    if 0 < value < 0.005:
        return "<1%"
    return f"{value * 100:.0f}%"


def _playoff_format(prefix: str, season: str) -> tuple[int | None, list[pr.PlayoffRound]]:
    """Playoff places and rounds from ``config/leagues`` (None when the league has no playoff config)."""
    for path in sorted(CONFIG_DIR.glob("*.json")):
        try:
            config = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if config.get("season") != f"{prefix}{season}" or config.get("phase") != "playoffs":
            continue
        rounds = [
            pr.PlayoffRound(name=item.get("name", ""), teams=int(item["teams"]), wins_to_advance=int(item.get("wins_to_advance", 1)))
            for item in config.get("playoff_rounds", [])
            if item.get("teams")
        ]
        places = config.get("playoff_teams_count") or (rounds[0].teams if rounds else None)
        return (int(places) if places else None), rounds
    return None, []


def _sparkline(points: list[float]) -> str:
    if len(points) < 2:
        return ""
    low, high = min(points), max(points)
    span = max(high - low, 1.0)
    step = SPARK_WIDTH / (len(points) - 1)
    return " ".join(
        f"{index * step:.1f},{(SPARK_HEIGHT - 4) - (value - low) / span * (SPARK_HEIGHT - 8):.1f}" for index, value in enumerate(points)
    )


def _season_label(season: str) -> str:
    """``26/27`` for ``se-26-27``, ``2024`` for ``wfc-2024``: the season of a game log row."""
    match = re.search(r"(\d{2}-\d{2}|\d{4})$", season)
    return match.group(1).replace("-", "/") if match else season


def _event_coverage(games: list) -> dict | None:
    """How many played games have goal and penalty events; None when all of them do."""
    played = [article for article in games if _meta(article, "game_state") == "played"]
    covered = [article for article in played if _int(article, "game_events_count")]
    if len(covered) == len(played):
        return None
    latest = max((pr.to_date(article.date) for article in covered), default=None)
    return {"covered": len(covered), "games": len(played), "latest": f"{latest.day} {latest:%B %Y}" if latest else ""}


def _season_total_leagues() -> set[str]:
    """Seasons (``se-26-27``) whose player totals come from the league and not from the events."""
    seasons = set()
    for path in CONFIG_DIR.glob("*.json"):
        config = json.loads(path.read_text(encoding="utf-8"))
        if config.get("ssl") and config.get("phase") == "regular-season":
            seasons.add(config["season"])
    return seasons


def _attach_event_coverage(articles, games_by_category, teams_by_category, league_context) -> None:
    """``event_coverage`` for leagues, teams and players with games that only have a final score."""
    by_team: dict[tuple[str, str], list] = defaultdict(list)
    for category, games in games_by_category.items():
        for article in games:
            for side in ("home_team", "away_team"):
                by_team[(category, _meta(article, side))].append(article)
        if category in teams_by_category:
            league_context[category]["event_coverage"] = _event_coverage(games)
    for category, team_articles in teams_by_category.items():
        for article in team_articles:
            article.event_coverage = _event_coverage(by_team[(category, _meta(article, "team") or _meta(article, "title"))])
    categories = list(games_by_category)
    with_totals = _season_total_leagues()
    cache: dict[tuple[str, str], dict | None] = {}
    for article in articles:
        season, team = _meta(article, "current_season"), _meta(article, "team")
        if _meta(article, "type") != "player" or not season or not team:
            continue
        key = (season, team)
        if key not in cache:
            # All competitions of the season, like the boxes at the top of the player page.
            cache[key] = _event_coverage([game for category in categories if category.startswith(f"{season}-") for game in by_team.get((category, team), [])])
        article.event_coverage = cache[key]
        article.event_coverage_figures = (
            "PP and SH goals, clutch figures and the game log" if season in with_totals
            else "Goals, assists, PP and SH goals, clutch figures and the game log"
        )


def _clutch_rows(leaders, player_slugs: set[str]) -> list[dict]:
    return [{**_player_link(player, player_slugs), "team": team, **line.as_dict()} for player, team, line in leaders]


def _duo_rows(duos: list[pi.Duo], player_slugs: set[str]) -> list[dict]:
    return [
        {
            "first": _player_link(duo.first, player_slugs),
            "second": _player_link(duo.second, player_slugs),
            "team": duo.team,
            "goals": duo.goals,
            "first_to_second": duo.first_to_second,
            "second_to_first": duo.second_to_first,
        }
        for duo in duos
    ]


def collect(generator) -> None:
    settings = generator.settings
    current_season = settings.get("CURRENT_SEASON", "")
    articles = list(generator.articles)
    player_slugs = {article.slug for article in articles if _meta(article, "type") == "player"}

    games_by_category: dict[str, list] = defaultdict(list)
    teams_by_category: dict[str, list] = defaultdict(list)
    for article in articles:
        kind = _meta(article, "type")
        if kind == "game":
            games_by_category[_category(article)].append(article)
        elif kind == "team":
            teams_by_category[_category(article)].append(article)

    league_context: dict[str, dict] = defaultdict(dict)
    _attach_player_insights(articles, games_by_category, teams_by_category, player_slugs, league_context, settings["JINJA_FILTERS"]["league_context"])
    _attach_event_coverage(articles, games_by_category, teams_by_category, league_context)
    _attach_power(games_by_category, teams_by_category, current_season, league_context)
    _attach_tournament_power(games_by_category, teams_by_category, league_context)
    _attach_cup_stories(games_by_category, settings["JINJA_FILTERS"]["league_context"])
    _attach_table_history(games_by_category, teams_by_category, settings["JINJA_FILTERS"]["crest_index"], league_context)
    _attach_trends(generator, articles, games_by_category, teams_by_category, player_slugs, league_context)
    _attach_special_teams(teams_by_category, league_context)
    _attach_team_ratings(games_by_category, teams_by_category, league_context)
    generator.context["CROWD_ANALYSIS"] = _crowd_analysis(games_by_category, settings)
    generator.context["LEAGUE_INSIGHTS"] = dict(league_context)
    # Parameters and limits for the "How our stats work" page, so it always matches the code.
    generator.context["INSIGHTS_MODEL"] = {
        **pr.model_parameters(),
        "simulations": SIMULATIONS,
        "upset_threshold": UPSET_THRESHOLD,
        "min_rated_games": MIN_RATED_GAMES,
        "trend_days": TREND_DAYS,
        "late_minute": pi.PERIOD_MINUTES * pi.REGULATION_PERIODS - pi.LATE_MINUTE_IN_PERIOD,
        "round_gap_days": sh.ROUND_GAP_DAYS,
        "flow": {"early": gf.W_PRIOR_EARLY, "late": gf.W_PRIOR_LATE, "lead": gf.W_LEAD},
        "stakes": {"swing": st.PLAYOFF_SWING, "duel_low": st.DUEL_LOW, "duel_high": st.DUEL_HIGH, "title": st.TITLE_SWING, "first": st.FIRST_SWING, "next_round_days": NEXT_ROUND_DAYS + 1},
        "block_minutes": tt.BLOCK_MINUTES,
        "share_min_team_goals": SHARE_MIN_TEAM_GOALS,
        "share_min_points": SHARE_MIN_POINTS,
        "crowd_min_games": CROWD_MIN_GAMES,
        "crowd_bucket_min_games": cs.MIN_GAMES_PER_BUCKET,
        "team_ratings": tr.model_parameters(),
    }


def _attach_player_insights(articles, games_by_category, teams_by_category, player_slugs, league_context, league_of=lambda category: None) -> None:
    games = []
    game_articles = {}
    for category, items in games_by_category.items():
        season = pi.season_of(category)
        for article in items:
            if _meta(article, "game_state") != "played":
                continue
            events = pi.decode_events(_meta(article, "game_events_b64"))
            if not events:
                continue
            game_id = _meta(article, "game_id") or article.slug
            games.append(pi.GameEvents(category=category, season=season, game_id=game_id, events=events))
            game_articles[(category, game_id)] = (article, events)

    insights = pi.build_insights(games)

    # Moment labels (game winner, clutch, overtime) and powerplay/shorthanded goals, inside the payload.
    labelled_events: dict[tuple[str, str], list[dict]] = {}
    for key, (article, events) in game_articles.items():
        labelled = sp.label_situations(pi.label_moments(events, insights.moments.get(key, {})))
        labelled_events[key] = labelled
        article.game_events_b64 = pi.encode_events(labelled)

    game_logs = plog.build_game_logs(_log_games(game_articles, labelled_events, league_of))

    for article in articles:
        kind = _meta(article, "type")
        if kind == "player":
            uid = _meta(article, "player_uid") or article.slug
            season = _meta(article, "current_season")
            rows = game_logs.get(uid)
            if rows:
                article.game_log = rows
                totals = plog.special_totals(rows, _season_label(season))
                if totals["games"]:
                    article.special_goals = totals
            season_line = insights.clutch.get(season, {}).get(uid)
            total_line = insights.clutch.get("all", {}).get(uid)
            if total_line is None:
                continue
            article.clutch = {
                "season": season,
                "season_line": season_line.as_dict() if season_line else None,
                "all": total_line.as_dict(),
            }
            article.partners = [
                {**_player_link(partner, player_slugs), "goals_from": goals_from, "assists_to": assists_to}
                for partner, goals_from, assists_to in insights.partners(season, uid)
            ]
        elif kind == "team":
            category = _category(article)
            team = _meta(article, "team") or _meta(article, "title")
            duos = insights.top_duos(category, team=team, limit=5)
            article.duos = _duo_rows(duos, player_slugs)
            leaders = [item for item in insights.clutch_leaders(category, limit=200) if item[1] == team][:3]
            article.clutch_players = _clutch_rows(leaders, player_slugs)

    for category in teams_by_category:
        league_context[category]["clutch_leaders"] = _clutch_rows(insights.clutch_leaders(category, limit=5), player_slugs)
        league_context[category]["duos"] = _duo_rows(insights.top_duos(category, limit=5), player_slugs)


def _attach_special_teams(teams_by_category, league_context) -> None:
    """``LEAGUE_INSIGHTS[category]["special_teams"]``: powerplay / penalty kill table and scatter."""
    for category, team_articles in teams_by_category.items():
        specials = [
            sp.TeamSpecials(
                team=_meta(article, "team") or _meta(article, "title"),
                url=article.url,
                games=(_int(article, "event_games") if _meta(article, "event_games") else _int(article, "games")) or 0,
                pp_goals=_int(article, "goals_in_powerplay") or 0,
                pp_opportunities=_int(article, "powerplay") or 0,
                bp_goals_against=_int(article, "goals_against_in_boxplay") or 0,
                bp_opportunities=_int(article, "boxplay") or 0,
                sh_goals=_int(article, "goals_in_boxplay") or 0,
            )
            for article in team_articles
        ]
        table = sp.league_table(specials)
        if table:
            league_context[category]["special_teams"] = table


def _attach_team_ratings(games_by_category, teams_by_category, league_context) -> None:
    """``LEAGUE_INSIGHTS[category]["team_ratings"]`` and ``team_ratings`` on its team pages.

    Offense and defense ratings per league season phase (src/team_ratings.py), from the played
    games without shootout goals. Cups and national-team tournaments are left out.
    """
    for category, game_articles in games_by_category.items():
        if not CATEGORY_PATTERN.match(category):
            continue
        games = []
        for article in game_articles:
            home, away = _meta(article, "home_team"), _meta(article, "away_team")
            if _meta(article, "game_state") != "played" or not home or not away:
                continue
            games.append(tr.Game(
                home=home,
                away=away,
                home_goals=(_int(article, "home_goals") or 0) - (_int(article, "home_goals_in_penalty_shootout") or 0),
                away_goals=(_int(article, "away_goals") or 0) - (_int(article, "away_goals_in_penalty_shootout") or 0),
            ))
        team_articles = {(_meta(article, "team") or _meta(article, "title")): article for article in teams_by_category.get(category, [])}
        ratings = tr.league_ratings(games, {team: article.url for team, article in team_articles.items()})
        if not ratings:
            continue
        league_context[category]["team_ratings"] = ratings
        for row in ratings["rows"]:
            article = team_articles.get(row["team"])
            if article is not None:
                article.team_ratings = {**row, "teams": ratings["teams"], "average": ratings["average"]}


def _crowd_analysis(games_by_category, settings) -> dict[str, list[dict]]:
    """``CROWD_ANALYSIS``: per division, every league's crowd figures (see ``src/crowd_stats.py``)."""
    league_of = settings["JINJA_FILTERS"]["league_context"]
    seasons = [season for season in settings.get("SEASONS", [])]
    per_league: dict[str, dict] = {}
    for category, items in games_by_category.items():
        league = league_of(category)
        if not league or league.get("season") not in seasons or league.get("phase") not in (cs.REGULAR, cs.PLAYOFFS):
            continue
        entry = per_league.setdefault(league["prefix"], {"league": league, "games": []})
        for article in items:
            attendance = _int(article, "attendance")
            if _meta(article, "game_state") != "played" or not attendance or attendance <= 0:
                continue
            entry["games"].append(
                cs.CrowdGame(
                    league=league["prefix"],
                    season=league["season"],
                    phase=league["phase"],
                    day=pr.to_date(article.date),
                    start_time=_meta(article, "start_time"),
                    home=_meta(article, "home_team"),
                    away=_meta(article, "away_team"),
                    attendance=attendance,
                    url=article.url,
                )
            )
    competitions = {item["prefix"] for item in settings.get("COMPETITIONS", [])}
    divisions: dict[str, list[dict]] = {}
    for prefix, entry in per_league.items():
        analysis = cs.league_analysis(entry["games"], seasons)
        if not analysis:
            continue
        league = entry["league"]
        divisions.setdefault(league.get("division", "men"), []).append(
            {
                "prefix": prefix,
                "name": str(league.get("title", prefix)).split(" · ")[-1],
                "country": league.get("name", ""),
                # Competitions (Champions Cup) have one knockout phase and no regular-season page.
                "slug": f"{prefix}{analysis['season']}-{'playoffs' if prefix in competitions else 'regular-season'}",
                **analysis,
            }
        )
    for rows in divisions.values():
        rows.sort(key=lambda row: -row["current"]["average"])
    return divisions


def _log_games(game_articles, labelled_events, league_of) -> list[plog.LogGame]:
    """Played games with their labelled events, for the players' game logs."""
    games = []
    for key, (article, _events) in game_articles.items():
        category = key[0]
        league = league_of(category) or {}
        match = CATEGORY_PATTERN.match(category)
        games.append(
            plog.LogGame(
                category=category,
                season=str(league.get("season_label") or (match.group("season").replace("-", "/") if match else "")),
                phase=str(league.get("phase") or (match.group("phase") if match else "")),
                competition=str(league.get("title") or category).split(" · ")[-1],
                day=pr.to_date(article.date),
                url=article.url,
                home=_meta(article, "home_team"),
                away=_meta(article, "away_team"),
                home_goals=_int(article, "home_goals") or 0,
                away_goals=_int(article, "away_goals") or 0,
                extra_time=_decision(article) != pr.REGULATION,
                events=tuple(labelled_events[key]),
            )
        )
    return games


def _game_result(article, season: str, phase: str) -> pr.GameResult:
    played = _meta(article, "game_state") == "played"
    return pr.GameResult(
        game_id=_meta(article, "game_id") or article.slug,
        season=season,
        phase=phase,
        day=pr.to_date(article.date),
        order=_meta(article, "start_time"),
        home=_meta(article, "home_team"),
        away=_meta(article, "away_team"),
        played=played,
        home_goals=_int(article, "home_goals") or 0,
        away_goals=_int(article, "away_goals") or 0,
        decision=_decision(article) if played else pr.REGULATION,
        home_points=_int(article, "home_points"),
        away_points=_int(article, "away_points"),
    )


def _attach_power(games_by_category, teams_by_category, current_season, league_context) -> None:
    chains: dict[str, list[tuple]] = defaultdict(list)
    for category, items in games_by_category.items():
        match = CATEGORY_PATTERN.match(category)
        if not match:
            continue
        for article in items:
            if not _meta(article, "home_team") or not _meta(article, "away_team"):
                continue
            chains[match["prefix"]].append((article, _game_result(article, match["season"], match["phase"])))

    for prefix, entries in chains.items():
        results = [result for _, result in entries]
        run = pr.run_elo(results)
        experience: dict[str, int] = defaultdict(int)
        for article, result in sorted(entries, key=lambda item: (item[1].season, item[1].sort_key)):
            home_rating, away_rating, p_home = run.pregame[result.game_id]
            rated = min(experience[result.home], experience[result.away]) >= MIN_RATED_GAMES
            if result.played:
                experience[result.home] += 1
                experience[result.away] += 1
            if not rated:
                continue
            winner_p = None
            if result.played and result.home_goals != result.away_goals:
                winner_p = p_home if result.home_goals > result.away_goals else 1 - p_home
            article.win_probability = {
                "home": p_home,
                "away": 1 - p_home,
                "home_label": _percent(p_home),
                "away_label": _percent(1 - p_home),
                "home_rating": round(home_rating),
                "away_rating": round(away_rating),
                "played": result.played,
                "upset": winner_p is not None and winner_p < UPSET_THRESHOLD,
                "winner_label": _percent(winner_p) if winner_p is not None else "",
            }

        _attach_game_stories(entries, run, league_context)
        for category in {_category(article) for article, result in entries if result.phase == "regular-season"}:
            if teams_by_category.get(category):
                _head_to_head(category, entries, run, teams_by_category[category], league_context)

        category = f"{prefix}{current_season}-regular-season"
        team_articles = teams_by_category.get(category, [])
        season_results = [result for result in results if result.season == current_season and result.phase == "regular-season"]
        if not team_articles or not any(result.played for result in season_results):
            continue
        _league_power(prefix, category, current_season, run, results, season_results, team_articles, entries, league_context)


def _attach_tournament_power(games_by_category, teams_by_category, league_context, history=None) -> None:
    """Elo power ranking for the world championships.

    One chain over the men's national-team games we have: the history in
    ``data/national-team-games.csv`` (earlier world championships, qualifiers, World Games,
    Euro Floorball Tour, friendlies; see ``src/national_team_history.py``), limited to games
    between world championship nations, and then the world championship pages. Teams start from
    their WFC 2020 place (A tree above B tree), minor events count half, each new year pulls
    ratings 10% towards 1500, and all games are on neutral ice.
    Stored as ``LEAGUE_INSIGHTS["wfc-YYYY-regular-season"]["tournament_power"]``.
    """
    entries = []
    for category, items in games_by_category.items():
        match = TOURNAMENT_PATTERN.match(category)
        if not match:
            continue
        for article in items:
            if _meta(article, "home_team") and _meta(article, "away_team"):
                entries.append((match["prefix"], _game_result(article, match["season"], match["phase"])))
    if history is None:
        history = nth.load()
    content_ids = {result.game_id for _, result in entries}
    history = nth.among_wfc_nations(history, {team for _, result in entries for team in (result.home, result.away)})
    earlier = [
        pr.GameResult(
            game_id=game.game_id, season=game.date[:4], phase="history", day=date.fromisoformat(game.date), order="",
            home=game.home, away=game.away, played=True, home_goals=game.home_goals, away_goals=game.away_goals,
            decision=game.decision, weight=nth.event_weight(game.event),
        )
        for game in history
        if game.game_id not in content_ids
    ]
    for prefix in {prefix for prefix, _ in entries}:
        tournament = [result for entry_prefix, result in entries if entry_prefix == prefix]
        results = earlier + tournament
        run = pr.run_elo(results, home_advantage=0.0, initial_ratings=nth.seed_ratings(),
                         unknown_rating=nth.SEED_UNKNOWN, season_regression=nth.SEASON_REGRESSION)
        editions = sorted({result.season for result in tournament})
        for position, season in enumerate(editions):
            edition = sorted((result for result in tournament if result.season == season), key=lambda result: result.sort_key)
            ids = {result.game_id for result in edition}
            start: dict[str, float] = {}
            played: dict[str, int] = defaultdict(int)
            for result in edition:
                home_rating, away_rating, _ = run.pregame[result.game_id]
                start.setdefault(result.home, home_rating)
                start.setdefault(result.away, away_rating)
                if result.played:
                    played[result.home] += 1
                    played[result.away] += 1
            latest = position == len(editions) - 1
            ratings = {}
            for team in start:
                in_edition = [value for _, value, game_id in run.history.get(team, []) if game_id in ids]
                ratings[team] = run.ratings.get(team, start[team]) if latest else (in_edition[-1] if in_edition else start[team])
            category = f"{prefix}{season}-regular-season"
            pages = {(_meta(article, "team") or _meta(article, "title")): article.url for article in teams_by_category.get(category, [])}
            order = sorted(start, key=lambda team: (-ratings[team], team))
            league_context[category]["tournament_power"] = {
                "started": any(played.values()),
                "rows": [
                    {
                        "power_rank": rank,
                        "team": team,
                        "rating": round(ratings[team]),
                        "start": round(start[team]),
                        "trend": round(ratings[team] - start[team]) if played[team] else None,
                        "played": played[team],
                        "url": pages.get(team),
                    }
                    for rank, team in enumerate(order, start=1)
                ],
            }


def _clock(minute: float) -> str:
    if minute > gf.REGULATION_MINUTES:
        rest = minute - gf.REGULATION_MINUTES
        return f"OT {int(rest):02d}:{round((rest % 1) * 60):02d}"
    seconds = round(minute * 60)
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def _story_goals(article) -> list[gf.FlowGoal]:
    """Goals in play order from the event payload, or from the timeline fields when a game has no events."""
    goals = []
    for index, event in enumerate(pi.decode_events(_meta(article, "game_events_b64"))):
        if event.get("event_kind") != "goal" or event.get("side") not in ("home", "away"):
            continue
        try:
            period = int(event.get("period") or 0)
        except (TypeError, ValueError):
            continue
        if period < 1 or period >= pi.SHOOTOUT_PERIOD or str(event.get("minute") or "").upper().startswith("PS"):
            continue
        in_period = pi.minute_in_period(event.get("minute"), period)
        if in_period is None:
            continue
        scorer = "Own goal" if event.get("tag") == pi.OWN_GOAL_TAG else str(event.get("title") or "")
        goals.append(gf.FlowGoal(minute=gf.goal_minute(period, in_period), side=event["side"], scorer=scorer, index=index))
    if goals:
        return goals
    minutes = [float(value) for value in _meta(article, "timeline_minutes_csv").split(",") if value.strip()]
    diffs = [int(float(value)) for value in _meta(article, "timeline_diffs_csv").split(",") if value.strip()]
    for position in range(1, min(len(minutes), len(diffs))):
        side = "home" if diffs[position] > diffs[position - 1] else "away"
        goals.append(gf.FlowGoal(minute=minutes[position], side=side))
    return goals


def _penalty_bands(article, side: str, end: float) -> list[dict]:
    starts = [float(value) for value in _meta(article, f"{side}_penalty_minutes_csv").split(",") if value.strip()]
    ends = [float(value) for value in _meta(article, f"{side}_penalty_ends_csv").split(",") if value.strip()]
    bands = []
    for position, start in enumerate(starts):
        stop = ends[position] if position < len(ends) else start + 2
        stop = max(stop, start + 0.3)
        bands.append({"x": round(start / end * STORY_WIDTH, 1), "w": round((stop - start) / end * STORY_WIDTH, 1)})
    return bands


def _attach_game_stories(entries, run: pr.EloRun | None, league_context) -> None:
    by_category: dict[str, list] = defaultdict(list)
    for article, result in entries:
        if not result.played:
            continue
        goals = _story_goals(article)
        if not goals:
            continue
        pregame = run.pregame[result.game_id][2] if run is not None else EVEN_CHANCE
        timeline_end = float(_meta(article, "timeline_max_minute") or gf.REGULATION_MINUTES)
        story = gf.game_story(pregame, goals, result.home_goals, result.away_goals, timeline_end)
        end = story.end_minute

        def x(minute: float) -> float:
            return round(minute / end * STORY_WIDTH, 1)

        def y(chance: float) -> float:
            return round((1 - chance) * STORY_HEIGHT, 1)

        teams = {"home": result.home, "away": result.away}
        line = " ".join(f"{x(minute)},{y(chance)}" for minute, chance in story.points)
        mid = STORY_HEIGHT / 2
        article.game_story = {
            "width": STORY_WIDTH,
            "height": STORY_HEIGHT,
            "line": line,
            "area": f"0,{mid} {line} {STORY_WIDTH},{mid}",
            "periods": [x(minute) for minute in (20.0, 40.0, 60.0) if minute < end],
            "period_labels": [
                {"label": label, "left": round((start + stop) / 2 / end * 100, 2)}
                for label, start, stop in (("P1", 0, 20), ("P2", 20, 40), ("P3", 40, 60), ("OT", 60, end))
                if start < end
            ],
            "goals": [
                {"x": x(goal.minute), "y": y(chance), "side": goal.side, "title": f"{_clock(goal.minute)} {score} {goal.scorer or teams[goal.side]}"}
                for goal, score, chance in story.goals
            ],
            "penalties": {side: _penalty_bands(article, side, end) for side in ("home", "away")},
            "lead_changes": story.lead_changes,
            "ties": story.ties,
            "largest_lead": story.largest_lead,
            "comeback": story.comeback,
            "winner": teams.get(story.winner, ""),
            "excitement": story.excitement,
            "even_start": run is None,
            "key_moments": [
                {
                    "clock": _clock(moment.goal.minute),
                    "team": teams[moment.goal.side],
                    "scorer": moment.goal.scorer,
                    "score": moment.score,
                    "before": _percent(moment.before if moment.goal.side == "home" else 1 - moment.before),
                    "after": _percent(moment.after if moment.goal.side == "home" else 1 - moment.after),
                }
                for moment in story.key_moments
                if moment.swing >= 0.05
            ],
        }
        by_category[_category(article)].append(article)

    # Excitement is read against the other games of the same season phase.
    for category, articles in by_category.items():
        values = sorted(article.game_story["excitement"] for article in articles)
        for article in articles:
            below = sum(1 for value in values if value < article.game_story["excitement"])
            article.game_story["percentile"] = round(100 * below / max(1, len(values) - 1)) if len(values) > 1 else None
        dramatic = sorted(articles, key=lambda article: -article.game_story["excitement"])[:3]
        league_context[category]["most_exciting"] = [
            {
                "url": article.url,
                "home": _meta(article, "home_team"),
                "away": _meta(article, "away_team"),
                "score": f"{_int(article, 'home_goals')}:{_int(article, 'away_goals')}",
                "date": article.date,
                "lead_changes": article.game_story["lead_changes"],
                "comeback": article.game_story["comeback"],
            }
            for article in dramatic
        ]


def _attach_cup_stories(games_by_category, context_of) -> None:
    """Game story of every played cup game. Cups get no league table, power ranking or win probability
    (src/competitions.py), so the story is drawn from the goals alone, starting at an even chance."""
    for category, items in games_by_category.items():
        context = context_of(category)
        if not context or not is_cup_phase(context["phase"]):
            continue
        entries = [
            (article, _game_result(article, context["season"], context["phase"]))
            for article in items
            if _meta(article, "home_team") and _meta(article, "away_team")
        ]
        _attach_game_stories(entries, None, defaultdict(dict))


def _outcome(own: int, other: int, decision: str) -> tuple[str, str]:
    """Result letter and form-guide colour from one team's side."""
    if own == other:
        return "D", "ot"
    if decision != pr.REGULATION:
        return ("OTW", "ot") if own > other else ("OTL", "ot")
    return ("W", "w") if own > other else ("L", "l")


def _head_to_head(category, entries, run: pr.EloRun, team_articles, league_context) -> None:
    """Every team against every other team of a regular season: results, upcoming chances, points per game."""
    teams = sorted(
        ((_meta(article, "team") or _meta(article, "title")), article) for article in team_articles
    )
    teams.sort(key=lambda item: (_int(item[1], "rank") or 99, item[0]))
    names = [team for team, _ in teams]
    if len(names) < 3:
        return
    index = {team: position for position, team in enumerate(names)}
    top = set(names[:4])
    cells = {(row, col): {"games": [], "points": 0, "played": 0, "gd": 0} for row in names for col in names if row != col}
    for article, result in sorted(entries, key=lambda item: item[1].sort_key):
        if _category(article) != category or result.home not in index or result.away not in index:
            continue
        p_home = run.pregame[result.game_id][2]
        for row, col, is_home in ((result.home, result.away, True), (result.away, result.home, False)):
            cell = cells[(row, col)]
            entry = {"url": article.url, "home": is_home, "date": article.date}
            if result.played:
                own, other = (result.home_goals, result.away_goals) if is_home else (result.away_goals, result.home_goals)
                letter, tone = _outcome(own, other, result.decision)
                points = result.home_points if is_home else result.away_points
                if points is None:
                    home_points, away_points = _default_points(result)
                    points = home_points if is_home else away_points
                entry.update({"score": f"{own}:{other}", "letter": letter, "tone": tone})
                cell["points"] += points
                cell["played"] += 1
                cell["gd"] += own - other
            else:
                entry.update({"chance": _percent(p_home if is_home else 1 - p_home)})
            cell["games"].append(entry)

    def split(row: str, group: set[str]) -> str:
        played = [cells[(row, col)] for col in names if col != row and col in group]
        games = sum(cell["played"] for cell in played)
        return f"{sum(cell['points'] for cell in played) / games:.2f}" if games else "–"

    rows = []
    for team, article in teams:
        row_cells = []
        for col in names:
            if col == team:
                row_cells.append(None)
                continue
            cell = cells[(team, col)]
            row_cells.append(
                {
                    "opponent": col,
                    "games": cell["games"],
                    "ppg": f"{cell['points'] / cell['played']:.1f}" if cell["played"] else "",
                    "gd": cell["gd"] if cell["played"] else None,
                }
            )
        rows.append(
            {
                "team": team,
                "url": article.url,
                "rank": _int(article, "rank"),
                "cells": row_cells,
                "vs_top": split(team, top - {team}),
                "vs_rest": split(team, set(names) - top - {team}),
            }
        )
    league_context[category]["matrix"] = {"teams": names, "rows": rows, "top": len(top)}


def _trend_game(article) -> tt.Game:
    goals = []
    penalties = []
    for event in pi.decode_events(_meta(article, "game_events_b64")):
        if event.get("event_kind") == "penalty" and event.get("side") in ("home", "away"):
            # Penalty events name the penalised player in the assist fields.
            try:
                period = int(event.get("period") or 0)
            except (TypeError, ValueError):
                period = 0
            in_period = pi.minute_in_period(event.get("minute"), period) if period else None
            penalties.append(
                tt.Penalty(
                    minute=gf.goal_minute(period, in_period) if in_period is not None else 0.0,
                    side=event["side"],
                    kind=tt.penalty_kind(event.get("tag")),
                    player=pi.player_ref(event.get("assist"), event.get("assist_uid"), str(event.get("team") or "")),
                )
            )
            continue
        if event.get("event_kind") != "goal" or event.get("side") not in ("home", "away"):
            continue
        try:
            period = int(event.get("period") or 0)
        except (TypeError, ValueError):
            continue
        if period < 1 or period >= pi.SHOOTOUT_PERIOD or str(event.get("minute") or "").upper().startswith("PS"):
            continue
        in_period = pi.minute_in_period(event.get("minute"), period)
        if in_period is None:
            continue
        team = str(event.get("team") or "")
        own_goal = event.get("tag") == pi.OWN_GOAL_TAG
        goals.append(
            tt.Goal(
                minute=gf.goal_minute(period, in_period),
                side=event["side"],
                scorer=None if own_goal else pi.player_ref(event.get("title"), event.get("title_uid"), team),
                assist=None if own_goal else pi.player_ref(event.get("assist"), event.get("assist_uid"), team),
            )
        )
    return tt.Game(
        game_id=_meta(article, "game_id") or article.slug,
        url=article.url,
        day=pr.to_date(article.date),
        home=_meta(article, "home_team"),
        away=_meta(article, "away_team"),
        home_goals=_int(article, "home_goals") or 0,
        away_goals=_int(article, "away_goals") or 0,
        extra_time=_decision(article) != pr.REGULATION,
        goals=tuple(sorted(goals, key=lambda goal: goal.minute)),
        attendance=_int(article, "attendance") or None,
        home_points=_int(article, "home_points"),
        away_points=_int(article, "away_points"),
        penalties=tuple(penalties),
    )


def _penalty_row(line: tt.PenaltyLine) -> dict:
    return {
        "total": line.total,
        "per_game": f"{line.per_game:.2f}" if line.per_game is not None else "–",
        "kinds": [line.kinds.get(kind, 0) for kind in tt.PENALTY_KINDS],
        "summary": ", ".join(f"{line.kinds[kind]}× {kind}" for kind in tt.PENALTY_KINDS if line.kinds.get(kind)),
    }


def _ordinal(value: int) -> str:
    suffix = "th" if 10 <= value % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(value % 10, "th")
    return f"{value}{suffix}"


def _team_facts(streaks: tt.TeamStreaks, leads: tt.LeadRecord, crowd: dict | None) -> list[str]:
    facts = []
    if streaks.wins >= 3:
        facts.append(f"{streaks.wins} wins in a row")
    elif streaks.losses >= 3:
        facts.append(f"{streaks.losses} losses in a row")
    elif streaks.unbeaten >= 3:
        facts.append(f"Unbeaten in {streaks.unbeaten} games")
    if streaks.home_unbeaten >= 4:
        facts.append(f"Unbeaten in {streaks.home_unbeaten} home games")
    if streaks.longest_wins >= 4 and streaks.longest_wins != streaks.wins:
        facts.append(f"Longest winning run this season: {streaks.longest_wins}")
    if leads.led_after_two >= 3:
        facts.append(f"Won {leads.won_after_leading_two} of {leads.led_after_two} games when leading after two periods")
    if leads.comeback_wins:
        facts.append(f"{leads.comeback_wins} comeback {'win' if leads.comeback_wins == 1 else 'wins'} after trailing")
    if crowd:
        facts.append(f"Home crowd {crowd['average']:,} on average, {_ordinal(crowd['rank'])} of {crowd['teams']} in the league")
    return facts


def _timing_bars(timing: tt.Timing) -> dict:
    peak = max([value for block in timing.blocks for value in block] + [1])
    blocks = [
        {"label": f"{index * tt.BLOCK_MINUTES}–{(index + 1) * tt.BLOCK_MINUTES}", "for": goals_for, "against": goals_against,
         "for_pct": round(100 * goals_for / peak), "against_pct": round(100 * goals_against / peak)}
        for index, (goals_for, goals_against) in enumerate(timing.blocks)
    ]
    periods = [{"label": f"P{index + 1}", "for": gf_, "against": ga, "diff": gf_ - ga} for index, (gf_, ga) in enumerate(timing.periods)]
    best = max(periods, key=lambda period: period["diff"])
    worst = min(periods, key=lambda period: period["diff"])
    # Best ten minutes: two neighbouring blocks with the best goal difference.
    windows = [
        (blocks[start]["for"] + blocks[start + 1]["for"] - blocks[start]["against"] - blocks[start + 1]["against"], start)
        for start in range(len(blocks) - 1)
    ]
    diff, start = max(windows, key=lambda item: (item[0], -item[1]))
    strongest = {"label": f"{start * tt.BLOCK_MINUTES}–{(start + 2) * tt.BLOCK_MINUTES}", "diff": diff}
    return {"blocks": blocks, "periods": periods, "best": best, "worst": worst, "strongest": strongest, "overtime": timing.overtime,
            "total_for": sum(block["for"] for block in blocks), "total_against": sum(block["against"] for block in blocks)}


def _attach_trends(generator, articles, games_by_category, teams_by_category, player_slugs, league_context) -> None:
    settings = generator.settings
    crest_index = settings["JINJA_FILTERS"]["crest_index"]
    initials = settings["JINJA_FILTERS"]["team_initials"]
    league_info = settings["JINJA_FILTERS"]["league_context"]
    current_season = settings.get("CURRENT_SEASON", "")
    players_by_uid = {(_meta(article, "player_uid") or article.slug): article for article in articles if _meta(article, "type") == "player"}
    player_facts: dict[str, dict[str, dict]] = defaultdict(dict)  # uid -> category -> facts
    share_rows = {"men": [], "women": []}
    crowd_rows = {"men": [], "women": []}
    penalty_rows = {"men": [], "women": []}
    player_penalty_rows = {"men": [], "women": []}

    for category, team_articles in teams_by_category.items():
        match = CATEGORY_PATTERN.match(category)
        if not match:
            continue
        games = sorted(
            (_trend_game(article) for article in games_by_category.get(category, []) if _meta(article, "game_state") == "played"),
            key=lambda game: (game.day, game.game_id),
        )
        if not games:
            continue
        teams = {(_meta(article, "team") or _meta(article, "title")): article for article in team_articles}
        context = league_context[category]
        info = league_info(category) or {}
        crowd_table = tt.crowds(games)
        crowd_order = sorted(crowd_table, key=lambda team: -crowd_table[team][0])
        goals_by_team = tt.team_goals(games)

        team_penalties, player_penalties = tt.penalty_totals(games)
        context["penalty_kinds"] = list(tt.PENALTY_KINDS)
        context["penalties"] = {
            "teams": sorted(
                ({"team": team, "url": article.url, **_penalty_row(team_penalties.get(team, tt.PenaltyLine()))} for team, article in teams.items()),
                key=lambda row: (-row["total"], row["team"]),
            ),
            "players": [
                {**_player_link(player, player_slugs), "team": team, **_penalty_row(line)}
                for player, team, line in sorted(player_penalties.values(), key=lambda item: (-item[2].total, item[0].name))[:10]
            ],
        }
        for key, (player, team, line) in player_penalties.items():
            if player.uid in players_by_uid:
                player_facts[player.uid].setdefault(category, {"team": team, "points": 0, "team_goals": 0, "share": None, "point_streak": 0, "goal_streak": 0})
                player_facts[player.uid][category]["penalties"] = _penalty_row(line)
        team_penalty_rank = {row["team"]: index for index, row in enumerate(context["penalties"]["teams"], start=1)}
        if match["season"] == current_season and match["phase"] == "regular-season" and info.get("division") in penalty_rows:
            for team, article in teams.items():
                line = team_penalties.get(team)
                if line and line.games:
                    penalty_rows[info["division"]].append({"team": team, "url": article.url, "line": line, "info": info})
            for player, team, line in player_penalties.values():
                player_penalty_rows[info["division"]].append({"player": player, "team": team, "line": line, "info": info})

        lead_rows, hot_teams, hot_players = [], [], []
        for team, article in teams.items():
            streaks = tt.team_streaks(games, team)
            leads = tt.lead_record(games, team)
            crowd = None
            if team in crowd_table:
                crowd = {"average": round(crowd_table[team][0]), "games": crowd_table[team][1], "rank": crowd_order.index(team) + 1, "teams": len(crowd_order)}
            team_players = sorted(
                ((player, line) for player, owner, line in player_penalties.values() if owner == team),
                key=lambda item: (-item[1].total, item[0].name),
            )[:3]
            article.trends = {
                "penalties": {
                    **_penalty_row(team_penalties.get(team, tt.PenaltyLine())),
                    "rank": team_penalty_rank.get(team),
                    "teams": len(teams),
                    "players": [{**_player_link(player, player_slugs), "total": line.total} for player, line in team_players],
                },
                "facts": _team_facts(streaks, leads, crowd),
                "timing": _timing_bars(tt.goal_timing(games, team)),
                "leads": leads.__dict__,
                "crowd": crowd,
            }
            if streaks.wins >= 2:
                hot_teams.append((streaks.wins, team, article.url))
            lead_rows.append({"team": team, "url": article.url, **leads.__dict__})
            if crowd and match["season"] == current_season and match["phase"] == "regular-season" and crowd["games"] >= CROWD_MIN_GAMES and info.get("division") in crowd_rows:
                crowd_rows[info["division"]].append({"team": team, "url": article.url, "average": crowd["average"], "games": crowd["games"], "info": info})

            points: dict[str, list] = {}
            for game in games:
                if team not in (game.home, game.away):
                    continue
                side = game.side_of(team)
                for goal in game.goals:
                    if goal.side != side:
                        continue
                    for player, slot in ((goal.scorer, 0), (goal.assist, 1)):
                        if player:
                            points.setdefault(player.key, [player, 0, 0])[1 + slot] += 1
            team_total = goals_by_team.get(team, 0)
            streak_map = tt.point_streaks(games, team)
            for key, (player, goals, assists) in points.items():
                share = round(100 * (goals + assists) / team_total) if team_total else None
                point_streak, goal_streak = streak_map.get(key, (player, 0, 0))[1:]
                if point_streak >= 3:
                    hot_players.append((point_streak, player, team))
                if player.uid in players_by_uid:
                    player_facts[player.uid].setdefault(category, {}).update({
                        "team": team, "points": goals + assists, "team_goals": team_total, "share": share,
                        "point_streak": point_streak, "goal_streak": goal_streak,
                    })
                if (share is not None and match["season"] == current_season and match["phase"] == "regular-season"
                        and team_total >= SHARE_MIN_TEAM_GOALS and goals + assists >= SHARE_MIN_POINTS and info.get("division") in share_rows):
                    share_rows[info["division"]].append({"player": player, "team": team, "points": goals + assists, "team_goals": team_total, "share": share, "info": info, "category": category})

        context["records"] = [record.__dict__ for record in tt.season_records(games)]
        context["hot"] = {
            "teams": [{"team": team, "url": url, "wins": wins} for wins, team, url in sorted(hot_teams, key=lambda item: (-item[0], item[1]))[:3]],
            "players": [
                {**_player_link(player, player_slugs), "team": team, "streak": streak}
                for streak, player, team in sorted(hot_players, key=lambda item: (-item[0], item[1].name))[:3]
            ],
        }
        context["leads"] = sorted(lead_rows, key=lambda row: (-row["comeback_wins"], row["blown_leads"], row["team"]))
        if crowd_table:
            context["crowd_average"] = round(sum(value for value, _ in crowd_table.values()) / len(crowd_table))
        context["goal_share"] = [
            {**_player_link(row["player"], player_slugs), "team": row["team"], "share": row["share"], "points": row["points"], "team_goals": row["team_goals"]}
            for row in sorted((row for row in share_rows.get(info.get("division"), []) if row["category"] == category), key=lambda row: (-row["share"], -row["points"]))[:5]
        ]

    # Player pages: the latest phase of the player's current season.
    for uid, by_category in player_facts.items():
        article = players_by_uid[uid]
        season = _meta(article, "current_season")
        for phase in ("playoffs", "regular-season"):
            facts = by_category.get(f"{season}-{phase}")
            if facts:
                article.player_trends = facts
                break

    # Extra boards for the leaders page. Kept apart from LEADERBOARDS because Pelican calls the
    # plugins' handlers in no fixed order; templates/leaders.html shows both.
    import leaders  # noqa: PLC0415 - plugin module, imported when Pelican loads the plugins

    def board_logos(team: str, info: dict) -> dict:
        lookup = settings["JINJA_FILTERS"].get("team_logo", lambda *args: None)
        category = f"{info.get('prefix', '')}{current_season}-regular-season"
        return {"logo": lookup(team, category, "share"), "website_logo": lookup(team, category)}

    def origin(info: dict) -> dict:
        country = info.get("name", "")
        return {"league": info.get("title", "").split(" · ")[-1], "country": country, "code": leaders.COUNTRY_CODES.get(country, country[:3].upper())}

    extra_boards: dict[str, list] = {}
    for division in ("men", "women"):
        boards = extra_boards[division] = []
        rows = sorted(crowd_rows.get(division, []), key=lambda row: -row["average"])[: leaders.TOP]
        boards.append({
            "key": "crowds", "title": "Biggest crowds", "unit": "Average home attendance", "kind": "team",
            "entries": [
                {"rank": index, "name": row["team"], "url": row["url"], "team": row["team"], "crest": crest_index(row["team"]),
                 "initials": initials(row["team"]), **board_logos(row["team"], row["info"]), **origin(row["info"]), "value": f"{row['average']:,}", "detail": f"{row['games']} home games"}
                for index, row in enumerate(rows, start=1)
            ],
        })
        rows = sorted(penalty_rows.get(division, []), key=lambda row: (-row["line"].total, row["line"].games, row["team"]))[: leaders.TOP]
        boards.append({
            "key": "team-penalties", "title": "Most penalties", "unit": "Penalties in total", "kind": "team",
            "entries": [
                {"rank": index, "name": row["team"], "url": row["url"], "team": row["team"], "crest": crest_index(row["team"]),
                 "initials": initials(row["team"]), **board_logos(row["team"], row["info"]), **origin(row["info"]), "value": str(row["line"].total),
                 "detail": f"{row['line'].per_game:.2f} per game · {row['line'].games} GP"}
                for index, row in enumerate(rows, start=1)
            ],
        })
        rows = sorted(player_penalty_rows.get(division, []), key=lambda row: (-row["line"].total, row["player"].name))[: leaders.TOP]
        boards.append({
            "key": "player-penalties", "title": "Most penalised players", "unit": "Penalties in total", "kind": "player",
            "entries": [
                {"rank": index, **_player_link(row["player"], player_slugs), "team": row["team"], "crest": crest_index(row["team"]),
                 "initials": initials(row["team"]), **board_logos(row["team"], row["info"]), **origin(row["info"]), "value": str(row["line"].total),
                 "detail": _penalty_row(row["line"])["summary"]}
                for index, row in enumerate(rows, start=1)
            ],
        })
        rows = sorted(share_rows.get(division, []), key=lambda row: (-row["share"], -row["points"]))[: leaders.TOP]
        boards.append({
            "key": "goal-share", "title": "Share of team goals", "unit": "Goals with a goal or assist", "kind": "player",
            "entries": [
                {"rank": index, "name": row["player"].name, "url": f"{row['player'].uid}.html" if row["player"].uid in player_slugs else "",
                 "team": row["team"], "crest": crest_index(row["team"]), "initials": initials(row["team"]), **board_logos(row["team"], row["info"]), **origin(row["info"]),
                 "value": f"{row['share']}%", "detail": f"{row['points']} of {row['team_goals']} goals"}
                for index, row in enumerate(rows, start=1)
            ],
        })
    generator.context["INSIGHTS_BOARDS"] = extra_boards


def _attach_table_history(games_by_category, teams_by_category, crest_index, league_context) -> None:
    for category, team_articles in teams_by_category.items():
        match = CATEGORY_PATTERN.match(category)
        if not match or match["phase"] != "regular-season":
            continue
        teams = {(_meta(article, "team") or _meta(article, "title")): article for article in team_articles}
        played = []
        for article in games_by_category.get(category, []):
            result = _game_result(article, match["season"], match["phase"])
            if not result.played or result.home not in teams or result.away not in teams:
                continue
            home_points, away_points = result.home_points, result.away_points
            if home_points is None or away_points is None:
                home_points, away_points = _default_points(result)
            played.append(
                sh.PlayedGame(result.day, result.home, result.away, result.home_goals, result.away_goals, home_points, away_points)
            )
        official = {team: _int(article, "rank") for team, article in teams.items()}
        history = sh.standings_history(played, teams, {team: rank for team, rank in official.items() if rank is not None})
        if len(history.rounds) < 2:
            continue
        league_context[category]["table_history"] = _bump_chart(history, teams, crest_index)
        for team, article in teams.items():
            positions = history.positions.get(team, [])
            article.table_history = {
                "chart": _bump_chart(history, teams, crest_index, highlight=team),
                "best": history.best(team),
                "worst": history.worst(team),
                "now": positions[-1] if positions else None,
                "rounds": len(history.rounds),
            }


def _default_points(result: pr.GameResult) -> tuple[int, int]:
    points = pr.DEFAULT_POINTS
    if result.home_goals == result.away_goals:
        return points["draw"], points["draw"]
    win, loss = ("win", "loss") if result.decision == pr.REGULATION else ("extra_win", "extra_loss")
    return (points[win], points[loss]) if result.home_goals > result.away_goals else (points[loss], points[win])


def _bump_chart(history: sh.StandingsHistory, teams: dict, crest_index, highlight: str | None = None) -> dict:
    """Geometry for the table history: one polyline per team, place 1 at the top."""
    count = len(history.positions)
    rounds = len(history.rounds)
    height = BUMP_PAD * 2 + BUMP_ROW * (count - 1)

    def x(index: int) -> float:
        return round(index * BUMP_WIDTH / (rounds - 1), 1)

    def y(position: int) -> int:
        return BUMP_PAD + (position - 1) * BUMP_ROW

    tick_every = 1 if rounds <= 12 else (2 if rounds <= 24 else 5)
    ticks = [
        {"label": round_.number, "left": round(index * 100 / (rounds - 1), 2)}
        for index, round_ in enumerate(history.rounds)
        if round_.number == 1 or round_.number % tick_every == 0 or index == rounds - 1
    ]
    lines = []
    # The followed team is drawn last, so it lies on top.
    ordered = sorted(history.positions.items(), key=lambda item: (item[0] == highlight, -(item[1][-1] if item[1] else 0)))
    for team, positions in ordered:
        if not positions:
            continue
        article = teams.get(team)
        lines.append(
            {
                "team": team,
                "url": article.url if article is not None else "",
                "crest": crest_index(team),
                "active": team == highlight,
                "points": " ".join(f"{x(index)},{y(position)}" for index, position in enumerate(positions)),
                "dots": [{"x": x(index), "y": y(position)} for index, position in enumerate(positions)],
                "end_y": y(positions[-1]),
                "now": positions[-1],
                "summary": f"{team}: " + ", ".join(str(position) for position in positions),
            }
        )
    return {
        "width": BUMP_WIDTH,
        "height": height,
        "rows": [{"position": position, "y": y(position)} for position in range(1, count + 1)],
        "ticks": ticks,
        "lines": lines,
        "labels": sorted(lines, key=lambda line: line["now"]),
        "rounds": rounds,
        "last_day": history.rounds[-1].last_day,
    }


def _attach_stakes(category: str, entries, game_stakes: dict, league_context) -> None:
    """One sentence on what an upcoming game decides, and the game of the week."""
    upcoming = []
    for article, result in entries:
        if result.played or _category(article) != category or result.game_id not in game_stakes:
            continue
        stakes = game_stakes[result.game_id]
        stake = st.describe(result.game_id, result.home, result.away, stakes)
        if stake is None:
            continue

        # Only chances that are still open for at least one team (not all 0% or 100%).
        metrics = []
        for name, label in (("playoffs", "Playoffs"), ("title", "Title"), ("first", "1st place")):
            values = [value for side in ("home", "away") for value in stakes[side].get(name, ()) if value is not None]
            if values and any(0.005 <= value <= 0.995 for value in values):
                metrics.append(
                    {
                        "label": label,
                        "teams": [
                            {"team": team, "chances": [_percent(value) if value is not None else "–" for value in stakes[side][name]]}
                            for side, team in (("home", result.home), ("away", result.away))
                        ],
                    }
                )
        article.stake = {"sentence": stake.sentence, "situation": stake.situation, "metrics": metrics}
        upcoming.append((article, result, stake))
    if not upcoming:
        return
    first_day = min(result.day for _, result, _ in upcoming)
    next_round = [item for item in upcoming if (item[1].day - first_day).days <= NEXT_ROUND_DAYS]
    article, result, stake = max(next_round, key=lambda item: (item[2].weight, item[1].game_id))
    article.stake["game_of_week"] = True
    league_context[category]["game_of_week"] = {
        "url": article.url,
        "home": result.home,
        "away": result.away,
        "date": article.date,
        "start_time": _meta(article, "start_time"),
        "category": category,
        "headline": st.headline(result.game_id),
        "sentence": stake.sentence,
    }


def _league_power(prefix, category, current_season, run, results, season_results, team_articles, entries, league_context):
    teams = {(_meta(article, "team") or _meta(article, "title")): article for article in team_articles}
    ratings = {team: run.ratings.get(team, pr.BASE_RATING) for team in teams}
    power_order = sorted(teams, key=lambda team: (-ratings[team], team))
    power_rank = {team: position + 1 for position, team in enumerate(power_order)}

    latest = max(result.day for result in season_results if result.played)
    cutoff = latest - timedelta(days=TREND_DAYS - 1)
    earlier_results = [result for result in results if result.played and result.day < cutoff]
    trend: dict[str, float] = {}
    previous_rank: dict[str, int] = {}
    if any(result.season == current_season for result in earlier_results):
        earlier = pr.run_elo(earlier_results).ratings
        before = {team: earlier.get(team, pr.BASE_RATING) for team in teams}
        trend = {team: ratings[team] - before[team] for team in teams}
        previous_rank = {team: position + 1 for position, team in enumerate(sorted(teams, key=lambda team: (-before[team], team)))}

    remaining = [result for result in season_results if not result.played]
    playoffs_started = any(result.played and result.phase == "playoffs" and result.season == current_season for result in results)
    places, rounds = _playoff_format(prefix, current_season)
    projections = {}
    game_stakes: dict = {}
    if not playoffs_started:
        model = pr.league_model([result for result in results if result.phase == "regular-season"])
        points_now = {team: _int(article, "points") or 0 for team, article in teams.items()}
        goal_diff = {team: _int(article, "goal_difference") or 0 for team, article in teams.items()}
        simulated = pr.simulate_season(
            ratings,
            points_now,
            goal_diff,
            remaining,
            model,
            playoff_teams=places or 0,
            rounds=rounds if places else (),
            simulations=SIMULATIONS,
            seed=category,
            stakes=game_stakes,
        )
        projections = {item.team: item for item in simulated}
    _attach_stakes(category, entries, game_stakes, league_context)

    # Remaining schedule: average rating of the opponents still to play, 1 = hardest.
    schedule = {}
    for team in teams:
        opponents = [ratings.get(r.away if r.home == team else r.home, pr.BASE_RATING) for r in remaining if team in (r.home, r.away)]
        if opponents:
            schedule[team] = sum(opponents) / len(opponents)
    schedule_rank = {team: position + 1 for position, team in enumerate(sorted(schedule, key=lambda team: -schedule[team]))}

    season_ids = {result.game_id for result in season_results}
    played_in_order = sorted((result for result in season_results if result.played), key=lambda result: result.sort_key)
    histories = {}
    for team in teams:
        season_points = [value for _, value, game_id in run.history.get(team, []) if game_id in season_ids]
        first_game = next((result for result in played_in_order if team in (result.home, result.away)), None)
        if first_game is not None:
            home_rating, away_rating, _ = run.pregame[first_game.game_id]
            season_points.insert(0, home_rating if first_game.home == team else away_rating)
        histories[team] = season_points

    rows = []
    for team in power_order:
        projection = projections.get(team)
        article = teams[team]
        change = trend.get(team)
        rank_change = (previous_rank[team] - power_rank[team]) if team in previous_rank else None
        row = {
            "team": team,
            "url": article.url,
            "power_rank": power_rank[team],
            "teams": len(teams),
            "rating": round(ratings[team]),
            "trend": round(change) if change is not None else None,
            "rank_change": rank_change,
            "table_rank": _meta(article, "rank"),
            "points": _int(article, "points") or 0,
            "projected_points": round(projection.projected_points) if projection else None,
            "first": _percent(projection.first) if projection else "–",
            "top4": _percent(projection.top4) if projection else "–",
            "playoffs": _percent(projection.playoffs) if projection and places else "–",
            "title": _percent(projection.title) if projection and projection.title is not None else "–",
            "schedule": round(schedule[team]) if team in schedule else None,
            "schedule_rank": schedule_rank.get(team),
            "spark": _sparkline(histories.get(team, [])),
            "season_start": round(histories[team][0]) if histories.get(team) else None,
        }
        article.power = row
        rows.append(row)

    upsets = []
    for article, result in entries:
        probability = getattr(article, "win_probability", None)
        if result.season != current_season or result.phase != "regular-season" or not probability or not probability["upset"]:
            continue
        winner_home = result.home_goals > result.away_goals
        upsets.append(
            {
                "url": article.url,
                "winner": result.home if winner_home else result.away,
                "loser": result.away if winner_home else result.home,
                "score": f"{max(result.home_goals, result.away_goals)}:{min(result.home_goals, result.away_goals)}",
                "chance": probability["winner_label"],
                "p": probability["home"] if winner_home else probability["away"],
                "date": article.date,
            }
        )
    upsets.sort(key=lambda item: item["p"])

    league_context[category]["power"] = {
        "rows": rows,
        "remaining": len(remaining),
        "simulated": bool(projections),
        "places": places,
        "has_title": bool(projections) and bool(rounds) and bool(places),
        "playoffs_started": playoffs_started,
        "simulations": SIMULATIONS,
        "upsets": upsets[:3],
    }


def register() -> None:
    signals.article_generator_finalized.connect(collect)
