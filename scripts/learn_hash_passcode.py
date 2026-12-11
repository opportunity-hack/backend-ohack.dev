"""OPTIONAL. Classes and passcodes are normally set on /admin/learn — use that.

This makes the LEARN_EVENTS environment override (an extra, read-only class)
for an operator who wants one outside the admin page.

The passcode is typed at a hidden prompt (never a command-line argument, so it
stays out of shell history) and is never written anywhere. Only its hash is
printed, inside the JSON you paste into the Fly secret:

    python scripts/learn_hash_passcode.py --event cic-2026-dec --lesson story
    fly secrets set LEARN_EVENTS='<printed JSON>' -a <app>

To add a class to an existing secret, pass the current JSON with --merge.
To change a passcode, run this again with the same --event and set the secret.
"""
import argparse
import getpass
import json
import sys

from werkzeug.security import generate_password_hash


def normalize(passcode):
    """Must match api/learn/learn_service.py::normalize_passcode."""
    return " ".join(str(passcode).split()).lower()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--event", required=True, help="class slug, e.g. cic-2026-dec")
    parser.add_argument("--lesson", default="story")
    parser.add_argument("--merge", default="", help="existing LEARN_EVENTS JSON to add this class to")
    args = parser.parse_args()

    first = getpass.getpass("Class passcode: ")
    if normalize(first) != normalize(getpass.getpass("Type it again: ")):
        sys.exit("The two entries did not match. Nothing was printed.")
    passcode = normalize(first)
    if len(passcode) < 6:
        sys.exit("Use at least 6 characters.")

    events = json.loads(args.merge) if args.merge.strip() else {}
    # pbkdf2 (not the scrypt default): verifiable by every Werkzeug version, and
    # ~50 ms per check so 40 students joining at once do not queue.
    events[args.event] = {"hash": generate_password_hash(passcode, method="pbkdf2:sha256:200000"),
                          "lesson": args.lesson}
    print(json.dumps(events))
    print("\nStudents can type it in any letter case; extra spaces are ignored.", file=sys.stderr)


if __name__ == "__main__":
    main()
