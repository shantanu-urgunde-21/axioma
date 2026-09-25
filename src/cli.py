"""Fast-startup Click CLI with machine-readable `--json` output contract."""

import json
from pathlib import Path
import sys
from typing import Any, Dict, Optional

import click


def _json_mode(_ctx: click.Context, _param: click.Parameter, value: bool) -> bool:
    if value:
        from src.log import use_stderr_console

        use_stderr_console()
    return value


_JSON = click.option(
    "--json",
    "as_json",
    is_flag=True,
    default=False,
    callback=_json_mode,
    help="Emit one JSON object on stdout and route logs to stderr.",
)


def _emit(payload: Dict[str, Any]) -> None:
    click.echo(json.dumps(payload, ensure_ascii=False))


def _fail(as_json: bool, command: str, err: Exception) -> None:
    if as_json:
        _emit({"status": "error", "command": command, "error": str(err)})
    else:
        click.echo(f"{command} error: {err}", err=True)
    sys.exit(1)


@click.group()
def main() -> None:
    """Axioma — Mathematical Concept & Relation Atlas CLI."""


# ---------------------------------------------------------------------------
# atlas subgroup
# ---------------------------------------------------------------------------


@main.group()
def atlas() -> None:
    """Index, inspect, and check health of the concept atlas."""


@atlas.command(name="index")
@click.option("--note", "note_path", default=None, type=click.Path(exists=True))
@click.option("--course", default="General")
@click.option("--force", is_flag=True, default=False)
@click.option("--llm/--no-llm", "use_llm", default=True)
@_JSON
def atlas_index(
    note_path: Optional[str],
    course: str,
    force: bool,
    use_llm: bool,
    as_json: bool,
) -> None:
    """Index one note or all stale stored notes into `.storage/atlas.db`."""
    try:
        import time
        from src.atlas.authority import AuthorityResolver
        from src.atlas.extractor import AtlasExtractor
        from src.atlas.notes import find_stale_and_deleted, list_stored_notes
        from src.atlas.store import AtlasStore
        from src.config import get_settings

        def _progress(msg: str) -> None:
            click.echo(msg, err=as_json)

        store = AtlasStore()
        store.init_db()
        extractor = AtlasExtractor(store, resolver=AuthorityResolver(store))

        if note_path:
            p = Path(note_path).resolve()
            t0 = time.perf_counter()
            _progress(f"[1/1] Indexing {p.name} ({course})...")
            report = extractor.index_note(p, course=course, use_llm=use_llm)
            _progress(
                f"      done in {time.perf_counter() - t0:.1f}s "
                f"(+{report.concepts_resolved} concepts, +{report.edges_written} edges)"
            )
            payload = {
                "status": "success",
                "command": "atlas index",
                "notes_indexed": 1,
                "concepts_resolved": report.concepts_resolved,
                "edges_written": report.edges_written,
            }
        else:
            notes_root = get_settings().notes_path
            if force:
                notes = list_stored_notes()
                deleted: list[str] = []
            else:
                notes, deleted = find_stale_and_deleted(store)
            _progress(
                f"Scanning {notes_root}: {len(notes)} note(s) to index, {len(deleted)} deleted "
                f"(llm={'on' if use_llm else 'off'}, force={force})"
            )
            if not notes and not deleted:
                _progress(f"No Markdown notes found under {notes_root}.")
            if deleted:
                with store.connect() as conn:
                    for nid in deleted:
                        store.delete_note(conn, nid)
            concepts_total = 0
            edges_total = 0
            t_all = time.perf_counter()
            for idx, note in enumerate(notes, start=1):
                t0 = time.perf_counter()
                _progress(f"[{idx}/{len(notes)}] Indexing {note.rel_path}...")
                rep = extractor.index_note(
                    note.abs_path,
                    course=note.course,
                    rel_path=note.rel_path,
                    msc_prefix=note.frontmatter.get("msc_prefix"),
                    use_llm=use_llm,
                )
                concepts_total += rep.concepts_resolved
                edges_total += rep.edges_written
                _progress(
                    f"      done in {time.perf_counter() - t0:.1f}s "
                    f"(+{rep.concepts_resolved} concepts, +{rep.edges_written} edges)"
                )
            if notes:
                _progress(f"Finished {len(notes)} note(s) in {time.perf_counter() - t_all:.1f}s.")
            payload = {
                "status": "success",
                "command": "atlas index",
                "notes_indexed": len(notes),
                "notes_deleted": len(deleted),
                "concepts_resolved": concepts_total,
                "edges_written": edges_total,
            }

        if as_json:
            _emit(payload)
        else:
            click.echo(
                f"Indexed {payload['notes_indexed']} note(s): "
                f"{payload['concepts_resolved']} concepts, {payload['edges_written']} edges."
            )
    except Exception as exc:
        _fail(as_json, "atlas index", exc)


@atlas.command(name="preview")
@click.option("--note", "note_path", required=True, type=click.Path(exists=True))
@click.option("--course", default="General")
@click.option("--llm/--no-llm", "use_llm", default=False)
@_JSON
def atlas_preview(
    note_path: str, course: str, use_llm: bool, as_json: bool
) -> None:
    """Dry-run extraction and validation on a note without writing to SQLite."""
    try:
        from src.atlas.extractor import AtlasExtractor
        from src.atlas.store import AtlasStore

        store = AtlasStore()
        store.init_db()
        extractor = AtlasExtractor(store)
        res = extractor.preview_note(
            Path(note_path).resolve(), course=course, use_llm=use_llm
        )
        payload = {"status": "success", "command": "atlas preview", **res}
        if as_json:
            _emit(payload)
        else:
            click.echo(
                f"Preview ({res['sections']} sections): "
                f"{len(res['concepts'])} concepts, {len(res['edges'])} edges."
            )
    except Exception as exc:
        _fail(as_json, "atlas preview", exc)


@atlas.command(name="stats")
@_JSON
def atlas_stats(as_json: bool) -> None:
    """Show SQLite store counts."""
    try:
        from src.atlas.store import AtlasStore

        store = AtlasStore()
        store.init_db()
        data = store.stats()
        payload = {"status": "success", "command": "atlas stats", **data}
        if as_json:
            _emit(payload)
        else:
            for k, v in data.items():
                click.echo(f"{k}: {v}")
    except Exception as exc:
        _fail(as_json, "atlas stats", exc)


@atlas.command(name="health")
@_JSON
def atlas_health(as_json: bool) -> None:
    """Compute structural health, DAG checks, isolate ratio, and relation distribution."""
    try:
        from src.atlas.health import compute_health
        from src.atlas.store import AtlasStore

        store = AtlasStore()
        store.init_db()
        report = compute_health(store)
        payload = {"status": "success", "command": "atlas health", **report}
        if as_json:
            _emit(payload)
        else:
            click.echo(
                f"Nodes={report['nodes']} Edges={report['edges']} "
                f"DAG(prereq={report['is_dag']['prereq']}, spec={report['is_dag']['spec']}) "
                f"DEPENDS_ON={report['depends_on_ratio']:.1%}"
            )
    except Exception as exc:
        _fail(as_json, "atlas health", exc)


# ---------------------------------------------------------------------------
# review subgroup
# ---------------------------------------------------------------------------


@main.group()
def review() -> None:
    """Inspect and resolve cross-course candidates and cycle conflicts."""


@review.command(name="list")
@click.option("--status", default="open")
@click.option("--kind", default=None)
@_JSON
def review_list(status: str, kind: Optional[str], as_json: bool) -> None:
    try:
        from src.atlas.store import AtlasStore

        store = AtlasStore()
        store.init_db()
        items = store.list_reviews(status=status, kind=kind)
        if as_json:
            _emit({"status": "success", "command": "review list", "items": items})
        else:
            for item in items:
                click.echo(f"#{item['id']} [{item['kind']}] {item['concept_id']} <-> {item['candidate_id']}")
    except Exception as exc:
        _fail(as_json, "review list", exc)


@review.command(name="merge")
@click.argument("src_id")
@click.argument("dst_id")
@click.option("--review-id", type=int, default=None)
@_JSON
def review_merge(
    src_id: str, dst_id: str, review_id: Optional[int], as_json: bool
) -> None:
    try:
        from src.atlas.store import AtlasStore

        store = AtlasStore()
        store.init_db()
        store.merge_concepts(src_id, dst_id, review_id=review_id)
        if as_json:
            _emit(
                {
                    "status": "success",
                    "command": "review merge",
                    "merged_into": dst_id,
                }
            )
        else:
            click.echo(f"Merged {src_id} into {dst_id}.")
    except Exception as exc:
        _fail(as_json, "review merge", exc)


@review.command(name="distinct")
@click.argument("id_a")
@click.argument("id_b")
@click.option("--review-id", type=int, default=None)
@_JSON
def review_distinct(
    id_a: str, id_b: str, review_id: Optional[int], as_json: bool
) -> None:
    try:
        from src.atlas.store import AtlasStore

        store = AtlasStore()
        store.init_db()
        store.mark_distinct(id_a, id_b, review_id=review_id)
        if as_json:
            _emit({"status": "success", "command": "review distinct", "pair": sorted([id_a, id_b])})
        else:
            click.echo(f"Marked {id_a} and {id_b} distinct.")
    except Exception as exc:
        _fail(as_json, "review distinct", exc)


@review.command(name="dismiss")
@click.argument("review_id", type=int)
@_JSON
def review_dismiss(review_id: int, as_json: bool) -> None:
    try:
        from src.atlas.store import AtlasStore

        store = AtlasStore()
        store.init_db()
        store.dismiss_review(review_id)
        if as_json:
            _emit({"status": "success", "command": "review dismiss", "review_id": review_id})
        else:
            click.echo(f"Dismissed review #{review_id}.")
    except Exception as exc:
        _fail(as_json, "review dismiss", exc)


# ---------------------------------------------------------------------------
# authority subgroup
# ---------------------------------------------------------------------------


@main.group()
def authority() -> None:
    """Seed MSC2020 taxonomy and test scoped concept resolution."""


@authority.command(name="seed-msc")
@click.option("--csv", "csv_path", default=None, type=click.Path(exists=True))
@_JSON
def authority_seed_msc(csv_path: Optional[str], as_json: bool) -> None:
    try:
        from src.atlas.authority import seed_msc2020
        from src.atlas.store import AtlasStore

        store = AtlasStore()
        store.init_db()
        res = seed_msc2020(store, csv_path=Path(csv_path) if csv_path else None)
        if as_json:
            _emit({"status": "success", "command": "authority seed-msc", **res})
        else:
            click.echo(f"Loaded {res['rows_loaded']} MSC2020 codes.")
    except Exception as exc:
        _fail(as_json, "authority seed-msc", exc)


@authority.command(name="resolve")
@click.option("--label", required=True)
@click.option("--course", default="General")
@_JSON
def authority_resolve(label: str, course: str, as_json: bool) -> None:
    try:
        from dataclasses import asdict
        from src.atlas.authority import AuthorityResolver
        from src.atlas.store import AtlasStore

        store = AtlasStore()
        store.init_db()
        res = AuthorityResolver(store).resolve(label, course_id=course)
        if as_json:
            _emit({"status": "success", "command": "authority resolve", **asdict(res)})
        else:
            click.echo(f"{label} -> {res.concept_id} ({res.authority}, scope={res.matched_scope})")
    except Exception as exc:
        _fail(as_json, "authority resolve", exc)


@authority.command(name="stats")
@_JSON
def authority_stats(as_json: bool) -> None:
    try:
        from src.atlas.store import AtlasStore

        store = AtlasStore()
        store.init_db()
        data = store.stats()
        if as_json:
            _emit({"status": "success", "command": "authority stats", **data})
        else:
            click.echo(f"Concepts={data['concepts']} Aliases={data['aliases']} MSC={data['msc_codes']}")
    except Exception as exc:
        _fail(as_json, "authority stats", exc)


# ---------------------------------------------------------------------------
# ingest & tutor
# ---------------------------------------------------------------------------


@main.command()
@click.option("--file", "-f", "pdf_file", required=True, type=click.Path(exists=True))
@click.option("--course", "-c", required=True)
@click.option("--index", "auto_index", is_flag=True, default=False)
@_JSON
def ingest(pdf_file: str, course: str, auto_index: bool, as_json: bool) -> None:
    """Ingest a PDF into stored notes (optionally indexing into Atlas)."""
    try:
        from src.ingest.pipeline import IngestionPipeline

        note_path = IngestionPipeline().process_pdf(pdf_file, course_name=course)
        payload: Dict[str, Any] = {
            "status": "success",
            "command": "ingest",
            "note_path": str(note_path),
            "course": course,
            "indexed": False,
        }
        if auto_index:
            from src.atlas.extractor import AtlasExtractor
            from src.atlas.store import AtlasStore

            store = AtlasStore()
            store.init_db()
            rep = AtlasExtractor(store).index_note(
                note_path, course=course, rel_path=f"{course}/{note_path.name}"
            )
            payload.update(
                {
                    "indexed": True,
                    "concepts_resolved": rep.concepts_resolved,
                    "edges_written": rep.edges_written,
                }
            )
        if as_json:
            _emit(payload)
        else:
            click.echo(f"Saved note: {note_path}")
    except Exception as exc:
        _fail(as_json, "ingest", exc)


@main.group()
def tutor() -> None:
    """Rebuild vector index or ask a hybrid RAG question."""


@tutor.command(name="rebuild-vectors")
@_JSON
def tutor_rebuild_vectors(as_json: bool) -> None:
    try:
        import time
        from src.atlas.notes import list_stored_notes
        from src.config import get_settings
        from src.tutor.chunker import chunk_math_markdown
        from src.tutor.vector_store import LocalVectorStore

        def _progress(msg: str) -> None:
            click.echo(msg, err=as_json)

        notes_root = get_settings().notes_path
        notes = list_stored_notes()
        _progress(f"Scanning {notes_root}: {len(notes)} note(s) to embed into LanceDB...")
        if not notes:
            _progress(f"No Markdown notes found under {notes_root}.")
        vs = LocalVectorStore()
        total = 0
        t_all = time.perf_counter()
        for idx, note in enumerate(notes, start=1):
            t0 = time.perf_counter()
            chunks = chunk_math_markdown(
                note.abs_path.read_text(encoding="utf-8"), note.course, note.abs_path.name
            )
            added = vs.add_chunks(chunks) if chunks else 0
            total += added
            _progress(
                f"[{idx}/{len(notes)}] {note.rel_path} -> {added} chunk(s) "
                f"({time.perf_counter() - t0:.1f}s)"
            )
        if notes:
            _progress(f"Finished {total} chunk(s) in {time.perf_counter() - t_all:.1f}s.")
        if as_json:
            _emit({"status": "success", "command": "tutor rebuild-vectors", "chunks": total})
        else:
            click.echo(f"Indexed {total} chunks into LanceDB.")
    except Exception as exc:
        _fail(as_json, "tutor rebuild-vectors", exc)


@tutor.command(name="query")
@click.option("--prompt", "-p", required=True)
@click.option("--course", "-c", default=None)
@click.option("--top-k", default=5, type=int)
@_JSON
def tutor_query(
    prompt: str, course: Optional[str], top_k: int, as_json: bool
) -> None:
    try:
        from src.atlas.projections import AtlasProjections
        from src.atlas.store import AtlasStore
        from src.tutor.engine import TutorEngine
        from src.tutor.vector_store import LocalVectorStore

        store = AtlasStore()
        store.init_db()
        engine = TutorEngine(store, AtlasProjections(store), LocalVectorStore())
        res = engine.query(prompt, top_k=top_k, course=course)
        if as_json:
            _emit({"status": "success", "command": "tutor query", **res})
        else:
            click.echo(res["answer"])
    except Exception as exc:
        _fail(as_json, "tutor query", exc)


if __name__ == "__main__":
    main()
