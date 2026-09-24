"""Isolated unit tests for Phase 6 archival UI serving."""

from typing import List

from fastapi.testclient import TestClient

from src.api.app import create_app
from src.atlas.authority import AuthorityResolver, WikidataClient
from src.atlas.extractor import AtlasExtractor
from src.atlas.projections import AtlasProjections
from src.atlas.store import AtlasStore
from src.tutor.engine import TutorEngine
from src.tutor.vector_store import LocalVectorStore
from tests.helpers import IsolatedTestCase


class _EmptyWikidata(WikidataClient):
    def search_entities(self, label: str, limit: int = 5):
        return []

    def get_entities(self, qids: List[str]):
        return {}


class TestPhase6Ui(IsolatedTestCase):
    def test_live_server_serves_ui_assets(self):
        store = AtlasStore()
        store.init_db()
        projections = AtlasProjections(store)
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
            vector_store=vs,
            extractor=extractor,
            tutor_engine=tutor,
        )
        with TestClient(app) as client:
            home = client.get("/")
            self.assertEqual(home.status_code, 200)
            self.assertIn('id="vis-graph-canvas"', home.text)
            self.assertNotIn("aurora", home.text.lower())

            css = client.get("/static/style.css")
            self.assertEqual(css.status_code, 200)
            self.assertIn("#f6f0e2", css.text)
            self.assertNotIn("backdrop-filter", css.text)

            js = client.get("/static/app.js")
            self.assertEqual(js.status_code, 200)
            self.assertIn("renderGraph", js.text)
