"""Shared Gemini -> Ollama fallback ladder with narrow exception handling."""

from typing import Callable, Optional, Sequence, Tuple, TypeVar

from pydantic import ValidationError

from src.llm.gemini import get_gemini_candidate_models, get_gemini_client
from src.llm.ollama import get_ollama_client
from src.log import log

T = TypeVar("T")

DEFAULT_OLLAMA_MODELS: Tuple[str, ...] = ("llama3.2", "qwen2.5:3b", "phi3:mini")


def _provider_exceptions() -> tuple[type[BaseException], ...]:
    base: list[type[BaseException]] = [
        RuntimeError,
        ValueError,
        TimeoutError,
        ConnectionError,
        OSError,
        ValidationError,
    ]
    try:
        from google.genai.errors import APIError

        base.append(APIError)
    except ImportError:
        pass
    try:
        import requests

        base.append(requests.RequestException)
    except ImportError:
        pass
    return tuple(base)


def with_gemini_then_ollama(
    try_gemini: Callable[[object, str], T],
    try_ollama: Callable[[str], Optional[T]],
    ollama_models: Sequence[str] = DEFAULT_OLLAMA_MODELS,
) -> Tuple[Optional[T], str]:
    """Tries candidate Gemini models, then local Ollama models, returning `(result, method)`."""
    caught = _provider_exceptions()
    client = get_gemini_client()
    if client is not None:
        for model_name in get_gemini_candidate_models():
            try:
                return try_gemini(client, model_name), "gemini"
            except caught as exc:
                log.warning(f"Gemini ({model_name}) failed ({exc}); trying next candidate.")

    ollama = get_ollama_client()
    if ollama.is_available():
        for model in ollama_models:
            if not ollama.has_model(model):
                continue
            try:
                result = try_ollama(model)
            except caught as exc:
                log.warning(f"Ollama ({model}) failed ({exc}); trying next candidate.")
                continue
            if result is not None:
                return result, "ollama"

    return None, "none"
