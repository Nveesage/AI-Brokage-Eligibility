import io
import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlparse

import httpx
from bs4 import BeautifulSoup
from pypdf import PdfReader

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
SEED_FILE = DATA_DIR / "seed_companies.json"
QUEUE_FILE = DATA_DIR / "queue.json"
STATE_FILE = DATA_DIR / "state.json"
CRAWL_OUT_FILE = DATA_DIR / "crawl_batch.json"

INTEREST_KEYWORDS = {
    "referral",
    "refer",
    "affiliate",
    "partner",
    "partners",
    "vendor",
    "vendors",
    "supplier",
    "suppliers",
    "recruiter",
    "recruiters",
    "outsourc",
    "agency",
    "agencies",
    "contributor",
    "contributors",
    "annotat",
    "label",
    "rlhf",
    "data",
    "voice",
    "audio",
    "image",
    "video",
    "sell",
    "earn",
    "bonus",
    "commission",
    "payout",
    "terms",
    "privacy",
    "eligibility",
    "region",
    "country",
    "nigeria",
    "africa",
    "international",
    "global",
}

SKIP_EXTENSIONS = (
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".webp",
    ".svg",
    ".ico",
    ".css",
    ".js",
    ".woff",
    ".woff2",
    ".ttf",
    ".zip",
    ".tar",
    ".gz",
    ".mp4",
    ".mp3",
    ".wav",
    ".avi",
    ".mov",
    ".exe",
    ".dmg",
)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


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


def clean_text(raw: str, max_chars: int = 8000) -> str:
    text = re.sub(r"\s+", " ", raw or "").strip()
    return text[:max_chars]


def extract_pdf_text(content: bytes, max_chars: int = 8000) -> str:
    try:
        reader = PdfReader(io.BytesIO(content))
        chunks = []
        for page in reader.pages[:6]:
            txt = page.extract_text() or ""
            if txt.strip():
                chunks.append(txt.strip())
            if sum(len(c) for c in chunks) >= max_chars:
                break
        return clean_text("\n".join(chunks), max_chars=max_chars)
    except Exception:
        return ""


def extract_html_content(html_text: str, base_url: str) -> tuple[str, list[str]]:
    soup = BeautifulSoup(html_text, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "iframe"]):
        tag.decompose()

    links = []
    seen = set()
    for a in soup.find_all("a", href=True):
        href = (a.get("href") or "").strip()
        if not href or href.startswith(("#", "mailto:", "tel:", "javascript:")):
            continue
        full_url = urljoin(base_url, href)
        parsed = urlparse(full_url)
        if parsed.scheme not in ("http", "https"):
            continue
        low_path = parsed.path.lower()
        if any(low_path.endswith(ext) for ext in SKIP_EXTENSIONS):
            continue
        norm = f"{parsed.scheme}://{parsed.netloc}{parsed.path}".rstrip("/")
        if not norm or norm in seen:
            continue
        anchor = re.sub(r"\s+", " ", a.get_text(" ", strip=True) or "").lower()
        combined = f"{norm.lower()} {anchor}"
        if any(kw in combined for kw in INTEREST_KEYWORDS):
            seen.add(norm)
            links.append(full_url)

    body_text = soup.get_text(" ", strip=True)
    return clean_text(body_text, max_chars=8000), links


def select_batch(
    queue: list[dict],
    seed_companies: list[dict],
    state: dict,
    batch_size: int,
    cooldown_days: int,
) -> tuple[list[dict], list[dict]]:
    assessed = state.get("assessed", {})
    now = datetime.now(timezone.utc)
    selected = []
    remaining_queue = []

    # Priority 1: Discovered leads in queue
    for item in queue:
        if len(selected) < batch_size:
            entry = dict(item)
            entry["_queue_type"] = "discovered"
            selected.append(entry)
        else:
            remaining_queue.append(item)

    # Priority 2: Seed companies (unassessed first, then stale past cooldown)
    if len(selected) < batch_size:
        unassessed_seeds = []
        stale_seeds = []
        for seed in seed_companies:
            dom = (seed.get("domain") or "").lower().removeprefix("www.")
            rec = assessed.get(dom)
            if not rec:
                unassessed_seeds.append(seed)
            else:
                last_dt = parse_iso(rec.get("last_checked_at"))
                if last_dt is None or (now - last_dt).days >= cooldown_days:
                    stale_seeds.append(seed)

        for candidate in unassessed_seeds + stale_seeds:
            if len(selected) >= batch_size:
                break
            entry = dict(candidate)
            entry["_queue_type"] = "seed"
            selected.append(entry)

    return selected, remaining_queue


def crawl_target(client: httpx.Client, target: dict, max_pages: int = 4) -> dict:
    domain = (target.get("domain") or "").lower().removeprefix("www.")
    seed_urls = list(target.get("seed_urls") or [])
    if domain and not seed_urls:
        seed_urls = [f"https://{domain}", f"https://www.{domain}"]

    visited = set()
    to_visit = [u for u in seed_urls if u]
    pages_crawled = []
    excerpts = []

    while to_visit and len(visited) < max_pages:
        url = to_visit.pop(0)
        norm_key = url.rstrip("/").lower()
        if norm_key in visited:
            continue
        visited.add(norm_key)

        try:
            resp = client.get(url)
            if resp.status_code >= 400:
                continue
            ctype = (resp.headers.get("content-type") or "").lower()
            if "pdf" in ctype or url.lower().endswith(".pdf"):
                text = extract_pdf_text(resp.content, max_chars=5000)
                if text:
                    pages_crawled.append(url)
                    excerpts.append(f"[PDF: {url}]\n{text}")
            elif "html" in ctype or "<html" in resp.text[:400].lower():
                text, discovered_links = extract_html_content(resp.text, str(resp.url))
                if text:
                    pages_crawled.append(str(resp.url))
                    excerpts.append(f"[PAGE: {resp.url}]\n{text}")
                # Prioritize same-domain high-signal links
                for link in discovered_links:
                    link_host = (urlparse(link).hostname or "").lower().removeprefix("www.")
                    if domain and (link_host == domain or link_host.endswith("." + domain)):
                        if link.rstrip("/").lower() not in visited and link not in to_visit:
                            to_visit.append(link)
        except Exception as exc:
            print(f"[crawl] Error fetching {url}: {exc}")
            continue

        time.sleep(0.5)

    combined_excerpt = "\n\n".join(excerpts)[:16000]
    if not combined_excerpt and target.get("snippet"):
        combined_excerpt = f"[SEARCH SNIPPET]\n{target['snippet']}"

    return {
        "company_name": target.get("company_name") or domain,
        "domain": domain,
        "category": target.get("category") or "AI Data / Referral Platform",
        "queue_type": target.get("_queue_type") or "seed",
        "pages_crawled": pages_crawled,
        "excerpt": combined_excerpt,
        "crawled_at": utc_now_iso(),
    }


def main() -> None:
    batch_size = int(os.environ.get("BATCH_SIZE", "6"))
    cooldown_days = int(os.environ.get("COOLDOWN_DAYS", "30"))
    max_pages = int(os.environ.get("MAX_PAGES_PER_TARGET", "4"))

    seed_companies = load_json(SEED_FILE, [])
    queue = load_json(QUEUE_FILE, [])
    state = load_json(STATE_FILE, {"assessed": {}})

    batch, remaining_queue = select_batch(
        queue=queue,
        seed_companies=seed_companies,
        state=state,
        batch_size=batch_size,
        cooldown_days=cooldown_days,
    )

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/pdf;q=0.9,*/*;q=0.8",
    }

    results = []
    with httpx.Client(follow_redirects=True, timeout=15.0, headers=headers) as client:
        for target in batch:
            print(f"[crawl] Crawling {target.get('company_name')} ({target.get('domain')})...")
            results.append(crawl_target(client, target, max_pages=max_pages))

    save_json(CRAWL_OUT_FILE, results)
    save_json(QUEUE_FILE, remaining_queue)
    print(f"[crawl] Prepared {len(results)} target(s). Remaining queue: {len(remaining_queue)}")


if __name__ == "__main__":
    main()
