"""Service rules for /api/learn: joining, tokens, progress bounds, the AI lane,
gateway failures, the roster and the kill switch. Firestore and the gateway are fakes."""
import json
from datetime import datetime, timedelta, timezone

import pytest
import requests

from api.learn.tests.conftest import EVENT, TEST_PASSCODE

IP = "203.0.113.7"


class FakeResponse:
    def __init__(self, status=200, payload=None):
        self.status_code, self._payload = status, payload

    def json(self):
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


def _completion(text):
    return FakeResponse(200, {"choices": [{"message": {"content": text}}]})


def _join(env, name="Ada", passcode=TEST_PASSCODE):
    return env.svc.unlock({"first_name": name, "passcode": passcode}, IP)


def _gateway(env, monkeypatch, replies):
    calls = []

    def post(url, headers=None, json=None, timeout=None):
        calls.append({"url": url, "headers": headers, "json": json, "timeout": timeout})
        reply = replies[min(len(calls) - 1, len(replies) - 1)]
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(env.svc.requests, "post", post)
    return calls


def _sessions(env):
    return env.db.data.get("learn_sessions", {})


# --- joining ---------------------------------------------------------------

def test_unlock_creates_a_session_and_a_token(env):
    out = _join(env, "  Ada  ")
    assert out["event"] == EVENT and out["lesson"] == "story" and out["first_name"] == "Ada"
    (doc,) = _sessions(env).values()
    assert doc["first_name"] == "Ada" and doc["level"] == 0 and doc["stories"] == 0
    assert isinstance(doc["expires_at"], datetime)
    session = env.svc.read_token(out["token"])
    assert session["event"] == EVENT and session["session_id"] in _sessions(env)


@pytest.mark.parametrize("typed", ["TEST-PASSCODE-123", "  test-passcode-123 ", "Test-Passcode-123"])
def test_passcode_ignores_case_and_outer_spaces(env, typed):
    assert _join(env, passcode=typed)["event"] == EVENT


@pytest.mark.parametrize("typed", ["", "nope", None, 123, "x" * 500])
def test_wrong_passcode_is_one_generic_401(env, typed):
    with pytest.raises(env.svc.LearnError) as e:
        _join(env, passcode=typed)
    assert (e.value.status, e.value.error) == (401, "invalid_passcode")
    assert not _sessions(env)


@pytest.mark.parametrize("name", ["", "   ", None, "x" * 31, "<script>", "12345", "a/b"])
def test_bad_first_names_are_refused(env, name):
    with pytest.raises(env.svc.LearnError) as e:
        _join(env, name=name)
    assert (e.value.status, e.value.error) == (400, "invalid_name")


@pytest.mark.parametrize("name", ["Ada", "Mary Jane", "O'Neil", "José", "Anne-Marie", "Greg2"])
def test_real_first_names_are_accepted(env, name):
    assert _join(env, name=name)["first_name"] == name


@pytest.mark.parametrize("missing", ["LEARN_EVENTS", "LEARN_TOKEN_SECRET"])
def test_unlock_fails_closed_when_not_configured(env, monkeypatch, missing):
    monkeypatch.delenv(missing)
    with pytest.raises(env.svc.LearnError) as e:
        _join(env)
    assert (e.value.status, e.value.error) == (503, "not_configured")


def test_broken_events_json_fails_closed(env, monkeypatch):
    monkeypatch.setenv("LEARN_EVENTS", "{not json")
    with pytest.raises(env.svc.LearnError) as e:
        _join(env)
    assert e.value.error == "not_configured"


def test_unlock_is_rate_limited_per_ip_not_per_class(env, monkeypatch):
    monkeypatch.setattr(env.svc, "UNLOCK_PER_IP", (3, 60))
    for _ in range(3):
        _join(env)
    with pytest.raises(env.svc.LearnError) as e:
        _join(env)
    assert (e.value.status, e.value.error) == (429, "rate_limited") and e.value.retry_after >= 1
    assert env.svc.unlock({"first_name": "Bo", "passcode": TEST_PASSCODE}, "198.51.100.2")


def test_unlock_still_works_when_the_roster_cannot_be_written(env):
    env.db.fail_writes = True
    assert _join(env)["token"]


# --- tokens ----------------------------------------------------------------

def test_tampered_and_garbage_tokens_are_refused(env):
    token = _join(env)["token"]
    for bad in [token[:-2] + "xx", "garbage", "", None]:
        with pytest.raises(env.svc.LearnError) as e:
            env.svc.read_token(bad)
        assert (e.value.status, e.value.error) == (401, "invalid_token")


def test_token_from_another_secret_is_refused(env, monkeypatch):
    token = _join(env)["token"]
    monkeypatch.setenv("LEARN_TOKEN_SECRET", "a-different-secret")
    with pytest.raises(env.svc.LearnError) as e:
        env.svc.read_token(token)
    assert e.value.error == "invalid_token"


def test_expired_token_says_so(env, monkeypatch):
    token = _join(env)["token"]
    monkeypatch.setattr(env.svc, "TOKEN_MAX_AGE_SECONDS", -1)
    with pytest.raises(env.svc.LearnError) as e:
        env.svc.read_token(token)
    assert (e.value.status, e.value.error) == (401, "token_expired")


# --- progress --------------------------------------------------------------

def test_progress_saves_only_allowed_bounded_fields(env):
    token = _join(env)["token"]
    env.svc.save_progress(token, {
        "level": 99, "state": "running", "runs": 3, "error_streak": 2, "help": True,
        "stuck_seconds": 10 ** 9,
        "last_error": {"type": "IndentationError", "line": 43, "text": "secret code"},
        "code": "print('private')", "prompt": "private", "stories": 500, "first_name": "Hacker",
        "event": "other-class",
    })
    (doc,) = _sessions(env).values()
    assert doc["level"] == 5 and doc["state"] == "running" and doc["runs"] == 3 and doc["help"] is True
    assert doc["last_error"] == {"type": "IndentationError", "line": 43}
    assert doc["stuck_seconds"] == 86400
    assert doc["stories"] == 0 and doc["first_name"] == "Ada" and doc["event"] == EVENT
    assert "code" not in doc and "prompt" not in doc


def test_progress_drops_bad_shapes(env):
    token = _join(env)["token"]
    env.svc.save_progress(token, {"level": "3", "state": "hacking", "runs": True, "help": "yes",
                                  "last_error": {"type": "Bad Type!", "line": 1}})
    (doc,) = _sessions(env).values()
    assert doc["level"] == 0 and doc["state"] == "editing" and doc["runs"] == 0 and doc["help"] is False
    assert doc["last_error"] is None


def test_progress_recreates_the_row_after_a_roster_clear(env):
    token = _join(env)["token"]
    env.svc.clear_roster({"event": EVENT}, "teacher")
    assert not _sessions(env)
    env.svc.save_progress(token, {"level": 2})
    (doc,) = _sessions(env).values()
    assert doc["first_name"] == "Ada" and doc["event"] == EVENT and doc["level"] == 2


def test_progress_is_rate_limited_per_student(env, monkeypatch):
    monkeypatch.setattr(env.svc, "PROGRESS_PER_STUDENT", (2, 60))
    one, two = _join(env)["token"], _join(env, "Bo")["token"]
    env.svc.save_progress(one, {})
    env.svc.save_progress(one, {})
    with pytest.raises(env.svc.LearnError) as e:
        env.svc.save_progress(one, {})
    assert e.value.error == "rate_limited"
    assert env.svc.save_progress(two, {}) == {"ok": True}


# --- the AI call -----------------------------------------------------------

def test_generate_returns_a_story_and_counts_it(env, monkeypatch):
    token = _join(env)["token"]
    calls = _gateway(env, monkeypatch, [_completion("  Once upon a time.  ")])
    assert env.svc.generate_story(token, {"prompt": "A story about Ada"}, IP) == {"story": "Once upon a time."}
    (call,) = calls
    assert call["url"] == "https://ai.ohack.dev/v1/chat/completions"
    assert call["headers"] == {"Authorization": "Bearer unit-test-gateway-key"}
    assert call["json"]["model"] == "gpt-oss-120b"
    assert call["json"]["messages"][0]["role"] == "system"
    assert call["json"]["messages"][1] == {"role": "user", "content": "A story about Ada"}
    (doc,) = _sessions(env).values()
    assert doc["stories"] == 1


def test_prompt_and_story_are_never_written(env, monkeypatch):
    token = _join(env)["token"]
    _gateway(env, monkeypatch, [_completion("THE-SECRET-STORY")])
    env.svc.generate_story(token, {"prompt": "THE-SECRET-PROMPT"}, IP)
    dumped = repr(env.db.data) + repr(env.db.writes)
    assert "THE-SECRET-STORY" not in dumped and "THE-SECRET-PROMPT" not in dumped


@pytest.mark.parametrize("body,code", [
    ({}, "invalid_prompt"), ({"prompt": "   "}, "invalid_prompt"), ({"prompt": 7}, "invalid_prompt"),
    (None, "invalid_prompt"), ({"prompt": "x" * 2001}, "prompt_too_long"),
])
def test_prompt_validation(env, monkeypatch, body, code):
    token = _join(env)["token"]
    calls = _gateway(env, monkeypatch, [_completion("x")])
    with pytest.raises(env.svc.LearnError) as e:
        env.svc.generate_story(token, body, IP)
    assert (e.value.status, e.value.error) == (400, code) and not calls


def test_generate_needs_a_valid_token(env, monkeypatch):
    calls = _gateway(env, monkeypatch, [_completion("x")])
    with pytest.raises(env.svc.LearnError) as e:
        env.svc.generate_story("nope", {"prompt": "hi"}, IP)
    assert e.value.error == "invalid_token" and not calls


def test_falls_back_to_the_next_model(env, monkeypatch):
    token = _join(env)["token"]
    calls = _gateway(env, monkeypatch, [FakeResponse(429, {}), _completion("From model two")])
    assert env.svc.generate_story(token, {"prompt": "hi"}, IP)["story"] == "From model two"
    assert [c["json"]["model"] for c in calls] == ["gpt-oss-120b", "kimi-k2.7-code"]


def test_models_come_from_the_environment(env, monkeypatch):
    monkeypatch.setenv("LEARN_AI_MODELS", " model-a , model-b ")
    token = _join(env)["token"]
    calls = _gateway(env, monkeypatch, [_completion("ok")])
    env.svc.generate_story(token, {"prompt": "hi"}, IP)
    assert calls[0]["json"]["model"] == "model-a"


@pytest.mark.parametrize("reply", [
    requests.Timeout("https://ai.ohack.dev/secret-path timed out"),
    requests.ConnectionError("boom"),
    FakeResponse(500, {"error": "provider says no"}),
    FakeResponse(200, None),
    FakeResponse(200, {"choices": []}),
    _completion("   "),
])
def test_gateway_failures_become_one_friendly_error(env, monkeypatch, reply):
    token = _join(env)["token"]
    _gateway(env, monkeypatch, [reply])
    with pytest.raises(env.svc.LearnError) as e:
        env.svc.generate_story(token, {"prompt": "hi"}, IP)
    assert (e.value.status, e.value.error) == (502, "story_unavailable")
    assert "ohack.dev" not in e.value.message and "provider" not in e.value.message
    assert _sessions(env)[env.svc.read_token(token)["session_id"]]["stories"] == 0


def test_missing_gateway_key_is_a_friendly_error(env, monkeypatch):
    monkeypatch.delenv("LEARN_GATEWAY_KEY")
    token = _join(env)["token"]
    calls = _gateway(env, monkeypatch, [_completion("x")])
    with pytest.raises(env.svc.LearnError) as e:
        env.svc.generate_story(token, {"prompt": "hi"}, IP)
    assert e.value.error == "story_unavailable" and not calls


def test_full_ai_lane_answers_busy_at_once(env, monkeypatch):
    token = _join(env)["token"]
    calls = _gateway(env, monkeypatch, [_completion("x")])
    held = [env.svc._ai_lane.acquire(blocking=False) for _ in range(env.svc.AI_CONCURRENCY)]
    try:
        assert all(held)
        with pytest.raises(env.svc.LearnError) as e:
            env.svc.generate_story(token, {"prompt": "hi"}, IP)
        assert (e.value.status, e.value.error, e.value.retry_after) == (429, "busy", 2)
        assert not calls
    finally:
        for _ in held:
            env.svc._ai_lane.release()
    assert env.svc.generate_story(token, {"prompt": "hi"}, IP)["story"] == "x"


def test_busy_answers_do_not_use_up_the_students_allowance(env, monkeypatch):
    monkeypatch.setattr(env.svc, "GENERATE_PER_STUDENT", (1, 60))
    token = _join(env)["token"]
    _gateway(env, monkeypatch, [_completion("x")])
    held = [env.svc._ai_lane.acquire(blocking=False) for _ in range(env.svc.AI_CONCURRENCY)]
    try:
        for _ in range(5):  # the browser retrying quietly
            with pytest.raises(env.svc.LearnError) as e:
                env.svc.generate_story(token, {"prompt": "hi"}, IP)
            assert e.value.error == "busy"
    finally:
        for _ in held:
            env.svc._ai_lane.release()
    assert env.svc.generate_story(token, {"prompt": "hi"}, IP)["story"] == "x"


def test_lane_is_released_when_a_student_is_rate_limited(env, monkeypatch):
    monkeypatch.setattr(env.svc, "GENERATE_PER_STUDENT", (1, 60))
    token, other = _join(env)["token"], _join(env, "Bo")["token"]
    _gateway(env, monkeypatch, [_completion("x")])
    env.svc.generate_story(token, {"prompt": "hi"}, IP)
    for _ in range(env.svc.AI_CONCURRENCY + 2):
        with pytest.raises(env.svc.LearnError) as e:
            env.svc.generate_story(token, {"prompt": "hi"}, IP)
        assert e.value.error == "rate_limited"
    assert env.svc.generate_story(other, {"prompt": "hi"}, IP)["story"] == "x"


def test_lane_is_released_after_a_gateway_failure(env, monkeypatch):
    token = _join(env)["token"]
    _gateway(env, monkeypatch, [requests.ConnectionError("x")])
    for _ in range(env.svc.AI_CONCURRENCY + 2):
        with pytest.raises(env.svc.LearnError) as e:
            env.svc.generate_story(token, {"prompt": "hi"}, IP)
        assert e.value.error == "story_unavailable"


def test_per_student_minute_and_total_limits(env, monkeypatch):
    monkeypatch.setattr(env.svc, "GENERATE_PER_STUDENT", (2, 60))
    one, two = _join(env)["token"], _join(env, "Bo")["token"]
    _gateway(env, monkeypatch, [_completion("x")])
    env.svc.generate_story(one, {"prompt": "hi"}, IP)
    env.svc.generate_story(one, {"prompt": "hi"}, IP)
    with pytest.raises(env.svc.LearnError) as e:
        env.svc.generate_story(one, {"prompt": "hi"}, IP)
    assert e.value.error == "rate_limited"
    # A classmate on the SAME IP address is not affected.
    assert env.svc.generate_story(two, {"prompt": "hi"}, IP)["story"] == "x"

    monkeypatch.setattr(env.svc, "GENERATE_TOTAL_PER_STUDENT", 1)
    with pytest.raises(env.svc.LearnError) as e:
        env.svc.generate_story(two, {"prompt": "hi"}, IP)
    assert e.value.error == "rate_limited"


def test_story_is_returned_even_if_the_counter_write_fails(env, monkeypatch):
    token = _join(env)["token"]
    _gateway(env, monkeypatch, [_completion("still here")])
    env.db.fail_writes = True
    assert env.svc.generate_story(token, {"prompt": "hi"}, IP)["story"] == "still here"


# --- teacher's view --------------------------------------------------------

def test_roster_counts_active_and_help(env, monkeypatch):
    start = datetime(2026, 12, 11, 18, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(env.svc, "_now", lambda: start)
    ada, bo = _join(env, "Ada")["token"], _join(env, "Bo")["token"]
    env.svc.save_progress(ada, {"level": 2, "help": True, "state": "error",
                                "last_error": {"type": "NameError", "line": 9}})
    monkeypatch.setattr(env.svc, "_now", lambda: start + timedelta(seconds=120))
    env.svc.save_progress(bo, {"level": 3})
    env.svc.clear_cache()
    roster = env.svc.get_roster(EVENT)
    assert roster["counts"] == {"joined": 2, "active": 1, "help": 0}
    by_name = {s["first_name"]: s for s in roster["students"]}
    assert by_name["Bo"]["active"] is True and by_name["Bo"]["level"] == 3
    assert by_name["Ada"]["active"] is False and by_name["Ada"]["help"] is True
    assert by_name["Ada"]["last_error"] == {"type": "NameError", "line": 9}
    assert roster["levels"] == 5 and roster["lesson"] == "story"
    assert set(by_name["Ada"]) == {"id", "first_name", "level", "state", "last_error", "error_streak",
                                   "runs", "stories", "help", "stuck_seconds", "joined_at", "last_seen",
                                   "active"}


def test_roster_drops_and_deletes_sessions_older_than_a_day(env, monkeypatch):
    start = datetime(2026, 12, 11, 18, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(env.svc, "_now", lambda: start)
    _join(env, "Old")
    monkeypatch.setattr(env.svc, "_now", lambda: start + timedelta(hours=25))
    _join(env, "New")
    env.svc.clear_cache()
    roster = env.svc.get_roster(EVENT)
    assert [s["first_name"] for s in roster["students"]] == ["New"]
    assert len(_sessions(env)) == 1


def test_joining_sweeps_expired_sessions(env, monkeypatch):
    start = datetime(2026, 12, 11, 18, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(env.svc, "_now", lambda: start)
    _join(env, "Old")
    monkeypatch.setattr(env.svc, "_now", lambda: start + timedelta(hours=25))
    monkeypatch.setattr(env.svc, "_last_cleanup", 0.0)
    _join(env, "New")
    assert [d["first_name"] for d in _sessions(env).values()] == ["New"]


def test_roster_is_cached_briefly(env):
    _join(env, "Ada")
    env.svc.clear_cache()
    first = env.svc.get_roster(EVENT)
    env.db.fail_reads = True
    assert env.svc.get_roster(EVENT) is first


def test_roster_and_clear_need_a_known_class(env):
    for call in (lambda: env.svc.get_roster("nope"), lambda: env.svc.get_roster(None),
                 lambda: env.svc.clear_roster({"event": "nope"}, "t"), lambda: env.svc.clear_roster(None, "t")):
        with pytest.raises(env.svc.LearnError) as e:
            call()
        assert (e.value.status, e.value.error) == (400, "unknown_event")


def test_clear_roster_removes_only_that_class(env):
    _join(env, "Ada")
    env.db.data["learn_sessions"]["other"] = {"event": "another-class", "first_name": "Zed"}
    assert env.svc.clear_roster({"event": EVENT}, "teacher@example.com") == {"event": EVENT, "removed": 1}
    assert list(_sessions(env)) == ["other"]
    assert env.audits[-1][0] == "learn_roster_clear"


# --- kill switch -----------------------------------------------------------

def test_kill_switch_round_trip(env):
    assert env.svc.get_status() == {"disabled": False}
    cfg = env.svc.set_kill_switch({"disabled": True}, "teacher@example.com")
    assert cfg["disabled"] is True and cfg["effective"] == "off"
    assert env.svc.is_disabled() is True
    assert env.audits[-1] == ("learn_kill_switch", {"disabled": True, "by": "teacher@example.com"})
    assert env.svc.set_kill_switch({"disabled": False}, "t")["effective"] == "on"
    assert env.svc.is_disabled() is False


@pytest.mark.parametrize("body", [None, {}, {"disabled": "true"}, {"disabled": 1}])
def test_kill_switch_needs_a_real_boolean(env, body):
    with pytest.raises(env.svc.LearnError) as e:
        env.svc.set_kill_switch(body, "t")
    assert e.value.error == "invalid_request"


@pytest.mark.parametrize("value", ["1", "true", "YES", "on"])
def test_env_floor_beats_the_admin_switch(env, monkeypatch, value):
    env.svc.set_kill_switch({"disabled": False}, "t")
    monkeypatch.setenv("LEARN_DISABLED", value)
    assert env.svc.is_disabled() is True
    cfg = env.svc.get_admin_config()
    assert cfg["env_disabled"] is True and cfg["disabled"] is False and cfg["effective"] == "off"


def test_switch_keeps_last_known_value_when_firestore_is_down(env):
    env.svc.set_kill_switch({"disabled": True}, "t")
    env.db.fail_reads = True
    env.svc.clear_cache()
    assert env.svc.is_disabled() is True


def test_switch_defaults_to_on_when_never_set_and_firestore_is_down(env):
    env.db.fail_reads = True
    assert env.svc.is_disabled() is False


def test_admin_config_reports_names_never_secrets(env):
    cfg = env.svc.get_admin_config()
    assert cfg["events"] == [{"slug": EVENT, "name": EVENT, "lesson": "story",
                              "source": "server", "updated_at": None}]
    assert cfg["gateway_configured"] is True and cfg["token_secret_configured"] is True
    assert cfg["models"] == ["gpt-oss-120b", "kimi-k2.7-code"]
    dumped = json.dumps(cfg)
    assert "unit-test" not in dumped and "pbkdf2" not in dumped and "hash" not in dumped


def test_switch_is_read_by_one_thread_at_a_time(env, monkeypatch):
    """A class joining a cold worker must not start many first Firestore calls at once."""
    import threading
    import time

    active, peak = [0], [0]
    real_get = env.db.collection("learn_config").document("global").__class__.get

    def slow_get(self, timeout=None):
        active[0] += 1
        peak[0] = max(peak[0], active[0])
        time.sleep(0.05)
        active[0] -= 1
        return real_get(self, timeout=timeout)

    monkeypatch.setattr(env.db.collection("x").document("y").__class__, "get", slow_get)
    env.svc.clear_cache()
    threads = [threading.Thread(target=env.svc.is_disabled) for _ in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert peak[0] == 1 and env.db.reads == 1
