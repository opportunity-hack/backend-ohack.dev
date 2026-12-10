"""Mint the LiteLLM gateway key the /learn classroom uses (LEARN_GATEWAY_KEY).

Dry run by default: prints what it would ask the gateway for. With --apply it
calls the gateway once and prints the key ONCE — put it straight into the Fly
secret and nowhere else:

    LITELLM_MASTER_KEY=... python scripts/mint_learn_gateway_key.py --apply
    fly secrets set LEARN_GATEWAY_KEY=<printed key> -a <app>

The budget is the hard cost stop for the class: when it is spent the gateway
refuses and students see "the AI couldn't write a story just now".
To rotate: mint a new key (new --alias), set the secret, delete the old key in
the gateway admin.
"""
import argparse
import json
import os
import sys

import requests

DEFAULT_MODELS = "gpt-oss-120b,kimi-k2.7-code"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--alias", default="learn-cic-2026-dec")
    parser.add_argument("--models", default=DEFAULT_MODELS, help="comma-separated gateway model names")
    parser.add_argument("--budget", type=float, default=5.0, help="lifetime budget in USD")
    parser.add_argument("--days", type=int, default=30, help="days until the key expires")
    parser.add_argument("--apply", action="store_true", help="really mint the key")
    args = parser.parse_args()

    base = (os.environ.get("LITELLM_BASE_URL") or "https://ai.ohack.dev").rstrip("/")
    body = {
        "key_alias": args.alias,
        "models": [m.strip() for m in args.models.split(",") if m.strip()],
        "max_budget": args.budget,
        # `duration`, not `expires`: LiteLLM ignores `expires` on /key/generate.
        "duration": f"{args.days}d",
        "metadata": {"purpose": "ohack-learn-classroom", "provisioned_by": "mint_learn_gateway_key.py"},
    }
    print(f"POST {base}/key/generate\n{json.dumps(body, indent=2)}", file=sys.stderr)
    if not args.apply:
        print("\nDry run. Nothing was minted. Add --apply to mint.", file=sys.stderr)
        return
    master = os.environ.get("LITELLM_MASTER_KEY")
    if not master:
        sys.exit("LITELLM_MASTER_KEY is not set.")
    resp = requests.post(f"{base}/key/generate", json=body,
                         headers={"Authorization": f"Bearer {master}"}, timeout=30)
    if resp.status_code != 200:
        sys.exit(f"The gateway answered {resp.status_code}. Nothing was minted.")
    key = resp.json().get("key")
    if not key:
        sys.exit("The gateway answered without a key.")
    print(key)
    print("\nShown once. Set it as the LEARN_GATEWAY_KEY secret now.", file=sys.stderr)


if __name__ == "__main__":
    main()
