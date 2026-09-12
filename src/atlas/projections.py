"""Version-cached read-only NetworkX projections over AtlasStore."""

from collections import deque
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set

import networkx as nx

from src.atlas.schema import RelationFamily, RelationType
from src.atlas.store import AtlasStore


class AtlasProjections:
    """Maintains lazy read-only NetworkX views (`prereq`, `spec`, `equiv`, `all`)."""

    def __init__(self, store: AtlasStore) -> None:
        self.store = store
        self._cached_version: int = -1
        self._full: nx.DiGraph = nx.DiGraph()
        self._prereq: nx.DiGraph = nx.DiGraph()
        self._spec: nx.DiGraph = nx.DiGraph()
        self._equiv: nx.Graph = nx.Graph()

    def _refresh_if_stale(self) -> None:
        version = self.store.get_store_version()
        if version == self._cached_version:
            return

        full = nx.DiGraph()
        prereq = nx.DiGraph()
        spec = nx.DiGraph()
        equiv = nx.Graph()

        with self.store.connect() as conn:
            concept_rows = conn.execute(
                """
                SELECT
                    c.id,
                    c.label,
                    c.kind,
                    c.role,
                    c.description,
                    c.msc_code,
                    c.authority,
                    c.status,
                    c.is_symbolic,
                    COUNT(m.id) AS mention_count,
                    GROUP_CONCAT(DISTINCT n.course) AS courses_csv
                FROM concepts c
                JOIN mentions m ON m.concept_id = c.id
                JOIN sections s ON s.id = m.section_id
                JOIN notes n ON n.id = s.note_id
                GROUP BY c.id
                """
            ).fetchall()

            for row in concept_rows:
                courses = sorted(
                    c for c in str(row["courses_csv"] or "").split(",") if c
                )
                attrs = {
                    "id": row["id"],
                    "label": row["label"],
                    "kind": row["kind"],
                    "role": row["role"],
                    "description": row["description"],
                    "msc_code": row["msc_code"],
                    "authority": row["authority"],
                    "status": row["status"],
                    "is_symbolic": bool(row["is_symbolic"]),
                    "mention_count": int(row["mention_count"]),
                    "courses": courses,
                }
                for graph in (full, prereq, spec, equiv):
                    graph.add_node(row["id"], **attrs)

            edge_rows = conn.execute(
                """
                SELECT
                    e.id,
                    e.source_id,
                    e.target_id,
                    e.relation,
                    e.family,
                    COUNT(ee.id) AS evidence_count,
                    MAX(ee.quote) AS sample_quote
                FROM edges e
                LEFT JOIN edge_evidence ee ON ee.edge_id = e.id
                GROUP BY e.id
                """
            ).fetchall()

            for row in edge_rows:
                src = row["source_id"]
                tgt = row["target_id"]
                if not full.has_node(src) or not full.has_node(tgt):
                    continue
                edge_attrs = {
                    "relation": row["relation"],
                    "family": row["family"],
                    "evidence_count": int(row["evidence_count"]),
                    "quote": row["sample_quote"] or "",
                }
                full.add_edge(src, tgt, **edge_attrs)
                if row["family"] == RelationFamily.PREREQ.value:
                    prereq.add_edge(src, tgt, **edge_attrs)
                elif row["family"] == RelationFamily.SPEC.value:
                    spec.add_edge(src, tgt, **edge_attrs)
                elif row["family"] == RelationFamily.EQUIV.value:
                    equiv.add_edge(src, tgt, **edge_attrs)

        self._full = full
        self._prereq = prereq
        self._spec = spec
        self._equiv = equiv
        self._cached_version = version

    def full_graph(self) -> nx.DiGraph:
        self._refresh_if_stale()
        return self._full

    def prereq_graph(self) -> nx.DiGraph:
        self._refresh_if_stale()
        return self._prereq

    def spec_graph(self) -> nx.DiGraph:
        self._refresh_if_stale()
        return self._spec

    def equiv_graph(self) -> nx.Graph:
        self._refresh_if_stale()
        return self._equiv

    def _select_graph(self, projection: str) -> nx.Graph | nx.DiGraph:
        if projection == RelationFamily.PREREQ.value:
            return self.prereq_graph()
        if projection == RelationFamily.SPEC.value:
            return self.spec_graph()
        if projection == RelationFamily.EQUIV.value:
            return self.equiv_graph()
        return self.full_graph()

    def equivalence_clusters(self) -> List[List[str]]:
        """Returns equivalence classes formed by EQUIVALENT_TO edges."""
        g_equiv = self.equiv_graph()
        eq_only = nx.Graph()
        for u, v, data in g_equiv.edges(data=True):
            if data.get("relation") == RelationType.EQUIVALENT_TO.value:
                eq_only.add_edge(u, v)
        clusters = [sorted(comp) for comp in nx.connected_components(eq_only) if len(comp) >= 2]
        clusters.sort()
        return clusters

    def neighborhood(
        self,
        seed_ids: Sequence[str],
        *,
        hops: int = 1,
        projection: str = "all",
    ) -> Dict[str, Any]:
        """Bounded BFS neighborhood around valid seed IDs."""
        g = self._select_graph(projection)
        visited: Set[str] = {sid for sid in seed_ids if g.has_node(sid)}
        queue: deque[tuple[str, int]] = deque((sid, 0) for sid in sorted(visited))

        while queue:
            node, depth = queue.popleft()
            if depth >= hops:
                continue
            neighbors: Iterable[str]
            if isinstance(g, nx.DiGraph):
                neighbors = list(g.successors(node)) + list(g.predecessors(node))
            else:
                neighbors = list(g.neighbors(node))
            for nxt in neighbors:
                if nxt not in visited:
                    visited.add(nxt)
                    queue.append((nxt, depth + 1))

        return self._serialize_subset(g, visited, projection=projection)

    def serialize(
        self,
        *,
        projection: str = "all",
        course: Optional[str] = None,
        kind: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Serializes a projection in the `/api/v1/atlas/graph` payload shape."""
        g = self._select_graph(projection)
        keep: Set[str] = set()
        for nid, attrs in g.nodes(data=True):
            if course and course not in attrs.get("courses", []):
                continue
            if kind and attrs.get("kind") != kind:
                continue
            keep.add(nid)
        return self._serialize_subset(g, keep, projection=projection)

    def _serialize_subset(
        self,
        g: nx.Graph | nx.DiGraph,
        node_ids: Set[str],
        *,
        projection: str,
    ) -> Dict[str, Any]:
        nodes = [
            {"id": nid, **g.nodes[nid]}
            for nid in sorted(node_ids)
            if g.has_node(nid)
        ]
        edges = [
            {"source": u, "target": v, **data}
            for u, v, data in g.edges(data=True)
            if u in node_ids and v in node_ids
        ]
        clusters = [
            c for c in self.equivalence_clusters() if any(cid in node_ids for cid in c)
        ]
        return {
            "version": self._cached_version,
            "projection": projection,
            "nodes": nodes,
            "edges": edges,
            "equivalence_clusters": clusters,
            "stats": {"nodes": len(nodes), "edges": len(edges)},
        }
