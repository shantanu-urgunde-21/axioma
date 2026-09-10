"""Normalized SQLite store of record (`.storage/atlas.db`) for the Atlas."""

from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
from typing import Any, Dict, Iterator, List, Optional, Tuple

from src.atlas.schema import (
    ConceptKind,
    RELATION_FAMILY,
    RelationType,
    StatementRole,
)
from src.config import get_settings

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS notes (
    id          TEXT PRIMARY KEY,
    course      TEXT NOT NULL,
    rel_path    TEXT NOT NULL UNIQUE,
    title       TEXT NOT NULL,
    sha256      TEXT NOT NULL,
    msc_prefix  TEXT,
    indexed_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sections (
    id          TEXT PRIMARY KEY,
    note_id     TEXT NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
    ordinal     INTEGER NOT NULL,
    heading     TEXT NOT NULL DEFAULT '',
    char_start  INTEGER NOT NULL,
    char_end    INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS msc_taxonomy (
    code        TEXT PRIMARY KEY,
    text        TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT ''
);

CREATE VIRTUAL TABLE IF NOT EXISTS msc_taxonomy_fts USING fts5(
    code UNINDEXED,
    text,
    description,
    content='msc_taxonomy',
    content_rowid='rowid'
);

CREATE TABLE IF NOT EXISTS msc_meta (
    id          INTEGER PRIMARY KEY CHECK (id = 1),
    source      TEXT NOT NULL,
    row_count   INTEGER NOT NULL,
    loaded_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS concepts (
    id          TEXT PRIMARY KEY,
    label       TEXT NOT NULL,
    kind        TEXT NOT NULL CHECK (kind IN ('Object','Statement','Definition','Method','Formula','Proof','Example')),
    role        TEXT CHECK (role IN ('Axiom','Theorem','Lemma','Corollary','Proposition','Conjecture')),
    description TEXT NOT NULL DEFAULT '',
    msc_code    TEXT REFERENCES msc_taxonomy(code),
    authority   TEXT NOT NULL CHECK (authority IN ('wikidata','local')),
    status      TEXT NOT NULL CHECK (status IN ('confirmed','provisional')),
    is_symbolic INTEGER NOT NULL DEFAULT 0 CHECK (is_symbolic IN (0, 1)),
    created_at  TEXT NOT NULL,
    CHECK (role IS NULL OR kind = 'Statement')
);

CREATE TABLE IF NOT EXISTS aliases (
    surface_key TEXT NOT NULL,
    concept_id  TEXT NOT NULL REFERENCES concepts(id) ON DELETE CASCADE,
    scope       TEXT NOT NULL CHECK (scope IN ('document','course','global')),
    scope_ref   TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (surface_key, scope, scope_ref)
);

CREATE TABLE IF NOT EXISTS mentions (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    section_id        TEXT NOT NULL REFERENCES sections(id) ON DELETE CASCADE,
    concept_id        TEXT NOT NULL REFERENCES concepts(id) ON DELETE CASCADE,
    surface_text      TEXT NOT NULL,
    quote             TEXT NOT NULL DEFAULT '',
    extraction_method TEXT NOT NULL CHECK (extraction_method IN ('gemini','ollama','block_parser')),
    UNIQUE (section_id, concept_id, surface_text)
);

CREATE TABLE IF NOT EXISTS edges (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id   TEXT NOT NULL REFERENCES concepts(id) ON DELETE CASCADE,
    target_id   TEXT NOT NULL REFERENCES concepts(id) ON DELETE CASCADE,
    relation    TEXT NOT NULL CHECK (relation IN (
                    'DEPENDS_ON','USES_DEFINITION','HAS_HYPOTHESIS','USES_IN_PROOF',
                    'COROLLARY_OF','PROVED_BY','SPECIAL_CASE_OF','INSTANCE_OF',
                    'EQUIVALENT_TO','CHARACTERIZES'
                )),
    family      TEXT NOT NULL CHECK (family IN ('prereq','spec','equiv')),
    CHECK (source_id != target_id),
    CHECK (relation != 'EQUIVALENT_TO' OR source_id < target_id),
    UNIQUE (source_id, target_id, relation)
);

CREATE TABLE IF NOT EXISTS edge_evidence (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    edge_id           INTEGER NOT NULL REFERENCES edges(id) ON DELETE CASCADE,
    section_id        TEXT NOT NULL REFERENCES sections(id) ON DELETE CASCADE,
    quote             TEXT NOT NULL DEFAULT '',
    extraction_method TEXT NOT NULL CHECK (extraction_method IN ('gemini','ollama','block_parser')),
    UNIQUE (edge_id, section_id)
);

CREATE TABLE IF NOT EXISTS wikidata_cache (
    query_label     TEXT PRIMARY KEY,
    qid             TEXT,
    label           TEXT,
    description     TEXT,
    is_math         INTEGER NOT NULL DEFAULT 0 CHECK (is_math IN (0, 1)),
    candidates_json TEXT NOT NULL DEFAULT '[]',
    checked_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS review_queue (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    kind            TEXT NOT NULL CHECK (kind IN ('new_concept','cross_course_candidate','cycle_conflict')),
    concept_id      TEXT REFERENCES concepts(id) ON DELETE CASCADE,
    candidate_id    TEXT,
    payload_json    TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','merged','kept_distinct','confirmed','dismissed')),
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS distinct_concepts (
    concept_a   TEXT NOT NULL REFERENCES concepts(id) ON DELETE CASCADE,
    concept_b   TEXT NOT NULL REFERENCES concepts(id) ON DELETE CASCADE,
    CHECK (concept_a < concept_b),
    PRIMARY KEY (concept_a, concept_b)
);

CREATE TABLE IF NOT EXISTS store_meta (
    key         TEXT PRIMARY KEY,
    value       TEXT NOT NULL
);
"""

_FTS_TOKEN_RE = re.compile(r"[A-Za-z0-9]{3,}")
_FTS_STOP = frozenset({"the", "and", "for", "with", "that", "this", "from", "into"})


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class AtlasStore:
    """Single SQLite store of record for notes, concepts, mentions, edges, and curation."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self._db_path = db_path
        self._initialized = False

    @property
    def db_path(self) -> Path:
        if self._db_path is not None:
            return self._db_path
        return get_settings().atlas_db_path

    def init_db(self) -> None:
        """Creates schema tables and seeds metadata idempotently."""
        path = self.db_path
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path)
        try:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA busy_timeout = 5000")
            conn.executescript(_SCHEMA_SQL)
            conn.execute(
                "INSERT OR IGNORE INTO store_meta (key, value) VALUES ('store_version', '0')"
            )
            conn.commit()
        finally:
            conn.close()
        self._initialized = True

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        """Yields a transactional SQLite connection with foreign keys enforced."""
        if not self._initialized:
            self.init_db()
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA busy_timeout = 5000")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    # ------------------------------------------------------------------
    # Store version & cascade lifecycle
    # ------------------------------------------------------------------

    def get_store_version(self) -> int:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT value FROM store_meta WHERE key = 'store_version'"
            ).fetchone()
            return int(row["value"]) if row else 0

    def bump_store_version(self, conn: sqlite3.Connection) -> int:
        row = conn.execute(
            "SELECT value FROM store_meta WHERE key = 'store_version'"
        ).fetchone()
        next_ver = (int(row["value"]) if row else 0) + 1
        conn.execute(
            "INSERT OR REPLACE INTO store_meta (key, value) VALUES ('store_version', ?)",
            (str(next_ver),),
        )
        return next_ver

    def upsert_note(
        self,
        conn: sqlite3.Connection,
        *,
        note_id: str,
        course: str,
        rel_path: str,
        title: str,
        sha256: str,
        msc_prefix: Optional[str] = None,
    ) -> None:
        conn.execute(
            """
            INSERT INTO notes (id, course, rel_path, title, sha256, msc_prefix, indexed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                course = excluded.course,
                rel_path = excluded.rel_path,
                title = excluded.title,
                sha256 = excluded.sha256,
                msc_prefix = excluded.msc_prefix,
                indexed_at = excluded.indexed_at
            """,
            (note_id, course, rel_path, title, sha256, msc_prefix, _utc_now()),
        )

    def delete_note(self, conn: sqlite3.Connection, note_id: str) -> Dict[str, int]:
        """Deletes a note (cascading sections, mentions, edge_evidence) and sweeps orphans."""
        conn.execute("DELETE FROM notes WHERE id = ?", (note_id,))
        swept = self.sweep_orphans(conn)
        self.bump_store_version(conn)
        return swept

    def sweep_orphans(self, conn: sqlite3.Connection) -> Dict[str, int]:
        """Deletes 0-evidence edges and 0-mention provisional concepts."""
        cur_edges = conn.execute(
            "DELETE FROM edges WHERE NOT EXISTS ("
            "  SELECT 1 FROM edge_evidence WHERE edge_evidence.edge_id = edges.id"
            ")"
        )
        cur_concepts = conn.execute(
            "DELETE FROM concepts WHERE status = 'provisional' AND NOT EXISTS ("
            "  SELECT 1 FROM mentions WHERE mentions.concept_id = concepts.id"
            ")"
        )
        return {
            "edges_swept": cur_edges.rowcount,
            "concepts_swept": cur_concepts.rowcount,
        }

    def insert_section(
        self,
        conn: sqlite3.Connection,
        *,
        section_id: str,
        note_id: str,
        ordinal: int,
        heading: str,
        char_start: int,
        char_end: int,
    ) -> None:
        conn.execute(
            """
            INSERT OR REPLACE INTO sections (id, note_id, ordinal, heading, char_start, char_end)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (section_id, note_id, ordinal, heading, char_start, char_end),
        )

    # ------------------------------------------------------------------
    # Concepts, aliases, mentions, and edges
    # ------------------------------------------------------------------

    def upsert_concept(
        self,
        conn: sqlite3.Connection,
        *,
        concept_id: str,
        label: str,
        kind: ConceptKind | str,
        role: Optional[StatementRole | str] = None,
        description: str = "",
        msc_code: Optional[str] = None,
        authority: str = "local",
        status: str = "provisional",
        is_symbolic: bool = False,
    ) -> None:
        kind_val = kind.value if isinstance(kind, ConceptKind) else str(kind)
        role_val = role.value if isinstance(role, StatementRole) else role
        conn.execute(
            """
            INSERT INTO concepts (
                id, label, kind, role, description, msc_code, authority, status, is_symbolic, created_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                label = COALESCE(NULLIF(excluded.label, ''), concepts.label),
                kind = excluded.kind,
                role = COALESCE(excluded.role, concepts.role),
                description = CASE
                    WHEN length(excluded.description) > length(concepts.description)
                    THEN excluded.description
                    ELSE concepts.description
                END,
                msc_code = COALESCE(excluded.msc_code, concepts.msc_code),
                authority = CASE
                    WHEN excluded.authority = 'wikidata' THEN 'wikidata'
                    ELSE concepts.authority
                END,
                status = CASE
                    WHEN excluded.status = 'confirmed' THEN 'confirmed'
                    ELSE concepts.status
                END
            """,
            (
                concept_id,
                label,
                kind_val,
                role_val,
                description,
                msc_code,
                authority,
                status,
                1 if is_symbolic else 0,
                _utc_now(),
            ),
        )

    def bind_alias(
        self,
        conn: sqlite3.Connection,
        *,
        surface_key: str,
        concept_id: str,
        scope: str,
        scope_ref: str = "",
    ) -> None:
        conn.execute(
            """
            INSERT OR REPLACE INTO aliases (surface_key, concept_id, scope, scope_ref)
            VALUES (?, ?, ?, ?)
            """,
            (surface_key, concept_id, scope, scope_ref),
        )

    def lookup_alias(
        self,
        conn: sqlite3.Connection,
        *,
        surface_key: str,
        scope: str,
        scope_ref: str = "",
    ) -> Optional[str]:
        row = conn.execute(
            "SELECT concept_id FROM aliases WHERE surface_key = ? AND scope = ? AND scope_ref = ?",
            (surface_key, scope, scope_ref),
        ).fetchone()
        return str(row["concept_id"]) if row else None

    def insert_mention(
        self,
        conn: sqlite3.Connection,
        *,
        section_id: str,
        concept_id: str,
        surface_text: str,
        quote: str = "",
        extraction_method: str = "gemini",
    ) -> None:
        conn.execute(
            """
            INSERT OR IGNORE INTO mentions (section_id, concept_id, surface_text, quote, extraction_method)
            VALUES (?, ?, ?, ?, ?)
            """,
            (section_id, concept_id, surface_text, quote, extraction_method),
        )

    def insert_edge_with_evidence(
        self,
        conn: sqlite3.Connection,
        *,
        source_id: str,
        target_id: str,
        relation: RelationType | str,
        section_id: str,
        quote: str = "",
        extraction_method: str = "gemini",
    ) -> int:
        rel = relation if isinstance(relation, RelationType) else RelationType(relation)
        family = RELATION_FAMILY[rel].value
        conn.execute(
            """
            INSERT OR IGNORE INTO edges (source_id, target_id, relation, family)
            VALUES (?, ?, ?, ?)
            """,
            (source_id, target_id, rel.value, family),
        )
        row = conn.execute(
            "SELECT id FROM edges WHERE source_id = ? AND target_id = ? AND relation = ?",
            (source_id, target_id, rel.value),
        ).fetchone()
        edge_id = int(row["id"])
        conn.execute(
            """
            INSERT OR REPLACE INTO edge_evidence (edge_id, section_id, quote, extraction_method)
            VALUES (?, ?, ?, ?)
            """,
            (edge_id, section_id, quote, extraction_method),
        )
        return edge_id

    # ------------------------------------------------------------------
    # Review queue, merge, and distinct-concept suppression
    # ------------------------------------------------------------------

    def enqueue_review(
        self,
        conn: sqlite3.Connection,
        *,
        kind: str,
        concept_id: Optional[str] = None,
        candidate_id: Optional[str] = None,
        payload: Dict[str, Any],
    ) -> Optional[int]:
        existing = conn.execute(
            """
            SELECT id FROM review_queue
            WHERE status = 'open'
              AND kind = ?
              AND concept_id IS ?
              AND candidate_id IS ?
            """,
            (kind, concept_id, candidate_id),
        ).fetchone()
        if existing:
            return None
        cur = conn.execute(
            """
            INSERT INTO review_queue (kind, concept_id, candidate_id, payload_json, status, created_at)
            VALUES (?, ?, ?, ?, 'open', ?)
            """,
            (kind, concept_id, candidate_id, json.dumps(payload, ensure_ascii=False), _utc_now()),
        )
        return int(cur.lastrowid)

    def list_reviews(
        self, *, status: str = "open", kind: Optional[str] = None
    ) -> List[Dict[str, Any]]:
        with self.connect() as conn:
            if kind:
                rows = conn.execute(
                    "SELECT * FROM review_queue WHERE status = ? AND kind = ? ORDER BY id ASC",
                    (status, kind),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM review_queue WHERE status = ? ORDER BY id ASC",
                    (status,),
                ).fetchall()
            return [
                {
                    "id": int(r["id"]),
                    "kind": r["kind"],
                    "concept_id": r["concept_id"],
                    "candidate_id": r["candidate_id"],
                    "payload": json.loads(r["payload_json"]),
                    "status": r["status"],
                    "created_at": r["created_at"],
                }
                for r in rows
            ]

    def is_distinct(self, conn: sqlite3.Connection, id_a: str, id_b: str) -> bool:
        if id_a == id_b:
            return False
        a, b = sorted((id_a, id_b))
        row = conn.execute(
            "SELECT 1 FROM distinct_concepts WHERE concept_a = ? AND concept_b = ?",
            (a, b),
        ).fetchone()
        return row is not None

    def mark_distinct(
        self, id_a: str, id_b: str, *, review_id: Optional[int] = None
    ) -> None:
        if id_a == id_b:
            raise ValueError("Cannot mark a concept as distinct from itself.")
        a, b = sorted((id_a, id_b))
        with self.connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO distinct_concepts (concept_a, concept_b) VALUES (?, ?)",
                (a, b),
            )
            if review_id is not None:
                conn.execute(
                    "UPDATE review_queue SET status = 'kept_distinct' WHERE id = ?",
                    (review_id,),
                )
            conn.execute(
                """
                UPDATE review_queue SET status = 'kept_distinct'
                WHERE status = 'open'
                  AND kind = 'cross_course_candidate'
                  AND ((concept_id = ? AND candidate_id = ?) OR (concept_id = ? AND candidate_id = ?))
                """,
                (a, b, b, a),
            )

    def dismiss_review(self, review_id: int) -> None:
        with self.connect() as conn:
            conn.execute(
                "UPDATE review_queue SET status = 'dismissed' WHERE id = ?",
                (review_id,),
            )

    def merge_concepts(
        self, src_id: str, dst_id: str, *, review_id: Optional[int] = None
    ) -> None:
        """Merges `src_id` into `dst_id` atomically, repointing aliases, mentions, and edges."""
        if src_id == dst_id:
            raise ValueError("Cannot merge a concept into itself.")
        with self.connect() as conn:
            src_row = conn.execute("SELECT id FROM concepts WHERE id = ?", (src_id,)).fetchone()
            dst_row = conn.execute("SELECT id FROM concepts WHERE id = ?", (dst_id,)).fetchone()
            if not src_row or not dst_row:
                raise ValueError(f"Both concepts must exist to merge ({src_id!r} -> {dst_id!r}).")

            # 1. Repoint aliases directly (PK is (surface_key, scope, scope_ref)).
            conn.execute(
                "UPDATE aliases SET concept_id = ? WHERE concept_id = ?",
                (dst_id, src_id),
            )

            # 2. Repoint mentions.
            conn.execute(
                """
                INSERT OR IGNORE INTO mentions (section_id, concept_id, surface_text, quote, extraction_method)
                SELECT section_id, ?, surface_text, quote, extraction_method
                FROM mentions WHERE concept_id = ?
                """,
                (dst_id, src_id),
            )
            conn.execute("DELETE FROM mentions WHERE concept_id = ?", (src_id,))

            # 3. Repoint incident edges and preserve evidence.
            incident_edges = conn.execute(
                "SELECT id, source_id, target_id, relation, family FROM edges WHERE source_id = ? OR target_id = ?",
                (src_id, src_id),
            ).fetchall()
            for edge in incident_edges:
                new_src = dst_id if edge["source_id"] == src_id else edge["source_id"]
                new_tgt = dst_id if edge["target_id"] == src_id else edge["target_id"]
                if new_src == new_tgt:
                    continue
                if edge["relation"] == RelationType.EQUIVALENT_TO.value and new_src > new_tgt:
                    new_src, new_tgt = new_tgt, new_src
                conn.execute(
                    """
                    INSERT OR IGNORE INTO edges (source_id, target_id, relation, family)
                    VALUES (?, ?, ?, ?)
                    """,
                    (new_src, new_tgt, edge["relation"], edge["family"]),
                )
                target_edge = conn.execute(
                    "SELECT id FROM edges WHERE source_id = ? AND target_id = ? AND relation = ?",
                    (new_src, new_tgt, edge["relation"]),
                ).fetchone()
                if target_edge:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO edge_evidence (edge_id, section_id, quote, extraction_method)
                        SELECT ?, section_id, quote, extraction_method
                        FROM edge_evidence WHERE edge_id = ?
                        """,
                        (int(target_edge["id"]), int(edge["id"])),
                    )

            # 4. Update review_queue before deleting src_id (which cascades its own review rows).
            if review_id is not None:
                conn.execute(
                    "UPDATE review_queue SET status = 'merged' WHERE id = ?",
                    (review_id,),
                )
            conn.execute(
                """
                UPDATE review_queue SET status = 'merged'
                WHERE status = 'open'
                  AND kind = 'cross_course_candidate'
                  AND ((concept_id = ? AND candidate_id = ?) OR (concept_id = ? AND candidate_id = ?))
                """,
                (src_id, dst_id, dst_id, src_id),
            )
            conn.execute(
                "UPDATE review_queue SET concept_id = ? WHERE concept_id = ?",
                (dst_id, src_id),
            )
            conn.execute(
                "UPDATE review_queue SET candidate_id = ? WHERE candidate_id = ?",
                (dst_id, src_id),
            )

            # 5. Delete src_id (cascades old edges, evidence, distinct pairs, and leftover reviews).
            conn.execute("DELETE FROM concepts WHERE id = ?", (src_id,))
            self.bump_store_version(conn)

    # ------------------------------------------------------------------
    # MSC2020 FTS5 seeding & deterministic lookup
    # ------------------------------------------------------------------

    def seed_msc_rows(
        self, rows: List[Tuple[str, str, str]], *, source: str
    ) -> int:
        with self.connect() as conn:
            conn.executemany(
                "INSERT OR REPLACE INTO msc_taxonomy (code, text, description) VALUES (?, ?, ?)",
                rows,
            )
            conn.execute("INSERT INTO msc_taxonomy_fts(msc_taxonomy_fts) VALUES('rebuild')")
            conn.execute(
                "INSERT OR REPLACE INTO msc_meta (id, source, row_count, loaded_at) VALUES (1, ?, ?, ?)",
                (source, len(rows), _utc_now()),
            )
        return len(rows)

    def match_msc_code(
        self,
        label: str,
        description: str = "",
        *,
        fallback_prefix: Optional[str] = None,
    ) -> Optional[str]:
        tokens = [
            tok.lower()
            for tok in _FTS_TOKEN_RE.findall(f"{label} {description}")
            if tok.lower() not in _FTS_STOP
        ]
        with self.connect() as conn:
            if tokens:
                seen = set()
                unique_tokens = []
                for tok in tokens:
                    if tok not in seen:
                        seen.add(tok)
                        unique_tokens.append(f'"{tok}"')
                query = " OR ".join(unique_tokens[:12])
                row = conn.execute(
                    "SELECT code FROM msc_taxonomy_fts WHERE msc_taxonomy_fts MATCH ? "
                    "ORDER BY bm25(msc_taxonomy_fts) LIMIT 1",
                    (query,),
                ).fetchone()
                if row:
                    return str(row["code"])

            if fallback_prefix:
                row = conn.execute(
                    "SELECT code FROM msc_taxonomy WHERE code LIKE ? ORDER BY length(code), code LIMIT 1",
                    (f"{fallback_prefix}%",),
                ).fetchone()
                if row:
                    return str(row["code"])
        return None

    # ------------------------------------------------------------------
    # Telemetry
    # ------------------------------------------------------------------

    def stats(self) -> Dict[str, int]:
        with self.connect() as conn:
            def _count(sql: str) -> int:
                return int(conn.execute(sql).fetchone()[0])

            return {
                "notes": _count("SELECT COUNT(*) FROM notes"),
                "sections": _count("SELECT COUNT(*) FROM sections"),
                "concepts": _count("SELECT COUNT(*) FROM concepts"),
                "concepts_wikidata": _count(
                    "SELECT COUNT(*) FROM concepts WHERE authority = 'wikidata'"
                ),
                "concepts_local": _count(
                    "SELECT COUNT(*) FROM concepts WHERE authority = 'local'"
                ),
                "aliases": _count("SELECT COUNT(*) FROM aliases"),
                "mentions": _count("SELECT COUNT(*) FROM mentions"),
                "edges": _count("SELECT COUNT(*) FROM edges"),
                "edge_evidence": _count("SELECT COUNT(*) FROM edge_evidence"),
                "msc_codes": _count("SELECT COUNT(*) FROM msc_taxonomy"),
                "wikidata_cache_hits": _count(
                    "SELECT COUNT(*) FROM wikidata_cache WHERE qid IS NOT NULL"
                ),
                "wikidata_cache_misses": _count(
                    "SELECT COUNT(*) FROM wikidata_cache WHERE qid IS NULL"
                ),
                "review_queue_open": _count(
                    "SELECT COUNT(*) FROM review_queue WHERE status = 'open'"
                ),
            }
