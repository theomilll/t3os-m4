import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock


def load(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(Path(__file__).resolve().parents[1] / path))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(module)
    return module


t3os = load("guest_t3os", "stick/root/usr/local/bin/t3os")
doctor = load("guest_doctor", "bin/t3os-doctor")


class GuestTests(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.use = stack.enter_context
        self.root = Path(self.use(tempfile.TemporaryDirectory()))
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.hook = self.root / "lib/t3os/agent-shell.sh"
        self.hook.parent.mkdir(parents=True)
        self.hook.touch()
        self.use(mock.patch.dict(os.environ, {"T3OS_GUEST_ROOT": str(self.root), "T3OS_SPACES": str(self.root),
                                              "BASH_ENV": str(self.hook), "PATH": str(self.bin),
                                              "HOME": str(self.root)}, clear=True))
        self.use(mock.patch.object(t3os, "curl", side_effect=AssertionError))

    def command(self, module, *args):
        output = io.StringIO()
        with mock.patch.object(sys, "argv", ["t3os", *args]), contextlib.redirect_stdout(output), \
                contextlib.redirect_stderr(output):
            try:
                code = module.main()
            except SystemExit as exit:
                code = exit.code
        self.assertNotIn("private-value", output.getvalue())
        return code, output.getvalue()

    def test_local_info_and_guide(self):
        (self.root / "COMMIT").write_text("a" * 40 + "\n")
        (self.root / "GUIDE.md").write_text("# Guest\n## Screens\nPrivate displays\n## Tools\nTools here\n")
        code, info = self.command(t3os, "info")
        self.assertEqual(code, 0)
        self.assertIn("a" * 40, info)
        self.assertIn(os.uname().machine, info)
        self.assertIn("Tools here", self.command(t3os, "guide")[1])
        self.assertEqual(self.command(t3os, "guide", "screens"), (0, "## Screens\nPrivate displays\n"))
        self.assertEqual(self.command(t3os, "guide", "private-value")[0], 1)
        (self.root / "COMMIT").write_text("a" * 40 + "\nprivate-value")
        self.assertEqual(self.command(t3os, "info")[0], 1)

    def test_no_feedback_or_pc_updates(self):
        self.assertIn("dev/guest sync", self.command(t3os, "update")[1])
        self.assertEqual(self.command(t3os, "update", "--notice"), (0, ""))
        self.assertEqual(self.command(t3os, "update", "start")[0], 1)
        self.assertEqual(self.command(t3os, "feedback", "send", "private-value", "--shown")[0], 1)

    def test_doctor_executes_the_installed_command(self):
        for path in (self.bin / "t3os-doctor", t3os.DOCTOR):
            with mock.patch.object(os, "execv", side_effect=SystemExit(0)) as execute:
                self.command(t3os, "doctor", "--json")
                execute.assert_called_once_with(str(path), [str(path), "--json"])
            os.environ.pop("T3OS_GUEST_ROOT", None)

    def test_no_remote_or_pc_probe(self):
        with mock.patch.multiple(doctor, probe=mock.Mock(side_effect=AssertionError),
                                 check_host=mock.Mock(side_effect=AssertionError)):
            for arg in ("private-value", "--probe", "--private-value", "--share=private-value"):
                self.assertEqual(self.command(doctor, arg)[0], 2)

    def prepare(self):
        for tier in [*doctor.TOOL_TIERS.values(), doctor.LINUX_BUILD, ["codex", "claude", "launch", "t3os-browser"]]:
            for name in tier:
                (self.bin / (name[-1] if isinstance(name, tuple) else name)).touch(mode=0o755)
        (self.bin / "t3").symlink_to("launch")
        (self.bin / "t3-linux-arm64").mkdir()
        for name in ("codex", "claude", "t3-linux-arm64/t3"):
            (self.bin / name).write_bytes(b"\x7fELF\x02\x01" + bytes(12) + b"\xb7\x00")
            (self.bin / name).chmod(0o700)
        self.use(mock.patch.object(doctor.pwd, "getpwuid", return_value=SimpleNamespace(pw_shell="/bin/bash", pw_name="tester")))
        self.use(mock.patch.object(doctor.platform, "system", return_value="Linux"))
        self.machine = self.use(mock.patch.object(doctor.platform, "machine", return_value="aarch64"))
        self.files = {"/etc/os-release": 'ID=ubuntu\nVERSION_ID="26.04"\n',
                      "/proc/sys/fs/inotify/max_user_watches": "524288\n"}
        self.use(mock.patch.object(doctor, "read", side_effect=self.files.get))
        self.nofile = self.use(mock.patch.object(doctor.resource, "getrlimit", return_value=(65536, 1048576)))
        self.use(mock.patch.object(doctor.resource, "setrlimit", side_effect=AssertionError))
        self.disk = self.use(mock.patch.object(doctor.shutil, "disk_usage", return_value=SimpleNamespace(free=4 * 2**30)))
        self.arch = "arm64"

        def run(cmd, env):
            if cmd == ["dpkg", "--print-architecture"]:
                return 0, self.arch, ""
            self.assertIn(Path(cmd[0]).name, ("python3", "codex", "claude", "t3"))
            if Path(cmd[0]).name != "python3":
                self.assertEqual(cmd[1:], ["--version"])
            return 0, "private-value", "private-value"

        self.use(mock.patch.object(doctor, "run", side_effect=run))
        self.socket = self.root / "ctl.sock"
        self.use(socket.socket(socket.AF_UNIX)).bind(str(self.socket))
        self.socket.chmod(0o600)
        self.spaces = self.use(mock.patch.object(doctor, "list_spaces", return_value={"1": "private-value"}))
        tools = [{"name": name} for name in ("screen_info", "screenshot", "launch", "open_url")]
        response = SimpleNamespace(stdout=json.dumps({"id": 1, "result": {"tools": tools}}), stderr="", returncode=0)
        self.mcp = self.use(mock.patch.object(doctor.subprocess, "run", return_value=response))

    def report(self, expected=0, flag="--json"):
        code, text = self.command(doctor, flag)
        self.assertEqual(code, expected, text)
        host, = json.loads(text)
        self.assertEqual(host["name"], "box1" if flag == "--share" else "guest")
        return host["checks"]

    def test_wrapped_guest_checks_and_masking(self):
        self.prepare()
        checks = self.report()
        self.assertTrue(all(c["status"] == "ok" for c in checks.values()))
        self.disk.assert_called_once_with(self.root)
        self.spaces.assert_called_once_with(str(self.socket))
        self.assertEqual(self.mcp.call_args.args[0], ["/usr/bin/python3", str(self.hook.with_name("desktop_mcp.py"))])
        messages = self.mcp.call_args.kwargs["input"].splitlines()
        self.assertEqual([json.loads(m)["method"] for m in messages],
                         ["initialize", "notifications/initialized", "tools/list"])
        self.assertEqual(self.report(flag="--share"), checks)
        self.assertIn("Ubuntu 26.04", self.command(doctor)[1])

    def test_public_report_keeps_guest_labels_and_redacts_machine_names(self):
        self.prepare()
        host = {"name": "guest", "checks": {
            "tools": {"status": "FAIL", "detail": "guest: tester on sample-machine"}}}
        with mock.patch.object(doctor.socket, "gethostname", return_value="sample-machine"):
            report = doctor.mask(host, 1)
        self.assertEqual(report["checks"]["tools"]["detail"], "guest: USER on box1")

    def test_platform_is_native_ubuntu_arm64(self):
        self.prepare()
        self.machine.return_value = "x86_64"
        self.assertIn("aarch64", self.report(1)["manifest.platform"]["detail"])
        self.mcp.assert_not_called()
        self.nofile.assert_not_called()
        self.machine.return_value = "aarch64"
        self.arch = "amd64"
        self.assertIn("arm64", self.report(1)["manifest.platform"]["detail"])
        self.arch = "arm64"
        self.files["/etc/os-release"] = 'ID=ubuntu\nVERSION_ID="24.04"'
        self.assertIn("26.04", self.report(1)["manifest.platform"]["detail"])

    def test_guest_reports_watches_and_soft_file_limit_without_changing_them(self):
        self.prepare()
        checks = self.report()
        self.nofile.assert_called_once_with(doctor.resource.RLIMIT_NOFILE)
        self.assertEqual(checks["limits.open-files"], {"status": "ok", "detail": "soft limit 65536"})
        self.assertEqual(checks["limits.watchers"], {"status": "ok", "detail": "524288 inotify watches"})
        self.nofile.return_value = (65535, 1048576)
        self.files["/proc/sys/fs/inotify/max_user_watches"] = "524287\n"
        checks = self.report(flag="--share")
        self.assertEqual(checks["limits.open-files"], {"status": "WARN", "detail": "soft limit 65535"})
        self.assertEqual(checks["limits.watchers"], {"status": "WARN", "detail": "524287 inotify watches"})
        self.nofile.return_value = (doctor.resource.RLIM_INFINITY, doctor.resource.RLIM_INFINITY)
        self.assertEqual(self.report()["limits.open-files"]["status"], "ok")

    def test_missing_tools_and_low_disk_are_actionable(self):
        self.prepare()
        (self.bin / "bun").unlink()
        self.assertEqual(self.report()["tools.agent"], {"status": "WARN", "detail": "missing bun"})
        for name in ("codex", "jq", "t3os-browser"):
            (self.bin / name).unlink()
        (self.bin / "claude").write_bytes(b"\x7fELF\x02\x01" + bytes(12) + b"\x3e\x00")
        self.disk.return_value.free -= 1
        checks = self.report(1)
        for key, word in (("tools.core", "jq"), ("tools.codex", "codex"), ("tools.claude", "ARM64"),
                          ("screen.browser", "t3os-browser"), ("limits.disk", "4 GiB")):
            self.assertEqual(checks[key]["status"], "FAIL")
            self.assertIn(word, checks[key]["detail"])

    def test_private_screen_failures_do_not_print_errors_or_paths(self):
        self.prepare()
        self.socket.chmod(0o640)
        self.mcp.return_value = SimpleNamespace(stdout="", stderr="private-value", returncode=1)
        del os.environ["BASH_ENV"]
        checks = self.report(1)
        self.spaces.assert_not_called()
        for name in ("spaces", "desktop-mcp", "agent-shell"):
            self.assertEqual(checks[f"screen.{name}"]["status"], "FAIL")


if __name__ == "__main__":
    unittest.main()
