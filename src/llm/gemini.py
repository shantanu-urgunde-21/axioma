"""Lazy Google Gemini SDK client factory."""

from typing import List, Optional

from src.config import get_settings


def get_gemini_client():
    """Returns a configured `google.genai.Client` or None when no API key is set."""
    settings = get_settings()
    if not settings.gemini_api_key.strip():
        return None
    from google import genai

    return genai.Client(api_key=settings.gemini_api_key)


def get_gemini_candidate_models() -> List[str]:
    """Returns deduplicated Gemini candidate models starting with configured default."""
    settings = get_settings()
    candidates = [
        settings.gemini_model,
        "gemini-flash-latest",
        "gemini-flash-lite-latest",
    ]
    seen: set[str] = set()
    ordered: List[str] = []
    for name in candidates:
        clean = name.strip()
        if clean and clean not in seen:
            seen.add(clean)
            ordered.append(clean)
    return ordered
