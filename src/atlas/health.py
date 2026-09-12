"""Read-only structural health, DAG, specificity, and isolate diagnostics."""

from collections import Counter
from typing import Any, Dict, Optional

import networkx as nx

from src.atlas.projections import AtlasProjections
from src.atlas.store import AtlasStore


def _cycle_count(graph: nx.DiGraph) -> int:
    if nx.is_directed_acyclic_graph(graph):
        return 0
    if graph.number_of_nodes() < 500:
        return sum(1 for _ in nx.simple_cycles(graph))
    return -1


def compute_health(
    store: AtlasStore, projections: Optional[AtlasProjections] = None
) -> Dict[str, Any]:
    """Computes complete structural telemetry for the Atlas."""
    proj = projections or AtlasProjections(store)
    g_full = proj.full_graph()
    g_prereq = proj.prereq_graph()
    g_spec = proj.spec_graph()

    n_nodes = g_full.number_of_nodes()
    n_edges = g_full.number_of_edges()

    kind_counts = Counter(attrs.get("kind", "Object") for _, attrs in g_full.nodes(data=True))
    role_counts = Counter(
        attrs["role"] for _, attrs in g_full.nodes(data=True) if attrs.get("role")
    )
    relation_counts = Counter(
        data.get("relation", "DEPENDS_ON") for _, _, data in g_full.edges(data=True)
    )
    family_counts = Counter(
        data.get("family", "prereq") for _, _, data in g_full.edges(data=True)
    )

    isolated = sum(1 for _, deg in g_full.degree() if deg == 0)
    components = nx.number_weakly_connected_components(g_full) if n_nodes > 0 else 0

    with store.connect() as conn:
        method_rows = conn.execute(
            "SELECT extraction_method, COUNT(*) AS cnt FROM mentions GROUP BY extraction_method"
        ).fetchall()
    extraction_methods = {str(r["extraction_method"]): int(r["cnt"]) for r in method_rows}

    store_stats = store.stats()
    depends_count = relation_counts.get("DEPENDS_ON", 0)
    depends_ratio = round(depends_count / n_edges, 4) if n_edges > 0 else 0.0
    isolate_ratio = round(isolated / n_nodes, 4) if n_nodes > 0 else 0.0

    return {
        "store_version": store.get_store_version(),
        "notes": store_stats["notes"],
        "nodes": n_nodes,
        "edges": n_edges,
        "is_dag": {
            "prereq": nx.is_directed_acyclic_graph(g_prereq),
            "spec": nx.is_directed_acyclic_graph(g_spec),
        },
        "cycles": {
            "prereq": _cycle_count(g_prereq),
            "spec": _cycle_count(g_spec),
        },
        "connected_components": components,
        "isolated_nodes": isolated,
        "isolate_ratio": isolate_ratio,
        "kinds": dict(kind_counts),
        "roles": dict(role_counts),
        "relations": dict(relation_counts),
        "families": dict(family_counts),
        "depends_on_ratio": depends_ratio,
        "extraction_methods": extraction_methods,
        "equivalence_clusters": len(proj.equivalence_clusters()),
        "review_queue_open": store_stats["review_queue_open"],
    }
