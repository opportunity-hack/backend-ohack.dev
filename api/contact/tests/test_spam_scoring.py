"""Spam scoring tests. All messages are synthetic.

The legit cases are the point of this file: judges, sponsors and
nonprofits use words like cleaning, platform, free, complimentary,
quote and services, and none of them may be quarantined.
"""
import pytest

from api.contact.spam_scoring import score_submission


def verdict(message, inquiry="other", **kwargs):
    return score_submission(message, inquiry_type=inquiry, **kwargs)


class TestSpam:
    def test_janitorial_bid_with_opt_out_footer(self):
        result = verdict(
            "Hi, I work nearby and help many local companies. I was hoping "
            "I could come by and offer a complimentary cleaning bid? "
            "Thank you in advance. Respond with stop to optout.")
        assert result["verdict"] == "spam"
        assert "opt_out_footer" in result["reasons"]
        assert "cleaning_vendor_pitch" in result["reasons"]

    def test_cleaning_bid_without_footer_still_spam(self):
        result = verdict(
            "We handle office and building cleaning for local companies. "
            "If you would like a second cleaning bid or a price check, "
            "I am happy to stop by for a free estimate.")
        assert result["verdict"] == "spam"

    def test_wikipedia_page_sales(self):
        result = verdict(
            "A policy-compliant Wikipedia page for yourself or your "
            "company can strengthen credibility and enhance your brand "
            "presence. Reply to explore whether you qualify. "
            "Reply STOP to opt out.")
        assert result["verdict"] == "spam"

    def test_guest_post_pitch(self):
        result = verdict(
            "I am reaching out to check if you accept guest blog "
            "submissions on your website. I would like to contribute an "
            "original article about CRM solutions. Please share any "
            "guidelines.")
        assert result["verdict"] == "spam"

    def test_chatbot_sales(self):
        result = verdict(
            "I run a company that provides AI chatbot solutions for "
            "websites. I would love to add an AI-powered chatbot to your "
            "website to capture potential leads and provide support 24/7.",
            inquiry="technical")
        assert result["verdict"] == "spam"

    def test_seo_sales(self):
        result = verdict(
            "Our SEO agency can help you rank higher. We offer SEO "
            "services and high DA backlinks through link building.")
        assert result["verdict"] == "spam"

    def test_opt_out_footer_alone_is_spam(self):
        result = verdict("Quick question about your office. "
                         "Respond with stop to optout.")
        assert result["verdict"] == "spam"

    def test_honeypot_filled_unprotected_type(self):
        result = verdict("Hello, nice website.", inquiry="general",
                         honeypot="https://example.com")
        assert result["verdict"] == "spam"
        assert "honeypot_filled" in result["reasons"]

    def test_honeypot_plus_vendor_pitch_protected_type(self):
        result = verdict(
            "We handle office cleaning for local companies, happy to "
            "stop by for a free estimate and a cleaning bid.",
            inquiry="sponsor", honeypot="filled")
        assert result["verdict"] == "spam"


class TestSuspectNotQuarantined:
    def test_merchandise_vendor_flagged(self):
        result = verdict(
            "We design and produce participant shirts, hoodies and totes. "
            "I would be happy to put together a quote based on your "
            "quantities. Who handles merchandise purchasing?",
            inquiry="general")
        assert result["verdict"] == "suspect"

    def test_lead_generation_sponsor_flagged_not_blocked(self):
        result = verdict(
            "We partner with brands that want direct access to highly "
            "engaged student developers. We can offer brand visibility "
            "and lead generation opportunities.", inquiry="sponsor")
        assert result["verdict"] == "suspect"

    def test_honeypot_autofill_on_judge_is_suspect(self):
        result = verdict(
            "I would like to judge the fall hackathon. I have judged "
            "three hackathons before and work in cloud architecture.",
            inquiry="judge", honeypot="Jane Doe")
        assert result["verdict"] == "suspect"

    def test_fast_plus_low_recaptcha_unprotected(self):
        result = verdict("Question about the event.", inquiry="general",
                         form_elapsed_ms=400, recaptcha_score=0.1)
        assert result["verdict"] == "suspect"


class TestLegitNeverSpam:
    @pytest.mark.parametrize("message,inquiry", [
        # Judge with LinkedIn link and platform/services language
        ("I would like to serve as a judge. I lead a platform team "
         "building payment services. https://www.linkedin.com/in/example",
         "judge"),
        # Judge whose startup does branded merchandise quoting
        ("I co-founded a startup. We build AI agents that run workflows "
         "for branded merchandise teams (order entry, quoting, invoice "
         "reconciliation). Hackathons are where I got started and I saw "
         "the judge application.", "judge"),
        # Nonprofit data cleaning project
        ("Our nonprofit needs help with data cleaning. Years of intake "
         "spreadsheets need cleaning and deduping before we can report "
         "outcomes to funders.", "nonprofit"),
        # Nonprofit cleaning jobs program
        ("We run a cleaning jobs program that trains people leaving "
         "homelessness for janitorial work. We need a scheduling tool "
         "for crews and clients.", "nonprofit"),
        # AI sponsor with complimentary credits and dollar figures
        ("We are an AI app-building platform. For Opportunity Hack we "
         "can offer complimentary credits worth $5,000, promotion to "
         "our community, and free platform access for every team.",
         "sponsor"),
        # Short sponsor / prize messages
        ("We would like to sponsor a prize. Who do I talk to?", "sponsor"),
        ("Can we donate licenses as a prize?", "prize"),
        # Mentor
        ("I mentored last year and would like to mentor again. I can help "
         "teams with Python, deployment and free cloud hosting options.",
         "mentor"),
        # Venue cleaning question
        ("Who arranges cleaning at the venue after the event ends? Our "
         "club is lending tables and we need to know when to pick them up.",
         "hackathon"),
        # Student
        ("I am a student and this is my first hackathon. Do I need a team "
         "before I register, and is food free?", "hackathon"),
        # Account deletion / unsubscribe request
        ("Please delete my account and unsubscribe me from all emails. "
         "I no longer want to receive updates.", "general"),
        # Nonprofit asking for free services, SEO help, a chatbot
        ("We are a small nonprofit. Could a team build us a chatbot for "
         "our website so visitors can find food pantry hours? We also "
         "need SEO help and free hosting services if possible.",
         "nonprofit"),
        # Volunteer letter: machine message, address, long URL
        ("Volunteer letter request: Mentor\nEvent: Fall Hackathon\n"
         "Location: University Campus, Building 4\n"
         "Recipient: Alex Example <alex@example.com>\n"
         "Address: 123 Example Street, Phoenix, AZ 85016\n"
         "Reviewer: open this link to fill the signer block:\n"
         "https://www.ohack.dev/hack/fall/letters?d=" + "a" * 600,
         "volunteer_letter"),
        # Teen nonprofit free cloud hosting
        ("I am 16 and run a nonprofit tutoring site. A company gave us "
         "free cloud hosting. Can students like me participate?",
         "general"),
        # Recruiter, a real form type
        ("We are hiring new grads and would like to recruit at the "
         "hackathon. What does a recruiting table cost?", "recruit"),
    ])
    def test_legit_is_not_spam(self, message, inquiry):
        assert verdict(message, inquiry=inquiry)["verdict"] != "spam"

    def test_most_legit_is_clean_not_even_flagged(self):
        for message, inquiry in [
            ("I would like to judge. LinkedIn: https://example.com/in/x", "judge"),
            ("Our nonprofit needs data cleaning help.", "nonprofit"),
            ("We can offer complimentary credits and free platform access.", "sponsor"),
            ("Please unsubscribe me and delete my account.", "general"),
        ]:
            assert verdict(message, inquiry=inquiry)["verdict"] == "ok", message


class TestWeakSignals:
    def test_timing_alone_never_flags(self):
        assert verdict("Hello, when is the hackathon?",
                       form_elapsed_ms=200)["verdict"] == "ok"

    def test_low_recaptcha_alone_never_flags(self):
        assert verdict("Hello, when is the hackathon?",
                       recaptcha_score=0.0)["verdict"] == "ok"

    def test_missing_signals_are_no_signal(self):
        result = verdict("Hello, when is the hackathon?",
                         form_elapsed_ms=None, recaptcha_score=None,
                         honeypot=None)
        assert result == {"verdict": "ok", "score": 0, "reasons": []}

    def test_protected_sender_not_flagged_for_behavior_alone(self):
        result = verdict("I would like to sponsor the fall event.",
                         inquiry="sponsor", form_elapsed_ms=300,
                         recaptcha_score=0.1)
        assert result["verdict"] == "ok"

    def test_slow_submit_and_good_score_add_nothing(self):
        result = verdict("Hello there.", form_elapsed_ms=45000,
                         recaptcha_score=0.9, honeypot="")
        assert result["score"] == 0

    @pytest.mark.parametrize("bad", [None, 42, ["x"], {"a": 1}])
    def test_non_string_message_scores_empty(self, bad):
        assert score_submission(bad, inquiry_type="other")["verdict"] == "ok"

    def test_bool_timing_is_ignored(self):
        assert verdict("Hello there.", form_elapsed_ms=True,
                       recaptcha_score=False)["score"] == 0
