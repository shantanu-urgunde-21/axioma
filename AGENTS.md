# AGENTS.md

Guidance for coding agents working in this repository.

> **Active Redesign Blueprint:** Read **[docs/REDESIGN.md](docs/REDESIGN.md)** before starting architectural, schema, API, or UI work. Phases 1–3 are complete under `src/`; Phases 4–6 replace the remaining v1 runtime under `services/`.

## Commands

```bash
# Tests — unittest only (pytest is not installed)
python -m unittest discover -s tests -v
python -m unittest tests.test_v2_atlas_phase3 -v
```

For v1 runtime commands while Phases 4–6 finish:
```bash
python -m src.server                               # dashboard + API on 127.0.0.1:8000
python -m src.cli graph-stats --json               # CLI --json contract
```

## Architecture (v2 Core Under `src/`)

- **Core vs. peripherals:** `src/atlas/` is the core Mathematical Concept & Relation Atlas (zero dependency on OCR, LanceDB, or FastAPI). Vault reading, PDF OCR, and RAG tutoring live in separate peripheral adapters (`src/vault/`, `src/ingest/`, `src/tutor/`).
- **Lazy configuration:** `src/config.py` (`get_settings()`, `override_settings()`) has zero import-time side effects and works without `.env`.
- **Single store of record:** `.storage/atlas.db` (SQLite with `PRAGMA foreign_keys = ON` and `WAL`) holds `notes -> sections -> mentions / edge_evidence`, `concepts`, `aliases`, `edges`, `msc_taxonomy_fts`, `wikidata_cache`, `review_queue`, and `distinct_concepts`.
- **Cascade garbage collection:** Re-indexing or deleting a note cascades through `sections -> mentions / edge_evidence`, then sweeps 0-evidence edges and 0-mention provisional concepts.
- **Scoped identity (`src/atlas/authority.py`):** Resolution walks `document -> course -> global -> math-gated Wikidata -> course-scoped LOCAL_<hash>`. Symbolic or short tokens (`is_symbolic_surface`) never query Wikidata or bind globally.
- **Three orthogonal projections (`src/atlas/projections.py`):** `prereq` (DAG enforced at write time), `spec` (DAG enforced at write time), and `equiv` (symmetric equivalence clusters). Multi-hop cycle conflicts are quarantined to `review_queue` rather than corrupting DAGs.
- **Isolated tests (`tests/helpers.py`):** All v2 tests inherit from `IsolatedTestCase` (`tempfile.TemporaryDirectory()` + `override_settings()`) and never touch developer `.storage/`.

## Conventions

- Logging uses `from src.log import log` (`configure_logging()` / `use_stderr_console()`).
- Standard `src.*` package imports only for v2 modules. (Legacy `services/` modules use short container imports via `src/__init__.py` until Phase 4 removes `services/`.)
- `.storage/`, `vault_backup/`, and `temp_uploads/` are gitignored and must never be committed.
- Historical v1 docs live in `docs/archive/`.
