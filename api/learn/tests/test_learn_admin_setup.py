"""Setting a class up from /admin/learn with NO Fly secret: classes and their
passcodes, the sign-in secret, the AI key and the model order all live in
learn_config/global. Environment variables are optional overrides."""
import json

import pytest
import requests
from cryptography.fernet import Fernet

from api.learn.tests.test_learn_service import IP, FakeResponse, _completion, _gateway

PASSCODE = "purple-otter-42"  # made up for the tests
ADMIN = "admin@example.test"


@pytest.fixture
def bare(env, monkeypatch):
    """The server as deployed with none of the LEARN_* variables set."""
    for name in ("LEARN_EVENTS", "LEARN_TOKEN_SECRET", "LEARN_GATEWAY_KEY", "LEARN_AI_MODELS"):
        monkeypatch.delenv(name, raising=False)
    env.svc.clear_cache()
    return env


@pytest.fixture
def keys(bare, monkeypatch):
    """The two secrets staging and prod already have for team AI keys."""
    monkeypatch.setenv("LITELLM_MASTER_KEY", "unit-test-master")
    monkeypatch.setenv("GATEWAY_KEY_ENCRYPTION_KEY", Fernet.generate_key().decode())
    return bare


def _config_doc(env):
    return env.db.data.get("learn_config", {}).get("global", {})


def _new_class(env, name="Coding in Color - Dec 11", passcode=PASSCODE, lesson="story"):
    return env.svc.save_class({"name": name, "lesson": lesson, "passcode": passcode}, ADMIN)


def _join(env, passcode=PASSCODE, name="Ada"):
    return env.svc.unlock({"first_name": name, "passcode": passcode}, IP)


# --- classes ---------------------------------------------------------------

def test_nothing_set_up_means_nobody_can_join(bare):
    with pytest.raises(bare.svc.LearnError) as e:
        _join(bare)
    assert (e.value.status, e.value.error) == (503, "not_configured")
    cfg = bare.svc.get_admin_config()
    assert cfg["events"] == [] and cfg["token_secret_configured"] is False
    assert cfg["gateway_configured"] is False and cfg["gateway"]["source"] is None


def test_a_class_added_in_admin_can_be_joined_with_no_env_at_all(bare):
    cfg = _new_class(bare)
    assert [(e["slug"], e["name"], e["lesson"], e["source"]) for e in cfg["events"]] == [
        ("coding-in-color-dec-11", "Coding in Color - Dec 11", "story", "admin")]
    assert cfg["token_secret_configured"] is True and cfg["token_secret_source"] == "admin"
    out = _join(bare, "  PURPLE-otter-42 ")  # typed from a whiteboard
    assert out["event"] == "coding-in-color-dec-11" and out["lesson"] == "story"
    assert bare.svc.read_token(out["token"])["first_name"] == "Ada"


def test_only_a_hash_of_the_passcode_is_kept_and_nothing_secret_is_returned(bare):
    cfg = _new_class(bare)
    stored = json.dumps(_config_doc(bare))
    assert PASSCODE not in stored and "pbkdf2:sha256" in stored
    sent = json.dumps(cfg)
    assert PASSCODE not in sent and "pbkdf2" not in sent and "hash" not in sent
    assert _config_doc(bare)["token_secret"] not in sent
    assert all(PASSCODE not in json.dumps(payload) for _action, payload in bare.audits)


def test_the_sign_in_secret_is_made_once_and_kept(bare):
    _new_class(bare)
    first = _config_doc(bare)["token_secret"]
    assert len(first) >= 40
    _new_class(bare, name="Second class", passcode="green-heron-77")
    assert _config_doc(bare)["token_secret"] == first


@pytest.mark.parametrize("body,code", [
    ({"name": "", "lesson": "story", "passcode": PASSCODE}, "invalid_class"),
    ({"name": "x" * 61, "lesson": "story", "passcode": PASSCODE}, "invalid_class"),
    ({"name": "!!!", "lesson": "story", "passcode": PASSCODE}, "invalid_class"),
    ({"name": "Class", "lesson": "nope", "passcode": PASSCODE}, "invalid_class"),
    ({"name": "Class", "lesson": "story", "passcode": "short"}, "invalid_passcode_choice"),
    ({"name": "Class", "lesson": "story", "passcode": "x" * 65}, "invalid_passcode_choice"),
    ({"name": "Class", "lesson": "story"}, "invalid_passcode_choice"),
    ({"name": "Class", "lesson": "story", "passcode": "   "}, "invalid_passcode_choice"),
])
def test_bad_class_details_are_refused_and_nothing_is_saved(bare, body, code):
    with pytest.raises(bare.svc.LearnError) as e:
        bare.svc.save_class(body, ADMIN)
    assert e.value.error == code and _config_doc(bare) == {}


def test_two_classes_cannot_share_a_name_or_a_passcode(bare):
    _new_class(bare)
    with pytest.raises(bare.svc.LearnError) as e:
        _new_class(bare, passcode="another-one-9")
    assert (e.value.status, e.value.error) == (409, "class_exists")
    with pytest.raises(bare.svc.LearnError) as e:
        _new_class(bare, name="Afternoon", passcode=" Purple-Otter-42 ")
    assert (e.value.status, e.value.error) == (409, "passcode_in_use")


def test_editing_without_a_passcode_keeps_it_and_with_one_replaces_it(bare):
    slug = _new_class(bare)["events"][0]["slug"]
    cfg = bare.svc.save_class({"slug": slug, "name": "Renamed", "lesson": "story"}, ADMIN)
    assert cfg["events"][0]["name"] == "Renamed" and cfg["events"][0]["slug"] == slug
    assert _join(bare)["event"] == slug
    bare.svc.save_class({"slug": slug, "name": "Renamed", "lesson": "story", "passcode": "new-passcode-1"}, ADMIN)
    with pytest.raises(bare.svc.LearnError) as e:
        _join(bare)
    assert e.value.error == "invalid_passcode"
    assert _join(bare, "new-passcode-1")["event"] == slug


def test_editing_a_class_that_is_gone_is_a_404(bare):
    with pytest.raises(bare.svc.LearnError) as e:
        bare.svc.save_class({"slug": "nope", "name": "X", "lesson": "story", "passcode": PASSCODE}, ADMIN)
    assert (e.value.status, e.value.error) == (404, "unknown_event")


def test_deleting_a_class_removes_its_list_and_signs_its_students_out(bare):
    slug = _new_class(bare)["events"][0]["slug"]
    _new_class(bare, name="Afternoon", passcode="green-heron-77")
    token = _join(bare)["token"]
    other = _join(bare, "green-heron-77", "Bo")["token"]
    cfg = bare.svc.delete_class({"slug": slug}, ADMIN)
    assert [e["slug"] for e in cfg["events"]] == ["afternoon"]
    assert slug not in _config_doc(bare)["classes"]
    assert [d["event"] for d in bare.db.data["learn_sessions"].values()] == ["afternoon"]
    with pytest.raises(bare.svc.LearnError) as e:
        bare.svc.read_token(token)
    assert (e.value.status, e.value.error) == (401, "invalid_token")
    assert bare.svc.read_token(other)["event"] == "afternoon"
    with pytest.raises(bare.svc.LearnError) as e:
        _join(bare)
    assert e.value.error == "invalid_passcode"


def test_a_class_from_the_server_setting_cannot_be_edited_or_deleted_here(env):
    for call in (lambda: env.svc.delete_class({"slug": "test-class"}, ADMIN),
                 lambda: env.svc.save_class({"slug": "test-class", "name": "X", "lesson": "story"}, ADMIN)):
        with pytest.raises(env.svc.LearnError) as e:
            call()
        assert e.value.status == 404


def test_a_class_added_on_another_worker_is_found_by_the_roster(bare):
    bare.svc.get_admin_config()  # this worker caches "no classes"
    doc = bare.db.collection("learn_config").document("global")
    doc.set({"classes": {"late": {"name": "Late", "lesson": "story", "hash": "x"}}}, merge=True)
    assert bare.svc.get_roster("late")["counts"]["joined"] == 0


def test_sign_everyone_out(bare):
    _new_class(bare)
    token = _join(bare)["token"]
    bare.svc.end_all_sessions(ADMIN)
    with pytest.raises(bare.svc.LearnError) as e:
        bare.svc.read_token(token)
    assert e.value.error == "invalid_token"
    assert bare.svc.read_token(_join(bare)["token"])["first_name"] == "Ada"


def test_settings_survive_a_firestore_blip(bare):
    _new_class(bare)
    token = _join(bare)["token"]
    bare.db.fail_reads = True
    bare.svc.clear_cache()
    assert bare.svc.read_token(token)["first_name"] == "Ada"


# --- the AI key ------------------------------------------------------------

def _mint(env, monkeypatch, reply=None, budget=None):
    calls = _gateway(env, monkeypatch, [reply or FakeResponse(200, {"key": "sk-unit-test-minted"})])
    body = {} if budget is None else {"budget": budget}
    return calls, env.svc.create_gateway_key(body, ADMIN)


def test_create_ai_key_stores_it_encrypted_and_stories_use_it(keys, monkeypatch):
    calls, cfg = _mint(keys, monkeypatch)
    sent = calls[0]
    assert sent["url"].endswith("/key/generate")
    assert sent["headers"] == {"Authorization": "Bearer unit-test-master"}
    assert sent["json"]["max_budget"] == 5.0 and sent["json"]["duration"] == "30d"
    assert sent["json"]["models"] == list(keys.svc.MODEL_CHOICES)
    stored = _config_doc(keys)["gateway"]
    assert "sk-unit-test-minted" not in json.dumps(_config_doc(keys)) and stored["key_enc"]
    assert cfg["gateway_configured"] is True and cfg["gateway"]["source"] == "admin"
    assert cfg["gateway"]["max_budget"] == 5.0 and cfg["gateway"]["alias"].startswith("learn-classroom-")
    assert "sk-unit-test-minted" not in json.dumps(cfg) and "key_enc" not in json.dumps(cfg)
    assert all("sk-unit-test-minted" not in json.dumps(p) for _a, p in keys.audits)

    _new_class(keys)
    token = _join(keys)["token"]
    story_calls = _gateway(keys, monkeypatch, [_completion("A story.")])
    assert keys.svc.generate_story(token, {"prompt": "hi"}, IP)["story"] == "A story."
    assert story_calls[0]["headers"] == {"Authorization": "Bearer sk-unit-test-minted"}


def test_a_new_ai_key_replaces_the_old_one_and_asks_the_gateway_to_delete_it(keys, monkeypatch):
    _mint(keys, monkeypatch)
    calls = _gateway(keys, monkeypatch, [FakeResponse(200, {"key": "sk-unit-test-second"}), FakeResponse(200, {})])
    keys.svc.create_gateway_key({"budget": 10}, ADMIN)
    assert calls[0]["json"]["max_budget"] == 10.0
    assert calls[1]["url"].endswith("/key/delete") and calls[1]["json"] == {"keys": ["sk-unit-test-minted"]}
    assert keys.svc._gateway_key() == "sk-unit-test-second"


@pytest.mark.parametrize("reply", [
    FakeResponse(500, {"error": "boom"}),
    FakeResponse(200, {"nokey": True}),
    FakeResponse(200, None),
    requests.ConnectionError("https://gateway.invalid/secret-path"),
])
def test_a_failed_key_request_changes_nothing(keys, monkeypatch, reply):
    with pytest.raises(keys.svc.LearnError) as e:
        _mint(keys, monkeypatch, reply)
    assert (e.value.status, e.value.error) == (502, "gateway_unreachable")
    assert "gateway.invalid" not in e.value.message and "gateway" not in _config_doc(keys)


@pytest.mark.parametrize("budget", [0, 0.5, 26, "5", True, None])
def test_the_spending_limit_must_be_1_to_25_dollars(keys, monkeypatch, budget):
    with pytest.raises(keys.svc.LearnError) as e:
        keys.svc.create_gateway_key({"budget": budget}, ADMIN)
    assert e.value.error == "invalid_budget"


@pytest.mark.parametrize("missing", ["LITELLM_MASTER_KEY", "GATEWAY_KEY_ENCRYPTION_KEY"])
def test_a_server_that_cannot_make_keys_says_so(keys, monkeypatch, missing):
    monkeypatch.delenv(missing)
    assert keys.svc.get_admin_config()["gateway"]["can_create"] is False
    with pytest.raises(keys.svc.LearnError) as e:
        keys.svc.create_gateway_key({}, ADMIN)
    assert (e.value.status, e.value.error) == (503, "gateway_admin_not_configured")


def test_server_settings_win_and_cannot_be_changed_from_admin(keys, monkeypatch):
    monkeypatch.setenv("LEARN_GATEWAY_KEY", "unit-test-env-key")
    monkeypatch.setenv("LEARN_AI_MODELS", "kimi-k2.7-code")
    monkeypatch.setenv("LEARN_TOKEN_SECRET", "unit-test-secret")
    cfg = keys.svc.get_admin_config()
    assert cfg["gateway"] == {"source": "server", "can_create": False}
    assert cfg["models_source"] == "server" and cfg["token_secret_source"] == "server"
    for call in (lambda: keys.svc.create_gateway_key({}, ADMIN),
                 lambda: keys.svc.set_models({"models": ["muse-spark"]}, ADMIN),
                 lambda: keys.svc.end_all_sessions(ADMIN)):
        with pytest.raises(keys.svc.LearnError) as e:
            call()
        assert (e.value.status, e.value.error) == (409, "server_setting")


def test_usage_reports_spend_and_is_quiet_when_unknown(keys, monkeypatch):
    assert keys.svc.get_gateway_usage() == {"available": False, "spend": None, "max_budget": None}
    _mint(keys, monkeypatch)
    seen = {}

    def get(url, params=None, headers=None, timeout=None):
        seen.update(url=url, params=params, headers=headers)
        return FakeResponse(200, {"info": {"spend": 0.42, "max_budget": 5.0}})

    monkeypatch.setattr(keys.svc.requests, "get", get)
    assert keys.svc.get_gateway_usage() == {"available": True, "spend": 0.42, "max_budget": 5.0}
    assert seen["url"].endswith("/key/info") and "sk-unit-test-minted" not in json.dumps(seen["params"])
    monkeypatch.setattr(keys.svc.requests, "get", lambda *a, **k: FakeResponse(405, None))
    assert keys.svc.get_gateway_usage()["available"] is False


# --- models and the test button --------------------------------------------

def test_models_can_be_reordered_from_admin(bare):
    assert bare.svc.get_admin_config()["models_source"] == "default"
    cfg = bare.svc.set_models({"models": ["kimi-k2.7-code", "gpt-oss-120b"]}, ADMIN)
    assert cfg["models"] == ["kimi-k2.7-code", "gpt-oss-120b"] and cfg["models_source"] == "admin"


@pytest.mark.parametrize("models", [None, [], ["nope"], ["muse-spark", "muse-spark"], "muse-spark", [1]])
def test_bad_model_lists_are_refused(bare, models):
    with pytest.raises(bare.svc.LearnError) as e:
        bare.svc.set_models({"models": models}, ADMIN)
    assert e.value.error == "invalid_models"


def test_test_the_ai_tries_every_model_and_reports_each(keys, monkeypatch):
    with pytest.raises(keys.svc.LearnError) as e:
        keys.svc.test_ai()
    assert (e.value.status, e.value.error) == (409, "no_gateway_key")
    _mint(keys, monkeypatch)
    calls = _gateway(keys, monkeypatch, [_completion("Sam and Rio."), requests.Timeout("slow")])
    results = keys.svc.test_ai()["results"]
    assert [(r["model"], r["ok"], r["problem"]) for r in results] == [
        ("gpt-oss-120b", True, None), ("kimi-k2.7-code", False, "timeout")]
    assert results[0]["sample"] == "Sam and Rio." and results[1]["sample"] == ""
    assert [c["json"]["model"] for c in calls] == ["gpt-oss-120b", "kimi-k2.7-code"]
