"""Unit tests for run_refresh() and parse_databases() functions."""

from unittest.mock import patch, MagicMock

import pytest

from refresh import run_refresh, parse_databases, SSL_CA_PATH


PROD_CREDS = {
    "host": "myapp-cluster.cluster-ro-abc123.us-east-1.rds.amazonaws.com",
    "port": 3306,
    "username": "readonly_user",
    "password": "prodpass",
}

TEST_CREDS = {
    "host": "myapp-test-cluster.cluster-abc123.us-east-1.rds.amazonaws.com",
    "port": 3306,
    "username": "admin",
    "password": "testpass",
}

DATABASES = ["myapp", "myapp_reporting", "myapp_archive"]


class TestParseDatabases:
    """Tests for the DATABASES environment variable parser."""

    def test_parses_comma_separated(self):
        assert parse_databases("myapp,myapp_reporting,myapp_archive") == [
            "myapp", "myapp_reporting", "myapp_archive",
        ]

    def test_strips_whitespace(self):
        assert parse_databases(" myapp , myapp_reporting , myapp_archive ") == [
            "myapp", "myapp_reporting", "myapp_archive",
        ]

    def test_empty_string_raises(self):
        with pytest.raises(ValueError, match="empty"):
            parse_databases("")

    def test_whitespace_only_raises(self):
        with pytest.raises(ValueError, match="empty"):
            parse_databases("   ")

    def test_single_database(self):
        assert parse_databases("myapp") == ["myapp"]

    def test_trailing_comma_ignored(self):
        assert parse_databases("myapp,myapp_reporting,") == ["myapp", "myapp_reporting"]


class TestRunRefresh:
    """Tests for the mysqldump | mysql pipe."""

    @patch("refresh.subprocess.Popen")
    def test_dump_command_has_required_flags(self, mock_popen):
        """mysqldump command includes all required flags."""
        dump_proc = MagicMock()
        dump_proc.stdout = MagicMock()
        dump_proc.communicate.return_value = (b"", b"")
        dump_proc.returncode = 0

        restore_proc = MagicMock()
        restore_proc.communicate.return_value = (b"", b"")
        restore_proc.returncode = 0

        mock_popen.side_effect = [dump_proc, restore_proc] * len(DATABASES)

        run_refresh(PROD_CREDS, TEST_CREDS, DATABASES)

        dump_cmd = mock_popen.call_args_list[0][0][0]

        assert dump_cmd[0] == "mysqldump"
        assert "--ssl-mode=VERIFY_CA" in dump_cmd
        assert f"--ssl-ca={SSL_CA_PATH}" in dump_cmd
        assert "--databases" in dump_cmd
        assert "--routines" in dump_cmd
        assert "--triggers" in dump_cmd
        assert "--no-tablespaces" in dump_cmd
        assert "--single-transaction" in dump_cmd
        assert "--skip-lock-tables" in dump_cmd
        assert "--skip-add-locks" in dump_cmd
        assert "--set-gtid-purged=OFF" in dump_cmd
        assert "--quick" in dump_cmd
        assert "--max-allowed-packet=1G" in dump_cmd
        assert "--compression-algorithms=zstd,zlib" in dump_cmd

    @patch("refresh.subprocess.Popen")
    def test_dump_includes_database_name(self, mock_popen):
        """mysqldump command includes the database name after --databases."""
        dump_proc = MagicMock()
        dump_proc.stdout = MagicMock()
        dump_proc.communicate.return_value = (b"", b"")
        dump_proc.returncode = 0

        restore_proc = MagicMock()
        restore_proc.communicate.return_value = (b"", b"")
        restore_proc.returncode = 0

        # Each database gets its own dump+restore pair
        mock_popen.side_effect = [dump_proc, restore_proc] * len(DATABASES)

        run_refresh(PROD_CREDS, TEST_CREDS, DATABASES)

        # Each call pair should have the corresponding database name
        for i, db in enumerate(DATABASES):
            dump_cmd = mock_popen.call_args_list[i * 2][0][0]
            db_idx = dump_cmd.index("--databases")
            assert dump_cmd[db_idx + 1] == db

    @patch("refresh.subprocess.Popen")
    def test_dump_reads_from_production(self, mock_popen):
        """mysqldump connects to the production host."""
        dump_proc = MagicMock()
        dump_proc.stdout = MagicMock()
        dump_proc.communicate.return_value = (b"", b"")
        dump_proc.returncode = 0

        restore_proc = MagicMock()
        restore_proc.communicate.return_value = (b"", b"")
        restore_proc.returncode = 0

        mock_popen.side_effect = [dump_proc, restore_proc] * len(DATABASES)

        run_refresh(PROD_CREDS, TEST_CREDS, DATABASES)

        dump_cmd = mock_popen.call_args_list[0][0][0]
        host_idx = dump_cmd.index("-h")
        assert dump_cmd[host_idx + 1] == PROD_CREDS["host"]
        assert f"-p{PROD_CREDS['password']}" in dump_cmd
        assert f"-p{TEST_CREDS['password']}" not in dump_cmd

    @patch("refresh.subprocess.Popen")
    def test_restore_writes_to_test(self, mock_popen):
        """mysql restore connects to the test host."""
        dump_proc = MagicMock()
        dump_proc.stdout = MagicMock()
        dump_proc.communicate.return_value = (b"", b"")
        dump_proc.returncode = 0

        restore_proc = MagicMock()
        restore_proc.communicate.return_value = (b"", b"")
        restore_proc.returncode = 0

        mock_popen.side_effect = [dump_proc, restore_proc] * len(DATABASES)

        run_refresh(PROD_CREDS, TEST_CREDS, DATABASES)

        restore_cmd = mock_popen.call_args_list[1][0][0]
        host_idx = restore_cmd.index("-h")
        assert restore_cmd[host_idx + 1] == TEST_CREDS["host"]
        assert f"-p{TEST_CREDS['password']}" in restore_cmd
        assert f"-p{PROD_CREDS['password']}" not in restore_cmd

    @patch("refresh.subprocess.Popen")
    def test_no_database_name_on_restore(self, mock_popen):
        """mysql restore command has no database name (--databases creates them)."""
        dump_proc = MagicMock()
        dump_proc.stdout = MagicMock()
        dump_proc.communicate.return_value = (b"", b"")
        dump_proc.returncode = 0

        restore_proc = MagicMock()
        restore_proc.communicate.return_value = (b"", b"")
        restore_proc.returncode = 0

        mock_popen.side_effect = [dump_proc, restore_proc] * len(DATABASES)

        run_refresh(PROD_CREDS, TEST_CREDS, DATABASES)

        restore_cmd = mock_popen.call_args_list[1][0][0]
        assert restore_cmd[0] == "mysql"
        assert len(restore_cmd) == 8
        assert restore_cmd[-1].startswith("-p")

    @patch("refresh.subprocess.Popen")
    def test_dump_failure_records_in_failed(self, mock_popen):
        """A mysqldump failure is recorded in the 'failed' dict."""
        dump_proc = MagicMock()
        dump_proc.stdout = MagicMock()
        dump_proc.communicate.return_value = (b"", b"mysqldump: error")
        dump_proc.returncode = 1

        restore_proc = MagicMock()
        restore_proc.communicate.return_value = (b"", b"")
        restore_proc.returncode = 0

        mock_popen.side_effect = [dump_proc, restore_proc] * len(DATABASES)

        result = run_refresh(PROD_CREDS, TEST_CREDS, DATABASES)

        assert DATABASES[0] in result["failed"]
        assert "mysqldump failed" in result["failed"][DATABASES[0]]

    @patch("refresh.subprocess.Popen")
    def test_restore_failure_records_in_failed(self, mock_popen):
        """A mysql import failure is recorded in the 'failed' dict."""
        dump_proc = MagicMock()
        dump_proc.stdout = MagicMock()
        dump_proc.communicate.return_value = (b"", b"")
        dump_proc.returncode = 0

        restore_proc = MagicMock()
        restore_proc.communicate.return_value = (b"", b"ERROR 1045")
        restore_proc.returncode = 1

        mock_popen.side_effect = [dump_proc, restore_proc] * len(DATABASES)

        result = run_refresh(PROD_CREDS, TEST_CREDS, DATABASES)

        assert DATABASES[0] in result["failed"]
        assert "mysql import failed" in result["failed"][DATABASES[0]]

    @patch("refresh.subprocess.Popen")
    def test_pipe_wiring(self, mock_popen):
        """dump stdout is piped to restore stdin, then closed."""
        dump_stdout = MagicMock()
        dump_proc = MagicMock()
        dump_proc.stdout = dump_stdout
        dump_proc.communicate.return_value = (b"", b"")
        dump_proc.returncode = 0

        restore_proc = MagicMock()
        restore_proc.communicate.return_value = (b"", b"")
        restore_proc.returncode = 0

        mock_popen.side_effect = [dump_proc, restore_proc] * len(DATABASES)

        run_refresh(PROD_CREDS, TEST_CREDS, DATABASES)

        restore_kwargs = mock_popen.call_args_list[1][1]
        assert restore_kwargs["stdin"] == dump_stdout

        # Called once per database
        assert dump_stdout.close.call_count == len(DATABASES)

    @patch("refresh.subprocess.Popen")
    def test_no_add_drop_database_flag(self, mock_popen):
        """--add-drop-database must NOT be present (causes sequencing issues)."""
        dump_proc = MagicMock()
        dump_proc.stdout = MagicMock()
        dump_proc.communicate.return_value = (b"", b"")
        dump_proc.returncode = 0

        restore_proc = MagicMock()
        restore_proc.communicate.return_value = (b"", b"")
        restore_proc.returncode = 0

        mock_popen.side_effect = [dump_proc, restore_proc] * len(DATABASES)

        run_refresh(PROD_CREDS, TEST_CREDS, DATABASES)

        dump_cmd = mock_popen.call_args_list[0][0][0]
        assert "--add-drop-database" not in dump_cmd
