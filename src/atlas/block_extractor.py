"""Deterministic offline LaTeX environment, heading, and wikilink extractor."""

import re
from typing import List, Tuple

from src.atlas.schema import ConceptDraft, ConceptKind, EdgeDraft, StatementRole

NOISE_PATTERN = re.compile(
    r"(?i)^("
    r"exercise|solution|hint|problem|conclusion|"
    r"page\s*\d*|lecture\s*notes?|note\s*\d*|figure\s*\d*|"
    r"table\s*\d*|section\s*\d*|chapter\s*\d*|"
    r"from\s|if\s+the\s|the\s+differential|"
    r"lec\s*\d*|q\.?\s*\d+|ans(wer)?|"
    r"assignment|homework|quiz|test|exam"
    r").*"
)

_STRIP_WORDS = frozenset(
    {"a", "an", "the", "of", "in", "on", "for", "to", "and", "or", "is", "are", "was", "were"}
)

_ENV_MAP: dict[str, tuple[ConceptKind, StatementRole | None]] = {
    "theorem": (ConceptKind.STATEMENT, StatementRole.THEOREM),
    "lemma": (ConceptKind.STATEMENT, StatementRole.LEMMA),
    "corollary": (ConceptKind.STATEMENT, StatementRole.COROLLARY),
    "proposition": (ConceptKind.STATEMENT, StatementRole.PROPOSITION),
    "axiom": (ConceptKind.STATEMENT, StatementRole.AXIOM),
    "conjecture": (ConceptKind.STATEMENT, StatementRole.CONJECTURE),
    "definition": (ConceptKind.DEFINITION, None),
    "proof": (ConceptKind.PROOF, None),
    "example": (ConceptKind.EXAMPLE, None),
}

_HEADING_MAP: dict[str, tuple[ConceptKind, StatementRole | None]] = {
    **_ENV_MAP,
    "formula": (ConceptKind.FORMULA, None),
    "method": (ConceptKind.METHOD, None),
    "object": (ConceptKind.OBJECT, None),
    "concept": (ConceptKind.OBJECT, None),
}

_LATEX_ENV_RE = re.compile(
    r"\\begin\{(theorem|definition|lemma|corollary|proof|proposition|axiom|conjecture|example)\}"
    r"(?:\[([^\]]+)\])?"
    r"(.*?)"
    r"\\end\{\1\}",
    re.DOTALL | re.IGNORECASE,
)

_TYPED_HEADING_RE = re.compile(
    r"^#{1,3}\s+"
    r"(Theorem|Definition|Concept|Object|Lemma|Proof|Formula|Proposition|Corollary|Axiom|Conjecture|Method|Example)"
    r"\s*:\s*(.+)$",
    re.MULTILINE | re.IGNORECASE,
)

_WIKILINK_RE = re.compile(r"\[\[(.*?)\]\]")


def is_valid_entity_name(name: str, *, allow_short_symbol: bool = False) -> bool:
    """Rejects empty strings and structural note noise."""
    clean = name.strip()
    if not clean or clean.startswith("<!--"):
        return False
    if not allow_short_symbol and len(clean) < 3:
        return False
    if NOISE_PATTERN.match(clean):
        return False
    words = [w for w in clean.split() if w.lower() not in _STRIP_WORDS]
    return len(words) >= 1


def extract_blocks(text: str) -> Tuple[List[ConceptDraft], List[EdgeDraft]]:
    """Extracts LaTeX theorem/definition blocks, typed headings, and wikilinks."""
    concepts: List[ConceptDraft] = []
    edges: List[EdgeDraft] = []
    seen_names: set[str] = set()

    def _add(
        name: str,
        kind: ConceptKind,
        role: StatementRole | None = None,
        description: str = "",
    ) -> None:
        clean = name.strip().rstrip(":")
        if clean in seen_names or not is_valid_entity_name(clean):
            return
        seen_names.add(clean)
        concepts.append(
            ConceptDraft(
                name=clean,
                kind=kind,
                role=role,
                description=description or f"{kind.value}: {clean}",
            )
        )

    for match in _LATEX_ENV_RE.finditer(text):
        env_raw = match.group(1).lower()
        env_name = (match.group(2) or "").strip()
        env_body = " ".join(match.group(3).split())[:240]
        kind, role = _ENV_MAP.get(env_raw, (ConceptKind.OBJECT, None))
        if env_name:
            _add(env_name, kind, role=role, description=env_body)

    for match in _TYPED_HEADING_RE.finditer(text):
        htype = match.group(1).lower()
        name = match.group(2).strip().rstrip(":")
        kind, role = _HEADING_MAP.get(htype, (ConceptKind.OBJECT, None))
        _add(name, kind, role=role)

    for raw_link in _WIKILINK_RE.findall(text):
        target = raw_link.split("|")[0].strip()
        if not target or target.lower().endswith((".png", ".jpg", ".jpeg", ".pdf", ".svg")):
            continue
        _add(target, ConceptKind.OBJECT, description="Wikilink reference from note")
        if concepts and concepts[0].name != target:
            edges.append(
                EdgeDraft(
                    source=concepts[0].name,
                    target=target,
                    relation="DEPENDS_ON",
                    quote=f"[[{raw_link}]]",
                )
            )

    return concepts, edges
