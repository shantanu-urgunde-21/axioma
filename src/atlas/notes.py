"""Stored Markdown notes helper for `.storage/notes/` and SHA-256 diffing."""

from dataclasses import dataclass
import hashlib
from pathlib import Path
import re
from typing import Dict, List, Optional, Tuple

from src.atlas.store import AtlasStore
from src.config import get_settings

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)


@dataclass(frozen=True)
class StoredNote:
    course: str
    rel_path: str
    abs_path: Path
    title: str
    sha256: str
    frontmatter: Dict[str, str]


def parse_frontmatter(content: str) -> Tuple[Dict[str, str], str]:
    """Extracts flat `key: value` YAML frontmatter pairs and returns `(meta, body)`."""
    m = _FRONTMATTER_RE.match(content)
    if not m:
        return {}, content
    meta: Dict[str, str] = {}
    for line in m.group(1).splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        meta[k.strip().lower()] = v.strip().strip('"').strip("'")
    return meta, content[m.end() :]


def resolve_note_path(rel_path: str, notes_root: Optional[Path] = None) -> Path:
    """Resolves `rel_path` strictly inside `notes_root`, rejecting traversal attempts."""
    root = (notes_root or get_settings().notes_path).resolve()
    candidate = (root / rel_path).resolve()
    if not candidate.is_relative_to(root):
        raise ValueError(f"Path escapes notes root: {rel_path!r}")
    return candidate


def list_stored_notes(
    course: Optional[str] = None, notes_root: Optional[Path] = None
) -> List[StoredNote]:
    """Lists Markdown notes stored under `.storage/notes/`."""
    root = (notes_root or get_settings().notes_path).resolve()
    if not root.exists():
        return []
    notes: List[StoredNote] = []
    for md_path in sorted(root.rglob("*.md")):
        rel = md_path.relative_to(root)
        if any(part.startswith(".") for part in rel.parts):
            continue
        note_course = rel.parts[0] if len(rel.parts) > 1 else "General"
        if course and note_course != course:
            continue
        raw_bytes = md_path.read_bytes()
        sha = hashlib.sha256(raw_bytes).hexdigest()
        meta, _ = parse_frontmatter(raw_bytes.decode("utf-8"))
        notes.append(
            StoredNote(
                course=note_course,
                rel_path=rel.as_posix(),
                abs_path=md_path,
                title=meta.get("title") or md_path.stem,
                sha256=sha,
                frontmatter=meta,
            )
        )
    return notes


def read_stored_note(
    rel_path: str, notes_root: Optional[Path] = None
) -> Tuple[Dict[str, str], str]:
    target = resolve_note_path(rel_path, notes_root=notes_root)
    if not target.is_file():
        raise FileNotFoundError(f"Note not found: {rel_path!r}")
    return parse_frontmatter(target.read_text(encoding="utf-8"))


def find_stale_and_deleted(
    store: AtlasStore, notes_root: Optional[Path] = None
) -> Tuple[List[StoredNote], List[str]]:
    """Compares stored note SHA-256 hashes against `notes` in `AtlasStore`."""
    on_disk = list_stored_notes(notes_root=notes_root)
    disk_by_rel = {n.rel_path: n for n in on_disk}

    with store.connect() as conn:
        rows = conn.execute("SELECT id, rel_path, sha256 FROM notes").fetchall()
    db_by_rel = {str(r["rel_path"]): (str(r["id"]), str(r["sha256"])) for r in rows}

    stale = [
        note
        for rel, note in disk_by_rel.items()
        if rel not in db_by_rel or db_by_rel[rel][1] != note.sha256
    ]
    deleted_ids = [
        note_id for rel, (note_id, _) in db_by_rel.items() if rel not in disk_by_rel
    ]
    return stale, deleted_ids
