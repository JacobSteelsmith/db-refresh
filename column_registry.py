"""Declarative PII column and prune table registry.

Single source of truth for all PII column mappings and prune table definitions.
Edit this file to add or remove databases, tables, and columns from the
anonymization and pruning pipelines.

Encryption keys:
    For each database that has ENCRYPTED columns, add an entry to
    ENCRYPTION_KEY_ENV_VARS mapping the database name to the environment
    variable that holds the Secrets Manager ARN for its AES key.
"""

from dataclasses import dataclass
from enum import Enum
from typing import Dict, List


class PiiType(Enum):
    """PII category — determines the fake value generator used."""
    FIRSTNAME = "firstname"
    LASTNAME = "lastname"
    MIDDLENAME = "middlename"
    MAIDENNAME = "maidenname"
    EMAIL = "email"
    PHONE = "phone"
    ADDRESS = "address"
    CITY = "city"
    ZIP = "zip"
    DATE_OF_BIRTH = "date_of_birth"
    SSN = "ssn"
    IP_ADDRESS = "ip_address"
    CARD_LAST_FOUR = "card_last_four"
    USERNAME = "username"
    PICTURE = "picture"


class StorageType(Enum):
    ENCRYPTED = "encrypted"
    PLAINTEXT = "plaintext"


@dataclass(frozen=True)
class PiiColumn:
    database: str
    table: str
    column: str
    pii_type: PiiType
    storage_type: StorageType


@dataclass(frozen=True)
class PruneTable:
    database: str
    table: str
    date_column: str


# ---------------------------------------------------------------------------
# ENCRYPTION_KEY_ENV_VARS
#
# Maps database name -> environment variable holding the Secrets Manager ARN
# for that database's AES encryption key.
#
# Example:
#   "myapp": "MYAPP_ENC_KEY_ARN"
#
# The corresponding CloudFormation parameter and container environment variable
# must use the same name.
# ---------------------------------------------------------------------------
ENCRYPTION_KEY_ENV_VARS: Dict[str, str] = {
    # "myapp": "MYAPP_ENC_KEY_ARN",
}


# ---------------------------------------------------------------------------
# PII_COLUMNS
#
# Declare every column that contains PII and needs to be anonymized after
# a production-to-test refresh.
#
# StorageType.ENCRYPTED  — column is AES-encrypted; the anonymizer will
#                          re-encrypt the fake value with the same key.
# StorageType.PLAINTEXT  — column is stored as plain text; the anonymizer
#                          will overwrite it directly.
#
# Example entries:
#
#   PiiColumn("myapp", "users", "first_name", PiiType.FIRSTNAME, StorageType.PLAINTEXT),
#   PiiColumn("myapp", "users", "last_name",  PiiType.LASTNAME,  StorageType.PLAINTEXT),
#   PiiColumn("myapp", "users", "email",      PiiType.EMAIL,     StorageType.PLAINTEXT),
#   PiiColumn("myapp", "users", "ssn",        PiiType.SSN,       StorageType.ENCRYPTED),
# ---------------------------------------------------------------------------
PII_COLUMNS: List[PiiColumn] = [
    # Add your PII column definitions here.
    # See the examples above and the PiiType / StorageType enums for options.
]


# ---------------------------------------------------------------------------
# PRUNE_TABLES
#
# Declare every table that should have old rows deleted after a refresh.
# The pruner removes rows whose date_column value is older than the cutoff
# (default: 1 year).
#
# Example entries:
#
#   PruneTable("myapp", "audit_log",    "created_at"),
#   PruneTable("myapp", "session_log",  "created_at"),
# ---------------------------------------------------------------------------
PRUNE_TABLES: List[PruneTable] = [
    # Add your prune table definitions here.
]
