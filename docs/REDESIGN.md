# Redesign Specification: First-Principles Mathematical Concept & Relation Atlas

> **Status:** Active governing specification (supersedes v1 [`v1-plan.md`](archive/v1-plan.md)).
> **Scope:** Complete architectural, data-model, extraction, API, CLI, and UI-contract blueprint for rebuilding Comeback Helper from first principles.

---

## 1. Product Thesis & Scope Boundary

### The Problem Being Solved
University coursework is stored chronologically by lecture file (`MA301 Lecture 4.md`), whereas mathematics is non-chronological, densely interconnected, and cross-course. This mismatch causes two recurring failures for students and standard RAG tools:

1. **Overloaded notation across contexts:** The same symbol or short name (`T`, `L`, `normal`, `kernel`) denotes fundamentally different objects in Linear Algebra, Differential Equations, and Functional Analysis.
2. **Hidden structural equivalence and specialization:** A theorem in Machine Learning may be a `SPECIAL_CASE_OF` a Linear Algebra result, or `CHARACTERIZES` a property that shows up under a different name in ODEs. Vector search returns isolated paragraphs ranked by lexical/semantic overlap — it cannot represent *how* mathematical objects and statements relate.

### The Product
Comeback Helper is a **local-first Mathematical Concept & Relation Atlas**.
Its input is a directory of Markdown + LaTeX notes (an Obsidian vault). Its output is a verified, evidence-backed, multi-projection mathematical knowledge graph queryable via a CLI, a headless JSON API (`/api/v1/*`), a replaceable web frontend, and a static GitHub Pages export.

### Strict Core vs. Peripheral Split
Every subsystem sits on one side of a hard boundary so peripheral features never distort the core data model:

```
  [PDF / Scans] ──▶ src/ingest/ (Peripheral 1) ──▶ Obsidian Vault (.md + LaTeX)
                                                          │
                         ┌────────────────────────────────┴────────────────────────────────┐
                         ▼                                                                 ▼
             src/atlas/ (CORE PRODUCT)                                         src/tutor/ (Peripheral 2)
   Scoped Identity + Typing + Multi-Projection Graph                      Math Chunking + LanceDB Hybrid RAG
    + SQLite Store of Record (.storage/atlas.db)                            (reads Vault + src/atlas/ only)
                         │                                                                 │
                         └────────────────────────────────┬────────────────────────────────┘
                                                          ▼
                                       src/api/ (/api/v1/*)  &  src/cli.py (--json)
                                                          │
                                                          ▼
                                             ui/ (Replaceable Frontend Template)
```

- **Core (`src/atlas/`):** Scoped concept resolution, two-axis typing (`kind` + reported `role`), endpoint-validated relations, three orthogonal graph projections (Prerequisite DAG, Specialization DAG, Equivalence Quotient), normalized SQLite store of record, review queue, and health diagnostics. **Zero dependency on OCR, LanceDB, or FastAPI.**
- **Peripheral Adapter 1 (`src/ingest/`):** PDF / handwritten scan to atomic Markdown + LaTeX vault note (with perceptual-hash near-duplicate slide filtering and optional page figure saving). Pure producer of vault files; never imports `src/atlas/` or `src/tutor/`.
- **Peripheral Adapter 2 (`src/tutor/`):** Math-aware chunking (`$$...$$`-preserving with theorem-to-proof overlap) + LanceDB hybrid (BM25 + vector) search + bounded 1-hop atlas context synthesis. Read-only consumer of vault notes and `src/atlas/`.
- **Surfaces (`src/api/`, `src/cli.py`, `ui/`):** Headless `/api/v1/*` HTTP server, fast-startup `--json` CLI, and a decoupled frontend template.

---

## 2. Root-Cause Post-Mortem of v1 (What We Are Deleting & Why)

Before writing new code, every systemic flaw observed in v1 is explicitly retired:

1. **Fake scoped identity (`services/graph/app/authority.py`):**
   - `_cust_id()` hashed only `normalized_key` (`sha256(key)[:12]`) with zero scope component. Two unrelated courses minting a non-Wikidata concept collided onto the exact same `CUST_` ID, and `if is_new:` skipped queuing the cross-course collision.
   - `resolve_wikidata_exact()` accepted the first case-insensitive English label match from `wbsearchentities` with **no mathematical domain check**, allowing medical papers (`Mixing Problem`) and non-math entities to bind globally.
   - `resolve_concept()` held open a SQLite write connection (with `PRAGMA foreign_keys = OFF`) while calling `resolve_wikidata_exact()`, which opened a *second* write connection to the same SQLite file while blocking on live HTTP requests to `wikidata.org`.
2. **Order-destroying `normalize()` (`services/graph/app/schema.py`):**
   - Stripping all non-alphanumeric characters, dropping prepositions (`of`, `for`, `in`, `on`), and **alphabetically sorting words** collapsed `"Integral of derivative"` and `"Derivative of integral"` into `"derivative integral"`, and mangled LaTeX notation (`L^2` → `"2 l"`).
3. **Single-DAG fallacy (`services/graph/app/dag.py`, `indexer.py`):**
   - Forcing prerequisite dependency (`DEPENDS_ON`), taxonomic specialization (`SPECIAL_CASE_OF`), and symmetric logical equivalence (`EQUIVALENT_TO`) into one `nx.DiGraph` — and faking acyclicity by ordering `EQUIVALENT_TO` by lexicographic endpoint ID — mixed incompatible mathematical structures.
   - `will_create_cycle()` was implemented in `dag.py` but never called by `index_note()`, and `repair_graph_dag()` defaulted to `prune_multihop=False`, leaving live `.storage/concepts.db` with **4 cycles (`is_dag: false`) and 146 isolated nodes (40.8% of 358 nodes)**.
4. **Append-only drift & triple-state dual writes (`indexer.py`, `graph_store.py`):**
   - `index_note()` manually mutated an in-memory `nx.DiGraph`, wrote JSON blobs into SQLite (`node_attrs_json`), and dumped `graph.json` (renaming `kind` to `type`).
   - Pass 2 built `node_types` using `if n_id in self.graph:` *before* Pass-1 nodes were added to `self.graph`, starving Pass 2 of type context for all newly extracted concepts (contributing to `DEPENDS_ON` reaching 61.1% of edges).
   - `index_note()` appended the document-level `provenance` dict inside the per-section loop without deduplication, and editing or deleting a vault note never pruned orphaned edges or provisional nodes.
5. **Write-only dead tables & architectural ghosts:**
   - `msc_taxonomy` (6,603 rows) and `review_queue` had zero operational readers or UI/CLI workflows.
   - `services/<pkg>/app/` directory nesting, `src/__init__.py` `sys.path` mutation, import-time `.env` crashes in `shared/config.py`, raw f-string LanceDB filter interpolation (`f"source = '{source}'"`), event-loop-blocking `async def` FastAPI routes, unisolated tests writing to production `.storage/`, and binary DB shards committed to Git all compounded maintenance drag.

---

## 3. First-Principles Mathematical Domain Model

### 3.1 Two Key Functions (Never Conflated)
Surface strings serve two distinct operations—exact scoped resolution and candidate similarity—which must never share one destructive fold:

1. **`canonical_key(surface: str) -> str`** (used for deterministic lookup and ID hashing):
   - Strips surrounding whitespace and outer `$` / `$$` math delimiters.
   - Normalizes `-` and `_` separators to spaces outside LaTeX commands, collapses repeated whitespace, and lowercases plain English words while **preserving token order, prepositions, and LaTeX symbol structure** (e.g., `L^2` and `l_2` stay distinct; `"integral of derivative"` != `"derivative of integral"`).
2. **`candidate_fingerprint(surface: str) -> str`** (used **only** to propose candidate merges in `review_queue`):
   - Drops stopwords (`the`, `a`, `an`, `of`, `for`, `in`, `on`, `and`), strips punctuation, and sorts tokens alphabetically.
   - **Invariant:** `candidate_fingerprint` never triggers an automatic merge; it only surfaces candidates for explicit review.

### 3.2 Symbol Classification & Scoped Identity Ladder
Pure symbolic expressions and short tokens (length <= 3 after normalization, or containing LaTeX operators/subscripts/parens such as `T`, `L`, `f`, `W(y_1, y_2)`, `\ker(T)`) are tagged `is_symbolic = True`. Symbolic tokens **never** query Wikidata and **never** bind at `global` scope.

Resolution walks `resolve_concept(surface, *, note_id, course_id)` strictly from narrowest scope outward:

| Step | Scope | Rule |
|---|---|---|
| 1 | `document` | Exact `(canonical_key, 'document', note_id)` hit in `aliases` → return `concept_id`. |
| 2 | `course` | Exact `(canonical_key, 'course', course_id)` hit in `aliases` → return `concept_id` (and bind `document` alias). |
| 3 | `global` | If `not is_symbolic`: exact `(canonical_key, 'global', '')` hit in `aliases` → return `concept_id` (and bind `course` + `document` aliases). |
| 4 | `authority` | If `not is_symbolic`: run **Math-Gated Wikidata Lookup** (outside any SQLite write lock; cached in `wikidata_cache`). If verified math match `Q...` found, upsert `concepts` with `authority='wikidata', status='confirmed'`, bind at `global` + `course` + `document`. |
| 5 | `mint` | Mint deterministic **course-scoped** ID: `LOCAL_<sha256(f"{course_id}:{canonical_key}")[:12]>`, `authority='local', status='provisional'`. Bind at `course` and `document` only. |

**Cross-Course Collision Detection (at Step 5):**
When minting a new `LOCAL_*` concept in `course_id`, query `aliases` and `concepts` across *other* courses for matching `canonical_key` or `candidate_fingerprint`. For every match not already recorded in `distinct_concepts`, insert a `cross_course_candidate` item into `review_queue` so cross-course links can be explicitly merged or marked distinct without silent conflation.

**Math-Gated Wikidata Acceptance Criteria:**
A Wikidata hit from `wbsearchentities` (plus `wbgetentities` claim check) is accepted if and only if:
1. English label or alias matches `humanize(surface)` case-insensitively.
2. Instance/type (`P31`) is **not** in the blocklist (`Q13442814` scholarly article, `Q4167410` disambiguation page, `Q5` human, `Q11424` film, `Q7725634` literary work).
3. At least one mathematical verification signal holds: presence of math reference claims (`P2812` MathWorld, `P7554` Encyclopedia of Mathematics, `P4215` nLab, `P7726` PlanetMath, `P6564` Brilliant), `P31`/`P279`/`P361` linking to a mathematical concept/discipline, or an explicit mathematics keyword in the entity description.

### 3.3 Two-Axis Node Typing & Closed MSC2020 Tagging
- **`kind` (required, intrinsic, 7 values):** `Object`, `Statement`, `Definition`, `Method`, `Formula`, `Proof`, `Example`. There is no `Concept` catch-all and no legacy `entity_type`.
- **`role` (optional, reported-only, 6 values):** `Axiom`, `Theorem`, `Lemma`, `Corollary`, `Proposition`, `Conjecture`.
  - **Hard invariant:** `role` is set **only** when the source text explicitly applies that label, and `role IS NULL` whenever `kind != 'Statement'` (enforced both by Pydantic validator and SQLite `CHECK` constraint).
- **`msc_code` (closed subject taxonomy):** Seeded from `msc_taxonomy` (6,603 MSC2020 codes) indexed via SQLite FTS5 (`msc_taxonomy_fts`). During extraction, each concept gets an `msc_code` matched deterministically against `msc_taxonomy_fts` using the concept label + description, falling back to the course's default 2-digit MSC prefix (`notes.msc_prefix`). Free-text `domain`/`subdomain`/`topic` strings are retired.

### 3.4 Canonical 10-Relation Vocabulary & Three Orthogonal Projections
Inverse synonyms are canonicalized before validation/storage:
- `PREREQUISITE_FOR(A, B)` → `DEPENDS_ON(B, A)`
- `GENERALIZES(A, B)` → `SPECIAL_CASE_OF(B, A)`
- `USES_LEMMA(A, B)` → `USES_IN_PROOF(A, B)`
- `PROVES(Proof A, Statement B)` → `PROVED_BY(Statement B, Proof A)` *(aligns edge direction uniformly so `A -> B` consistently means "`A` depends on / is established by `B`" across the entire prerequisite/proof projection)*

Every stored edge belongs to exactly one of **three formal mathematical projections**:

| Family | Projection (`family`) | Edge Semantics (`source -> target`) | Formal Structure |
|---|---|---|---|
| **Prerequisite & Proof** | `prereq` | `DEPENDS_ON`, `USES_DEFINITION`, `HAS_HYPOTHESIS`, `USES_IN_PROOF`, `COROLLARY_OF`, `PROVED_BY` | **Strict Partial Order (DAG enforced at write time)** |
| **Taxonomic / Specialization** | `spec` | `SPECIAL_CASE_OF`, `INSTANCE_OF` | **Strict Partial Order (DAG enforced at write time)** |
| **Equivalence & Characterization** | `equiv` | `EQUIVALENT_TO`, `CHARACTERIZES` | **Quotient / Symmetric-Bridge Projection (NOT forced into a DAG)** |

- `EQUIVALENT_TO(A, B)` is stored canonically with `source_id < target_id` and induces equivalence classes (connected components in `G_equiv`).
- Acyclicity is enforced **independently** on `G_prereq` and `G_spec`. An edge in `equiv` can never trigger a cycle error, and an equivalence bridge never corrupts topological prerequisite ordering.

### 3.5 Deterministic Endpoint Type Signatures
Every emitted edge must satisfy its relation's `(source.kind, target.kind)` signature before entering SQLite:

| Relation | Allowed `source.kind` | Allowed `target.kind` |
|---|---|---|
| `PROVED_BY` | `Statement`, `Formula` | `Proof` |
| `COROLLARY_OF` | `Statement` | `Statement` |
| `HAS_HYPOTHESIS` | `Statement`, `Method`, `Formula` | `Object`, `Statement`, `Definition`, `Formula` |
| `USES_DEFINITION` | `Statement`, `Method`, `Formula`, `Proof`, `Object` | `Definition`, `Object` |
| `USES_IN_PROOF` | `Proof`, `Statement` | `Statement`, `Formula`, `Definition`, `Method` |
| `DEPENDS_ON` | Any | Any (residual fallback only) |
| `SPECIAL_CASE_OF` | `Statement`, `Method`, `Object`, `Formula` | Same kind as source (or `Statement` ↔ `Formula`) |
| `INSTANCE_OF` | `Example`, `Object`, `Method` | `Object`, `Statement`, `Definition`, `Method` |
| `EQUIVALENT_TO` | `Statement`, `Definition`, `Formula`, `Object` | `Statement`, `Definition`, `Formula`, `Object` |
| `CHARACTERIZES` | `Statement`, `Formula`, `Definition` | `Object`, `Definition`, `Statement` |

Invalid signatures are logged with structured warnings and dropped (or downgraded only when `DEPENDS_ON` is strictly valid and the error is clearly a generic dependency), preventing nonsense edges such as `Proof -[PROVED_BY]-> Definition`.

---

## 4. Normalized SQLite Schema (Single Store of Record)

All persistent atlas state lives in a single SQLite database: `.storage/atlas.db`, opened with:
```sql
PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;
PRAGMA busy_timeout = 5000;
```

`nx.DiGraph` projections are **pure read-only caches** built on demand from SQLite and invalidated via an atomic `store_version` counter. `graph.json` is no longer maintained on disk during normal writes (static JSON snapshots are generated explicitly on demand via `export-static`).

```sql
CREATE TABLE IF NOT EXISTS notes (
    id          TEXT PRIMARY KEY,              -- stable id derived from rel_path
    course      TEXT NOT NULL,
    rel_path    TEXT NOT NULL UNIQUE,
    title       TEXT NOT NULL,
    sha256      TEXT NOT NULL,
    msc_prefix  TEXT,                          -- optional 2-digit MSC2020 course hint (e.g. '34')
    indexed_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sections (
    id          TEXT PRIMARY KEY,              -- '{note_id}#s{ordinal:04d}'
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
    id          TEXT PRIMARY KEY,              -- 'Q...' (Wikidata) or 'LOCAL_<12hex>'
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
    scope_ref   TEXT NOT NULL DEFAULT '',      -- '' for global, course name, or note_id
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
```

### Cascade Garbage-Collection Lifecycle (Re-Indexing & Deletion)
When a note is edited or removed from the vault:
1. Deleting or replacing the row in `notes` automatically `ON DELETE CASCADE` deletes its `sections`, `mentions`, and `edge_evidence`.
2. Within the same transaction, run an explicit orphan sweep:
   - Delete any `edges` row that has zero remaining rows in `edge_evidence`.
   - Delete any `concepts` row with `status = 'provisional'` that has zero remaining rows in `mentions` (which also cascades its `aliases` and `review_queue` entries).
3. Confirmed Wikidata concepts with zero mentions remain cached cleanly or are filtered out of active graph views (`HAVING mention_count > 0`).

---

## 5. Extraction & Verification Pipeline

### Stage 0 — Note Parsing & Sectioning
1. Parse YAML frontmatter (`course`, optional `msc_prefix`, `title`) and strip purely navigational boilerplate.
2. Split Markdown by H1–H3 headings into `sections`, preserving `$$...$$` display math and `\begin{theorem}...\end{theorem}` blocks intact, tracking exact `(char_start, char_end)` offsets.

### Stage 1 — Pass 1 (Entity Extraction) & Lock-Free Authority Resolution
1. Run Pass 1 per section via `llm_fallback` (`Gemini structured schema → Ollama JSON → deterministic LaTeX/heading block parser`).
2. Filter structural noise (`Exercise 1`, `Page 2`, `Solution`, `Hint`).
3. Resolve every extracted entity via `resolve_concept()` **before** opening the final write transaction so Wikidata HTTP calls never hold a SQLite lock.
4. Build `resolved_nodes: dict[str, NodeDraft]` in memory containing **every** node's `kind`, `role`, `msc_code`, and `description`.

### Stage 2 — Cross-Course Candidate Selection & Pass 2 (Relation Linking)
1. **Relevant Existing Concepts (Cross-Course Bridge Discovery):** Instead of dumping the whole graph or picking arbitrary nodes, query SQLite for the top-K existing concepts (across *all* courses) matching tokens/keywords in the current note.
2. **Complete Type Dictionary:** Pass `{id: {label, kind, role}}` for **all** `resolved_nodes` (fixing the v1 bug where newly extracted nodes had no types during Pass 2) plus the selected existing concepts.
3. Run Pass 2 once on the full note with explicit per-relation definitions and kind constraints.

### Stage 3 — Deterministic Post-Extraction Validators & Write-Time DAG Guard
Before touching SQLite, every emitted edge passes through four deterministic gates:
1. **Canonicalize:** Apply inverse rewrites (`PREREQUISITE_FOR`, `GENERALIZES`, `USES_LEMMA`, `PROVES → PROVED_BY`) and order `EQUIVALENT_TO` endpoints (`min(u,v) < max(u,v)`).
2. **Signature Check:** Verify `(source.kind, relation, target.kind)` against the Section 3.5 table. Drop invalid edges and record diagnostics.
3. **Specificity Audit:** Flag or upgrade `DEPENDS_ON` when the accompanying evidence quote explicitly states an iff characterization or direct hypothesis, and record per-note specificity telemetry (`depends_on_ratio`).
4. **Projection-Scoped Acyclicity Guard (`G_prereq` and `G_spec`):**
   - Load current active edges for that `family` into an in-memory DAG checker.
   - If `source == target`: drop.
   - If `target -> source` already exists (2-cycle): resolve via `RELATION_PRIORITY`; drop the weaker edge or convert mutual equal-priority pairs into a canonical `EQUIVALENT_TO` edge (with evidence preserved) in `equiv`.
   - If `nx.has_path(G_family, target, source)` (multi-hop cycle): **reject insertion of the cycle-closing edge** and log a `cycle_conflict` item to `review_queue` containing both the existing path and the rejected evidence quote.
   - **Invariant:** `G_prereq` and `G_spec` are guaranteed to have **0 cycles after every single write**, without destructive batch pruning.

### Stage 4 — Atomic Write & Version Bump
Open one SQLite transaction, delete the previous `notes` row for `rel_path` (triggering cascade + orphan sweep), insert `notes`, `sections`, `concepts`, `aliases`, `mentions`, `edges`, `edge_evidence`, `review_queue`, and increment `store_meta['store_version']`.

---

## 6. Target Package Layout & Engineering Rules

Flatten the v1 `services/<pkg>/app/` nesting and remove `src/__init__.py` `sys.path` hacks. Use standard Python package imports (`from src.atlas.store import AtlasStore`):

```
comeback_helper/
├── src/
│   ├── __init__.py                 # Empty (standard package marker only — NO sys.path mutation)
│   ├── config.py                   # Lazy Pydantic Settings; safe to import with zero .env
│   ├── log.py                      # Loguru configuration + stderr switch for --json
│   ├── llm/
│   │   ├── gemini.py               # Gemini client wrapper
│   │   ├── ollama.py               # Ollama client wrapper
│   │   └── fallback.py             # Narrow-exception fallback ladder (Gemini → Ollama)
│   ├── atlas/                      # CORE DOMAIN (zero dependency on ingest/tutor/FastAPI)
│   │   ├── schema.py               # Canonical keys, kinds, reported roles, 10 relations, signatures
│   │   ├── authority.py            # Scoped ladder, math-gated Wikidata, MSC2020 FTS5 tagger
│   │   ├── store.py                # Normalized SQLite store of record + cascade GC + review ops
│   │   ├── projections.py          # Lazy nx.DiGraph projections (prereq, spec, equiv clusters)
│   │   ├── prompts.py              # Pass 1 & Pass 2 prompt templates
│   │   ├── block_extractor.py      # Deterministic LaTeX/heading/wikilink extractor (no LLM)
│   │   ├── extractor.py            # 2-pass orchestrator + post-validators + DAG write guard
│   │   └── health.py               # Read-only health, cycle, specificity, isolate diagnostics
│   ├── vault/
│   │   └── reader.py               # Obsidian Markdown reader, frontmatter parser, SHA-256 diff
│   ├── ingest/                     # PERIPHERAL ADAPTER 1 (PDF/OCR → Vault .md only)
│   │   ├── pipeline.py             # Atomic .partial write, perceptual-hash slide dedup
│   │   ├── sanitizer.py            # LaTeX normalization
│   │   ├── base.py                 # BaseOCRProvider interface
│   │   ├── gemini_ocr.py           # Batched Gemini Vision OCR
│   │   └── handwriting/            # Local Ollama VLM + OpenCV preprocessing + progress tracker
│   ├── tutor/                      # PERIPHERAL ADAPTER 2 (Hybrid RAG Tutor)
│   │   ├── chunker.py              # Math-aware chunking ($$...$$ safe + theorem→proof overlap)
│   │   ├── vector_store.py         # LanceDB + FastEmbed + strict SQL-literal escaping
│   │   └── engine.py               # Hybrid chunk search + bounded 1-hop atlas retrieval
│   ├── api/
│   │   ├── app.py                  # FastAPI factory, lifespan singletons, static mount
│   │   ├── jobs.py                 # Background threadpool job manager for PDF OCR & rebuilds
│   │   └── routes/                 # atlas.py, review.py, vault.py, ingest.py, tutor.py, system.py
│   ├── export.py                   # Static JSON exporter matching /api/v1/* payload shapes
│   └── cli.py                      # Fast-startup Click CLI with --json mode (lazy imports)
├── ui/                             # Replaceable decoupled frontend template
├── tests/                          # 100% isolated unit & integration tests (temp dirs only)
├── docs/                           # Public docs (REDESIGN.md, API.md, ...)
├── pyproject.toml                  # Package metadata & ruff/unittest config
└── requirements.txt
```

### Hard Engineering Rules
1. **Zero import-time side effects:** Importing any `src.*` module never requires `.env` or touches `.storage/`. Settings load lazily via `get_settings()`, and CLI `--help` completes in `<150 ms` without loading FastEmbed or NetworkX.
2. **Real concurrency in FastAPI:** All synchronous I/O routes (`SQLite`, `LanceDB`, `Ollama`, `Gemini`) are declared as plain `def` (so FastAPI dispatches them to the worker threadpool) or use `asyncio.to_thread`. Long operations (`ingest`, `rebuild-atlas`, `rebuild-vectors`) run via tracked background jobs (`POST /api/v1/ingest/jobs`) so interactive atlas reads never stall.
3. **Zero raw query interpolation:** SQLite uses `?` bindings everywhere. LanceDB `.where()` / `.delete()` filter strings pass exclusively through a strict `quote_lance_literal(value: str) -> str` helper that escapes single quotes and rejects control characters.
4. **Narrow exception boundaries:** `llm/fallback.py` catches provider transport, rate-limit, timeout, and Pydantic `ValidationError` exceptions explicitly. Blanket `except Exception:` inside graph-writing or DB-mapping loops is banned.
5. **100% isolated test suite:** Every test receives fresh `tmp_path` SQLite, LanceDB, and Vault directories. Running `python -m unittest discover -s tests` never reads or modifies developer `.storage/`.
6. **Clean Git hygiene:** `.storage/`, `vault_backup/`, `temp_uploads/`, and local backups are strictly gitignored and untracked. Only code, docs, `.env.example`, and tiny deterministic test fixtures live in Git.

---

## 7. Headless API v1 & CLI Contract

Decoupling the backend from the UI template requires one stable JSON contract served identically by FastAPI (`/api/v1/*`) and exported static JSON snapshots (`dist_static/data/`).

### HTTP Endpoints (`/api/v1/*`)

| Method & Path | Purpose | Key Response Shape |
|---|---|---|
| `GET /api/v1/atlas/graph` | Graph data for canvas (`?projection=all\|prereq\|spec\|equiv&course=&kind=`) | `{version, projection, nodes, edges, equivalence_clusters, stats}` |
| `GET /api/v1/atlas/concepts/{id}` | Concept inspector details | `{concept, aliases, mentions: [{note_path, section_heading, quote}], incoming_edges, outgoing_edges}` |
| `GET /api/v1/atlas/neighborhood` | Bounded k-hop subgraph (`?seeds=id1,id2&hops=1&projection=all`) | `{nodes, edges, equivalence_clusters}` |
| `GET /api/v1/atlas/health` | Structural health telemetry | `{nodes, edges, is_dag: {prereq, spec}, cycles, relation_share, isolate_ratio, review_open}` |
| `GET /api/v1/review` | List open curation items (`?kind=&status=open`) | `{items: [{id, kind, concept, candidate, payload, created_at}]}` |
| `POST /api/v1/review/{id}/resolve` | Resolve review item (`action: merge\|keep_distinct\|confirm\|drop_edge`) | `{status, updated_version}` |
| `GET /api/v1/vault/courses` | List courses and note counts | `{courses: [{name, note_count, msc_prefix}]}` |
| `GET /api/v1/vault/notes` | List notes (`?course=`) | `{notes: [{id, course, rel_path, title, indexed_at}]}` |
| `GET /api/v1/vault/note` | Read Markdown note + inline concept mentions (`?rel_path=...`, traversal-guarded) | `{rel_path, title, content, mentions}` |
| `POST /api/v1/ingest/jobs` | Enqueue PDF OCR job (multipart upload) | `{job_id, status: "queued"}` |
| `GET /api/v1/ingest/jobs/{job_id}` | Poll OCR progress (`station`, `page`, `total_pages`, `note_path`) | `{job_id, status, progress, note_path, error}` |
| `POST /api/v1/tutor/query` | Hybrid RAG + bounded atlas query | `{answer, cited_concepts, cited_chunks, subgraph}` |
| `POST /api/v1/system/rebuild` | Rebuild `atlas` (incremental/force) or `vectors` as background job | `{job_id, target}` |
| `GET /api/v1/system/status` | Runtime config & component status (Ollama, DB version, counts) | `{version, store_version, ollama, counts}` |

### CLI Contract (`python -m src.cli <verb> [--json]`)
Every verb supports `--json` (routing Loguru output to `stderr`, emitting one JSON object on `stdout`, exiting non-zero with `{"status": "error", ...}` on failure):
- `atlas index [--note PATH | --force]` — incremental or full vault-to-atlas indexing
- `atlas preview --note PATH` — dry-run extraction + validator audit (zero DB writes)
- `atlas stats` / `atlas health` — projection DAG checks, relation distribution, isolate ratio, duplicate candidates
- `review list` / `review merge <src_id> <dst_id>` / `review distinct <id_a> <id_b>` / `review dismiss <review_id>`
- `authority seed-msc` / `authority resolve --label "..." --course "..."` / `authority stats`
- `ingest --file PDF --course NAME` — OCR to vault note (optional `--index` flag)
- `tutor rebuild-vectors` / `tutor query --prompt "..." [--course NAME]`
- `export-static --out dist_static` — emit static JSON bundle matching `/api/v1/*`

---

## 8. UI Replacement Principles (Anti-AISlop Spec)

When replacing `static/` with a new frontend template, the UI must reflect a **serious mathematical reference tool** rather than a generic dark-glass AI dashboard:

### Visual & Layout Discipline
- **Drop decorative AI tropes:** No aurora gradient blobs, no translucent glassmorphism cards, no neon text/border glows, no decorative multi-color stat-card banners, and no emoji stand-ins for icons.
- **Technical reference aesthetic:** Crisp neutral surfaces, sharp 1px borders, restrained semantic color encoding (reserved strictly for `kind` and `projection` state), monospace identifiers/MSC codes, tabular numerals, and high-legibility KaTeX typesetting.
- **Single `DataSource` adapter:** All views fetch through one `DataSource` interface with two implementations (`HttpApiDataSource` for live FastAPI, `StaticJsonDataSource` for GitHub Pages) so live and static builds never diverge.

### Four Focused Workspaces
1. **Atlas Canvas (Default Landing View):**
   - Full-bleed interactive graph canvas as the primary surface.
   - Projection switcher (`All`, `Prerequisite DAG`, `Specialization Tree`, `Equivalence Clusters`), course/kind filters, and search.
   - Docked **Concept & Evidence Inspector**: shows `kind`, reported `role`, `msc_code`, formal definition, scoped notation aliases per course, clickable verbatim LaTeX evidence quotes jumping straight to the source note section, and 1-hop neighbors.
2. **Note Reader:**
   - Clean Markdown + KaTeX rendering of vault notes with extracted concepts highlighted inline; clicking any concept focuses it on the Atlas Canvas.
3. **Curation Queue:**
   - Side-by-side comparison cards for `cross_course_candidate` and `cycle_conflict` items with fast keyboard actions (`M` merge, `D` keep distinct, `X` dismiss).
4. **Ingest & Tutor Drawer (Secondary Utility):**
   - Slide-over panel for PDF upload with live per-page OCR job status, plus graph-grounded Q&A that renders cited concepts as clickable links into the Atlas Canvas.

---

## 9. Phased Execution Roadmap & Exit Gates

Each phase lands as a self-contained, test-verified milestone.

### Phase 1 — Repo Hygiene, Lazy Config & Skeleton
- Back up current `.storage/` and `vault_backup/` locally outside Git; `git rm --cached` all binary database/backup files; tighten `.gitignore` so `.storage/`, `vault_backup/`, and `temp_uploads/` are never tracked.
- Create `pyproject.toml`, `src/config.py` (lazy settings, safe without `.env`), `src/log.py`, and isolated `tests/` helper utilities.
- **Exit gate:** `python -c "import src.config"` succeeds with no `.env`; `git ls-files .storage` is empty.

### Phase 2 — Normalized SQLite Store & Scoped Math Authority
- Implement `src/atlas/schema.py`, `src/atlas/store.py` (full DDL with `foreign_keys = ON`), and `src/atlas/authority.py` (`canonical_key` vs. `candidate_fingerprint`, `is_symbolic` guard, lock-free math-gated Wikidata lookup, MSC2020 FTS5 tagger, cross-course candidate queuing).
- **Exit gate:** Unit tests prove `"Integral of derivative" != "Derivative of integral"`, `"T"` in two courses stays isolated, non-math Wikidata hits are rejected, and SQLite FK cascades work end to end on throwaway temp DBs.

### Phase 3 — Multi-Projection Extractor, Signatures & Cascade Lifecycle
- Implement `src/atlas/extractor.py`, `src/atlas/projections.py`, `src/atlas/health.py`, and deterministic `block_extractor.py`.
- Wire full `node_types` for all Pass-1 nodes into Pass 2, enforce Section 3.5 endpoint signatures, enforce write-time DAG acyclicity independently on `G_prereq` and `G_spec`, and implement note-edit cascade garbage collection.
- **Exit gate:** `G_prereq` and `G_spec` have **0 cycles** guaranteed at write time; re-indexing an edited note leaves zero stale edges/provisional nodes; `DEPENDS_ON` falls below 45% on benchmark lecture notes.

### Phase 4 — Peripheral Adapters & Legacy Deletion
- Port `src/vault/`, `src/ingest/` (including atomic `.partial` writes and perceptual-hash slide deduplication), and `src/tutor/` (math chunker + escaped LanceDB queries).
- Delete `services/`, `src/wiring.py`, `src/routes/`, and legacy compatibility shims (`LEGACY_TYPE_MAP`, `KùzuDB` copy, `graph.json` dual-write).
- **Exit gate:** Zero imports from `services/`; single quotes in course/file names pass LanceDB tests; full test suite passes in `<5s` with zero writes outside `tmp_path`.

### Phase 5 — Headless API v1, Review Workflow & CLI
- Implement `src/api/` (`/api/v1/*` + threadpool concurrency + tracked ingest/rebuild jobs), `src/export.py`, and `src/cli.py` (`atlas`, `review`, `authority`, `ingest`, `tutor`, `export-static`).
- **Exit gate:** `GET /api/v1/atlas/graph` responds in `<50 ms` while an OCR ingest job is running; `python -m src.cli --help` executes in `<150 ms`; every CLI verb passes `--json` schema validation.

### Phase 6 — UI Template Swap & Identity Cutover
- Integrate the new frontend template in `ui/` against the `DataSource` adapter (`/api/v1/*` and `export-static` JSON).
- Rewrite `README.md` around the single Mathematical Concept & Relation Atlas identity, update `AGENTS.md` to reflect the clean `src/` layout, and archive obsolete v1 diagnosis docs.
- **Exit gate:** Live FastAPI server and `dist_static` export render identical Atlas, Note Reader, and Concept Inspector views; `README.md` presents one cohesive product thesis.

---

## 10. Non-Goals (Scope Guardrails)

- **Not a study planner, flashcard app, or quiz generator.** Spaced repetition, Pomodoro timers, and exam prep widgets are out of scope.
- **Not a multi-tenant cloud SaaS or distributed microservice cluster.** Comeback Helper runs locally for a single user on embedded SQLite + LanceDB.
- **Not a formal proof assistant (Lean/Coq).** Relations capture mathematical and pedagogical structure *as attested in the user's coursework*, backed by verbatim evidence quotes rather than machine-checked formal proofs.
