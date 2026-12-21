import os
from unittest.mock import patch, MagicMock

os.environ.setdefault("ENVIRONMENT", "test")

import pytest

from api.contact.contact_service import verify_recaptcha, send_confirmation_email, send_slack_notification


@pytest.fixture(autouse=True)
def recaptcha_secret(monkeypatch):
    # Without a secret verify_recaptcha fails open and never calls
    # Google, which is why this directory was excluded from CI.
    monkeypatch.setenv("GOOGLE_CAPTCHA_SECRET_KEY", "test-secret")

class TestContactService:
    """Test cases for the contact service module."""
    
    @patch('api.contact.contact_service.requests.post')
    def test_verify_recaptcha_success(self, mock_post):
        """Test successful reCAPTCHA verification."""
        # Setup
        mock_response = MagicMock()
        mock_response.json.return_value = {"success": True}
        mock_post.return_value = mock_response
        
        # Execute
        result = verify_recaptcha("test-token")
        
        # Assert
        assert result is True
        mock_post.assert_called_once()
    
    @patch('api.contact.contact_service.requests.post')
    def test_verify_recaptcha_failure(self, mock_post):
        """Test failed reCAPTCHA verification."""
        # Setup
        mock_response = MagicMock()
        mock_response.json.return_value = {"success": False}
        mock_post.return_value = mock_response
        
        # Execute
        result = verify_recaptcha("invalid-token")
        
        # Assert
        assert result is False
        mock_post.assert_called_once()
    
    @patch('api.contact.contact_service.resend.Emails.send')
    def test_send_confirmation_email_success(self, mock_send, monkeypatch):
        """Test successful email sending."""
        monkeypatch.setenv("RESEND_WELCOME_EMAIL_KEY", "test-api-key")
        mock_send.return_value = {"id": "test-email-id"}

        # send_confirmation_email takes the stored submission dict.
        result = send_confirmation_email({
            "id": "test-id", "firstName": "John", "lastName": "Doe",
            "email": "john@example.com", "organization": "Test Org",
            "inquiryType": "hackathon", "message": "Hello",
            "timestamp": "2026-12-21T00:00:00", "receiveUpdates": True,
        })
        
        # Assert
        assert result is True
        mock_send.assert_called_once()
    
    @patch('api.contact.contact_service.send_slack')
    def test_send_slack_notification_success(self, mock_send_slack):
        """Test successful Slack notification."""
        # Setup
        contact_data = {
            "id": "test-id",
            "firstName": "John",
            "lastName": "Doe",
            "email": "john@example.com",
            "organization": "Test Org",
            "inquiryType": "hackathon",
            "message": "Test message",
            "receiveUpdates": True
        }
        
        # Execute
        result = send_slack_notification(contact_data)
        
        # Assert
        assert result is True
        mock_send_slack.assert_called_once()