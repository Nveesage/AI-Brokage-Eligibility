import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
CRAWL_IN_FILE = DATA_DIR / "crawl_batch.json"
STATE_FILE = DATA_DIR / "state.json"
ALERTS_FILE = DATA_DIR / "alerts.json"

DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
DEFAULT_MODEL = "gemini-4-hydrogen"

SYSTEM_PROMPT = """You are an intelligence analyst for an AI data and referral brokerage operating from Nigeria.
Evaluate a company's web/PDF excerpts to identify opportunities relevant to a broker, sourcer, recruiter, or data supplier in Nigeria.

Core rules:
1. Classify the opportunity type accurately:
   - "referral_program": Paying bonuses/commissions for referring contributors, experts, annotators, or data suppliers.
   - "vendor_or_agency": Onboarding agencies, outsourcing partners, recruiters, or data suppliers/vendors.
   - "contributor_or_data_sale": Direct contributor/annotator/data-selling programme (voice, audio, image, video, RLHF, evaluation) that could still be relevant or have referral/partner angles.
   - "unclear_or_none": No clear referral, vendor/agency, or relevant data/contributor programme found.
2. Evaluate geographic accessibility from Nigeria WITHOUT false assumptions:
   - Look for explicit country/region mentions (e.g., Nigeria, Africa, global/international, or explicit exclusions like US-only / UK-only / EU-only).
   - If geographic eligibility is not stated on the crawled pages, mark geographic_status as "unspecified_check_needed" (do NOT invent a restriction or assume a block).
3. Score fit_score from 0 to 100 for a Nigerian-based broker/sourcer/supplier:
   - Higher scores (70-100) for explicit referral/partner/vendor/data-supply programmes open globally/to Nigeria or with unspecified region worth checking.
   - Moderate scores (40-69) for contributor/data programmes with potential or partial signals.
   - Low scores (0-39) for no programme found or explicit exclusion that blocks the model.
4. Ground every claim strictly in the provided excerpt. Never invent payouts, URLs, or rules.

Return ONLY valid JSON matching this schema:
{
  "has_opportunity": true,
  "opportunity_type": "referral_program",
  "fit_score": 80,
  "geographic_status": "global_or_open",
  "summary": "Concise 1-2 sentence summary grounded in the excerpt.",
  "broker_angle": "How a Nigerian broker/sourcer/supplier can approach or use this.",
  "eligibility_notes": "What the excerpt says (or does not say) about eligibility, payouts, or regions.",
  "source_url": "Best matching URL from the excerpt or empty string"
}"""


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_json(path: Path, default):
    if not path.exists():
        return default
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def save_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)
        f.write("\n")


def extract_json_object(raw_text: str) -> dict | None:
    text = (raw_text or "").strip()
    if not text:
        return None
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.DOTALL)
    if fenced:
        text = fenced.group(1)
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            text = text[start : end + 1]
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        return None


def heuristic_assess(item: dict) -> dict:
    excerpt = (item.get("excerpt") or "").lower()
    pages = item.get("pages_crawled") or []
    source_url = pages[0] if pages else ""

    has_referral = any(k in excerpt for k in ("referral", "refer a friend", "referral bonus", "commission"))
    has_vendor = any(k in excerpt for k in ("vendor", "partner program", "supplier", "outsourc", "agency", "agencies"))
    has_data = any(k in excerpt for k in ("rlhf", "annotation", "labeling", "data collection", "voice data", "audio data", "ai trainer"))

    if "nigeria" in excerpt or "africa" in excerpt:
        geo_status = "mentions_nigeria_or_africa"
    elif any(k in excerpt for k in ("worldwide", "globally", "international", "all countries")):
        geo_status = "global_or_open"
    else:
        geo_status = "unspecified_check_needed"

    if has_referral:
        opp_type = "referral_program"
        score = 72
        has_opp = True
    elif has_vendor:
        opp_type = "vendor_or_agency"
        score = 68
        has_opp = True
    elif has_data:
        opp_type = "contributor_or_data_sale"
        score = 52
        has_opp = True
    else:
        opp_type = "unclear_or_none"
        score = 15
        has_opp = False

    return {
        "has_opportunity": has_opp,
        "opportunity_type": opp_type,
        "fit_score": score,
        "geographic_status": geo_status,
        "summary": (
            f"Keyword fallback assessment for {item.get('company_name')} across "
            f"{len(pages)} crawled page(s); review linked pages to confirm details."
        ),
        "broker_angle": "Check partner/referral/contributor terms and onboarding channels for broker or data-supply fit.",
        "eligibility_notes": f"Geographic signal: {geo_status}.",
        "source_url": source_url,
    }


def call_llm(client: httpx.Client, api_key: str, base_url: str, model: str, item: dict) -> dict | None:
    endpoint = base_url.rstrip("/") + "/chat/completions"
    pages = item.get("pages_crawled") or []
    user_payload = (
        f"Company: {item.get('company_name')}\n"
        f"Domain: {item.get('domain')}\n"
        f"Category: {item.get('category')}\n"
        f"Pages Crawled: {', '.join(pages[:4]) if pages else 'None'}\n\n"
        f"Crawled Excerpt:\n{(item.get('excerpt') or '')[:12000]}"
    )

    payload = {
        "model": model,
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_payload},
        ],
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }

    try:
        resp = client.post(endpoint, headers=headers, json=payload)
        if resp.status_code >= 400:
            print(f"[assess] LLM HTTP {resp.status_code} for {item.get('domain')}: {resp.text[:200]}")
            return None
        data = resp.json()
        content = (
            data.get("choices", [{}])[0]
            .get("message", {})
            .get("content", "")
        )
        return extract_json_object(content)
    except Exception as exc:
        print(f"[assess] LLM request error for {item.get('domain')}: {exc}")
        return None


def main() -> None:
    api_key = os.environ.get("LLM_API_KEY", "").strip()
    base_url = os.environ.get("LLM_BASE_URL", DEFAULT_BASE_URL).strip() or DEFAULT_BASE_URL
    model = os.environ.get("LLM_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL
    alert_threshold = int(os.environ.get("ALERT_MIN_SCORE", "65"))

    crawl_batch = load_json(CRAWL_IN_FILE, [])
    state = load_json(STATE_FILE, {"assessed": {}})
    assessed = state.setdefault("assessed", {})

    alerts = []
    with httpx.Client(timeout=35.0) as client:
        for item in crawl_batch:
            domain = (item.get("domain") or "").lower().removeprefix("www.")
            if not domain:
                continue

            llm_result = call_llm(client, api_key, base_url, model, item) if api_key else None
            used_llm = llm_result is not None
            result = llm_result if llm_result is not None else heuristic_assess(item)

            fit_score = int(result.get("fit_score") or 0)
            fit_score = max(0, min(100, fit_score))
            has_opportunity = bool(result.get("has_opportunity"))

            record = {
                "company_name": item.get("company_name") or domain,
                "domain": domain,
                "category": item.get("category") or "",
                "queue_type": item.get("queue_type") or "seed",
                "opportunity_type": result.get("opportunity_type") or "unclear_or_none",
                "fit_score": fit_score,
                "geographic_status": result.get("geographic_status") or "unspecified_check_needed",
                "summary": result.get("summary") or "",
                "broker_angle": result.get("broker_angle") or "",
                "eligibility_notes": result.get("eligibility_notes") or "",
                "source_url": result.get("source_url") or ((item.get("pages_crawled") or [""])[0]),
                "pages_crawled": item.get("pages_crawled") or [],
                "used_llm": used_llm,
                "last_checked_at": utc_now_iso(),
            }
            assessed[domain] = record

            if has_opportunity and fit_score >= alert_threshold:
                alerts.append(record)

    save_json(STATE_FILE, state)
    save_json(ALERTS_FILE, alerts)
    print(f"[assess] Assessed {len(crawl_batch)} target(s). Triggered {len(alerts)} alert(s).")


if __name__ == "__main__":
    main()
