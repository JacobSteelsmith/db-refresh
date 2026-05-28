"""Anonymizer module for test database PII replacement.

Replaces PII in the test Aurora cluster with deterministic fake data.
Handles both AES-encrypted blob columns and plaintext columns, driven
by the declarative Column Registry.
"""

import logging
import os
from collections import defaultdict

import boto3
import pymysql
import pymysql.err

from column_registry import (
    ENCRYPTION_KEY_ENV_VARS,
    PII_COLUMNS,
    PiiColumn,
    PiiType,
    StorageType,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Fake value generation
# ---------------------------------------------------------------------------

# PII types that always return the same constant regardless of row_id
_CONSTANT_TYPES = {
    PiiType.CITY: "Testville",
    PiiType.ZIP: "00000",
    PiiType.DATE_OF_BIRTH: "1990-01-01",
    PiiType.IP_ADDRESS: "0.0.0.0",
    PiiType.CARD_LAST_FOUR: "0000",
}


def generate_fake_value(pii_type, row_id):
    """Return a deterministic fake value based on PII type and row primary key.

    Args:
        pii_type: A ``PiiType`` enum member.
        row_id: The integer primary-key value of the row being anonymised.

    Returns:
        A string fake value, or ``None`` for PICTURE (set column to NULL).
    """
    row_id = int(row_id)
    if pii_type in _CONSTANT_TYPES:
        return _CONSTANT_TYPES[pii_type]

    if pii_type == PiiType.FIRSTNAME:
        return f"TestFirst_{row_id}"
    if pii_type == PiiType.LASTNAME:
        return f"TestLast_{row_id}"
    if pii_type == PiiType.MIDDLENAME:
        return f"TestMiddle_{row_id}"
    if pii_type == PiiType.MAIDENNAME:
        return f"TestMaiden_{row_id}"
    if pii_type == PiiType.EMAIL:
        return f"test_{row_id}@example.com"
    if pii_type == PiiType.PHONE:
        return f"555-000-{row_id % 10000:04d}"
    if pii_type == PiiType.ADDRESS:
        return f"{row_id} Test Street"
    if pii_type == PiiType.SSN:
        return f"000-00-{row_id % 10000:04d}"
    if pii_type == PiiType.USERNAME:
        return f"testuser_{row_id}"
    if pii_type == PiiType.PICTURE:
        return None

    raise ValueError(f"Unknown PiiType: {pii_type}")


# ---------------------------------------------------------------------------
# Encryption key retrieval
# ---------------------------------------------------------------------------

def get_encryption_keys():
    """Retrieve per-database encryption keys from Secrets Manager.

    Reads the ARN for each database from the environment variables defined
    in ``ENCRYPTION_KEY_ENV_VARS``, then fetches the secret value.

    Returns:
        dict mapping database name (str) to encryption key (str).
    """
    client = boto3.client("secretsmanager")
    keys = {}
    for database, env_var in ENCRYPTION_KEY_ENV_VARS.items():
        arn = os.environ[env_var]
        response = client.get_secret_value(SecretId=arn)
        keys[database] = response["SecretString"]
    return keys


# ---------------------------------------------------------------------------
# Encrypted column anonymisation
# ---------------------------------------------------------------------------

def anonymize_encrypted_columns(conn, columns, encryption_key, batch_size=1000):
    """Batch-process encrypted columns: generate fake value, re-encrypt.

    Groups *columns* by (database, table), discovers the primary key for
    each table, then iterates in batches of *batch_size* rows.

    Args:
        conn: An open ``pymysql.Connection``.
        columns: List of ``PiiColumn`` entries (all ENCRYPTED, same database).
        encryption_key: The AES encryption key string for this database.
        batch_size: Number of rows per SELECT/UPDATE cycle.

    Returns:
        Total number of rows processed (int).
    """
    total_rows = 0

    # Group columns by (database, table)
    table_groups = defaultdict(list)
    for col in columns:
        table_groups[(col.database, col.table)].append(col)

    for (database, table), cols in table_groups.items():
        # Discover primary key column
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SHOW KEYS FROM `%s`.`%s` WHERE Key_name = 'PRIMARY'"
                    % (database, table)
                )
                pk_row = cur.fetchone()
                if pk_row is None:
                    logger.warning(
                        "No primary key found for %s.%s — skipping", database, table
                    )
                    continue
                pk_col = pk_row[4]  # Column_name is index 4 in SHOW KEYS output
        except pymysql.err.OperationalError as exc:
            err_code = exc.args[0] if exc.args else None
            if err_code in (1049, 1146):
                logger.warning("Table %s.%s does not exist — skipping: %s", database, table, exc)
                continue
            raise

        col_names = [c.column for c in cols]
        col_select = ", ".join(f"`{c}`" for c in col_names)
        where_clause = " OR ".join(f"`{c}` IS NOT NULL" for c in col_names)

        offset = 0
        table_rows = 0

        while True:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT `%s`, %s FROM `%s`.`%s` WHERE %s LIMIT %%s OFFSET %%s"
                    % (pk_col, col_select, database, table, where_clause),
                    (batch_size, offset),
                )
                rows = cur.fetchall()

            if not rows:
                break

            # Build UPDATE statements for this batch
            updates = []
            for row in rows:
                pk_value = row[0]
                for i, col_def in enumerate(cols):
                    cell_value = row[i + 1]
                    if cell_value is None:
                        continue

                    fake = generate_fake_value(col_def.pii_type, pk_value)
                    if fake is None:
                        # PICTURE — set to NULL
                        updates.append(
                            (
                                "UPDATE `%s`.`%s` SET `%s` = NULL WHERE `%s` = %%s"
                                % (database, table, col_def.column, pk_col),
                                (pk_value,),
                            )
                        )
                    else:
                        updates.append(
                            (
                                "UPDATE `%s`.`%s` SET `%s` = AES_ENCRYPT(%%s, %%s) WHERE `%s` = %%s"
                                % (database, table, col_def.column, pk_col),
                                (fake, encryption_key, pk_value),
                            )
                        )

            if updates:
                with conn.cursor() as cur:
                    for sql, params in updates:
                        try:
                            cur.execute(sql, params)
                        except Exception:
                            logger.exception(
                                "Failed to update encrypted column in %s.%s pk=%s",
                                database,
                                table,
                                params[-1],
                            )
                conn.commit()

            table_rows += len(rows)
            offset += batch_size

        total_rows += table_rows
        logger.info(
            "Encrypted anonymisation complete for %s.%s — %d rows",
            database,
            table,
            table_rows,
        )

    return total_rows


# ---------------------------------------------------------------------------
# Plaintext column anonymisation
# ---------------------------------------------------------------------------

def anonymize_plaintext_columns(conn, columns, batch_size=5000):
    """Batch-process plaintext columns with direct UPDATE.

    Constant-value columns (city, zip, date_of_birth, ip_address,
    card_last_four) are handled with a single bulk UPDATE.  Row-dependent
    columns use a CASE-based UPDATE per batch.

    Args:
        conn: An open ``pymysql.Connection``.
        columns: List of ``PiiColumn`` entries (all PLAINTEXT).
        batch_size: Number of rows per SELECT/UPDATE cycle.

    Returns:
        Total number of rows processed (int).
    """
    total_rows = 0

    # Group columns by (database, table)
    table_groups = defaultdict(list)
    for col in columns:
        table_groups[(col.database, col.table)].append(col)

    for (database, table), cols in table_groups.items():
        # Discover primary key column
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "SHOW KEYS FROM `%s`.`%s` WHERE Key_name = 'PRIMARY'"
                    % (database, table)
                )
                pk_row = cur.fetchone()
                if pk_row is None:
                    logger.warning(
                        "No primary key found for %s.%s — skipping", database, table
                    )
                    continue
                pk_col = pk_row[4]
        except pymysql.err.OperationalError as exc:
            err_code = exc.args[0] if exc.args else None
            if err_code in (1049, 1146):
                logger.warning("Table %s.%s does not exist — skipping: %s", database, table, exc)
                continue
            raise

        # Separate constant-value columns from row-dependent columns
        constant_cols = [
            c for c in cols if c.pii_type in _CONSTANT_TYPES
        ]
        row_dep_cols = [
            c for c in cols if c.pii_type not in _CONSTANT_TYPES
        ]

        table_rows = 0

        # --- Constant-value columns: single bulk UPDATE each ---
        for col_def in constant_cols:
            fake = generate_fake_value(col_def.pii_type, 0)
            with conn.cursor() as cur:
                sql = (
                    "UPDATE `%s`.`%s` SET `%s` = %%s WHERE `%s` IS NOT NULL"
                    % (database, table, col_def.column, col_def.column)
                )
                cur.execute(sql, (fake,))
                table_rows += cur.rowcount
            conn.commit()

        # --- Row-dependent columns: batched CASE-based UPDATE ---
        if row_dep_cols:
            col_names = [c.column for c in row_dep_cols]
            where_clause = " OR ".join(f"`{c}` IS NOT NULL" for c in col_names)
            offset = 0

            while True:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT `%s` FROM `%s`.`%s` WHERE %s LIMIT %%s OFFSET %%s"
                        % (pk_col, database, table, where_clause),
                        (batch_size, offset),
                    )
                    rows = cur.fetchall()

                if not rows:
                    break

                pk_values = [r[0] for r in rows]

                # Build CASE expressions for each row-dependent column
                set_clauses = []
                params = []
                for col_def in row_dep_cols:
                    cases = []
                    for pk_val in pk_values:
                        fake = generate_fake_value(col_def.pii_type, pk_val)
                        if fake is None:
                            cases.append(f"WHEN %s THEN NULL")
                        else:
                            cases.append(f"WHEN %s THEN %s")
                            params.append(pk_val)
                            params.append(fake)
                            continue
                        params.append(pk_val)
                    case_expr = " ".join(cases)
                    set_clauses.append(
                        f"`{col_def.column}` = CASE `{pk_col}` {case_expr} ELSE `{col_def.column}` END"
                    )

                placeholders = ", ".join(["%s"] * len(pk_values))
                params.extend(pk_values)

                sql = "UPDATE `%s`.`%s` SET %s WHERE `%s` IN (%s)" % (
                    database,
                    table,
                    ", ".join(set_clauses),
                    pk_col,
                    placeholders,
                )

                with conn.cursor() as cur:
                    cur.execute(sql, params)
                    table_rows += cur.rowcount
                conn.commit()

                offset += batch_size

        total_rows += table_rows
        logger.info(
            "Plaintext anonymisation complete for %s.%s — %d rows",
            database,
            table,
            table_rows,
        )

    return total_rows


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def run(test_creds):
    """Main entry point for the Anonymizer module.

    Creates a pymysql connection to the test cluster, retrieves encryption
    keys, and processes all PII columns from the Column Registry.

    Args:
        test_creds: dict with keys ``host``, ``port``, ``username``,
            ``password`` (from TEST_SECRET_ARN).

    Returns:
        Summary stats dict::

            {
                "encrypted_rows": int,
                "plaintext_rows": int,
                "tables_processed": int,
                "tables_skipped": [str, ...],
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
        encryption_keys = get_encryption_keys()

        encrypted_rows = 0
        plaintext_rows = 0
        tables_processed = 0
        tables_skipped = []

        # --- Encrypted columns, grouped by database ---
        enc_by_db = defaultdict(list)
        for col in PII_COLUMNS:
            if col.storage_type == StorageType.ENCRYPTED:
                enc_by_db[col.database].append(col)

        for database, cols in enc_by_db.items():
            if database not in encryption_keys:
                logger.warning(
                    "No encryption key for database '%s' — skipping encrypted columns",
                    database,
                )
                tables_skipped.append(database)
                continue
            try:
                rows = anonymize_encrypted_columns(
                    conn, cols, encryption_keys[database]
                )
                encrypted_rows += rows
                tables_processed += len(
                    {(c.database, c.table) for c in cols}
                )
            except pymysql.err.OperationalError as exc:
                err_code = exc.args[0] if exc.args else None
                # 1049 = Unknown database, 1146 = Table doesn't exist
                if err_code in (1049, 1146):
                    logger.warning(
                        "Skipping encrypted columns for %s: %s", database, exc
                    )
                    tables_skipped.append(database)
                else:
                    raise

        # --- Plaintext columns, grouped by database ---
        pt_by_db = defaultdict(list)
        for col in PII_COLUMNS:
            if col.storage_type == StorageType.PLAINTEXT:
                pt_by_db[col.database].append(col)

        for database, cols in pt_by_db.items():
            try:
                rows = anonymize_plaintext_columns(conn, cols)
                plaintext_rows += rows
                tables_processed += len(
                    {(c.database, c.table) for c in cols}
                )
            except pymysql.err.OperationalError as exc:
                err_code = exc.args[0] if exc.args else None
                if err_code in (1049, 1146):
                    logger.warning(
                        "Skipping plaintext columns for %s: %s", database, exc
                    )
                    tables_skipped.append(database)
                else:
                    raise

        return {
            "encrypted_rows": encrypted_rows,
            "plaintext_rows": plaintext_rows,
            "tables_processed": tables_processed,
            "tables_skipped": tables_skipped,
        }
    finally:
        conn.close()
