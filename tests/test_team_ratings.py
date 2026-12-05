from src import team_ratings as tr
from src.team_ratings import Game


def _round_robin(teams, score):
    return [Game(home, away, *score(home, away)) for home in teams for away in teams if home != away]


def test_equal_teams_get_the_league_average():
    result = tr.league_ratings(_round_robin(["A", "B", "C", "D"], lambda h, a: (3, 3)))
    assert result["average"] == 3
    for row in result["rows"]:
        assert abs(row["offense"] - 3) < 1e-6 and abs(row["defense"] - 3) < 1e-6 and abs(row["net"]) < 1e-6


def test_goals_against_a_strong_defense_count_for_more():
    # S concedes little, W a lot. A met only S, B only W, and both scored 3 per game.
    games = _round_robin(["S", "W", "X", "Y"], lambda h, a: (2 if a == "S" else 7 if a == "W" else 4, 2 if h == "S" else 7 if h == "W" else 4))
    games += [Game("A", "S", 3, 3), Game("S", "A", 3, 3), Game("A", "S", 3, 3),
              Game("B", "W", 3, 3), Game("W", "B", 3, 3), Game("B", "W", 3, 3)]
    rows = {row["team"]: row for row in tr.league_ratings(games)["rows"]}
    assert rows["A"]["goals_for_per_game"] == rows["B"]["goals_for_per_game"] == 3
    assert rows["A"]["offense"] > rows["B"]["offense"]
    assert rows["S"]["defense_rank"] == 1


def test_ranks_order_and_scatter_positions():
    strength = {"A": 5, "B": 4, "C": 3, "D": 2}
    games = _round_robin(list(strength), lambda h, a: (strength[h], 6 - strength[h]))
    result = tr.league_ratings(games, {"A": "a.html"})
    assert [row["team"] for row in result["rows"]] == ["A", "B", "C", "D"]
    top = result["rows"][0]
    assert top["url"] == "a.html" and top["offense_rank"] == 1 and top["defense_rank"] == 1 and top["net_rank"] == 1
    assert all(0 <= row["x"] <= 100 and 0 <= row["y"] <= 100 for row in result["rows"])
    # Strong defense sits higher up the chart.
    assert top["y"] > result["rows"][-1]["y"]


def test_small_samples_and_goalless_leagues_give_none():
    assert tr.league_ratings([Game("A", "B", 3, 2)] * (tr.MIN_GAMES - 1)) is None
    assert tr.league_ratings([Game("A", "B", 0, 0)] * tr.MIN_GAMES) is None


def test_teams_with_too_few_games_are_left_out_of_the_rows():
    games = _round_robin(["A", "B", "C"], lambda h, a: (3, 2)) * 2 + [Game("A", "N", 4, 1)]
    teams = {row["team"] for row in tr.league_ratings(games)["rows"]}
    assert teams == {"A", "B", "C"}
