"""Isolated unit tests for Phase 6 botanical UI serving and static bundle export."""

from pathlib import Path
from typing import List

from fastapi.testclient import TestClient

from src.api.app import create_app
from src.atlas.authority import AuthorityResolver, WikidataClient
from src.atlas.extractor import AtlasExtractor
from src.atlas.projections import AtlasProjections
from src.atlas.store import AtlasStore
from src.export import export_static_bundle
from src.tutor.engine import TutorEngine
from src.tutor.vector_store import LocalVectorStore
from src.vault.reader import VaultReader
from tests.helpers import IsolatedTestCase


class _EmptyWikidata(WikidataClient):
    def search_entities(self, label: str, limit: int = 5):
        return []

    def get_entities(self, qids: List[str]):
        return {}


class TestPhase6BotanicalUi(IsolatedTestCase):
    def test_live_server_and_static_export_serve_botanical_ui(self):
        store = AtlasStore()
        store.init_db()
        projections = AtlasProjections(store)
        vault = VaultReader(self.vault_dir)
        resolver = AuthorityResolver(
            store, wikidata_client=_EmptyWikidata(), allow_network=False
        )
        extractor = AtlasExtractor(store, resolver=resolver)
        vs = LocalVectorStore(
            db_path=self.storage_dir / "lancedb",
            embedder=lambda texts: [[0.1] * 8 for _ in texts],
        )
        tutor = TutorEngine(store, projections, vs)

        app = create_app(
            store=store,
            projections=projections,
            vault_reader=vault,
            vector_store=vs,
            extractor=extractor,
            tutor_engine=tutor,
        )
        with TestClient(app) as client:
            home = client.get("/")
            self.assertEqual(home.status_code, 200)
            self.assertIn('<meta name="build-mode" content="live">', home.text)
            self.assertIn('id="atlas-svg"', home.text)
            self.assertNotIn("aurora", home.text.lower())

            css = client.get("/static/style.css")
            self.assertEqual(css.status_code, 200)
            self.assertIn("#f6f0e2", css.text)
            self.assertNotIn("backdrop-filter", css.text)

            js = client.get("/static/app.js")
            self.assertEqual(js.status_code, 200)
            self.assertIn("renderBotanicalPlate", js.text)

        out_dir = self.tmp_root / "dist_static"
        export_static_bundle(
            out_dir, store=store, projections=projections, vault_reader=vault
        )
        exported_html = (out_dir / "index.html").read_text(encoding="utf-8")
        self.assertIn('<meta name="build-mode" content="static">', exported_html)
        self.assertIn('href="./style.css"', exported_html)
        self.assertIn('src="./app.js"', exported_html)
        self.assertTrue((out_dir / "style.css").exists())
        self.assertTrue((out_dir / "app.js").exists())
