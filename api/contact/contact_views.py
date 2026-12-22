from flask import Blueprint, jsonify, request
from common.log import get_logger
from common.exceptions import InvalidInputError
from common.auth import auth, auth_user
from api.contact.contact_service import (
    submit_contact_form,
    get_all_contact_submissions,
    admin_update_contact_submission,
)

logger = get_logger(__name__)
bp = Blueprint('contact', __name__, url_prefix='/api')

# Inquiry types the contact page offers, plus volunteer letters and
# legacy values already in Firestore. Anything else is stored as
# "other" rather than rejected, so a frontend change can never lose a
# real submission; add new types here when the form grows one.
KNOWN_INQUIRY_TYPES = frozenset({
    'general', 'claim_reward', 'hackathon', 'mentor', 'judge', 'sponsor',
    'recruit', 'nonprofit', 'technical', 'other', 'volunteer_letter',
    'prize', 'volunteer', 'media',
})

# Generous caps: a long judge bio and a machine-built volunteer letter
# (fields plus an encoded share URL) fit easily. These only stop abuse
# payloads, they are not form validation.
MAX_FIELD_LENGTHS = {
    'firstName': 200, 'lastName': 200, 'email': 254,
    'organization': 300, 'message': 20000,
}


def _signed_in_identity():
    """(PropelAuth user id, verified email) of the sender, from the token.

    The email lives on the wrapped token user (`auth_user.user.email`):
    propelauth_flask copies `user_id` onto `auth_user` but not `email`, so
    `getattr(auth_user, "email", None)` is always None in production.
    """
    token_user = getattr(auth_user, "user", None) or auth_user
    return auth_user.user_id, getattr(token_user, "email", None)


@bp.route("/contact", methods=["POST"])
@auth.require_user
def handle_contact_form():
    """
    API endpoint to handle contact form submissions. Requires a signed-in
    user (401 otherwise). The sender's PropelAuth id and email are stored
    from the verified token; the `email` in the body is only where they
    want the reply, and may differ from their login.
    
    Expected JSON payload:
    {
        "firstName": "John",
        "lastName": "Doe",
        "email": "john@example.com",
        "organization": "ABC Corp",
        "inquiryType": "hackathon",
        "message": "I'm interested in participating...",
        "receiveUpdates": true,
        "recaptchaToken": "token-value-here"
    }
    
    Returns:
        JSON response with submission result
    """
    try:
        # Behind Fly's proxy remote_addr is the proxy; Fly sets the real
        # client in Fly-Client-IP (same pattern as api/learn). Raw
        # X-Forwarded-For is client-controlled, so it is not trusted.
        ip_address = request.headers.get("Fly-Client-IP") or request.remote_addr

        data = request.get_json(silent=True)
        if not isinstance(data, dict) or not data:
            logger.warning("Empty or non-object request body")
            return jsonify({"success": False, "error": "Empty request body"}), 400

        # Text fields must be strings within generous caps. Email is
        # deliberately not strictly validated: the form checks it, and a
        # strict server regex risks rejecting a real sponsor address.
        fields = {}
        for name, cap in MAX_FIELD_LENGTHS.items():
            value = data.get(name, '')
            if value is None:
                value = ''
            if not isinstance(value, str):
                return jsonify({"success": False,
                                "error": f"{name} must be text"}), 400
            if len(value) > cap:
                return jsonify({"success": False,
                                "error": f"{name} is too long"}), 400
            fields[name] = value

        first_name = fields['firstName']
        last_name = fields['lastName']
        email = fields['email']
        organization = fields['organization']
        message = fields['message']
        receive_updates = data.get('receiveUpdates') is True
        recaptcha_token = data.get('recaptchaToken')

        inquiry_type = data.get('inquiryType', '')
        inquiry_type = inquiry_type.strip().lower() if isinstance(inquiry_type, str) else ''
        if inquiry_type not in KNOWN_INQUIRY_TYPES:
            inquiry_type = 'other'

        # Optional spam signals from newer clients. Missing or malformed
        # values are simply no signal, never an error: volunteer letters
        # and older clients send neither field.
        honeypot = data.get('ohx_ref_2')
        if not isinstance(honeypot, str):
            honeypot = None
        form_elapsed_ms = data.get('formElapsedMs')
        if not isinstance(form_elapsed_ms, (int, float)) or isinstance(form_elapsed_ms, bool):
            form_elapsed_ms = None

        if not first_name or not last_name or not email or not message:
            logger.warning("Missing required fields in contact form")
            return jsonify({
                "success": False,
                "error": "Missing required fields (firstName, lastName, email, message)"
            }), 400

        if not recaptcha_token or not isinstance(recaptcha_token, str):
            logger.warning("Missing reCAPTCHA token")
            return jsonify({
                "success": False,
                "error": "Missing reCAPTCHA token"
            }), 400

        auth_user_id, auth_email = _signed_in_identity()

        result = submit_contact_form(
            ip_address=ip_address,
            first_name=first_name,
            last_name=last_name,
            email=email,
            organization=organization,
            inquiry_type=inquiry_type,
            message=message,
            receive_updates=receive_updates,
            recaptcha_token=recaptcha_token,
            honeypot=honeypot,
            form_elapsed_ms=form_elapsed_ms,
            auth_user_id=auth_user_id,
            auth_email=auth_email
        )

        if result.get('success', False):
            return jsonify(result), 201
        
        return jsonify(result), 400
            
    except InvalidInputError as e:
        logger.warning("Invalid input: %s", str(e))
        return jsonify({"success": False, "error": str(e)}), 400
    except Exception as e:
        logger.exception("Error processing contact form: %s", str(e))
        return jsonify({
            "success": False,
            "error": "An error occurred while processing your request"
        }), 500


def getOrgId(req):
    return req.headers.get("X-Org-Id")


@bp.route("/contact/submissions", methods=["GET"])
@auth.require_org_member_with_permission("volunteer.admin", req_to_org_id=getOrgId)
def admin_list_contact_submissions():
    """Admin endpoint to list all contact form submissions."""
    try:
        result = get_all_contact_submissions()
        if result.get('success'):
            return jsonify(result), 200
        return jsonify(result), 500
    except Exception as e:
        logger.exception("Error listing contact submissions: %s", str(e))
        return jsonify({"success": False, "error": str(e)}), 500


@bp.route("/contact/submissions/<submission_id>", methods=["PATCH"])
@auth.require_org_member_with_permission("volunteer.admin", req_to_org_id=getOrgId)
def admin_update_contact_submission_route(submission_id):
    """Admin endpoint to update a contact submission's status and notes."""
    try:
        data = request.get_json()
        if not data:
            return jsonify({"success": False, "error": "Empty request body"}), 400

        result = admin_update_contact_submission(submission_id, data)
        if result.get('success'):
            return jsonify(result), 200
        return jsonify(result), 500
    except Exception as e:
        logger.exception("Error updating contact submission: %s", str(e))
        return jsonify({"success": False, "error": str(e)}), 500