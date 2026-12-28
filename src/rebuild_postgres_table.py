"""Rebuild a derived Postgres table without its per-opponent columns.

Postgres counts dropped columns towards its limit of 1600, so DROP COLUMN does not help: the rows
have to move to a new table. Without --apply the script only reads. Runbook:
docs/operations/postgres-column-limit.md
"""

import argparse
import os
import re
from datetime import date

import psycopg
from psycopg import sql

from src.build_postgres import PER_OPPONENT_KEY

PAYLOAD_TABLES = [
    "game_stats",
    "team_stats",
    "playoff_team_stats",
    "playdown_team_stats",
    "top4_team_stats",
    "league_stats",
]
COLUMN_LIMIT = 1600
# home_stats_points_against_<opponent>, points_against_<opponent>, stats_points_against_<opponent>
PER_OPPONENT_COLUMN = re.compile(rf"(^|_){PER_OPPONENT_KEY}(_|$)")


def split_columns(columns: list[str]) -> tuple[list[str], list[str]]:
    """Return (kept, removed) and keep the order."""
    kept = [column for column in columns if not PER_OPPONENT_COLUMN.search(column)]
    removed = [column for column in columns if PER_OPPONENT_COLUMN.search(column)]
    return kept, removed


def _scalar(cur: psycopg.Cursor, query, params: tuple = ()):
    cur.execute(query, params)
    return cur.fetchone()[0]


def _table_oid(cur: psycopg.Cursor, table: str) -> int | None:
    return _scalar(cur, "SELECT to_regclass(%s)::oid", (table,))


def _columns(cur: psycopg.Cursor, oid: int) -> list[str]:
    cur.execute(
        "SELECT attname FROM pg_attribute WHERE attrelid = %s AND attnum > 0 AND NOT attisdropped ORDER BY attnum",
        (oid,),
    )
    return [row[0] for row in cur.fetchall()]


def _slots_used(cur: psycopg.Cursor, oid: int) -> int:
    return _scalar(cur, "SELECT count(*) FROM pg_attribute WHERE attrelid = %s AND attnum > 0", (oid,))


def _objects_lost_by_copy(cur: psycopg.Cursor, oid: int) -> list[str]:
    """What CREATE TABLE AS does not carry over. The pipeline creates none of these."""
    checks = {
        "indexes": "SELECT count(*) FROM pg_index WHERE indrelid = %s",
        "constraints": "SELECT count(*) FROM pg_constraint WHERE conrelid = %s OR confrelid = %s",
        "triggers": "SELECT count(*) FROM pg_trigger WHERE tgrelid = %s AND NOT tgisinternal",
        "policies": "SELECT count(*) FROM pg_policy WHERE polrelid = %s",
        "column defaults": "SELECT count(*) FROM pg_attrdef WHERE adrelid = %s",
        "NOT NULL columns": "SELECT count(*) FROM pg_attribute WHERE attrelid = %s AND attnum > 0 AND attnotnull",
        "views or rules": "SELECT count(*) FROM pg_depend WHERE refobjid = %s AND classid = 'pg_rewrite'::regclass",
        "publications": "SELECT count(*) FROM pg_publication_rel WHERE prrelid = %s",
    }
    found = []
    for name, query in checks.items():
        count = _scalar(cur, query, (oid,) * query.count("%s"))
        if count:
            found.append(f"{count} {name}")
    return found


def _fingerprint(cur: psycopg.Cursor, table: str, columns: list[str]) -> tuple:
    """Row count and a checksum over the given columns, independent of the row order."""
    # A function call takes at most 100 arguments, so the columns go in as one array.
    cells = sql.SQL(", ").join(sql.SQL("{}::text").format(sql.Identifier(column)) for column in columns)
    cur.execute(
        sql.SQL("SELECT count(*), sum(hashtextextended(ARRAY[{}]::text, 0)::numeric) FROM {}").format(
            cells, sql.Identifier(table)
        )
    )
    return cur.fetchone()


def _owner_and_grants(cur: psycopg.Cursor, oid: int) -> tuple:
    # relacl is NULL until the first GRANT or REVOKE and then stands for the default grants.
    cur.execute(
        "SELECT relowner::regrole::text, coalesce(relacl, acldefault('r', relowner))::text FROM pg_class WHERE oid = %s",
        (oid,),
    )
    return cur.fetchone()


def rebuild_table(conn: psycopg.Connection, table: str, *, apply: bool, backup: str) -> None:
    """Runs in the caller's transaction. Any exception must roll it back."""
    with conn.cursor() as cur:
        if apply:
            cur.execute("SET LOCAL lock_timeout = '30s'")
            cur.execute(sql.SQL("LOCK TABLE {} IN ACCESS EXCLUSIVE MODE").format(sql.Identifier(table)))
        else:
            cur.execute("SET TRANSACTION READ ONLY")

        oid = _table_oid(cur, table)
        if oid is None:
            raise SystemExit(f"{table} does not exist.")
        kept, removed = split_columns(_columns(cur, oid))
        used = _slots_used(cur, oid)
        rows = _scalar(cur, sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table)))
        size = _scalar(cur, "SELECT pg_size_pretty(pg_total_relation_size(%s::oid))", (oid,))
        blockers = _objects_lost_by_copy(cur, oid)
        print(f"database: {conn.info.dbname} on {conn.info.host}")
        print(f"{table}: {used} of {COLUMN_LIMIT} columns used, {rows} rows, {size}")
        print(f"after the rebuild: {len(kept)} columns ({len(removed)} per-opponent columns removed)")
        print(f"backup table: {backup}")
        if blockers:
            print("the copy would lose: " + ", ".join(blockers))

        if not apply:
            print("dry run, nothing written. Add --apply to rebuild.")
            return
        if blockers:
            raise SystemExit("Stopped, nothing changed. Recreate or remove these objects by hand first.")
        if used == len(kept):
            print("nothing to do.")
            return
        if _table_oid(cur, backup) is not None:
            raise SystemExit(f"Stopped, nothing changed. {backup} already exists.")

        new_table = f"{table}_rebuild"
        cur.execute(
            sql.SQL("CREATE TABLE {} AS SELECT {} FROM {}").format(
                sql.Identifier(new_table),
                sql.SQL(", ").join(sql.Identifier(column) for column in kept),
                sql.Identifier(table),
            )
        )
        if _fingerprint(cur, table, kept) != _fingerprint(cur, new_table, kept):
            raise SystemExit("Stopped, nothing changed. The copy differs from the original.")
        old_access = _owner_and_grants(cur, oid)
        new_access = _owner_and_grants(cur, _table_oid(cur, new_table))
        if old_access != new_access:
            raise SystemExit(
                f"Stopped, nothing changed. Owner or grants differ: {old_access} before, {new_access} after."
            )
        cur.execute(sql.SQL("ALTER TABLE {} RENAME TO {}").format(sql.Identifier(table), sql.Identifier(backup)))
        cur.execute(sql.SQL("ALTER TABLE {} RENAME TO {}").format(sql.Identifier(new_table), sql.Identifier(table)))
        print(f"rebuilt {table}. The old table is {backup}.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Rebuild a derived Postgres table without per-opponent columns.")
    parser.add_argument("--database-url", default=os.environ.get("NEON_DATABASE_URL") or os.environ.get("DATABASE_URL") or "")
    parser.add_argument("--table", choices=PAYLOAD_TABLES, default="game_stats")
    parser.add_argument("--apply", action="store_true", help="write; without it the script only reads")
    args = parser.parse_args()
    if not args.database_url:
        raise SystemExit("Missing --database-url (or NEON_DATABASE_URL / DATABASE_URL env var).")
    backup = f"{args.table}_backup_{date.today():%Y%m%d}"
    # The connection block commits at the end and rolls back on any exception, SystemExit included.
    with psycopg.connect(args.database_url) as conn:
        rebuild_table(conn, args.table, apply=args.apply, backup=backup)


if __name__ == "__main__":
    main()
