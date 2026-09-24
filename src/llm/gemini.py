"""Lazy Google Gemini SDK client factory and model runner."""

from typing import Any, Callable, List, Optional, Tuple, TypeVar

from src.config import get_settings
from src.log import log

T = TypeVar("T")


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


def call_gemini_models(
    try_gemini: Callable[[Any, str], Optional[T]],
) -> Tuple[Optional[T], str]:
    """Tries configured Gemini candidate models, returning `(result, method)`."""
    client = get_gemini_client()
    if client is None:
        return None, "none"
    for model_name in get_gemini_candidate_models():
        try:
            result = try_gemini(client, model_name)
        except Exception as exc:
            log.warning(f"Gemini ({model_name}) failed ({exc}); trying next candidate.")
            continue
        if result is not None:
            return result, "gemini"
    return None, "none"
