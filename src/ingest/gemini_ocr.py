"""Google Gemini Vision OCR provider with batching and rate-limit retry."""

import io
import re
import time
from typing import List

from PIL import Image

from src.ingest.base import BaseOCRProvider
from src.ingest.sanitizer import LaTeXSanitizer
from src.llm.gemini import get_gemini_candidate_models, get_gemini_client
from src.log import log

MATH_OCR_SYSTEM_PROMPT = (
    "You are a mathematical OCR engine. Convert the page image into clean Markdown "
    "with accurate LaTeX notation ($...$ for inline, $$...$$ for display). "
    "Preserve headings, theorems, definitions, proofs, and equations. "
    "Output ONLY Markdown without meta-commentary."
)


class GeminiOCRProvider(BaseOCRProvider):
    """Gemini Vision OCR provider supporting single-page and 3-page batched calls."""

    def __init__(self) -> None:
        self.client = get_gemini_client()
        if self.client is None:
            raise RuntimeError("GEMINI_API_KEY is not configured for Gemini OCR.")
        self.candidate_models = get_gemini_candidate_models()

    def process_image(self, image: Image.Image) -> str:
        from google.genai import types

        buf = io.BytesIO()
        image.save(buf, format="PNG")
        img_bytes = buf.getvalue()

        last_exc: Exception | None = None
        for model in self.candidate_models:
            for _ in range(4):
                try:
                    response = self.client.models.generate_content(
                        model=model,
                        contents=[
                            types.Part.from_bytes(data=img_bytes, mime_type="image/png"),
                            MATH_OCR_SYSTEM_PROMPT,
                        ],
                    )
                    return LaTeXSanitizer.sanitize(response.text or "")
                except Exception as exc:
                    last_exc = exc
                    msg = str(exc)
                    if "429" in msg or "RESOURCE_EXHAUSTED" in msg:
                        m = re.search(r"retry in (\d+\.?\d*)s", msg)
                        time.sleep(int(float(m.group(1))) + 2 if m else 15)
                    else:
                        break
        raise RuntimeError(f"All Gemini OCR models failed: {last_exc}")

    def process_images_batch(
        self,
        images: List[Image.Image],
        *,
        batch_size: int = 3,
        delay_sec: float = 4.0,
    ) -> List[str]:
        from google.genai import types

        results: List[str] = []
        total = len(images)
        for i in range(0, total, batch_size):
            batch = images[i : i + batch_size]
            start = i + 1
            parts: list[object] = []
            for img in batch:
                buf = io.BytesIO()
                img.save(buf, format="PNG")
                parts.append(types.Part.from_bytes(data=buf.getvalue(), mime_type="image/png"))
            parts.append(
                f"Transcribe these {len(batch)} pages into clean Markdown with LaTeX "
                f"($...$ and $$...$$). Separate pages with <!-- Page {start} -->, etc."
            )

            succeeded = False
            for model in self.candidate_models:
                for _ in range(3):
                    try:
                        resp = self.client.models.generate_content(model=model, contents=parts)
                        results.append(LaTeXSanitizer.sanitize(resp.text or ""))
                        succeeded = True
                        break
                    except Exception as exc:
                        msg = str(exc)
                        if "429" in msg or "RESOURCE_EXHAUSTED" in msg:
                            m = re.search(r"retry in (\d+\.?\d*)s", msg)
                            time.sleep(int(float(m.group(1))) + 2 if m else 20)
                        else:
                            break
                if succeeded:
                    break

            if not succeeded:
                for page_num, img in enumerate(batch, start=start):
                    results.append(f"<!-- Page {page_num} -->\n{self.process_image(img)}")

            if i + batch_size < total and delay_sec > 0:
                log.info(f"Gemini OCR pacing: sleeping {delay_sec}s before next batch.")
                time.sleep(delay_sec)
        return results
