"""
Competitor classification for CompasScan.

Responsible for deciding whether a candidate URL is:
  - HDA  (High Domain Authority) — a major direct competitor
  - LDA  (Low Domain Authority)  — a niche or emerging competitor
  - Noise — not a relevant competitor (discarded with a reason)

Classification uses a signal-based approach:
  1. Direct-search origin (strongest positive signal)
  2. Famous/recognized domain
  3. Industry-relevant terms + clean domain
  4. Geo-location match (same TLD / country mentions)
"""

from typing import Optional
from urllib.parse import urlparse

from utils.constants import (
    FAMOUS_DOMAINS,
    IGNORED_DOMAINS,
    IGNORED_SUBDOMAINS,
    IGNORED_TERMS,
    LOCAL_BOOST_KEYWORDS,
    NEWS_TECH_DOMAINS,
)
from utils.url_utils import get_root_domain
from models.models import (
    BrandContext,
    ClassificationResult,
    Competitor,
    CompetitorCandidate,
    DiscardedCandidate,
)


# ---------------------------------------------------------------------------
# Discard filters
# ---------------------------------------------------------------------------

def should_discard_candidate(
    url: str, domain: str, brand_context: Optional[BrandContext] = None
) -> Optional[str]:
    """
    Return a discard reason string if the candidate should be rejected,
    or None if it should proceed to signal analysis.
    """
    if any(ignored in domain for ignored in IGNORED_DOMAINS):
        return "Ignored domain"

    if any(subdomain in url for subdomain in IGNORED_SUBDOMAINS):
        return "App/store subdomain"

    if any(term in url for term in IGNORED_TERMS):
        return "Support/docs site"

    domain_base = domain.replace("www.", "").split(".")[0]
    if domain_base in NEWS_TECH_DOMAINS:
        return "News or tech media site"

    if brand_context:
        brand_root = (
            get_root_domain(brand_context.url or "").lower()
            if brand_context.url
            else ""
        )
        candidate_root = get_root_domain(url).lower()

        if brand_root and candidate_root == brand_root:
            return "Same-brand subdomain"

        brand_name_lower = brand_context.name.lower()
        if brand_name_lower in domain and domain != f"{brand_name_lower}.com":
            return "Same-brand domain variant"

    return None


# ---------------------------------------------------------------------------
# Signal analyzers
# ---------------------------------------------------------------------------

def _signal_direct_search(candidate: CompetitorCandidate) -> tuple[bool, list[str]]:
    if candidate.source == "direct_search":
        return True, ["Found via direct lookup"]
    return False, []


def _signal_famous_domain(domain: str) -> tuple[bool, list[str]]:
    if any(famous in domain for famous in FAMOUS_DOMAINS):
        return True, ["Recognized digital brand"]
    return False, []


def _signal_industry_terms(
    snippet: str, url: str, brand_context: BrandContext
) -> tuple[bool, list[str]]:
    """
    Check for industry-relevant terms in the candidate's snippet.

    NOTE: The 'industry_terms' list is generic by default. In practice the
    classifier works best when brand_context.keywords are set, as those reflect
    the actual industry of the target brand.
    """
    industry_terms = ["streaming", "video", "subscription", "movies", "tv", "watch"]
    has_industry_terms = any(term in snippet for term in industry_terms)
    is_clean_domain = len(get_root_domain(url).split(".")) == 2

    if not (is_clean_domain and has_industry_terms):
        return False, []

    signals = ["Official domain with industry terms"]
    keyword_matches = [kw for kw in brand_context.keywords if kw in snippet]
    if len(keyword_matches) >= 2:
        signals.append(f"High semantic relevance ({len(keyword_matches)} keyword matches)")
        return True, signals

    return False, signals


def _signal_geo_score(
    url: str, snippet: str, brand_context: BrandContext, is_clean_domain: bool
) -> tuple[int, list[str], bool]:
    """
    Compute a geo-proximity score for the candidate.

    Returns:
        (score, signals, promote_to_hda)
    """
    if not (brand_context.tld and brand_context.country):
        return 0, [], False

    try:
        candidate_tld = urlparse(url).netloc.split(".")[-1].lower()
        score = 0
        signals: list[str] = []
        promote = False

        if candidate_tld == brand_context.tld:
            score += 25
            signals.append(f"Same TLD (.{candidate_tld}) — LOCAL competitor")
            if is_clean_domain:
                promote = True

        if brand_context.country.lower() in snippet:
            score += 15
            signals.append(f"Country mention ({brand_context.country})")

        local_matches = [kw for kw in LOCAL_BOOST_KEYWORDS if kw in snippet]
        if local_matches:
            score += 10
            signals.append(f"Local keywords ({len(local_matches)})")

        if score >= 25:
            promote = True
            signals.append(f"Geo-score: {score} → HDA")
        elif score >= 15:
            signals.append(f"Geo-score: {score} → LDA")

        return score, signals, promote

    except (AttributeError, IndexError) as e:
        print(f"⚠️ Error calculating geo-score: {e}")
        return 0, [], False


# ---------------------------------------------------------------------------
# Main classifier
# ---------------------------------------------------------------------------

def classify_competitor(
    candidate: CompetitorCandidate, brand_context: BrandContext
) -> ClassificationResult:
    """
    Classify a competitor candidate as HDA, LDA, or noise.

    Returns a ClassificationResult with valid=True/False and the
    competitor type (HDA/LDA) or discard reason.
    """
    url = candidate.clean_url
    if not url:
        return ClassificationResult(valid=False, reason="Empty or invalid URL")

    domain = urlparse(url).netloc.lower()
    if not domain:
        return ClassificationResult(valid=False, reason="Invalid URL (empty domain)")

    snippet = f"{candidate.title or ''} {candidate.snippet or ''}".lower()

    # Phase 1: Early discard
    discard_reason = should_discard_candidate(url, domain, brand_context)
    if discard_reason:
        return ClassificationResult(valid=False, reason=discard_reason)

    # Phase 2: Signal aggregation
    signals: list[str] = []
    is_hda = False
    is_clean_domain = len(get_root_domain(url).split(".")) == 2

    hda, s = _signal_direct_search(candidate)
    is_hda = is_hda or hda
    signals.extend(s)

    hda, s = _signal_famous_domain(domain)
    is_hda = is_hda or hda
    signals.extend(s)

    hda, s = _signal_industry_terms(snippet, url, brand_context)
    is_hda = is_hda or hda
    signals.extend(s)

    _, geo_signals, promote_geo = _signal_geo_score(url, snippet, brand_context, is_clean_domain)
    is_hda = is_hda or promote_geo
    signals.extend(geo_signals)

    # Phase 3: Decision
    if is_hda:
        return ClassificationResult(
            valid=True,
            type="HDA",
            justification=f"Direct Competitor. {', '.join(signals)}",
        )

    if signals:
        return ClassificationResult(
            valid=True,
            type="LDA",
            justification=f"Niche Competitor. {', '.join(signals)}",
        )

    return ClassificationResult(valid=False, reason="Insufficient competition signals")


# ---------------------------------------------------------------------------
# Batch classification
# ---------------------------------------------------------------------------

def classify_all_candidates(
    candidates: list[CompetitorCandidate], context: BrandContext
) -> tuple[list[Competitor], list[Competitor], list[DiscardedCandidate]]:
    """
    Classify a list of candidates into HDA competitors, LDA competitors,
    and discarded candidates.
    """
    hda: list[Competitor] = []
    lda: list[Competitor] = []
    discarded: list[DiscardedCandidate] = []

    for cand in candidates:
        if not cand.clean_url:
            discarded.append(
                DiscardedCandidate(
                    url=cand.link or "(empty URL)", reason="Empty or invalid URL"
                )
            )
            continue

        result = classify_competitor(cand, context)

        if result.valid:
            netloc = urlparse(cand.clean_url).netloc
            if not netloc:
                discarded.append(
                    DiscardedCandidate(
                        url=cand.clean_url, reason="Invalid URL (empty domain)"
                    )
                )
                continue
            competitor = Competitor(
                name=netloc,
                url=cand.clean_url,
                justification=result.justification or "",
            )
            if result.type == "HDA":
                hda.append(competitor)
            else:
                lda.append(competitor)
        else:
            discarded.append(
                DiscardedCandidate(url=cand.clean_url, reason=result.reason or "Unknown")
            )

    return hda, lda, discarded
