"""Scoped identity authority: document -> course -> global -> math-gated Wikidata -> LOCAL mint."""

import csv
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import time
from typing import Any, Dict, List, Optional
import urllib.error
import urllib.parse
import urllib.request

from src.atlas.schema import (
    ConceptKind,
    StatementRole,
    candidate_fingerprint,
    canonical_key,
    is_symbolic_surface,
)
from src.atlas.store import AtlasStore

WIKIDATA_API = "https://www.wikidata.org/w/api.php"
MSC2020_URL = "https://msc2020.org/MSC_2020.csv"

BLOCKED_P31_QIDS = frozenset({
    "Q13442814",  # scholarly article
    "Q4167410",   # Wikimedia disambiguation page
    "Q5",         # human
    "Q11424",     # film
    "Q7725634",   # literary work
})

MATH_EXTERNAL_ID_PROPS = frozenset({
    "P2812",  # MathWorld ID
    "P7554",  # Encyclopedia of Mathematics ID
    "P4215",  # nLab ID
    "P7726",  # PlanetMath ID
    "P6564",  # Brilliant.org ID
})

MATH_CLASS_QIDS = frozenset({
    "Q1936384",  # mathematical area / branch
    "Q151885",   # concept
    "Q24034552", # mathematical concept
    "Q65943",    # theorem
    "Q11348",    # function
    "Q11567",    # complex number / math object
    "Q20026918", # mathematical statement
    "Q130901",   # binary relation
    "Q205464",   # differential equation
    "Q190019",   # mathematical object
})

MATH_DESCRIPTION_KEYWORDS = (
    "mathematics",
    "mathematical",
    "theorem",
    "lemma",
    "corollary",
    "algebra",
    "calculus",
    "geometry",
    "topology",
    "differential",
    "equation",
    "matrix",
    "matrices",
    "determinant",
    "linear",
    "vector space",
    "manifold",
    "integral",
    "derivative",
    "probability",
    "stochastic",
    "statistics",
    "graph theory",
    "number theory",
    "analysis",
    "set theory",
    "function",
)


@dataclass(frozen=True)
class WikidataMatch:
    qid: str
    label: str
    description: str


@dataclass(frozen=True)
class ResolutionResult:
    concept_id: str
    authority: str
    status: str
    is_symbolic: bool
    is_new: bool
    matched_scope: str


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def humanize(surface: str) -> str:
    """Normalizes kebab/snake surface forms into plain space-separated words for lookup."""
    s = surface.strip()
    if s.startswith("$$") and s.endswith("$$") and len(s) >= 4:
        s = s[2:-2].strip()
    elif s.startswith("$") and s.endswith("$") and len(s) >= 2:
        s = s[1:-1].strip()
    return re.sub(r"[-_]+", " ", s).strip()


def _extract_claim_qids(entity: Dict[str, Any], prop: str) -> set[str]:
    qids: set[str] = set()
    for stmt in entity.get("claims", {}).get(prop, []):
        mainsnak = stmt.get("mainsnak", {})
        datavalue = mainsnak.get("datavalue", {})
        value = datavalue.get("value", {})
        if isinstance(value, dict) and "id" in value:
            qids.add(str(value["id"]))
    return qids


def is_math_wikidata_entity(entity: Dict[str, Any], fallback_description: str = "") -> bool:
    """Verifies that a Wikidata entity belongs to mathematics and is not a paper/disambiguation."""
    p31 = _extract_claim_qids(entity, "P31")
    if p31 & BLOCKED_P31_QIDS:
        return False

    claims = entity.get("claims", {})
    if any(prop in claims for prop in MATH_EXTERNAL_ID_PROPS):
        return True

    for prop in ("P31", "P279", "P361", "P1269"):
        if _extract_claim_qids(entity, prop) & MATH_CLASS_QIDS:
            return True

    en_desc = entity.get("descriptions", {}).get("en", {}).get("value", "")
    desc = (en_desc or fallback_description or "").lower()
    return any(kw in desc for kw in MATH_DESCRIPTION_KEYWORDS)


class WikidataClient:
    """Thin stdlib HTTP client for Wikidata wbsearchentities + wbgetentities."""

    def _get_json(self, params: Dict[str, Any], *, retries: int = 5) -> Dict[str, Any]:
        url = WIKIDATA_API + "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "comeback-helper/0.2 (local research atlas)"},
        )
        backoff = 2.0
        for attempt in range(retries):
            try:
                with urllib.request.urlopen(req, timeout=15) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                if exc.code == 429 and attempt < retries - 1:
                    time.sleep(backoff)
                    backoff *= 2
                    continue
                raise
        return {}

    def search_entities(self, label: str, limit: int = 5) -> List[Dict[str, Any]]:
        data = self._get_json({
            "action": "wbsearchentities",
            "search": label,
            "language": "en",
            "format": "json",
            "limit": limit,
        })
        return list(data.get("search", []))

    def get_entities(self, qids: List[str]) -> Dict[str, Dict[str, Any]]:
        if not qids:
            return {}
        data = self._get_json({
            "action": "wbgetentities",
            "ids": "|".join(qids),
            "languages": "en",
            "props": "labels|aliases|descriptions|claims",
            "format": "json",
        })
        return dict(data.get("entities", {}))


def _matches_exact_english(hit: Dict[str, Any], entity: Dict[str, Any], target_lower: str) -> bool:
    hit_label = str(hit.get("label", "")).strip().lower()
    if hit_label == target_lower:
        return True
    ent_label = str(entity.get("labels", {}).get("en", {}).get("value", "")).strip().lower()
    if ent_label == target_lower:
        return True
    for alias in entity.get("aliases", {}).get("en", []):
        if str(alias.get("value", "")).strip().lower() == target_lower:
            return True
    return False


def resolve_wikidata_math(
    store: AtlasStore,
    surface_text: str,
    *,
    client: Optional[WikidataClient] = None,
    allow_network: bool = True,
) -> Optional[WikidataMatch]:
    """Performs cached, math-gated Wikidata lookup strictly outside any DB write lock."""
    query_label = humanize(surface_text)
    if not query_label:
        return None

    # 1. Read cache in a short-lived transaction (closed before any HTTP call).
    with store.connect() as conn:
        cached = conn.execute(
            "SELECT qid, label, description, is_math FROM wikidata_cache WHERE query_label = ?",
            (query_label,),
        ).fetchone()
        if cached is not None:
            if cached["qid"] and int(cached["is_math"]) == 1:
                return WikidataMatch(
                    qid=str(cached["qid"]),
                    label=str(cached["label"] or query_label),
                    description=str(cached["description"] or ""),
                )
            return None

    if not allow_network:
        return None

    wd = client or WikidataClient()
    hits = wd.search_entities(query_label, limit=5)
    target_lower = query_label.lower()

    candidates_summary = [
        {
            "qid": h.get("id", ""),
            "label": h.get("label", ""),
            "description": h.get("description", ""),
        }
        for h in hits[:5]
    ]

    candidate_qids = [str(h["id"]) for h in hits if h.get("id")]
    entities = wd.get_entities(candidate_qids) if candidate_qids else {}

    matched: Optional[WikidataMatch] = None
    for hit in hits:
        qid = str(hit.get("id", ""))
        if not qid:
            continue
        entity = entities.get(qid, {})
        if not _matches_exact_english(hit, entity, target_lower):
            continue
        fallback_desc = str(hit.get("description", ""))
        if is_math_wikidata_entity(entity, fallback_description=fallback_desc):
            en_label = entity.get("labels", {}).get("en", {}).get("value") or hit.get("label") or query_label
            en_desc = entity.get("descriptions", {}).get("en", {}).get("value") or fallback_desc
            matched = WikidataMatch(qid=qid, label=str(en_label), description=str(en_desc))
            break

    # 2. Persist cache entry in a separate short transaction.
    with store.connect() as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO wikidata_cache
                (query_label, qid, label, description, is_math, candidates_json, checked_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                query_label,
                matched.qid if matched else None,
                matched.label if matched else None,
                matched.description if matched else None,
                1 if matched else 0,
                json.dumps(candidates_summary, ensure_ascii=False),
                _utc_now(),
            ),
        )
    return matched


class AuthorityResolver:
    """Scoped mathematical identity resolver backed by AtlasStore."""

    def __init__(
        self,
        store: Optional[AtlasStore] = None,
        *,
        wikidata_client: Optional[WikidataClient] = None,
        allow_network: bool = True,
    ) -> None:
        self.store = store or AtlasStore()
        self.wikidata_client = wikidata_client
        self.allow_network = allow_network

    @staticmethod
    def local_concept_id(course_id: str, key: str) -> str:
        digest = hashlib.sha256(f"{course_id}:{key}".encode("utf-8")).hexdigest()[:12]
        return f"LOCAL_{digest}"

    def resolve(
        self,
        surface_text: str,
        *,
        note_id: Optional[str] = None,
        course_id: str = "General",
        kind: ConceptKind = ConceptKind.OBJECT,
        role: Optional[StatementRole] = None,
        description: str = "",
        msc_prefix: Optional[str] = None,
    ) -> ResolutionResult:
        """Resolves `surface_text` via `document -> course -> global -> Wikidata -> scoped mint`."""
        key = canonical_key(surface_text) or surface_text.strip().lower() or "unknown"
        symbolic = is_symbolic_surface(surface_text)
        fp = "" if symbolic else candidate_fingerprint(surface_text)

        # Phase A: Check narrowest scope first inside a short read transaction.
        with self.store.connect() as conn:
            if note_id:
                hit = self.store.lookup_alias(
                    conn, surface_key=key, scope="document", scope_ref=note_id
                )
                if hit:
                    row = conn.execute(
                        "SELECT authority, status FROM concepts WHERE id = ?", (hit,)
                    ).fetchone()
                    return ResolutionResult(
                        concept_id=hit,
                        authority=str(row["authority"]) if row else "local",
                        status=str(row["status"]) if row else "provisional",
                        is_symbolic=symbolic,
                        is_new=False,
                        matched_scope="document",
                    )

            course_hit = self.store.lookup_alias(
                conn, surface_key=key, scope="course", scope_ref=course_id
            )
            if course_hit:
                if note_id:
                    self.store.bind_alias(
                        conn,
                        surface_key=key,
                        concept_id=course_hit,
                        scope="document",
                        scope_ref=note_id,
                    )
                row = conn.execute(
                    "SELECT authority, status FROM concepts WHERE id = ?", (course_hit,)
                ).fetchone()
                return ResolutionResult(
                    concept_id=course_hit,
                    authority=str(row["authority"]) if row else "local",
                    status=str(row["status"]) if row else "provisional",
                    is_symbolic=symbolic,
                    is_new=False,
                    matched_scope="course",
                )

            if not symbolic:
                global_hit = self.store.lookup_alias(
                    conn, surface_key=key, scope="global", scope_ref=""
                )
                if global_hit:
                    self.store.bind_alias(
                        conn,
                        surface_key=key,
                        concept_id=global_hit,
                        scope="course",
                        scope_ref=course_id,
                    )
                    if note_id:
                        self.store.bind_alias(
                            conn,
                            surface_key=key,
                            concept_id=global_hit,
                            scope="document",
                            scope_ref=note_id,
                        )
                    return ResolutionResult(
                        concept_id=global_hit,
                        authority="wikidata",
                        status="confirmed",
                        is_symbolic=False,
                        is_new=False,
                        matched_scope="global",
                    )

        # Phase B: Lock-free math-gated Wikidata check for non-symbolic terms.
        wd_match: Optional[WikidataMatch] = None
        if not symbolic:
            wd_match = resolve_wikidata_math(
                self.store,
                surface_text,
                client=self.wikidata_client,
                allow_network=self.allow_network,
            )

        msc_code = self.store.match_msc_code(
            surface_text, description, fallback_prefix=msc_prefix
        )

        # Phase C: Persist concept, scoped aliases, and cross-course review items.
        with self.store.connect() as conn:
            if wd_match is not None:
                existed = (
                    conn.execute(
                        "SELECT 1 FROM concepts WHERE id = ?", (wd_match.qid,)
                    ).fetchone()
                    is not None
                )
                self.store.upsert_concept(
                    conn,
                    concept_id=wd_match.qid,
                    label=wd_match.label,
                    kind=kind,
                    role=role,
                    description=description or wd_match.description,
                    msc_code=msc_code,
                    authority="wikidata",
                    status="confirmed",
                    is_symbolic=False,
                )
                self.store.bind_alias(
                    conn, surface_key=key, concept_id=wd_match.qid, scope="global", scope_ref=""
                )
                self.store.bind_alias(
                    conn,
                    surface_key=key,
                    concept_id=wd_match.qid,
                    scope="course",
                    scope_ref=course_id,
                )
                if note_id:
                    self.store.bind_alias(
                        conn,
                        surface_key=key,
                        concept_id=wd_match.qid,
                        scope="document",
                        scope_ref=note_id,
                    )
                return ResolutionResult(
                    concept_id=wd_match.qid,
                    authority="wikidata",
                    status="confirmed",
                    is_symbolic=False,
                    is_new=not existed,
                    matched_scope="wikidata",
                )

            concept_id = self.local_concept_id(course_id, key)
            existed = (
                conn.execute("SELECT 1 FROM concepts WHERE id = ?", (concept_id,)).fetchone()
                is not None
            )
            self.store.upsert_concept(
                conn,
                concept_id=concept_id,
                label=surface_text.strip(),
                kind=kind,
                role=role,
                description=description,
                msc_code=msc_code,
                authority="local",
                status="provisional",
                is_symbolic=symbolic,
            )
            self.store.bind_alias(
                conn,
                surface_key=key,
                concept_id=concept_id,
                scope="course",
                scope_ref=course_id,
            )
            if note_id:
                self.store.bind_alias(
                    conn,
                    surface_key=key,
                    concept_id=concept_id,
                    scope="document",
                    scope_ref=note_id,
                )

            if not symbolic:
                self._queue_cross_course_candidates(
                    conn,
                    concept_id=concept_id,
                    surface_text=surface_text,
                    surface_key=key,
                    fingerprint=fp,
                    course_id=course_id,
                )

            return ResolutionResult(
                concept_id=concept_id,
                authority="local",
                status="provisional",
                is_symbolic=symbolic,
                is_new=not existed,
                matched_scope="mint",
            )

    def _queue_cross_course_candidates(
        self,
        conn,
        *,
        concept_id: str,
        surface_text: str,
        surface_key: str,
        fingerprint: str,
        course_id: str,
    ) -> None:
        other_rows = conn.execute(
            """
            SELECT DISTINCT c.id, c.label, a.scope_ref AS other_course, a.surface_key
            FROM aliases a
            JOIN concepts c ON c.id = a.concept_id
            WHERE a.scope = 'course'
              AND a.scope_ref != ?
              AND c.id != ?
              AND c.is_symbolic = 0
            """,
            (course_id, concept_id),
        ).fetchall()

        for row in other_rows:
            other_id = str(row["id"])
            if self.store.is_distinct(conn, concept_id, other_id):
                continue
            same_key = row["surface_key"] == surface_key
            same_fp = bool(fingerprint) and candidate_fingerprint(str(row["label"])) == fingerprint
            if same_key or same_fp:
                self.store.enqueue_review(
                    conn,
                    kind="cross_course_candidate",
                    concept_id=concept_id,
                    candidate_id=other_id,
                    payload={
                        "new_label": surface_text,
                        "new_course": course_id,
                        "existing_label": row["label"],
                        "existing_course": row["other_course"],
                        "match_reason": "canonical_key" if same_key else "fingerprint",
                    },
                )


def seed_msc2020(store: AtlasStore, csv_path: Optional[Path] = None) -> Dict[str, Any]:
    """Seeds MSC2020 taxonomy rows (cp1252 tab-delimited) into `msc_taxonomy` + FTS5."""
    fetched = False
    target_path = csv_path or (store.db_path.parent / "MSC_2020.csv")
    if not target_path.exists():
        target_path.parent.mkdir(parents=True, exist_ok=True)
        req = urllib.request.Request(
            MSC2020_URL,
            headers={"User-Agent": "comeback-helper/0.2 (local research atlas)"},
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            target_path.write_bytes(resp.read())
        fetched = True

    rows: List[tuple[str, str, str]] = []
    with open(target_path, encoding="cp1252", newline="") as handle:
        reader = csv.reader(handle, delimiter="\t")
        next(reader, None)
        for row in reader:
            if len(row) < 2:
                continue
            code = row[0].strip()
            text = row[1].strip()
            desc = row[2].strip() if len(row) > 2 else text
            if code and text:
                rows.append((code, text, desc))

    loaded = store.seed_msc_rows(rows, source=str(target_path))
    return {"rows_loaded": loaded, "fetched": fetched, "csv_path": str(target_path)}
