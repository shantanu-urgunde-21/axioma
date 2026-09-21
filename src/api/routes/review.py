"""Curation review-queue endpoints (merge, keep_distinct, confirm, dismiss, drop_edge)."""

from typing import Literal, Optional

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel

router = APIRouter(prefix="/api/v1/review", tags=["review"])


class ReviewResolveRequest(BaseModel):
    action: Literal["merge", "keep_distinct", "confirm", "dismiss", "drop_edge"]
    target_concept_id: Optional[str] = None


@router.get("")
def list_review_items(
    request: Request,
    status: str = Query("open"),
    kind: Optional[str] = None,
):
    store = request.app.state.store
    items = store.list_reviews(status=status, kind=kind)
    ids = {
        cid
        for item in items
        for cid in (item.get("concept_id"), item.get("candidate_id"))
        if cid
    }
    concepts_by_id: dict[str, dict] = {}
    if ids:
        placeholders = ",".join("?" for _ in ids)
        with store.connect() as conn:
            rows = conn.execute(
                f"SELECT id, label, kind, role, description, msc_code FROM concepts WHERE id IN ({placeholders})",
                tuple(ids),
            ).fetchall()
            concepts_by_id = {str(r["id"]): dict(r) for r in rows}

    enriched = []
    for item in items:
        enriched.append(
            {
                **item,
                "source_concept": concepts_by_id.get(item.get("concept_id") or ""),
                "target_concept": concepts_by_id.get(item.get("candidate_id") or ""),
            }
        )
    return {"items": enriched}


@router.post("/{review_id}/resolve")
def resolve_review_item(
    request: Request,
    review_id: int,
    payload: ReviewResolveRequest,
):
    store = request.app.state.store
    with store.connect() as conn:
        row = conn.execute("SELECT * FROM review_queue WHERE id = ?", (review_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail=f"Review item not found: {review_id}")
        item = dict(row)

    if payload.action == "merge":
        src_id = item.get("concept_id")
        dst_id = payload.target_concept_id or item.get("candidate_id")
        if not src_id or not dst_id:
            raise HTTPException(status_code=400, detail="Merge requires source and target concept IDs.")
        try:
            store.merge_concepts(src_id, dst_id, review_id=review_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    elif payload.action == "keep_distinct":
        id_a = item.get("concept_id")
        id_b = payload.target_concept_id or item.get("candidate_id")
        if not id_a or not id_b:
            raise HTTPException(status_code=400, detail="Distinct requires two concept IDs.")
        store.mark_distinct(id_a, id_b, review_id=review_id)
    elif payload.action == "confirm":
        cid = item.get("concept_id")
        with store.connect() as conn:
            if cid:
                conn.execute("UPDATE concepts SET status = 'confirmed' WHERE id = ?", (cid,))
            conn.execute("UPDATE review_queue SET status = 'confirmed' WHERE id = ?", (review_id,))
            store.bump_store_version(conn)
    elif payload.action == "drop_edge":
        src_id = item.get("concept_id")
        tgt_id = item.get("candidate_id")
        with store.connect() as conn:
            if src_id and tgt_id:
                conn.execute(
                    "DELETE FROM edges WHERE source_id = ? AND target_id = ?",
                    (src_id, tgt_id),
                )
            conn.execute("UPDATE review_queue SET status = 'dismissed' WHERE id = ?", (review_id,))
            store.bump_store_version(conn)
    else:
        store.dismiss_review(review_id)

    return {"status": "resolved", "action": payload.action, "store_version": store.get_store_version()}
