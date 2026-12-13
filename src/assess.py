import json
import os
from pathlib import Path
import httpx

CRAWLED_PATH = Path("data/crawled.json")
ASSESSED_PATH = Path("data/assessed.json")

DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
DEFAULT_MODEL = "gemini-4-hydrogen"

SYSTEM_PROMPT = """You are an AI Brokerage Intelligence analyst for a broker/operator based in Nigeria.
Evaluate whether a target platform/company offers a legitimate, verifiable opportunity related to:
1) AI training data, RLHF, data annotation, model evaluation, or AI data supply/BPO/agency/vendor programs, OR
2) Referral, partner, or API-accessible program opportunities relevant to AI data/brokerage.

Strict rules:
- Reject dictionaries, general news sites, non-AI directories, or scams/spam (`fit_score`: 0, `qualified`: false).
- Check eligibility for a Nigeria-based broker/operator (or global/remote/international eligibility). If explicitly restricted to US/EU-only residents or entities with no global/remote/Nigerian path, mark `nigeria_eligible`: false and lower `fit_score`.
- Only set `qualified`: true when `fit_score` >= 75 AND it is a genuine AI data-supply / referral / partner / API opportunity.

Return ONLY valid JSON with keys:
- qualified (boolean)
- fit_score (integer 0-100)
- opportunity_type (string: "ai_data_supply", "referral_program", "partner_api", or "irrelevant")
- region_signal (string: "global_or_nigeria_ok", "restricted_region", or "unclear")
- nigeria_eligible (boolean)
- summary (string, max 2 sentences)
- next_step (string, 1 concrete action)
"""


def call_gemini(api_key: str, base_url: str, model: str, item: dict) -> dict | None:
    endpoint = base_url.rstrip("/") + "/chat/completions"
    compact_payload = {
        "name": item.get("name"),
        "domain": item.get("domain"),
        "search_snippet": item.get("search_snippet", ""),
        "api_probes": item.get("api_probes", []),
        "mop_up_pages": [
            {"url": p["url"], "text": p["text"][:1000]}
            for p in item.get("mop_up_pages", [])[:2]
        ],
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    body = {
        "model": model,
        "temperature": 0.1,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(compact_payload)},
        ],
    }

    with httpx.Client(timeout=30.0) as client:
        resp = client.post(endpoint, headers=headers, json=body)
        if resp.status_code != 200:
            print(f"[assess] Gemini HTTP {resp.status_code} for {item.get('domain')}: {resp.text[:300]}")
            return None

        data = resp.json()
        content = (
            data.get("choices", [{}])[0]
            .get("message", {})
            .get("content", "")
            .strip()
        )
        if content.startswith("```"):
            content = content.strip("`")
            if content.lower().startswith("json"):
                content = content[4:].strip()
        try:
            parsed = json.loads(content)
            return parsed
        except Exception as exc:
            print(f"[assess] JSON parse error for {item.get('domain')}: {exc} | raw={content[:200]}")
            return None


def main() -> None:
    api_key = os.environ.get("LLM_API_KEY", "").strip()
    base_url = os.environ.get("LLM_BASE_URL", DEFAULT_BASE_URL).strip() or DEFAULT_BASE_URL
    model = os.environ.get("LLM_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL

    if not api_key:
        print("[assess] LLM_API_KEY is missing; skipping unverified keyword alerts.")
        ASSESSED_PATH.write_text(json.dumps({"opportunities": []}, indent=2), encoding="utf-8")
        return

    crawled_items = []
    if CRAWLED_PATH.exists():
        crawled_items = json.loads(CRAWLED_PATH.read_text(encoding="utf-8")).get("crawled", [])

    qualified_opps = []
    for item in crawled_items:
        verdict = call_gemini(api_key, base_url, model, item)
        if not verdict:
            continue
        score = int(verdict.get("fit_score", 0) or 0)
        is_qual = bool(verdict.get("qualified", False)) and verdict.get("opportunity_type") != "irrelevant" and score >= 75
        if is_qual:
            qualified_opps.append({
                "name": item.get("name", item.get("domain")),
                "domain": item.get("domain"),
                "url": f"https://{item.get('domain')}",
                "fit_score": score,
                "opportunity_type": verdict.get("opportunity_type", "ai_data_supply"),
                "region_signal": verdict.get("region_signal", "unclear"),
                "nigeria_eligible": bool(verdict.get("nigeria_eligible", False)),
                "summary": verdict.get("summary", ""),
                "next_step": verdict.get("next_step", ""),
            })

    ASSESSED_PATH.write_text(json.dumps({"opportunities": qualified_opps}, indent=2), encoding="utf-8")
    print(f"[assess] Verified {len(qualified_opps)} qualified opportunities via {model}.")


if __name__ == "__main__":
    main()