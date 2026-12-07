import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from services.trainer.learning_repo import GitWriter


def _bare_remote(tmpdir: str) -> str:
    path = str(Path(tmpdir) / "remote.git")
    subprocess.run(["git", "init", "--bare", path], check=True, capture_output=True)
    return path


def _remote_log(remote_path: str) -> str:
    result = subprocess.run(
        ["git", "log", "--oneline", "--all"], cwd=remote_path, capture_output=True, text=True
    )
    return result.stdout


class LearningRepoRemoteSyncTests(unittest.TestCase):
    # No TRAINER_LEARNING_REPO_REMOTE configured is the default (every existing deployment and all
    # other tests) and must behave exactly as before: no remote, no network activity attempted.
    def test_no_remote_configured_is_a_no_op(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            writer = GitWriter(str(Path(tmpdir) / "learning_repo"))

            remotes = writer._run(["git", "remote"], check=False)

            self.assertEqual(remotes.stdout.strip(), "")
            self.assertTrue((writer.repo_path / "README.md").exists())

    # A fresh repo has zero commits (git doesn't track empty directories), so the very first
    # construction must create a real first commit and push it -- the "initial commit" a
    # from-scratch remote needs before it has anything to receive at all. A later write, followed
    # by a brand-new GitWriter construction (exactly what the worker does on every run, ~60s on
    # the deployed server), must pick up and push whatever was committed locally since the last
    # sync -- this is what turns "push on init" into an ongoing periodic backup.
    def test_initial_commit_is_pushed_and_later_writes_sync_on_the_next_construction(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            remote_path = _bare_remote(tmpdir)
            repo_dir = str(Path(tmpdir) / "learning_repo")
            with mock.patch.dict("os.environ", {"TRAINER_LEARNING_REPO_REMOTE": remote_path}):
                writer = GitWriter(repo_dir)
                self.assertIn("chore: initialize learning repository", _remote_log(remote_path))

                writer.write_deck({"deck_id": "d1", "title": "Test Deck", "created_at": "2026-01-01T00:00:00Z"})
                self.assertNotIn("deck: Test Deck", _remote_log(remote_path))  # not pushed yet

                GitWriter(repo_dir)
                self.assertIn("deck: Test Deck", _remote_log(remote_path))

    # A push failure (bad URL, unreachable host, auth rejected) must never raise out of
    # construction -- a backup going down must not take the whole app down with it.
    def test_an_unreachable_remote_does_not_raise(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            repo_dir = str(Path(tmpdir) / "learning_repo")
            bogus_remote = str(Path(tmpdir) / "does-not-exist.git")
            with mock.patch.dict("os.environ", {"TRAINER_LEARNING_REPO_REMOTE": bogus_remote}):
                writer = GitWriter(repo_dir)  # must not raise
            self.assertTrue((writer.repo_path / "README.md").exists())

    # An HTTPS remote authenticates via an access token injected as Basic Auth creds. The default
    # username is the form Bitbucket repository access tokens require.
    def test_https_remote_gets_the_token_injected_as_basic_auth(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            env = {
                "TRAINER_LEARNING_REPO_REMOTE": "https://git.example.invalid/someone/learning-repo.git",
                "TRAINER_LEARNING_REPO_REMOTE_TOKEN": "super-secret-token",
            }
            with mock.patch.dict("os.environ", env):
                writer = GitWriter(str(Path(tmpdir) / "learning_repo"))

                self.assertEqual(
                    writer._authenticated_remote_url(),
                    "https://x-token-auth:super-secret-token@git.example.invalid/someone/learning-repo.git",
                )

    # Other hosts may want a different username alongside the token (e.g. `oauth2` on GitLab).
    def test_https_remote_token_username_is_configurable(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            env = {
                "TRAINER_LEARNING_REPO_REMOTE": "https://git.example.invalid/someone/learning-repo.git",
                "TRAINER_LEARNING_REPO_REMOTE_TOKEN": "super-secret-token",
                "TRAINER_LEARNING_REPO_REMOTE_USERNAME": "oauth2",
            }
            with mock.patch.dict("os.environ", env):
                writer = GitWriter(str(Path(tmpdir) / "learning_repo"))

                self.assertEqual(
                    writer._authenticated_remote_url(),
                    "https://oauth2:super-secret-token@git.example.invalid/someone/learning-repo.git",
                )

    # A failed push's logged warning must never contain the raw token, even if it ended up in
    # git's own error text -- this is what reaches journalctl, visible well beyond this process.
    def test_a_failed_push_scrubs_the_token_from_the_warning(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            repo_dir = str(Path(tmpdir) / "learning_repo")
            env = {
                "TRAINER_LEARNING_REPO_REMOTE": "https://example.invalid/does-not-exist.git",
                "TRAINER_LEARNING_REPO_REMOTE_TOKEN": "super-secret-token",
            }
            with mock.patch.dict("os.environ", env):
                writer = GitWriter(repo_dir)
                with mock.patch("builtins.print") as mocked_print:
                    writer._sync_remote()

            for call in mocked_print.call_args_list:
                self.assertNotIn("super-secret-token", str(call))


if __name__ == "__main__":
    unittest.main()
