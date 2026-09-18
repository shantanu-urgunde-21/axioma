"""One-time idempotent importer from v1 `.storage/concepts.db` into v2 `.storage/atlas.db`."""

import hashlib
import json
from pathlib import Path
import sqlite3
from typing import Any, Dict, List, Optional, Tuple

import networkx as nx

from src.atlas.authority import seed_msc2020
from src.atlas.schema import (
    ConceptKind,
    RELATION_FAMILY,
    RELATION_PRIORITY,
    RelationFamily,
    RelationType,
    StatementRole,
    canonical_key,
    canonicalize_relation,
    is_symbolic_surface,
    validate_edge_signature,
)
from src.atlas.store import AtlasStore
from src.config import get_settings
from src.vault.reader import VaultReader

_LEGACY_KIND_MAP: Dict[str, Tuple[ConceptKind, Optional[StatementRole]]] = {
    "Concept": (ConceptKind.OBJECT, None),
    "Object": (ConceptKind.OBJECT, None),
    "Statement": (ConceptKind.STATEMENT, None),
    "Definition": (ConceptKind.DEFINITION, None),
    "Method": (ConceptKind.METHOD, None),
    "Formula": (ConceptKind.FORMULA, None),
    "Proof": (ConceptKind.PROOF, None),
    "Example": (ConceptKind.EXAMPLE, None),
    "Theorem": (ConceptKind.STATEMENT, StatementRole.THEOREM),
    "Lemma": (ConceptKind.STATEMENT, StatementRole.LEMMA),
    "Corollary": (ConceptKind.STATEMENT, StatementRole.COROLLARY),
    "Axiom": (ConceptKind.STATEMENT, StatementRole.AXIOM),
    "Proposition": (ConceptKind.STATEMENT, StatementRole.PROPOSITION),
    "Conjecture": (ConceptKind.STATEMENT, StatementRole.CONJECTURE),
}


def _map_id(old_id: str) -> str:
    if old_id.startswith("CUST_"):
        return "LOCAL_" + old_id[5:]
    return old_id


def _safe_kind_role(attrs: Dict[str, Any]) -> Tuple[ConceptKind, Optional[StatementRole]]:
    raw_kind = str(attrs.get("kind") or attrs.get("entity_type") or "Object")
    kind, inferred_role = _LEGACY_KIND_MAP.get(raw_kind, (ConceptKind.OBJECT, None))
    raw_role = attrs.get("role")
    role: Optional[StatementRole] = None
    if kind == ConceptKind.STATEMENT:
        if raw_role:
            try:
                role = StatementRole(str(raw_role))
            except ValueError:
                role = inferred_role
        else:
            role = inferred_role
    return kind, role


def _safe_method(raw: Optional[str]) -> str:
    if raw in ("gemini", "ollama", "block_parser"):
        return str(raw)
    return "gemini"


def migrate_v1_concepts_db(
    *,
    v1_db_path: Optional[Path] = None,
    store: Optional[AtlasStore] = None,
    vault: Optional[VaultReader] = None,
    msc_csv_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """Imports v1 `concepts.db` into normalized v2 `atlas.db` enforcing all v2 invariants."""
    settings = get_settings()
    src_db = v1_db_path or (settings.storage_path / "concepts.db")
    if not src_db.exists():
        raise FileNotFoundError(f"v1 database not found: {src_db}")

    active_store = store or AtlasStore()
    active_store.init_db()
    active_vault = vault or VaultReader()

    # 1. Seed MSC2020 if local CSV is present and msc_taxonomy is empty.
    csv_candidate = msc_csv_path or (settings.storage_path / "MSC_2020.csv")
    msc_loaded = 0
    if active_store.stats()["msc_codes"] == 0 and csv_candidate.exists():
        msc_loaded = seed_msc2020(active_store, csv_path=csv_candidate)["rows_loaded"]
    has_msc = active_store.stats()["msc_codes"] > 0

    # 2. Discover vault notes on disk so mentions link to real note folios.
    vault_notes = active_vault.list_notes()
    note_id_by_name: Dict[str, str] = {}
    note_id_by_rel: Dict[str, str] = {}
    note_course_by_id: Dict[str, str] = {}

    v1_conn = sqlite3.connect(src_db)
    v1_conn.row_factory = sqlite3.Row
    try:
        v1_concepts = v1_conn.execute(
            "SELECT id, label, authority, status, node_attrs_json "
            "FROM concepts WHERE node_attrs_json IS NOT NULL"
        ).fetchall()
        v1_edges = v1_conn.execute(
            "SELECT source_id, target_id, relation, chunk_id, quote, extraction_method FROM edges"
        ).fetchall()
    finally:
        v1_conn.close()

    concepts_migrated = 0
    edges_migrated = 0
    edges_rejected = 0
    cycles_quarantined = 0

    # Pre-match MSC2020 codes outside the write transaction to keep connections lock-free.
    msc_by_cid: Dict[str, Optional[str]] = {}
    if has_msc:
        for row in v1_concepts:
            cid = _map_id(str(row["id"]))
            attrs = json.loads(row["node_attrs_json"]) if row["node_attrs_json"] else {}
            label = str(attrs.get("label") or row["label"] or cid).strip()
            desc = str(attrs.get("description") or "").strip()
            msc_by_cid[cid] = active_store.match_msc_code(label, desc)

    with active_store.connect() as conn:
        # Register real vault notes + one default section each.
        for nf in vault_notes:
            nid = hashlib.sha256(nf.rel_path.encode("utf-8")).hexdigest()[:16]
            active_store.upsert_note(
                conn,
                note_id=nid,
                course=nf.course,
                rel_path=nf.rel_path,
                title=nf.title,
                sha256=nf.sha256,
                msc_prefix=nf.frontmatter.get("msc_prefix"),
            )
            active_store.insert_section(
                conn,
                section_id=f"{nid}#s0000",
                note_id=nid,
                ordinal=0,
                heading=nf.title,
                char_start=0,
                char_end=0,
            )
            note_id_by_name[nf.abs_path.name.lower()] = nid
            note_id_by_name[nf.abs_path.stem.lower()] = nid
            note_id_by_rel[nf.rel_path.lower()] = nid
            note_course_by_id[nid] = nf.course

        # Fallback legacy note for backfill-only provenance.
        legacy_nid = "legacy_v1_import"
        active_store.upsert_note(
            conn,
            note_id=legacy_nid,
            course="Differential Equations",
            rel_path="Differential Equations/__v1_import__.md",
            title="Imported v1 Atlas",
            sha256="v1-import",
        )
        active_store.insert_section(
            conn,
            section_id=f"{legacy_nid}#s0000",
            note_id=legacy_nid,
            ordinal=0,
            heading="Imported v1 Atlas",
            char_start=0,
            char_end=0,
        )

        kind_by_id: Dict[str, ConceptKind] = {}

        for row in v1_concepts:
            cid = _map_id(str(row["id"]))
            attrs = json.loads(row["node_attrs_json"]) if row["node_attrs_json"] else {}
            label = str(attrs.get("label") or row["label"] or cid).strip()
            kind, role = _safe_kind_role(attrs)
            desc = str(attrs.get("description") or "").strip()
            tax = attrs.get("taxonomy") if isinstance(attrs.get("taxonomy"), dict) else {}
            course = str(tax.get("domain") or "Differential Equations").strip() or "Differential Equations"
            authority = "wikidata" if cid.startswith("Q") else "local"
            status = "confirmed" if authority == "wikidata" else "provisional"
            symbolic = is_symbolic_surface(label)
            method = _safe_method(attrs.get("extraction_method"))

            msc_code = msc_by_cid.get(cid)
            active_store.upsert_concept(
                conn,
                concept_id=cid,
                label=label,
                kind=kind,
                role=role,
                description=desc,
                msc_code=msc_code,
                authority=authority,
                status=status,
                is_symbolic=symbolic,
            )
            kind_by_id[cid] = kind

            key = canonical_key(label) or label.lower()
            if authority == "wikidata" and not symbolic:
                active_store.bind_alias(conn, surface_key=key, concept_id=cid, scope="global", scope_ref="")
            active_store.bind_alias(conn, surface_key=key, concept_id=cid, scope="course", scope_ref=course)

            # Attach provenance mentions to real vault notes when matched.
            prov_list = attrs.get("provenance") if isinstance(attrs.get("provenance"), list) else []
            attached = False
            seen_secs: set[str] = set()
            for prov in prov_list:
                if not isinstance(prov, dict):
                    continue
                doc_title = str(prov.get("doc_title") or "").lower()
                doc_id = str(prov.get("doc_id") or "").lower()
                quote = str(prov.get("exact_quote") or "")[:240]
                matched_nid = note_id_by_name.get(doc_title) or note_id_by_name.get(doc_id)
                sec_id = f"{matched_nid}#s0000" if matched_nid else f"{legacy_nid}#s0000"
                if sec_id not in seen_secs:
                    active_store.insert_mention(
                        conn,
                        section_id=sec_id,
                        concept_id=cid,
                        surface_text=label,
                        quote=quote,
                        extraction_method=method,
                    )
                    seen_secs.add(sec_id)
                    attached = True

            if not attached:
                active_store.insert_mention(
                    conn,
                    section_id=f"{legacy_nid}#s0000",
                    concept_id=cid,
                    surface_text=label,
                    quote=desc[:200],
                    extraction_method=method,
                )
            concepts_migrated += 1

        # Migrate edges through canonicalization + signature validation + DAG guards.
        dags: Dict[str, nx.DiGraph] = {
            RelationFamily.PREREQ.value: nx.DiGraph(),
            RelationFamily.SPEC.value: nx.DiGraph(),
        }
        for erow in v1_edges:
            src = _map_id(str(erow["source_id"]))
            tgt = _map_id(str(erow["target_id"]))
            if src == tgt or src not in kind_by_id or tgt not in kind_by_id:
                continue
            try:
                src, tgt, rel = canonicalize_relation(src, tgt, str(erow["relation"]))
            except ValueError:
                edges_rejected += 1
                continue

            src_kind = kind_by_id[src]
            tgt_kind = kind_by_id[tgt]
            if not validate_edge_signature(src_kind, rel, tgt_kind):
                # Fallback to DEPENDS_ON only if original relation was a dependency-flavored mismatch
                if rel != RelationType.DEPENDS_ON:
                    rel = RelationType.DEPENDS_ON
                else:
                    edges_rejected += 1
                    continue

            quote = str(erow["quote"] or "")
            method = _safe_method(erow["extraction_method"])
            fam = RELATION_FAMILY[rel].value

            if fam != RelationFamily.EQUIV.value:
                dag = dags[fam]
                if dag.has_edge(tgt, src):
                    old_rel = RelationType(dag.get_edge_data(tgt, src)["relation"])
                    if RELATION_PRIORITY[rel] > RELATION_PRIORITY[old_rel]:
                        dag.remove_edge(tgt, src)
                        conn.execute(
                            "DELETE FROM edges WHERE source_id = ? AND target_id = ? AND relation = ?",
                            (tgt, src, old_rel.value),
                        )
                    else:
                        cycles_quarantined += 1
                        continue
                if dag.has_node(src) and dag.has_node(tgt) and nx.has_path(dag, tgt, src):
                    cycles_quarantined += 1
                    active_store.enqueue_review(
                        conn,
                        kind="cycle_conflict",
                        concept_id=src,
                        candidate_id=tgt,
                        payload={
                            "source_id": src,
                            "target_id": tgt,
                            "relation": rel.value,
                            "family": fam,
                            "quote": quote,
                            "reason": "v1_import_multihop_cycle",
                        },
                    )
                    continue
                dag.add_edge(src, tgt, relation=rel.value)

            active_store.insert_edge_with_evidence(
                conn,
                source_id=src,
                target_id=tgt,
                relation=rel,
                section_id=f"{legacy_nid}#s0000",
                quote=quote,
                extraction_method=method,
            )
            edges_migrated += 1

        active_store.bump_store_version(conn)

    return {
        "msc_loaded": msc_loaded,
        "vault_notes_linked": len(vault_notes),
        "concepts_migrated": concepts_migrated,
        "edges_migrated": edges_migrated,
        "edges_rejected": edges_rejected,
        "cycles_quarantined": cycles_quarantined,
    }
