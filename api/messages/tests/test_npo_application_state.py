"""State field on the nonprofit application (/nonprofits/apply).

The form must capture the US state the applicant lives in, because half of
Opportunity Hack's effort goes to Arizona nonprofits. The backend stores
the state on the project_applications doc, rejects a missing or unknown
state, and shows it in the Slack notification. The view maps that rejection
to a 400 so the form can show the message instead of a silent success.
"""
import os

os.environ.setdefault("ENVIRONMENT", "test")

from unittest.mock import patch, MagicMock

import pytest
from mockfirestore import MockFirestore

from common.exceptions import InvalidInputError
from services.nonprofits_service import save_npo_application


def _valid_payload(**overrides):
    payload = {
        "token": "recaptcha-token",
        "name": "Ada Lovelace",
        "email": "ada@example.org",
        "organization": "Analytical Engines Inc",
        "idea": "Build a scheduling tool for our volunteers.",
        "isNonProfit": True,
        "state": "Arizona",
    }
    payload.update(overrides)
    return payload


@pytest.fixture
def db():
    return MockFirestore()


@pytest.fixture
def _patched(db):
    recaptcha = MagicMock()
    recaptcha.json.return_value = {"success": True}
    patches = [
        patch("services.nonprofits_service._get_db", return_value=db),
        patch("services.nonprofits_service.requests") ,
        patch("services.email_service.send_nonprofit_welcome_email"),
        patch("services.nonprofits_service.send_slack"),
        patch("services.nonprofits_service.send_slack_audit"),
    ]
    for p in patches:
        p.start()
    # requests.post is the only requests call the service makes.
    import services.nonprofits_service as svc

    svc.requests.post.return_value = recaptcha
    yield
    patch.stopall()


def _stored_docs(db):
    return [d.to_dict() for d in db.collection("project_applications").stream()]


def test_valid_arizona_state_is_stored(db, _patched):
    result = save_npo_application(_valid_payload(state="Arizona"))

    assert result.text == "Saved NPO Application"
    docs = _stored_docs(db)
    assert len(docs) == 1
    assert docs[0]["state"] == "Arizona"
    assert docs[0]["name"] == "Ada Lovelace"


def test_outside_the_united_states_is_accepted(db, _patched):
    save_npo_application(_valid_payload(state="Outside the United States"))

    docs = _stored_docs(db)
    assert len(docs) == 1
    assert docs[0]["state"] == "Outside the United States"


def test_state_with_surrounding_whitespace_is_trimmed(db, _patched):
    save_npo_application(_valid_payload(state="  Arizona  "))

    assert _stored_docs(db)[0]["state"] == "Arizona"


def test_missing_state_is_rejected(db, _patched):
    payload = _valid_payload()
    del payload["state"]

    with pytest.raises(InvalidInputError, match="State is required"):
        save_npo_application(payload)

    assert _stored_docs(db) == []


def test_empty_state_is_rejected(db, _patched):
    with pytest.raises(InvalidInputError, match="State is required"):
        save_npo_application(_valid_payload(state=""))

    assert _stored_docs(db) == []


def test_unknown_state_is_rejected(db, _patched):
    with pytest.raises(InvalidInputError, match="State is required"):
        save_npo_application(_valid_payload(state="Narnia"))

    assert _stored_docs(db) == []


def test_bad_state_is_rejected_before_recaptcha_is_spent(db, _patched):
    import services.nonprofits_service as svc

    with pytest.raises(InvalidInputError, match="State is required"):
        save_npo_application(_valid_payload(state="Narnia"))

    svc.requests.post.assert_not_called()


def test_slack_notification_includes_state(db, _patched):
    import services.nonprofits_service as svc

    save_npo_application(_valid_payload(state="Arizona"))

    slack_call = svc.send_slack.call_args
    assert slack_call is not None
    message = slack_call.kwargs.get("message") or slack_call.args[1]
    assert "State: `Arizona`" in message


# --- View: InvalidInputError from the service becomes a 400, not a 500. ---
# The messages blueprint is heavy to import, so reuse the stubbed-views
# fixtures from the vars-guard tests, which stub every service module the
# views import. The stubbed common.exceptions is the real one, so raising
# the real InvalidInputError exercises the view's except branch.

from api.messages.tests.test_hackathon_vars_guard import (  # noqa: E402
    views,
    client,
)


def test_submit_npo_application_invalid_state_returns_400(views, client):
    def _raise(payload):
        raise InvalidInputError(
            "State is required. Select the US state you live in, "
            "or Outside the United States."
        )

    views.save_npo_application = _raise

    res = client.post(
        "/api/messages/npo/submit-application",
        json=_valid_payload(state="Narnia"),
    )

    assert res.status_code == 400
    assert "State is required" in res.get_json()["message"]


def test_submit_npo_application_success_still_returns_200(views, client):
    from api.messages.tests.test_hackathon_vars_guard import FakeMessage

    views.save_npo_application = MagicMock(
        return_value=FakeMessage("Saved NPO Application")
    )

    res = client.post(
        "/api/messages/npo/submit-application",
        json=_valid_payload(state="Arizona"),
    )

    assert res.status_code == 200
    assert res.get_json()["message"] == "Saved NPO Application"
