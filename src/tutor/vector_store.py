"""Embedded LanceDB + FastEmbed vector store with strict SQL-literal escaping."""

from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import lancedb
from lancedb.index import FTS

from src.config import get_settings
from src.log import log


def quote_lance_literal(value: str) -> str:
    """Safely quotes a string literal for LanceDB SQL predicates, rejecting control chars."""
    if any(ord(ch) < 32 for ch in value):
        raise ValueError("Filter value contains forbidden control characters.")
    escaped = value.replace("'", "''")
    return f"'{escaped}'"


class LocalVectorStore:
    """Lazy-initialized LanceDB store with optional embedder injection for isolated tests."""

    def __init__(
        self,
        db_path: Optional[Path] = None,
        *,
        embedder: Optional[Callable[[List[str]], List[List[float]]]] = None,
    ) -> None:
        self._db_path = db_path
        self._custom_embedder = embedder
        self._fastembed_model: Any = None
        self._db: Any = None
        self._table: Any = None
        self.table_name = "notes"

    @property
    def db_path(self) -> Path:
        if self._db_path is not None:
            return self._db_path
        return get_settings().lancedb_path

    def _get_embedder(self) -> Callable[[List[str]], List[List[float]]]:
        if self._custom_embedder is not None:
            return self._custom_embedder
        if self._fastembed_model is None:
            from fastembed import TextEmbedding

            model_name = get_settings().embed_model
            try:
                self._fastembed_model = TextEmbedding(
                    model_name=model_name,
                    providers=["CUDAExecutionProvider", "CPUExecutionProvider"],
                )
            except (RuntimeError, ValueError, OSError):
                self._fastembed_model = TextEmbedding(model_name=model_name)
        return lambda texts: [
            emb.tolist() if hasattr(emb, "tolist") else list(emb)
            for emb in self._fastembed_model.embed(texts)
        ]

    def embed_texts(self, texts: List[str]) -> List[List[float]]:
        if not texts:
            return []
        return self._get_embedder()(texts)

    def _ensure_table(self):
        if self._table is not None:
            return self._table
        self.db_path.mkdir(parents=True, exist_ok=True)
        self._db = lancedb.connect(str(self.db_path))
        try:
            tbl = self._db.open_table(self.table_name)
            _ = tbl.count_rows()
            self._table = tbl
            return tbl
        except (FileNotFoundError, ValueError, RuntimeError, OSError):
            init_vec = self.embed_texts(["Initialization text"])[0]
            dummy = [
                {
                    "id": "init_0",
                    "text": "Initialization text",
                    "course": "init",
                    "source": "init.md",
                    "vector": init_vec,
                }
            ]
            tbl = self._db.create_table(self.table_name, data=dummy, mode="overwrite")
            self._create_fts_index_safe(tbl)
            self._table = tbl
            return tbl

    def _create_fts_index_safe(self, table: Any = None) -> None:
        tbl = table or self._table
        if tbl is None:
            return
        try:
            tbl.create_index("text", config=FTS(), replace=True)
        except (ValueError, RuntimeError, OSError) as exc:
            log.debug(f"LanceDB FTS index skipped: {exc}")

    def add_chunks(self, chunks: List[Dict[str, str]]) -> int:
        """Idempotently inserts chunks after deleting prior rows for the same `source`."""
        if not chunks:
            return 0
        tbl = self._ensure_table()
        sources = {c.get("source", "") for c in chunks if c.get("source")}
        for source in sources:
            tbl.delete(f"source = {quote_lance_literal(source)}")

        texts = [c["text"] for c in chunks]
        vectors = self.embed_texts(texts)
        records = [
            {
                "id": c.get("id", ""),
                "text": c.get("text", ""),
                "course": c.get("course", "General"),
                "source": c.get("source", ""),
                "vector": vec,
            }
            for c, vec in zip(chunks, vectors)
        ]
        tbl.add(records)
        self._create_fts_index_safe(tbl)
        return len(records)

    def search_similar(
        self,
        query: str,
        *,
        top_k: int = 5,
        course: Optional[str] = None,
        query_type: str = "hybrid",
    ) -> List[Dict[str, Any]]:
        """Searches similar chunks using escaped course predicates."""
        tbl = self._ensure_table()
        query_vec = self.embed_texts([query])[0]

        def _run(mode: str) -> List[Dict[str, Any]]:
            if mode == "hybrid":
                q = tbl.search(query_type="hybrid").vector(query_vec).text(query).limit(top_k)
            else:
                q = tbl.search(query_vec).limit(top_k)
            if course and course.lower() not in ("all", "all courses", ""):
                q = q.where(f"course = {quote_lance_literal(course)}")
            return q.to_list()

        try:
            rows = _run(query_type)
        except (ValueError, RuntimeError, OSError):
            if query_type == "hybrid":
                rows = _run("vector")
            else:
                raise
        return [r for r in rows if r.get("id") != "init_0"]

    def get_stats(self) -> Dict[str, Any]:
        if not self.db_path.exists():
            return {"total_chunks": 0, "courses": [], "db_path": str(self.db_path)}
        tbl = self._ensure_table()
        rows = tbl.to_pandas() if hasattr(tbl, "to_pandas") else None
        total = int(tbl.count_rows())
        courses: list[str] = []
        if rows is not None and "course" in rows:
            courses = sorted({str(c) for c in rows["course"].tolist() if c and c != "init"})
        return {
            "total_chunks": max(0, total - (1 if total > 0 and not courses else 0)),
            "courses": courses,
            "embed_model": get_settings().embed_model,
            "db_path": str(self.db_path),
        }
