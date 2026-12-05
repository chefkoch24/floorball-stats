import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "plugins"))

import related_links as rl  # noqa: E402

LEAGUES = {
    "se-": {"prefix": "se-", "name": "Sweden", "title": "Sweden · SSL", "division": "men"},
    "sew-": {"prefix": "sew-", "name": "Sweden", "title": "Sweden · SSL Damer", "division": "women"},
    "": {"prefix": "", "name": "Germany", "title": "Germany · 1. FBL Herren", "division": "men"},
    "cc-": {"prefix": "cc-", "name": "Champions Cup", "title": "IFF Champions Cup", "division": "men", "competition": True},
}


def test_parse_category_handles_prefixless_germany_and_rejects_other_slugs():
    assert rl.parse_category("26-27-regular-season") == ("", "26-27", "regular-season")
    assert rl.parse_category("sew-26-27-cup") == ("sew-", "26-27", "cup")
    assert rl.parse_category("se-26-27-regular-season-players") is None
    assert rl.parse_category("wfc-2026-regular-season") is None


def test_category_label_names_cups_by_country_not_by_league():
    assert rl.category_label("se-26-27-regular-season", LEAGUES) == "Sweden · SSL 26/27"
    assert rl.category_label("se-25-26-playoffs", LEAGUES) == "Sweden · SSL 25/26 Playoffs"
    assert rl.category_label("sew-26-27-cup", LEAGUES) == "Sweden Cup Women 26/27"
    assert rl.category_label("cc-26-27-playoffs", LEAGUES) == "IFF Champions Cup 26/27"


def test_league_groups_link_other_seasons_and_the_other_division():
    categories = {"se-26-27-regular-season", "se-25-26-regular-season", "se-25-26-playoffs", "sew-26-27-regular-season"}
    groups = rl.league_groups("se-26-27-regular-season", categories, LEAGUES)
    assert [group["title"] for group in groups] == ["Other seasons", "Women's league"]
    assert groups[0]["links"][0]["url"] == "category/se-25-26-regular-season.html"
    assert groups[1]["links"][0]["url"] == "category/sew-26-27-regular-season.html"


def test_league_groups_fall_back_to_regular_season_of_the_other_division():
    categories = {"se-25-26-playoffs", "sew-25-26-regular-season"}
    groups = rl.league_groups("se-25-26-playoffs", categories, LEAGUES)
    assert groups == [{"title": "Women's league", "links": [{"label": "Sweden · SSL Damer 25/26", "url": "category/sew-25-26-regular-season.html"}]}]


def _team(name, rank, category="se-26-27-regular-season"):
    return {"name": name, "rank": rank, "url": f"{name.lower()}-{category}.html", "category": category}


def test_team_groups_list_table_neighbours_and_the_club_elsewhere():
    table = [_team(name, rank) for rank, name in enumerate(["A", "B", "C", "D", "E", "F"], start=1)]
    old = _team("C", 3, "se-25-26-regular-season")
    women = _team("C", 1, "sew-26-27-regular-season")
    by_category = {"se-26-27-regular-season": table}
    by_key = {rl.team_key(row["name"]): [row] for row in table}
    by_key[rl.team_key("C")] += [old, women]

    groups = rl.team_groups(table[2], "se-26-27-regular-season", by_category, by_key, LEAGUES)

    neighbours = groups[0]["links"]
    assert [link["label"] for link in neighbours] == ["A", "B", "D", "E"]
    assert neighbours[0]["versus"] == {"category": "se-26-27-regular-season", "a": "C", "b": "A"}
    assert [link["label"] for link in groups[1]["links"]] == ["Sweden · SSL Damer 26/27", "Sweden · SSL 25/26"]


def _game(home, away, day, category="se-26-27-regular-season", played=True):
    date = datetime(2026, 11, day, 19, 0)
    return {"url": f"{home}-{away}-{day}.html", "home": home, "away": away, "category": category,
            "date": date, "day": date.date(), "score": "3:2", "played": played}


def test_game_groups_list_earlier_meetings_and_same_day_games():
    game = _game("A", "B", 20)
    earlier = _game("B", "A", 3)
    future = _game("A", "B", 28, played=False)
    other = _game("C", "D", 20, played=False)
    by_pair = {frozenset((rl.team_key("A"), rl.team_key("B"))): [game, earlier, future]}
    by_day = {("se-26-27-regular-season", game["day"]): [game, other]}

    groups = rl.game_groups(game, by_pair, by_day, LEAGUES)

    assert [link["url"] for link in groups[0]["links"]] == [earlier["url"]]
    assert groups[0]["links"][0]["label"] == "B 3:2 A"
    assert groups[1]["links"] == [{"label": "C vs D", "url": other["url"]}]


def test_player_groups_skip_the_player_and_link_team_and_league():
    roster = [{"name": "Me", "url": "player-me.html", "points": 9}, {"name": "Mate", "url": "player-mate.html", "points": 7},
              {"name": "No page", "url": "", "points": 5}]
    groups = rl.player_groups("player-me", "Team X", "team-x.html", roster, "stats.html",
                              "category/se-26-27-regular-season.html", "Sweden · SSL 26/27")
    assert groups[0]["links"] == [{"label": "Mate", "url": "player-mate.html", "meta": "7 pts"}]
    assert [link["url"] for link in groups[1]["links"]] == ["team-x.html", "category/se-26-27-regular-season.html", "stats.html"]


def test_player_groups_are_empty_without_team_or_league():
    assert rl.player_groups("player-me", "", "", [], "", "", "") == []


def test_league_groups_name_the_other_cup_a_cup():
    groups = rl.league_groups("se-26-27-cup", {"se-26-27-cup", "sew-26-27-cup"}, LEAGUES)
    assert groups == [{"title": "Women's cup", "links": [{"label": "Sweden Cup Women 26/27", "url": "category/sew-26-27-cup.html"}]}]
