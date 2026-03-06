"""
Search orchestration for CompasScan.

Responsible for:
- Wrapping Brave Search and Google Custom Search APIs.
- Generating context-aware search queries for a brand.
- Running concurrent initial searches and direct competitor lookups.
- Normalizing results into a common format.
"""

import asyncio
import os
import re
from typing import Optional

import httpx

from services.cache import cache
from services.search_clients import brave_search
from utils.constants import FAMOUS_DOMAINS
from utils.url_utils import clean_url, get_root_domain
from models.models import BrandContext, CompetitorCandidate


# ---------------------------------------------------------------------------
# Result normalization
# ---------------------------------------------------------------------------

def _normalize_brave_results(brave_results: list[dict]) -> list[dict]:
    """Convert Brave Search API results to the shared result format."""
    return [
        {
            "title": item.get("title", ""),
            "link": item.get("url", ""),
            "url": item.get("url", ""),
            "snippet": item.get("snippet", ""),
        }
        for item in brave_results
    ]


# ---------------------------------------------------------------------------
# Search providers
# ---------------------------------------------------------------------------

async def _search_with_brave(query: str, num: int) -> Optional[list[dict]]:
    """Search via the Brave Search API and cache results."""
    if not brave_search.enabled:
        return None

    try:
        print(f"🔍 Brave Search: {query}")
        raw = await brave_search.search(query, count=num)
        if not raw:
            return None

        normalized = _normalize_brave_results(raw)
        await cache.set_google_search(query, normalized)
        print(f"   ✅ Brave: {len(normalized)} results")
        return normalized

    except (httpx.HTTPError, httpx.TimeoutException, KeyError) as e:
        print(f"⚠️ Brave Search failed: {e}")
        return None


async def _search_with_google(query: str, num: int) -> Optional[list[dict]]:
    """Search via Google Custom Search API (fallback)."""
    api_key = os.environ.get("GOOGLE_API_KEY")
    cse_id = os.environ.get("GOOGLE_CSE_ID")

    if not api_key or not cse_id:
        print("⚠️ Google Search not configured (missing GOOGLE_API_KEY or GOOGLE_CSE_ID)")
        return None

    try:
        print(f"🔍 Google Search fallback: {query}")
        async with httpx.AsyncClient() as client:
            response = await client.get(
                "https://www.googleapis.com/customsearch/v1",
                params={"key": api_key, "cx": cse_id, "q": query, "num": num},
                timeout=10.0,
            )
            response.raise_for_status()
            data = response.json()

            if "error" in data:
                print(f"⚠️ Google API error: {data['error'].get('message', 'unknown')}")
                return None

            results = data.get("items", [])
            if results:
                await cache.set_google_search(query, results)
                print(f"   ✅ Google: {len(results)} results")
            return results

    except (httpx.HTTPError, httpx.TimeoutException, KeyError, ValueError) as e:
        print(f"⚠️ Google Search failed: {e}")
        return None


async def search_web(query: str, num: int = 5) -> Optional[list[dict]]:
    """
    Smart web search with cache → Brave → Google fallback chain.

    Returns a list of dicts with keys: title, url, link, snippet.
    Returns None if every provider fails.
    """
    cached = await cache.get_google_search(query)
    if cached:
        return cached

    result = await _search_with_brave(query, num)
    if result:
        return result

    result = await _search_with_google(query, num)
    if result:
        return result

    print("⚠️ No search provider available (Brave failed, Google unavailable)")
    return None


# Deprecated alias kept for backward compatibility
async def search_google_api(query: str, num: int = 5) -> Optional[list[dict]]:
    """Deprecated: use search_web() instead."""
    return await search_web(query, num)


# ---------------------------------------------------------------------------
# Competitor name extraction
# ---------------------------------------------------------------------------

def extract_competitor_names(text: str, brand_name: str) -> list[str]:
    """Extract potential competitor names from snippet / search result text."""
    found: set[str] = set()
    text_lower = text.lower()

    for domain in FAMOUS_DOMAINS:
        if domain in text_lower and domain not in brand_name.lower():
            found.add(domain)

    for keyword in ["vs", "like", "similar to"]:
        matches = re.findall(rf"{keyword}\s+([A-Z][a-zA-Z]+)", text)
        found.update(m.lower() for m in matches if len(m) > 3)

    return list(found)


async def search_direct_competitor(name: str) -> Optional[CompetitorCandidate]:
    """Find the official website of a named competitor."""
    known_domains: dict[str, str] = {
        "fubo": "fubo.tv",
        "paramount": "paramount.com",
        "sling": "sling.com",
        "hbo": "hbomax.com",
        "peacock": "peacocktv.com",
        "disney": "disneyplus.com",
    }

    if name in known_domains:
        url = f"https://www.{known_domains[name]}"
        return CompetitorCandidate(
            link=url, clean_url=url, source="direct_search", title=f"{name} Official"
        )

    results = await search_web(f"{name} official site", num=1)
    if results:
        link = results[0].get("link", "")
        return CompetitorCandidate(
            link=link,
            clean_url=clean_url(link),
            source="direct_search",
            title=results[0].get("title", ""),
        )
    return None


# ---------------------------------------------------------------------------
# Query generation
# ---------------------------------------------------------------------------

def generate_search_queries(context: BrandContext) -> list[str]:
    """
    Build a prioritized list of search queries for a brand.

    When the brand has a detected country, geo-targeted queries come first.
    """
    if context.country:
        print(f"🎯 Geo-targeted search for: {context.country}")
        useful_kws = [
            kw for kw in context.keywords if kw.lower() != context.country.lower()
        ][:2]
        kw_string = " ".join(useful_kws) if useful_kws else "servicios"

        return [
            f"competidores de {context.name} en {context.country}",
            f"{kw_string} {context.country}",
            f"sitios como {context.name} {context.country}",
            f"{context.name} alternativas {context.country}",
            f"similar brands to {context.name}",
            f"{context.name} competitors",
        ]

    base_queries = [
        f"related:{get_root_domain(context.url)}",
        f"similar brands to {context.name}",
        f"{context.name} competitors",
    ]

    if context.keywords and len(context.keywords) >= 2:
        relevant_kws = [
            kw for kw in context.keywords[:3]
            if kw.lower() not in {"the", "and", "or", "of", "to", "in"}
        ]
        if relevant_kws:
            base_queries.append(f"{' '.join(relevant_kws[:2])} like {context.name}")

    elif context.industry_description:
        desc_words = context.industry_description.lower().split()
        relevant_words = [
            w for w in desc_words
            if len(w) > 4 and w not in {"about", "where", "their", "would", "could", "should"}
        ][:2]
        if relevant_words:
            base_queries.append(f"{' '.join(relevant_words)} like {context.name}")

    return base_queries


# ---------------------------------------------------------------------------
# Concurrent search execution
# ---------------------------------------------------------------------------

async def search_initial_candidates(
    queries: list[str], context: BrandContext
) -> tuple[list[CompetitorCandidate], set[str]]:
    """
    Run all search queries concurrently and collect raw candidates.

    Returns:
        (candidates, discovered_names) — discovered_names are extracted from
        snippets for a follow-up direct lookup phase.
    """
    raw_candidates: list[CompetitorCandidate] = []
    seen: set[str] = set()
    discovered_names: set[str] = set()

    search_tasks = [search_web(q, num=10) for q in queries]
    search_results = await asyncio.gather(*search_tasks, return_exceptions=True)

    for items in search_results:
        if items is None or isinstance(items, Exception):
            continue
        for item in items:
            full_text = f"{item.get('title', '')} {item.get('snippet', '')}"
            discovered_names.update(extract_competitor_names(full_text, context.name))

            link = clean_url(item.get("link", ""))
            if link not in seen:
                seen.add(link)
                raw_candidates.append(
                    CompetitorCandidate(
                        link=item.get("link", ""),
                        clean_url=link,
                        title=item.get("title"),
                        snippet=item.get("snippet"),
                        source="search",
                    )
                )

    return raw_candidates, discovered_names


async def search_discovered_competitors(
    discovered_names: set[str], seen: set[str]
) -> list[CompetitorCandidate]:
    """
    Directly look up the official sites of competitor names found in snippets.

    Limits to the top 5 discovered names to avoid excessive API calls.
    """
    if not discovered_names:
        return []

    print(f"🔍 Direct lookup for discovered names: {list(discovered_names)[:5]}...")
    tasks = [search_direct_competitor(name) for name in list(discovered_names)[:5]]
    results = await asyncio.gather(*tasks, return_exceptions=True)

    return [
        r for r in results
        if r and not isinstance(r, Exception) and r.clean_url not in seen
    ]
