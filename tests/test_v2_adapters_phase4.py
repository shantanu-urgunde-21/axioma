"""Isolated unit tests for Phase 4 peripheral adapters (vault, ingest, tutor)."""

import hashlib
import unittest
from pathlib import Path
from typing import List
from unittest.mock import patch

from PIL import Image, ImageDraw

from src.atlas.authority import AuthorityResolver, WikidataClient
from src.atlas.extractor import AtlasExtractor
from src.atlas.projections import AtlasProjections
from src.atlas.store import AtlasStore
from src.ingest.base import BaseOCRProvider
from src.ingest.dedup import deduplicate_slide_images
from src.ingest.pipeline import IngestionPipeline
from src.ingest.sanitizer import LaTeXSanitizer
from src.tutor.chunker import chunk_math_markdown
from src.tutor.engine import TutorEngine
from src.tutor.vector_store import LocalVectorStore, quote_lance_literal
from src.vault.reader import VaultReader
from tests.helpers import IsolatedTestCase


class _EmptyWikidata(WikidataClient):
    def search_entities(self, label: str, limit: int = 5):
        return []

    def get_entities(self, qids: List[str]):
        return {}


def _deterministic_embedder(texts: List[str]) -> List[List[float]]:
    """Lightweight deterministic 8-dim embedding for offline LanceDB tests."""
    vecs: List[List[float]] = []
    for text in texts:
        digest = hashlib.sha256(text.lower().encode("utf-8")).digest()
        raw = [float(b) / 255.0 for b in digest[:8]]
        # Bias dimension 0 for 'wronskian' so semantic queries cluster cleanly.
        if "wronskian" in text.lower():
            raw[0] += 2.0
        vecs.append(raw)
    return vecs


def _make_slide_image(lines: int) -> Image.Image:
    img = Image.new("RGB", (200, 150), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.rectangle([10, 10, 180, 30], fill=(20, 20, 20))
    for i in range(lines):
        y = 50 + i * 20
        draw.line([15, y, 160, y], fill=(30, 30, 30), width=3)
    return img


class TestPhase4VaultAndIngest(IsolatedTestCase):
    def test_vault_reader_courses_traversal_and_stale_detection(self):
        note_a = self.write_note(
            "Linear Algebra",
            "Lecture 1.md",
            '---\ntitle: Eigenvalues\ncourse: "Linear Algebra"\n---\nSee [[Spectral Theorem]].\n',
        )
        self.write_note("ODEs", ".hidden.md", "skip me")

        reader = VaultReader(self.vault_dir)
        self.assertEqual(reader.list_courses(), ["Linear Algebra", "ODEs"])
        notes = reader.list_notes()
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0].title, "Eigenvalues")

        with self.assertRaises(ValueError):
            reader.resolve_safe_path("../outside.md")

        meta, body = reader.read_note("Linear Algebra/Lecture 1.md")
        self.assertEqual(meta["title"], "Eigenvalues")
        self.assertEqual(reader.extract_wikilinks(body), ["Spectral Theorem"])

        store = AtlasStore()
        store.init_db()
        stale, deleted = reader.find_stale_and_deleted(store)
        self.assertEqual(len(stale), 1)
        self.assertEqual(deleted, [])

        # Index note, then verify stale list becomes empty; delete note, verify deleted_ids.
        resolver = AuthorityResolver(store, wikidata_client=_EmptyWikidata(), allow_network=False)
        extractor = AtlasExtractor(store, resolver=resolver)
        report = extractor.index_note(note_a, course="Linear Algebra", rel_path=notes[0].rel_path, use_llm=False)

        stale2, deleted2 = reader.find_stale_and_deleted(store)
        self.assertEqual(stale2, [])
        self.assertEqual(deleted2, [])

        note_a.unlink()
        stale3, deleted3 = reader.find_stale_and_deleted(store)
        self.assertEqual(stale3, [])
        self.assertEqual(deleted3, [report.note_id])

    def test_latex_sanitizer_and_slide_deduplication(self):
        raw = r"<|det|>Text \(x^2\) and \[ \int_0^1 f(x)\,dx \]<box>1,2</box>"
        cleaned = LaTeXSanitizer.sanitize(raw)
        self.assertNotIn("<|det|>", cleaned)
        self.assertNotIn("<box>", cleaned)
        self.assertIn("$x^2$", cleaned)
        self.assertIn("$$", cleaned)

        # Build 3 nearly identical solid/header slides, then 1 completely distinct checkerboard slide.
        s1 = _make_slide_image(0)
        s2 = _make_slide_image(0)
        s3 = _make_slide_image(0)
        distinct = Image.new("RGB", (200, 150), color=(255, 255, 255))
        d = ImageDraw.Draw(distinct)
        for y in range(0, 150, 25):
            for x in range(0, 200, 25):
                if ((x // 25) + (y // 25)) % 2 == 0:
                    d.rectangle([x, y, x + 24, y + 24], fill=(0, 0, 0))

        kept, dropped = deduplicate_slide_images([s1, s2, s3, distinct])
        self.assertEqual(dropped, [1, 2])
        self.assertEqual(len(kept), 2)

    def test_ingestion_pipeline_atomic_write_and_failure_preservation(self):
        class _FakeProvider(BaseOCRProvider):
            def __init__(self, fail_on_second: bool = False):
                self.fail_on_second = fail_on_second
                self.calls = 0

            def process_image(self, image):
                self.calls += 1
                if self.fail_on_second and self.calls == 2:
                    raise RuntimeError("simulated mid-OCR crash")
                return f"Transcribed page {self.calls}."

        fake_pdf = self.tmp_root / "lecture.pdf"
        fake_pdf.write_bytes(b"%PDF-1.4 dummy")
        pages = [
            _make_slide_image(0),
            Image.new("RGB", (200, 150), color=(0, 0, 0)),
        ]

        pipeline_ok = IngestionPipeline(ocr_provider=_FakeProvider(fail_on_second=False))
        with patch.object(IngestionPipeline, "pdf_to_images", return_value=pages):
            out = pipeline_ok.process_pdf(fake_pdf, "ODEs", dedup_slides=False)

        self.assertTrue(out.exists())
        original_content = out.read_text(encoding="utf-8")
        self.assertIn("Transcribed page 1.", original_content)
        self.assertIn("Transcribed page 2.", original_content)

        # Mid-run failure must NOT overwrite existing note and must remove .partial sidecar.
        pipeline_fail = IngestionPipeline(ocr_provider=_FakeProvider(fail_on_second=True))
        with patch.object(IngestionPipeline, "pdf_to_images", return_value=pages):
            with self.assertRaises(RuntimeError):
                pipeline_fail.process_pdf(fake_pdf, "ODEs", dedup_slides=False)

        self.assertEqual(out.read_text(encoding="utf-8"), original_content)
        self.assertFalse((out.parent / f".{out.name}.partial").exists())


class TestPhase4TutorAndVectorStore(IsolatedTestCase):
    def test_math_chunker_keeps_display_math_intact(self):
        math_block = "$$\n" + "\n".join(f"x_{i} = {i} + y_{i}" for i in range(40)) + "\n$$"
        content = f"# Integral Test\nIntro text.\n\n{math_block}\n\nConclusion text.\n"
        chunks = chunk_math_markdown(content, "Calculus", "L1.md", max_chunk_size=120)
        # Ensure the display math block was never split across two chunks.
        blocks_with_open = [c["text"] for c in chunks if "$$" in c["text"]]
        for chunk_text in blocks_with_open:
            self.assertEqual(chunk_text.count("$$") % 2, 0)

    def test_quote_lance_literal_and_escaped_vector_search(self):
        self.assertEqual(quote_lance_literal("Picard's ODEs"), "'Picard''s ODEs'")
        with self.assertRaises(ValueError):
            quote_lance_literal("bad\x00course")

        vs = LocalVectorStore(
            db_path=self.storage_dir / "lancedb",
            embedder=_deterministic_embedder,
        )
        chunks = [
            {
                "id": "n1_0",
                "text": "The Wronskian tests linear independence of ODE solutions.",
                "course": "Picard's ODEs",
                "source": "Picard's Lecture 1.md",
            },
            {
                "id": "n2_0",
                "text": "Spectral theorem decomposes symmetric matrices.",
                "course": "Linear Algebra",
                "source": "LA1.md",
            },
        ]
        self.assertEqual(vs.add_chunks(chunks), 2)
        # Idempotent re-add with single-quote source name must succeed without error.
        self.assertEqual(vs.add_chunks(chunks), 2)

        hits = vs.search_similar(
            "What is the Wronskian?", top_k=3, course="Picard's ODEs", query_type="hybrid"
        )
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["course"], "Picard's ODEs")

    def test_tutor_engine_combines_chunks_and_bounded_atlas_subgraph(self):
        store = AtlasStore()
        store.init_db()
        resolver = AuthorityResolver(store, wikidata_client=_EmptyWikidata(), allow_network=False)
        extractor = AtlasExtractor(store, resolver=resolver)

        note = self.write_note(
            "ODEs",
            "Wronskian.md",
            "## Theorem: Wronskian Criterion\n"
            "The Wronskian tests [[Linear Independence]] of solutions.\n",
        )
        extractor.index_note(note, course="ODEs", rel_path="ODEs/Wronskian.md", use_llm=False)

        vs = LocalVectorStore(
            db_path=self.storage_dir / "lancedb",
            embedder=_deterministic_embedder,
        )
        chunks = chunk_math_markdown(note.read_text(encoding="utf-8"), "ODEs", "Wronskian.md", min_chunk_size=10)
        vs.add_chunks(chunks)

        projections = AtlasProjections(store)
        tutor = TutorEngine(store, projections, vs)
        ctx = tutor.retrieve_context("Explain Wronskian Criterion", top_k=3, course="ODEs")

        self.assertTrue(len(ctx["cited_chunks"]) >= 1)
        self.assertTrue(len(ctx["cited_concepts"]) >= 1)
        self.assertIn("CONCEPT ATLAS SUBGRAPH", ctx["context_text"])


if __name__ == "__main__":
    unittest.main()
