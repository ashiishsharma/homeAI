"""Web search (requirement #4), retrieved by heuristic rather than tool call.

A model-driven tool call would need two generation passes plus the search
itself. On a P2000 that does not fit inside Alexa's response window, so we
decide locally whether the question needs fresh facts and, if so, retrieve
first and generate once.
"""

import logging
import re

log = logging.getLogger(__name__)

# Markers that the answer depends on information newer than the weights.
_FRESHNESS_MARKERS = (
    "today",
    "tonight",
    "tomorrow",
    "yesterday",
    "right now",
    "currently",
    "current",
    "latest",
    "recent",
    "recently",
    "news",
    "headline",
    "weather",
    "forecast",
    "score",
    "who won",
    "price",
    "stock",
    "release date",
    "this week",
    "this year",
    "so far",
    "update",
)

_WORD_BOUNDARY = {
    marker: re.compile(rf"\b{re.escape(marker)}\b", re.IGNORECASE)
    for marker in _FRESHNESS_MARKERS
}


def needs_fresh_info(utterance: str) -> bool:
    """Cheap local check for whether a search is worth the latency."""
    return any(pattern.search(utterance) for pattern in _WORD_BOUNDARY.values())


def search(query: str, max_results: int, timeout_s: float) -> list[dict[str, str]]:
    """Best-effort web search. Never raises: search is a nice-to-have."""
    try:
        from ddgs import DDGS
    except ImportError:
        log.warning("ddgs is not installed; skipping web search")
        return []

    try:
        with DDGS(timeout=timeout_s) as ddgs:
            return list(ddgs.text(query, max_results=max_results))
    except Exception:
        log.exception("web search failed for %r", query)
        return []


def as_context(results: list[dict[str, str]]) -> str:
    """Render results as a compact prompt block.

    Kept terse because every token here is prompt-processing time on a GPU
    that has very little of it to spare.
    """
    lines = []
    for item in results:
        title = (item.get("title") or "").strip()
        body = (item.get("body") or "").strip()
        if body:
            lines.append(f"- {title}: {body}")
    if not lines:
        return ""
    return (
        "Recent web search results, which may be more current than what you know:\n"
        + "\n".join(lines)
        + "\nUse them if they are relevant. Do not read out URLs."
    )
