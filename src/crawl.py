import io
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse
import httpx
from bs4 import BeautifulSoup
from pypdf import PdfReader

CANDIDATES_PATH = Path("data/candidates.json")
CRAWLED_PATH = Path("data/crawled.json")
COOLDOWN_DAYS = int(os.environ.get("SEED_COOLDOWN_DAYS", "30"))
MAX_CRAWL_ITEMS = int(os.environ.get("MAX_CRAWL_ITEMS", "6"))


def extract_text_from_html(html: str) -> tuple[str, list[str]]:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg"]):
        tag.decompose()
    text = re.sub(r"\s+", " ", soup.get_text(" ", strip=True)).strip()
    links = []
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        label = a.get_text(" ", strip=True).lower()
        if any(k in f"{href.lower()} {label}" for k in ("api", "docs", "partner", "referral", "vendor", "affiliate", "data", "pricing")):
            links.append(href)
    return text[:4000], links[:5]


def fetch_page(client: httpx.Client, url: str) -> str:
    resp = client.get(url)
    resp.raise_for_status()
    ctype = resp.headers.get("content-type", "").lower()
    if "application/pdf" in ctype or url.lower().endswith(".pdf"):
        reader = PdfReader(io.BytesIO(resp.content))
        pages_text = [p.extract_text() or "" for p in reader.pages[:4]]
        return re.sub(r"\s+", " ", " ".join(pages_text)).strip()[:4000]
    text, _ = extract_text_from_html(resp.text)
    return text


def main() -> None:
    if not CANDIDATES_PATH.exists():
        CRAWLED_PATH.write_text(json.dumps({"crawled": []}, indent=2), encoding="utf-8")
        print("[crawl] No candidates file found.")
        return

    raw_candidates = json.loads(CANDIDATES_PATH.read_text(encoding="utf-8")).get("candidates", [])
    now = datetime.now(timezone.utc)
    cooldown_cutoff = now - timedelta(days=COOLDOWN_DAYS)

    existing_crawled = {}
    if CRAWLED_PATH.exists():
        for entry in json.loads(CRAWLED_PATH.read_text(encoding="utf-8")).get("crawled", []):
            existing_crawled[entry["domain"]] = entry

    new_leads = [c for c in raw_candidates if not c.get("is_known_seed")]
    seed_leads = []
    for c in raw_candidates:
        if c.get("is_known_seed"):
            prev = existing_crawled.get(c["domain"])
            last_dt = None
            if prev and prev.get("crawled_at"):
                try:
                    last_dt = datetime.fromisoformat(prev["crawled_at"])
                except ValueError:
                    last_dt = None
            if last_dt is None or last_dt <= cooldown_cutoff:
                seed_leads.append(c)

    queue = (new_leads + seed_leads)[:MAX_CRAWL_ITEMS]
    results = []

    with httpx.Client(timeout=12.0, follow_redirects=True, headers={"User-Agent": "AIBrokerageIntel/1.0"}) as client:
        for item in queue:
            domain = item["domain"]
            endpoint_access = item.get("endpoint_access", "none_listed")
            api_probes = item.get("api_probes", [])
            has_open_api_data = (
                endpoint_access != "enterprise_or_partner_only"
                and any(p.get("reachable") and p.get("status_code") == 200 for p in api_probes)
            )

            mop_up_urls = []
            for d in item.get("doc_probes", []):
                if d.get("url"):
                    mop_up_urls.append(d["url"])
            if not has_open_api_data:
                base_url = item.get("url") or f"https://{domain}"
                if base_url not in mop_up_urls:
                    mop_up_urls.append(base_url)
                for sub in ("/partners", "/referrals", "/api", "/docs"):
                    candidate_url = urljoin(f"https://{domain}", sub)
                    if candidate_url not in mop_up_urls:
                        mop_up_urls.append(candidate_url)

            crawled_snippets = []
            for target_url in mop_up_urls[:3]:
                if urlparse(target_url).netloc and domain not in urlparse(target_url).netloc:
                    continue
                try:
                    snippet = fetch_page(client, target_url)
                    if snippet:
                        crawled_snippets.append({"url": target_url, "text": snippet[:1500]})
                except Exception:
                    continue

            results.append({
                "name": item.get("name", domain),
                "domain": domain,
                "source": item.get("source", "unknown"),
                "endpoint_access": endpoint_access,
                "crawled_at": now.isoformat(),
                "api_probes": api_probes,
                "mop_up_pages": crawled_snippets,
                "search_snippet": item.get("snippet", ""),
            })

    CRAWLED_PATH.write_text(json.dumps({"crawled": results}, indent=2), encoding="utf-8")
    print(f"[crawl] Processed {len(results)} priority items (API-first + mop-up crawler).")


if __name__ == "__main__":
    main()