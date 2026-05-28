"""Pruner module for test database row cleanup.

Deletes rows older than one year from large tables on the test Aurora
cluster, driven by the declarative PRUNE_TABLES registry.
"""

import logging
from datetime import datetime, timedelta

import pymysql
import pymysql.err

from column_registry import PRUNE_TABLES, PruneTable

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Table pruning
# ---------------------------------------------------------------------------

def prune_table(conn, prune_entry, cutoff_date):
    """Remove rows older than *cutoff_date* using a swap strategy.

    Instead of deleting millions of old rows in slow batches, this:
      1. Counts total rows and rows to keep (>= cutoff).
      2. Creates a temp table with the same structure.
      3. Copies rows to keep into the temp table.
      4. Truncates the original.
      5. Copies rows back from temp.
      6. Drops the temp table.

    This is dramatically faster for tables where most rows are old,
    because TRUNCATE is O(1) and the INSERT ... SELECT only touches
    the rows we want to keep.

    Args:
        conn: An open ``pymysql.Connection``.
        prune_entry: A ``PruneTable`` registry entry.
        cutoff_date: A ``datetime`` — rows with dates strictly before
            this value are removed.

    Returns:
        Total number of rows removed (int).
    """
    db = prune_entry.database
    tbl = prune_entry.table
    date_col = prune_entry.date_column
    tmp_tbl = f"_prune_tmp_{tbl}"

    with conn.cursor() as cur:
        # Count total and rows to keep
        cur.execute(
            "SELECT COUNT(*) FROM `%s`.`%s`" % (db, tbl)
        )
        total_rows = cur.fetchone()[0]

        cur.execute(
            "SELECT COUNT(*) FROM `%s`.`%s` WHERE `%s` >= %%s"
            % (db, tbl, date_col),
            (cutoff_date,),
        )
        keep_rows = cur.fetchone()[0]

    rows_to_remove = total_rows - keep_rows

    if rows_to_remove == 0:
        logger.info("No rows to prune from %s.%s", db, tbl)
        return 0

    # If keeping more than we're removing, fall back to batched delete
    # (swap strategy would copy more data than it saves)
    if keep_rows > rows_to_remove:
        logger.info(
            "Pruning %s.%s via batched delete (keeping %d, removing %d)",
            db, tbl, keep_rows, rows_to_remove,
        )
        return _batched_delete(conn, prune_entry, cutoff_date)

    logger.info(
        "Pruning %s.%s via swap (total=%d, keeping=%d, removing=%d)",
        db, tbl, total_rows, keep_rows, rows_to_remove,
    )

    with conn.cursor() as cur:
        # Disable FK checks for the swap operation
        cur.execute("SET FOREIGN_KEY_CHECKS = 0")

        # Create temp table with same structure
        cur.execute(
            "DROP TABLE IF EXISTS `%s`.`%s`" % (db, tmp_tbl)
        )
        cur.execute(
            "CREATE TABLE `%s`.`%s` LIKE `%s`.`%s`"
            % (db, tmp_tbl, db, tbl)
        )
        conn.commit()

        # Copy rows to keep
        cur.execute(
            "INSERT INTO `%s`.`%s` SELECT * FROM `%s`.`%s` WHERE `%s` >= %%s"
            % (db, tmp_tbl, db, tbl, date_col),
            (cutoff_date,),
        )
        conn.commit()

        # Truncate original and copy back
        cur.execute("TRUNCATE TABLE `%s`.`%s`" % (db, tbl))
        conn.commit()

        cur.execute(
            "INSERT INTO `%s`.`%s` SELECT * FROM `%s`.`%s`"
            % (db, tbl, db, tmp_tbl)
        )
        conn.commit()

        # Clean up and re-enable FK checks
        cur.execute("DROP TABLE `%s`.`%s`" % (db, tmp_tbl))
        cur.execute("SET FOREIGN_KEY_CHECKS = 1")
        conn.commit()

    return rows_to_remove


def _batched_delete(conn, prune_entry, cutoff_date, batch_size=50000):
    """Fallback batched delete for tables where most rows are recent.

    Args:
        conn: An open ``pymysql.Connection``.
        prune_entry: A ``PruneTable`` registry entry.
        cutoff_date: A ``datetime`` — rows before this are deleted.
        batch_size: Rows per DELETE batch (default 50000).

    Returns:
        Total number of rows deleted (int).
    """
    total_deleted = 0
    sql = (
        "DELETE FROM `%s`.`%s` WHERE `%s` < %%s LIMIT %%s"
        % (prune_entry.database, prune_entry.table, prune_entry.date_column)
    )

    while True:
        with conn.cursor() as cur:
            cur.execute(sql, (cutoff_date, batch_size))
            affected = cur.rowcount
        conn.commit()

        total_deleted += affected
        if affected == 0:
            break

    return total_deleted


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def run(test_creds):
    """Main entry point for the Pruner module.

    Creates a pymysql connection to the test cluster, computes a cutoff
    date of approximately one year ago, and prunes every table listed in
    the ``PRUNE_TABLES`` registry.

    Args:
        test_creds: dict with keys ``host``, ``port``, ``username``,
            ``password`` (from TEST_SECRET_ARN).

    Returns:
        Summary stats dict::

            {
                "tables_pruned": int,
                "total_rows_deleted": int,
                "tables_skipped": [str, ...],
                "per_table": {table_name: rows_deleted, ...},
            }
    """
    conn = pymysql.connect(
        host=test_creds["host"],
        port=int(test_creds["port"]),
        user=test_creds["username"],
        password=test_creds["password"],
        charset="utf8mb4",
        autocommit=False,
        ssl={"ca": "/opt/ssl/global-bundle.pem"},
    )

    try:
        cutoff_date = datetime.now() - timedelta(days=365)
        tables_pruned = 0
        total_rows_deleted = 0
        tables_skipped = []
        per_table = {}

        for entry in PRUNE_TABLES:
            table_name = f"{entry.database}.{entry.table}"
            try:
                rows_deleted = prune_table(conn, entry, cutoff_date)
                total_rows_deleted += rows_deleted
                tables_pruned += 1
                per_table[table_name] = rows_deleted
                logger.info(
                    "Pruned %s — %d rows deleted", table_name, rows_deleted
                )
            except pymysql.err.OperationalError as exc:
                err_code = exc.args[0] if exc.args else None
                # 1049 = Unknown database, 1054 = Unknown column,
                # 1146 = Table doesn't exist
                if err_code in (1049, 1054, 1146):
                    logger.warning(
                        "Skipping prune for %s: %s", table_name, exc
                    )
                    tables_skipped.append(table_name)
                else:
                    raise

        return {
            "tables_pruned": tables_pruned,
            "total_rows_deleted": total_rows_deleted,
            "tables_skipped": tables_skipped,
            "per_table": per_table,
        }
    finally:
        conn.close()
