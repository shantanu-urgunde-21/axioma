"""Prompt templates for Pass-1 concept extraction and Pass-2 relation linking."""

PASS1_CONCEPT_PROMPT = """\
You are a mathematical knowledge extractor.
TASK: Extract formal mathematical concepts from the text and classify each on TWO axes.

AXIS 1 — kind (REQUIRED, pick exactly one):
  Object     — a mathematical construct, space, or property (e.g. Wronskian, Linear Independence)
  Statement  — a proposition asserted to hold (e.g. Picard's Theorem, Criterion for Exactness)
  Definition — text assigning meaning to a term
  Method     — a solution technique or algorithm (e.g. Variation of Parameters)
  Formula    — a named equation or identity (e.g. Abel's Identity)
  Proof      — an argument establishing a statement
  Example    — a concrete instance or model

AXIS 2 — role (OPTIONAL, ONLY when kind is Statement):
  Axiom | Theorem | Lemma | Corollary | Proposition | Conjecture
  CRITICAL: role is REPORTED, NEVER INFERRED. Set it ONLY when the text itself
  applies that label (e.g. "Lemma 3.1" or "Picard's Theorem"). Otherwise omit role.

STRICT RULES:
1. Ignore structural labels ('Exercise 1', 'Problem', 'Solution', 'Hint', 'Page 2').
2. Provide a concise 1-2 sentence formal description for each concept.
3. Include aliases or symbolic notations explicitly introduced in the text.

TEXT:
{text}
"""

PASS2_RELATION_PROMPT = """\
You are a mathematical relationship linker.
TASK: Emit directional typed relations between entities below using ONLY their IDs.

ENTITY DICTIONARY (id -> label, kind, role):
{concept_dictionary}

NEW CONCEPT IDS FROM THIS NOTE:
{new_concept_ids}

EXISTING KNOWLEDGE BASE IDS (cross-course & prior notes):
{existing_concept_ids}

CANONICAL RELATIONS — choose the most specific relation that fits; use DEPENDS_ON only as last resort:

  DEPENDS_ON(A, B)       A requires understanding B first (fallback only).
  USES_DEFINITION(A, B)  A invokes definition or object B.
  HAS_HYPOTHESIS(A, B)   Statement/Method/Formula A holds under hypothesis/condition B.
  USES_IN_PROOF(A, B)    Proof or Statement A relies on result B in its proof.
  COROLLARY_OF(A, B)     Statement A follows directly from Statement B.
  PROVED_BY(A, B)        Statement/Formula A is established by Proof B.
  SPECIAL_CASE_OF(A, B)  A is B under additional constraints.
  INSTANCE_OF(A, B)      Concrete example or model A instantiates B.
  EQUIVALENT_TO(A, B)    A and B are logically equivalent (emit ONCE).
  CHARACTERIZES(A, B)    Statement/Definition A is an iff-criterion for property B.

STRICT RULES:
1. Use ONLY IDs from ENTITY DICTIONARY as source and target.
2. Respect kinds: PROVED_BY targets Proof; COROLLARY_OF links Statement -> Statement.
3. Include the verbatim supporting sentence from TEXT in `quote`.

TEXT:
{text}
"""
