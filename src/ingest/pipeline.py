"""Atomic PDF-to-Markdown ingestion pipeline with slide deduplication."""

import os
from pathlib import Path
from typing import Callable, List, Optional

from PIL import Image

from src.config import get_settings
from src.ingest.base import BaseOCRProvider
from src.ingest.dedup import deduplicate_slide_images
from src.log import log


class IngestionPipeline:
    """Renders PDF pages, deduplicates progressive slides, runs OCR, and writes atomically."""

    def __init__(self, ocr_provider: Optional[BaseOCRProvider] = None) -> None:
        self._ocr_provider = ocr_provider

    @property
    def ocr_provider(self) -> BaseOCRProvider:
        if self._ocr_provider is not None:
            return self._ocr_provider
        mode = get_settings().ocr_provider.lower()
        if mode == "handwriting":
            from src.ingest.handwriting_ocr import HandwritingOCRProvider

            self._ocr_provider = HandwritingOCRProvider()
        else:
            from src.ingest.gemini_ocr import GeminiOCRProvider

            self._ocr_provider = GeminiOCRProvider()
        return self._ocr_provider

    @staticmethod
    def pdf_to_images(pdf_path: Path, *, dpi: int = 200) -> List[Image.Image]:
        import fitz

        doc = fitz.open(pdf_path)
        zoom = dpi / 72.0
        mat = fitz.Matrix(zoom, zoom)
        images: List[Image.Image] = []
        try:
            for page in doc:
                pix = page.get_pixmap(matrix=mat)
                images.append(Image.frombytes("RGB", [pix.width, pix.height], pix.samples))
        finally:
            doc.close()
        return images

    def process_pdf(
        self,
        pdf_path: str | Path,
        course_name: str,
        *,
        output_filename: Optional[str] = None,
        dpi: int = 200,
        dedup_slides: bool = True,
        progress_cb: Optional[Callable[[int, int, str], None]] = None,
    ) -> Path:
        """Converts `pdf_path` into a vault Markdown note via an atomic `.partial` sidecar."""
        src = Path(pdf_path).resolve()
        if not src.exists():
            raise FileNotFoundError(f"PDF file not found: {src}")

        vault_root = get_settings().vault_path
        course_dir = vault_root / course_name
        course_dir.mkdir(parents=True, exist_ok=True)

        filename = output_filename or f"{src.stem}.md"
        if not filename.endswith(".md"):
            filename += ".md"
        target_path = course_dir / filename
        work_path = course_dir / f".{filename}.partial"

        header = (
            "---\n"
            f'course: "{course_name}"\n'
            f'source_file: "{src.name}"\n'
            "---\n\n"
            f"# {src.stem}\n\n"
        )

        images = self.pdf_to_images(src, dpi=dpi)
        if dedup_slides and len(images) > 1:
            images, dropped = deduplicate_slide_images(images)
            if dropped:
                log.info(
                    f"Slide dedup dropped {len(dropped)} near-duplicate page(s) from {src.name}: {dropped}"
                )

        provider = self.ocr_provider
        total = len(images)
        work_path.write_text(header, encoding="utf-8")

        try:
            with work_path.open("a", encoding="utf-8") as handle:
                if hasattr(provider, "process_images_batch"):
                    chunks = provider.process_images_batch(images)
                    for idx, chunk in enumerate(chunks, start=1):
                        handle.write(chunk.strip() + "\n\n")
                        handle.flush()
                        if progress_cb:
                            progress_cb(idx, len(chunks), "ocr_batch")
                else:
                    for idx, img in enumerate(images, start=1):
                        page_md = provider.process_image(img)
                        handle.write(f"<!-- Page {idx} -->\n{page_md.strip()}\n\n")
                        handle.flush()
                        if progress_cb:
                            progress_cb(idx, total, "ocr_page")

            os.replace(work_path, target_path)
            log.info(f"Ingested {src.name} -> {target_path}")
            return target_path
        except Exception:
            if work_path.exists():
                try:
                    work_path.unlink()
                except OSError:
                    pass
            raise
