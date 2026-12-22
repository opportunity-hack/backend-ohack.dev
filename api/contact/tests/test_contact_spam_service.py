"""Contact submission spam routing: what gets stored, Slacked, emailed.

MockFirestore plus patched reCAPTCHA / Slack / Resend, so nothing here
touches the network and no env vars are needed beyond the test setup.
"""
import os
from unittest.mock import patch

os.environ.setdefault("ENVIRONMENT", "test")

import pytest
from mockfirestore import MockFirestore

from api.contact import contact_service as svc

# submit_contact_form carries a process-global RateLimiter that sleeps
# after 5 calls a minute. Tests call the unwrapped function so the suite
# never sleeps; rate limiting itself is unchanged by this work.
submit = svc.submit_contact_form.__wrapped__

BASE = dict(
    ip_address="203.0.113.10",
    first_name="Alex",
    last_name="Example",
    email="alex@example.com",
    organization="Example Org",
    inquiry_type="general",
    message="When does registration open for the fall hackathon?",
    receive_updates=True,
    recaptcha_token="test-token",
)


@pytest.fixture
def harness(monkeypatch):
    monkeypatch.delenv("FLASK_ENV", raising=False)
    db = MockFirestore()
    with patch.object(svc, "get_db", return_value=db), \
            patch.object(svc, "verify_recaptcha_detailed",
                         return_value={"success": True, "score": 0.9}), \
            patch.object(svc, "send_slack") as slack, \
            patch.object(svc, "send_confirmation_email",
                         return_value=True) as email:
        yield db, slack, email


def stored(db, contact_id):
    return db.collection("contact_submissions").document(contact_id).get().to_dict()


def test_clean_submission_notifies_both(harness):
    db, slack, email = harness
    result = submit(**BASE)
    assert result["success"] is True
    doc = stored(db, result["id"])
    assert doc["status"] == "new"
    assert doc["spamScore"] == 0
    assert doc["spamReasons"] == []
    assert doc["recaptchaScore"] == 0.9
    assert doc["ip_address"] == "203.0.113.10"
    email.assert_called_once()
    slack.assert_called_once()
    assert "Possible spam" not in slack.call_args.kwargs["message"]


def test_spam_is_quarantined_with_identical_success(harness):
    db, slack, email = harness
    clean = submit(**BASE)
    spam = submit(**{**BASE,
                     "inquiry_type": "other",
                     "message": "I help many local companies. Could I come "
                                "by and offer a complimentary cleaning "
                                "bid? Respond with stop to optout."})
    # Same response shape as a real submission: senders learn nothing.
    assert set(spam) == set(clean) == {"success", "id"}
    assert spam["success"] is True

    doc = stored(db, spam["id"])
    assert doc["status"] == "spam"
    assert doc["spamScore"] >= 65
    assert "opt_out_footer" in doc["spamReasons"]
    # Stored for admin review, but only the clean submission notified.
    email.assert_called_once()
    slack.assert_called_once()


def test_suspect_goes_to_slack_flagged_without_email(harness):
    db, slack, email = harness
    result = submit(**{**BASE,
                       "message": "We design and produce participant "
                                  "shirts and hoodies. Happy to put "
                                  "together a quote based on quantities. "
                                  "Who handles merchandise purchasing?"})
    assert result["success"] is True
    doc = stored(db, result["id"])
    assert doc["status"] == "suspect"
    assert doc["spamReasons"] == ["merchandise_vendor"]
    email.assert_not_called()
    slack.assert_called_once()
    message = slack.call_args.kwargs["message"]
    assert "Possible spam" in message
    assert "merchandise_vendor" in message


def test_honeypot_and_timing_are_passed_through(harness):
    db, slack, email = harness
    result = submit(**BASE, honeypot="bot-filled-this", form_elapsed_ms=300)
    doc = stored(db, result["id"])
    assert doc["status"] == "spam"
    assert "honeypot_filled" in doc["spamReasons"]
    slack.assert_not_called()
    email.assert_not_called()


def test_recaptcha_failure_still_rejected_and_not_stored(harness):
    db, slack, email = harness
    with patch.object(svc, "verify_recaptcha_detailed",
                      return_value={"success": False, "score": None}):
        result = submit(**BASE)
    assert result["success"] is False
    assert list(db.collection("contact_submissions").stream()) == []


def test_missing_recaptcha_score_is_stored_as_none(harness):
    db, slack, email = harness
    with patch.object(svc, "verify_recaptcha_detailed",
                      return_value={"success": True, "score": None}):
        result = submit(**BASE)
    doc = stored(db, result["id"])
    assert doc["status"] == "new"
    assert doc["recaptchaScore"] is None


class TestRecaptchaDetailed:
    def test_no_secret_fails_open_like_before(self, monkeypatch):
        monkeypatch.delenv("GOOGLE_CAPTCHA_SECRET_KEY", raising=False)
        assert svc.verify_recaptcha_detailed("t") == {"success": True, "score": None}
        assert svc.verify_recaptcha("t") is True

    def test_score_is_returned(self, monkeypatch):
        monkeypatch.setenv("GOOGLE_CAPTCHA_SECRET_KEY", "test-secret")
        with patch.object(svc.requests, "post") as post:
            post.return_value.json.return_value = {"success": True, "score": 0.7}
            assert svc.verify_recaptcha_detailed("t") == {"success": True, "score": 0.7}
            assert svc.verify_recaptcha("t") is True

    def test_network_error_fails_closed_like_before(self, monkeypatch):
        monkeypatch.setenv("GOOGLE_CAPTCHA_SECRET_KEY", "test-secret")
        with patch.object(svc.requests, "post", side_effect=RuntimeError("down")):
            assert svc.verify_recaptcha_detailed("t") == {"success": False, "score": None}


def test_confirmation_email_escapes_submitter_html(monkeypatch):
    monkeypatch.setenv("RESEND_WELCOME_EMAIL_KEY", "test-key")
    contact = {
        "id": "abc", "firstName": "<script>alert(1)</script>",
        "lastName": "Example", "email": "alex@example.com",
        "organization": "<b>Org</b>", "inquiryType": "judge",
        "message": "Hello <img src=x onerror=alert(1)>\nSecond line",
        "timestamp": "2026-12-21T00:00:00", "receiveUpdates": False,
    }
    with patch.object(svc.resend.Emails, "send") as send:
        assert svc.send_confirmation_email(contact) is True
    html_body = send.call_args.args[0]["html"]
    assert "<script>" not in html_body
    assert "<img" not in html_body
    assert "&lt;script&gt;" in html_body
    assert "Second line" in html_body
