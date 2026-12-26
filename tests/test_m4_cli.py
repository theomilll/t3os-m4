from contextlib import nullcontext, redirect_stdout
import hashlib
import io
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

DEV = Path(__file__).resolve().parents[1] / "dev"
sys.path.insert(0, str(DEV))
import m4_platform as platform
import m4_runtime as runtime


class CliTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.cli = runpy.run_path(str(DEV / "m4"))["main"]

    def test_native_guard_precedes_any_workspace_or_package_action(self):
        with patch.object(platform.platform, "system", return_value="Darwin"), \
                patch.object(runtime, "lock") as acquire, patch.object(platform, "check_install") as install:
            for cmd in (["prepare", "--fetch-tools"], ["verify"], ["use", "a" * 40], ["workspace", "list"],
                        ["run", "dummy"], ["screen", "list"], ["check-package", "missing", "--sha256", "a" * 64]):
                with patch.object(sys, "argv", ["m4", *cmd]), self.assertRaises(ValueError):
                    self.cli()
            acquire.assert_not_called()
            install.assert_not_called()

    def test_scoped_recovery_and_unmodified_arguments(self):
        cases = [
            ("workspace", ["close", "demo"], True), ("workspace", ["attach", "demo"], True),
            ("workspace", ["list"], True), ("workspace", ["start", "demo"], False),
            ("workspace", ["import", "demo"], False), ("screen", ["--help"], True),
            ("doctor", ["--share"], True), ("doctor", ["--json"], True),
            ("run", ["printf", "%s", "$HOME", "a b", ""], False),
        ]
        with patch.object(platform, "native_base", return_value=self.base) as guard, \
                patch.object(runtime, "lock", return_value=nullcontext()), \
                patch.object(runtime, "command", return_value=["test"]) as cmd, \
                patch.object(runtime.os, "umask"), patch.object(runtime.os, "execv") as execute:
            for action, args, recovery in cases:
                with self.subTest(action=action, args=args), patch.object(sys, "argv", ["m4", action, *args]):
                    self.cli()
                    guard.assert_called_with(strict=not recovery, require_tools=True)
                    cmd.assert_called_with(self.base, action, args)
                    execute.assert_called_with("test", ["test"])
            with patch.object(sys, "argv", ["m4", "run", "--", "printf", "x"]):
                self.cli()
                cmd.assert_called_with(self.base, "run", ["printf", "x"])

    def test_package_preflight_checks_checksum_and_arch_before_simulation(self):
        deb = self.base / "kit.deb"
        deb.write_bytes(b"fixture")
        digest = hashlib.sha256(deb.read_bytes()).hexdigest()
        result = "Inst t3os-m4 (1 local-deb [arm64])\n0 upgraded, 1 newly installed, 0 to remove and 0 not upgraded.\n"
        with patch.object(platform.ubuntu_tools, "output") as header, \
                patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, result)) as run:
            with self.assertRaisesRegex(ValueError, "checksum"):
                platform.check_install(deb, "0" * 64)
            header.assert_not_called()
            header.return_value = "Package: t3os-m4\nArchitecture: amd64"
            with self.assertRaisesRegex(ValueError, "ARM64"):
                platform.check_install(deb, digest)
            run.assert_not_called()
            header.return_value = "Package: t3os-m4\nArchitecture: arm64"
            with patch.object(platform, "native_base") as guard, redirect_stdout(io.StringIO()), \
                    patch.object(sys, "argv", ["m4", "check-package", str(deb), "--sha256", digest]):
                self.cli()
                guard.assert_called_once_with(strict=True, require_tools=False)
            command = run.call_args.args[0]
            self.assertEqual(command[0:2], ["/usr/bin/apt-get", "-s"])
            self.assertIn("Dir::Bin::dpkg=/usr/bin/false", command)
            self.assertIn("--no-remove", command)
            self.assertNotIn("sudo", command)


if __name__ == "__main__":
    unittest.main()
