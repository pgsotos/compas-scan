"""
URL and text utility functions for CompasScan.

Pure helpers with no external dependencies — safe to import from anywhere.
"""

import re
from collections import Counter
from urllib.parse import urlparse

from utils.constants import STOP_WORDS


def clean_url(url: str | None) -> str:
    """Normalize a URL to its scheme + netloc (strips path, query, fragment)."""
    if not url:
        return ""
    try:
        if not url.startswith("http"):
            url = "https://" + url
        parsed = urlparse(url)
        return f"{parsed.scheme}://{parsed.netloc}"
    except Exception:
        return url


def get_root_domain(url: str) -> str:
    """
    Extract the root domain from a URL (e.g. 'us.puma.com' → 'puma.com').

    Returns the original input if parsing fails.
    """
    if not url:
        return url

    try:
        url_with_protocol = url if url.startswith("http") else f"https://{url}"
        parsed = urlparse(url_with_protocol)

        if not parsed.netloc:
            return url

        parts = parsed.netloc.split(".")
        if len(parts) > 2:
            return ".".join(parts[-2:])
        return parsed.netloc
    except (ValueError, AttributeError) as e:
        print(f"⚠️ Error parsing domain from '{url}': {e}")
        return url


def extract_keywords_from_text(text: str, top_n: int = 5) -> list[str]:
    """Extract the most frequent meaningful words from a block of text."""
    if not text:
        return []
    words = re.findall(r"\w+", text.lower())
    meaningful = [
        w for w in words if w not in STOP_WORDS and len(w) > 2 and not w.isdigit()
    ]
    return [w for w, _ in Counter(meaningful).most_common(top_n)]
