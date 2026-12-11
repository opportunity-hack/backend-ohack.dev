import json
import os

os.environ.setdefault("ENVIRONMENT", "test")

import pytest
from werkzeug.security import generate_password_hash

from api.learn.tests.fakes import FakeDb

TEST_PASSCODE = "test-passcode-123"  # a made-up value; real passcodes are typed on /admin/learn and only their hash is kept
EVENT = "test-class"


@pytest.fixture
def env(monkeypatch):
    import api.learn.learn_service as svc

    db = FakeDb()
    audits = []
    events = {EVENT: {"hash": generate_password_hash(TEST_PASSCODE, method="pbkdf2:sha256:1000"),
                      "lesson": "story"}}
    monkeypatch.setenv("LEARN_EVENTS", json.dumps(events))
    monkeypatch.setenv("LEARN_TOKEN_SECRET", "unit-test-secret")
    monkeypatch.setenv("LEARN_GATEWAY_KEY", "unit-test-gateway-key")
    monkeypatch.delenv("LEARN_DISABLED", raising=False)
    monkeypatch.delenv("LEARN_AI_MODELS", raising=False)
    monkeypatch.setattr(svc, "_get_db", lambda: db)
    monkeypatch.setattr(svc, "_audit", lambda action, message, payload: audits.append((action, payload)))
    monkeypatch.setattr(svc, "_last_known_config", {})
    monkeypatch.setattr(svc, "_gateway_plain", {})
    monkeypatch.setattr(svc, "PASSCODE_HASH_METHOD", "pbkdf2:sha256:1000")
    monkeypatch.delenv("LITELLM_MASTER_KEY", raising=False)
    monkeypatch.delenv("GATEWAY_KEY_ENCRYPTION_KEY", raising=False)
    monkeypatch.setattr(svc, "_last_cleanup", 0.0)
    monkeypatch.setattr(svc, "_story_totals", {})
    svc._limiter.reset()
    svc.clear_cache()
    yield type("Env", (), {"svc": svc, "db": db, "audits": audits})
    svc._limiter.reset()
    svc.clear_cache()
