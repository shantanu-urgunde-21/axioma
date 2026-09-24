"""Isolated test harness guaranteeing zero reads/writes to developer `.storage/`."""

import tempfile
import unittest
from pathlib import Path

from src.config import Settings, override_settings


class IsolatedTestCase(unittest.TestCase):
    """Base TestCase providing an isolated temporary storage directory per test."""

    def setUp(self) -> None:
        super().setUp()
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)

        self.tmp_root = Path(self._tmpdir.name)
        self.storage_dir = self.tmp_root / "storage"
        self.notes_dir = self.storage_dir / "notes"
        self.notes_dir.mkdir(parents=True, exist_ok=True)

        self.settings = Settings(
            _env_file=None,
            storage_dir=str(self.storage_dir),
            gemini_api_key="",
        )
        ctx = override_settings(self.settings)
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)

    def write_note(self, course: str, filename: str, content: str) -> Path:
        """Creates a Markdown note inside the isolated `.storage/notes/` directory."""
        note_path = self.notes_dir / course / filename
        note_path.parent.mkdir(parents=True, exist_ok=True)
        note_path.write_text(content, encoding="utf-8")
        return note_path
