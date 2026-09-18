"""Thread-pool background job manager for long-running OCR and index rebuilds."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timezone
import threading
from typing import Any, Callable, Dict, Optional
import uuid


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class JobState:
    job_id: str
    kind: str
    status: str = "queued"
    progress: Dict[str, Any] = field(default_factory=dict)
    result: Optional[Dict[str, Any]] = None
    error: Optional[str] = None
    created_at: str = field(default_factory=_utc_now)
    updated_at: str = field(default_factory=_utc_now)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "job_id": self.job_id,
            "kind": self.kind,
            "status": self.status,
            "progress": dict(self.progress),
            "result": self.result,
            "error": self.error,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


class JobManager:
    """Bounded thread-pool job runner with thread-safe progress tracking."""

    def __init__(self, max_workers: int = 2) -> None:
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="atlas-job")
        self._lock = threading.Lock()
        self._jobs: Dict[str, JobState] = {}

    def submit(
        self,
        kind: str,
        fn: Callable[[Callable[[Dict[str, Any]], None]], Dict[str, Any]],
    ) -> str:
        job_id = uuid.uuid4().hex[:12]
        state = JobState(job_id=job_id, kind=kind, status="queued")
        with self._lock:
            self._jobs[job_id] = state

        def _update_progress(payload: Dict[str, Any]) -> None:
            with self._lock:
                st = self._jobs[job_id]
                st.progress.update(payload)
                st.updated_at = _utc_now()

        def _runner() -> None:
            with self._lock:
                st = self._jobs[job_id]
                st.status = "running"
                st.updated_at = _utc_now()
            try:
                res = fn(_update_progress)
                with self._lock:
                    st = self._jobs[job_id]
                    st.status = "completed"
                    st.result = res
                    st.updated_at = _utc_now()
            except Exception as exc:
                with self._lock:
                    st = self._jobs[job_id]
                    st.status = "failed"
                    st.error = str(exc)
                    st.updated_at = _utc_now()

        self._executor.submit(_runner)
        return job_id

    def get(self, job_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            state = self._jobs.get(job_id)
            return state.to_dict() if state else None

    def shutdown(self, wait: bool = False) -> None:
        self._executor.shutdown(wait=wait)
