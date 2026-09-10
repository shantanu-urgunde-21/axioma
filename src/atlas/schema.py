"""First-principles domain schema for the Mathematical Concept & Relation Atlas."""

from enum import Enum
import re
from typing import Dict, FrozenSet, List, Optional, Tuple

from pydantic import BaseModel, Field, model_validator

_FINGERPRINT_STOP = frozenset({"the", "a", "an", "of", "for", "in", "on", "and"})
_MATH_SYNTAX_CHARS = frozenset("\\^_{}()=<>=+*/")
_WORD_SEP_RE = re.compile(r"(?<=[A-Za-z]{2})[-_](?=[A-Za-z]{2})")
_ALPHA_WORD_RE = re.compile(r"(?<![\\A-Za-z0-9_])[a-z]{4,}(?![A-Za-z0-9_])")


class ConceptKind(str, Enum):
    """Intrinsic mathematical identity of a concept (axis 1 of 2, required)."""

    OBJECT = "Object"
    STATEMENT = "Statement"
    DEFINITION = "Definition"
    METHOD = "Method"
    FORMULA = "Formula"
    PROOF = "Proof"
    EXAMPLE = "Example"


class StatementRole(str, Enum):
    """Document-reported role for a Statement node (axis 2 of 2, optional)."""

    AXIOM = "Axiom"
    THEOREM = "Theorem"
    LEMMA = "Lemma"
    COROLLARY = "Corollary"
    PROPOSITION = "Proposition"
    CONJECTURE = "Conjecture"


class RelationFamily(str, Enum):
    """Three orthogonal graph projections."""

    PREREQ = "prereq"
    SPEC = "spec"
    EQUIV = "equiv"


class RelationType(str, Enum):
    """Canonical 10-relation vocabulary."""

    DEPENDS_ON = "DEPENDS_ON"
    USES_DEFINITION = "USES_DEFINITION"
    HAS_HYPOTHESIS = "HAS_HYPOTHESIS"
    USES_IN_PROOF = "USES_IN_PROOF"
    COROLLARY_OF = "COROLLARY_OF"
    PROVED_BY = "PROVED_BY"
    SPECIAL_CASE_OF = "SPECIAL_CASE_OF"
    INSTANCE_OF = "INSTANCE_OF"
    EQUIVALENT_TO = "EQUIVALENT_TO"
    CHARACTERIZES = "CHARACTERIZES"


RELATION_FAMILY: Dict[RelationType, RelationFamily] = {
    RelationType.DEPENDS_ON: RelationFamily.PREREQ,
    RelationType.USES_DEFINITION: RelationFamily.PREREQ,
    RelationType.HAS_HYPOTHESIS: RelationFamily.PREREQ,
    RelationType.USES_IN_PROOF: RelationFamily.PREREQ,
    RelationType.COROLLARY_OF: RelationFamily.PREREQ,
    RelationType.PROVED_BY: RelationFamily.PREREQ,
    RelationType.SPECIAL_CASE_OF: RelationFamily.SPEC,
    RelationType.INSTANCE_OF: RelationFamily.SPEC,
    RelationType.EQUIVALENT_TO: RelationFamily.EQUIV,
    RelationType.CHARACTERIZES: RelationFamily.EQUIV,
}

RELATION_PRIORITY: Dict[RelationType, int] = {
    RelationType.PROVED_BY: 90,
    RelationType.COROLLARY_OF: 85,
    RelationType.USES_IN_PROOF: 80,
    RelationType.HAS_HYPOTHESIS: 75,
    RelationType.CHARACTERIZES: 70,
    RelationType.USES_DEFINITION: 65,
    RelationType.SPECIAL_CASE_OF: 60,
    RelationType.INSTANCE_OF: 50,
    RelationType.DEPENDS_ON: 10,
    RelationType.EQUIVALENT_TO: 0,
}

_ALL_KINDS: FrozenSet[ConceptKind] = frozenset(ConceptKind)

# Allowed (source.kind, target.kind) pairs per canonical relation (REDESIGN.md §3.5).
EDGE_SIGNATURES: Dict[RelationType, Tuple[FrozenSet[ConceptKind], FrozenSet[ConceptKind]]] = {
    RelationType.PROVED_BY: (
        frozenset({ConceptKind.STATEMENT, ConceptKind.FORMULA}),
        frozenset({ConceptKind.PROOF}),
    ),
    RelationType.COROLLARY_OF: (
        frozenset({ConceptKind.STATEMENT}),
        frozenset({ConceptKind.STATEMENT}),
    ),
    RelationType.HAS_HYPOTHESIS: (
        frozenset({ConceptKind.STATEMENT, ConceptKind.METHOD, ConceptKind.FORMULA}),
        frozenset(
            {ConceptKind.OBJECT, ConceptKind.STATEMENT, ConceptKind.DEFINITION, ConceptKind.FORMULA}
        ),
    ),
    RelationType.USES_DEFINITION: (
        frozenset(
            {
                ConceptKind.STATEMENT,
                ConceptKind.METHOD,
                ConceptKind.FORMULA,
                ConceptKind.PROOF,
                ConceptKind.OBJECT,
            }
        ),
        frozenset({ConceptKind.DEFINITION, ConceptKind.OBJECT}),
    ),
    RelationType.USES_IN_PROOF: (
        frozenset({ConceptKind.PROOF, ConceptKind.STATEMENT}),
        frozenset(
            {
                ConceptKind.STATEMENT,
                ConceptKind.FORMULA,
                ConceptKind.DEFINITION,
                ConceptKind.METHOD,
            }
        ),
    ),
    RelationType.DEPENDS_ON: (_ALL_KINDS, _ALL_KINDS),
    RelationType.SPECIAL_CASE_OF: (
        frozenset(
            {ConceptKind.STATEMENT, ConceptKind.METHOD, ConceptKind.OBJECT, ConceptKind.FORMULA}
        ),
        frozenset(
            {ConceptKind.STATEMENT, ConceptKind.METHOD, ConceptKind.OBJECT, ConceptKind.FORMULA}
        ),
    ),
    RelationType.INSTANCE_OF: (
        frozenset({ConceptKind.EXAMPLE, ConceptKind.OBJECT, ConceptKind.METHOD}),
        frozenset(
            {ConceptKind.OBJECT, ConceptKind.STATEMENT, ConceptKind.DEFINITION, ConceptKind.METHOD}
        ),
    ),
    RelationType.EQUIVALENT_TO: (
        frozenset(
            {ConceptKind.STATEMENT, ConceptKind.DEFINITION, ConceptKind.FORMULA, ConceptKind.OBJECT}
        ),
        frozenset(
            {ConceptKind.STATEMENT, ConceptKind.DEFINITION, ConceptKind.FORMULA, ConceptKind.OBJECT}
        ),
    ),
    RelationType.CHARACTERIZES: (
        frozenset({ConceptKind.STATEMENT, ConceptKind.FORMULA, ConceptKind.DEFINITION}),
        frozenset({ConceptKind.OBJECT, ConceptKind.DEFINITION, ConceptKind.STATEMENT}),
    ),
}


def canonical_key(surface: str) -> str:
    """Order-preserving, math-aware normalization used for lookup and ID hashing."""
    s = surface.strip()
    if s.startswith("$$") and s.endswith("$$") and len(s) >= 4:
        s = s[2:-2].strip()
    elif s.startswith("$") and s.endswith("$") and len(s) >= 2:
        s = s[1:-1].strip()
    s = _WORD_SEP_RE.sub(" ", s)
    s = " ".join(s.split())
    return s.lower()


def candidate_fingerprint(surface: str) -> str:
    """Bag-of-words fingerprint used only to propose candidate merges for review."""
    s = surface.lower().replace("_", " ").replace("-", " ").replace("'", "")
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    tokens = sorted(w for w in s.split() if w not in _FINGERPRINT_STOP)
    return " ".join(tokens)


def is_symbolic_surface(surface: str) -> bool:
    """Returns True for short/symbolic notation that must never resolve globally."""
    key = canonical_key(surface)
    if not key or len(key) <= 3:
        return True
    if any(ch in _MATH_SYNTAX_CHARS for ch in key):
        return len(_ALPHA_WORD_RE.findall(key)) == 0
    return False


def canonicalize_relation(
    source_id: str, target_id: str, relation: str
) -> Tuple[str, str, RelationType]:
    """Rewrites inverse/retired relation names and orders symmetric EQUIVALENT_TO edges."""
    rel = relation.strip().upper()
    if rel == "PREREQUISITE_FOR":
        return target_id, source_id, RelationType.DEPENDS_ON
    if rel == "GENERALIZES":
        return target_id, source_id, RelationType.SPECIAL_CASE_OF
    if rel == "USES_LEMMA":
        return source_id, target_id, RelationType.USES_IN_PROOF
    if rel == "PROVES":
        return target_id, source_id, RelationType.PROVED_BY

    rel_enum = RelationType(rel)
    if rel_enum == RelationType.EQUIVALENT_TO and source_id > target_id:
        return target_id, source_id, rel_enum
    return source_id, target_id, rel_enum


def validate_edge_signature(
    source_kind: ConceptKind, relation: RelationType, target_kind: ConceptKind
) -> bool:
    """Checks whether `(source_kind, relation, target_kind)` satisfies domain signatures."""
    if relation == RelationType.SPECIAL_CASE_OF:
        if source_kind not in EDGE_SIGNATURES[relation][0]:
            return False
        if source_kind == target_kind:
            return True
        return {source_kind, target_kind} == {ConceptKind.STATEMENT, ConceptKind.FORMULA}

    allowed_src, allowed_tgt = EDGE_SIGNATURES[relation]
    return source_kind in allowed_src and target_kind in allowed_tgt


class ConceptDraft(BaseModel):
    """Structured Pass-1 entity candidate before SQLite persistence."""

    name: str
    kind: ConceptKind
    role: Optional[StatementRole] = None
    description: str = ""
    aliases: List[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_role_requires_statement(self) -> "ConceptDraft":
        if self.role is not None and self.kind != ConceptKind.STATEMENT:
            raise ValueError(
                f"role={self.role.value!r} is only valid when kind='Statement', got {self.kind.value!r}"
            )
        return self


class EdgeDraft(BaseModel):
    """Structured Pass-2 relation candidate before validation and DAG checks."""

    source: str
    target: str
    relation: str
    quote: str = ""
