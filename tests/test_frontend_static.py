import os
import subprocess
import unittest


class FrontendStaticTests(unittest.TestCase):
    # Runs the web source checks for egress and transport-module usage.
    def test_npm_static_checks(self):
        # Delegate to the web test script so Python discovery runs frontend checks too.
        env = dict(os.environ)
        env["PATH"] = f"/usr/local/bin{os.pathsep}{env.get('PATH', '')}"
        result = subprocess.run(
            ["npm", "--prefix", "apps/web", "test"],
            text=True,
            capture_output=True,
            env=env,
        )
        # Surface npm stdout/stderr in the unittest failure message if the script fails.
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
