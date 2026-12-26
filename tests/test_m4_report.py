from contextlib import redirect_stdout
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dev"))
import m4_report as report


class TesterReportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.sha = "a" * 40
        (self.base / "VERSION").write_text("version=0.0.4\nstage=alpha\ncommit=" + self.sha + "\n")
        self.package = self.base / "t3os-m4.deb"
        self.package.write_bytes(b"demo")
        self.digest = hashlib.sha256(self.package.read_bytes()).hexdigest()
        (self.base / "SHA256SUMS").write_text(self.digest + "  t3os-m4.deb\n")

    def test_read_only_report_never_echoes_failure_output(self):
        with patch.object(report.platform, "native_base", side_effect=ValueError("private-data")), \
                patch.object(report.platform, "check_install") as install, redirect_stdout(io.StringIO()) as out:
            self.assertEqual(report.show(self.base, kit=True), 1)
            install.assert_not_called()
        data = json.loads(out.getvalue())
        self.assertEqual(data["status"], "blocked")
        self.assertEqual(data["commit"], self.sha)
        self.assertEqual(data["package_sha256"], self.digest)
        self.assertNotIn("private-data", out.getvalue())
        self.assertNotIn(str(self.base), out.getvalue())

    def test_bad_or_redirected_package_never_reaches_system_checks(self):
        with patch.object(report.platform, "native_base") as check:
            self.package.write_bytes(b"bad")
            self.assertEqual(report.inspect(self.base, True)["stage"], "package-integrity")
            self.package.unlink()
            self.package.symlink_to(self.base / "VERSION")
            self.assertEqual(report.inspect(self.base, True)["stage"], "package-integrity")
            check.assert_not_called()

    def test_wrong_cpu_never_touches_hardware_or_apt(self):
        with patch.object(report.platform.platform, "machine", return_value="x86_64"), \
                patch.object(subprocess, "run") as run:
            result = report.inspect(self.base, kit=True)
        self.assertEqual(result["stage"], "linux-arm64")
        self.assertEqual(result["install_plan"], "not-checked")
        run.assert_not_called()

    def test_simulation_reports_counts_without_package_or_machine_names(self):
        with patch.object(report.platform, "native_base") as preflight, \
                patch.object(report.os, "sysconf", return_value=4096), \
                patch.object(report.platform, "check_install", return_value=["private-name", "t3os-m4"]) as check:
            data = report.inspect(self.base, True)
            check.assert_called_once_with(self.package, self.digest)
            self.assertFalse(preflight.call_args.kwargs["require_tools"])
        self.assertEqual(data["install_plan"], "simulated")
        self.assertEqual(data["package_changes"], 2)
        self.assertEqual(data["status"], "passed")
        self.assertEqual(data["native_boot"], "not-tested")
        self.assertEqual(data["process_page_bytes"], 4096)
        self.assertNotIn("private-name", json.dumps(data))

    def test_unsafe_plan_stops_at_apt(self):
        with patch.object(report.platform, "native_base"), \
                patch.object(report.platform, "check_install", side_effect=ValueError("blocked")):
            result = report.inspect(self.base, True)
            self.assertEqual(result["stage"], "install-plan")
            self.assertEqual(result["status"], "blocked")

    def test_linux_root_is_an_account_error(self):
        with patch.object(report.platform.platform, "system", return_value="Linux"), \
                patch.object(report.platform.platform, "machine", return_value="aarch64"), \
                patch.object(report.os, "geteuid", return_value=0), patch.object(subprocess, "run") as run:
            self.assertEqual(report.inspect(self.base, True)["stage"], "user-account")
            run.assert_not_called()

    def test_failed_simulations_report_fixed_reasons_without_apt_output(self):
        empty = "0 upgraded, 0 newly installed, 0 to remove and 0 not upgraded."
        with patch.object(report.platform, "native_base"), patch.object(report.platform, "check_deb"), \
                patch.object(subprocess, "run") as run:
            for output, reason in (("Remv private-name", "removal-or-downgrade"),
                                   ("Inst linux-image-private-name (1 local [arm64])", "protected-change"),
                                   ("Inst private-name (1 local [amd64])", "package-architecture"),
                                   ("Inst ", "incomplete-plan"), (empty, "candidate-not-selected")):
                with self.subTest(reason=reason):
                    run.return_value = subprocess.CompletedProcess([], 0, output)
                    data = report.inspect(self.base, True)
                    self.assertEqual(data["status"], "blocked")
                    self.assertEqual(data["reason"], reason)
                    self.assertNotIn("private-name", json.dumps(data))
            run.side_effect = subprocess.CalledProcessError(100, ["private-name"], stderr="private-name")
            data = report.inspect(self.base, True)
            self.assertEqual(data["reason"], "apt-resolution")
            self.assertNotIn("private-name", json.dumps(data))
            for stdout, stderr in (("The following packages will be REMOVED:\n  private-name", ""),
                                   ("", "E: Packages need to be removed but remove is disabled.")):
                run.side_effect = subprocess.CalledProcessError(100, ["apt-get"], output=stdout, stderr=stderr)
                data = report.inspect(self.base, True)
                self.assertEqual(data["reason"], "removal-or-downgrade")
                self.assertNotIn("private-name", json.dumps(data))


if __name__ == "__main__":
    unittest.main()
