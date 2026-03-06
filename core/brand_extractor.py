"""
Brand context extraction for CompasScan.

Responsible for:
- Detecting whether user input is a URL or brand name.
- Fetching and parsing brand website metadata (title, meta description).
- Extracting keywords and industry description.
- Detecting geo-location from TLD.
- Assembling and caching the BrandContext object.
"""

from typing import Optional
from urllib.parse import urlparse

import httpx

from services.cache import cache
from utils.constants import FAMOUS_DOMAINS, HEADERS, STOP_WORDS, TLD_TO_COUNTRY
from utils.url_utils import clean_url, extract_keywords_from_text
from models.models import BrandContext


# ---------------------------------------------------------------------------
# Input detection
# ---------------------------------------------------------------------------

def detect_url_from_input(user_input: str) -> tuple[str, str]:
    """
    Determine whether user input is a URL/domain or a plain brand name.

    Returns:
        (url, brand_name) — one of the two will be an empty string.
    """
    user_input = user_input.strip()
    if "." in user_input and " " not in user_input:
        url = clean_url(user_input)
        brand_name = urlparse(url).netloc.replace("www.", "").split(".")[0].capitalize()
        return url, brand_name
    return "", user_input


async def find_official_site_url(brand_name: str) -> str:
    """
    Resolve a brand name to its official website URL.

    Searches the web first; falls back to constructing a guessed URL.
    """
    # Import here to avoid circular dependency at module load time
    from core.search_orchestrator import search_web

    results = await search_web(f"{brand_name} official site", num=1)
    if results and results[0].get("link"):
        return clean_url(results[0]["link"])

    brand_slug = brand_name.lower().replace(" ", "")
    return f"https://www.{brand_slug}.com"


# ---------------------------------------------------------------------------
# Website scraping
# ---------------------------------------------------------------------------

def _is_loading_page(title: str, meta_desc: str) -> bool:
    """Return True if the page appears to be a loading/redirect interstitial."""
    if not title:
        return False
    loading_indicators = [
        "hang tight", "routing", "redirecting", "loading",
        "please wait", "checkout", "processing", "please hold",
    ]
    return any(indicator in title.lower() for indicator in loading_indicators)


async def _fallback_keywords_from_search(
    brand_name: str,
) -> tuple[list[str], str]:
    """
    Fetch keywords and industry description via web search when the brand's
    website is a loading/redirect page.
    """
    from core.search_orchestrator import search_web

    try:
        query = f"{brand_name} what products does {brand_name} sell what industry"
        results = await search_web(query, num=5)
        if not results:
            return [brand_name.lower()], ""

        all_text = " ".join(
            r.get("title", "") + " " + r.get("snippet", "")
            for r in results[:5]
        )
        raw_keywords = extract_keywords_from_text(
            f"{brand_name} {all_text}", top_n=10
        )
        brand_lower = brand_name.lower()
        filtered = [
            kw for kw in raw_keywords
            if kw != brand_lower
            and brand_lower not in kw
            and kw not in STOP_WORDS
            and kw not in FAMOUS_DOMAINS
            and len(kw) > 3
        ][:5]

        if filtered:
            print(f"✅ Fallback keywords from search: {', '.join(filtered)}")

        # Build industry description from snippets that mention products/industry
        industry_parts = []
        for r in results[:3]:
            snippet = r.get("snippet", "")
            if any(w in snippet.lower() for w in ["sell", "product", "industry", "company", "brand"]):
                industry_parts.append(snippet[:150])
        industry_desc = (
            " ".join(industry_parts[:2])[:300]
            if industry_parts
            else results[0].get("snippet", "")[:200]
        )

        return filtered or [brand_name.lower()], f"{brand_name} - {industry_desc}"

    except Exception as e:
        print(f"⚠️ Fallback search failed: {e}")
        return [brand_name.lower()], ""


async def extract_keywords_from_website(
    url: str, brand_name: str
) -> tuple[list[str], str]:
    """
    Scrape the brand's homepage to extract keywords and an industry description.

    Returns:
        (keywords, industry_description)
    """
    if not url:
        return ["service", "platform", "app", "online"], ""

    try:
        async with httpx.AsyncClient() as client:
            response = await client.get(url, headers=HEADERS, timeout=4)
            if response.status_code != 200:
                return ["service", "platform", "app", "online"], ""

            from bs4 import BeautifulSoup
            soup = BeautifulSoup(response.text, "html.parser")
            title = soup.title.string if soup.title else ""
            meta_tag = soup.find("meta", attrs={"name": "description"})
            meta_desc = meta_tag.get("content", "") if meta_tag else ""

            if _is_loading_page(title, meta_desc):
                print(
                    f"⚠️ Loading/redirect page detected for {brand_name}. "
                    "Switching to search-based fallback."
                )
                return await _fallback_keywords_from_search(brand_name)

            industry_description = (
                f"{title}. {meta_desc}" if (title or meta_desc) else ""
            )
            text_content = f"{title} {meta_desc}"
            raw_keywords = extract_keywords_from_text(text_content, top_n=10)
            brand_lower = brand_name.lower()

            filtered_keywords = [
                kw for kw in raw_keywords
                if kw != brand_lower
                and brand_lower not in kw
                and kw not in FAMOUS_DOMAINS
            ][:5]

            print(f"📋 Context extracted: {title[:50]}...")
            print(f"🔑 Keywords: {', '.join(filtered_keywords)}")

            return filtered_keywords, industry_description

    except (httpx.HTTPError, httpx.TimeoutException, AttributeError) as e:
        print(f"⚠️ Error extracting keywords from website: {e}")
        return ["service", "platform", "app", "online"], ""


# ---------------------------------------------------------------------------
# Geo-detection
# ---------------------------------------------------------------------------

def detect_geo_from_tld(url: str) -> tuple[Optional[str], Optional[str]]:
    """
    Infer country and TLD from a URL's top-level domain.

    Returns:
        (country_name, tld) or (None, None) if not recognized.
    """
    if not url:
        return None, None

    try:
        parsed = urlparse(url)
        if not parsed.netloc:
            return None, None

        tld = parsed.netloc.split(".")[-1].lower()
        if tld in TLD_TO_COUNTRY:
            country = TLD_TO_COUNTRY[tld]
            print(f"🌍 Geo-awareness activated: {country} (TLD: .{tld})")
            return country, tld
    except (AttributeError, IndexError) as e:
        print(f"⚠️ Error detecting TLD: {e}")

    return None, None


# ---------------------------------------------------------------------------
# Industry enrichment
# ---------------------------------------------------------------------------

# Maps sets of keyword signals → explicit industry phrase used for Gemini prompts.
_INDUSTRY_PATTERNS: dict[tuple[str, ...], str] = {
    ("outdoor", "clothing", "apparel", "gear", "equipment"): "outdoor clothing and apparel",
    ("payment", "gateway", "fintech", "processing"): "payment processing and financial services",
    ("software", "saas", "platform", "application"): "software and technology",
    ("restaurant", "food", "dining", "cuisine"): "food service and dining",
    ("hair", "care", "shampoo", "styling"): "hair care and beauty products",
}


def needs_industry_enrichment(keywords: list[str], industry_description: str) -> bool:
    """
    Return True if the keywords signal an industry that isn't explicitly named
    in the current industry_description.
    """
    if not keywords or not industry_description:
        return False

    keywords_lower = [kw.lower() for kw in keywords]
    desc_lower = industry_description.lower()

    for pattern_keywords, industry_name in _INDUSTRY_PATTERNS.items():
        if any(kw in keywords_lower for kw in pattern_keywords):
            if industry_name not in desc_lower:
                return True

    return False


def enrich_industry_description(
    brand_name: str, keywords: list[str], industry_description: str | None
) -> str | None:
    """
    Prepend an explicit industry label to industry_description when the keywords
    indicate a known industry that isn't already named.
    """
    if not keywords or not industry_description:
        return industry_description

    keywords_lower = [kw.lower() for kw in keywords]
    desc_lower = industry_description.lower()

    for pattern_keywords, industry_name in _INDUSTRY_PATTERNS.items():
        if any(kw in keywords_lower for kw in pattern_keywords):
            if industry_name not in desc_lower:
                enriched = f"{brand_name} - {industry_name} company. {industry_description}"
                print(f"✅ Enriched industry_description: {industry_name}")
                return enriched

    return industry_description


# ---------------------------------------------------------------------------
# Main context builder
# ---------------------------------------------------------------------------

async def get_brand_context(user_input: str) -> BrandContext:
    """
    Build (or load from cache) a BrandContext for the given brand or URL.

    Steps:
    1. Check Redis cache (6 h TTL).
    2. Detect URL or brand name from input.
    3. Fetch website metadata → extract keywords + industry description.
    4. Enrich industry description if needed, invalidating Gemini cache on change.
    5. Detect country from TLD.
    6. Persist to cache and return.
    """
    # 1. Check cache
    cached = await cache.get_brand_context(user_input)
    if cached:
        try:
            context = BrandContext(**cached)
            if not needs_industry_enrichment(
                context.keywords, context.industry_description or ""
            ):
                return context
            print("🔄 Cached context needs enrichment — regenerating...")
            await cache.invalidate_brand(user_input)
        except (ValueError, TypeError) as e:
            print(f"⚠️ Error deserializing context cache: {e}")

    print(f"🧠 Analyzing brand context for: '{user_input}'...")

    # 2. Detect URL / brand name
    url, brand_name = detect_url_from_input(user_input)
    if not url:
        url = await find_official_site_url(brand_name)

    # 3. Extract keywords + industry description from website
    keywords, industry_description = await extract_keywords_from_website(url, brand_name)

    # 4. Enrich industry description if necessary
    original_desc = industry_description
    industry_description = enrich_industry_description(
        brand_name, keywords, industry_description
    )
    if industry_description != original_desc:
        # Invalidate Gemini cache so the new context is used on next AI call
        cache_key = url or brand_name
        await cache.invalidate_brand(cache_key)
        if url and url != brand_name:
            await cache.invalidate_brand(brand_name)
        print(f"🔄 Invalidated Gemini cache (enrichment applied, key: {cache_key})")

    # 5. Detect geo-location
    detected_country, detected_tld = detect_geo_from_tld(url)
    if detected_country:
        keywords.insert(0, detected_country.lower())

    context = BrandContext(
        name=brand_name,
        url=url,
        keywords=keywords,
        country=detected_country,
        tld=detected_tld,
        industry_description=industry_description or None,
    )

    # 6. Persist to cache
    await cache.set_brand_context(user_input, context.model_dump())

    return context
