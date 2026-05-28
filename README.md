# db-refresh

Automated periodic refresh of one or more databases on a test Aurora cluster from a production read-only endpoint, using an ECS Fargate task that pipes `mysqldump` directly into `mysql`. After the refresh, PII is anonymized and old rows are pruned — all driven by a declarative registry in `column_registry.py`.

## Why Fargate Instead of Lambda

Lambda has a hard 15-minute timeout. A full database refresh can take longer than that, and if the Aurora Serverless test cluster pauses mid-import, Lambda would time out before it could recover. Fargate has no timeout constraint — the task runs until the dump/restore completes.

## How It Works

An EventBridge rule triggers a Fargate task on a configurable schedule (default: Sunday 02:00 UTC). The task:

1. Parses the `DATABASES` environment variable for the list of databases to refresh
2. Validates secret ARN naming conventions and cluster identifiers
3. Verifies the production host is a read-only endpoint (`cluster-ro-`)
4. Retrieves database credentials from Secrets Manager
5. Scales up the test cluster's minimum ACU for import performance
6. Wakes up the test cluster (Aurora Serverless may be paused after inactivity)
7. Runs `mysqldump --databases <list>` against the production read-only endpoint with SSL verification
8. Pipes the output into `mysql` on the test cluster
9. Anonymizes PII columns defined in `column_registry.PII_COLUMNS`
10. Prunes old rows from tables defined in `column_registry.PRUNE_TABLES`
11. Restores the test cluster's original minimum ACU
12. Publishes a success/failure notification to SNS

## Safety Guardrails

Multiple layers prevent the catastrophic scenario of overwriting production with test data:

| Layer                          | What it checks                                                                  |
| :----------------------------- | :------------------------------------------------------------------------------ |
| ARN name validation            | Production ARN must not contain "test"; test ARN must not contain "prod"        |
| Cluster identifier validation  | Production cluster must not contain "test"; test cluster must contain "test"    |
| Read-only endpoint enforcement | Production host must contain `cluster-ro-` (Aurora read-only endpoint)          |
| SSL verification               | `--ssl-mode=VERIFY_CA` with RDS CA bundle ensures connection to genuine RDS     |
| Identical ARN check            | Aborts if both ARNs resolve to the same value                                   |
| Identical cluster check        | Aborts if both secrets resolve to the same `dbClusterIdentifier`                |

## Project Structure

```
db-refresh/
    Dockerfile              # Python 3.12 + MySQL 8.0 client + RDS CA bundle
    refresh.py              # Entry point — orchestrates the full refresh flow
    anonymizer.py           # PII anonymization engine
    pruner.py               # Old-row pruning engine
    column_registry.py      # Declarative registry: PII columns + prune tables
    pruner_dryrun.py        # Local dry-run tool (no deletions)
    template.yaml           # CloudFormation stack (ECS Fargate + EventBridge)
    cloudformation-deploy.sh
    container-update.sh
    task-run.sh
    tests/                  # Unit tests (pytest)
```

## Configuration

### 1. Define your databases and PII columns

Edit `column_registry.py` to declare:

- **`ENCRYPTION_KEY_ENV_VARS`** — maps database name to the environment variable holding its AES encryption key ARN (only needed for encrypted columns)
- **`PII_COLUMNS`** — every column that contains PII and should be anonymized after refresh
- **`PRUNE_TABLES`** — every table that should have old rows deleted after refresh

```python
# column_registry.py example

ENCRYPTION_KEY_ENV_VARS = {
    "myapp": "MYAPP_ENC_KEY_ARN",
}

PII_COLUMNS = [
    PiiColumn("myapp", "users", "first_name", PiiType.FIRSTNAME, StorageType.PLAINTEXT),
    PiiColumn("myapp", "users", "email",      PiiType.EMAIL,     StorageType.PLAINTEXT),
    PiiColumn("myapp", "users", "ssn",        PiiType.SSN,       StorageType.ENCRYPTED),
]

PRUNE_TABLES = [
    PruneTable("myapp", "audit_log", "created_at"),
]
```

### 2. Update the CloudFormation template

If you added encryption key entries to `ENCRYPTION_KEY_ENV_VARS`, add matching parameters and container environment variables to `template.yaml`. The comments in the template mark exactly where to add them.

### 3. Fill in deployment scripts

Edit `cloudformation-deploy.sh` and `task-run.sh` with your AWS account's VPC ID, subnet IDs, and secret ARNs.

## CloudFormation Parameters

| Parameter              | Default                    | Description                                    |
| :--------------------- | :------------------------- | :--------------------------------------------- |
| `ProductionSecretArn`  | *(required)*               | Secrets Manager ARN for prod RO credentials    |
| `TestSecretArn`        | *(required)*               | Secrets Manager ARN for test credentials       |
| `VpcId`                | *(required)*               | VPC where both clusters reside                 |
| `SubnetIds`            | *(required)*               | Public subnets with RDS access                 |
| `ImageUri`             | *(required)*               | ECR image URI                                  |
| `Databases`            | `myapp,myapp_reporting`    | Comma-separated list of databases to refresh   |
| `ScheduleExpression`   | `cron(0 2 ? * SUN *)`      | EventBridge schedule (Sunday 02:00 UTC)        |
| `TaskCpu`              | `1024`                     | Fargate CPU units (1024 = 1 vCPU)              |
| `TaskMemory`           | `2048`                     | Fargate memory in MB                           |
| `LogRetentionDays`     | `30`                       | CloudWatch log retention                       |
| `RefreshMinAcu`        | `16`                       | Min ACU during refresh (restored after)        |

## Deployment

### 1. Build and push the container image

```bash
./container-update.sh
```

### 2. Deploy the CloudFormation stack

```bash
./cloudformation-deploy.sh
```

### 3. Post-deploy networking (one-time)

After the stack deploys, grant the Fargate task's security group access to both RDS clusters on port 3306:

```bash
TASK_SG=$(aws cloudformation describe-stacks --stack-name db-refresh \
    --query "Stacks[0].Outputs[?OutputKey=='TaskSecurityGroupId'].OutputValue" --output text)

aws ec2 authorize-security-group-ingress \
    --group-id <your-rds-security-group-id> \
    --protocol tcp \
    --port 3306 \
    --source-group "${TASK_SG}"
```

### 4. Subscribe to notifications

```bash
SNS_ARN=$(aws cloudformation describe-stacks --stack-name db-refresh \
    --query "Stacks[0].Outputs[?OutputKey=='SNSTopicArn'].OutputValue" --output text)

aws sns subscribe --topic-arn "${SNS_ARN}" --protocol email --notification-endpoint your-email@example.com
```

## Manual Trigger

```bash
./task-run.sh
```

## Monitoring

```bash
aws logs tail /ecs/db-refresh --follow
```

## Running Tests

```bash
# Set up virtual environment (one-time)
python3 -m venv .venv
.venv/bin/pip install pytest boto3 pymysql

# Run tests
.venv/bin/pytest tests/ -v
```

## Dry-Run the Pruner

Preview how many rows would be deleted without making any changes:

```bash
DB_HOST=127.0.0.1 DB_USER=root DB_PASSWORD=secret python pruner_dryrun.py
```

## Anonymization Details

The anonymizer replaces PII with deterministic fake values keyed on the row's primary key:

| PII Type        | Fake value pattern              |
| :-------------- | :------------------------------ |
| `FIRSTNAME`     | `TestFirst_<id>`                |
| `LASTNAME`      | `TestLast_<id>`                 |
| `EMAIL`         | `test_<id>@example.com`         |
| `PHONE`         | `555-000-<id % 10000>`          |
| `ADDRESS`       | `<id> Test Street`              |
| `SSN`           | `000-00-<id % 10000>`           |
| `USERNAME`      | `testuser_<id>`                 |
| `CITY`          | `Testville` (constant)          |
| `ZIP`           | `00000` (constant)              |
| `DATE_OF_BIRTH` | `1990-01-01` (constant)         |
| `IP_ADDRESS`    | `0.0.0.0` (constant)            |
| `CARD_LAST_FOUR`| `0000` (constant)               |
| `PICTURE`       | `NULL`                          |

Encrypted columns are re-encrypted with the same AES key after replacement.

## Pruning Strategy

For each table in `PRUNE_TABLES`, the pruner chooses between two strategies based on the ratio of rows to keep vs. rows to remove:

- **Swap** (most rows are old): creates a temp table, copies rows to keep, truncates the original, copies back. O(1) truncate makes this fast for heavily aged tables.
- **Batched delete** (most rows are recent): deletes in batches of 50,000 rows to avoid long-running transactions.
