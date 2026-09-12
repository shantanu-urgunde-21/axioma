# Comeback Helper

A local-first mathematical concept and relation atlas built from your Markdown and LaTeX notes.

Instead of storing lectures as flat files or dumping chunks into a generic vector database, Comeback Helper resolves mathematical concepts within their proper course context, separates prerequisite chains from specializations and logical equivalences, and anchors every link to a verbatim quote in your notes.

## Why this exists

Course notes are written chronologically (`Lecture 1`, `Lecture 2`), while mathematics is structural and cross-course:

- **Overloaded symbols collide in naive search.** `T` is a linear operator in one class and a topology in another; `normal` means three different things across Algebra, Analysis, and Probability.
- **Chunk retrieval misses how ideas relate.** Vector similarity finds paragraphs containing the same words, not whether a theorem *depends on* a hypothesis, *specializes* an earlier theorem, or *characterizes* a definition.
- **Unverified LLM graphs drift.** Without an external identity authority and strict relation signatures, language models re-coin duplicate nodes under slightly different spellings and emit cycles between mutually related concepts.

## How it works

1. **Scoped concept identity:** Surface forms resolve from narrowest scope outward (`document -> course -> global`). Short or symbolic notation (`T`, `L`, `\ker(T)`) stays course-scoped and never binds globally. Non-symbolic terms check a cached, math-filtered Wikidata lookup (`P2812` MathWorld, `P7554` EoM, etc., rejecting papers and disambiguation pages) or mint a course-scoped `LOCAL_<hash>` ID and flag cross-course matches for review.
2. **Two-axis typing & closed MSC2020 tags:** Every concept has an intrinsic `kind` (`Object`, `Statement`, `Definition`, `Method`, `Formula`, `Proof`, `Example`), a reported-only `role` (`Theorem`, `Lemma`, `Corollary`, `Axiom`, `Proposition`, `Conjecture`) when stated by the note, and an MSC2020 classification matched via SQLite FTS5.
3. **Three orthogonal graph projections:** One normalized SQLite store (`.storage/atlas.db` with foreign keys enabled) feeds three separate NetworkX projections:
   - **Prerequisite & Proof DAG** (`DEPENDS_ON`, `USES_DEFINITION`, `HAS_HYPOTHESIS`, `USES_IN_PROOF`, `COROLLARY_OF`, `PROVED_BY`) — cycle-free by construction at write time.
   - **Specialization DAG** (`SPECIAL_CASE_OF`, `INSTANCE_OF`) — cycle-free taxonomic hierarchy.
   - **Equivalence Clusters** (`EQUIVALENT_TO`, `CHARACTERIZES`) — symmetric clusters rather than a forced DAG.
4. **Decoupled adapters:** Optional PDF/handwriting OCR (`src/ingest/`) writes Markdown notes to your Obsidian vault, and a math-aware RAG tutor (`src/tutor/`) pairs LanceDB hybrid search with bounded 1-hop atlas subgraphs.

## Quick start

```bash
git clone https://github.com/shantanu-urgunde-21/comeback-helper.git
cd comeback-helper
python -m venv .venv
.venv\Scripts\activate      # Windows (or source .venv/bin/activate on Unix)
pip install -r requirements.txt
cp .env.example .env        # optional for offline tests; add GEMINI_API_KEY for cloud LLM/OCR
```

Run the isolated test suite (uses temporary directories only, never touches `.storage/`):

```bash
python -m unittest discover -s tests -v
```

## Repository layout

```
comeback_helper/
├── src/
│   ├── atlas/       Core domain: schema, SQLite store, scoped authority, extractor, projections, health
│   ├── vault/       Obsidian Markdown reader and SHA-256 diffing
│   ├── ingest/      Optional PDF / handwriting OCR to Markdown notes
│   ├── tutor/       Optional math-aware chunking, LanceDB hybrid search, and RAG synthesis
│   ├── llm/         Lazy Gemini / Ollama clients and fallback ladder
│   ├── config.py    Lazy Pydantic settings (safe to import without .env)
│   └── log.py       Loguru logging setup
├── tests/           Isolated unittest suite (temporary directories only)
├── docs/
│   ├── REDESIGN.md  Active architecture and phase blueprint
│   └── archive/     Historical v1 design notes and post-mortems
├── static/          v1 frontend assets (pending Phase 6 template replacement)
└── requirements.txt
```

## Status & License

Currently undergoing a clean-slate rebuild from v1 to the architecture specified in [docs/REDESIGN.md](docs/REDESIGN.md) (Phases 1–3 complete; Phases 4–6 in progress).

Licensed under the [Apache License 2.0](LICENSE).
