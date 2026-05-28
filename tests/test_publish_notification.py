"""Unit tests for publish_notification function."""

from unittest.mock import patch, MagicMock
import logging

from refresh import publish_notification


class TestPublishNotification:
    """Tests for publish_notification."""

    @patch("refresh.boto3")
    def test_publishes_message_to_sns(self, mock_boto3):
        """Verify SNS publish is called with correct arguments."""
        mock_client = MagicMock()
        mock_boto3.client.return_value = mock_client

        publish_notification(
            "arn:aws:sns:us-east-1:123456789012:MyTopic",
            "Test Subject",
            '{"status": "SUCCESS"}',
        )

        mock_boto3.client.assert_called_once_with("sns")
        mock_client.publish.assert_called_once_with(
            TopicArn="arn:aws:sns:us-east-1:123456789012:MyTopic",
            Subject="Test Subject",
            Message='{"status": "SUCCESS"}',
        )

    @patch("refresh.boto3")
    def test_logs_error_on_sns_failure(self, mock_boto3, caplog):
        """Verify SNS errors are logged without re-raising."""
        mock_client = MagicMock()
        mock_boto3.client.return_value = mock_client
        mock_client.publish.side_effect = Exception("SNS unavailable")

        with caplog.at_level(logging.ERROR, logger=""):
            publish_notification(
                "arn:aws:sns:us-east-1:123456789012:MyTopic",
                "Subject",
                "message",
            )

        assert "Failed to publish SNS notification" in caplog.text
        assert "SNS unavailable" in caplog.text

    @patch("refresh.boto3")
    def test_does_not_raise_on_sns_failure(self, mock_boto3):
        """Verify the function does not propagate SNS exceptions."""
        mock_client = MagicMock()
        mock_boto3.client.return_value = mock_client
        mock_client.publish.side_effect = Exception("Network error")

        # Should not raise
        publish_notification("arn:aws:sns:us-east-1:123:topic", "Subj", "msg")
