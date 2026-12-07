import tempfile
import unittest
from pathlib import Path

from services.worker.roam_sync_watch import find_org_files


class FindOrgFilesTests(unittest.TestCase):
    def test_finds_org_files_recursively_and_ignores_other_extensions(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "a.org").write_text("A")
            (root / "notes.md").write_text("ignored")
            nested = root / "daily"
            nested.mkdir()
            (nested / "2026-01-01.org").write_text("B")

            found = find_org_files(root)

            self.assertEqual(sorted(found.keys()), ["a.org", "daily/2026-01-01.org"])

    def test_ignores_emacs_lock_files_including_dangling_symlinks(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "a.org").write_text("A")
            (root / ".#a.org").symlink_to("user@host.12345:67890")  # dangling, as Emacs leaves it

            found = find_org_files(root)

            self.assertEqual(sorted(found.keys()), ["a.org"])


if __name__ == "__main__":
    unittest.main()
