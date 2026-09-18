"""Isolated unit tests for Phase 5 headless API v1, background jobs, export, and CLI."""

import hashlib
import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import List

from click.testing import CliRunner
from fastapi.testclient import TestClient

from src.api.app import create_app
from src.atlas.authority import AuthorityResolver, WikidataClient
from src.atlas.extractor import AtlasExtractor
from src.atlas.projections import AtlasProjections
from src.atlas.store import AtlasStore
from src.cli import main as cli_main
from src.export import export_static_bundle
from src.tutor.chunker import chunk_math_markdown
from src.tutor.engine import TutorEngine
from src.tutor.vector_store import LocalVectorStore
from src.vault.reader import VaultReader
from tests.helpers import IsolatedTestCase

REPO_ROOT = Path(__file__).resolve().parent.parent


class _EmptyWikidata(WikidataClient):
    def search_entities(self, label: str, limit: int = 5):
        return []

    def get_entities(self, qids: List[str]):
        return {}


def _deterministic_embedder(texts: List[str]) -> List[List[float]]:
    vecs: List[List[float]] = []
    for text in texts:
        digest = hashlib.sha256(text.lower().encode("utf-8")).digest()
        raw = [float(b) / 255.0 for b in digest[:8]]
        if "wronskian" in text.lower():
            raw[0] += 2.0
        vecs.append(raw)
    return vecs


class TestPhase5ApiAndExport(IsolatedTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.store = AtlasStore()
        self.store.init_db()
        self.projections = AtlasProjections(self.store)
        self.vault = VaultReader(self.vault_dir)
        self.resolver = AuthorityResolver(
            self.store, wikidata_client=_EmptyWikidata(), allow_network=False
        )
        self.extractor = AtlasExtractor(self.store, resolver=self.resolver)
        self.vector_store = LocalVectorStore(
            db_path=self.storage_dir / "lancedb",
            embedder=_deterministic_embedder,
        )
        self.tutor = TutorEngine(self.store, self.projections, self.vector_store)

        note = self.write_note(
            "ODEs",
            "Lecture 1.md",
            "## Theorem: Wronskian Criterion\n"
            "The Wronskian tests [[Linear Independence]] of solutions.\n",
        )
        self.extractor.index_note(
            note, course="ODEs", rel_path="ODEs/Lecture 1.md", use_llm=False
        )
        chunks = chunk_math_markdown(
            note.read_text(encoding="utf-8"), "ODEs", "Lecture 1.md", min_chunk_size=10
        )
        self.vector_store.add_chunks(chunks)

    def test_api_v1_endpoints_and_static_export_parity(self):
        app = create_app(
            store=self.store,
            projections=self.projections,
            vault_reader=self.vault,
            vector_store=self.vector_store,
            extractor=self.extractor,
            tutor_engine=self.tutor,
        )
        with TestClient(app) as client:
            # Atlas graph + concept detail + neighborhood + health
            g_resp = client.get("/api/v1/atlas/graph?projection=all")
            self.assertEqual(g_resp.status_code, 200)
            graph_data = g_resp.json()
            self.assertEqual(graph_data["stats"]["nodes"], 2)
            self.assertEqual(graph_data["stats"]["edges"], 1)

            cid = graph_data["nodes"][0]["id"]
            c_resp = client.get(f"/api/v1/atlas/concepts/{cid}")
            self.assertEqual(c_resp.status_code, 200)
            self.assertEqual(c_resp.json()["concept"]["id"], cid)

            n_resp = client.get(f"/api/v1/atlas/neighborhood?seeds={cid}&hops=1")
            self.assertEqual(n_resp.status_code, 200)
            self.assertEqual(n_resp.json()["stats"]["nodes"], 2)

            h_resp = client.get("/api/v1/atlas/health")
            self.assertEqual(h_resp.status_code, 200)
            self.assertTrue(h_resp.json()["is_dag"]["prereq"])

            # Vault endpoints + traversal guard
            courses_resp = client.get("/api/v1/vault/courses")
            self.assertEqual(courses_resp.status_code, 200)
            self.assertEqual(courses_resp.json()["courses"], [{"name": "ODEs", "note_count": 1}])

            note_resp = client.get("/api/v1/vault/note", params={"rel_path": "ODEs/Lecture 1.md"})
            self.assertEqual(note_resp.status_code, 200)
            self.assertIn("Wronskian", note_resp.json()["content"])

            bad_resp = client.get("/api/v1/vault/note", params={"rel_path": "../secret.txt"})
            self.assertEqual(bad_resp.status_code, 403)

            # Tutor query endpoint (offline fallback returns retrieved context)
            q_resp = client.post(
                "/api/v1/tutor/query",
                json={"prompt": "Explain Wronskian Criterion", "course": "ODEs"},
            )
            self.assertEqual(q_resp.status_code, 200)
            self.assertIn("cited_concepts", q_resp.json())

            # Static export matches /api/v1/* payloads
            out_dir = self.tmp_root / "dist_static"
            export_static_bundle(
                out_dir,
                store=self.store,
                projections=self.projections,
                vault_reader=self.vault,
            )
            exported_graph = json.loads(
                (out_dir / "data/atlas/graph_all.json").read_text(encoding="utf-8")
            )
            exported_courses = json.loads(
                (out_dir / "data/vault/courses.json").read_text(encoding="utf-8")
            )
            self.assertEqual(exported_graph, graph_data)
            self.assertEqual(exported_courses, courses_resp.json())

    def test_concurrent_graph_read_stays_fast_during_ingest_job(self):
        gate = threading.Event()
        vault_dir = self.vault_dir

        class _SlowPipeline:
            def process_pdf(self, pdf_path, course_name, **_kwargs):
                gate.wait(timeout=2.0)
                out = vault_dir / course_name / "Ingested.md"
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text("# Ingested\nContent.\n", encoding="utf-8")
                return out

        app = create_app(
            store=self.store,
            projections=self.projections,
            vault_reader=self.vault,
            vector_store=self.vector_store,
            extractor=self.extractor,
            tutor_engine=self.tutor,
            pipeline_factory=lambda _mode: _SlowPipeline(),
        )
        with TestClient(app) as client:
            post_resp = client.post(
                "/api/v1/ingest/jobs",
                files={"file": ("notes.pdf", b"%PDF-1.4 dummy", "application/pdf")},
                data={"course": "ODEs", "auto_index": "false"},
            )
            self.assertEqual(post_resp.status_code, 202)
            job_id = post_resp.json()["job_id"]

            t0 = time.perf_counter()
            graph_resp = client.get("/api/v1/atlas/graph")
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            self.assertEqual(graph_resp.status_code, 200)
            self.assertLess(elapsed_ms, 50.0)

            gate.set()
            for _ in range(40):
                st = client.get(f"/api/v1/ingest/jobs/{job_id}").json()
                if st["status"] == "completed":
                    break
                time.sleep(0.02)
            self.assertEqual(st["status"], "completed")
            self.assertEqual(st["result"]["course"], "ODEs")


class TestPhase5Cli(IsolatedTestCase):
    def test_cli_help_fast_startup_and_json_contract(self):
        # 1. Verify --help does not import heavy libraries and runs fast.
        t0 = time.perf_counter()
        proc = subprocess.run(
            [sys.executable, "-m", "src.cli", "--help"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)
        self.assertIn("atlas", proc.stdout)
        self.assertLess(elapsed_ms, 1000.0)  # generous Windows subprocess ceiling

        # 2. Exercise --json verbs against IsolatedTestCase temp storage.
        note = self.write_note(
            "Linear Algebra",
            "L1.md",
            "## Theorem: Spectral Theorem\nUses [[Eigenvalue]].\n",
        )
        runner = CliRunner()

        for args in (
            ["atlas", "index", "--no-llm", "--json"],
            ["atlas", "preview", "--note", str(note), "--course", "Linear Algebra", "--json"],
            ["atlas", "stats", "--json"],
            ["atlas", "health", "--json"],
            ["review", "list", "--json"],
            ["authority", "stats", "--json"],
            ["export-static", "--out", str(self.tmp_root / "cli_dist"), "--json"],
        ):
            res = runner.invoke(cli_main, args)
            self.assertEqual(res.exit_code, 0, msg=f"{args}: {res.output}")
            parsed = json.loads(res.stdout)
            self.assertEqual(parsed["status"], "success", msg=f"{args}: {parsed}")


if __name__ == "__main__":
    unittest.main()
