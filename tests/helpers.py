"""Isolated test harness guaranteeing zero reads/writes to developer `.storage/`."""

import tempfile
import unittest
from pathlib import Path

from src.config import Settings, override_settings


class IsolatedTestCase(unittest.TestCase):
    """Base TestCase providing temporary vault and storage directories per test."""

    def setUp(self) -> None:
        super().setUp()
        self._tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmpdir.cleanup)

        self.tmp_root = Path(self._tmpdir.name)
        self.vault_dir = self.tmp_root / "vault"
        self.storage_dir = self.tmp_root / "storage"
        self.vault_dir.mkdir(parents=True, exist_ok=True)
        self.storage_dir.mkdir(parents=True, exist_ok=True)

        self.settings = Settings(
            _env_file=None,
            obsidian_vault_location=str(self.vault_dir),
            storage_dir=str(self.storage_dir),
            gemini_api_key="",
        )
        ctx = override_settings(self.settings)
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)

    def write_note(self, course: str, filename: str, content: str) -> Path:
        """Creates a Markdown note inside the isolated temporary vault."""
        note_path = self.vault_dir / course / filename
        note_path.parent.mkdir(parents=True, exist_ok=True)
        note_path.write_text(content, encoding="utf-8")
        return note_path
