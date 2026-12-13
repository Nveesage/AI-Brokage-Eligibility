import json
import os
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse
import httpx
from ddgs import DDGS

DATA_PATH = Path("data/seed_companies.json")
CANDIDATES_PATH = Path("data/candidates.json")

BLOCKED_DOMAINS = {
    "thefreedictionary.com",
    "merriam-webster.com",
    "dictionary.com",
    "thecontributor.org",
    "vendorcafe.com",
    "wikipedia.org",
    "reddit.com",
    "linkedin.com",
    "youtube.com",
    "x.com",
    "twitter.com",
    "facebook.com",
    "instagram.com",
    "tiktok.com",
}

AI_SUPPLY_KEYWORDS = (
    "ai training",
    "training data",
    "data annotation",
    "rlhf",
    "llm evaluation",
    "model evaluation",
    "data labeling",
    "red teaming",
    "partner program",
    "referral program",
    "vendor program",
    "bpo",
    "outsourcing",
    "api",
)

QUERIES = [
    '("AI training data" OR "RLHF" OR "data annotation" OR "LLM evaluation") ("partner program" OR "referral program" OR "vendor")',
    '("data labeling" OR "AI data supplier" OR "annotation agency") ("API" OR "developer docs" OR "partner")',
]


def normalize_domain(url_or_domain: str) -> str:
    if not url_or_domain:
        return ""
    raw = url_or_domain.strip()
    if "://" not in raw:
        raw = f"https://{raw}"
    host = (urlparse(raw).hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    return host


def is_blocked(domain: str) -> bool:
    if not domain:
        return True
    return any(domain == b or domain.endswith(f".{b}") for b in BLOCKED_DOMAINS)


def probe_endpoint(client: httpx.Client, endpoint_url: str) -> dict:
    try:
        resp = client.get(endpoint_url)
        return {
            "url": endpoint_url,
            "reachable": resp.status_code < 500,
            "status_code": resp.status_code,
            "content_type": resp.headers.get("content-type", ""),
            "sample": resp.text[:400],
        }
    except Exception as exc:
        return {
            "url": endpoint_url,
            "reachable": False,
            "status_code": None,
            "content_type": "",
            "error": str(exc),
        }


def load_seeds() -> list[dict]:
    if not DATA_PATH.exists():
        return []
    return json.loads(DATA_PATH.read_text(encoding="utf-8"))


def main() -> None:
    seeds = load_seeds()
    known_domains = {normalize_domain(s.get("domain", "")) for s in seeds}
    candidates = []
    seen_candidate_domains = set()

    with httpx.Client(timeout=12.0, follow_redirects=True, headers={"User-Agent": "AIBrokerageIntel/1.0"}) as client:
        # 1. API-first probe on seed endpoints & docs
        for seed in seeds:
            domain = normalize_domain(seed.get("domain", ""))
            if not domain or is_blocked(domain) or domain in seen_candidate_domains:
                continue

            endpoint_access = seed.get("endpoint_access", "none_listed")
            if endpoint_access == "enterprise_or_partner_only":
                api_probes = [
                    {
                        "url": ep,
                        "reachable": False,
                        "status_code": None,
                        "gated": True,
                        "note": "Skipped live API call: requires enterprise or partner credentials.",
                    }
                    for ep in seed.get("api_endpoints", [])
                ]
            else:
                api_probes = [probe_endpoint(client, ep) for ep in seed.get("api_endpoints", [])]

            doc_probes = [probe_endpoint(client, doc) for doc in seed.get("docs_urls", [])]
            candidates.append({
                "name": seed.get("name", domain),
                "domain": domain,
                "source": "seed_api_first",
                "is_known_seed": True,
                "endpoint_access": endpoint_access,
                "api_probes": api_probes,
                "doc_probes": doc_probes,
                "snippet": f"Seed target {seed.get('name', domain)} (endpoint_access={endpoint_access}).",
            })
            seen_candidate_domains.add(domain)

        # 2. Targeted discovery for new AI data-supply / referral / API-doc sources
        max_results = int(os.environ.get("DISCOVER_MAX_RESULTS", "6"))
        with DDGS() as ddgs:
            for q in QUERIES:
                for item in ddgs.text(q, max_results=max_results):
                    href = item.get("href", "")
                    title = item.get("title", "")
                    body = item.get("body", "")
                    domain = normalize_domain(href)
                    if not domain or is_blocked(domain) or domain in seen_candidate_domains:
                        continue

                    combined_text = f"{title} {body} {href}".lower()
                    if not any(kw in combined_text for kw in AI_SUPPLY_KEYWORDS):
                        continue

                    api_probes = []
                    for path in ("/openapi.json", "/swagger.json", "/api"):
                        probe = probe_endpoint(client, f"https://{domain}{path}")
                        if probe.get("reachable") and probe.get("status_code") in (200, 401, 403):
                            api_probes.append(probe)

                    candidates.append({
                        "name": title.split(" - ")[0].split(" | ")[0].strip() or domain,
                        "domain": domain,
                        "url": href,
                        "source": "search_filtered",
                        "is_known_seed": domain in known_domains,
                        "endpoint_access": "public_or_docs" if api_probes else "none_listed",
                        "api_probes": api_probes,
                        "doc_probes": [],
                        "snippet": body[:500],
                    })
                    seen_candidate_domains.add(domain)

    CANDIDATES_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "count": len(candidates),
        "candidates": candidates,
    }
    CANDIDATES_PATH.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"[discover] Prepared {len(candidates)} API-first/filtered candidates.")


if __name__ == "__main__":
    main()