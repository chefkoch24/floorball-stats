"""Related links between league, team, game and player pages.

Every page gets a short "Related" block with links to the pages next to it, so readers and
crawlers can move between entities without the navigation:

- league pages (``RELATED_LINKS[category slug]``): the same league in other seasons, the
  women's or men's league of the same country and season
- team pages (``article.related_links``): the teams around it in the table with a
  head-to-head link, the same club in other seasons, phases, divisions and competitions
- game pages: earlier meetings of the two teams, other games of the same day in the league
- player pages: the top scorers of the same team, the league's player stats and league page

Each value is a list of groups ``{"title": ..., "links": [{"label", "url", "meta", "versus"}]}``.
Only pages that exist in the build are linked. Runs after ``rosters`` (team rosters).
"""

from __future__ import annotations

import re

from pelican import signals

from rosters import team_key

CATEGORY_RE = re.compile(r"^(?P<prefix>(?:[a-z]+-)?)(?P<season>\d\d-\d\d)-(?P<phase>regular-season|playoffs|cup)$")
PHASE_LABELS = {"regular-season": "Regular season", "playoffs": "Playoffs", "cup": "Cup"}
NEIGHBOURS = 2
MAX_MEETINGS = 6
MAX_TEAMMATES = 6


def _value(article, key, default=""):
    value = getattr(article, key, default)
    if isinstance(value, list):
        value = value[0] if value else default
    return default if value is None else value


def _int(value):
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return 0


def parse_category(slug):
    """(prefix, season, phase) for a league category such as "sew-26-27-regular-season", else None."""
    match = CATEGORY_RE.match(str(slug or ""))
    if not match:
        return None
    return match.group("prefix"), match.group("season"), match.group("phase")


def season_label(season):
    return season.replace("-", "/")


def category_label(slug, leagues):
    """Readable name of a category: "Sweden · SSL Damer 26/27", "Sweden Cup 26/27", "... Playoffs"."""
    parsed = parse_category(slug)
    if not parsed:
        return slug
    prefix, season, phase = parsed
    league = leagues.get(prefix)
    if not league:
        return slug
    if phase == "cup":
        division = " Women" if league["division"] == "women" else ""
        return f"{league['name']} Cup{division} {season_label(season)}"
    label = f"{league['title']} {season_label(season)}"
    if phase == "playoffs" and not league.get("competition"):
        label += " Playoffs"
    return label


def counterpart_prefix(prefix, leagues):
    """Prefix of the other division's league in the same country (or competition)."""
    league = leagues.get(prefix)
    if not league:
        return None
    for other_prefix, other in leagues.items():
        if other_prefix != prefix and other["name"] == league["name"] and other["division"] != league["division"]:
            return other_prefix
    return None


def league_groups(slug, categories, leagues):
    """Groups for a league category page."""
    parsed = parse_category(slug)
    if not parsed or parsed[0] not in leagues:
        return []
    prefix, season, phase = parsed
    groups = []
    seasons = sorted(
        (other for other in categories if other != slug and parse_category(other)
         and parse_category(other)[0] == prefix and parse_category(other)[2] == phase),
        reverse=True,
    )
    if seasons:
        groups.append({
            "title": "Other seasons",
            "links": [{"label": category_label(other, leagues), "url": f"category/{other}.html"} for other in seasons],
        })
    other_prefix = counterpart_prefix(prefix, leagues)
    if other_prefix is not None:
        targets = [f"{other_prefix}{season}-{phase}", f"{other_prefix}{season}-regular-season"]
        if phase == "cup":
            targets = targets[:1]
        target = next((candidate for candidate in targets if candidate in categories), None)
        if target:
            division = "Women's" if leagues[other_prefix]["division"] == "women" else "Men's"
            groups.append({
                "title": f"{division} {'cup' if phase == 'cup' else 'league'}",
                "links": [{"label": category_label(target, leagues), "url": f"category/{target}.html"}],
            })
    return groups


def team_groups(team, category, teams_by_category, teams_by_key, leagues):
    """Groups for a team page. ``team`` is a dict with name, rank, url."""
    groups = []
    table = sorted(
        (row for row in teams_by_category.get(category, []) if row["rank"]),
        key=lambda row: row["rank"],
    )
    position = next((index for index, row in enumerate(table) if team_key(row["name"]) == team_key(team["name"])), None)
    if position is not None and len(table) > 1:
        neighbours = table[max(0, position - NEIGHBOURS):position] + table[position + 1:position + 1 + NEIGHBOURS]
        if neighbours:
            groups.append({
                "title": "Around them in the table",
                "links": [{
                    "label": row["name"],
                    "url": row["url"],
                    "meta": f"#{row['rank']}",
                    "versus": {"category": category, "a": team["name"], "b": row["name"]},
                } for row in neighbours],
            })
    elsewhere = sorted(
        (row for row in teams_by_key.get(team_key(team["name"]), []) if row["category"] != category),
        key=lambda row: (parse_category(row["category"]) or ("", "", ""))[1:],
        reverse=True,
    )
    if elsewhere:
        groups.append({
            "title": f"{team['name']} in other seasons and competitions",
            "links": [{"label": category_label(row["category"], leagues), "url": row["url"]} for row in elsewhere],
        })
    return groups


def game_groups(game, games_by_pair, games_by_day, leagues):
    """Groups for a game page. ``game`` is a dict with url, home, away, category, day."""
    groups = []
    pair = frozenset((team_key(game["home"]), team_key(game["away"])))
    meetings = sorted(
        (row for row in games_by_pair.get(pair, []) if row["url"] != game["url"] and row["played"]),
        key=lambda row: row["date"], reverse=True,
    )[:MAX_MEETINGS]
    if meetings:
        groups.append({
            "title": "Earlier meetings",
            "links": [{
                "label": f"{row['home']} {row['score']} {row['away']}",
                "url": row["url"],
                "meta": f"{row['date'].strftime('%-d %b %Y')} · {category_label(row['category'], leagues)}",
            } for row in meetings],
        })
    same_day = [row for row in games_by_day.get((game["category"], game["day"]), []) if row["url"] != game["url"]]
    if same_day:
        groups.append({
            "title": "More games on this day",
            "links": [{
                "label": f"{row['home']} {row['score']} {row['away']}" if row["played"] else f"{row['home']} vs {row['away']}",
                "url": row["url"],
            } for row in same_day],
        })
    return groups


def player_groups(player_uid, team_name, team_page, roster, stats_page, league_page, league_label):
    """Groups for a player page."""
    groups = []
    teammates = [row for row in roster if row["url"] and row["url"] != f"{player_uid}.html"][:MAX_TEAMMATES]
    if teammates:
        groups.append({
            "title": f"Top scorers at {team_name}",
            "links": [{"label": row["name"], "url": row["url"], "meta": f"{row['points']} pts"} for row in teammates],
        })
    league_links = []
    if team_page:
        league_links.append({"label": team_name, "url": team_page})
    if league_page:
        league_links.append({"label": league_label, "url": league_page})
    if stats_page:
        league_links.append({"label": f"{league_label} player stats", "url": stats_page})
    if league_links:
        groups.append({"title": "Team and league", "links": league_links})
    return groups


def _score(article):
    return f"{_int(_value(article, 'home_goals', 0))}:{_int(_value(article, 'away_goals', 0))}"


def collect(generator) -> None:
    settings = generator.settings
    leagues = {league["prefix"]: league for league in settings.get("LEAGUES", []) + settings.get("COMPETITIONS", [])}

    categories = set()
    teams_by_category, teams_by_key = {}, {}
    games_by_pair, games_by_day = {}, {}
    team_articles, game_articles, player_articles = [], [], []
    stats_pages, team_by_url = {}, {}

    for article in generator.articles:
        category = article.category.shortname if getattr(article, "category", None) else ""
        kind = str(_value(article, "type"))
        if parse_category(category):
            categories.add(category)
        if kind == "team" and parse_category(category):
            name = str(_value(article, "team") or _value(article, "title"))
            row = {"name": name, "rank": _int(_value(article, "rank", 0)), "url": article.url, "category": category}
            teams_by_category.setdefault(category, []).append(row)
            teams_by_key.setdefault(team_key(name), []).append(row)
            team_articles.append((article, row))
            team_by_url[article.url] = article
        elif kind == "game" and parse_category(category) and getattr(article, "date", None):
            home, away = str(_value(article, "home_team")), str(_value(article, "away_team"))
            if not home or not away:
                continue
            row = {
                "url": article.url, "home": home, "away": away, "category": category,
                "date": article.date, "day": article.date.date(), "score": _score(article),
                "played": str(_value(article, "game_state", "played")).strip().lower() != "scheduled",
            }
            games_by_pair.setdefault(frozenset((team_key(home), team_key(away))), []).append(row)
            games_by_day.setdefault((category, row["day"]), []).append(row)
            game_articles.append((article, row))
        elif kind == "player_stats":
            phase = str(_value(article, "season_phase_key"))
            if phase:
                stats_pages[phase] = article.url
        elif kind == "player":
            player_articles.append(article)

    for rows in games_by_day.values():
        rows.sort(key=lambda row: (row["date"], row["home"]))

    generator.context["RELATED_LINKS"] = {
        slug: groups for slug in sorted(categories) if (groups := league_groups(slug, categories, leagues))
    }
    for article, row in team_articles:
        article.related_links = team_groups(row, row["category"], teams_by_category, teams_by_key, leagues)
    for article, row in game_articles:
        article.related_links = game_groups(row, games_by_pair, games_by_day, leagues)
    for article in player_articles:
        team_page = str(getattr(article, "team_page_url", "") or "")
        team_article = team_by_url.get(team_page)
        category = team_article.category.shortname if team_article else ""
        article.related_links = player_groups(
            player_uid=str(_value(article, "player_uid") or article.slug),
            team_name=str(_value(article, "team")),
            team_page=team_page,
            roster=getattr(team_article, "roster", []) if team_article else [],
            stats_page=stats_pages.get(category, ""),
            league_page=f"category/{category}.html" if category in categories else "",
            league_label=category_label(category, leagues),
        )


def register() -> None:
    signals.article_generator_finalized.connect(collect)
