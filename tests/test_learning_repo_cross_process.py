import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from services.trainer.learning_repo import GitWriter

ROOT = Path(__file__).resolve().parents[1]

# Each process opens its own GitWriter on the same repo -- like the API server and a worker run on
# the deployed instance -- and commits a batch of distinct files as fast as it can.
WRITER = """
import sys
from services.trainer.learning_repo import GitWriter
writer = GitWriter(sys.argv[1])
for index in range(int(sys.argv[3])):
    writer.write_text(f"events/{sys.argv[2]}-{index}.json", "{}", f"event {sys.argv[2]} {index}")
"""


class CrossProcessWriteTests(unittest.TestCase):
    def test_two_processes_writing_at_once_each_commit_every_file(self):
        writes_each = 25
        with tempfile.TemporaryDirectory() as tmpdir:
            repo = str(Path(tmpdir) / "learning_repo")
            GitWriter(repo)  # initialize once, as the deployed repo already is
            processes = [
                subprocess.Popen(
                    [sys.executable, "-c", WRITER, repo, name, str(writes_each)],
                    cwd=str(ROOT),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                for name in ("api", "worker")
            ]
            for process in processes:
                _, stderr = process.communicate(timeout=120)
                self.assertEqual(process.returncode, 0, stderr)
            log = subprocess.run(
                ["git", "log", "--format=%s"], cwd=repo, capture_output=True, text=True, check=True
            ).stdout.splitlines()
            for name in ("api", "worker"):
                self.assertEqual(sum(line.startswith(f"event {name} ") for line in log), writes_each, name)


if __name__ == "__main__":
    unittest.main()
