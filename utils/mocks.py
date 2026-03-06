# ---------------------------------------------------------------------------
# Backward-compatibility shim.
# clean_url has moved to utils.url_utils — import it from there in new code.
# ---------------------------------------------------------------------------
from utils.url_utils import clean_url  # noqa: F401

from typing import Any


def get_mock_candidates(brand_name: str) -> list[dict[str, Any]]:
    """
    Fallback demo data for when the API quota is exhausted.
    Not used in the main scan pipeline.
    """
    print(f"🛡️ MOCK MODE activated for '{brand_name}' (quota exceeded)...")

    brand = brand_name.lower()

    if "nike" in brand or "puma" in brand:
        raw = [
            {"link": "https://www.adidas.com", "title": "Adidas Official", "snippet": "Shop for adidas shoes..."},
            {"link": "https://www.reebok.com", "title": "Reebok US", "snippet": "Shop for Reebok shoes..."},
            {"link": "https://www.underarmour.com", "title": "Under Armour", "snippet": "Game-changing sports apparel..."},
        ]
    elif "asana" in brand or "trello" in brand:
        raw = [
            {"link": "https://www.monday.com", "title": "monday.com", "snippet": "Work OS that powers teams..."},
            {"link": "https://www.clickup.com", "title": "ClickUp", "snippet": "One app to replace them all..."},
            {"link": "https://www.jira.com", "title": "Jira", "snippet": "Issue & Project Tracking..."},
        ]
    else:
        raw = [
            {"link": "https://www.competitor-example.com", "title": f"Alternative to {brand_name}", "snippet": "Best alternative..."},
            {"link": "https://www.niche-player.io", "title": "Niche Solution", "snippet": "Specialized tool..."},
        ]

    return [
        {
            "clean_url": clean_url(m["link"]),
            "link": m["link"],
            "title": m["title"],
            "snippet": m["snippet"],
            "source": "mock",
        }
        for m in raw
    ]
