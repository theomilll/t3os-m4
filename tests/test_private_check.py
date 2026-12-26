from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


class PrivateCheckTests(unittest.TestCase):
    def test_export_blocks_local_state_in_worktree_and_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = {"PATH": "/usr/bin:/bin", "HOME": tmp, "GIT_CONFIG_NOSYSTEM": "1"}
            check = root / "tests/private-check.sh"
            check.parent.mkdir()
            shutil.copy2(Path(__file__).with_name("private-check.sh"), check)
            (root / "README.md").write_text("test\n")

            def git(*args):
                return subprocess.check_output(
                    ["git", "-c", "user.name=tester", "-c", "user.email=tester@example.com", *args],
                    cwd=root, env=env, text=True, timeout=5).strip()

            def verify(code, *args):
                result = subprocess.run([check, *args], cwd=root, env=env, text=True, timeout=10, capture_output=True)
                self.assertEqual(result.returncode, code, result.stderr)
                self.assertNotIn("private-name", result.stderr + result.stdout)

            git("init", "-q")
            git("add", ".")
            clean = git("write-tree")
            verify(0)
            for path in (".local/state", "nested/.local/a\nb", "private-name-HANDOFF.md", "nested/VM-HANDOFF.md"):
                with self.subTest(path=path):
                    file = root / path
                    file.parent.mkdir(exist_ok=True, parents=True)
                    file.write_text("fixture")
                    git("add", "-f", "--", path)
                    verify(1)
                    revision = git("commit-tree", git("write-tree"), "-m", "test")
                    git("read-tree", clean)
                    verify(1, revision)
            verify(0)


if __name__ == "__main__":
    unittest.main()
