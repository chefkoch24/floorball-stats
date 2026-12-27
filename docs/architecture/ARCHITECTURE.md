# Architecture

## 1. System Overview

`floorball-stats` is a Python-based analytics and publishing pipeline for multi-league floorball data.

Primary responsibilities:
- Fetch raw match event data from Saisonmanager API.
- Fetch raw match event data from additional league backends (Sweden, Switzerland, Finland, Czech Republic, Slovakia, Latvia).
- Compute per-game and per-team statistics.
- Compute cross-league player statistics and generate canonical player pages.
- Generate Markdown content for a static site.
- Build and serve the site with Pelican.
- Optionally visualize stats in a Dash dashboard.

Canonical runtime pipeline:
- `src/pipeline.py` (or `make refresh-current-season`).
- Full-repository refresh: `make refresh-all-leagues`.

Target data architecture:
- Neon/Postgres is the canonical runtime data store.
- Local SQLite is the local mirror for inspection and debugging.
- CSV/JSON artifacts remain in the repo as transitional compatibility, exports, and test fixtures while the migration completes.


## 2. High-Level Data Flow

```text
League backends (Germany, Sweden, Switzerland, Finland, Czech Republic, Slovakia, Latvia)
    -> src/pipeline.py + backend-specific scrapers
    -> Postgres / Neon runtime tables
    -> local SQLite mirror
    -> optional CSV/JSON compatibility exports
    -> src/generate_markdown.py (prefer Postgres inputs)
    -> content/<season>-<phase>/games/*.md + content/<season>-<phase>/teams/*.md
    -> src/build_player_stats.py
    -> player_stats table (+ optional data/player_stats.csv export)
    -> src/generate_player_markdown.py + src/generate_player_stats_index_markdown.py
    -> content/players/*.md + content/player-stats/*.md
    -> Pelican (pelicanconf.py + themes/my-theme)
    -> output/ static website
```


## 3. Repository Structure

- `src/`
  - Core scraping and stats engine modules.
- `content/`
  - Pelican source content by season and type (`teams`, `liga`, `games`, `players`, `player-stats`).
- `generated/`
  - Intermediate generated Markdown files from JSON stats.
- `data/`
  - Transitional CSV/JSON artifacts and exports.
  - Derived local SQLite store (`stats.db`) for local query-heavy workflows.
- `themes/my-theme/`
  - Custom Pelican theme and templates.
- `themes/shared/`
  - Header, fonts and scripts used by both sites; `static/js/tracking.js` is the single PostHog event helper (`fbTrack`). Event names and properties: `docs/operations/analytics-events.md`. Pages must not call `posthog.capture` directly.
- `tests/`
  - Pytest unit tests for calculation primitives and engine behavior; `tests/js/` holds the node tests for `tracking.js`, run from `tests/test_tracking_js.py`.
- `dashboard/`
  - Dash app for interactive exploration (`dashboard/app.py`).
- `database/`
  - Supabase upload helper (`database/supabase_connector.py`).
- `Makefile`, `pelicanconf.py`, `publishconf.py`, `tasks.py`
  - Build/run orchestration.


## 4. Core Components

### 4.1 Ingestion: `src/scrape.py`

Purpose:
- Reads a league schedule endpoint (`leagues/<id>/schedule.json`).
- Fetches each game detail (`games/<game_id>`).
- Normalizes event rows with team names and game metadata.
- Writes normalized events into the runtime data flow, with CSV export only as a compatibility artifact where still needed.

Key output:
- Canonical event records for database ingestion.


### 4.2 Stats Core: `src/stats_engine.py` + `src/team_stats.py`

`StatsEngine`:
- Registers stat functions (`name -> callable`).
- Applies them to team-filtered events.
- Supports:
  - `aggregate_stats()` for league averages.
  - `split_by_rank()` for playoff/playdown/top4 partitions.

`TeamStats`:
- Lightweight container with dict/json serialization helpers.


### 4.3 Stat Functions + Pipeline Runner: `src/run_stats_engine.py`

Contains:
- Large set of stat functions:
  - scoring, goals against, special teams, points at periods/minutes, close-game stats, penalties, etc.
- Main runtime orchestration (`if __name__ == "__main__":`)
  - registers all stat functions,
  - computes per-game home/away stats,
  - aggregates into per-team totals,
  - computes derived ratios,
  - writes JSON outputs:
    - `data/game_stats.json`
    - `data/team_stats.json`
    - `data/team_stats_enhanced.json`
    - `data/playoff_stats.json`
    - `data/playdown_stats.json`
    - `data/top4_stats.json`
    - `data/league_averages.json`


### 4.4 Shared Utilities: `src/utils.py`

Provides reusable helpers:
- Time normalization (`transform_in_seconds`).
- Points logic (`add_points`).
- Powerplay/boxplay penalty helpers.
- Safe division and slug generation.
- Markdown conversion helpers for game/team stats.

### 4.5 Orchestration: `src/pipeline.py`

Single entrypoint that executes:
- scrape events,
- compute stats JSON artifacts,
- sync Postgres and/or SQLite derived stores,
- generate markdown directly into website content tree.

Supports `--skip_scrape` for local/e2e runs from existing CSV.

Season-specific source IDs/URLs live in `config/leagues/<league>-<season>[-playoffs].json`.
The Makefile selects them via `CURRENT_SEASON`; `pelicanconf.py::SEASONS` drives navigation,
home page and article paths. A season rollover touches only those three places (see README).

Season guard (`src/season_guard.py`): fliiga.com always shows the current season at the same address, so a run
of an old config fetches the new schedule. Before anything is built or stored, all game dates must lie between
1 July and 30 June of the season label (cups: from 1 May). One game outside raises `ForeignSeasonError` and the
stored data stays as it is. The pipeline renames a rejected scrape to `<csv>.rejected`. The Finland scraper checks
before it writes its CSV, and `sync_pipeline_outputs` checks again before it connects to Postgres.


### 4.6 Player Stats Pipeline

- `src/build_player_stats.py`
  - builds canonical player stats from backend artifacts, with optional CSV export
- `src/generate_player_markdown.py`
  - generates canonical player pages in `content/players/`
- `src/generate_player_stats_index_markdown.py`
  - generates season ranking pages in `content/player-stats/`

Integration invariants for new backends:
- Every backend must emit a stable season prefix (`de`, `se`, `ch`, `fi`, `cz`, `sk`, `lv`, `wfc`, `cc`/`ccw` (IFF Champions Cup), etc.) because downstream player-stat exports, markdown generation, and cleanup logic key off that prefix.
- Women's leagues reuse their country's backend with the country prefix plus `w` (`sew` = SSL Damer). Add the prefix to `LEAGUES` (with `'division': 'women'`, which drives the men/women navigation switch and home page groups) and `COUNTRY_LABELS` in `pelicanconf.py` and to `LEAGUE_INFO`; prefixes may be at most 3 letters (`FILE_PATTERN`, `_season_prefix`).
- Every backend must register a `source_system` and league label in `src/build_player_stats.py::LEAGUE_INFO`; otherwise player stat export and player page generation will silently ignore the new backend.
- Event-only feeds are not enough for canonical player `games` counts. If the source exposes rosters or lineups, the backend must provide a second participation source and merge it with event rows.
- Participation rows must dedupe per match appearance, not just per player. For tournament/roster imports this means keeping `game_id` in the intermediate identity so multi-game appearances do not collapse into one phase row.
- Cups (domestic cup competitions) are not a backend but a phase of an existing league prefix: model them as `phase = 'cup'` (4.6d), never as extra games in `regular-season` or `playoffs`.
- Tournament seasons must be modeled explicitly. If a backend represents one tournament with multiple internal stages, the player page layer must be told whether to show season-phase splits or one combined tournament season.
- Merge behavior must preserve canonical player pages. Partial exports for one backend must merge into the global player history instead of overwriting club seasons from other leagues.
- Fallbacks must degrade narrowly. A single failed lineup/roster request must not discard an entire season-phase worth of player participation data.
- New backends should provide a focused `make refresh-<backend>` target and, if player data is supported, matching `refresh-player-stats-<backend>` and `refresh-player-pages-<backend>` targets.
- New backends should be database-first. CSV compatibility is allowed, but a backend is not integrated unless the Postgres/Neon path is correct.
- New backends are only considered integrated when tests cover:
  - raw event normalization,
  - player game counting from participation data,
  - merge behavior into canonical player pages,
  - tournament aggregation rules if applicable.

### 4.6a Share Assets: `plugins/share_assets.py`

Pelican plugin (build time, no pipeline step). For game and team articles of `CURRENT_SEASON` it renders a 1200x630 `og:image` card into `output/og/` and writes one iCalendar feed per team (regular season and playoffs) into `output/calendar/`. Other pages use `og/default.png`. Cards are cached in `.cache/og` by content hash; bump `RENDER_VERSION` after changing the drawing code.

### 4.6b Design System and Tailwind

The visual design lives in `themes/my-theme/design-system/` (`tokens.json` and the brand book `README.md`, mirrored in the published design system artifact). `make css` turns `tokens.json` into `static/css/src/tokens.css` (`scripts/build_design_tokens.py`) and compiles `static/css/src/app.css` (Tailwind v4: tokens as the only colours, `fs-` component classes in `components.css`) into `static/css/app.css`. The compiled file is committed, so the Netlify build stays Python-only. Every page loads only `app.css` (no Bootstrap). New markup uses the `fs-` components and Tailwind utilities; `compat.css` restyles the older content classes (`panel`, `tile`, `data-table`, event timeline, playoff bracket) with the tokens and should not grow. `chrome.css` holds header, league menu, dialogs and footer. Charts read their colours from `window.fsColors()` (base.html).

### 4.6c Insights: `plugins/insights.py`

Pelican plugin (build time, no pipeline step), fed by the published game articles of all seasons in `SEASONS`:
- `src/player_insights.py` reads every game's `game_events_b64` and flags game-winning, go-ahead, equalizing, overtime and clutch goals (tie or lead in the last ten minutes or overtime; Czech feeds use an absolute game clock, penalty-shootout goals never count). It aggregates clutch lines per player (all tracked games, season key like `se-26-27`, category) and scoring duos (assist → goal, both directions) per category and team. Leagues without player ids (women's leagues) form duos by name.
- `src/power_rankings.py` runs an Elo chain per category prefix over all seasons (regular season and playoffs in date order), stores the pre-game win probability of every game and simulates the rest of the current regular season (`numpy`, fixed seed per category, rating uncertainty per simulated season). With a playoff config (`playoff_teams_count` or the first round of `playoff_rounds`) it also plays the bracket for title odds; without one, playoff and title columns stay empty. Points per result and the overtime share come from the league's own results. The Elo parameters and how they were chosen are documented in the module docstring.

- `src/game_flow.py` turns a finished game's goals into the live win chance line (pre-game Elo chance, goal difference, time left; weights fitted on all games, see its docstring), lead changes, key moments and an excitement value for the game story on game pages.
- `src/stakes.py` reads the per-game outcomes `power_rankings.simulate_season(stakes=...)` records and writes one templated sentence on what an upcoming game decides (no language model); the plugin picks the game of the week from them.
- `src/team_trends.py` makes one pass over a season phase's games for streaks, season records, goal timing, comebacks and leads, crowds and team goals (for players' share of team goals). The plugin also builds "Biggest crowds" and "Share of team goals" boards as `INSIGHTS_BOARDS`, which `templates/leaders.html` shows next to `LEADERBOARDS` (Pelican calls plugin handlers in no fixed order, so plugins never read each other's context).
- `src/standings_history.py` rebuilds the table after every round of each regular season (a round is a block of game days at most two days after its first day, since the sources publish no round numbers; ties by points, goal difference, goals; the last round takes the official ranks) for the table history charts on league and team pages.

The plugin attaches `clutch`/`partners`/`player_trends` to player articles, `power`/`duos`/`clutch_players` to current-season team articles, `table_history` and `trends` to team articles, `game_story` (played) or `stake` (upcoming) to game articles, the head-to-head `matrix`, `records`, `leads` and `game_of_week` to `LEAGUE_INSIGHTS`, `win_probability` to game articles (once both teams have three rated games) and labels decisive goals inside `game_events_b64`; league pages read `LEAGUE_INSIGHTS[category slug]` from the template context. Templates use the macros in `themes/my-theme/templates/insights.html`. Every definition lives on the "How our stats work" page (`content/pages/stats-explained.md` with `templates/stats_explained.html`), which reads its numbers from `INSIGHTS_MODEL` in the template context; keep it in step when a definition changes. The functions in `src/` are pure, so a pipeline step can later persist ratings and projections to Neon.

### 4.6d Head to head: `plugins/team_versus.py` + `src/team_versus.py`

Pelican plugin (build time, no pipeline step) behind `/head-to-head.html` (`content/pages/head-to-head.md`, `templates/team_versus.html`). It reads the played game articles of every league in `LEAGUES` (all seasons in `SEASONS`, regular season and playoffs) and writes one `head-to-head/<league>.json` per league (`se`, `ch`, `de`, `sew`, ...) with every pair of teams that met. The page loads the file of the chosen league and draws the pair in the browser; the URL (`?league=ch&a=...&b=...`) is shareable. One file per league instead of one page per pair keeps the build flat (a 12-team league has 66 pairs, all leagues together several hundred pages) and lets visitors pick any two teams.

- The pure calculation is `src/team_versus.py` (results, record, scorers, penalties, goals by minute, special teams of a pair). Goals, penalties and players come from `game_events_b64` (a copy of the `events` rows, so the Netlify build needs no database), powerplay/boxplay counts from the per-game fields of the game markdown.
- Time with a man up or down uses `powerplay_seconds`/`boxplay_seconds` from the game markdown when the pipeline has written them; otherwise `man_advantage_seconds` rebuilds the events frame and calls `run_stats_engine.stat_powerplay_seconds` when that stat exists. Without either the page hides the two rows.
- Entry points: team pages get `article.versus` (record against every other team of the same season phase, computed from the league payload by `team_versus.team_rows`, one row per opponent the team has met, so the page grows by about 12 table rows) rendered by `insights.team_versus`; league pages show a "Compare two teams" chip via `HEAD_TO_HEAD_LEAGUES`, and every cell of the league head-to-head matrix links to its pair. The league cards on the home page, the header of team pages (one team preselected) and game pages (both teams of the game) link there too. All of them build the URL with the `versus_link.html` macro, which returns an empty string for leagues without comparison data, and link to `head-to-head.html?league=<key>&a=<team>&b=<team>`, which the page reads on load.
- Teams are matched by name; a game carries `phase` (`regular-season` or `playoffs`). Cup games (`phase = 'cup'`, 4.6f) are skipped, so the head to head and the team records only hold league games; including them would need a phase filter on the page.

### 4.6e Player Comparison: `plugins/player_compare.py`

Pelican plugin (build time, no pipeline step) behind `/compare-players.html` (`content/pages/compare-players.md`, template `player_compare.html`). It writes `output/compare-players/index.json` (one short row per player, for the search) and `output/compare-players/<player uid>.json` (latest season and career totals, clutch and share of team goals) from the published player pages, after the `insights` handlers ran. The page holds no players: `static/js/player-compare.js` loads the index when a search box gets focus and one small file per chosen player, so the page and a comparison stay small although there are more than 4,600 player pages. Selection lives in the URL (`?a=<uid>&b=<uid>`); the player page links to it with itself as player A. The data shapes are in `src/player_compare.py`, the search and the comparison rows in the script (tested in `tests/js/player-compare.test.js`). Events: `docs/operations/analytics-events.md`.

### 4.6f Cups: `src/competitions.py`

National cups are a third season phase, `cup`, per league prefix (`ch-26-27` + `cup`). The contract:
- Event rows carry `competition_name`, `tournament_stage_type` (`elimination`, `group-stage`) and `tournament_stage_label` (round name); `phase = 'cup'` in `events`, source key `data_<prefix>-<season>_cup`, category `<prefix><season>-cup` (`is_cup_phase`, `is_cup_category`).
- Cups never feed league data. Standings, league averages, leaders, power rankings, table history and the player rankings (`generate_player_stats_index_markdown` skips `cup`) only read `regular-season` and `playoffs`. Player stats are the one place that does read the cup: `build_player_stats_postgres` computes `cup` rows like league rows and keeps only those of players with a league row for the same club and season (`match_cup_rows`, same `player_uid`); cup players from lower leagues have no page and are left out and counted in the log, no page of their own is made for them.
- A cup publishes game pages only (`generate_markdown_files` returns no team or league pages for it); `plugins/seo.py` links the teams of a cup game to the league's team pages; `templates/cup.html` lists a cup by round.
- Sources and the countries without one are in the README ("Cups"). Per-backend cup scraping lives in the backend's scraper (`cup=True` / `phase='cup'`, Finland: `scrape_torneopal.py`, which reads the result service's own JSON through headless Chrome) and `pipeline._scrape_cup`; configs set `cup.competition_name` and the backend selector.
- The insights plugin gives a played cup game a Game story (`_attach_cup_stories`), drawn from its goals and starting at an even chance, because cup teams have no ratings; it gets no win probability, power ranking or stakes.
- Player pages: `current_*` adds up the season over all competitions (regular season, playoffs, cup), `cup_games/goals/assists/points/pim` hold the cup alone, `history_rows_csv` has a `<season>|cup|...` row, and the boxes on top of the page show the current season (`career_*` stays league only, which is what the player comparison and the search index read; the comparison also subtracts `cup_*` from the latest season). Team pages get `article.cup_games` from `plugins/cup_games.py` (section "Cup": round, opponent, result, report); the team's own figures stay league only.
- Open: the team-page switch "include cup" for the team statistics. It needs per-team cup aggregates next to the league aggregates (see BACKLOG).

### 4.7 Markdown Generation: `src/generate_markdown.py`

Reads:
- `data/game_stats.json`
- `data/team_stats_enhanced.json`

Produces:
- markdown files in configurable output directories (canonical target: `content/<season>-<phase>/...`).

### 4.7a Derived SQLite Store: `src/build_sqlite.py`

Purpose:
- Keep a local file-based relational view of the current repository state.
- Load event artifacts into an `events` table.
- Load derived game/team/league stats emitted by the pipeline into queryable SQLite tables.
- Load player stats into `player_stats`.

Important constraint:
- SQLite is a derived local mirror, not the primary runtime source of truth.
- Postgres/Neon is the intended canonical runtime store.
- CSV is a compatibility and testing layer, not the target architecture for new integrations.


### 4.8 Site Build: Pelican (`pelicanconf.py`, `themes/my-theme`)

Responsibilities:
- Categorize and render season content.
- Custom templates for:
  - articles,
  - teams,
  - games,
  - category pages.
- Build static output via Pelican CLI / Make targets.


### 4.8a Main site: floorballconnect.com (`connect/`, `themes/connect`)

The main site (www.floorballconnect.com) is a second, small Pelican site in the same
repository. It replaced the Softr site and shares the design system with the stats site:
`themes/connect/static/css/src/app.css` imports the tokens, components and chrome of
`themes/my-theme`, so colours, type, dark mode and header look the same on both domains.

- Content lives in Notion (edited there; stick and blade reviews arrive from the Tally
  forms). `scripts/sync_connect_notion.py` reads the databases listed in
  `connect/notion.json` with `NOTION_TOKEN` and writes `connect/data/<collection>.json`;
  without the token the committed data is used. Per collection an optional `filter` keeps
  only finished pages (status "Done", reviews "Published"); known records keep their
  committed order and new ones are appended. Page bodies are read only for the collections
  that show one (drills, guides, lexicon, watch, documentaries). `scripts/import_connect_softr.py` did the
  one-time import from the Softr site in the same format.
- Notion file links expire after an hour, so both scripts download images into
  `connect/content/images` (WebP, max 1400 px).
- Reviewers who chose to stay anonymous lose name and Instagram handle at import; only the
  fields a review page shows are kept.
- `connect/connect_content.py` defines the collections (URL, menu group, facet, card style)
  and turns a record into a template item. `connect/plugins/connect_pages.py` writes one
  list page per collection and one page per record, the Softr redirects
  (`/floorball-stick-details?recordId=<id>` → new page, 301) and `sitemap.xml`.
- URLs keep the Softr list paths (`/floorball-sticks/`), records get
  `/floorball-sticks/<brand>-<name>/`.
- Deployment: the stats site's Netlify site serves both domains. `plugins/connect_site.py`
  builds `connect/` into `output/connect-site/` on every publish build (after a Notion sync
  when `NOTION_TOKEN` is set) and writes domain rules into `output/_redirects`:
  `https://www.floorballconnect.com/*` is rewritten (200) to `/connect-site/`, the Softr URLs
  redirect on that domain and `floorballconnect.com` redirects to www. The domains only need
  to be added to the Netlify site. Previews (`make preview`) build it into `/connect-preview/` with
  preview links and no domain rules.

### 4.9 Visualization + DB

- `dashboard/app.py`
  - Dash app over `data/processed_stats.csv`.
  - Charts for goals, special teams, matchup matrix, and table filtering.
- `database/supabase_connector.py`
  - Optional ETL helper pushing team/stats data into Supabase.


## 5. Runtime Interfaces and Contracts

### Input Contract (event rows)
Expected columns used by stat functions include:
- `game_id`, `event_type`, `event_team`
- `home_team_name`, `away_team_name`
- `home_goals`, `guest_goals`
- `period`, `sortkey`
- optional: `penalty_type`, `goal_type`

Additional contract for backends that feed player stats:
- Required identity columns for event-based exports:
  - `game_id`
  - `home_team_name`
  - `away_team_name`
- Strongly preferred metadata:
  - `game_date`
  - `game_start_time`
  - `game_status`
  - `venue`
  - `venue_address`
- If the source supports tournament semantics, include:
  - `tournament_stage_type`
  - `tournament_stage_label`
  - `tournament_group`
  - `tournament_round`
  - `tournament_round_order`

These fields let downstream code:
- separate scheduled vs played matches,
- count player appearances from lineup feeds,
- keep elimination rounds in source order,
- aggregate tournament player pages without custom one-off parsing.

Database-first integration contract:
- New backends should satisfy the runtime table contracts first.
- CSV should be treated as a fixture/export surface for local testing and compatibility only.

### Output Contract (team stats)
Per-team objects include base counting metrics plus derived ratios, for example:
- `points`, `goals`, `goals_against`, `goal_difference`
- period split metrics
- powerplay/boxplay efficiencies
- ranking-related splits


## 6. Build and Execution Paths

Current expected commands:
- Site build:
  - `make html`
  - `make devserver`
- Data refresh target:
  - `make refresh-current-season`
  - `make refresh-all-leagues`

Testing:
- `pytest -q`

### 6.1 Backend-Readiness Checklist

Before treating a new backend as "works out of the box", verify all of the following:
- Scrape path:
  - `src.pipeline` can run the backend directly or via `--league_config`
  - the backend populates the runtime database path correctly
- Stats path:
  - `src/run_stats_engine.py` can build game/team outputs without backend-specific post-processing in templates
- Player stats path:
  - `src/build_player_stats.py` recognizes the prefix
  - `games` counts come from lineups/rosters when available, not only scoring events
  - per-match dedupe is correct
- Player page path:
  - `src.generate_player_markdown.py` merges partial backend exports into canonical player history
  - tournament seasons are combined when the competition is structurally one tournament
- Ranking page path:
  - `src.generate_player_stats_index_markdown.py` emits the right season/phase or tournament page shape
- Site path:
  - Pelican category labels and navigation make sense without hand-edited per-backend exceptions
- DB path:
  - `make refresh-sqlite` and `make refresh-postgres` can ingest the new artifacts without schema drift
- Compatibility path:
  - if CSV export still exists for that backend, it matches the expected naming and can be used as a fallback/test fixture
- Tests:
  - a regression test exists for the backend's player appearance counting and any tournament-specific aggregation rule


## 7. Testing Strategy

Current test suite (`tests/`) validates:
- Utility correctness (`safe_div`, `add_points`, penalty expansion, time conversion).
- Engine behavior (`aggregate_stats`, `split_by_rank` ordering).
- Core points logic in modular runner (`stat_points`, minute snapshots, away points, points-against map).
- End-to-end local pipeline (stats JSON + markdown creation under `content/...`).

Current status:
- Unit tests focus on deterministic calculation kernels.
- No integration/e2e snapshot test yet for full-season outputs.


## 8. Remaining Debt

1. Some refresh paths still rely on upstream third-party sites and APIs with inconsistent latency/blocking behavior, which is operational risk rather than architectural complexity.

### SEO publishing contract

`plugins/seo.py` prepares SEO metadata after all article/page generators have
finished enrichment, then writes Stats `sitemap.xml`, `robots.txt` and
`seo-report.json`. Player aliases retain their readable pages for compatibility,
but use the canonical identity in metadata and receive host-specific permanent
redirects. Alias and technical URLs are excluded from the sitemap. Only explicit
`Modified` metadata can become `lastmod`; fixture dates are not update timestamps.
A missing trustworthy modification time is represented by omitting that optional
field. Future runtime timestamps should come from actual publication/payload
changes in Neon, not a scrape or build heartbeat.

`connect/plugins/connect_pages.py` owns the main-site sitemap. Collection canonical
URLs end with `/`; Stats retains `.html`. Netlify Pretty URLs rewriting is disabled
so HTML links agree with both policies. Existing Softr redirects and domain rewrites
remain active. Product ratings in JSON-LD use the same visible submitted reviews as
the page; absent ratings or venue data must never be fabricated.

`scripts/check_seo.py` validates the two-domain production output without fetching
league data: sitemap/canonical/indexing agreement, JSON-LD syntax, page metadata,
internal targets and lexicon reachability. `.github/workflows/seo-check.yml` runs it
for PRs. Search Console submission remains a post-deployment action documented in
`docs/operations/google-reindexing.md`.

Both websites render `themes/shared/templates/site_header.html` and copy the logo
and menu behavior from `themes/shared/static/`. Shared header CSS lives in
`themes/my-theme/static/css/src/chrome.css`, imported by both theme builds. Stats
keeps one header row: the Stats dropdown contains league navigation, Explore also
contains Stats links, and the search icon stays in the header. Feedback is reachable
from Explore and the footer.
Main-site collection definitions also populate the Stats Explore menu. Run both
`npm run css` and `npm run css:connect` after changing shared chrome styles.
