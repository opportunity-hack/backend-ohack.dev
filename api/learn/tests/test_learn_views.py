"""Routes for /api/learn against the REAL service with a fake Firestore: the
kill switch end to end, the class-token header, admin gates and error shapes."""
import importlib
import inspect
import sys

import pytest
from flask import Flask

from api.learn.tests.conftest import EVENT, TEST_PASSCODE
from api.learn.tests.test_learn_service import _completion, _gateway
from test.common.auth_stubs import passthrough_auth_module, rejecting_auth_module

VIEWS = "api.learn.learn_views"
ADMIN = {"Authorization": "Bearer admin", "X-Org-Id": "org-1"}
ADMIN_ROUTES = [
    ("get", f"/api/learn/admin/roster?event={EVENT}"),
    ("post", "/api/learn/admin/roster/clear"),
    ("get", "/api/learn/admin/config"),
    ("post", "/api/learn/admin/kill-switch"),
    ("post", "/api/learn/admin/classes"),
    ("post", "/api/learn/admin/classes/delete"),
    ("post", "/api/learn/admin/sessions/end"),
    ("post", "/api/learn/admin/models"),
    ("post", "/api/learn/admin/gateway-key"),
    ("get", "/api/learn/admin/gateway-key/usage"),
    ("post", "/api/learn/admin/ai-test"),
]


@pytest.fixture
def load(monkeypatch, env):
    def _load(auth_module=None):
        monkeypatch.setitem(sys.modules, "common.auth", auth_module or passthrough_auth_module())
        sys.modules.pop(VIEWS, None)
        views = importlib.import_module(VIEWS)
        app = Flask(__name__)
        app.register_blueprint(views.bp)
        return app.test_client()

    yield _load
    sys.modules.pop(VIEWS, None)


def _join(client, name="Ada", passcode=TEST_PASSCODE):
    return client.post("/api/learn/unlock", json={"first_name": name, "passcode": passcode})


def _student(token):
    return {"Authorization": f"Bearer {token}"}


def test_view_signatures_match_url_params(load):
    client = load()
    app = client.application
    for rule in app.url_map.iter_rules():
        if rule.endpoint == "static":
            continue
        params = set(inspect.signature(inspect.unwrap(app.view_functions[rule.endpoint])).parameters)
        assert params == set(rule.arguments), rule


def test_join_then_progress_then_story(load, env, monkeypatch):
    client = load()
    _gateway(env, monkeypatch, [_completion("A funny story.")])
    joined = _join(client)
    assert joined.status_code == 200 and joined.headers["Cache-Control"] == "no-store"
    token = joined.get_json()["token"]
    assert client.post("/api/learn/progress", json={"level": 1}, headers=_student(token)).status_code == 200
    story = client.post("/api/learn/ai/generate", json={"prompt": "hi"}, headers=_student(token))
    assert story.status_code == 200 and story.get_json() == {"story": "A funny story."}
    roster = client.get(f"/api/learn/admin/roster?event={EVENT}", headers=ADMIN).get_json()
    assert roster["counts"]["joined"] == 1 and roster["students"][0]["stories"] == 1


def test_wrong_passcode_is_401_with_friendly_copy(load):
    resp = _join(load(), passcode="wrong")
    assert resp.status_code == 401
    assert resp.get_json() == {"error": "invalid_passcode",
                               "message": "That passcode didn't work. Check the board and try again."}


@pytest.mark.parametrize("path", ["/api/learn/progress", "/api/learn/ai/generate"])
@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer nope"}, {"Authorization": "nope"}])
def test_student_routes_need_the_class_token(load, path, headers):
    resp = load().post(path, json={"prompt": "hi"}, headers=headers)
    assert resp.status_code == 401 and resp.get_json()["error"] == "invalid_token"


def test_the_token_in_the_body_is_not_accepted(load):
    client = load()
    token = _join(client).get_json()["token"]
    resp = client.post("/api/learn/ai/generate", json={"prompt": "hi", "token": token})
    assert resp.status_code == 401


def test_busy_carries_retry_after_in_body_and_header(load, env):
    client = load()
    token = _join(client).get_json()["token"]
    held = [env.svc._ai_lane.acquire(blocking=False) for _ in range(env.svc.AI_CONCURRENCY)]
    try:
        resp = client.post("/api/learn/ai/generate", json={"prompt": "hi"}, headers=_student(token))
    finally:
        for _ in held:
            env.svc._ai_lane.release()
    assert resp.status_code == 429 and resp.headers["Retry-After"] == "2"
    assert resp.get_json()["error"] == "busy" and resp.get_json()["retry_after"] == 2


def test_kill_switch_turns_everything_off_and_back_on(load, env, monkeypatch):
    client = load()
    _gateway(env, monkeypatch, [_completion("ok")])
    token = _join(client).get_json()["token"]

    off = client.post("/api/learn/admin/kill-switch", json={"disabled": True}, headers=ADMIN)
    assert off.status_code == 200 and off.get_json()["effective"] == "off"
    assert client.get("/api/learn/status").get_json() == {"disabled": True}
    for resp in (
        _join(client),
        client.post("/api/learn/progress", json={"level": 1}, headers=_student(token)),
        client.post("/api/learn/ai/generate", json={"prompt": "hi"}, headers=_student(token)),
    ):
        assert resp.status_code == 503 and resp.get_json()["error"] == "disabled"
    # The teacher's own tools keep working while it is off.
    assert client.get("/api/learn/admin/config", headers=ADMIN).status_code == 200
    assert client.get(f"/api/learn/admin/roster?event={EVENT}", headers=ADMIN).status_code == 200

    client.post("/api/learn/admin/kill-switch", json={"disabled": False}, headers=ADMIN)
    assert client.get("/api/learn/status").get_json() == {"disabled": False}
    assert client.post("/api/learn/ai/generate", json={"prompt": "hi"}, headers=_student(token)).status_code == 200


def test_env_floor_turns_it_off_whatever_the_admin_switch_says(load, monkeypatch):
    client = load()
    monkeypatch.setenv("LEARN_DISABLED", "1")
    assert client.get("/api/learn/status").get_json() == {"disabled": True}
    assert _join(client).status_code == 503
    cfg = client.get("/api/learn/admin/config", headers=ADMIN).get_json()
    assert cfg["env_disabled"] is True and cfg["effective"] == "off"


def test_preflight_is_never_blocked_by_the_switch(load, monkeypatch):
    client = load()
    monkeypatch.setenv("LEARN_DISABLED", "1")
    assert client.options("/api/learn/ai/generate").status_code == 200


@pytest.mark.parametrize("method,path", ADMIN_ROUTES)
def test_admin_routes_need_the_org_header(load, method, path):
    client = load(rejecting_auth_module())
    assert getattr(client, method)(path, headers={"Authorization": "Bearer x"}).status_code == 403


@pytest.mark.parametrize("method,path", ADMIN_ROUTES)
def test_a_class_token_is_not_an_admin_login(load, method, path):
    client = load(rejecting_auth_module())
    token = _join(client).get_json()["token"]
    assert getattr(client, method)(path, headers=_student(token)).status_code == 403


def test_public_routes_stay_open_under_the_rejecting_auth(load):
    client = load(rejecting_auth_module())
    assert client.get("/api/learn/status").status_code == 200
    assert _join(client).status_code == 200


def test_unexpected_errors_never_leak_details(load, env, monkeypatch):
    client = load()

    def boom(*_a):
        raise RuntimeError("https://ai.ohack.dev/secret?key=sk-123")

    monkeypatch.setattr(env.svc, "get_status", boom)
    resp = client.get("/api/learn/status")
    assert resp.status_code == 500 and "sk-123" not in resp.get_data(as_text=True)
    assert resp.get_json()["error"] == "server_error"


def test_admin_adds_a_class_and_a_student_joins_it_with_no_env_config(load, env, monkeypatch):
    for name in ("LEARN_EVENTS", "LEARN_TOKEN_SECRET"):
        monkeypatch.delenv(name)
    env.svc.clear_cache()
    client = load()
    assert _join(client, passcode="blue-otter-99").status_code == 503
    saved = client.post("/api/learn/admin/classes", headers=ADMIN,
                        json={"name": "Morning", "lesson": "story", "passcode": "Blue-Otter-99"})
    assert saved.status_code == 200 and saved.headers["Cache-Control"] == "no-store"
    assert [e["slug"] for e in saved.get_json()["events"]] == ["morning"]
    assert "Blue-Otter-99" not in saved.get_data(as_text=True)
    joined = _join(client, passcode="blue-otter-99")
    assert joined.status_code == 200 and joined.get_json()["event"] == "morning"
    assert client.get("/api/learn/admin/roster?event=morning", headers=ADMIN).get_json()["counts"]["joined"] == 1
    gone = client.post("/api/learn/admin/classes/delete", headers=ADMIN, json={"slug": "morning"})
    assert gone.status_code == 200 and gone.get_json()["events"] == []
    token = joined.get_json()["token"]
    assert client.post("/api/learn/progress", headers=_student(token), json={"level": 1}).status_code == 401


def test_admin_setup_still_works_while_the_classroom_is_off(load, env):
    client = load()
    client.post("/api/learn/admin/kill-switch", headers=ADMIN, json={"disabled": True})
    saved = client.post("/api/learn/admin/classes", headers=ADMIN,
                        json={"name": "Later", "lesson": "story", "passcode": "quiet-heron-12"})
    assert saved.status_code == 200 and saved.get_json()["disabled"] is True
