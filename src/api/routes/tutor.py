"""Hybrid RAG + bounded atlas tutor query endpoint."""

from typing import Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

router = APIRouter(prefix="/api/v1/tutor", tags=["tutor"])


class TutorQueryRequest(BaseModel):
    prompt: str = Field(..., min_length=1)
    course: Optional[str] = None
    top_k: int = Field(default=5, ge=1, le=20)
    use_graph: bool = True
    temperature: float = Field(default=0.2, ge=0.0, le=1.0)


@router.post("/query")
def query_tutor(request: Request, payload: TutorQueryRequest):
    if not payload.prompt.strip():
        raise HTTPException(status_code=400, detail="Query prompt cannot be empty.")
    return request.app.state.tutor.query(
        payload.prompt,
        top_k=payload.top_k,
        course=payload.course,
        use_graph=payload.use_graph,
        temperature=payload.temperature,
    )
