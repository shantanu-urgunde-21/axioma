"""Atlas graph, concept inspector, neighborhood, and health endpoints."""

from typing import Optional

from fastapi import APIRouter, HTTPException, Query, Request

from src.atlas.health import compute_health

router = APIRouter(prefix="/api/v1/atlas", tags=["atlas"])


@router.get("/graph")
def get_atlas_graph(
    request: Request,
    projection: str = Query("all", pattern="^(all|prereq|spec|equiv)$"),
    course: Optional[str] = None,
    kind: Optional[str] = None,
):
    projections = request.app.state.projections
    return projections.serialize(projection=projection, course=course, kind=kind)


@router.get("/concepts/{concept_id}")
def get_concept_detail(request: Request, concept_id: str):
    store = request.app.state.store
    with store.connect() as conn:
        row = conn.execute("SELECT * FROM concepts WHERE id = ?", (concept_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Concept not found: {concept_id}")

        alias_rows = conn.execute(
            "SELECT surface_key, scope, scope_ref FROM aliases WHERE concept_id = ? ORDER BY scope, scope_ref",
            (concept_id,),
        ).fetchall()

        mention_rows = conn.execute(
            """
            SELECT m.surface_text, m.quote, m.extraction_method,
                   s.heading, n.rel_path, n.course, n.title
            FROM mentions m
            JOIN sections s ON s.id = m.section_id
            JOIN notes n ON n.id = s.note_id
            WHERE m.concept_id = ?
            ORDER BY n.rel_path, s.ordinal
            """,
            (concept_id,),
        ).fetchall()

        outgoing_rows = conn.execute(
            """
            SELECT e.target_id AS other_id, c.label AS other_label, c.kind AS other_kind,
                   e.relation, e.family, MAX(ee.quote) AS quote
            FROM edges e
            JOIN concepts c ON c.id = e.target_id
            LEFT JOIN edge_evidence ee ON ee.edge_id = e.id
            WHERE e.source_id = ?
            GROUP BY e.id
            ORDER BY e.relation, c.label
            """,
            (concept_id,),
        ).fetchall()

        incoming_rows = conn.execute(
            """
            SELECT e.source_id AS other_id, c.label AS other_label, c.kind AS other_kind,
                   e.relation, e.family, MAX(ee.quote) AS quote
            FROM edges e
            JOIN concepts c ON c.id = e.source_id
            LEFT JOIN edge_evidence ee ON ee.edge_id = e.id
            WHERE e.target_id = ?
            GROUP BY e.id
            ORDER BY e.relation, c.label
            """,
            (concept_id,),
        ).fetchall()

    return {
        "concept": {
            "id": row["id"],
            "label": row["label"],
            "kind": row["kind"],
            "role": row["role"],
            "description": row["description"],
            "msc_code": row["msc_code"],
            "authority": row["authority"],
            "status": row["status"],
            "is_symbolic": bool(row["is_symbolic"]),
        },
        "aliases": [
            {"surface_key": r["surface_key"], "scope": r["scope"], "scope_ref": r["scope_ref"]}
            for r in alias_rows
        ],
        "mentions": [
            {
                "surface_text": r["surface_text"],
                "quote": r["quote"],
                "extraction_method": r["extraction_method"],
                "heading": r["heading"],
                "rel_path": r["rel_path"],
                "course": r["course"],
                "note_title": r["title"],
            }
            for r in mention_rows
        ],
        "outgoing_edges": [dict(r) for r in outgoing_rows],
        "incoming_edges": [dict(r) for r in incoming_rows],
    }


@router.get("/neighborhood")
def get_neighborhood(
    request: Request,
    seeds: str = Query(..., description="Comma-separated concept IDs"),
    hops: int = Query(1, ge=1, le=3),
    projection: str = Query("all", pattern="^(all|prereq|spec|equiv)$"),
):
    seed_list = [s.strip() for s in seeds.split(",") if s.strip()]
    if not seed_list:
        raise HTTPException(status_code=400, detail="At least one seed concept ID is required.")
    return request.app.state.projections.neighborhood(
        seed_list, hops=hops, projection=projection
    )


@router.get("/health")
def get_atlas_health(request: Request):
    return compute_health(request.app.state.store, request.app.state.projections)
