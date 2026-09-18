"""Vault courses, notes listing, and traversal-safe note reader endpoints."""

from typing import Optional

from fastapi import APIRouter, HTTPException, Query, Request

router = APIRouter(prefix="/api/v1/vault", tags=["vault"])


@router.get("/courses")
def list_vault_courses(request: Request):
    vault = request.app.state.vault
    notes = vault.list_notes()
    counts: dict[str, int] = {c: 0 for c in vault.list_courses()}
    for note in notes:
        counts[note.course] = counts.get(note.course, 0) + 1
    return {
        "courses": [
            {"name": name, "note_count": counts[name]}
            for name in sorted(counts)
        ]
    }


@router.get("/notes")
def list_vault_notes(request: Request, course: Optional[str] = None):
    vault = request.app.state.vault
    notes = vault.list_notes(course=course)
    return {
        "notes": [
            {
                "course": n.course,
                "rel_path": n.rel_path,
                "title": n.title,
                "sha256": n.sha256,
            }
            for n in notes
        ]
    }


@router.get("/note")
def read_vault_note(request: Request, rel_path: str = Query(...)):
    vault = request.app.state.vault
    store = request.app.state.store
    try:
        meta, body = vault.read_note(rel_path)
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
