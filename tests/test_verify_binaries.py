"""Unit tests for verify_binaries() and verify_ssl_ca() functions."""

from unittest.mock import patch

import pytest

from refresh import verify_binaries, verify_ssl_ca


class TestVerifyBinaries:
    """Tests for binary verification logic."""

    def test_both_binaries_present(self):
        """verify_binaries succeeds when both mysqldump and mysql are found."""
        with patch("refresh.shutil.which", return_value="/usr/bin/fake"):
            verify_binaries()  # Should not raise

    def test_mysqldump_missing(self):
        """verify_binaries raises when mysqldump is missing."""
        def which_side_effect(name):
            return None if name == "mysqldump" else "/usr/bin/mysql"

        with patch("refresh.shutil.which", side_effect=which_side_effect):
            with pytest.raises(EnvironmentError, match="mysqldump"):
                verify_binaries()

    def test_mysql_missing(self):
        """verify_binaries raises when mysql is missing."""
        def which_side_effect(name):
            return "/usr/bin/mysqldump" if name == "mysqldump" else None

        with patch("refresh.shutil.which", side_effect=which_side_effect):
            with pytest.raises(EnvironmentError, match="mysql"):
                verify_binaries()

    def test_both_binaries_missing(self):
        """verify_binaries raises identifying both binaries when neither is found."""
        with patch("refresh.shutil.which", return_value=None):
            with pytest.raises(EnvironmentError, match="mysqldump") as exc_info:
                verify_binaries()
            assert "mysql" in str(exc_info.value)


class TestVerifySslCa:
    """Tests for SSL CA bundle verification."""

    def test_ca_file_exists(self):
        """verify_ssl_ca succeeds when the CA bundle file exists."""
        with patch("refresh.os.path.isfile", return_value=True):
            verify_ssl_ca()  # Should not raise

    def test_ca_file_missing(self):
        """verify_ssl_ca raises FileNotFoundError when CA bundle is missing."""
        with patch("refresh.os.path.isfile", return_value=False):
            with pytest.raises(FileNotFoundError, match="global-bundle.pem"):
                verify_ssl_ca()
