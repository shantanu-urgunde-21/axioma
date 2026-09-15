"""2-pass note extraction, signature validation, projection DAG guard, and cascade indexing."""

from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Protocol, Sequence, Tuple

import networkx as nx
from pydantic import BaseModel, Field

from src.atlas.authority import AuthorityResolver
from src.atlas.block_extractor import extract_blocks, is_valid_entity_name
from src.atlas.prompts import PASS1_CONCEPT_PROMPT, PASS2_RELATION_PROMPT
from src.atlas.schema import (
    ConceptDraft,
    ConceptKind,
    EdgeDraft,
    RELATION_FAMILY,
    RELATION_PRIORITY,
    RelationFamily,
    RelationType,
    StatementRole,
    canonical_key,
    canonicalize_relation,
    validate_edge_signature,
)
from src.atlas.store import AtlasStore
from src.log import log

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)
_HEADING_LINE_RE = re.compile(r"^(#{1,3})\s+(.+?)\s*$")
_TOKEN_RE = re.compile(r"[A-Za-z0-9]{3,}")


class ConceptPassResponse(BaseModel):
    nodes: List[ConceptDraft] = Field(default_factory=list)


class EdgePassResponse(BaseModel):
    edges: List[EdgeDraft] = Field(default_factory=list)


@dataclass(frozen=True)
class SectionSpan:
    section_id: str
    ordinal: int
    heading: str
    char_start: int
    char_end: int
    text: str


@dataclass
class IndexReport:
    note_id: str
    sections: int = 0
    concepts_resolved: int = 0
    edges_written: int = 0
    rejected_signatures: int = 0
    cycles_resolved: int = 0
    cycles_quarantined: int = 0
    upgrades: int = 0
    orphans_swept: Dict[str, int] = field(
        default_factory=lambda: {"edges_swept": 0, "concepts_swept": 0}
    )


class ExtractionBackend(Protocol):
    """Protocol allowing offline/fake LLM injection in tests."""

    def extract_concepts(self, text: str) -> Tuple[List[ConceptDraft], str]: ...

    def extract_relations(
        self,
        text: str,
        node_dict: Dict[str, Dict[str, Any]],
        new_ids: List[str],
        existing_ids: List[str],
    ) -> Tuple[List[EdgeDraft], str]: ...


class DefaultLLMBackend:
    """Default Pass-1 / Pass-2 backend using Gemini -> Ollama fallback."""

    def extract_concepts(self, text: str) -> Tuple[List[ConceptDraft], str]:
        from google.genai import types
        from src.llm.fallback import with_gemini_then_ollama
        from src.llm.ollama import get_ollama_client

        def try_gemini(client: Any, model_name: str) -> List[ConceptDraft]:
            prompt = PASS1_CONCEPT_PROMPT.format(text=text)
            response = client.models.generate_content(
                model=model_name,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=ConceptPassResponse,
                    temperature=0.1,
                ),
            )
            data = json.loads(response.text)
            return ConceptPassResponse(**data).nodes

        def try_ollama(model: str) -> Optional[List[ConceptDraft]]:
            ollama = get_ollama_client()
            prompt = PASS1_CONCEPT_PROMPT.format(text=text[:3000]) + (
                '\n\nRespond ONLY with valid JSON: {"nodes": [{"name": "...", '
                '"kind": "Object|Statement|Definition|Method|Formula|Proof|Example", '
                '"role": "Axiom|Theorem|Lemma|Corollary|Proposition|Conjecture or null", '
                '"description": "...", "aliases": []}]}'
            )
            raw = ollama.chat(prompt=prompt, model=model, response_format="json", timeout=60)
            if not raw:
                return None
            return ConceptPassResponse(**json.loads(raw)).nodes

        result, method = with_gemini_then_ollama(try_gemini, try_ollama)
        return (result or []), method

    def extract_relations(
        self,
        text: str,
        node_dict: Dict[str, Dict[str, Any]],
        new_ids: List[str],
        existing_ids: List[str],
    ) -> Tuple[List[EdgeDraft], str]:
        from google.genai import types
        from src.llm.fallback import with_gemini_then_ollama
        from src.llm.ollama import get_ollama_client

        if not new_ids:
            return [], "none"

        dict_json = json.dumps(node_dict, ensure_ascii=False)
        new_json = json.dumps(new_ids)
        existing_json = json.dumps(existing_ids)

        def try_gemini(client: Any, model_name: str) -> List[EdgeDraft]:
            prompt = PASS2_RELATION_PROMPT.format(
                concept_dictionary=dict_json,
                new_concept_ids=new_json,
                existing_concept_ids=existing_json,
                text=text,
            )
            response = client.models.generate_content(
                model=model_name,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=EdgePassResponse,
                    temperature=0.1,
                ),
            )
            data = json.loads(response.text)
            return EdgePassResponse(**data).edges

        def try_ollama(model: str) -> Optional[List[EdgeDraft]]:
            ollama = get_ollama_client()
            prompt = PASS2_RELATION_PROMPT.format(
                concept_dictionary=dict_json,
                new_concept_ids=new_json,
                existing_concept_ids=existing_json,
                text=text[:3000],
            ) + (
                '\n\nRespond ONLY with valid JSON: {"edges": [{"source": "id", "target": "id", '
                '"relation": "DEPENDS_ON|USES_DEFINITION|HAS_HYPOTHESIS|USES_IN_PROOF|'
                'COROLLARY_OF|PROVED_BY|SPECIAL_CASE_OF|INSTANCE_OF|EQUIVALENT_TO|CHARACTERIZES", '
                '"quote": "..."}]}'
            )
            raw = ollama.chat(prompt=prompt, model=model, response_format="json", timeout=60)
            if not raw:
                return None
            return EdgePassResponse(**json.loads(raw)).edges

        result, method = with_gemini_then_ollama(try_gemini, try_ollama)
        return (result or []), method


def split_note_sections(content: str, note_id: str) -> List[SectionSpan]:
    """Splits Markdown into H1-H3 sections outside $$...$$ and fenced code blocks."""
    body_offset = 0
    fm = _FRONTMATTER_RE.match(content)
    if fm:
        body_offset = fm.end()
    body = content[body_offset:]

    boundaries: List[Tuple[int, str]] = []
    pos = 0
    in_code_fence = False
    in_display_math = False

    for line in body.splitlines(keepends=True):
        stripped = line.strip()
        if stripped.startswith("```") or stripped.startswith("~~~"):
            in_code_fence = not in_code_fence
        elif not in_code_fence and stripped.count("$$") % 2 == 1:
            in_display_math = not in_display_math
        elif not in_code_fence and not in_display_math:
            m = _HEADING_LINE_RE.match(stripped)
            if m:
                boundaries.append((pos, m.group(2).strip()))
        pos += len(line)

    if not boundaries:
        clean = body.strip()
        if not clean:
            return []
        return [
            SectionSpan(
                section_id=f"{note_id}#s0000",
                ordinal=0,
                heading="",
                char_start=body_offset,
                char_end=len(content),
                text=clean,
            )
        ]

    raw_spans: List[Tuple[str, int, int, str]] = []
    if boundaries[0][0] > 0:
        preamble = body[: boundaries[0][0]].strip()
        if preamble:
            raw_spans.append(("", body_offset, body_offset + boundaries[0][0], preamble))

    for idx, (start, heading) in enumerate(boundaries):
        end = boundaries[idx + 1][0] if idx + 1 < len(boundaries) else len(body)
        chunk = body[start:end].strip()
        # Keep sections that contain body text beyond the heading line itself.
        lines = chunk.splitlines()
        has_body = len(lines) > 1 and any(ln.strip() for ln in lines[1:])
        if chunk and has_body:
            raw_spans.append((heading, body_offset + start, body_offset + end, chunk))

    if not raw_spans and body.strip():
        raw_spans.append(("", body_offset, len(content), body.strip()))

    return [
        SectionSpan(
            section_id=f"{note_id}#s{idx:04d}",
            ordinal=idx,
            heading=heading,
            char_start=char_start,
            char_end=char_end,
            text=text,
        )
        for idx, (heading, char_start, char_end, text) in enumerate(raw_spans)
    ]


def _stable_note_id(rel_path: str) -> str:
    return hashlib.sha256(rel_path.replace("\\", "/").encode("utf-8")).hexdigest()[:16]


def _upgrade_relation_from_quote(
    src_kind: ConceptKind,
    relation: RelationType,
    tgt_kind: ConceptKind,
    quote: str,
) -> Tuple[RelationType, bool]:
    if relation != RelationType.DEPENDS_ON or not quote:
        return relation, False
    if re.search(r"\b(characterizes?|if and only if|iff)\b", quote, re.IGNORECASE):
        if validate_edge_signature(src_kind, RelationType.CHARACTERIZES, tgt_kind):
            return RelationType.CHARACTERIZES, True
    if re.search(r"\bspecial case of\b", quote, re.IGNORECASE):
        if validate_edge_signature(src_kind, RelationType.SPECIAL_CASE_OF, tgt_kind):
            return RelationType.SPECIAL_CASE_OF, True
    return relation, False


class AtlasExtractor:
    """Extracts concepts and validated multi-projection relations into AtlasStore."""

    def __init__(
        self,
        store: AtlasStore,
        *,
        resolver: Optional[AuthorityResolver] = None,
        backend: Optional[ExtractionBackend] = None,
    ) -> None:
        self.store = store
        self.resolver = resolver or AuthorityResolver(store)
        self.backend: ExtractionBackend = backend or DefaultLLMBackend()

    def _find_relevant_existing_concepts(
        self,
        text: str,
        *,
        exclude_note_id: str,
        limit: int = 30,
    ) -> Dict[str, Dict[str, Any]]:
        note_tokens = {t.lower() for t in _TOKEN_RE.findall(text)}
        with self.store.connect() as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT
                    c.id,
                    c.label,
                    c.kind,
                    c.role,
                    c.description
                FROM concepts c
                JOIN mentions m ON m.concept_id = c.id
                JOIN sections s ON s.id = m.section_id
                WHERE s.note_id != ?
                """,
                (exclude_note_id,),
            ).fetchall()

        scored: List[Tuple[int, Dict[str, Any]]] = []
        for row in rows:
            blob = f"{row['label']} {row['description']}"
            tokens = {t.lower() for t in _TOKEN_RE.findall(blob)}
            overlap = len(note_tokens & tokens)
            if overlap > 0 or len(rows) <= limit:
                scored.append(
                    (
                        overlap,
                        {
                            "id": str(row["id"]),
                            "label": str(row["label"]),
                            "kind": str(row["kind"]),
                            "role": row["role"],
                        },
                    )
                )
        scored.sort(key=lambda item: (-item[0], item[1]["label"]))
        return {
            item["id"]: {
                "label": item["label"],
                "kind": item["kind"],
                "role": item["role"],
            }
            for _, item in scored[:limit]
        }

    def _load_active_dag_state(
        self, exclude_note_id: str
    ) -> Tuple[Dict[str, nx.DiGraph], Dict[Tuple[str, str], str]]:
        """Loads existing prereq and spec DAGs excluding edges attested solely by `exclude_note_id`."""
        dags: Dict[str, nx.DiGraph] = {
            RelationFamily.PREREQ.value: nx.DiGraph(),
            RelationFamily.SPEC.value: nx.DiGraph(),
        }
        existing_pairs: Dict[Tuple[str, str], str] = {}

        with self.store.connect() as conn:
            rows = conn.execute(
                """
                SELECT e.source_id, e.target_id, e.relation, e.family
                FROM edges e
                WHERE EXISTS (
                    SELECT 1
                    FROM edge_evidence ee
                    JOIN sections s ON s.id = ee.section_id
                    WHERE ee.edge_id = e.id AND s.note_id != ?
                )
                """,
                (exclude_note_id,),
            ).fetchall()

        for row in rows:
            fam = str(row["family"])
            src = str(row["source_id"])
            tgt = str(row["target_id"])
            rel = str(row["relation"])
            if fam in dags:
                dags[fam].add_edge(src, tgt, relation=rel)
                existing_pairs[(src, tgt)] = rel

        return dags, existing_pairs

    def _resolve_endpoint(
        self,
        raw: str,
        node_dict: Dict[str, Dict[str, Any]],
        surface_to_id: Dict[str, str],
        key_to_id: Dict[str, str],
    ) -> Optional[str]:
        if raw in node_dict:
            return raw
        if raw in surface_to_id:
            return surface_to_id[raw]
        folded = canonical_key(raw)
        return key_to_id.get(folded)

    def _run_extraction_stages(
        self,
        *,
        content: str,
        note_id: str,
        course: str,
        msc_prefix: Optional[str],
        use_llm: bool,
        dry_run: bool,
    ) -> Dict[str, Any]:
        sections = split_note_sections(content, note_id)
        section_concepts: List[Tuple[SectionSpan, List[Tuple[ConceptDraft, str, str, str]]]] = []
        resolved_nodes: Dict[str, Dict[str, Any]] = {}
        surface_to_id: Dict[str, str] = {}
        key_to_id: Dict[str, str] = {}
        block_edges_fallback: List[EdgeDraft] = []

        for sec in sections:
            method = "block_parser"
            raw_concepts: List[ConceptDraft] = []
            if use_llm:
                raw_concepts, llm_method = self.backend.extract_concepts(sec.text)
                if raw_concepts:
                    method = llm_method
            if not raw_concepts:
                raw_concepts, b_edges = extract_blocks(sec.text)
                block_edges_fallback.extend(b_edges)
                method = "block_parser"

            valid_concepts = [c for c in raw_concepts if is_valid_entity_name(c.name)]
            resolved_for_section: List[Tuple[ConceptDraft, str, str, str]] = []

            for draft in valid_concepts:
                if dry_run:
                    cid = self.resolver.local_concept_id(course, canonical_key(draft.name))
                    authority = "local"
                    status = "provisional"
                else:
                    res = self.resolver.resolve(
                        draft.name,
                        note_id=note_id,
                        course_id=course,
                        kind=draft.kind,
                        role=draft.role,
                        description=draft.description,
                        msc_prefix=msc_prefix,
                    )
                    cid = res.concept_id
                    authority = res.authority
                    status = res.status

                surface_to_id[draft.name] = cid
                key_to_id[canonical_key(draft.name)] = cid
                for alias in draft.aliases:
                    surface_to_id.setdefault(alias, cid)
                    key_to_id.setdefault(canonical_key(alias), cid)

                prev = resolved_nodes.get(cid)
                resolved_nodes[cid] = {
                    "label": prev["label"] if prev else draft.name,
                    "kind": draft.kind.value,
                    "role": draft.role.value if draft.role else (prev["role"] if prev else None),
                    "description": (
                        draft.description
                        if len(draft.description) >= len(prev["description"])
                        else prev["description"]
                    )
                    if prev
                    else draft.description,
                    "authority": authority,
                    "status": status,
                }
                resolved_for_section.append((draft, cid, method, authority))

            section_concepts.append((sec, resolved_for_section))

        existing_concepts = self._find_relevant_existing_concepts(
            content, exclude_note_id=note_id
        )
        # Pass-1 resolved nodes ALWAYS override/populate Pass-2 dictionary so new nodes carry kind/role.
        node_dict: Dict[str, Dict[str, Any]] = {
            cid: {
                "label": info["label"],
                "kind": info["kind"],
                "role": info["role"],
            }
            for cid, info in existing_concepts.items()
        }
        for cid, info in resolved_nodes.items():
            node_dict[cid] = {
                "label": info["label"],
                "kind": info["kind"],
                "role": info["role"],
            }
            key_to_id.setdefault(canonical_key(info["label"]), cid)
            surface_to_id.setdefault(info["label"], cid)

        new_ids = list(resolved_nodes.keys())
        existing_ids = [cid for cid in existing_concepts if cid not in resolved_nodes]

        if use_llm and new_ids:
            raw_edges, edge_method = self.backend.extract_relations(
                content, node_dict, new_ids, existing_ids
            )
            if not raw_edges and block_edges_fallback:
                raw_edges = block_edges_fallback
                edge_method = "block_parser"
        else:
            _, raw_edges = extract_blocks(content)
            edge_method = "block_parser"

        dags, existing_pairs = self._load_active_dag_state(note_id)
        accepted_edges: List[Tuple[str, str, RelationType, str]] = []
        delete_edges: List[Tuple[str, str, str]] = []
        cycle_conflicts: List[Dict[str, Any]] = []
        rejected_signatures = 0
        cycles_resolved = 0
        cycles_quarantined = 0
        upgrades = 0

        for draft_edge in raw_edges:
            src = self._resolve_endpoint(
                draft_edge.source, node_dict, surface_to_id, key_to_id
            )
            tgt = self._resolve_endpoint(
                draft_edge.target, node_dict, surface_to_id, key_to_id
            )
            if not src or not tgt or src == tgt:
                continue

            try:
                src, tgt, rel = canonicalize_relation(src, tgt, draft_edge.relation)
            except ValueError:
                rejected_signatures += 1
                continue

            src_kind = ConceptKind(node_dict[src]["kind"])
            tgt_kind = ConceptKind(node_dict[tgt]["kind"])

            rel, upgraded = _upgrade_relation_from_quote(
                src_kind, rel, tgt_kind, draft_edge.quote
            )
            if upgraded:
                upgrades += 1

            if not validate_edge_signature(src_kind, rel, tgt_kind):
                rejected_signatures += 1
                log.warning(
                    f"Rejected invalid edge signature: {src}({src_kind.value}) -[{rel.value}]-> {tgt}({tgt_kind.value})"
                )
                continue

            fam = RELATION_FAMILY[rel].value
            if fam == RelationFamily.EQUIV.value:
                accepted_edges.append((src, tgt, rel, draft_edge.quote))
                continue

            dag = dags[fam]
            if dag.has_edge(tgt, src):
                existing_rel_str = existing_pairs.get(
                    (tgt, src),
                    dag.get_edge_data(tgt, src, {}).get("relation", "DEPENDS_ON"),
                )
                existing_rel = RelationType(existing_rel_str)
                p_new = RELATION_PRIORITY[rel]
                p_old = RELATION_PRIORITY[existing_rel]

                if p_new > p_old:
                    dag.remove_edge(tgt, src)
                    if (tgt, src) in existing_pairs:
                        delete_edges.append((tgt, src, existing_rel.value))
                        existing_pairs.pop((tgt, src), None)
                    accepted_edges = [
                        e for e in accepted_edges if not (e[0] == tgt and e[1] == src)
                    ]
                    if nx.has_path(dag, tgt, src):
                        cycles_quarantined += 1
                        cycle_conflicts.append(
                            {
                                "source_id": src,
                                "target_id": tgt,
                                "relation": rel.value,
                                "family": fam,
                                "quote": draft_edge.quote,
                                "reason": "multihop_cycle_after_2cycle_replace",
                            }
                        )
                        continue
                    dag.add_edge(src, tgt, relation=rel.value)
                    accepted_edges.append((src, tgt, rel, draft_edge.quote))
                    cycles_resolved += 1
                elif p_new == p_old and validate_edge_signature(
                    src_kind, RelationType.EQUIVALENT_TO, tgt_kind
                ):
                    dag.remove_edge(tgt, src)
                    if (tgt, src) in existing_pairs:
                        delete_edges.append((tgt, src, existing_rel.value))
                        existing_pairs.pop((tgt, src), None)
                    accepted_edges = [
                        e for e in accepted_edges if not (e[0] == tgt and e[1] == src)
                    ]
                    u, v = (src, tgt) if src < tgt else (tgt, src)
                    accepted_edges.append(
                        (u, v, RelationType.EQUIVALENT_TO, draft_edge.quote)
                    )
                    cycles_resolved += 1
                else:
                    cycles_resolved += 1
                continue

            if dag.has_node(src) and dag.has_node(tgt) and nx.has_path(dag, tgt, src):
                cycles_quarantined += 1
                cycle_conflicts.append(
                    {
                        "source_id": src,
                        "target_id": tgt,
                        "relation": rel.value,
                        "family": fam,
                        "quote": draft_edge.quote,
                        "reason": "multihop_cycle",
                    }
                )
                continue

            dag.add_edge(src, tgt, relation=rel.value)
            accepted_edges.append((src, tgt, rel, draft_edge.quote))

        return {
            "note_id": note_id,
            "sections": sections,
            "section_concepts": section_concepts,
            "resolved_nodes": resolved_nodes,
            "accepted_edges": accepted_edges,
            "delete_edges": delete_edges,
            "cycle_conflicts": cycle_conflicts,
            "edge_method": edge_method,
            "rejected_signatures": rejected_signatures,
            "cycles_resolved": cycles_resolved,
            "cycles_quarantined": cycles_quarantined,
            "upgrades": upgrades,
        }

    def index_note(
        self,
        note_path: Path,
        *,
        course: str,
        rel_path: Optional[str] = None,
        msc_prefix: Optional[str] = None,
        use_llm: bool = True,
    ) -> IndexReport:
        """Extracts, validates, and atomically writes one note into AtlasStore."""
        raw_bytes = note_path.read_bytes()
        content = raw_bytes.decode("utf-8")
        rel = (rel_path or f"{course}/{note_path.name}").replace("\\", "/")
        note_id = _stable_note_id(rel)
        sha256 = hashlib.sha256(raw_bytes).hexdigest()

        stage = self._run_extraction_stages(
            content=content,
            note_id=note_id,
            course=course,
            msc_prefix=msc_prefix,
            use_llm=use_llm,
            dry_run=False,
        )

        sections: List[SectionSpan] = stage["sections"]
        default_section_id = sections[0].section_id if sections else f"{note_id}#s0000"

        with self.store.connect() as conn:
            # Cascade delete any previous extraction of this note first.
            conn.execute("DELETE FROM notes WHERE id = ?", (note_id,))
            self.store.upsert_note(
                conn,
                note_id=note_id,
                course=course,
                rel_path=rel,
                title=note_path.stem,
                sha256=sha256,
                msc_prefix=msc_prefix,
            )
            for sec in sections:
                self.store.insert_section(
                    conn,
                    section_id=sec.section_id,
                    note_id=note_id,
                    ordinal=sec.ordinal,
                    heading=sec.heading,
                    char_start=sec.char_start,
                    char_end=sec.char_end,
                )

            for sec, resolved_list in stage["section_concepts"]:
                for draft, cid, method, _ in resolved_list:
                    info = stage["resolved_nodes"][cid]
                    self.store.upsert_concept(
                        conn,
                        concept_id=cid,
                        label=info["label"],
                        kind=info["kind"],
                        role=info["role"],
                        description=info["description"],
                        authority=info["authority"],
                        status=info["status"],
                    )
                    self.store.insert_mention(
                        conn,
                        section_id=sec.section_id,
                        concept_id=cid,
                        surface_text=draft.name,
                        quote=draft.description[:200],
                        extraction_method=method,
                    )

            for src_del, tgt_del, rel_del in stage["delete_edges"]:
                conn.execute(
                    "DELETE FROM edges WHERE source_id = ? AND target_id = ? AND relation = ?",
                    (src_del, tgt_del, rel_del),
                )

            if sections:
                for src, tgt, rel_enum, quote in stage["accepted_edges"]:
                    self.store.insert_edge_with_evidence(
                        conn,
                        source_id=src,
                        target_id=tgt,
                        relation=rel_enum,
                        section_id=default_section_id,
                        quote=quote,
                        extraction_method=stage["edge_method"],
                    )

            for conflict in stage["cycle_conflicts"]:
                self.store.enqueue_review(
                    conn,
                    kind="cycle_conflict",
                    concept_id=conflict["source_id"],
                    candidate_id=conflict["target_id"],
                    payload=conflict,
                )

            swept = self.store.sweep_orphans(conn)
            self.store.bump_store_version(conn)

        return IndexReport(
            note_id=note_id,
            sections=len(sections),
            concepts_resolved=len(stage["resolved_nodes"]),
            edges_written=len(stage["accepted_edges"]),
            rejected_signatures=stage["rejected_signatures"],
            cycles_resolved=stage["cycles_resolved"],
            cycles_quarantined=stage["cycles_quarantined"],
            upgrades=stage["upgrades"],
            orphans_swept=swept,
        )

    def preview_note(
        self,
        note_path: Path,
        *,
        course: str,
        rel_path: Optional[str] = None,
        use_llm: bool = False,
    ) -> Dict[str, Any]:
        """Dry-run extraction and validator audit without writing to AtlasStore."""
        content = note_path.read_text(encoding="utf-8")
        rel = (rel_path or f"{course}/{note_path.name}").replace("\\", "/")
        note_id = _stable_note_id(rel)
        stage = self._run_extraction_stages(
            content=content,
            note_id=note_id,
            course=course,
            msc_prefix=None,
            use_llm=use_llm,
            dry_run=True,
        )
        return {
            "note_id": note_id,
            "sections": len(stage["sections"]),
            "concepts": [
                {"id": cid, **info} for cid, info in stage["resolved_nodes"].items()
            ],
            "edges": [
                {
                    "source_id": src,
                    "target_id": tgt,
                    "relation": rel_enum.value,
                    "quote": quote,
                }
                for src, tgt, rel_enum, quote in stage["accepted_edges"]
            ],
            "rejected_signatures": stage["rejected_signatures"],
            "cycles_resolved": stage["cycles_resolved"],
            "cycles_quarantined": stage["cycles_quarantined"],
            "upgrades": stage["upgrades"],
        }
