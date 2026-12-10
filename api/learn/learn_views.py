"""`/api/learn` routes. See learn_service.py and README.md here.

Student routes take NO OHack login: `unlock` checks the class passcode and
returns a class token; `progress` and `ai/generate` need that token as
`Authorization: Bearer <token>` (the only header the CORS config lets a browser
send). Admin routes need `volunteer.admin`. Every error is
`{"error": <code>, "message": <copy>}`.
"""
from flask import Blueprint, request

from common.auth import auth, auth_user, getOrgId
from common.log import get_logger
from api.learn import learn_service as svc

logger = get_logger("api.learn.learn_views")

bp_name = "api-learn"
bp_url_prefix = "/api/learn"
bp = Blueprint(bp_name, __name__, url_prefix=bp_url_prefix)

_OFF_MESSAGE = "This class activity is turned off right now."


@bp.before_request
def _kill_switch():
    """Everything except `status` and the admin routes answers 503 while off."""
    if request.method == "OPTIONS":
        return None
    path = request.path.rstrip("/")
    if path == f"{bp_url_prefix}/status" or path.startswith(f"{bp_url_prefix}/admin/"):
        return None
    if svc.is_disabled():
        return {"error": "disabled", "message": _OFF_MESSAGE}, 503
    return None


def _body():
    return request.get_json(silent=True)


def _client_ip():
    # Behind Fly's proxy remote_addr is the proxy; Fly sets the real client here.
    return request.headers.get("Fly-Client-IP") or request.remote_addr or "unknown"


def _class_token():
    header = request.headers.get("Authorization") or ""
    return header[7:].strip() if header[:7].lower() == "bearer " else ""


def _actor():
    if not auth_user:
        return None
    return getattr(auth_user, "email", None) or auth_user.user_id


def _run(fn, *args):
    try:
        resp = fn(*args), 200, {"Cache-Control": "no-store"}
        return resp
    except svc.LearnError as e:
        payload = {"error": e.error, "message": e.message}
        headers = {"Cache-Control": "no-store"}
        if e.retry_after:
            # In the body too: a cross-origin page cannot read Retry-After.
            payload["retry_after"] = e.retry_after
            headers["Retry-After"] = str(e.retry_after)
        return payload, e.status, headers
    except Exception as e:  # never leak a stack trace, key or URL to a student
        logger.error("learn route failed: %s", type(e).__name__)
        return {"error": "server_error", "message": "Something went wrong. Please try again."}, 500


# ---------------------------------------------------------------------------
# Students
# ---------------------------------------------------------------------------

@bp.route("/status", methods=["GET"])
def status():
    return _run(svc.get_status)


@bp.route("/unlock", methods=["POST"])
def unlock():
    return _run(svc.unlock, _body(), _client_ip())


@bp.route("/progress", methods=["POST"])
def progress():
    return _run(svc.save_progress, _class_token(), _body())


@bp.route("/ai/generate", methods=["POST"])
def generate():
    return _run(svc.generate_story, _class_token(), _body(), _client_ip())


# ---------------------------------------------------------------------------
# Teacher (volunteer.admin)
# ---------------------------------------------------------------------------

@bp.route("/admin/roster", methods=["GET"])
@auth.require_org_member_with_permission("volunteer.admin", req_to_org_id=getOrgId)
def admin_roster():
    return _run(svc.get_roster, request.args.get("event"))


@bp.route("/admin/roster/clear", methods=["POST"])
@auth.require_org_member_with_permission("volunteer.admin", req_to_org_id=getOrgId)
def admin_roster_clear():
    return _run(svc.clear_roster, _body(), _actor())


@bp.route("/admin/config", methods=["GET"])
@auth.require_org_member_with_permission("volunteer.admin", req_to_org_id=getOrgId)
def admin_config():
    return _run(svc.get_admin_config)


@bp.route("/admin/kill-switch", methods=["POST"])
@auth.require_org_member_with_permission("volunteer.admin", req_to_org_id=getOrgId)
def admin_kill_switch():
    return _run(svc.set_kill_switch, _body(), _actor())


@bp.route("/admin/classes", methods=["POST"])
@auth.require_org_member_with_permission("volunteer.admin", req_to_org_id=getOrgId)
def admin_class_save():
    return _run(svc.save_class, _body(), _actor())


@bp.route("/admin/classes/delete", methods=["POST"])
@auth.require_org_member_with_permission("volunteer.admin", req_to_org_id=getOrgId)
def admin_class_delete():
    return _run(svc.delete_class, _body(), _actor())


@bp.route("/admin/sessions/end", methods=["POST"])
@auth.require_org_member_with_permission("volunteer.admin", req_to_org_id=getOrgId)
def admin_sessions_end():
    return _run(svc.end_all_sessions, _actor())


@bp.route("/admin/models", methods=["POST"])
@auth.require_org_member_with_permission("volunteer.admin", req_to_org_id=getOrgId)
def admin_models():
    return _run(svc.set_models, _body(), _actor())


@bp.route("/admin/gateway-key", methods=["POST"])
@auth.require_org_member_with_permission("volunteer.admin", req_to_org_id=getOrgId)
def admin_gateway_key():
    return _run(svc.create_gateway_key, _body(), _actor())


@bp.route("/admin/gateway-key/usage", methods=["GET"])
@auth.require_org_member_with_permission("volunteer.admin", req_to_org_id=getOrgId)
def admin_gateway_usage():
    return _run(svc.get_gateway_usage)


@bp.route("/admin/ai-test", methods=["POST"])
@auth.require_org_member_with_permission("volunteer.admin", req_to_org_id=getOrgId)
def admin_ai_test():
    return _run(svc.test_ai)
