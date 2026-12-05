# Mobile layout

> **Status:** partly shipped · Backlog: [Mobile layout](../../BACKLOG.md#open) · Code: `themes/my-theme/templates/`, `themes/my-theme/static/css/src/`, `src/generate_wfc_tournament_page.py`

## Goal

Every page reads well on a 375 px phone screen: no column that a reader needs sits off screen, a schedule shows more than four games per screen, and nothing overlaps.

## Audit of 2026-12-05

Checked on the live site at 375 × 812: home, league (SSL), cup, Champions Cup playoffs, team, game, player, player list, leaders, head to head, WFC 2026 hub.

| Page | Finding | Fix |
|---|---|---|
| League, cup, WFC, home | Every game was its own card, about 150 px high; the date stood in the day heading and again in each card. The SSL game list was 7,000 px long. On the home page "Today's games" was a sideways strip that showed one and a half cards. | On phones a game is one row: kickoff or result status (and the WFC group) on the left, both teams in the middle, the score on the right, about 65 px. The games of a day share one bordered list; the date in the row is hidden under a day heading. The SSL list is 4,300 px. The home page lists the day's games by league instead of the strip, so all six WFC games of a day fit one phone screen. |
| Team | The schedule was a five-column table: dates wrapped (`2026-` / `10-31`), team names wrapped, the Details column sat off screen. The schedule was at the very end of the page. | Schedule rows: date, `vs`/`@` opponent with crest, score from the team's view with W/L pill. Results and Upcoming tabs under one "Games" heading. Jump links (Games, Cup, Players) under the header. Cup games use the same rows. |
| Game | A portrait logo grew to 60 px in a 44 px crest and covered the team name in the scoreboard. Each goal in the event list took about 120 px. | Crest has one fixed grid cell, so logos stay inside (fixes every crest on the site). On phones a goal is a compact block: minute, team and score on one line, scorer and assist below. The event list of a 15-goal game went from 2,400 px to 1,760 px. |
| Player list (`category.html`, `player_stats.html`) | Points and PIM were off screen; team names wrapped. | Team moves under the player name on phones, short column heads (G, A, PTS, PIM). |
| WFC hub | The game schedule was a six-column table inside a collapsed block; panels inside the page panel left 275 px for tables; flags wrapped above country names. | Generator writes match rows grouped by day (group stage) and by round (elimination), open by default. Nested panels keep less padding on phones; a flag stays beside its name. |
| League | "Powerplay explained" links touched the next heading. | Spacing below the links. |
| All tables | 12 px side padding per cell. | 10 px on phones. |

## Not done

- Long pages: league pages are about 20,000 px on a phone, team pages about 10,000 px. Jump links exist on both; collapsing rarely used sections is a separate decision.
- Player page career table is 1,100 px wide and scrolls sideways.
- Playoff bracket scrolls sideways on phones.
