"""Isolated unit tests verifying Phase 3 extraction, signatures, DAG guards, and health."""

import unittest
from typing import Any, Dict, List, Tuple

from src.atlas.authority import AuthorityResolver, WikidataClient
from src.atlas.extractor import AtlasExtractor, split_note_sections
from src.atlas.health import compute_health
from src.atlas.projections import AtlasProjections
from src.atlas.schema import ConceptDraft, ConceptKind, EdgeDraft, StatementRole
from src.atlas.store import AtlasStore
from tests.helpers import IsolatedTestCase


class _EmptyWikidata(WikidataClient):
    def search_entities(self, label: str, limit: int = 5) -> List[Dict[str, Any]]:
        return []

    def get_entities(self, qids: List[str]) -> Dict[str, Dict[str, Any]]:
        return {}


class FakeExtractionBackend:
    """Scriptable offline Pass-1 / Pass-2 backend recording Pass-2 type dictionaries."""

    def __init__(
        self,
        *,
        concepts_by_text: List[ConceptDraft] | None = None,
        edges_fn=None,
    ) -> None:
        self.concepts_by_text = concepts_by_text or []
        self.edges_fn = edges_fn
        self.recorded_node_dicts: List[Dict[str, Dict[str, Any]]] = []

    def extract_concepts(self, text: str) -> Tuple[List[ConceptDraft], str]:
        return list(self.concepts_by_text), "gemini"

    def extract_relations(
        self,
        text: str,
        node_dict: Dict[str, Dict[str, Any]],
        new_ids: List[str],
        existing_ids: List[str],
    ) -> Tuple[List[EdgeDraft], str]:
        self.recorded_node_dicts.append(dict(node_dict))
        if self.edges_fn is not None:
            return self.edges_fn(text, node_dict, new_ids, existing_ids), "gemini"
        return [], "gemini"


class TestPhase3Sectioning(unittest.TestCase):
    def test_split_note_sections_ignores_headings_inside_display_math(self):
        note = (
            "---\ntitle: Test\n---\n"
            "# Section One\n"
            "Intro paragraph.\n"
            "$$\n# Not a heading\nx = 1\n$$\n"
            "## Section Two\n"
            "Second body.\n"
        )
        secs = split_note_sections(note, "n1")
        self.assertEqual(len(secs), 2)
        self.assertEqual(secs[0].heading, "Section One")
        self.assertIn("# Not a heading", secs[0].text)
        self.assertEqual(secs[1].heading, "Section Two")


class TestPhase3ExtractorAndProjections(IsolatedTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.store = AtlasStore()
        self.store.init_db()
        self.resolver = AuthorityResolver(
            self.store, wikidata_client=_EmptyWikidata(), allow_network=False
        )
        self.projections = AtlasProjections(self.store)

    def test_pass2_receives_all_pass1_node_types_and_enforces_signatures(self):
        concepts = [
            ConceptDraft(
                name="Picard's Theorem",
                kind=ConceptKind.STATEMENT,
                role=StatementRole.THEOREM,
                description="Existence and uniqueness of ODE solutions.",
            ),
            ConceptDraft(
                name="Lipschitz Definition",
                kind=ConceptKind.DEFINITION,
                description="Bounded difference quotient condition.",
            ),
            ConceptDraft(
                name="Picard Iteration Proof",
                kind=ConceptKind.PROOF,
                description="Contraction mapping proof of Picard's theorem.",
            ),
        ]

        def emit_edges(_text, node_dict, _new_ids, _existing_ids):
            return [
                # Invalid signature: Statement PROVED_BY Definition (must be dropped)
                EdgeDraft(
                    source="Picard's Theorem",
                    target="Lipschitz Definition",
                    relation="PROVED_BY",
                    quote="bad signature",
                ),
                # Valid signature via PROVES inverse -> canonicalized to PROVED_BY
                EdgeDraft(
                    source="Picard Iteration Proof",
                    target="Picard's Theorem",
                    relation="PROVES",
                    quote="Contraction proof establishes Picard's theorem.",
                ),
                # Generic DEPENDS_ON with iff/characterizes quote -> upgraded to CHARACTERIZES?
                # No, Statement -> Definition CHARACTERIZES is valid; test quote upgrade:
                EdgeDraft(
                    source="Picard's Theorem",
                    target="Lipschitz Definition",
                    relation="DEPENDS_ON",
                    quote="Picard's Theorem characterizes the Lipschitz Definition condition.",
                ),
            ]

        backend = FakeExtractionBackend(concepts_by_text=concepts, edges_fn=emit_edges)
        extractor = AtlasExtractor(self.store, resolver=self.resolver, backend=backend)
        note = self.write_note("ODEs", "Lecture 1.md", "# Picard\nTheorem body.\n")

        report = extractor.index_note(note, course="ODEs", use_llm=True)
        self.assertEqual(report.concepts_resolved, 3)
        self.assertEqual(report.rejected_signatures, 1)
        self.assertEqual(report.upgrades, 1)
        self.assertEqual(report.edges_written, 2)

        # Verify Pass 2 received ALL 3 Pass-1 nodes with exact kind & role.
        self.assertEqual(len(backend.recorded_node_dicts), 1)
        passed_dict = backend.recorded_node_dicts[0]
        self.assertEqual(len(passed_dict), 3)
        roles_seen = {v["label"]: (v["kind"], v["role"]) for v in passed_dict.values()}
        self.assertEqual(roles_seen["Picard's Theorem"], ("Statement", "Theorem"))
        self.assertEqual(roles_seen["Lipschitz Definition"], ("Definition", None))
        self.assertEqual(roles_seen["Picard Iteration Proof"], ("Proof", None))

        # PROVED_BY in prereq, CHARACTERIZES in equiv.
        self.assertEqual(self.projections.prereq_graph().number_of_edges(), 1)
        self.assertEqual(self.projections.equiv_graph().number_of_edges(), 1)

    def test_projection_scoped_dag_guard_prevents_2cycles_and_quarantines_multihop(self):
        # Build A -> B -> C in prereq, then attempt C -> A (3-hop cycle) + EQUIVALENT_TO(A, C).
        concepts = [
            ConceptDraft(name="Node Alpha", kind=ConceptKind.STATEMENT, role=StatementRole.THEOREM),
            ConceptDraft(name="Node Beta", kind=ConceptKind.STATEMENT, role=StatementRole.LEMMA),
            ConceptDraft(name="Node Gamma", kind=ConceptKind.STATEMENT, role=StatementRole.PROPOSITION),
        ]

        def emit_edges(_text, _node_dict, _new_ids, _existing_ids):
            return [
                EdgeDraft(source="Node Alpha", target="Node Beta", relation="DEPENDS_ON", quote="A->B"),
                EdgeDraft(source="Node Beta", target="Node Gamma", relation="USES_IN_PROOF", quote="B->C"),
                # Multi-hop cycle closer (must be quarantined, NOT written to prereq)
                EdgeDraft(source="Node Gamma", target="Node Alpha", relation="DEPENDS_ON", quote="C->A cycle"),
                # Symmetric equivalence in equiv family (must be accepted alongside prereq DAG!)
                EdgeDraft(source="Node Gamma", target="Node Alpha", relation="EQUIVALENT_TO", quote="A iff C"),
            ]

        backend = FakeExtractionBackend(concepts_by_text=concepts, edges_fn=emit_edges)
        extractor = AtlasExtractor(self.store, resolver=self.resolver, backend=backend)
        note = self.write_note("Analysis", "Cycle Test.md", "# Test\nBody.\n")
        report = extractor.index_note(note, course="Analysis", use_llm=True)

        self.assertEqual(report.cycles_quarantined, 1)
        self.assertEqual(report.edges_written, 3)

        health = compute_health(self.store, self.projections)
        self.assertTrue(health["is_dag"]["prereq"])
        self.assertTrue(health["is_dag"]["spec"])
        self.assertEqual(health["cycles"]["prereq"], 0)
        self.assertEqual(health["equivalence_clusters"], 1)

        conflicts = self.store.list_reviews(status="open", kind="cycle_conflict")
        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0]["payload"]["reason"], "multihop_cycle")

    def test_2cycle_specificity_resolution_and_mutual_equivalence(self):
        # Note 1 writes weak edge A -[DEPENDS_ON]-> B.
        b1 = FakeExtractionBackend(
            concepts_by_text=[
                ConceptDraft(name="Theorem One", kind=ConceptKind.STATEMENT, role=StatementRole.THEOREM),
                ConceptDraft(name="Theorem Two", kind=ConceptKind.STATEMENT, role=StatementRole.THEOREM),
            ],
            edges_fn=lambda *_: [
                EdgeDraft(source="Theorem One", target="Theorem Two", relation="DEPENDS_ON", quote="weak"),
            ],
        )
        ex1 = AtlasExtractor(self.store, resolver=self.resolver, backend=b1)
        n1 = self.write_note("ODEs", "N1.md", "# T1\nBody.\n")
        ex1.index_note(n1, course="ODEs", use_llm=True)

        # Note 2 writes stronger reverse edge B -[USES_IN_PROOF]-> A -> replaces weak edge!
        b2 = FakeExtractionBackend(
            concepts_by_text=[
                ConceptDraft(name="Theorem One", kind=ConceptKind.STATEMENT, role=StatementRole.THEOREM),
                ConceptDraft(name="Theorem Two", kind=ConceptKind.STATEMENT, role=StatementRole.THEOREM),
            ],
            edges_fn=lambda *_: [
                EdgeDraft(source="Theorem Two", target="Theorem One", relation="USES_IN_PROOF", quote="stronger"),
            ],
        )
        ex2 = AtlasExtractor(self.store, resolver=self.resolver, backend=b2)
        n2 = self.write_note("ODEs", "N2.md", "# T2\nBody.\n")
        r2 = ex2.index_note(n2, course="ODEs", use_llm=True)

        self.assertEqual(r2.cycles_resolved, 1)
        g_prereq = self.projections.prereq_graph()
        self.assertEqual(g_prereq.number_of_edges(), 1)
        edge_data = next(iter(g_prereq.edges(data=True)))[2]
        self.assertEqual(edge_data["relation"], "USES_IN_PROOF")

    def test_reindexing_edited_note_cascades_and_sweeps_orphans(self):
        note = self.write_note(
            "Linear Algebra",
            "Note1.md",
            "\\begin{theorem}[Spectral Theorem]\nSymmetric matrices diagonalize.\n\\end{theorem}\n"
            "See [[Orthogonal Matrix]].\n",
        )
        extractor = AtlasExtractor(self.store, resolver=self.resolver)
        r1 = extractor.index_note(note, course="Linear Algebra", use_llm=False)
        self.assertEqual(r1.concepts_resolved, 2)
        self.assertEqual(r1.edges_written, 1)
        self.assertEqual(self.store.stats()["concepts"], 2)

        # Edit note to remove [[Orthogonal Matrix]] and re-index.
        note.write_text(
            "\\begin{theorem}[Spectral Theorem]\nSymmetric matrices diagonalize.\n\\end{theorem}\n",
            encoding="utf-8",
        )
        r2 = extractor.index_note(note, course="Linear Algebra", use_llm=False)
        self.assertEqual(r2.concepts_resolved, 1)
        self.assertEqual(r2.edges_written, 0)
        self.assertEqual(self.store.stats()["concepts"], 1)
        self.assertEqual(self.store.stats()["edges"], 0)

        # Verify preview_note writes nothing when called.
        preview = extractor.preview_note(note, course="Linear Algebra", use_llm=False)
        self.assertEqual(len(preview["concepts"]), 1)
        self.assertEqual(preview["concepts"][0]["role"], "Theorem")

        health = compute_health(self.store, self.projections)
        self.assertEqual(health["nodes"], 1)
        self.assertEqual(health["roles"], {"Theorem": 1})


if __name__ == "__main__":
    unittest.main()
