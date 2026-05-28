"""
db-refresh ECS Fargate task.

Automates periodic refresh of specific databases on a test Aurora cluster
from a production read-only endpoint.  Each database is dumped and
restored individually via mysqldump piped into mysql, so a failure in
one database does not prevent the others from completing.

Environment variables:
    PRODUCTION_SECRET_ARN  - Secrets Manager ARN for prod RO credentials
    TEST_SECRET_ARN        - Secrets Manager ARN for test credentials
    SNS_TOPIC_ARN          - SNS topic for success/failure notifications
    DATABASES              - Comma-separated list of databases to refresh
    REFRESH_MIN_ACU        - Minimum ACU to set during refresh (default 16)
"""

import subprocess
import shutil
import json
import time
import logging
import traceback
import os
import sys
from datetime import datetime, timezone

import boto3
import anonymizer
import pruner

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%SZ",
)
logger = logging.getLogger(__name__)

# Path to the RDS combined CA bundle inside the container
SSL_CA_PATH = "/opt/ssl/global-bundle.pem"


def get_secret(secret_arn):
    """Retrieve and parse JSON credentials from Secrets Manager.

    Args:
        secret_arn: ARN of the Secrets Manager secret.

    Returns:
        dict with keys: host, port, username, password,
        and optionally dbClusterIdentifier.
    """
    client = boto3.client("secretsmanager")
    response = client.get_secret_value(SecretId=secret_arn)
    secret = json.loads(response["SecretString"])
    required_fields = ("host", "port", "username", "password")
    missing = [f for f in required_fields if f not in secret]
    if missing:
        raise KeyError(f"Secret is missing required fields: {', '.join(missing)}")
    return {
        "host": secret["host"],
        "port": secret["port"],
        "username": secret["username"],
        "password": secret["password"],
        "dbClusterIdentifier": secret.get("dbClusterIdentifier", ""),
    }


def verify_binaries():
    """Verify that mysqldump and mysql client binaries are available on PATH.

    Raises:
        EnvironmentError: If either binary is missing.
    """
    missing = []
    for binary in ("mysqldump", "mysql"):
        if shutil.which(binary) is None:
            missing.append(binary)
    if missing:
        raise EnvironmentError(
            f"Required binary not found on PATH: {', '.join(missing)}"
        )


def verify_ssl_ca():
    """Verify the RDS CA bundle exists at the expected path.

    Raises:
        FileNotFoundError: If the CA bundle is missing.
    """
    if not os.path.isfile(SSL_CA_PATH):
        raise FileNotFoundError(
            f"RDS CA bundle not found at {SSL_CA_PATH}"
        )


def validate_secret_arns(production_secret_arn, test_secret_arn):
    """Validate that the secret ARN paths match expected naming conventions.

    Raises:
        ValueError: If the production ARN contains 'test' in its path,
                    or the test ARN contains 'prod' in its path,
                    or both ARNs are identical.
    """
    if production_secret_arn == test_secret_arn:
        raise ValueError(
            "PRODUCTION_SECRET_ARN and TEST_SECRET_ARN are identical. "
            "Aborting to prevent data loss."
        )

    prod_name = production_secret_arn.rsplit(":", 1)[-1].lower()
    test_name = test_secret_arn.rsplit(":", 1)[-1].lower()

    if "test" in prod_name:
        raise ValueError(
            f"PRODUCTION_SECRET_ARN contains 'test' in its name: "
            f"'{production_secret_arn}'. Possible misconfiguration. Aborting."
        )

    if "prod" in test_name:
        raise ValueError(
            f"TEST_SECRET_ARN contains 'prod' in its name: "
            f"'{test_secret_arn}'. Possible misconfiguration. Aborting."
        )


def validate_cluster_roles(prod_creds, test_creds):
    """Validate that production and test credentials point to the expected clusters.

    Prevents catastrophic data loss by ensuring the production secret
    actually references the production cluster (read source) and the
    test secret references the test cluster (write target).

    Raises:
        ValueError: If cluster identifiers are missing, identical, or
                    if naming conventions suggest the ARNs were swapped.
    """
    prod_cluster = prod_creds.get("dbClusterIdentifier", "")
    test_cluster = test_creds.get("dbClusterIdentifier", "")

    if not prod_cluster or not test_cluster:
        raise ValueError(
            "Both secrets must include 'dbClusterIdentifier'. "
            f"production='{prod_cluster}', test='{test_cluster}'"
        )

    if prod_cluster == test_cluster:
        raise ValueError(
            f"Production and test secrets resolve to the same cluster: "
            f"'{prod_cluster}'. Aborting to prevent data loss."
        )

    if "test" in prod_cluster.lower():
        raise ValueError(
            f"Production secret points to a cluster with 'test' in its name: "
            f"'{prod_cluster}'. Possible ARN swap detected. Aborting."
        )

    if "test" not in test_cluster.lower():
        raise ValueError(
            f"Test secret points to a cluster without 'test' in its name: "
            f"'{test_cluster}'. Possible ARN swap detected. Aborting."
        )


def validate_production_host(prod_host):
    """Validate that the production host is a read-only endpoint.

    Aurora read-only endpoints contain 'cluster-ro-' in the hostname.

    Args:
        prod_host: The production host string from the secret.

    Raises:
        ValueError: If the host does not appear to be a read-only endpoint.
    """
    if "cluster-ro-" not in prod_host.lower():
        raise ValueError(
            f"Production host does not appear to be a read-only endpoint: "
            f"'{prod_host}'. Expected 'cluster-ro-' in hostname. Aborting."
        )


def parse_databases(databases_env):
    """Parse the DATABASES environment variable into a list.

    Args:
        databases_env: Comma-separated string of database names.

    Returns:
        List of database name strings.

    Raises:
        ValueError: If the string is empty or produces no valid names.
    """
    if not databases_env or not databases_env.strip():
        raise ValueError(
            "DATABASES environment variable is empty. "
            "Provide a comma-separated list of database names."
        )
    databases = [db.strip() for db in databases_env.split(",") if db.strip()]
    if not databases:
        raise ValueError(
            "DATABASES environment variable produced no valid database names."
        )
    return databases


def get_cluster_min_capacity(cluster_id):
    """Get the current minimum ACU capacity for an Aurora Serverless v2 cluster.

    Args:
        cluster_id: The DB cluster identifier.

    Returns:
        Current minimum ACU as a float.
    """
    client = boto3.client("rds")
    response = client.describe_db_clusters(DBClusterIdentifier=cluster_id)
    capacity = response["DBClusters"][0]["ServerlessV2ScalingConfiguration"]
    return capacity["MinCapacity"]


def set_cluster_min_capacity(cluster_id, min_acu):
    """Set the minimum ACU capacity for an Aurora Serverless v2 cluster.

    Calls modify-db-cluster with ApplyImmediately=True and waits for the
    cluster to reach 'available' status.

    Args:
        cluster_id: The DB cluster identifier.
        min_acu: The minimum ACU value to set (e.g. 0.5, 2, 4, 8).
    """
    client = boto3.client("rds")
    logger.info("Setting cluster %s min capacity to %s ACU", cluster_id, min_acu)
    client.modify_db_cluster(
        DBClusterIdentifier=cluster_id,
        ServerlessV2ScalingConfiguration={"MinCapacity": min_acu},
        ApplyImmediately=True,
    )
    # Wait for the modification to apply
    waiter = client.get_waiter("db_cluster_available")
    waiter.wait(
        DBClusterIdentifier=cluster_id,
        WaiterConfig={"Delay": 10, "MaxAttempts": 60},
    )
    logger.info("Cluster %s min capacity is now %s ACU", cluster_id, min_acu)


def wake_up_cluster(host, port, user, password, retries=30, delay=10):
    """Send a simple query to wake an Aurora Serverless cluster from pause.

    Aurora Serverless v2 can pause after inactivity.  Reconnecting takes
    time while the cluster scales back up.  This function retries a
    lightweight SELECT until the cluster responds, preventing the main
    import from failing mid-stream due to a cold start.

    Args:
        host: Database host endpoint.
        port: Database port.
        user: Database username.
        password: Database password.
        retries: Maximum number of attempts (default 30 = ~5 minutes).
        delay: Seconds between retries (default 10).

    Raises:
        RuntimeError: If the cluster does not respond within the retry window.
    """
    cmd = [
        "mysql",
        "-h", host,
        "-P", str(port),
        "-u", user,
        f"-p{password}",
        "--connect-timeout=10",
        "-e", "SELECT 1",
    ]
    for attempt in range(1, retries + 1):
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode == 0:
            logger.info("Cluster %s is awake (attempt %d/%d)", host, attempt, retries)
            return
        logger.info(
            "Waiting for cluster %s to wake up (attempt %d/%d): %s",
            host, attempt, retries, result.stderr.strip(),
        )
        time.sleep(delay)
    raise RuntimeError(
        f"Cluster {host} did not respond after {retries} attempts"
    )


def _refresh_single_database(prod_creds, test_creds, database):
    """Dump and restore a single database via piped mysqldump | mysql.

    Args:
        prod_creds: dict with host, port, username, password for production.
        test_creds: dict with host, port, username, password for test.
        database: single database name to refresh.

    Raises:
        RuntimeError: If either mysqldump or mysql exits non-zero.
    """
    dump_cmd = [
        "mysqldump",
        "--ssl-mode=VERIFY_CA",
        f"--ssl-ca={SSL_CA_PATH}",
        "--routines",
        "--triggers",
        "--no-tablespaces",
        "--single-transaction",
        "--skip-lock-tables",
        "--skip-add-locks",
        "--set-gtid-purged=OFF",
        "--quick",
        "--max-allowed-packet=1G",
        "--compression-algorithms=zstd,zlib",
        "-h", prod_creds["host"],
        "-P", str(prod_creds["port"]),
        "-u", prod_creds["username"],
        f"-p{prod_creds['password']}",
        "--databases", database,
    ]

    restore_cmd = [
        "mysql",
        "-h", test_creds["host"],
        "-P", str(test_creds["port"]),
        "-u", test_creds["username"],
        f"-p{test_creds['password']}",
    ]

    dump_proc = subprocess.Popen(
        dump_cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )

    restore_proc = subprocess.Popen(
        restore_cmd,
        stdin=dump_proc.stdout,
        stderr=subprocess.PIPE,
    )

    dump_proc.stdout.close()

    _, restore_stderr = restore_proc.communicate()
    _, dump_stderr = dump_proc.communicate()

    if dump_proc.returncode != 0:
        raise RuntimeError(
            f"mysqldump failed (exit {dump_proc.returncode}): "
            f"{dump_stderr.decode()}\n"
            f"--- mysql restore stderr ---\n{restore_stderr.decode()}"
        )

    if restore_proc.returncode != 0:
        raise RuntimeError(
            f"mysql import failed (exit {restore_proc.returncode}): "
            f"{restore_stderr.decode()}\n"
            f"--- mysqldump stderr ---\n{dump_stderr.decode()}"
        )


def run_refresh(prod_creds, test_creds, databases):
    """Refresh databases one at a time via piped mysqldump | mysql.

    Each database is dumped and restored individually so that a failure
    in one database does not prevent the others from completing.

    Args:
        prod_creds: dict with host, port, username, password for production.
        test_creds: dict with host, port, username, password for test.
        databases: list of database names to refresh.

    Returns:
        dict with keys ``succeeded``, ``failed``::

            {
                "succeeded": ["db1", "db2"],
                "failed": {"db3": "error message"},
            }
    """
    succeeded = []
    failed = {}

    for database in databases:
        db_start = time.time()
        logger.info("Refreshing database: %s", database)
        try:
            _refresh_single_database(prod_creds, test_creds, database)
            elapsed = int(time.time() - db_start)
            logger.info(
                "Refreshed %s in %ds", database, elapsed
            )
            succeeded.append(database)
        except Exception as e:
            elapsed = int(time.time() - db_start)
            logger.error(
                "Failed to refresh %s after %ds: %s", database, elapsed, e
            )
            failed[database] = str(e)

    return {"succeeded": succeeded, "failed": failed}


def publish_notification(topic_arn, subject, message):
    """Publish a notification message to the SNS topic.

    Args:
        topic_arn: ARN of the SNS topic.
        subject: Notification subject line.
        message: JSON message body.
    """
    try:
        client = boto3.client("sns")
        client.publish(
            TopicArn=topic_arn,
            Subject=subject,
            Message=message,
        )
    except Exception as e:
        logger.error("Failed to publish SNS notification: %s", e)


def _fail(sns_topic_arn, db_label, step, error, started_at):
    """Log and notify on step failure."""
    logger.error("Step '%s' failed: %s\n%s", step, error, traceback.format_exc())
    publish_notification(
        sns_topic_arn,
        f"DB Refresh FAILURE - {db_label}",
        json.dumps({
            "status": "FAILURE",
            "label": db_label,
            "step": step,
            "error": str(error),
            "started_at": started_at,
            "failed_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }),
    )


def main():
    """Entry point.  Orchestrates the database refresh flow.

    Steps:
        0. Parse environment variables and database list.
        1. Validate secret ARN naming conventions.
        2. Verify mysqldump/mysql binaries and SSL CA bundle.
        3. Retrieve credentials from Secrets Manager for both clusters.
        4. Validate cluster identifiers to prevent ARN swap.
        5. Validate production host is a read-only endpoint.
        6. Scale up test cluster min ACU for import performance.
        7. Wake up test cluster (Aurora Serverless may be paused).
        8. Run mysqldump | mysql from production to test.
        9. Anonymize PII in test databases.
       10. Prune old rows from large tables.
       11. Restore test cluster min ACU to original value.
       12. Log completion and publish success notification.
    """
    production_secret_arn = os.environ["PRODUCTION_SECRET_ARN"]
    test_secret_arn = os.environ["TEST_SECRET_ARN"]
    sns_topic_arn = os.environ["SNS_TOPIC_ARN"]
    databases_env = os.environ.get("DATABASES", "")
    db_label = "db-refresh"

    start_time = time.time()
    started_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    # Step 0: Parse database list
    step = "parse_databases"
    try:
        databases = parse_databases(databases_env)
    except Exception as e:
        _fail(sns_topic_arn, db_label, step, e, started_at)
        sys.exit(1)

    # Step 1: Validate secret ARN naming conventions
    step = "validate_secret_arns"
    try:
        validate_secret_arns(production_secret_arn, test_secret_arn)
    except Exception as e:
        _fail(sns_topic_arn, db_label, step, e, started_at)
        sys.exit(1)

    logger.info(
        "Database refresh started at %s | databases=%s | source_secret=%s | target_secret=%s",
        started_at,
        ",".join(databases),
        production_secret_arn,
        test_secret_arn,
    )

    # Step 2: Verify binaries and SSL CA
    step = "verify_prerequisites"
    try:
        verify_binaries()
        verify_ssl_ca()
    except Exception as e:
        _fail(sns_topic_arn, db_label, step, e, started_at)
        sys.exit(1)

    # Step 3: Retrieve credentials
    step = "get_secret_production"
    try:
        prod_creds = get_secret(production_secret_arn)
    except Exception as e:
        _fail(sns_topic_arn, db_label, step, e, started_at)
        sys.exit(1)

    step = "get_secret_test"
    try:
        test_creds = get_secret(test_secret_arn)
    except Exception as e:
        _fail(sns_topic_arn, db_label, step, e, started_at)
        sys.exit(1)

    # Step 4: Validate cluster identifiers
    step = "validate_cluster_roles"
    try:
        validate_cluster_roles(prod_creds, test_creds)
    except Exception as e:
        _fail(sns_topic_arn, db_label, step, e, started_at)
        sys.exit(1)

    # Step 5: Validate production host is read-only endpoint
    step = "validate_production_host"
    try:
        validate_production_host(prod_creds["host"])
    except Exception as e:
        _fail(sns_topic_arn, db_label, step, e, started_at)
        sys.exit(1)

    # Step 6: Scale up test cluster for import performance
    step = "scale_up_test_cluster"
    test_cluster_id = test_creds.get("dbClusterIdentifier", "")
    original_min_acu = None
    refresh_min_acu = float(os.environ.get("REFRESH_MIN_ACU", "16"))
    try:
        if test_cluster_id:
            original_min_acu = get_cluster_min_capacity(test_cluster_id)
            if original_min_acu < refresh_min_acu:
                set_cluster_min_capacity(test_cluster_id, refresh_min_acu)
            else:
                logger.info(
                    "Cluster %s min capacity already at %s ACU, skipping scale-up",
                    test_cluster_id, original_min_acu,
                )
        else:
            logger.warning("No dbClusterIdentifier in test credentials, skipping scale-up")
    except Exception as e:
        _fail(sns_topic_arn, db_label, step, e, started_at)
        sys.exit(1)

    try:
        # Step 7: Wake up test cluster (Aurora Serverless may be paused)
        step = "wake_up_test_cluster"
        try:
            wake_up_cluster(
                test_creds["host"],
                test_creds["port"],
                test_creds["username"],
                test_creds["password"],
            )
        except Exception as e:
            _fail(sns_topic_arn, db_label, step, e, started_at)
            sys.exit(1)

        # Step 8: Run mysqldump | mysql per database
        step = "run_refresh"
        try:
            refresh_stats = run_refresh(prod_creds, test_creds, databases)
            if refresh_stats["failed"]:
                logger.warning(
                    "Some databases failed to refresh: %s",
                    ", ".join(refresh_stats["failed"].keys()),
                )
            if not refresh_stats["succeeded"]:
                raise RuntimeError(
                    "All databases failed to refresh: "
                    + json.dumps(refresh_stats["failed"])
                )
            logger.info(
                "Refresh complete — succeeded: %s | failed: %s",
                ", ".join(refresh_stats["succeeded"]),
                ", ".join(refresh_stats["failed"].keys()) or "none",
            )
        except Exception as e:
            _fail(sns_topic_arn, db_label, step, e, started_at)
            sys.exit(1)

        # Step 9: Anonymize PII
        step = "anonymize"
        try:
            anonymize_stats = anonymizer.run(test_creds)
        except Exception as e:
            _fail(sns_topic_arn, db_label, step, e, started_at)
            sys.exit(1)

        # Step 10: Prune old rows
        step = "prune"
        try:
            prune_stats = pruner.run(test_creds)
        except Exception as e:
            _fail(sns_topic_arn, db_label, step, e, started_at)
            sys.exit(1)

    finally:
        # Always restore original min capacity
        if original_min_acu is not None and test_cluster_id:
            try:
                current_min = get_cluster_min_capacity(test_cluster_id)
                if current_min != original_min_acu:
                    logger.info(
                        "Restoring cluster %s min capacity from %s to %s ACU",
                        test_cluster_id, current_min, original_min_acu,
                    )
                    set_cluster_min_capacity(test_cluster_id, original_min_acu)
            except Exception as e:
                logger.error("Failed to restore cluster min capacity: %s", e)

    # Success
    duration_seconds = int(time.time() - start_time)
    completed_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    source_id = prod_creds.get("dbClusterIdentifier", prod_creds["host"])
    target_id = test_creds.get("dbClusterIdentifier", test_creds["host"])

    logger.info(
        "Database refresh completed at %s | duration=%ds | databases=%s | source=%s | target=%s",
        completed_at,
        duration_seconds,
        ",".join(databases),
        source_id,
        target_id,
    )

    publish_notification(
        sns_topic_arn,
        f"DB Refresh SUCCESS - {db_label}",
        json.dumps({
            "status": "SUCCESS",
            "label": db_label,
            "databases": databases,
            "source_cluster": source_id,
            "target_cluster": target_id,
            "started_at": started_at,
            "completed_at": completed_at,
            "duration_seconds": duration_seconds,
            "refresh_stats": refresh_stats,
            "anonymize_stats": anonymize_stats,
            "prune_stats": prune_stats,
        }),
    )


if __name__ == "__main__":
    main()
