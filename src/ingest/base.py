"""Abstract OCR provider interface."""

from abc import ABC, abstractmethod
from typing import Any


class BaseOCRProvider(ABC):
    """Base contract for page-image OCR providers."""

    @abstractmethod
    def process_image(self, image: Any) -> str:
        """Converts one rendered PIL page image into sanitized Markdown + LaTeX."""
