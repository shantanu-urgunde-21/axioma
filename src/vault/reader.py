"""Read-only Obsidian vault adapter with traversal protection and SQLite SHA-256 diffing."""

from dataclasses import dataclass
import hashlib
from pathlib import Path
import re
from typing import Dict, List, Optional, Tuple

from src.atlas.store import AtlasStore
from src.config import get_settings

_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)
_WIKILINK_RE = re.compile(r"\[\[(.*?)\]\]")


@dataclass(frozen=True)
class NoteFile:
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


class VaultReader:
    """Reads Markdown notes from an Obsidian vault safely."""

    def __init__(self, vault_path: Optional[Path] = None) -> None:
        self._vault_path = vault_path

    @property
    def vault_path(self) -> Path:
        root = self._vault_path if self._vault_path is not None else get_settings().vault_path
        return root.resolve()

    def list_courses(self) -> List[str]:
        root = self.vault_path
        if not root.exists():
            return []
        return sorted(
            child.name
            for child in root.iterdir()
            if child.is_dir() and not child.name.startswith(".")
        )

    def resolve_safe_path(self, rel_path: str) -> Path:
        """Resolves `rel_path` strictly inside `vault_path`, rejecting traversal attempts."""
        root = self.vault_path
        candidate = (root / rel_path).resolve()
        if not candidate.is_relative_to(root):
            raise ValueError(f"Path escapes vault root: {rel_path!r}")
        return candidate

    def list_notes(self, course: Optional[str] = None) -> List[NoteFile]:
        root = self.vault_path
        if not root.exists():
            return []
        notes: List[NoteFile] = []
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
                NoteFile(
                    course=note_course,
                    rel_path=rel.as_posix(),
                    abs_path=md_path,
                    title=meta.get("title") or md_path.stem,
                    sha256=sha,
                    frontmatter=meta,
                )
            )
        return notes

    def read_note(self, rel_path: str) -> Tuple[Dict[str, str], str]:
        target = self.resolve_safe_path(rel_path)
        if not target.is_file():
            raise FileNotFoundError(f"Note not found: {rel_path!r}")
        content = target.read_text(encoding="utf-8")
        return parse_frontmatter(content)

    @staticmethod
    def extract_wikilinks(content: str) -> List[str]:
        return [m.split("|")[0].strip() for m in _WIKILINK_RE.findall(content) if m.strip()]

    def find_stale_and_deleted(
        self, store: AtlasStore
    ) -> Tuple[List[NoteFile], List[str]]:
        """Compares vault SHA-256 hashes against `notes` in `AtlasStore`."""
        on_disk = self.list_notes()
        disk_by_rel = {n.rel_path: n for n in on_disk}

        with store.connect() as conn:
            rows = conn.execute("SELECT id, rel_path, sha256 FROM notes").fetchall()
        db_by_rel = {str(r["rel_path"]): (str(r["id"]), str(r["sha256"])) for r in rows}

        stale: List[NoteFile] = []
        for rel, note in disk_by_rel.items():
            db_entry = db_by_rel.get(rel)
            if db_entry is None or db_entry[1] != note.sha256:
                stale.append(note)

        deleted_note_ids = [
            note_id for rel, (note_id, _) in db_by_rel.items() if rel not in disk_by_rel
        ]
        return stale, deleted_note_ids
