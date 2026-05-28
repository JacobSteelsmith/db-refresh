"""Unit tests for get_secret() function."""

import json
from unittest.mock import MagicMock, patch

import pytest

from refresh import get_secret


VALID_SECRET = {
    "host": "myapp-cluster.cluster-ro-abc123.us-east-1.rds.amazonaws.com",
    "port": 3306,
    "username": "admin",
    "password": "s3cret",
}


class TestGetSecret:
    """Tests for Secrets Manager credential retrieval."""

    @patch("refresh.boto3.client")
    def test_returns_credentials_from_valid_secret(self, mock_client_factory):
        """get_secret returns host, port, username, password from a valid secret."""
        mock_client = MagicMock()
        mock_client.get_secret_value.return_value = {
            "SecretString": json.dumps(VALID_SECRET),
        }
        mock_client_factory.return_value = mock_client

        result = get_secret("arn:aws:secretsmanager:us-east-1:123456789012:secret:prod/myapp/db-abc123")

        assert result["host"] == VALID_SECRET["host"]
        assert result["port"] == VALID_SECRET["port"]
        assert result["username"] == VALID_SECRET["username"]
        assert result["password"] == VALID_SECRET["password"]

    @patch("refresh.boto3.client")
    def test_calls_get_secret_value_with_arn(self, mock_client_factory):
        """get_secret passes the ARN to get_secret_value as SecretId."""
        mock_client = MagicMock()
        mock_client.get_secret_value.return_value = {
            "SecretString": json.dumps(VALID_SECRET),
        }
        mock_client_factory.return_value = mock_client

        arn = "arn:aws:secretsmanager:us-east-1:123456789012:secret:prod/myapp/db-abc123"
        get_secret(arn)

        mock_client.get_secret_value.assert_called_once_with(SecretId=arn)

    @patch("refresh.boto3.client")
    def test_raises_key_error_when_host_missing(self, mock_client_factory):
        """get_secret raises KeyError when host is missing."""
        secret = {k: v for k, v in VALID_SECRET.items() if k != "host"}
        mock_client = MagicMock()
        mock_client.get_secret_value.return_value = {
            "SecretString": json.dumps(secret),
        }
        mock_client_factory.return_value = mock_client

        with pytest.raises(KeyError, match="host"):
            get_secret("arn:aws:secretsmanager:us-east-1:123456789012:secret:prod/myapp/db-abc123")

    @patch("refresh.boto3.client")
    def test_raises_key_error_when_password_missing(self, mock_client_factory):
        """get_secret raises KeyError when password is missing."""
        secret = {k: v for k, v in VALID_SECRET.items() if k != "password"}
        mock_client = MagicMock()
        mock_client.get_secret_value.return_value = {
            "SecretString": json.dumps(secret),
        }
        mock_client_factory.return_value = mock_client

        with pytest.raises(KeyError, match="password"):
            get_secret("arn:aws:secretsmanager:us-east-1:123456789012:secret:prod/myapp/db-abc123")

    @patch("refresh.boto3.client")
    def test_raises_key_error_lists_all_missing_fields(self, mock_client_factory):
        """get_secret error message lists all missing fields."""
        mock_client = MagicMock()
        mock_client.get_secret_value.return_value = {
            "SecretString": json.dumps({}),
        }
        mock_client_factory.return_value = mock_client

        with pytest.raises(KeyError, match="host") as exc_info:
            get_secret("arn:aws:secretsmanager:us-east-1:123456789012:secret:prod/myapp/db-abc123")
        err_msg = str(exc_info.value)
        assert "port" in err_msg
        assert "username" in err_msg
        assert "password" in err_msg
