"""System status and background index rebuild endpoints."""

from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from src.config import get_settings
from src.llm.ollama import get_ollama_client
from src.tutor.chunker import chunk_math_markdown

router = APIRouter(prefix="/api/v1/system", tags=["system"])


class RebuildRequest(BaseModel):
    target: Literal["atlas", "vectors"]
    force: bool = False
    use_llm: bool = True


@router.post("/rebuild", status_code=202)
def trigger_rebuild(request: Request, payload: RebuildRequest):
    vault = request.app.state.vault
    store = request.app.state.store
    extractor = request.app.state.extractor
    vector_store = request.app.state.vector_store
    jobs = request.app.state.jobs

    def _run(update_progress):
        if payload.target == "atlas":
            if payload.force:
                notes = vault.list_notes()
                deleted_ids: list[str] = []
            else:
                notes, deleted_ids = vault.find_stale_and_deleted(store)
            if deleted_ids:
                with store.connect() as conn:
                    for nid in deleted_ids:
                        store.delete_note(conn, nid)
            indexed = 0
            total = len(notes)
            for idx, note in enumerate(notes, start=1):
                update_progress({"stage": "atlas", "current": idx, "total": total})
                extractor.index_note(
                    note.abs_path,
                    course=note.course,
                    rel_path=note.rel_path,
                    msc_prefix=note.frontmatter.get("msc_prefix"),
                    use_llm=payload.use_llm,
                )
                indexed += 1
            return {"target": "atlas", "indexed_notes": indexed, "deleted_notes": len(deleted_ids)}

        notes = vault.list_notes()
        total_chunks = 0
        for idx, note in enumerate(notes, start=1):
            update_progress({"stage": "vectors", "current": idx, "total": len(notes)})
            chunks = chunk_math_markdown(
                note.abs_path.read_text(encoding="utf-8"), note.course, note.abs_path.name
            )
            if chunks:
                total_chunks += vector_store.add_chunks(chunks)
        return {"target": "vectors", "chunks": total_chunks}

    job_id = jobs.submit(f"rebuild:{payload.target}", _run)
    return {"job_id": job_id, "status": "queued", "target": payload.target}


@router.get("/jobs/{job_id}")
def get_rebuild_job(request: Request, job_id: str):
    job = request.app.state.jobs.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"Job not found: {job_id}")
    return job


@router.get("/status")
def get_system_status(request: Request):
    settings = get_settings()
    store = request.app.state.store
    vector_store = request.app.state.vector_store
    ollama = get_ollama_client()
    return {
        "version": "0.2.0",
        "store_version": store.get_store_version(),
        "counts": store.stats(),
        "vector_store": vector_store.get_stats(),
        "ollama": {
            "available": ollama.is_available(timeout=0.5),
            "host": settings.ollama_base_url,
        },
        "config": {
            "gemini_model": settings.gemini_model,
            "embed_model": settings.embed_model,
            "ocr_provider": settings.ocr_provider,
            "vault_path": str(settings.vault_path),
            "storage_path": str(settings.storage_path),
        },
    }
