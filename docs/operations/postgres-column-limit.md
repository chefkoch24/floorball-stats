# Rebuild `game_stats` below the Postgres column limit

> **Status:** code change done, rebuild in Neon open (needs Felix's go-ahead) · Code: `src/build_postgres.py`, `src/rebuild_postgres_table.py`

Postgres allows 1600 columns per table. `game_stats` in Neon had 1598 on 2026-12-27, because `points_against` holds one value per opponent and each opponent got up to four columns.

Since this change `_json_payload_frame` keeps `points_against` in `payload_json` only. New teams add no columns, so the nightly run works with the table as it is. Two free columns remain. One new team stat takes up to four columns (home and away, game and pregame), so the next new stat would still fail with `TooManyColumns`. That is why the table needs one rebuild.

`DROP COLUMN` does not help. Postgres counts dropped columns towards the limit, so the rows have to move to a new table.

## Who reads the columns

- `src/generate_markdown.py` reads `payload_json`, filtered by `source_key` (and `record_type` for `league_stats`).
- The one-off script `social/output/matchday_carousels_2026_10_31.py` (local, not in git) reads single columns such as `home_pregame_stats_games`. These columns stay.
- `src/social_media/` reads JSON files, not Postgres.
- No code reads a `points_against` column.

## Steps

1. Merge the change to `master` first. Code from before it adds the opponent columns again on its next sync. This includes `make refresh-czech-local` and any other checkout that syncs to Neon, so update those too.
2. Pick a time without a running sync. The nightly workflow starts at 23:00 Berlin time.
3. Run the dry run. It opens a read-only transaction and prints the host, the column count, the row count and the table size.

   ```bash
   .venv/bin/python -m src.rebuild_postgres_table
   ```

4. Check that the Neon project has free storage of about the printed table size. The old table stays as a backup.
5. Rebuild:

   ```bash
   .venv/bin/python -m src.rebuild_postgres_table --apply
   ```

The script reads `NEON_DATABASE_URL` or `DATABASE_URL` from the environment. It does everything in one transaction: it locks the table, copies the kept columns, compares row count and checksum, and swaps the names. It stops without a change if the table has indexes, constraints, triggers, views or grants that the copy would lose. The old table becomes `game_stats_backup_<yyyymmdd>`.

The other payload tables (`team_stats`, `playoff_team_stats` and so on) stop growing too. `--table team_stats` rebuilds one of them if that is ever needed.

## Undo

```sql
BEGIN;
ALTER TABLE game_stats RENAME TO game_stats_rebuilt;
ALTER TABLE game_stats_backup_<yyyymmdd> RENAME TO game_stats;
COMMIT;
```

Rows synced after the rebuild are only in `game_stats_rebuilt`. The next refresh writes them again.

## Clean up

After one good nightly run, delete the backup to free the storage. This cannot be undone.

```sql
DROP TABLE game_stats_backup_<yyyymmdd>;
```
