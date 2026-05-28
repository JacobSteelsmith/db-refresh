"""Unit tests for validate_cluster_roles(), validate_secret_arns(),
and validate_production_host() functions."""

import pytest

from refresh import (
    validate_cluster_roles,
    validate_secret_arns,
    validate_production_host,
)


class TestValidateClusterRoles:
    """Tests for cluster identity validation logic."""

    def test_valid_clusters_pass(self):
        """Valid production and test cluster identifiers pass validation."""
        prod = {"dbClusterIdentifier": "myapp-cluster"}
        test = {"dbClusterIdentifier": "myapp-test-cluster"}
        validate_cluster_roles(prod, test)

    def test_missing_prod_cluster_id_raises(self):
        """Raises ValueError when production secret has no dbClusterIdentifier."""
        prod = {"dbClusterIdentifier": ""}
        test = {"dbClusterIdentifier": "myapp-test-cluster"}
        with pytest.raises(ValueError, match="dbClusterIdentifier"):
            validate_cluster_roles(prod, test)

    def test_missing_test_cluster_id_raises(self):
        """Raises ValueError when test secret has no dbClusterIdentifier."""
        prod = {"dbClusterIdentifier": "myapp-cluster"}
        test = {"dbClusterIdentifier": ""}
        with pytest.raises(ValueError, match="dbClusterIdentifier"):
            validate_cluster_roles(prod, test)

    def test_missing_key_entirely_raises(self):
        """Raises ValueError when dbClusterIdentifier key is absent."""
        prod = {}
        test = {"dbClusterIdentifier": "myapp-test-cluster"}
        with pytest.raises(ValueError, match="dbClusterIdentifier"):
            validate_cluster_roles(prod, test)

    def test_identical_clusters_raises(self):
        """Raises ValueError when both secrets point to the same cluster."""
        creds = {"dbClusterIdentifier": "myapp-cluster"}
        with pytest.raises(ValueError, match="same cluster"):
            validate_cluster_roles(creds, creds)

    def test_prod_with_test_in_name_raises(self):
        """Raises ValueError when production cluster name contains 'test'."""
        prod = {"dbClusterIdentifier": "myapp-test-cluster"}
        test = {"dbClusterIdentifier": "myapp-test-other-cluster"}
        with pytest.raises(ValueError, match="Possible ARN swap"):
            validate_cluster_roles(prod, test)

    def test_test_without_test_in_name_raises(self):
        """Raises ValueError when test cluster name does not contain 'test'."""
        prod = {"dbClusterIdentifier": "myapp-cluster"}
        test = {"dbClusterIdentifier": "myapp-staging-cluster"}
        with pytest.raises(ValueError, match="without 'test'"):
            validate_cluster_roles(prod, test)

    def test_swapped_arns_detected(self):
        """Detects the exact catastrophic scenario: prod and test ARNs swapped."""
        real_prod = {"dbClusterIdentifier": "myapp-cluster"}
        real_test = {"dbClusterIdentifier": "myapp-test-cluster"}
        with pytest.raises(ValueError):
            validate_cluster_roles(real_test, real_prod)

    def test_case_insensitive_test_check(self):
        """The 'test' keyword check is case-insensitive."""
        prod = {"dbClusterIdentifier": "myapp-cluster"}
        test = {"dbClusterIdentifier": "myapp-TEST-cluster"}
        validate_cluster_roles(prod, test)


class TestValidateSecretArns:
    """Tests for secret ARN naming convention validation."""

    def test_valid_arns_pass(self):
        """Valid production and test ARNs pass validation."""
        prod_arn = "arn:aws:secretsmanager:us-east-1:123456789012:secret:prod/myapp/db-abc123"
        test_arn = "arn:aws:secretsmanager:us-east-1:123456789012:secret:test/myapp/db-xyz789"
        validate_secret_arns(prod_arn, test_arn)

    def test_identical_arns_raises(self):
        """Raises ValueError when both ARNs are the same."""
        arn = "arn:aws:secretsmanager:us-east-1:123456789012:secret:prod/myapp/db-abc123"
        with pytest.raises(ValueError, match="identical"):
            validate_secret_arns(arn, arn)

    def test_prod_arn_with_test_in_name_raises(self):
        """Raises ValueError when production ARN contains 'test'."""
        prod_arn = "arn:aws:secretsmanager:us-east-1:123456789012:secret:test/myapp/db-xyz789"
        test_arn = "arn:aws:secretsmanager:us-east-1:123456789012:secret:test/myapp/other-abc123"
        with pytest.raises(ValueError, match="PRODUCTION_SECRET_ARN contains 'test'"):
            validate_secret_arns(prod_arn, test_arn)

    def test_test_arn_with_prod_in_name_raises(self):
        """Raises ValueError when test ARN contains 'prod'."""
        prod_arn = "arn:aws:secretsmanager:us-east-1:123456789012:secret:prod/myapp/db-abc123"
        test_arn = "arn:aws:secretsmanager:us-east-1:123456789012:secret:prod/myapp/other-xyz789"
        with pytest.raises(ValueError, match="TEST_SECRET_ARN contains 'prod'"):
            validate_secret_arns(prod_arn, test_arn)

    def test_swapped_arns_detected(self):
        """Detects swapped ARNs."""
        real_prod = "arn:aws:secretsmanager:us-east-1:123456789012:secret:prod/myapp/db-abc123"
        real_test = "arn:aws:secretsmanager:us-east-1:123456789012:secret:test/myapp/db-xyz789"
        validate_secret_arns(real_prod, real_test)
        with pytest.raises(ValueError):
            validate_secret_arns(real_test, real_prod)


class TestValidateProductionHost:
    """Tests for production read-only endpoint validation."""

    def test_valid_ro_endpoint_passes(self):
        """A read-only Aurora endpoint passes validation."""
        validate_production_host(
            "myapp-cluster.cluster-ro-abc123.us-east-1.rds.amazonaws.com"
        )

    def test_readwrite_endpoint_raises(self):
        """A read-write Aurora endpoint raises ValueError."""
        with pytest.raises(ValueError, match="read-only"):
            validate_production_host(
                "myapp-cluster.cluster-abc123.us-east-1.rds.amazonaws.com"
            )

    def test_instance_endpoint_raises(self):
        """A direct instance endpoint raises ValueError."""
        with pytest.raises(ValueError, match="cluster-ro-"):
            validate_production_host(
                "myapp-instance-1.abc123.us-east-1.rds.amazonaws.com"
            )

    def test_test_cluster_endpoint_raises(self):
        """The test cluster endpoint raises ValueError (no cluster-ro-)."""
        with pytest.raises(ValueError, match="read-only"):
            validate_production_host(
                "myapp-test-cluster.cluster-abc123.us-east-1.rds.amazonaws.com"
            )

    def test_case_insensitive(self):
        """The check is case-insensitive."""
        validate_production_host(
            "myapp-cluster.CLUSTER-RO-abc123.us-east-1.rds.amazonaws.com"
        )
