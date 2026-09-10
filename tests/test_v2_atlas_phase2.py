"""Isolated unit tests verifying Phase 2 schema, SQLite store, and scoped math authority."""

import sqlite3
import unittest
from typing import Any, Dict, List

from pydantic import ValidationError

from src.atlas.authority import AuthorityResolver, WikidataClient, seed_msc2020
from src.atlas.schema import (
    ConceptDraft,
    ConceptKind,
    RELATION_FAMILY,
    RelationFamily,
    RelationType,
    StatementRole,
    candidate_fingerprint,
    canonical_key,
    canonicalize_relation,
    is_symbolic_surface,
    validate_edge_signature,
)
from src.atlas.store import AtlasStore
from tests.helpers import IsolatedTestCase


class FakeWikidataClient(WikidataClient):
    """Offline fake Wikidata client tracking exact query counts."""

    def __init__(
        self,
        search_map: Dict[str, List[Dict[str, Any]]],
        entities: Dict[str, Dict[str, Any]],
    ) -> None:
        self.search_map = search_map
        self.entities = entities
        self.search_calls: List[str] = []
        self.entity_calls: List[List[str]] = []

    def search_entities(self, label: str, limit: int = 5) -> List[Dict[str, Any]]:
        self.search_calls.append(label)
        return list(self.search_map.get(label.lower(), []))[:limit]

    def get_entities(self, qids: List[str]) -> Dict[str, Dict[str, Any]]:
        self.entity_calls.append(list(qids))
        return {qid: self.entities[qid] for qid in qids if qid in self.entities}


class TestPhase2Schema(unittest.TestCase):
    def test_canonical_key_preserves_order_and_math_tokens(self):
        self.assertNotEqual(
            canonical_key("Integral of derivative"),
            canonical_key("Derivative of integral"),
        )
        self.assertNotEqual(
            canonical_key("$L^2$ space"),
            canonical_key("$l_2$ space"),
        )
        self.assertEqual(
            canonical_key("Picard-Lindelof_Theorem"),
            canonical_key("picard lindelof theorem"),
        )
        self.assertEqual(
            candidate_fingerprint("Integral of derivative"),
            candidate_fingerprint("Derivative of integral"),
        )

    def test_is_symbolic_surface_guards_short_and_latex_symbols(self):
        for sym in ("T", "L", "f", "W(y_1, y_2)", r"\ker(T)", "$L^2$"):
            self.assertTrue(is_symbolic_surface(sym), msg=f"expected symbolic: {sym}")

        for named in ("Wronskian", "$L^2$ space", "Picard's Theorem (Uniqueness)"):
            self.assertFalse(is_symbolic_surface(named), msg=f"expected non-symbolic: {named}")

    def test_relation_canonicalization_and_signatures(self):
        self.assertEqual(
            canonicalize_relation("A", "B", "PREREQUISITE_FOR"),
            ("B", "A", RelationType.DEPENDS_ON),
        )
        self.assertEqual(
            canonicalize_relation("A", "B", "GENERALIZES"),
            ("B", "A", RelationType.SPECIAL_CASE_OF),
        )
        self.assertEqual(
            canonicalize_relation("A", "B", "USES_LEMMA"),
            ("A", "B", RelationType.USES_IN_PROOF),
        )
        self.assertEqual(
            canonicalize_relation("Proof1", "Thm1", "PROVES"),
            ("Thm1", "Proof1", RelationType.PROVED_BY),
        )
        self.assertEqual(
            canonicalize_relation("Z", "A", "EQUIVALENT_TO"),
            ("A", "Z", RelationType.EQUIVALENT_TO),
        )
        self.assertEqual(RELATION_FAMILY[RelationType.PROVED_BY], RelationFamily.PREREQ)
        self.assertEqual(RELATION_FAMILY[RelationType.SPECIAL_CASE_OF], RelationFamily.SPEC)
        self.assertEqual(RELATION_FAMILY[RelationType.EQUIVALENT_TO], RelationFamily.EQUIV)

        self.assertTrue(
            validate_edge_signature(ConceptKind.STATEMENT, RelationType.PROVED_BY, ConceptKind.PROOF)
        )
        self.assertFalse(
            validate_edge_signature(
                ConceptKind.STATEMENT, RelationType.PROVED_BY, ConceptKind.DEFINITION
            )
        )
        self.assertTrue(
            validate_edge_signature(
                ConceptKind.STATEMENT, RelationType.COROLLARY_OF, ConceptKind.STATEMENT
            )
        )
        self.assertFalse(
            validate_edge_signature(
                ConceptKind.OBJECT, RelationType.COROLLARY_OF, ConceptKind.STATEMENT
            )
        )

    def test_concept_draft_rejects_role_on_non_statement(self):
        with self.assertRaises(ValidationError):
            ConceptDraft(name="Wronskian", kind=ConceptKind.OBJECT, role=StatementRole.THEOREM)
        valid = ConceptDraft(
            name="Abel's Theorem", kind=ConceptKind.STATEMENT, role=StatementRole.THEOREM
        )
        self.assertEqual(valid.role, StatementRole.THEOREM)


class TestPhase2StoreAndAuthority(IsolatedTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.store = AtlasStore()
        self.store.init_db()

    def test_sqlite_foreign_keys_and_role_check_enforced(self):
        with self.assertRaises(sqlite3.IntegrityError):
            with self.store.connect() as conn:
                self.store.bind_alias(
                    conn,
                    surface_key="missing",
                    concept_id="LOCAL_doesnotexist",
                    scope="course",
                    scope_ref="Math",
                )

        with self.assertRaises(sqlite3.IntegrityError):
            with self.store.connect() as conn:
                self.store.upsert_concept(
                    conn,
                    concept_id="LOCAL_badrole",
                    label="Bad Role",
                    kind=ConceptKind.OBJECT,
                    role=StatementRole.THEOREM,
                )

    def test_delete_note_cascades_and_sweeps_orphans(self):
        with self.store.connect() as conn:
            self.store.upsert_note(
                conn,
                note_id="n1",
                course="ODEs",
                rel_path="ODEs/L1.md",
                title="L1",
                sha256="abc",
            )
            self.store.upsert_note(
                conn,
                note_id="n2",
                course="ODEs",
                rel_path="ODEs/L2.md",
                title="L2",
                sha256="def",
            )
            self.store.insert_section(
                conn, section_id="n1#s0000", note_id="n1", ordinal=0, heading="Intro", char_start=0, char_end=50
            )
            self.store.insert_section(
                conn, section_id="n2#s0000", note_id="n2", ordinal=0, heading="Next", char_start=0, char_end=50
            )
            self.store.upsert_concept(
                conn, concept_id="LOCAL_only_n1", label="Only N1", kind=ConceptKind.OBJECT
            )
            self.store.upsert_concept(
                conn, concept_id="LOCAL_shared", label="Shared", kind=ConceptKind.STATEMENT
            )
            self.store.insert_mention(
                conn, section_id="n1#s0000", concept_id="LOCAL_only_n1", surface_text="Only N1"
            )
            self.store.insert_mention(
                conn, section_id="n1#s0000", concept_id="LOCAL_shared", surface_text="Shared"
            )
            self.store.insert_mention(
                conn, section_id="n2#s0000", concept_id="LOCAL_shared", surface_text="Shared"
            )
            self.store.insert_edge_with_evidence(
                conn,
                source_id="LOCAL_shared",
                target_id="LOCAL_only_n1",
                relation=RelationType.DEPENDS_ON,
                section_id="n1#s0000",
                quote="Shared uses Only N1.",
            )

        with self.store.connect() as conn:
            swept = self.store.delete_note(conn, "n1")
            self.assertEqual(swept["edges_swept"], 1)
            self.assertEqual(swept["concepts_swept"], 1)

        stats = self.store.stats()
        self.assertEqual(stats["notes"], 1)
        self.assertEqual(stats["concepts"], 1)
        self.assertEqual(stats["edges"], 0)
        self.assertEqual(stats["mentions"], 1)

    def test_symbolic_tokens_stay_course_scoped_and_skip_wikidata(self):
        fake_wd = FakeWikidataClient(search_map={}, entities={})
        resolver = AuthorityResolver(self.store, wikidata_client=fake_wd, allow_network=True)

        res_la = resolver.resolve("T", note_id="la1", course_id="Linear Algebra")
        res_top = resolver.resolve("T", note_id="top1", course_id="Topology")

        self.assertTrue(res_la.is_symbolic)
        self.assertTrue(res_top.is_symbolic)
        self.assertNotEqual(res_la.concept_id, res_top.concept_id)
        self.assertTrue(res_la.concept_id.startswith("LOCAL_"))
        self.assertEqual(len(fake_wd.search_calls), 0)
        self.assertEqual(self.store.list_reviews(kind="cross_course_candidate"), [])

    def test_math_gated_wikidata_filters_papers_and_caches_verified_math(self):
        fake_wd = FakeWikidataClient(
            search_map={
                "mixing problem": [
                    {
                        "id": "Q99999999",
                        "label": "Mixing problem",
                        "description": "scientific article on hepatic artery infusion",
                    }
                ],
                "wronskian": [
                    {
                        "id": "Q124743",
                        "label": "Wronskian",
                        "description": "determinant used in differential equations",
                    }
                ],
            },
            entities={
                "Q99999999": {
                    "labels": {"en": {"value": "Mixing problem"}},
                    "descriptions": {"en": {"value": "scientific article"}},
                    "claims": {
                        "P31": [{"mainsnak": {"datavalue": {"value": {"id": "Q13442814"}}}}]
                    },
                },
                "Q124743": {
                    "labels": {"en": {"value": "Wronskian"}},
                    "descriptions": {"en": {"value": "determinant used in mathematics"}},
                    "claims": {
                        "P2812": [{"mainsnak": {"datavalue": {"value": "Wronskian"}}}]
                    },
                },
            },
        )
        resolver = AuthorityResolver(self.store, wikidata_client=fake_wd, allow_network=True)

        # Paper hit must be rejected and cached as non-math.
        mixing = resolver.resolve("Mixing Problem", note_id="ode1", course_id="ODEs")
        self.assertEqual(mixing.authority, "local")
        self.assertTrue(mixing.concept_id.startswith("LOCAL_"))

        # Second resolve in another course hits cache (no repeat Wikidata HTTP call) and queues review.
        mixing_stoch = resolver.resolve(
            "Mixing Problem", note_id="st1", course_id="Stochastic Processes"
        )
        self.assertNotEqual(mixing.concept_id, mixing_stoch.concept_id)
        self.assertEqual(fake_wd.search_calls.count("Mixing Problem"), 1)

        # MathWorld-verified entity resolves globally and caches.
        w1 = resolver.resolve("Wronskian", note_id="ode1", course_id="ODEs")
        w2 = resolver.resolve("Wronskian", note_id="la1", course_id="Linear Algebra")
        self.assertEqual(w1.concept_id, "Q124743")
        self.assertEqual(w2.concept_id, "Q124743")
        self.assertEqual(w2.matched_scope, "global")
        self.assertEqual(fake_wd.search_calls.count("Wronskian"), 1)

    def test_cross_course_review_merge_and_distinct_workflow(self):
        fake_wd = FakeWikidataClient(search_map={}, entities={})
        resolver = AuthorityResolver(self.store, wikidata_client=fake_wd, allow_network=True)

        c1 = resolver.resolve(
            "Eigenvalue", note_id="la1", course_id="Linear Algebra", kind=ConceptKind.OBJECT
        )
        c2 = resolver.resolve(
            "Eigenvalue", note_id="ode1", course_id="ODEs", kind=ConceptKind.OBJECT
        )
        self.assertNotEqual(c1.concept_id, c2.concept_id)

        reviews = self.store.list_reviews(status="open", kind="cross_course_candidate")
        self.assertEqual(len(reviews), 1)
        rev_id = reviews[0]["id"]

        # Merge c2 into c1; verify review closes and course alias repoints.
        self.store.merge_concepts(c2.concept_id, c1.concept_id, review_id=rev_id)
        self.assertEqual(self.store.list_reviews(status="open", kind="cross_course_candidate"), [])
        self.assertEqual(len(self.store.list_reviews(status="merged", kind="cross_course_candidate")), 1)
        c2_again = resolver.resolve("Eigenvalue", note_id="ode2", course_id="ODEs")
        self.assertEqual(c2_again.concept_id, c1.concept_id)

        # Distinct suppression prevents re-queuing.
        n1 = resolver.resolve("Normal", note_id="g1", course_id="Group Theory")
        n2 = resolver.resolve("Normal", note_id="la2", course_id="Linear Algebra")
        open_norm = self.store.list_reviews(status="open", kind="cross_course_candidate")
        self.assertEqual(len(open_norm), 1)
        self.store.mark_distinct(n1.concept_id, n2.concept_id, review_id=open_norm[0]["id"])
        self.assertEqual(self.store.list_reviews(status="open"), [])
        with self.store.connect() as conn:
            self.assertTrue(self.store.is_distinct(conn, n1.concept_id, n2.concept_id))

    def test_msc2020_fts5_seeding_and_matching(self):
        csv_file = self.storage_dir / "msc_sample.csv"
        csv_file.write_text(
            "CODE\tTEXT\tDESCRIPTION\n"
            "34A30\tLinear ordinary differential equations and systems\tWronskian and fundamental matrix\n"
            "15A15\tDeterminants, permanents, traces, other special matrix functions\tMatrix determinant\n",
            encoding="cp1252",
        )
        res = seed_msc2020(self.store, csv_path=csv_file)
        self.assertEqual(res["rows_loaded"], 2)
        self.assertFalse(res["fetched"])

        matched = self.store.match_msc_code(
            "Wronskian", "Fundamental matrix determinant for linear ordinary differential equations"
        )
        self.assertEqual(matched, "34A30")

        fallback = self.store.match_msc_code("Unmatched XYZ", fallback_prefix="15")
        self.assertEqual(fallback, "15A15")


if __name__ == "__main__":
    unittest.main()
