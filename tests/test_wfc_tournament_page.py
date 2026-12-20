from src.generate_wfc_tournament_page import GameRow, _build_page_content, _game_card_html, final_standings


def _game(**overrides) -> GameRow:
    values = dict(
        title="Finland vs Sweden",
        slug="1-finland-vs-sweden-wfc-2026-regular-season",
        home_team="Finland",
        away_team="Sweden",
        home_goals="0",
        away_goals="0",
        date="2026-12-05",
        start_time="15:00",
        group="Group A",
        round_label="",
        result_string="",
        ingame_status="",
        home_ot_goals="0",
        away_ot_goals="0",
        home_ps_goals="0",
        away_ps_goals="0",
        season="wfc-2026",
        game_state="scheduled",
    )
    values.update(overrides)
    return GameRow(**values)


def test_scheduled_game_shows_kickoff_and_no_score():
    card = _game_card_html(_game(), label="Group A")
    assert 'class="fs-match"' in card
    assert "fs-status--final" not in card
    assert "Group A" in card
    assert card.count(">–</span>") == 2


def test_played_game_shows_final_score_and_marks_the_loser():
    card = _game_card_html(_game(game_state="played", home_goals="3", away_goals="4", away_ot_goals="1"))
    assert "Final · OT" in card
    assert '<span class="fs-match__loser">3</span>' in card
    assert "<span>4</span>" in card


def test_group_games_are_grouped_by_day():
    games = [_game(), _game(slug="2-a-vs-b", date="2026-12-06"), _game(slug="3-c-vs-d")]
    page = _build_page_content([], games, [], title="IFF WFC 2026", season="wfc-2026")
    assert page.count("fs-match-list--by-day") == 2
    assert "Saturday 05 December 2026" in page
    assert "Sunday 06 December 2026" in page


def _placement(round_label, home, away, home_goals, away_goals, **overrides):
    values = dict(round_label=round_label, home_team=home, away_team=away, home_goals=home_goals,
                  away_goals=away_goals, game_state="played", group="")
    values.update(overrides)
    return _game(**values)


def test_final_standings_come_from_the_placement_games():
    games = [
        _placement("Semi-final 1", "Sweden", "Switzerland", "7", "2"),
        _placement("Final", "Sweden", "Czechia", "1", "2"),
        _placement("3rd place", "Switzerland", "Finland", "4", "6"),
        _placement("5th Place", "Latvia", "Slovakia", "5", "4", away_ot_goals="0", home_ot_goals="1"),
        _placement("15th place", "Canada", "Singapore", "4", "4", home_ps_goals="2", away_ps_goals="1"),
    ]
    assert final_standings(games) == [
        (1, "Czechia"), (2, "Sweden"), (3, "Finland"), (4, "Switzerland"),
        (5, "Latvia"), (6, "Slovakia"), (15, "Canada"), (16, "Singapore"),
    ]
    page = _build_page_content([], [], games, title="IFF WFC 2026", season="wfc-2026")
    assert 'id="final-standings"' in page
    assert page.index("Final standings") < page.index('panel-title">Elimination')


def test_no_final_standings_before_the_final():
    games = [
        _placement("3rd place", "Switzerland", "Finland", "4", "6"),
        _placement("Final", "Sweden", "Czechia", "0", "0", game_state="scheduled"),
    ]
    assert final_standings(games) == []
    assert "Final standings" not in _build_page_content([], [], games, title="IFF WFC 2026", season="wfc-2026")
