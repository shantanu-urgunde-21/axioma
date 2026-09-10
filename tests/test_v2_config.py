"""Tests for Phase 1 lazy configuration, logging, and isolated test harness."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from src.config import Settings, get_settings, override_settings, reset_settings
from src.log import configure_logging, log
from tests.helpers import IsolatedTestCase

REPO_ROOT = Path(__file__).resolve().parent.parent


class TestLazyConfigAndLogging(unittest.TestCase):
    def tearDown(self) -> None:
        reset_settings()

    def test_import_without_env_or_storage_side_effects(self):
        with tempfile.TemporaryDirectory() as empty_cwd:
            env = {
                k: v
                for k, v in os.environ.items()
                if k not in {"GEMINI_API_KEY", "OBSIDIAN_VAULT_LOCATION", "STORAGE_DIR"}
            }
            env["PYTHONPATH"] = str(REPO_ROOT)

            proc = subprocess.run(
                [
                    sys.executable,
                    "-c",
                    (
                        "import src.config, src.log; "
                        "s = src.config.Settings(_env_file=None); "
                        "print(s.atlas_db_path)"
                    ),
                ],
                cwd=empty_cwd,
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )

            self.assertEqual(proc.returncode, 0, msg=proc.stderr)
            self.assertIn("atlas.db", proc.stdout)
            self.assertFalse((Path(empty_cwd) / ".storage").exists())

    def test_require_gemini_key_behavior(self):
        empty = Settings(_env_file=None, gemini_api_key="")
        self.assertEqual(empty.gemini_api_key, "")
        with self.assertRaises(RuntimeError):
            empty.require_gemini_key()

        configured = Settings(_env_file=None, gemini_api_key="test-key")
        self.assertEqual(configured.require_gemini_key(), "test-key")

    def test_override_settings_restores_previous_override(self):
        outer = Settings(_env_file=None, storage_dir="./outer_storage")
        inner = Settings(_env_file=None, storage_dir="./inner_storage")

        with override_settings(outer):
            self.assertEqual(get_settings().storage_dir, "./outer_storage")
            with override_settings(inner):
                self.assertEqual(get_settings().storage_dir, "./inner_storage")
            self.assertEqual(get_settings().storage_dir, "./outer_storage")


class TestIsolatedHarnessAndLogs(IsolatedTestCase):
    def test_harness_routes_paths_to_tmpdir(self):
        active = get_settings()
        self.assertEqual(active.storage_path, self.storage_dir.resolve())
        self.assertEqual(active.vault_path, self.vault_dir.resolve())
        self.assertEqual(active.atlas_db_path, self.storage_dir.resolve() / "atlas.db")

        note = self.write_note("Linear Algebra", "Lecture 1.md", "# Eigenvalues\n")
        self.assertTrue(note.exists())
        self.assertTrue(note.is_relative_to(self.vault_dir))

    def test_configure_logging_writes_to_temp_log_dir(self):
        log_dir = self.storage_dir / "logs"
        configure_logging(log_dir=log_dir, stderr=True, level="INFO")
        self.addCleanup(log.remove)

        log.info("isolated phase 1 log test")
        log_file = log_dir / "app.log"
        self.assertTrue(log_file.exists())
        self.assertIn("isolated phase 1 log test", log_file.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
