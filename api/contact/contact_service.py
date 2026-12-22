from typing import Dict, Any, Optional
import html
import uuid
from datetime import datetime
import os
import pytz
import requests
import resend
from ratelimiter import RateLimiter
from db.db import get_db
from common.log import get_logger
from common.utils.slack import send_slack
from api.contact.spam_scoring import score_submission

logger = get_logger(__name__)

# Rate limiter for contact form submissions (5 submissions per minute per IP)
@RateLimiter(max_calls=5, period=60)
def submit_contact_form(
    ip_address: str,
    first_name: str,
    last_name: str,
    email: str,
    organization: str,
    inquiry_type: str,
    message: str,
    receive_updates: bool,
    recaptcha_token: str,
    honeypot: Optional[str] = None,
    form_elapsed_ms: Optional[float] = None,
    auth_user_id: Optional[str] = None,
    auth_email: Optional[str] = None
) -> Dict[str, Any]:
    """
    Process a contact form submission
    
    Args:
        ip_address: IP address of the submitter for rate limiting
        first_name: First name of the submitter
        last_name: Last name of the submitter
        email: Email address of the submitter
        organization: Organization name
        inquiry_type: Type of inquiry (e.g., 'hackathon', 'sponsor', etc.)
        message: The message content
        receive_updates: Whether the submitter wants to receive updates
        recaptcha_token: Google reCAPTCHA token
        honeypot: Value of the hidden honeypot field, if the client sent one
        form_elapsed_ms: Milliseconds from form render to submit, if sent
        auth_user_id: PropelAuth id of the signed-in sender, from the token
        auth_email: Email of that login. Stored for the admin only: replies
            go to `email`, and the two differing is not a spam signal
            (people sign in with a personal account and ask for replies
            at work)

    Spam handling: every submission is stored. Clear spam is quarantined
    (status "spam", no Slack, no email) and the caller still gets the
    same success response, so senders learn nothing. Suspect mail goes
    to Slack flagged with the reasons, with no confirmation email.
    Everything else behaves exactly as before.
        
    Returns:
        Dict containing status of submission
    """
    # Verify reCAPTCHA if os.environ.get('FLASK_ENV') != 'development'.
    # The v3 score is kept as one weak spam signal; success/failure
    # behavior (including fail-open when no secret is configured) is
    # unchanged.
    recaptcha = verify_recaptcha_detailed(recaptcha_token)
    if not recaptcha['success'] and os.environ.get('FLASK_ENV') != 'development':
        logger.warning("reCAPTCHA verification failed for email: %s", email)
        return {"success": False, "error": "reCAPTCHA verification failed"}

    spam = score_submission(
        message,
        inquiry_type=inquiry_type,
        honeypot=honeypot,
        form_elapsed_ms=form_elapsed_ms,
        recaptcha_score=recaptcha['score'],
    )
    status = {'spam': 'spam', 'suspect': 'suspect'}.get(spam['verdict'], 'new')
    
    # Create contact submission record
    contact_id = str(uuid.uuid4())
    timestamp = _get_current_timestamp()
    
    contact_data = {
        'id': contact_id,
        'firstName': first_name,
        'lastName': last_name,
        'email': email,
        'organization': organization,
        'inquiryType': inquiry_type,
        'message': message,
        'receiveUpdates': receive_updates,
        'timestamp': timestamp,
        'ip_address': ip_address,
        'status': status,
        'spamScore': spam['score'],
        'spamReasons': spam['reasons'],
        'recaptchaScore': recaptcha['score'],
        'authUserId': auth_user_id,
        'authEmail': auth_email
    }
    
    # Save to database
    db = get_db()
    db.collection('contact_submissions').document(contact_id).set(contact_data)
    logger.info("Saved contact form from %s with ID %s", email, contact_id)
    
    if status == 'spam':
        # Quarantined: stored for admin review, nothing sent anywhere.
        # The response below is identical to a normal submission.
        logger.info("Quarantined contact form %s as spam (score %s, %s)",
                    contact_id, spam['score'], ",".join(spam['reasons']))
        return {"success": True, "id": contact_id}

    if status == 'new':
        # Confirmation email only for clean mail. Suspect mail gets no
        # confirmation and no CC to questions@ohack.org; a human sees it
        # in Slack first.
        try:
            send_confirmation_email(contact_data)
            logger.info("Sent confirmation email to %s", email)
        except Exception as e:
            logger.error("Failed to send confirmation email to %s: %s", email, str(e))

    # Send Slack notification (suspect mail carries its flag and reasons)
    try:
        send_slack_notification(contact_data)
        logger.info("Sent Slack notification for contact form %s", contact_id)
    except Exception as e:
        logger.error("Failed to send Slack notification: %s", str(e))
    
    return {"success": True, "id": contact_id}

def _get_current_timestamp() -> str:
    """Get current ISO timestamp in Arizona timezone."""
    az_timezone = pytz.timezone('US/Arizona')
    return datetime.now(az_timezone).isoformat()

def verify_recaptcha_detailed(token: str) -> Dict[str, Any]:
    """Verify a reCAPTCHA token and keep the v3 score.

    Returns {"success": bool, "score": float or None}. Score is None
    when Google did not return one, no secret is configured, or the
    call failed. Fail behavior matches the old bool version exactly:
    no secret configured means success, a network error means failure.
    """
    recaptcha_key = os.environ.get('GOOGLE_CAPTCHA_SECRET_KEY')
    if not recaptcha_key:
        logger.warning("No GOOGLE_CAPTCHA_SECRET_KEY set, skipping verification")
        return {"success": True, "score": None}

    url = "https://www.google.com/recaptcha/api/siteverify"
    data = {
        "secret": recaptcha_key,
        "response": token
    }

    try:
        response = requests.post(url, data=data, timeout=10)
        result = response.json()
        score = result.get("score")
        if not isinstance(score, (int, float)) or isinstance(score, bool):
            score = None
        return {"success": bool(result.get("success", False)), "score": score}
    except Exception as e:
        logger.exception("Error verifying recaptcha: %s", str(e))
        return {"success": False, "score": None}

def verify_recaptcha(token: str) -> bool:
    """Bool-only wrapper. api/surveys imports this; keep it stable."""
    return verify_recaptcha_detailed(token)["success"]

def get_all_contact_submissions() -> Dict[str, Any]:
    """
    Get all contact form submissions for admin viewing.

    Returns:
        Dict with list of submissions sorted by timestamp desc
    """
    try:
        db = get_db()
        submissions = []
        docs = db.collection('contact_submissions').order_by('timestamp', direction='DESCENDING').stream()
        for doc in docs:
            data = doc.to_dict()
            data['id'] = doc.id
            submissions.append(data)
        return {"success": True, "submissions": submissions}
    except Exception as e:
        logger.error("Error fetching contact submissions: %s", str(e))
        return {"success": False, "error": str(e), "submissions": []}


def admin_update_contact_submission(doc_id: str, data: Dict[str, Any]) -> Dict[str, Any]:
    """
    Update a contact submission's status and admin notes.

    Args:
        doc_id: Firestore document ID
        data: Dict with status and/or adminNotes

    Returns:
        Dict with success status
    """
    try:
        db = get_db()
        update_data = {}
        if 'status' in data:
            update_data['status'] = data['status']
        if 'adminNotes' in data:
            update_data['adminNotes'] = data['adminNotes']
        update_data['updatedAt'] = _get_current_timestamp()

        db.collection('contact_submissions').document(doc_id).update(update_data)
        logger.info("Updated contact submission %s", doc_id)
        return {"success": True}
    except Exception as e:
        logger.error("Error updating contact submission %s: %s", doc_id, str(e))
        return {"success": False, "error": str(e)}


def send_confirmation_email(contact_data) -> bool:
    """
    Send a confirmation email to the contact form submitter.
    
    Args:
        first_name: First name of the recipient
        last_name: Last name of the recipient
        email: Email address to send confirmation to
        
    Returns:
        True if email was sent successfully, False otherwise
    """
    # Set Resend API key
    resend_api_key = os.environ.get('RESEND_WELCOME_EMAIL_KEY')
    if not resend_api_key:
        logger.error("RESEND_WELCOME_EMAIL_KEY not set")
        return False
    
    resend.api_key = resend_api_key
    email = contact_data.get('email', '')
    # Everything interpolated into the HTML below is submitter-controlled,
    # and this mail is CC'd to questions@ohack.org. Escape all of it.
    first_name = html.escape(str(contact_data.get('firstName', '')))
    last_name = html.escape(str(contact_data.get('lastName', '')))
    organization = html.escape(str(contact_data.get('organization', 'Not specified')))
    contact_id = html.escape(str(contact_data.get('id', '')))
    timestamp = html.escape(str(contact_data.get('timestamp', '')))
    message_html = html.escape(str(contact_data.get('message', ''))).replace(chr(10), '<br>')
    
    try:
        # Get inquiry type display name for better UX
        inquiry_type_display = {
            'hackathon': 'General Hackathon Inquiry',
            'sponsor': 'Sponsorship Opportunity',
            'nonprofit': 'Nonprofit Partnership',
            'judge': 'Judging Opportunity',
            'volunteer': 'Volunteer Opportunity',
            'volunteer_letter': 'Volunteer Letter Request',
            'media': 'Media Inquiry',
            'other': 'General Question'
        }.get(contact_data.get('inquiryType', ''), contact_data.get('inquiryType', 'General Inquiry'))
        inquiry_type_html = html.escape(str(inquiry_type_display))
        
        params = {
            "from": "Opportunity Hack <welcome@notifs.ohack.org>",
            "to": [email],
            "reply_to": "questions@ohack.org",
            "cc": ["questions@ohack.org"],
            "subject": f"Contact Us: {inquiry_type_display.lower()} - Opportunity Hack",
            "html": f"""
            <div style="font-family: Arial, sans-serif; max-width: 600px; margin: 0 auto;">
            <h2 style="color: #2c5aa0;">Thank you for contacting Opportunity Hack!</h2>
            <p>Hello {first_name},</p>
            <p>Inquiry Type: <strong>{inquiry_type_html.lower()}</strong></p>
            
            <div style="background-color: #f5f5f5; padding: 15px; border-radius: 5px; margin: 20px 0;">
                <h3 style="margin-top: 0;">Your Submission Details:</h3>
                <p><strong>Reference ID:</strong> {contact_id}</p>
                <p><strong>Name:</strong> {first_name} {last_name}</p>
                <p><strong>Organization:</strong> {organization}</p>
                <p><strong>Inquiry Type:</strong> {inquiry_type_html}</p>
                <p><strong>Submitted:</strong> {timestamp}</p>
            </div>
            
            <p><strong>Your Message:</strong></p>
            <div style="background-color: #f9f9f9; padding: 10px; border-left: 3px solid #2c5aa0; margin: 10px 0;">
                {message_html}
            </div>
            
            <p>Our team will review your message and respond within 1-2 business days. For urgent matters, please don't hesitate to reach out directly at questions@ohack.org.</p>
            
            {"<p><em>You've opted to receive updates about Opportunity Hack events and opportunities.</em></p>" if contact_data.get('receiveUpdates', False) else ""}
            
            <hr style="margin: 30px 0; border: none; border-top: 1px solid #ddd;">
            <p style="font-size: 14px; color: #666;">
                Best regards,<br>
                The Opportunity Hack Team<br>
                <a href="mailto:questions@ohack.org">questions@ohack.org</a> | 
                <a href="https://ohack.dev">ohack.dev</a>
            </p>
            </div>
            """
        }
        
        resend.Emails.send(params)
        return True
    except Exception as e:
        logger.error("Error sending email via Resend: %s", str(e))
        # Print stack trace for debugging        

        return False

def send_slack_notification(contact_data: Dict[str, Any]) -> bool:
    """
    Send a notification to the #contact-us Slack channel.
    
    Args:
        contact_data: The contact form submission data
        
    Returns:
        True if notification was sent successfully, False otherwise
    """
    first_name = contact_data.get('firstName', '')
    last_name = contact_data.get('lastName', '')
    email = contact_data.get('email', '')
    organization = contact_data.get('organization', '')
    inquiry_type = contact_data.get('inquiryType', '')
    message = contact_data.get('message', '')
    contact_id = contact_data.get('id', '')
    
    flag = ""
    if contact_data.get('status') == 'suspect':
        reasons = ", ".join(contact_data.get('spamReasons') or []) or "unspecified"
        flag = (f":warning: *Possible spam, delivered for a human to judge* "
                f"(score {contact_data.get('spamScore')}: {reasons}). "
                f"No confirmation email was sent.\n")

    slack_message = f"""
{flag}New contact form submission:
*ID:* {contact_id}
*Name:* {first_name} {last_name}
*Email:* {email}
*Organization:* {organization}
*Inquiry Type:* {inquiry_type}
*Wants Updates:* {"Yes" if contact_data.get('receiveUpdates', False) else "No"}

*Message:*
```
{message}
```
"""
    
    try:
        send_slack(
            message=slack_message,
            channel="contact-us",
            icon_emoji=":email:",
            username="Contact Form Bot"
        )
        return True
    except Exception as e:
        logger.error("Error sending Slack notification: %s", str(e))
        return False