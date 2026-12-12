import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from ddgs import DDGS

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
SEED_FILE = DATA_DIR / "seed_companies.json"
QUEUE_FILE = DATA_DIR / "queue.json"
STATE_FILE = DATA_DIR / "state.json"

SEARCH_QUERIES = [
    '"referral program" OR "referral bonus" AI data annotation OR RLHF OR labeling',
    '"vendor partner" OR "data supplier" OR "partner program" AI training data OR LLM evaluation',
    '"contributor referral" OR "recruiters" OR "outsourcing" AI data labeling platform',
    '"sell data" OR "voice data" OR "audio data" OR "image data" AI training marketplace',
]

BLOCKED_DOMAINS = {
    "linkedin.com",
    "x.com",
    "twitter.com",
    "facebook.com",
    "instagram.com",
    "youtube.com",
    "reddit.com",
    "medium.com",
    "glassdoor.com",
    "indeed.com",
    "wikipedia.org",
    "crunchbase.com",
    "github.com",
}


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


def root_domain(url: str) -> str:
    host = (urlparse(url).hostname or "").lower().removeprefix("www.")
    parts = host.split(".")
    if len(parts) > 2 and parts[-2] in {"co", "com", "org", "net", "gov", "ac"}:
        return ".".join(parts[-3:])
    if len(parts) > 2:
        return ".".join(parts[-2:])
    return host


def human_name_from_domain(domain: str) -> str:
    base = domain.split(".")[0] if domain else "Unknown"
    cleaned = re.sub(r"[-_]+", " ", base).strip()
    return cleaned.title() if cleaned else "Unknown"


def is_blocked(domain: str) -> bool:
    if not domain:
        return True
    if domain in BLOCKED_DOMAINS:
        return True
    return any(domain.endswith("." + b) for b in BLOCKED_DOMAINS)


def main() -> None:
    max_new = int(os.environ.get("MAX_NEW_DISCOVERIES", "15"))
    seed_companies = load_json(SEED_FILE, [])
    queue = load_json(QUEUE_FILE, [])
    state = load_json(STATE_FILE, {"assessed": {}})
    assessed = state.get("assessed", {})

    known_domains = set()
    for item in seed_companies:
        dom = (item.get("domain") or "").lower().removeprefix("www.")
        if dom:
            known_domains.add(root_domain(f"https://{dom}"))
    for item in queue:
        dom = (item.get("domain") or "").lower().removeprefix("www.")
        if dom:
            known_domains.add(root_domain(f"https://{dom}"))

    added = 0
    seen_urls = {item.get("url") for item in queue if item.get("url")}

    with DDGS() as ddgs:
        for query in SEARCH_QUERIES:
            if added >= max_new:
                break
            try:
                results = list(ddgs.text(query, max_results=12))
            except Exception as exc:
                print(f"[discover] Search query failed ({query[:40]}...): {exc}")
                continue

            for res in results:
                if added >= max_new:
                    break
                url = (res.get("href") or "").strip()
                if not url.startswith(("http://", "https://")) or url in seen_urls:
                    continue

                dom = root_domain(url)
                if is_blocked(dom) or dom in known_domains or dom in assessed:
                    continue

                title = (res.get("title") or "").strip()
                snippet = (res.get("body") or "").strip()
                company_name = title.split(" - ")[0].split(" | ")[0].strip()
                if not company_name or len(company_name) > 60:
                    company_name = human_name_from_domain(dom)

                queue.append(
                    {
                        "company_name": company_name,
                        "domain": dom,
                        "category": "Discovered AI Data / Referral Lead",
                        "seed_urls": [url],
                        "source": "web_discovery",
                        "discovery_query": query,
                        "snippet": snippet,
                        "discovered_at": utc_now_iso(),
                    }
                )
                known_domains.add(dom)
                seen_urls.add(url)
                added += 1

            time.sleep(1.0)

    save_json(QUEUE_FILE, queue)
    print(f"[discover] Added {added} new candidate domain(s). Queue size: {len(queue)}")


if __name__ == "__main__":
    main()
