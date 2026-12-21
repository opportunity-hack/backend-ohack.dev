"""Content and behavior scoring for public contact form submissions.

Stdlib only, pure function, no I/O, so it is cheap to unit test and to
backtest offline against past submissions.

Design rules, learned from 154 real submissions (Jun 2025 - Dec 2026,
aggregate counts in the PR that added this file):

- No single word ever blocks anyone. "cleaning", "SEO", "bid", "quote",
  "free", "platform", "services" and "offer" all show up in legitimate
  judge, sponsor and nonprofit mail (data cleaning, a nonprofit cleaning
  jobs program, a sponsor offering complimentary credits, a judge whose
  startup does merchandise quoting). Every content rule below is a combo
  that also requires sales direction: the sender selling to us, not
  someone asking us for help.
- The one near-perfect signal is the mass-mail opt-out footer
  ("Respond with stop to optout", "Reply STOP to opt out"): present in
  about half the spam, in zero legitimate messages. Plain "unsubscribe"
  is NOT a signal; account deletion and unsubscribe requests are real.
- Links, addresses and message length are not signals. Spam here rarely
  carries links, judges paste LinkedIn URLs, and volunteer letter
  requests are machine-built messages with a location, an address and a
  long URL.
- Honeypot, timing and reCAPTCHA score are supporting signals. Timing
  and reCAPTCHA never decide anything alone. A filled honeypot on a
  judge / mentor / sponsor / nonprofit / volunteer letter submission
  with no other signal is treated as suspect, not spam, because browser
  autofill can fill hidden fields for real people.
- When in doubt, deliver flagged. "suspect" still goes to Slack with the
  reasons attached. Only "spam" is quarantined, and quarantined mail is
  stored, never deleted, so a wrong call is recoverable in the admin UI.

Verdicts map to stored statuses in contact_service:
    "spam"    -> status "spam"    (stored only, no Slack, no email)
    "suspect" -> status "suspect" (Slack with flag, no confirmation email)
    "ok"      -> status "new"     (unchanged behavior)
"""
import re
from typing import Any, Dict, List, Optional

SPAM_THRESHOLD = 65
SUSPECT_THRESHOLD = 35

# Inquiry types where a false positive costs us a judge, a sponsor or a
# nonprofit. Used for honeypot autofill protection and to keep weak
# behavioral signals from flagging these senders on their own.
PROTECTED_INQUIRY_TYPES = frozenset({
    "judge", "mentor", "sponsor", "nonprofit", "volunteer_letter",
})

# Mass-mail opt-out footers. Deliberately specific: a person asking us to
# unsubscribe them or delete their account must not match.
_OPT_OUT_PATTERNS = [
    r"\b(?:respond|reply)\s+with\s+stop\b",
    r"\b(?:respond|reply)\s+stop\s+to\s+opt\s?-?\s?out\b",
    r"\bstop\s+to\s+opt\s?-?\s?out\b",
    r"\bto\s+opt\s?-?\s?out\b[^.\n]{0,30}\b(?:reply|respond)\b",
    r"\bopt\s?-?\s?out\s+by\s+(?:replying|responding)\b",
    r"\btext\s+stop\s+to\s+(?:opt|end|cancel)\b",
    r"\bif\s+you\s+(?:do\s+not|don't)\s+wish\s+to\s+(?:receive|hear)\b[^.\n]{0,60}\b(?:reply|respond|stop|opt)\b",
]


def _normalize(text: Any) -> str:
    if not isinstance(text, str):
        return ""
    text = text.lower()
    # Curly quotes and dashes, so patterns only need the ASCII spelling.
    text = (text.replace("’", "'").replace("‘", "'")
            .replace("“", '"').replace("”", '"')
            .replace("–", "-").replace("—", "-"))
    return re.sub(r"[ \t]+", " ", text)


def _has(text: str, *patterns: str) -> bool:
    return any(re.search(p, text) for p in patterns)


def _count(text: str, patterns: List[str]) -> int:
    return sum(1 for p in patterns if re.search(p, text))


def _content_signals(text: str, inquiry_type: str):
    """Return [(points, reason_code), ...] for message content."""
    signals = []

    if _has(text, *_OPT_OUT_PATTERNS):
        signals.append((80, "opt_out_footer"))

    # Janitorial / cleaning bids. Requires a cleaning service, a
    # commercial term, and the sender pitching us. A nonprofit asking
    # about data cleaning, a cleaning jobs program, or who cleans the
    # venue has none of the sales direction.
    cleaning = _has(text, r"\bjanitorial\b", r"\bcleaning\b")
    cleaning_commercial = _has(
        text, r"\bbid\b", r"\bquote\b", r"\bestimate\b", r"\bprice\s+check\b",
        r"\bcomplimentary\b", r"\bfree\s+estimate\b", r"\blocal\s+companies\b")
    cleaning_pitch = _has(
        text, r"\bcome\s+by\b", r"\bstop\s+by\b", r"\bcomplimentary\b",
        r"\bfree\s+estimate\b", r"\blocal\s+companies\b",
        r"\bwe\s+(?:handle|provide|offer|clean|specialize)\b",
        r"\bi\s+(?:work|help)\b[^.\n]{0,40}\blocal\b",
        r"\boffer\s+(?:a|an|you)\b[^.\n]{0,30}\bcleaning\b",
        r"\bjanitorial\s+(?:services|company)\b")
    if cleaning and cleaning_commercial and cleaning_pitch:
        signals.append((75, "cleaning_vendor_pitch"))
    elif cleaning and cleaning_commercial and _has(text, r"\bjanitorial\b", r"\b(?:office|building|commercial)\s+cleaning\b"):
        signals.append((35, "cleaning_commercial"))

    # Wikipedia page sales. Mentioning Wikipedia is fine; selling a page
    # for "yourself or your company" with credibility / brand language
    # is the pitch. Two sales cues required for the strong score.
    if _has(text, r"\bwikipedia\b"):
        wiki_cues = _count(text, [
            r"\bwikipedia\s+page\b[^.\n]{0,60}\b(?:yourself|your\s+company|your\s+business|created|creation)\b",
            r"\bgetting\s+a\s+wikipedia\s+page\b",
            r"\bwikipedia\s+page\s+created\b",
            r"\bwhether\s+you\s+qualify\b",
            r"\b(?:strengthen|enhance|boost|build)\b[^.\n]{0,30}\b(?:credibility|brand)\b",
            r"\bget\s+(?:yourself|your\s+business|your\s+company)\s+noticed\b",
            r"\bbrand\s+presence\b",
            r"\bpolicy-?compliant\s+wikipedia\b",
            r"\bsales\s+executive\b",
        ])
        if wiki_cues >= 2:
            signals.append((75, "wikipedia_page_sales"))
        elif wiki_cues == 1:
            signals.append((35, "wikipedia_pitch"))

    # Guest post / guest blog pitches. A nonprofit or judge offering to
    # write something is only flagged, never quarantined on this alone.
    if (_has(text, r"\bguest\s+(?:post|blog|article|posting)\b",
             r"\baccept\s+(?:guest\s+)?(?:blog\s+)?(?:posts|submissions|articles)\b")
            and _has(text, r"\barticle\b", r"\bcontribute\b", r"\bsubmissions?\b",
                     r"\bguidelines\b", r"\bbacklinks?\b", r"\bpublish\b")):
        if inquiry_type in PROTECTED_INQUIRY_TYPES:
            signals.append((35, "guest_post_pitch"))
        else:
            signals.append((70, "guest_post_pitch"))

    # AI chatbot sales. A nonprofit asking for a chatbot for their own
    # site is a project idea; a company offering to add one to our site
    # to capture leads is a vendor.
    if _has(text, r"\bchat\s?bots?\b"):
        chatbot_seller = _has(
            text, r"\b(?:we|i)\s+(?:provide|offer|build|sell|run|specialize)\b",
            r"\bprovides?\s+ai\b", r"\bour\s+(?:ai\s+)?chat\s?bot\b",
            r"\badd\s+(?:an?\s+)?(?:ai[-\s]powered\s+)?chat\s?bot\s+to\s+your\b",
            r"\bintegrate\s+a\s+chat\s?bot\s+into\s+your\b",
            r"\bchat\s?bot\s+(?:solutions|services|agency)\b")
        chatbot_benefit = _has(
            text, r"\bleads?\b", r"\bvisitors\b", r"\byour\s+website\b",
            r"\bcustomer\s+experience\b", r"\b24/7\b", r"\bconversions?\b")
        if chatbot_seller and chatbot_benefit:
            signals.append((70, "chatbot_sales"))
        elif chatbot_seller or (chatbot_benefit and _has(text, r"\bleads?\b")):
            signals.append((35, "chatbot_pitch"))

    # SEO / backlink sales. Not observed yet in our mail; written as a
    # combo with seller direction so a nonprofit asking for SEO help, or
    # a judge who works in search, is not quarantined.
    seo_topic = _has(text, r"\bseo\b", r"\bbacklinks?\b", r"\blink\s+building\b",
                     r"\brank\s+(?:higher|#?1|first)\b", r"\bfirst\s+page\s+of\s+google\b")
    if seo_topic:
        seo_seller = _has(
            text, r"\b(?:we|i)\s+(?:offer|provide|specialize|sell|can\s+help\s+you\s+rank)\b",
            r"\bour\s+(?:seo\s+)?(?:agency|services|packages|team)\b",
            r"\bseo\s+(?:services|agency|packages|company)\b",
            r"\bbuy\s+backlinks?\b", r"\bhigh[-\s]?da\b", r"\bdomain\s+authority\b")
        if seo_seller:
            signals.append((70, "seo_sales"))
        elif _has(text, r"\bbacklinks?\b", r"\blink\s+building\b"):
            signals.append((35, "seo_pitch"))

    # Lead generation pitches. Suspect only: a real sponsor can plausibly
    # ask about reaching participants, so this is delivered flagged.
    if (_has(text, r"\blead\s+generation\b", r"\bgenerate\s+(?:more\s+)?leads\b",
             r"\bdirect\s+access\s+to\b[^.\n]{0,40}\b(?:developers|participants|students)\b")
            and _has(text, r"\boffer\b", r"\bservices\b", r"\bopportunit(?:y|ies)\b",
                     r"\bpartner\b", r"\bbrands?\b", r"\breach\b")):
        signals.append((35, "lead_generation_pitch"))

    # Merchandise vendors. Suspect only: shirts are a real hackathon need
    # and a judge can work in branded merchandise, so a human decides.
    if (_has(text, r"\bmerchandise\b", r"\bapparel\b", r"\bhoodies\b", r"\bt-?shirts\b")
            and _has(text, r"\bquote\b", r"\bpurchasing\b", r"\bturnaround\b",
                     r"\bquantities\b", r"\bwe\s+(?:design|produce|print)\b")
            and _has(text, r"\bwe\s+(?:design|produce|print|worked|help)\b",
                     r"\bpurchasing\b", r"\bput\s+together\b[^.\n]{0,30}\bquote\b")):
        signals.append((40, "merchandise_vendor"))

    # Unsolicited job solicitation. Suspect only; students ask about
    # roles too, and this stays visible in Slack.
    if (_has(text, r"\blooking\s+for\s+(?:a\s+)?(?:new\s+)?(?:position|job|role)\b",
             r"\bneed\s+any\s+(?:developers|engineers)\b",
             r"\bhire\s+me\b", r"\bavailable\s+for\s+(?:hire|freelance)\b")
            and _has(text, r"\bdevelopers?\b", r"\bengineers?\b", r"\bfull[-\s]?stack\b",
                     r"\bposition\b", r"\bfreelance\b")):
        signals.append((35, "job_solicitation"))

    return signals


def score_submission(
    message: Any,
    inquiry_type: Any = "",
    honeypot: Any = None,
    form_elapsed_ms: Any = None,
    recaptcha_score: Any = None,
) -> Dict[str, Any]:
    """Score one contact submission.

    Args:
        message: message text (non-strings score as empty)
        inquiry_type: form inquiry type, e.g. "judge", "other"
        honeypot: value of the hidden honeypot field; any non-empty
            string means it was filled
        form_elapsed_ms: milliseconds between form render and submit,
            or None when the client did not send it (older clients and
            volunteer letters send nothing, which is not a signal)
        recaptcha_score: reCAPTCHA v3 score 0.0-1.0, or None

    Returns:
        {"verdict": "spam"|"suspect"|"ok", "score": int,
         "reasons": [short reason codes]}
    """
    text = _normalize(message)
    inquiry = inquiry_type.strip().lower() if isinstance(inquiry_type, str) else ""

    signals = _content_signals(text, inquiry)

    # Weak behavioral signals. Neither is ever enough on its own, and
    # missing values (older clients, volunteer letters) add nothing.
    behavioral = []
    if (isinstance(form_elapsed_ms, (int, float))
            and not isinstance(form_elapsed_ms, bool)
            and 0 <= form_elapsed_ms < 1500):
        behavioral.append((20, "fast_submit"))
    if (isinstance(recaptcha_score, (int, float))
            and not isinstance(recaptcha_score, bool)
            and recaptcha_score < 0.3):
        behavioral.append((25, "low_recaptcha_score"))

    # A judge or sponsor who typed fast on a VPN should not even be
    # flagged when the message itself says nothing spammy. This never
    # touches content signals, the opt-out footer, or the honeypot.
    if behavioral and not signals and inquiry in PROTECTED_INQUIRY_TYPES:
        behavioral = [(max(points - 15, 0), code) for points, code in behavioral]
        behavioral = [(p, c) for p, c in behavioral if p > 0]

    signals = signals + behavioral
    score = sum(points for points, _ in signals)

    if isinstance(honeypot, str) and honeypot.strip():
        if inquiry in PROTECTED_INQUIRY_TYPES and score == 0:
            # Likely browser autofill on a real judge/sponsor/nonprofit.
            # Deliver it flagged instead of quarantining it.
            signals.append((50, "honeypot_filled"))
        else:
            signals.append((80, "honeypot_filled"))
        score = sum(points for points, _ in signals)

    if score >= SPAM_THRESHOLD:
        verdict = "spam"
    elif score >= SUSPECT_THRESHOLD:
        verdict = "suspect"
    else:
        verdict = "ok"

    return {
        "verdict": verdict,
        "score": int(score),
        "reasons": [code for _, code in signals],
    }
