"""Non-blocking background PDF ingestion job endpoints."""

from pathlib import Path
from typing import Optional

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile

from src.config import get_settings

router = APIRouter(prefix="/api/v1/ingest", tags=["ingest"])


@router.post("/jobs", status_code=202)
async def create_ingest_job(
    request: Request,
    file: UploadFile = File(...),
    course: str = Form(...),
    ocr_mode: Optional[str] = Form(None),
    dpi: int = Form(200),
    auto_index: bool = Form(True),
):
    filename = file.filename or ""
    if not filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=400, detail="Only PDF files are supported.")

    settings = get_settings()
    temp_dir = settings.storage_path / "temp_uploads"
    temp_dir.mkdir(parents=True, exist_ok=True)
    safe_name = Path(filename).name
    temp_pdf = temp_dir / safe_name
    temp_pdf.write_bytes(await file.read())

    pipeline_factory = request.app.state.pipeline_factory
    extractor = request.app.state.extractor
    vector_store = request.app.state.vector_store
    jobs = request.app.state.jobs

    def _run_job(update_progress):
        try:
            update_progress({"stage": "ocr", "filename": safe_name})
            pipeline = pipeline_factory(ocr_mode)
            note_path = pipeline.process_pdf(
                temp_pdf,
                course_name=course,
                dpi=dpi,
                progress_cb=lambda cur, tot, st: update_progress(
                    {"stage": st, "page": cur, "total_pages": tot}
                ),
            )
            result = {"note_path": str(note_path), "course": course, "indexed": False}
            if auto_index:
                update_progress({"stage": "indexing_atlas"})
                rel_path = f"{course}/{note_path.name}"
                report = extractor.index_note(
                    note_path, course=course, rel_path=rel_path, use_llm=True
                )
                from src.tutor.chunker import chunk_math_markdown

                chunks = chunk_math_markdown(
                    note_path.read_text(encoding="utf-8"), course, note_path.name
                )
                vector_chunks = vector_store.add_chunks(chunks) if chunks else 0
                result.update(
                    {
                        "indexed": True,
                        "concepts_resolved": report.concepts_resolved,
                        "edges_written": report.edges_written,
                        "vector_chunks": vector_chunks,
                    }
                )
            return result
        finally:
            if temp_pdf.exists():
                temp_pdf.unlink()

    job_id = jobs.submit("ingest", _run_job)
    return {"job_id": job_id, "status": "queued"}


@router.get("/jobs/{job_id}")
def get_ingest_job(request: Request, job_id: str):
    job = request.app.state.jobs.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail=f"Ingest job not found: {job_id}")
    return job
