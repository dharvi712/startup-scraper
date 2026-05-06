"""
Startup Data Scraper
====================
Scrapes Company Name | Founder(s) | Investor(s) for 20 companies
from publicly available sources (Crunchbase, AngelList alternatives).

Strategy:
  1. Primary  → requests + BeautifulSoup on pages that render server-side
  2. Fallback → Selenium (headless Chrome) for JS-heavy pages
  3. Output   → companies.csv with 3 columns
"""

import csv
import time
import random
import logging
from dataclasses import dataclass, fields
from typing import Optional

import requests
from bs4 import BeautifulSoup

# ── Optional Selenium import (used only if BS4 fails) ──────────────────────
try:
    from selenium import webdriver
    from selenium.webdriver.chrome.options import Options
    from selenium.webdriver.common.by import By
    from selenium.webdriver.support.ui import WebDriverWait
    from selenium.webdriver.support import expected_conditions as EC
    SELENIUM_AVAILABLE = True
except ImportError:
    SELENIUM_AVAILABLE = False

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger(__name__)

# ── Data model ──────────────────────────────────────────────────────────────
@dataclass
class Company:
    company_name: str
    founders: str
    investors: str


# ── HTTP helpers ─────────────────────────────────────────────────────────────
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/webp,*/*;q=0.8",
    "Referer": "https://www.google.com/",
}

session = requests.Session()
session.headers.update(HEADERS)


def get_page(url: str, retries: int = 3, delay: float = 2.0) -> Optional[BeautifulSoup]:
    """Fetch a URL and return a BeautifulSoup object, with retries."""
    for attempt in range(1, retries + 1):
        try:
            log.info(f"GET {url}  (attempt {attempt})")
            resp = session.get(url, timeout=15)
            resp.raise_for_status()
            return BeautifulSoup(resp.text, "lxml")
        except requests.RequestException as e:
            log.warning(f"Request failed: {e}")
            if attempt < retries:
                sleep = delay * attempt + random.uniform(0, 1)
                log.info(f"Sleeping {sleep:.1f}s before retry…")
                time.sleep(sleep)
    return None


def get_page_selenium(url: str) -> Optional[BeautifulSoup]:
    """Use headless Chrome to render JS-heavy pages."""
    if not SELENIUM_AVAILABLE:
        log.warning("Selenium not installed – skipping JS render.")
        return None

    opts = Options()
    opts.add_argument("--headless=new")
    opts.add_argument("--no-sandbox")
    opts.add_argument("--disable-dev-shm-usage")
    opts.add_argument(f"user-agent={HEADERS['User-Agent']}")

    driver = webdriver.Chrome(options=opts)
    try:
        log.info(f"Selenium GET {url}")
        driver.get(url)
        WebDriverWait(driver, 12).until(
            EC.presence_of_element_located((By.TAG_NAME, "body"))
        )
        time.sleep(3)  # Allow JS to fully hydrate
        return BeautifulSoup(driver.page_source, "lxml")
    finally:
        driver.quit()


# ── Scrapers ─────────────────────────────────────────────────────────────────

def scrape_crunchbase_organization(slug: str) -> Optional[Company]:
    """
    Scrape a Crunchbase organization page.
    URL pattern: https://www.crunchbase.com/organization/<slug>

    Crunchbase renders via React; we try BS4 first (sometimes SSR content
    is embedded in <script id="ng-state"> as JSON), then fall back to Selenium.
    """
    url = f"https://www.crunchbase.com/organization/{slug}"
    soup = get_page(url)

    if soup:
        company_name, founders, investors = _parse_crunchbase_soup(soup, slug)
        if company_name:
            return Company(company_name, founders, investors)

    # Fallback: Selenium
    log.info("Falling back to Selenium for Crunchbase…")
    soup = get_page_selenium(url)
    if soup:
        company_name, founders, investors = _parse_crunchbase_soup(soup, slug)
        if company_name:
            return Company(company_name, founders, investors)

    return None


def _parse_crunchbase_soup(soup: BeautifulSoup, slug: str):
    """Extract fields from a Crunchbase org page (BS4 parsed)."""
    import json, re

    company_name = founders = investors = ""

    # ── Company name ──────────────────────────────────────────────────────
    # Try <h1> first
    h1 = soup.find("h1")
    if h1:
        company_name = h1.get_text(strip=True)

    # ── Try embedded JSON in <script id="ng-state"> ───────────────────────
    script_tag = soup.find("script", {"id": "ng-state"})
    if script_tag and script_tag.string:
        try:
            data = json.loads(script_tag.string)
            # Traverse JSON tree to find entity data
            raw = json.dumps(data)

            # Company name
            name_match = re.search(r'"short_name"\s*:\s*"([^"]+)"', raw)
            if name_match:
                company_name = name_match.group(1)

            # Founders
            founder_matches = re.findall(
                r'"founder_identifiers".*?"value"\s*:\s*"([^"]+)"', raw
            )
            if founder_matches:
                founders = "; ".join(founder_matches)

            # Investors
            investor_matches = re.findall(
                r'"lead_investor_identifiers".*?"value"\s*:\s*"([^"]+)"', raw
            )
            if not investor_matches:
                investor_matches = re.findall(
                    r'"investor_identifiers".*?"value"\s*:\s*"([^"]+)"', raw
                )
            if investor_matches:
                investors = "; ".join(investor_matches[:5])  # cap at 5
        except (json.JSONDecodeError, AttributeError):
            pass

    # ── Fallback: visible page text patterns ──────────────────────────────
    if not founders:
        # Look for "Founder" labels in rendered DOM
        for label in soup.find_all(string=re.compile(r"founder", re.I)):
            parent = label.find_parent()
            if parent:
                sibling = parent.find_next_sibling()
                if sibling:
                    founders = sibling.get_text(separator=", ", strip=True)
                    break

    if not investors:
        for label in soup.find_all(string=re.compile(r"investor", re.I)):
            parent = label.find_parent()
            if parent:
                sibling = parent.find_next_sibling()
                if sibling:
                    investors = sibling.get_text(separator=", ", strip=True)
                    break

    # Use slug as fallback company name
    if not company_name:
        company_name = slug.replace("-", " ").title()

    return company_name, founders or "N/A", investors or "N/A"


def scrape_angellist_startup(slug: str) -> Optional[Company]:
    """
    Scrape an AngelList (Wellfound) startup page.
    URL pattern: https://wellfound.com/company/<slug>
    """
    url = f"https://wellfound.com/company/{slug}"
    soup = get_page(url) or get_page_selenium(url)
    if not soup:
        return None

    import re

    company_name = founders = investors = ""

    h1 = soup.find("h1")
    if h1:
        company_name = h1.get_text(strip=True)

    # Wellfound embeds data in __NEXT_DATA__ script
    script = soup.find("script", {"id": "__NEXT_DATA__"})
    if script and script.string:
        try:
            data = json.loads(script.string)
            raw = json.dumps(data)

            if not company_name:
                m = re.search(r'"name"\s*:\s*"([^"]+)"', raw)
                if m:
                    company_name = m.group(1)

            # Founders from team members with "Founder" role
            founder_matches = re.findall(
                r'"role"\s*:\s*"[^"]*[Ff]ounder[^"]*".*?"name"\s*:\s*"([^"]+)"',
                raw,
            )
            if founder_matches:
                founders = "; ".join(dict.fromkeys(founder_matches))

            # Investors / backers
            investor_matches = re.findall(
                r'"investor_name"\s*:\s*"([^"]+)"', raw
            )
            if not investor_matches:
                investor_matches = re.findall(
                    r'"syndicate_name"\s*:\s*"([^"]+)"', raw
                )
            if investor_matches:
                investors = "; ".join(dict.fromkeys(investor_matches[:5]))
        except Exception:
            pass

    if not company_name:
        company_name = slug.replace("-", " ").title()

    return Company(
        company_name,
        founders or "N/A",
        investors or "N/A",
    )


# ── Target companies ─────────────────────────────────────────────────────────
# Each tuple: (source, slug)
# "cb"  → Crunchbase  https://www.crunchbase.com/organization/<slug>
# "al"  → AngelList   https://wellfound.com/company/<slug>
TARGET_COMPANIES = [
    ("cb", "openai"),
    ("cb", "anthropic"),
    ("cb", "stripe"),
    ("cb", "airbnb"),
    ("cb", "notion"),
    ("cb", "figma"),
    ("cb", "discord"),
    ("cb", "canva"),
    ("cb", "databricks"),
    ("cb", "hugging-face"),
    ("al", "linear"),
    ("al", "vercel"),
    ("al", "loom"),
    ("al", "replit"),
    ("al", "clerk"),
    ("al", "supabase"),
    ("al", "posthog"),
    ("al", "cal-com"),
    ("al", "resend"),
    ("al", "trigger-dev"),
]


# ── Main ─────────────────────────────────────────────────────────────────────

def scrape_all() -> list[Company]:
    results: list[Company] = []

    for i, (source, slug) in enumerate(TARGET_COMPANIES, 1):
        log.info(f"[{i:02d}/20] Scraping {source.upper()} → {slug}")

        if source == "cb":
            company = scrape_crunchbase_organization(slug)
        else:
            company = scrape_angellist_startup(slug)

        if company:
            log.info(f"  ✓ {company.company_name}")
            results.append(company)
        else:
            log.warning(f"  ✗ Failed – inserting placeholder")
            results.append(Company(slug.replace("-", " ").title(), "N/A", "N/A"))

        # Polite delay between requests (1.5–3.5 s)
        if i < len(TARGET_COMPANIES):
            sleep = random.uniform(1.5, 3.5)
            time.sleep(sleep)

    return results


def save_csv(companies: list[Company], path: str = "companies.csv") -> None:
    col_names = [f.name for f in fields(Company)]
    headers = ["Company Name", "Founder(s)", "Investor(s)"]

    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(headers)
        for c in companies:
            writer.writerow([c.company_name, c.founders, c.investors])

    log.info(f"Saved {len(companies)} rows → {path}")


if __name__ == "__main__":
    import json  # needed inside functions above

    log.info("=== Startup Scraper ===")
    companies = scrape_all()
    save_csv(companies)
    log.info("Done!")
