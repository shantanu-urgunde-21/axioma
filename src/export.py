"""Static JSON + frontend bundle exporter matching /api/v1/* response schemas."""

import json
from pathlib import Path
import shutil
from typing import Any, Dict, Optional

from src.atlas.health import compute_health
from src.atlas.projections import AtlasProjections
from src.atlas.store import AtlasStore
from src.vault.reader import VaultReader


def export_static_bundle(
    out_dir: Path,
    *,
    store: Optional[AtlasStore] = None,
    projections: Optional[AtlasProjections] = None,
    vault_reader: Optional[VaultReader] = None,
    ui_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """Exports static JSON snapshots matching `/api/v1/atlas/*` and `/api/v1/vault/*`."""
    active_store = store or AtlasStore()
    active_store.init_db()
    active_proj = projections or AtlasProjections(active_store)
    active_vault = vault_reader or VaultReader()

    out = out_dir.resolve()
    data_dir = out / "data"
    atlas_dir = data_dir / "atlas"
    vault_dir = data_dir / "vault"
    concepts_dir = atlas_dir / "concepts"
    atlas_dir.mkdir(parents=True, exist_ok=True)
    vault_dir.mkdir(parents=True, exist_ok=True)
    concepts_dir.mkdir(parents=True, exist_ok=True)

    # 1. Projections matching GET /api/v1/atlas/graph?projection=...
    for proj_name in ("all", "prereq", "spec", "equiv"):
        payload = active_proj.serialize(projection=proj_name)
        (atlas_dir / f"graph_{proj_name}.json").write_text(
            json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8"
        )

    # 2. Health matching GET /api/v1/atlas/health
    health = compute_health(active_store, active_proj)
    (atlas_dir / "health.json").write_text(
        json.dumps(health, indent=2, ensure_ascii=False), encoding="utf-8"
    )

    # 3. Vault courses & notes matching GET /api/v1/vault/courses and /notes
    notes = active_vault.list_notes()
    course_counts: dict[str, int] = {c: 0 for c in active_vault.list_courses()}
    for n in notes:
        course_counts[n.course] = course_counts.get(n.course, 0) + 1

    (vault_dir / "courses.json").write_text(
        json.dumps(
            {
                "courses": [
                    {"name": c, "note_count": course_counts[c]}
                    for c in sorted(course_counts)
                ]
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (vault_dir / "notes.json").write_text(
        json.dumps(
            {
                "notes": [
                    {
                        "course": n.course,
                        "rel_path": n.rel_path,
                        "title": n.title,
                        "sha256": n.sha256,
                    }
                    for n in notes
                ]
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    # 4. Copy frontend assets if present.
    repo_root = Path(__file__).resolve().parent.parent
    src_ui = ui_dir or (repo_root / "ui" if (repo_root / "ui").exists() else repo_root / "static")
    if src_ui.exists():
        for item in src_ui.iterdir():
            dest = out / item.name
            if item.is_dir():
                if dest.exists():
                    shutil.rmtree(dest)
                shutil.copytree(item, dest)
            elif item.name == "index.html":
                html = item.read_text(encoding="utf-8")
                html = html.replace(
                    '<meta name="build-mode" content="live">',
                    '<meta name="build-mode" content="static">',
                )
                html = html.replace('"/static/', '"./')
                dest.write_text(html, encoding="utf-8")
            else:
                shutil.copy2(item, dest)
    (out / ".nojekyll").write_text("", encoding="utf-8")

    return {
        "out_dir": str(out),
        "nodes": health["nodes"],
        "edges": health["edges"],
        "notes": len(notes),
    }
