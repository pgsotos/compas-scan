"""
CompasScan main orchestrator.

This module is the single public entry point for the competitor scan pipeline.
It coordinates the three sub-modules:

  brand_extractor      → builds BrandContext (name, URL, keywords, geo)
  search_orchestrator  → runs web searches and discovers candidates
  classifier           → classifies candidates as HDA / LDA / noise

External callers (e.g. api/index.py) should only import run_compas_scan.
"""

from typing import Optional
from urllib.parse import urlparse

from services.gemini_service import get_competitors_from_gemini
from core.brand_extractor import get_brand_context
from core.search_orchestrator import (
    generate_search_queries,
    search_initial_candidates,
    search_discovered_competitors,
)
from core.classifier import classify_all_candidates
from models.models import (
    BrandContext,
    Competitor,
    ScanReport,
)


# ---------------------------------------------------------------------------
# Strategy: AI-First (Gemini)
# ---------------------------------------------------------------------------

async def _try_ai_strategy(context: BrandContext) -> Optional[ScanReport]:
    """
    Ask Gemini for a structured list of competitors.

    Returns a ScanReport if Gemini responds with candidates, None otherwise.
    """
    ai_candidates = await get_competitors_from_gemini(context)
    if not ai_candidates:
        return None

    print("✨ Using Gemini results.")
    hda_competitors: list[Competitor] = []
    lda_competitors: list[Competitor] = []

    for cand in ai_candidates:
        competitor = Competitor(
            name=cand.title or urlparse(cand.clean_url).netloc,
            url=cand.clean_url,
            justification=cand.snippet or "Identified by AI",
        )
        if (cand.gemini_type or "LDA") == "HDA":
            hda_competitors.append(competitor)
        else:
            lda_competitors.append(competitor)

    return ScanReport(
        HDA_Competitors=hda_competitors,
        LDA_Competitors=lda_competitors,
        Discarded_Candidates=[],
    )


# ---------------------------------------------------------------------------
# Strategy: Web Search + Signal Classification (fallback)
# ---------------------------------------------------------------------------

async def _web_search_strategy(context: BrandContext) -> ScanReport:
    """
    Fallback strategy when Gemini is unavailable or returns no results.

    Flow:
    1. Generate context-aware search queries.
    2. Run concurrent searches and collect raw candidates.
    3. Directly look up discovered competitor names.
    4. Classify all candidates (HDA / LDA / discard).
    5. Return trimmed ScanReport.
    """
    print("⚠️ Falling back to web search strategy...")

    queries = generate_search_queries(context)
    context.search_queries = queries

    raw_candidates, discovered_names = await search_initial_candidates(queries, context)

    seen = {c.clean_url for c in raw_candidates}
    direct_candidates = await search_discovered_competitors(discovered_names, seen)
    raw_candidates.extend(direct_candidates)

    hda, lda, discarded = classify_all_candidates(raw_candidates, context)

    return ScanReport(
        HDA_Competitors=hda[:5],
        LDA_Competitors=lda[:5],
        Discarded_Candidates=discarded[:5],
    )


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

async def run_compas_scan(user_input: str) -> tuple[ScanReport, BrandContext]:
    """
    Run a full competitor scan for a brand name or URL.

    Strategy (AI-First with fallback):
    1. Build BrandContext (scrape website, detect geo).
    2. Try Gemini for structured competitor candidates.
    3. Fall back to web search + signal-based classification if AI fails.

    Args:
        user_input: Brand name (e.g. 'Hulu') or domain (e.g. 'hulu.com').

    Returns:
        (ScanReport, BrandContext)
    """
    print(f"🚀 CompasScan 2.0 — AI-First scan for: {user_input}\n")

    context = await get_brand_context(user_input)

    # Pre-generate queries so the UI can show them even when AI is used
    queries = generate_search_queries(context)
    context.search_queries = queries

    ai_result = await _try_ai_strategy(context)
    if ai_result:
        return ai_result, context

    web_result = await _web_search_strategy(context)
    return web_result, context
