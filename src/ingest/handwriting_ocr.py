"""Local Ollama VLM handwriting OCR provider with notebook ruling-line removal."""

from PIL import Image

from src.ingest.base import BaseOCRProvider
from src.ingest.sanitizer import LaTeXSanitizer
from src.llm.ollama import get_ollama_client


def preprocess_handwriting(image: Image.Image) -> Image.Image:
    """Removes blue/cyan notebook ruling lines via Red-channel CLAHE sharpening."""
    import cv2
    import numpy as np

    cv_img = cv2.cvtColor(np.array(image.convert("RGB")), cv2.COLOR_RGB2BGR)
    _, _, red = cv2.split(cv_img)
    clahe = cv2.createCLAHE(clipLimit=1.5, tileGridSize=(8, 8))
    enhanced = clahe.apply(red)
    rgb = cv2.cvtColor(enhanced, cv2.COLOR_GRAY2RGB)
    return Image.fromarray(rgb)


class HandwritingOCRProvider(BaseOCRProvider):
    """Local offline VLM OCR provider backed by Ollama (`qwen2.5vl:3b`)."""

    def __init__(self, model_name: str = "qwen2.5vl:3b") -> None:
        self.model_name = model_name
        self.ollama = get_ollama_client()

    def process_image(self, image: Image.Image) -> str:
        prepared = preprocess_handwriting(image)
        prompt = (
            "Transcribe this handwritten STEM lecture note page into Markdown with "
            "clean LaTeX ($...$ and $$...$$). Preserve headings, equations, and proofs."
        )
        raw = self.ollama.vision_chat(
            prompt=prompt,
            image=prepared,
            model=self.model_name,
        )
        if not raw:
            raise RuntimeError(f"Ollama vision model '{self.model_name}' returned empty output.")
        return LaTeXSanitizer.sanitize(raw)
