from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "dev"))
import ubuntu_tools as tools


class DependencyPlanTests(unittest.TestCase):
    def run_plan(self, arch):
        return subprocess.run([sys.executable, "-B", tools.__file__, "plan", arch],
                              text=True, capture_output=True, timeout=5)

    def test_both_plans_are_repeatable_and_native(self):
        for arch, machine in tools.MACHINES.items():
            with self.subTest(arch=arch):
                first = self.run_plan(arch)
                self.assertEqual(first.returncode, 0, first.stderr)
                self.assertEqual(first.stdout, self.run_plan(arch).stdout)
                jq = subprocess.check_output(["bash", ROOT / "stick/jq-plan.sh", machine], text=True).strip()
                self.assertTrue(first.stdout.startswith(jq + "="))
                self.assertEqual(len(first.stdout.splitlines()), 13)
                for line in first.stdout.splitlines():
                    self.assertRegex(line, rf"^[a-z0-9-]+:{arch}=\S+ [a-f0-9]{{64}}$")
        self.assertNotEqual(tools.plan("amd64"), tools.plan("arm64"))

    def test_unsupported_architecture_has_no_plan(self):
        result = self.run_plan("riscv64")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Unsupported Debian architecture", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_index_rejects_changed_or_missing_artifacts(self):
        for arch in tools.MACHINES:
            packages = tools.plan(arch)
            metadata = "\n\n".join(
                f"Package: {name}\nVersion: {version}\nArchitecture: {arch}\nSHA256: {digest}"
                for name, (version, digest) in packages.items())
            tools.check_index(arch, packages, metadata)
            for changed in ("", metadata.replace("Architecture:", "Other:"),
                            metadata.replace("Version:", "Other:"), metadata.replace("SHA256: ", "SHA256: 0")):
                with self.assertRaisesRegex(ValueError, "SHA-256"):
                    tools.check_index(arch, packages, changed)

    def test_install_rejects_foreign_targets_before_apt(self):
        with patch.object(sys, "argv", ["tools", "install", "arm64"]), \
                patch.object(tools.platform, "system", return_value="Linux"), \
                patch.object(tools.platform, "machine", return_value="x86_64"), \
                patch.object(subprocess, "run") as run:
            with self.assertRaisesRegex(ValueError, "native Linux"):
                tools.main()
            run.assert_not_called()

    def test_bad_checksum_stops_before_apt_install(self):
        version = tools.plan("arm64")["jq"][0]
        bad = f"Package: jq\nArchitecture: arm64\nVersion: {version}\nSHA256: {'0' * 64}"
        with patch.object(sys, "argv", ["tools", "install", "arm64"]), \
                patch.object(tools.platform, "system", return_value="Linux"), \
                patch.object(tools.platform, "machine", return_value="aarch64"), \
                patch.object(tools, "output", side_effect=["arm64", bad]), \
                patch.object(subprocess, "run") as run:
            release = {"ID": "ubuntu", "VERSION_ID": "26.04"}
            with patch.object(tools.platform, "freedesktop_os_release", return_value=release, create=True), \
                    self.assertRaisesRegex(ValueError, "jq:arm64"):
                tools.main()
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
