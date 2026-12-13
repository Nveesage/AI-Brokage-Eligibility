import json
import os
from pathlib import Path
import httpx

ASSESSED_PATH = Path("data/assessed.json")
NOTIFIED_PATH = Path("data/notified_domains.json")


def get_webhook_url() -> str:
    return (
        os.environ.get("DISCORD_WEBHOOK_URL")
        or os.environ.get("AI_BROKERAGE_DISCORD_WEBHOOK_URL")
        or ""
    ).strip()


def main() -> None:
    webhook_url = get_webhook_url()
    if not webhook_url:
        print("[notify] No Discord webhook URL found in environment.")
        return

    if not ASSESSED_PATH.exists():
        print("[notify] No assessed file found.")
        return

    opps = json.loads(ASSESSED_PATH.read_text(encoding="utf-8")).get("opportunities", [])
    already_notified = set()
    if NOTIFIED_PATH.exists():
        already_notified = set(json.loads(NOTIFIED_PATH.read_text(encoding="utf-8")))

    fresh = [o for o in opps if o.get("domain") and o["domain"] not in already_notified]
    if not fresh:
        print("[notify] No alerts to send.")
        return

    embeds = []
    for opp in fresh[:8]:
        embeds.append({
            "title": f"{opp['name']} ({opp['domain']})",
            "url": opp.get("url", f"https://{opp['domain']}"),
            "description": opp.get("summary", ""),
            "fields": [
                {"name": "Fit Score", "value": f"{opp.get('fit_score', 0)}/100", "inline": True},
                {"name": "Type", "value": str(opp.get("opportunity_type", "n/a")), "inline": True},
                {"name": "Nigeria Eligible", "value": str(opp.get("nigeria_eligible", False)), "inline": True},
                {"name": "Next Step", "value": opp.get("next_step", "Review docs/terms."), "inline": False},
            ],
        })

    payload = {
        "content": f"AI Brokerage Intel Alert: {len(fresh)} verified lead(s) found.",
        "embeds": embeds,
    }

    with httpx.Client(timeout=15.0) as client:
        resp = client.post(webhook_url, json=payload)
        resp.raise_for_status()

    already_notified.update(o["domain"] for o in fresh)
    NOTIFIED_PATH.write_text(json.dumps(sorted(already_notified), indent=2), encoding="utf-8")
    print(f"[notify] Sent {len(fresh)} verified alert(s) to Discord.")


if __name__ == "__main__":
    main()