"""Hybrid RAG tutor engine combining LanceDB chunks and bounded Atlas subgraphs."""

from typing import Any, Dict, List, Optional

import numpy as np

from src.atlas.projections import AtlasProjections
from src.atlas.store import AtlasStore
from src.llm.fallback import with_gemini_then_ollama
from src.llm.ollama import get_ollama_client
from src.tutor.vector_store import LocalVectorStore

TUTOR_PROMPT_TEMPLATE = """\
You are a university mathematics tutor. Use only the retrieved lecture excerpts and
verified concept atlas subgraph below to answer clearly with clean LaTeX ($...$ and $$...$$).
Highlight prerequisite or cross-course relationships when present. If context is insufficient, say so.

Retrieved Context:
------------------------
{context_text}
------------------------

Question: {prompt}
"""


class TutorEngine:
    """Combines vector/BM25 chunk retrieval with 1-hop AtlasProjections neighborhoods."""

    def __init__(
        self,
        store: AtlasStore,
        projections: AtlasProjections,
        vector_store: LocalVectorStore,
    ) -> None:
        self.store = store
        self.projections = projections
        self.vector_store = vector_store
        self._embedded_version: int = -1
        self._node_embeddings: Dict[str, List[float]] = {}

    def _ensure_node_embeddings(self) -> None:
        version = self.store.get_store_version()
        if version == self._embedded_version and self._node_embeddings:
            return
        g = self.projections.full_graph()
        self._node_embeddings.clear()
        if g.number_of_nodes() == 0:
            self._embedded_version = version
            return
        node_ids = list(g.nodes)
        texts = [
            f"{g.nodes[nid].get('label', nid)}: {g.nodes[nid].get('description', '')}".strip(": ")
            for nid in node_ids
        ]
        vecs = self.vector_store.embed_texts(texts)
        for nid, vec in zip(node_ids, vecs):
            self._node_embeddings[nid] = vec
        self._embedded_version = version

    def _find_seed_concepts(self, prompt: str, *, top_k: int = 3) -> List[str]:
        self._ensure_node_embeddings()
        if not self._node_embeddings:
            return []
        q = np.array(self.vector_store.embed_texts([prompt])[0], dtype=float)
        q_norm = float(np.linalg.norm(q))
        if q_norm == 0.0:
            return []

        scored: list[tuple[str, float]] = []
        for nid, emb in self._node_embeddings.items():
            e = np.array(emb, dtype=float)
            e_norm = float(np.linalg.norm(e))
            if e_norm == 0.0:
                continue
            sim = float(np.dot(q, e) / (q_norm * e_norm))
            scored.append((nid, sim))
        scored.sort(key=lambda item: item[1], reverse=True)
        return [nid for nid, sim in scored[:top_k] if sim > 0.3]

    def retrieve_context(
        self,
        prompt: str,
        *,
        top_k: int = 5,
        course: Optional[str] = None,
        use_graph: bool = True,
    ) -> Dict[str, Any]:
        """Retrieves matching note chunks and a bounded 1-hop atlas subgraph."""
        chunks = self.vector_store.search_similar(
            prompt, top_k=top_k, course=course, query_type="hybrid"
        )
        chunk_lines = [
            f"[Chunk {idx} — {c.get('source', 'Note')} ({c.get('course', '')})]\n{c.get('text', '')}"
            for idx, c in enumerate(chunks, start=1)
        ]

        subgraph: Dict[str, Any] = {
            "nodes": [],
            "edges": [],
            "equivalence_clusters": [],
            "stats": {"nodes": 0, "edges": 0},
        }
        graph_lines: List[str] = []
        if use_graph:
            seeds = self._find_seed_concepts(prompt, top_k=3)
            if seeds:
                subgraph = self.projections.neighborhood(seeds, hops=1, projection="all")
                id_to_label = {n["id"]: n["label"] for n in subgraph["nodes"]}
                for node in subgraph["nodes"]:
                    role_tag = f" ({node['role']})" if node.get("role") else ""
                    desc = f": {node['description']}" if node.get("description") else ""
                    graph_lines.append(
                        f"- [{node['kind']}{role_tag}] {node['label']}{desc}"
                    )
                for edge in subgraph["edges"]:
                    src = id_to_label.get(edge["source"], edge["source"])
                    tgt = id_to_label.get(edge["target"], edge["target"])
                    graph_lines.append(f"  * {src} -[{edge['relation']}]-> {tgt}")

        parts: List[str] = []
        if chunk_lines:
            parts.append("EXCERPTS:\n" + "\n\n".join(chunk_lines))
        if graph_lines:
            parts.append("CONCEPT ATLAS SUBGRAPH:\n" + "\n".join(graph_lines))

        return {
            "context_text": "\n\n".join(parts) if parts else "No matching vault or atlas context found.",
            "cited_chunks": [
                {"id": c.get("id"), "source": c.get("source"), "course": c.get("course")}
                for c in chunks
            ],
            "cited_concepts": [
                {"id": n["id"], "label": n["label"], "kind": n["kind"], "role": n.get("role")}
                for n in subgraph["nodes"]
            ],
            "subgraph": subgraph,
        }

    def query(
        self,
        prompt: str,
        *,
        top_k: int = 5,
        course: Optional[str] = None,
        use_graph: bool = True,
        temperature: float = 0.2,
    ) -> Dict[str, Any]:
        """Synthesizes an answer grounded in retrieved chunks and the 1-hop atlas subgraph."""
        retrieved = self.retrieve_context(
            prompt, top_k=top_k, course=course, use_graph=use_graph
        )
        full_prompt = TUTOR_PROMPT_TEMPLATE.format(
            context_text=retrieved["context_text"],
            prompt=prompt,
        )

        def try_gemini(client: Any, model_name: str) -> str:
            from google.genai import types

            resp = client.models.generate_content(
                model=model_name,
                contents=full_prompt,
                config=types.GenerateContentConfig(temperature=temperature),
            )
            text = (resp.text or "").strip()
            if not text:
                raise RuntimeError("Empty Gemini response.")
            return text

        def try_ollama(model: str) -> Optional[str]:
            return get_ollama_client().chat(
                prompt=full_prompt, model=model, temperature=temperature
            )

        answer, method = with_gemini_then_ollama(try_gemini, try_ollama)
        if answer is None:
            answer = (
                "No LLM provider is currently available. Retrieved context:\n\n"
                + retrieved["context_text"]
            )

        return {
            "answer": answer,
            "synthesis_method": method,
            "cited_concepts": retrieved["cited_concepts"],
            "cited_chunks": retrieved["cited_chunks"],
            "subgraph": retrieved["subgraph"],
        }
