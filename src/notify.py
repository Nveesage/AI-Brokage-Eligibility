import json
import os
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
ALERTS_FILE = DATA_DIR / "alerts.json"


def load_json(path: Path, default):
    if not path.exists():
        return default
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def truncate(text: str, limit: int) -> str:
    clean = (text or "").strip()
    if len(clean) <= limit:
        return clean
    return clean[: limit - 3].rstrip() + "..."


def build_embeds(alerts: list[dict]) -> list[dict]:
    embeds = []
    for item in alerts[:10]:
        score = item.get("fit_score", 0)
        opp_type = item.get("opportunity_type", "opportunity")
        geo = item.get("geographic_status", "unspecified_check_needed")
        company = item.get("company_name") or item.get("domain") or "Unknown"
        domain = item.get("domain") or ""
        source_url = item.get("source_url") or (f"https://{domain}" if domain else "")

        fields = [
            {"name": "Fit Score", "value": f"`{score}/100`", "inline": True},
            {"name": "Type", "value": f"`{opp_type}`", "inline": True},
            {"name": "Region Signal", "value": f"`{geo}`", "inline": True},
        ]

        if item.get("broker_angle"):
            fields.append(
                {
                    "name": "Broker / Supply Angle",
                    "value": truncate(item["broker_angle"], 900),
                    "inline": False,
                }
            )
        if item.get("eligibility_notes"):
            fields.append(
                {
                    "name": "Eligibility & Notes",
                    "value": truncate(item["eligibility_notes"], 900),
                    "inline": False,
                }
            )

        embed = {
            "title": truncate(f"{company} ({domain})" if domain else company, 240),
            "description": truncate(item.get("summary") or "Opportunity flagged for review.", 1800),
            "color": 0x10B981 if score >= 75 else 0x3B82F6,
            "fields": fields,
        }
        if source_url.startswith(("http://", "https://")):
            embed["url"] = source_url

        embeds.append(embed)
    return embeds


def main() -> None:
    webhook_url = (
        os.environ.get("AI_BROKERAGE_DISCORD_WEBHOOK_URL")
        or os.environ.get("DISCORD_WEBHOOK_URL")
        or ""
    ).strip()

    alerts = load_json(ALERTS_FILE, [])
    if not alerts:
        print("[notify] No alerts to send.")
        return

    if not webhook_url:
        print("[notify] No Discord webhook URL configured; skipping post.")
        return

    content = f"**AI Brokerage Intel Alert:** {len(alerts)} qualified lead(s) found."
    embeds = build_embeds(alerts)

    with httpx.Client(timeout=20.0) as client:
        for i in range(0, len(embeds), 5):
            chunk = embeds[i : i + 5]
            payload = {
                "content": content if i == 0 else None,
                "embeds": chunk,
            }
            resp = client.post(webhook_url, json=payload)
            if resp.status_code >= 400:
                print(f"[notify] Discord webhook HTTP {resp.status_code}: {resp.text[:200]}")
            else:
                print(f"[notify] Posted {len(chunk)} embed(s) to Discord.")


if __name__ == "__main__":
    main()
