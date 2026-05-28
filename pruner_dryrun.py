#!/usr/bin/env python3
"""Dry-run the pruner against a local MySQL instance without deleting anything.

Connects to a local MySQL server and reports how many rows would be removed
from each table in the PRUNE_TABLES registry, without making any changes.

Usage:
    python pruner_dryrun.py

Set the connection details via environment variables or edit the defaults below:
    DB_HOST      (default: 127.0.0.1)
    DB_PORT      (default: 3306)
    DB_USER      (default: root)
    DB_PASSWORD  (default: "")
"""

import logging
import os
from datetime import datetime, timedelta

import pymysql

from column_registry import PRUNE_TABLES

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%SZ",
)
logger = logging.getLogger(__name__)


def main():
    conn = pymysql.connect(
        host=os.environ.get("DB_HOST", "127.0.0.1"),
        port=int(os.environ.get("DB_PORT", "3306")),
        user=os.environ.get("DB_USER", "root"),
        password=os.environ.get("DB_PASSWORD", ""),
        charset="utf8mb4",
    )

    cutoff_date = datetime.now() - timedelta(days=365)
    logger.info("Cutoff date: %s", cutoff_date)

    try:
        with conn.cursor() as cur:
            for entry in PRUNE_TABLES:
                table_name = f"{entry.database}.{entry.table}"
                try:
                    cur.execute(
                        "SELECT COUNT(*) FROM `%s`.`%s`"
                        % (entry.database, entry.table)
                    )
                    total = cur.fetchone()[0]

                    cur.execute(
                        "SELECT COUNT(*) FROM `%s`.`%s` WHERE `%s` >= %%s"
                        % (entry.database, entry.table, entry.date_column),
                        (cutoff_date,),
                    )
                    keep = cur.fetchone()[0]

                    remove = total - keep

                    logger.info(
                        "%-55s total=%-10d keep=%-10d remove=%-10d",
                        table_name,
                        total,
                        keep,
                        remove,
                    )
                except pymysql.err.OperationalError as exc:
                    logger.warning("SKIP %-55s %s", table_name, exc)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
