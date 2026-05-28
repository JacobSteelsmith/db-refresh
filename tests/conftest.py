"""Add the project root to sys.path so tests can import refresh."""

import sys
import os
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


@pytest.fixture
def mock_test_creds():
    """Mock test cluster credentials matching the structure from Secrets Manager."""
    return {
        "host": "myapp-test-cluster.cluster-abc123.us-east-1.rds.amazonaws.com",
        "port": "3306",
        "username": "testadmin",
        "password": "testpassword123",
        "dbClusterIdentifier": "myapp-test-cluster",
    }


@pytest.fixture
def mock_pymysql_conn():
    """Mock pymysql connection with cursor support."""
    conn = MagicMock()
    cursor = MagicMock()
    conn.cursor.return_value = cursor
    cursor.__enter__ = MagicMock(return_value=cursor)
    cursor.__exit__ = MagicMock(return_value=False)
    return conn


@pytest.fixture
def mock_secrets_client():
    """Mock boto3 Secrets Manager client that returns fake encryption keys."""
    client = MagicMock()
    client.get_secret_value.return_value = {
        "SecretString": "fake-encryption-key-for-testing"
    }
    return client
