"""Stored notes listing and traversal-safe reader endpoints."""

from typing import Optional

from fastapi import APIRouter, HTTPException, Query, Request

from src.atlas.notes import list_stored_notes, read_stored_note

router = APIRouter(prefix="/api/v1/notes", tags=["notes"])


@router.get("/courses")
def list_courses(request: Request):
    store = request.app.state.store
    counts: dict[str, int] = {}
    with store.connect() as conn:
        for row in conn.execute(
            "SELECT course, COUNT(*) AS cnt FROM notes GROUP BY course"
        ).fetchall():
            counts[str(row["course"])] = int(row["cnt"])
    for note in list_stored_notes():
        counts[note.course] = max(counts.get(note.course, 0), 1)
    return {
        "courses": [
            {"name": name, "note_count": counts[name]}
            for name in sorted(counts)
        ]
    }


@router.get("")
def list_notes(request: Request, course: Optional[str] = None):
    store = request.app.state.store
    by_rel: dict[str, dict] = {}
    with store.connect() as conn:
        if course:
            rows = conn.execute(
                "SELECT course, rel_path, title, sha256 FROM notes WHERE course = ? ORDER BY rel_path",
                (course,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT course, rel_path, title, sha256 FROM notes ORDER BY rel_path"
            ).fetchall()
        for row in rows:
            by_rel[str(row["rel_path"])] = {
                "course": str(row["course"]),
                "rel_path": str(row["rel_path"]),
                "title": str(row["title"]),
                "sha256": str(row["sha256"]),
            }
    for note in list_stored_notes(course=course):
        by_rel[note.rel_path] = {
            "course": note.course,
            "rel_path": note.rel_path,
            "title": note.title,
            "sha256": note.sha256,
        }
    return {"notes": [by_rel[k] for k in sorted(by_rel)]}


@router.get("/read")
def read_note(request: Request, rel_path: str = Query(...)):
    store = request.app.state.store
    try:
        meta, body = read_stored_note(rel_path)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    norm_rel = rel_path.replace("\\", "/")
    with store.connect() as conn:
        rows = conn.execute(
            """
            SELECT m.concept_id, c.label, c.kind, c.role, m.surface_text, s.heading
            FROM mentions m
            JOIN sections s ON s.id = m.section_id
            JOIN notes n ON n.id = s.note_id
            JOIN concepts c ON c.id = m.concept_id
            WHERE n.rel_path = ?
            ORDER BY s.ordinal, m.id
            """,
            (norm_rel,),
        ).fetchall()

    return {
        "rel_path": norm_rel,
        "title": meta.get("title") or norm_rel.rsplit("/", 1)[-1].removesuffix(".md"),
        "frontmatter": meta,
        "content": body,
        "mentions": [dict(r) for r in rows],
    }
