from contextlib import ExitStack, redirect_stdout
import hashlib
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch

DEV = Path(__file__).resolve().parents[1] / "dev"
sys.path.insert(0, str(DEV))
import guest_host as host

COMMIT = "a" * 40


def load_driver(root):
    loader = SourceFileLoader("guest_driver", str(DEV / "guest"))
    driver = module_from_spec(spec_from_loader(loader.name, loader))
    with patch.object(os, "chdir"), patch.object(subprocess, "check_output", return_value=str(root / ".git")), \
            patch.dict(os.environ, USER="tester"):
        loader.exec_module(driver)
    driver.root = root
    return driver


class HostTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        old = os.umask(0o077)
        os.umask(old)
        self.addCleanup(os.umask, old)
        self.root = Path(self.stack.enter_context(tempfile.TemporaryDirectory(dir="/tmp"))).resolve()
        self.state = self.root / ".local"
        self.vm = self.state / "lima/t3os"
        self.manifest = DEV / "ubuntu-arm64.yaml"
        self.stack.enter_context(patch.multiple(host.platform, system=lambda: "Darwin", machine=lambda: "arm64"))
        self.stack.enter_context(patch.object(os, "geteuid", return_value=501))
        self.output = self.stack.enter_context(patch.object(subprocess, "check_output", return_value=b"1\n"))
        self.call = self.stack.enter_context(patch.object(subprocess, "run", return_value=Mock(returncode=0, stdout=b"")))

    def preflight(self, free=host.NEW_GUEST_BYTES):
        return host.preflight(self.root, self.state, self.manifest, free)

    def existing_guest(self):
        driver = load_driver(self.root)
        self.vm.mkdir(mode=0o700, parents=True)
        (self.vm / "lima.yaml").write_bytes(self.manifest.read_bytes())
        (self.vm / "disk").write_bytes(b"fixture")
        pins = {}
        for relative in host.BINARIES:
            path = self.state / "tools" / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"fixture")
            path.chmod(0o700)
            pins[relative] = host.digest(path)
        self.stack.enter_context(patch.object(host, "BINARIES", pins))
        self.stack.enter_context(patch.object(driver, "host_free", return_value=host.NEW_GUEST_BYTES))
        self.output.side_effect = lambda args, **kwargs: b"1" if args[0] == "/usr/sbin/sysctl" else COMMIT
        self.terminal = self.stack.enter_context(redirect_stdout(io.StringIO()))
        self.running = True
        self.installed = b"Installed: " + COMMIT.encode() + b"\n"

        def lima(action, *args, **kwargs):
            if action == "list":
                return Mock(stdout="Running" if self.running else "Stopped")
            if action == "shell":
                return Mock(stdout=self.installed if "Installed:" in args[-1] else b"")
            self.assertEqual(action, "stop")
            self.running = False

        self.stack.enter_context(patch.object(driver, "lima", side_effect=lima))
        return driver

    def test_stop_survives_a_pin_change_but_start_fails_closed(self):
        driver = self.existing_guest()
        self.stack.enter_context(patch.object(host, "MANIFEST_HASH", "b" * 64))
        self.assertEqual(driver.health(), "unverified")
        self.assertIn("Guest: Running", self.terminal.getvalue())
        with patch.object(sys, "argv", ["guest", "stop"]):
            driver.main()
        self.assertFalse(self.running)
        with patch.object(sys, "argv", ["guest", "start"]), self.assertRaises(host.SetupError):
            driver.main()
        self.assertFalse(self.running)

    def test_changed_control_binary_never_runs_even_for_recovery(self):
        driver = self.existing_guest()
        driver.tool.write_bytes(b"changed")
        with patch.object(sys, "argv", ["guest", "stop", "--recover"]), self.assertRaises(host.SetupError):
            driver.main()
        driver.lima.assert_not_called()

    def test_worktree_can_claim_shared_lock_without_vm_control(self):
        driver = self.existing_guest()
        driver.root = self.root / "worktree"
        with patch.object(sys, "argv", ["guest", "lock", "true"]), \
                patch.object(os, "execvp", side_effect=SystemExit(0)) as execute, self.assertRaises(SystemExit) as exit:
            driver.main()
        self.assertEqual(exit.exception.code, 0)
        execute.assert_called_once_with("true", ["true"])
        self.assertTrue((self.state / "heavy.lock").is_file())
        driver.lima.assert_not_called()
        with patch.object(sys, "argv", ["guest", "shell"]), self.assertRaisesRegex(ValueError, "lead checkout"):
            driver.main()

    def test_host_lock_validates_arguments_and_ignores_vm_but_checks_local_state(self):
        driver = self.existing_guest()
        with patch.object(sys, "argv", ["guest", "lock"]), patch.object(sys, "stderr", io.StringIO()), \
                self.assertRaises(SystemExit) as error:
            driver.main()
        self.assertEqual(error.exception.code, 2)
        self.assertFalse(driver.lock.exists())
        self.state.chmod(0o770)
        with patch.object(sys, "argv", ["guest", "lock", "true"]), self.assertRaisesRegex(ValueError, "shared write"):
            driver.main()
        driver.lima.assert_not_called()

    def test_stopped_guest_still_checks_isolation_and_private_results(self):
        driver = self.existing_guest()
        self.running = False
        receipt = driver.receipts["create"]
        receipt.write_text("private-value")
        with self.assertRaises(SystemExit):
            driver.health()
        self.assertNotIn("private-value", self.terminal.getvalue())
        self.assertIn("Guest: unverified", self.terminal.getvalue())
        receipt.unlink()
        override = self.vm.parent / "_config/override.yaml"
        override.parent.mkdir()
        override.touch()
        with self.assertRaises(SystemExit):
            driver.health()
        self.assertEqual({call.args[0] for call in driver.lima.call_args_list}, {"list"})

    def test_interrupted_create_blocks_start_and_preserves_saved_results(self):
        driver = self.existing_guest()
        host.save_result(driver.receipts["create"], COMMIT, "incomplete")
        host.save_result(driver.verified, COMMIT, "failed")
        with patch.object(sys, "argv", ["guest", "start"]), self.assertRaisesRegex(ValueError, "Incomplete"):
            driver.main()
        driver.report()
        data = json.loads(self.terminal.getvalue())
        self.assertEqual(data["reason"], "incomplete-creation")
        self.assertEqual(data["tests"]["verify"], "failed")
        self.assertEqual(data["tests"]["create"], "incomplete")
        driver.lima.assert_not_called()

    def test_bootstrap_cannot_turn_a_failed_check_into_success(self):
        driver = self.existing_guest()
        for commit, outcome in ((COMMIT, "failed"), (COMMIT, "incomplete"), ("b" * 40, "passed")):
            host.save_result(driver.verified, commit, outcome)
            with self.assertRaisesRegex(SystemExit, "verify"):
                driver.bootstrap()
        host.save_result(driver.verified, COMMIT, "passed")
        self.installed = b""
        with self.assertRaisesRegex(SystemExit, "No installed revision"):
            driver.bootstrap()
        self.assertIn("Installed: missing", self.terminal.getvalue())
        self.assertNotIn("Resume with", self.terminal.getvalue())
        self.installed = b"Installed: " + COMMIT.encode() + b"\n"
        driver.bootstrap()
        self.assertIn("Resume with", self.terminal.getvalue())
        self.assertEqual({call.args[0] for call in driver.lima.call_args_list}, {"list", "shell"})

    def test_read_only_preflight_and_space_reserve(self):
        self.assertEqual(self.preflight(), "new")
        with self.assertRaisesRegex(ValueError, "48.7 GB"):
            self.preflight(host.NEW_GUEST_BYTES - 1)
        self.assertFalse(self.state.exists())

    def test_health_rejects_partial_state_and_extra_arguments(self):
        driver = load_driver(self.root)
        with patch.object(driver, "host_free", return_value=host.NEW_GUEST_BYTES), \
                patch.object(driver, "lima") as lima, redirect_stdout(io.StringIO()) as out:
            self.vm.mkdir(parents=True)
            with self.assertRaises(SystemExit):
                driver.health()
            self.assertIn("Guest: incomplete", out.getvalue())
            self.vm.rmdir()
            override = self.vm.parent / "_config/override.yaml"
            override.parent.mkdir()
            override.touch()
            with self.assertRaises(SystemExit):
                driver.health()
            self.assertIn("Guest: unverified", out.getvalue())
            self.assertNotIn("Guest: absent", out.getvalue())
            with patch.object(sys, "argv", ["guest", "health", "extra"]), patch.object(sys, "stderr", io.StringIO()), \
                    self.assertRaises(SystemExit) as error:
                driver.main()
            self.assertEqual(error.exception.code, 2)
            lima.assert_not_called()

    def test_probe_failure_never_records_a_pass(self):
        driver = self.existing_guest()
        with patch.object(driver, "project_step"), patch.object(driver, "probe", side_effect=subprocess.TimeoutExpired("probe", 1)):
            for action in ("setup", "verify", "m4-test", "stack-test"):
                with self.assertRaises(subprocess.TimeoutExpired):
                    driver.run_project(action)
                self.assertEqual(host.public_result(driver.receipts[action], COMMIT), "failed")

    def test_creation_uses_private_permissions_under_a_shared_umask(self):
        driver = load_driver(self.root)
        old = os.umask(0o002)
        self.addCleanup(os.umask, old)
        self.output.side_effect = lambda args, **kw: b"1" if args[0] == "/usr/sbin/sysctl" else COMMIT
        archive = self.archive()
        self.state.mkdir(mode=0o700)
        host.extract(archive, self.state / "tools")
        for directory in (self.state / "tools").rglob("*"):
            self.assertEqual(directory.stat().st_mode & 0o077, 0)

        def lima(action, *args, **kwargs):
            if action == "create":
                self.vm.mkdir(parents=True)
                (self.vm / "disk").write_bytes(b"fixture")
                (self.vm / "lima.yaml").write_bytes(self.manifest.read_bytes())
            if action == "list":
                return Mock(stdout="Stopped")

        with patch.object(sys, "argv", ["guest", "create"]), patch.object(driver, "lima", side_effect=lima), \
                patch.object(driver, "host_free", return_value=host.NEW_GUEST_BYTES), redirect_stdout(io.StringIO()):
            driver.main()
        self.assertEqual(self.preflight(), "existing")
        for path in (self.vm.parent, self.vm, self.vm / "disk", self.vm / "lima.yaml"):
            self.assertEqual(path.stat().st_mode & 0o077, 0)

    def test_refuse_wrong_machine_or_untrusted_manifest_before_writes(self):
        for change in (patch.object(host.platform, "machine", return_value="x86_64"),
                       patch.object(host.platform, "system", return_value="Linux"),
                       patch.object(os, "geteuid", return_value=0),
                       patch.object(self.output, "return_value", b"0\n"),
                       patch.object(self.call, "return_value", Mock(returncode=1)),
                       patch.object(host, "MANIFEST_HASH", "b" * 64)):
            with change, self.assertRaises(ValueError):
                self.preflight()
        self.assertFalse(self.state.exists())

    def test_no_tracked_state_in_the_index_or_commit(self):
        clear = Mock(returncode=0, stdout=b"")
        tracked = Mock(returncode=0, stdout=b".local/file\0")
        for calls in ([clear, tracked], [clear, clear, tracked]):
            self.call.side_effect = calls
            with self.assertRaisesRegex(ValueError, "track"):
                self.preflight()
        self.assertFalse(self.state.exists())

    def test_socket_limit_uses_path_bytes(self):
        root = self.root / ("é" * 40)
        with self.assertRaisesRegex(ValueError, "shorter"):
            host.preflight(root, root / ".local", self.manifest, host.NEW_GUEST_BYTES)
        self.assertFalse(root.exists())

    def test_redirects_overrides_and_partial_guest_block_creation(self):
        outside = self.root / "outside"
        outside.mkdir()
        self.state.symlink_to(outside)
        with self.assertRaises(ValueError):
            self.preflight()
        self.state.unlink()
        self.state.mkdir(mode=0o700)
        self.vm.parent.mkdir(mode=0o700)
        override = self.vm.parent / "_config/override.yaml"
        override.parent.mkdir(mode=0o700)
        override.touch()
        with self.assertRaisesRegex(ValueError, "overrides"):
            self.preflight()
        override.unlink()
        self.vm.mkdir(mode=0o700)
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            self.preflight()
        (self.vm / "lima.yaml").write_bytes(self.manifest.read_bytes())
        (self.vm / "disk").symlink_to(outside / "bad")
        with self.assertRaisesRegex(ValueError, "redirected"):
            self.preflight()
        self.assertEqual(list(outside.iterdir()), [])

    def test_other_guest_is_never_reused(self):
        self.state.mkdir(mode=0o700)
        self.vm.parent.mkdir(mode=0o700)
        other = self.vm.parent / "other"
        other.mkdir(parents=True)
        (other / "lima.yaml").touch()
        with self.assertRaisesRegex(ValueError, "second VM"):
            self.preflight()

    def test_shared_state_refused_without_changing_it(self):
        self.state.mkdir()
        self.state.chmod(0o770)
        with self.assertRaisesRegex(ValueError, "shared write"):
            self.preflight()
        self.assertEqual(self.state.stat().st_mode & 0o777, 0o770)

    def archive(self, redirect=False):
        archive = self.root / "test.tgz"
        expected = {key: hashlib.sha256(key.encode()).hexdigest() for key in host.BINARIES}
        self.stack.enter_context(patch.object(host, "BINARIES", expected))
        with tarfile.open(archive, "w:gz") as target:
            for name in (*expected, "share/doc/lima/LICENSE", "bin/extra", "../untrusted"):
                entry = tarfile.TarInfo("./" + name)
                if redirect and name == "bin/limactl":
                    entry.type = tarfile.SYMTYPE
                    entry.linkname = "../extra"
                else:
                    entry.size = len(name)
                target.addfile(entry, io.BytesIO(name.encode()))
        self.stack.enter_context(patch.object(host, "LIMA_HASH", host.digest(archive)))
        self.stack.enter_context(patch.object(host, "LIMA_SIZE", archive.stat().st_size))
        return archive

    def test_install_only_checked_files_and_preserve_existing_tools(self):
        package = self.archive()
        self.state.mkdir(mode=0o700)

        def run(argv, **kwargs):
            if argv[0] == "/usr/bin/curl":
                Path(argv[-2]).write_bytes(package.read_bytes())
                self.assertIn("--max-filesize", argv)
                self.assertIn("=https", argv)
            else:
                self.assertEqual(argv[-2:], ["validate", self.manifest])
                self.assertNotEqual(kwargs["env"]["LIMA_HOME"], str(self.vm.parent))

        self.call.side_effect = run
        host.provision(self.state, self.manifest, {})
        host.provision(self.state, self.manifest, {})
        self.assertEqual(self.call.call_count, 2)
        files = {str(p.relative_to(self.state / "tools")) for p in self.state.rglob("*") if p.is_file()}
        self.assertEqual(files, set(host.BINARIES) | {"share/doc/lima/LICENSE"})
        tool = self.state / "tools/bin/limactl"
        tool.write_bytes(b"other")
        with self.assertRaisesRegex(ValueError, "Lima differs"):
            host.provision(self.state, self.manifest, {})
        self.assertEqual(tool.read_bytes(), b"other")

    def test_corrupt_archive_or_link_cannot_create_a_tool(self):
        archive = self.archive(redirect=True)
        with self.assertRaisesRegex(ValueError, "member"):
            host.extract(archive, self.root / "bad")
        archive.write_bytes(b"bad")
        with self.assertRaisesRegex(ValueError, "checksum"):
            host.extract(archive, self.root / "bad2")
        self.assertFalse((self.root / "bad2").exists())

    def test_results_never_print_unverified_strings_or_stale_passes(self):
        log = self.root / "result"
        self.assertEqual(host.public_result(log, COMMIT), "not-recorded")
        for status in ("passed", "failed", "incomplete"):
            host.save_result(log, COMMIT, status)
            self.assertEqual(host.public_result(log, COMMIT), status)
        self.assertEqual(host.public_result(log, "b" * 40), "different-commit")
        log.write_text("private-data\n" * 50)
        self.assertEqual(host.public_result(log, COMMIT), "unavailable")
        target = self.root / "other"
        log.unlink()
        log.symlink_to(target)
        self.assertEqual(host.public_result(log, COMMIT), "unavailable")
        with self.assertRaises(ValueError):
            host.save_result(log, COMMIT, "passed")
        self.assertFalse(target.exists())

    def test_export_with_checksum_is_repeatable_but_never_replaces_files(self):
        package = self.root / "demo.deb"
        digest = self.root / "demo.deb.sha256"
        digest.write_text("other")
        with self.assertRaises(ValueError):
            host.export_package(package, b"data")
        self.assertFalse(package.exists())
        digest.unlink()
        host.export_package(package, b"data")
        host.export_package(package, b"data")
        self.assertEqual(digest.read_text(), hashlib.sha256(b"data").hexdigest() + "  demo.deb\n")
        with self.assertRaises(ValueError):
            host.export_package(package, b"changed")
        self.assertEqual(package.read_bytes(), b"data")


class GuestDriverTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        driver = load_driver(root)
        self.driver = driver
        self.stdout = stack.enter_context(redirect_stdout(io.StringIO()))
        self.preflight = stack.enter_context(patch.object(host, "preflight"))
        self.provision = stack.enter_context(patch.object(host, "provision"))
        self.lima = stack.enter_context(patch.object(driver, "lima"))
        self.run = stack.enter_context(patch.object(driver, "run_project"))
        self.health = stack.enter_context(patch.object(driver, "health", return_value="Stopped"))
        self.status = stack.enter_context(patch.object(driver, "status", return_value="Stopped"))
        self.probe = stack.enter_context(patch.object(driver, "probe"))
        stack.enter_context(patch.object(driver, "host_free", return_value=host.NEW_GUEST_BYTES + 1))
        stack.enter_context(patch.object(driver, "source_archive", return_value=b"source"))
        stack.enter_context(patch.object(subprocess, "check_output", return_value=COMMIT))

    def test_existing_guest_never_starts_or_reinstalls(self):
        self.preflight.return_value = "existing"
        with self.assertRaisesRegex(SystemExit, "No verification"):
            self.driver.bootstrap()
        self.health.assert_called_once()
        self.lima.assert_not_called()
        self.provision.assert_not_called()
        self.run.assert_not_called()
        self.assertFalse(self.driver.state.exists())
        self.assertIn("left stopped", self.stdout.getvalue())

    def test_stopped_incomplete_setup_needs_setup_before_verification(self):
        self.preflight.return_value = "existing"
        self.driver.state.mkdir()
        host.save_result(self.driver.receipts["create"], COMMIT, "passed")
        for result in (None, "incomplete", "failed"):
            if result:
                host.save_result(self.driver.receipts["setup"], COMMIT, result)
            with self.assertRaisesRegex(SystemExit, "dev/guest setup"):
                self.driver.bootstrap()
        host.save_result(self.driver.receipts["setup"], COMMIT, "passed")
        host.save_result(self.driver.verified, COMMIT, "failed")
        with self.assertRaisesRegex(SystemExit, "dev/guest verify"):
            self.driver.bootstrap()
        host.save_result(self.driver.verified, COMMIT, "passed")
        self.driver.bootstrap()
        self.lima.assert_not_called()
        self.run.assert_not_called()

    def test_incomplete_setup_never_prompts_for_a_reinstall_on_resume(self):
        self.preflight.return_value = "existing"
        for status in ("unprepared", "Broken", "unknown"):
            self.health.return_value = status
            with self.assertRaises(SystemExit):
                self.driver.bootstrap()
        self.assertNotIn("dev/guest shell", self.stdout.getvalue())
        self.provision.assert_not_called()
        self.run.assert_not_called()
        self.lima.assert_not_called()

    def test_untrusted_instance_blocks_lima_before_status_or_resume(self):
        self.preflight.side_effect = ValueError("mismatch")
        with self.assertRaisesRegex(ValueError, "mismatch"):
            self.driver.validate_instance()
        self.lima.assert_not_called()

    def test_fresh_setup_serializes_creation_and_sticks_to_one_commit(self):
        self.preflight.side_effect = ["new", "new", "existing"]
        self.driver.bootstrap()
        self.assertEqual([call.args[0] for call in self.lima.call_args_list], ["validate", "create", "start"])
        self.assertEqual([call.args for call in self.run.call_args_list], [("setup", COMMIT), ("verify", COMMIT)])
        self.probe.assert_called_once()

    def test_race_or_validation_failure_cannot_start_another_vm(self):
        self.preflight.side_effect = ["new", "existing"]
        with self.assertRaises(SystemExit):
            self.driver.bootstrap()
        self.lima.assert_not_called()
        self.preflight.side_effect = ["new", "new", "new"]
        with self.assertRaises(SystemExit):
            self.driver.bootstrap()
        self.run.assert_not_called()
        self.assertEqual(self.lima.call_args.args[0], "create")

    def test_report_never_echoes_guest_text_or_machine_details(self):
        self.preflight.return_value = "existing"
        self.status.return_value = "Running"
        self.probe.return_value.stdout = b"private-data\nInstalled: " + COMMIT.encode() + b"\n"
        self.driver.report()
        value = self.stdout.getvalue()
        self.assertNotIn("private-data", value)
        self.assertNotIn(str(self.driver.state), value)
        data = json.loads(value)
        self.assertEqual(data["native_boot"], "not-tested")
        self.assertEqual(data["installed"], "matches")
        self.assertEqual(set(data["tests"].values()), {"not-recorded"})

    def test_report_on_stopped_guest_never_starts_it(self):
        self.preflight.return_value = "existing"
        self.driver.report()
        self.assertEqual(json.loads(self.stdout.getvalue())["guest"], "stopped")
        self.probe.assert_not_called()
        self.lima.assert_not_called()


if __name__ == "__main__":
    unittest.main()
