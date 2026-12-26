import hashlib
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dev"))
import guest_artifacts
import vite_native


class ViteTests(unittest.TestCase):
    def test_lock_matches_the_selected_vite_release(self):
        release = guest_artifacts.plan("arm64")["vp"]["version"]
        pins = vite_native.plan(release)
        self.assertEqual(len(pins), 7)
        with self.assertRaises(ValueError):
            vite_native.plan("missing")

    def test_only_known_native_files_can_reach_the_inspector(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve() / "example"
            base.mkdir(mode=0o700)
            data = b"\x7fELFfixture"
            target = base / "demo"
            target.write_bytes(data)
            target.chmod(0o600)

            def pins(version):
                return {"demo": {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}}

            with patch.object(vite_native, "plan", side_effect=pins):
                link = base / "link"
                link.symlink_to("demo")
                self.assertEqual(vite_native.verify(base), [target])
                link.unlink()
                link.symlink_to(base.parent)
                with self.assertRaisesRegex(ValueError, "links"):
                    vite_native.verify(base)
                link.unlink()
                link.write_bytes(data)
                link.chmod(0o600)
                with self.assertRaisesRegex(ValueError, "Unexpected native"):
                    vite_native.verify(base)
                link.unlink()
                target.write_bytes(data[:-1] + b"X")
                with self.assertRaisesRegex(ValueError, "digest"):
                    vite_native.verify(base)
                target.unlink()
                with self.assertRaisesRegex(ValueError, "missing"):
                    vite_native.verify(base)
                base.chmod(0o775)
                with self.assertRaisesRegex(ValueError, "private"):
                    vite_native.verify(base)


if __name__ == "__main__":
    unittest.main()
