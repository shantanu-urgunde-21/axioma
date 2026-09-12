"""Lazy Ollama HTTP client supporting text chat, vision chat, and health checks."""

import base64
import io
from typing import Any, Dict, Optional

import requests

from src.config import get_settings
from src.log import log


class OllamaClient:
    """HTTP client for local Ollama text and vision models."""

    def __init__(self, host: Optional[str] = None) -> None:
        resolved = host if host is not None else get_settings().ollama_base_url
        self.host = resolved.rstrip("/")

    def is_available(self, timeout: float = 2.0) -> bool:
        try:
            resp = requests.get(f"{self.host}/api/tags", timeout=timeout)
            return resp.status_code == 200
        except requests.RequestException:
            return False

    def list_models(self, timeout: float = 2.0) -> list[str]:
        try:
            resp = requests.get(f"{self.host}/api/tags", timeout=timeout)
            if resp.status_code != 200:
                return []
            return [str(m.get("name", "")) for m in resp.json().get("models", [])]
        except (requests.RequestException, ValueError):
            return []

    def has_model(self, model_name: str, timeout: float = 2.0) -> bool:
        return any(model_name in name for name in self.list_models(timeout=timeout))

    def chat(
        self,
        prompt: str,
        model: str = "llama3.2",
        temperature: float = 0.1,
        max_tokens: int = 4096,
        timeout: int = 120,
        response_format: Optional[str] = None,
    ) -> Optional[str]:
        payload: Dict[str, Any] = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "options": {"temperature": temperature, "num_predict": max_tokens},
            "stream": False,
        }
        if response_format == "json":
            payload["format"] = "json"
        try:
            resp = requests.post(f"{self.host}/api/chat", json=payload, timeout=timeout)
            resp.raise_for_status()
            return str(resp.json().get("message", {}).get("content", "")).strip()
        except (requests.RequestException, ValueError) as exc:
            log.warning(f"Ollama text chat failed (model={model}): {exc}")
            return None

    def vision_chat(
        self,
        prompt: str,
        image: Any,
        model: str = "qwen2.5vl:3b",
        temperature: float = 0.1,
        max_tokens: int = 1024,
        max_dim: int = 1024,
        timeout: int = 300,
    ) -> Optional[str]:
        img_b64 = self._pil_to_base64(image, max_dim)
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": prompt, "images": [img_b64]}],
            "options": {
                "num_gpu": 99,
                "main_gpu": 0,
                "temperature": temperature,
                "num_predict": max_tokens,
            },
            "stream": False,
        }
        try:
            resp = requests.post(f"{self.host}/api/chat", json=payload, timeout=timeout)
            resp.raise_for_status()
            return str(resp.json().get("message", {}).get("content", "")).strip()
        except (requests.RequestException, ValueError) as exc:
            log.error(f"Ollama vision chat failed (model={model}): {exc}")
            return None

    @staticmethod
    def _pil_to_base64(image: Any, max_dim: int = 1024) -> str:
        from PIL import Image

        img_copy = image.copy()
        img_copy.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        img_copy.save(buf, format="JPEG", quality=90)
        return base64.b64encode(buf.getvalue()).decode("utf-8")


def get_ollama_client() -> OllamaClient:
    """Constructs an OllamaClient bound to the active settings host."""
    return OllamaClient(host=get_settings().ollama_base_url)
