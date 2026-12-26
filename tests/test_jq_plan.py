from pathlib import Path
import subprocess
import tempfile
import unittest

STICK = Path(__file__).resolve().parents[1] / "stick"


class JqPlanTests(unittest.TestCase):
    def plan(self, *args):
        with tempfile.TemporaryDirectory() as tmp:
            result = subprocess.run(
                ["/bin/bash", STICK / "jq-plan.sh", *args], cwd=tmp,
                env={"PATH": tmp, "HOME": tmp}, text=True, capture_output=True, timeout=5,
            )
            self.assertEqual(list(Path(tmp).iterdir()), [])
            return result

    def test_native_choices(self):
        for name, arch in (("x86_64", "amd64"), ("amd64", "amd64"),
                           ("aarch64", "arm64"), ("arm64", "arm64")):
            with self.subTest(name=name):
                package = self.plan(name)
                asset = self.plan(name, "github")
                self.assertEqual(package.returncode, 0, package.stderr)
                self.assertEqual(package.stdout, f"jq:{arch}\n")
                self.assertEqual(asset.returncode, 0, asset.stderr)
                self.assertEqual(asset.stdout, "https://github.com/jqlang/jq/releases/latest/download/"
                                              f"jq-linux-{arch}\n")

    def test_no_implicit_fallback(self):
        for args in ((), ("",), ("riscv64",), ("i686", "github"), ("arm64", "other")):
            with self.subTest(args=args):
                result = self.plan(*args)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")
                self.assertIn("Expected" if "other" in args else "Unsupported", result.stderr)


if __name__ == "__main__":
    unittest.main()
