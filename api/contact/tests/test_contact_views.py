"""POST /api/contact needs a signed-in sender (Dec 2026).

`common.auth` is replaced with the shared stubs, so nothing here needs a
real PropelAuth URL or key. The real service runs against MockFirestore with
reCAPTCHA, Slack and email patched, so "nothing stored, nothing sent" is
checked for real and not inferred from the status code.
"""
import importlib
import os
import sys
import types
from unittest.mock import patch

os.environ.setdefault("ENVIRONMENT", "test")

import pytest
from flask import Flask
from mockfirestore import MockFirestore

from api.contact import contact_service as svc
from test.common.auth_stubs import rejecting_auth_module

VIEWS = "api.contact.contact_views"
SIGNED_IN = {"Authorization": "Bearer test-token"}

# The shape propelauth_flask really puts on `auth_user`: `user_id` on the
# wrapper, but the email only on the wrapped token user.
TOKEN_USER = types.SimpleNamespace(
    user_id="propel-uuid-1",
    user=types.SimpleNamespace(user_id="propel-uuid-1",
                               email="alex.personal@example.com"),
)

BODY = {
    "firstName": "Alex",
    "lastName": "Example",
    "email": "alex@work.example.org",
    "organization": "Example Org",
    "inquiryType": "sponsor",
    "message": "We would like to sponsor the fall hackathon.",
    "receiveUpdates": False,
    "recaptchaToken": "test-token",
}


@pytest.fixture
def contact(monkeypatch):
    monkeypatch.delenv("FLASK_ENV", raising=False)
    monkeypatch.setitem(sys.modules, "common.auth",
                        rejecting_auth_module(user=TOKEN_USER))
    sys.modules.pop(VIEWS, None)
    views = importlib.import_module(VIEWS)
    # Unwrapped: the service's process-global RateLimiter sleeps.
    monkeypatch.setattr(views, "submit_contact_form",
                        svc.submit_contact_form.__wrapped__)
    app = Flask(__name__)
    app.register_blueprint(views.bp)
    db = MockFirestore()
    with patch.object(svc, "get_db", return_value=db), \
            patch.object(svc, "verify_recaptcha_detailed",
                         return_value={"success": True, "score": 0.9}) as recaptcha, \
            patch.object(svc, "send_slack") as slack, \
            patch.object(svc, "send_confirmation_email",
                         return_value=True) as email:
        yield types.SimpleNamespace(client=app.test_client(), db=db, slack=slack,
                                    email=email, recaptcha=recaptcha)
    sys.modules.pop(VIEWS, None)


def _stored(db):
    return [doc.to_dict() for doc in db.collection("contact_submissions").stream()]


def test_anonymous_post_is_401_with_nothing_stored_or_sent(contact):
    resp = contact.client.post("/api/contact", json=BODY)
    assert resp.status_code == 401
    assert _stored(contact.db) == []
    contact.recaptcha.assert_not_called()
    contact.slack.assert_not_called()
    contact.email.assert_not_called()


def test_signed_in_post_records_the_token_identity(contact):
    resp = contact.client.post("/api/contact", json=BODY, headers=SIGNED_IN)
    assert resp.status_code == 201
    [doc] = _stored(contact.db)
    assert doc["authUserId"] == "propel-uuid-1"
    assert doc["authEmail"] == "alex.personal@example.com"
    # Replies still go to the address they typed. A personal login with a
    # work reply address is normal, so it never counts toward spam.
    assert doc["email"] == "alex@work.example.org"
    assert doc["status"] == "new"
    assert doc["spamScore"] == 0
    # ...and the admin list hands both fields to /admin/contact.
    [listed] = svc.get_all_contact_submissions()["submissions"]
    assert listed["authUserId"] == "propel-uuid-1"
    assert listed["authEmail"] == "alex.personal@example.com"


def test_body_cannot_supply_the_identity(contact):
    forged = {**BODY, "authUserId": "someone-else",
              "authEmail": "someone.else@example.com",
              "user_id": "someone-else"}
    resp = contact.client.post("/api/contact", json=forged, headers=SIGNED_IN)
    assert resp.status_code == 201
    [doc] = _stored(contact.db)
    assert doc["authUserId"] == "propel-uuid-1"
    assert doc["authEmail"] == "alex.personal@example.com"
