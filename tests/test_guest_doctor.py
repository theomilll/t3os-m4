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
        self.base = Path(self.use(tempfile.TemporaryDirectory())).resolve()
        self.root = self.base / "releases/fixture"
        self.bin = self.root / "bin"
        self.bin.mkdir(parents=True)
        self.current = self.base / "current"
        self.current.symlink_to(self.root)
        self.hook = self.root / "lib/t3os/agent-shell.sh"
        self.hook.parent.mkdir(parents=True)
        self.hook.touch()
        self.use(mock.patch.dict(os.environ, {"T3OS_GUEST_ROOT": str(self.root), "T3OS_SPACES": str(self.base),
                                              "BASH_ENV": str(self.hook), "PATH": str(self.bin),
                                              "HOME": str(self.base)}, clear=True))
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
        self.assertNotIn(str(self.base), output.getvalue())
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

    def test_m4_mode_reports_local_updates_and_sanitizes_names(self):
        self.prepare()
        (self.root / "M4").touch()
        self.assertIn("t3os-m4 prepare", self.command(t3os, "update")[1])
        self.assertEqual(json.loads(self.command(doctor, "--json")[1])[0]["name"], "m4")
        self.claude.write_text("private-value")
        checks = self.report(1, "--share")
        self.assertEqual(checks["screen.claude-desktop"]["status"], "FAIL")
        self.assertEqual(checks["screen.codex-desktop"]["status"], "ok")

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
        if sys.version_info < (3, 11):
            self.skipTest("guest Codex settings require tomllib")
        self.desktop = self.hook.with_name("desktop_mcp.py")
        self.desktop.touch()
        self.script = str(self.current / "lib/t3os/desktop_mcp.py")
        self.codex = self.base / "state/codex/config.toml"
        self.claude = self.base / "state/claude/.claude.json"
        (self.base / "state").mkdir(mode=0o700)
        for variable, config in (("CODEX_HOME", self.codex), ("CLAUDE_CONFIG_DIR", self.claude)):
            os.environ[variable] = str(config.parent)
            config.parent.mkdir(mode=0o700)
            config.touch(mode=0o600)
        self.shell = str(self.current / "lib/t3os/agent-shell.sh")
        self.codex.write_text('[features]\nshell_snapshot = false\n[shell_environment_policy.set]\n'
                              f'T3OS_AGENT = "codex"\nBASH_ENV = {json.dumps(self.shell)}\n'
                              '[mcp_servers.desktop]\ncommand = "/usr/bin/python3"\n'
                              f'args = ["-B", {json.dumps(self.script)}]\n'
                              'env_vars = ["T3OS_SPACES", "T3OS_GUEST_ROOT", "XDG_RUNTIME_DIR", "T3OS_BROWSER"]\n')
        self.server = {"type": "stdio", "command": "/usr/bin/python3", "args": ["-B", self.script]}
        self.claude.write_text(json.dumps({"mcpServers": {"desktop": self.server}}))
        self.settings = self.claude.with_name("settings.json")
        self.settings.touch(mode=0o600)
        template = Path(__file__).resolve().parents[1] / "stick/root/etc/claude-code/managed-settings.json"
        self.settings.write_text(template.read_text().replace("/usr/local/lib/t3os/agent-shell.sh", self.shell))
        for tier in [*doctor.TOOL_TIERS.values(), doctor.LINUX_BUILD, doctor.GUEST_SCREEN_COMMANDS,
                     ["codex", "claude", "launch", "t3os-browser"]]:
            for name in tier:
                (self.bin / (name[-1] if isinstance(name, tuple) else name)).touch(mode=0o755)
        (self.bin / "t3").symlink_to("launch")
        (self.bin / "t3-linux-arm64").mkdir()
        for name in ("codex", "claude", "t3-linux-arm64/t3", "node"):
            (self.bin / name).write_bytes(b"\x7fELF\x02\x01" + bytes(12) + b"\xb7\x00")
            (self.bin / name).chmod(0o700)
        self.use(mock.patch.object(doctor.pwd, "getpwuid", return_value=SimpleNamespace(pw_shell="/bin/bash", pw_name="tester")))
        self.use(mock.patch.object(doctor.socket, "gethostname", return_value="sample-machine"))
        self.use(mock.patch.object(doctor.platform, "system", return_value="Linux"))
        self.machine = self.use(mock.patch.object(doctor.platform, "machine", return_value="aarch64"))
        self.files = {"/etc/os-release": 'ID=ubuntu\nVERSION_ID="26.04"\n',
                      "/proc/sys/fs/inotify/max_user_watches": "524288\n"}
        self.use(mock.patch.object(doctor, "read", side_effect=self.files.get))
        self.nofile = self.use(mock.patch.object(doctor.resource, "getrlimit", return_value=(65536, 1048576)))
        self.use(mock.patch.object(doctor.resource, "setrlimit", side_effect=AssertionError))
        self.disk = self.use(mock.patch.object(doctor.shutil, "disk_usage", return_value=SimpleNamespace(free=4 * 2**30)))
        self.arch = "arm64"
        self.synced = "yes"

        def run(cmd, env):
            if cmd == ["dpkg", "--print-architecture"]:
                return 0, self.arch, ""
            if cmd == ["timedatectl", "show", "-p", "NTPSynchronized", "--value"]:
                return 0, self.synced, ""
            self.assertIn(Path(cmd[0]).name, ("python3", "codex", "claude", "t3", "node"))
            if Path(cmd[0]).name != "python3":
                self.assertEqual(cmd[1:], ["--version"])
            return 0, "private-value", "private-value"

        self.use(mock.patch.object(doctor, "run", side_effect=run))
        self.socket = self.base / "ctl.sock"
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
        self.assertIn("screen.codex-desktop", checks)
        self.assertIn("screen.claude-desktop", checks)
        self.assertTrue(all(c["status"] == "ok" for c in checks.values()))
        self.disk.assert_called_once_with(self.root)
        self.spaces.assert_called_once_with(str(self.socket))
        self.mcp.assert_called_once()
        self.assertEqual(self.mcp.call_args.args[0], ["/usr/bin/python3", str(self.desktop)])
        messages = self.mcp.call_args.kwargs["input"].splitlines()
        self.assertEqual([json.loads(m)["method"] for m in messages],
                         ["initialize", "notifications/initialized", "tools/list"])
        self.assertEqual(self.report(flag="--share"), checks)
        self.assertIn("Ubuntu 26.04", self.command(doctor)[1])

    def test_older_desktop_settings_and_unrelated_preferences_still_work(self):
        self.prepare()
        old = self.codex.read_text().replace('"-B", ', '').replace(', "T3OS_BROWSER"', '')
        self.codex.write_text('model = "private-value"\n' + old)
        self.claude.write_text(json.dumps({"other": "private-value", "mcpServers": {
            "desktop": {**self.server, "args": [self.script]}, "other": {"command": "private-value"}}}))
        self.report()
        self.report(flag="--share")

    def assert_desktop_failure(self, *providers):
        self.mcp.reset_mock()
        checks = self.report(1)
        self.assertEqual({key for key, result in checks.items() if result["status"] == "FAIL"},
                         {f"screen.{name}-desktop" for name in providers})
        self.mcp.assert_called_once()
        self.assertEqual(self.mcp.call_args.args[0], ["/usr/bin/python3", str(self.desktop)])

    def test_bad_codex_registration_does_not_hide_a_working_claude(self):
        self.prepare()
        valid = self.codex.read_text()
        for text in ("", "[private-value", valid + "enabled = false\n", valid + 'url = "private-value"\n',
                     valid.replace("/usr/bin/python3", "private-value"), valid.replace(self.script, "private-value"),
                     valid.replace('"-B"', '"-c"'), valid.replace('"T3OS_SPACES"', '"private-value"'),
                     valid.replace('["T3OS_SPACES"', '[1, "T3OS_SPACES"'), valid + 'disabled_tools = "screenshot"\n',
                     valid + "disabled_tools = {a = 2}\n", valid + 'enabled_tools = ["launch"]\n',
                     valid + 'env = {T3OS_GUEST_ROOT = "private-value"}\n', valid + 'disabled_tools = ["launch"]\n'):
            with self.subTest(text=text):
                self.codex.write_text(text)
                self.assert_desktop_failure("codex")

    def test_bad_claude_registration_does_not_hide_a_working_codex(self):
        self.prepare()
        self.claude.write_text(json.dumps({"disabledMcpServers": ["desktop"], "mcpServers": {"desktop": self.server}}))
        self.assert_desktop_failure("claude")
        for change in ({"type": "http"}, {"disabled": True}, {"enabled": False}, {"command": "private-value"},
                       {"args": self.script}, {"args": ["-B", "private-value"]},
                       {"env": {"T3OS_SPACES": "private-value"}}):
            with self.subTest(change=change):
                self.claude.write_text(json.dumps({"mcpServers": {"desktop": {**self.server, **change}}}))
                self.assert_desktop_failure("claude")
        for text in ("[private-value", "{}", '{"mcpServers":{"desktop":[]}}'):
            with self.subTest(text=text):
                self.claude.write_text(text)
                self.assert_desktop_failure("claude")

    def test_shell_settings_fail_independently_of_mcp_registration(self):
        self.prepare()
        codex = self.codex.read_text()
        for original, replacement in (("shell_snapshot = false", "shell_snapshot = true"),
                                      ("BASH_ENV", "other"), ('"codex"', '"claude"'), (self.shell, "private-value")):
            self.codex.write_text(codex.replace(original, replacement))
            self.assert_desktop_failure("codex")
        self.codex.write_text(codex)
        claude = self.settings.read_text()
        for text in (claude.replace("SessionStart", "other"), claude.replace("BASH_ENV", "other"),
                     claude.replace("CLAUDE_ENV_FILE", "other"), claude.replace(self.shell, "private-value"),
                     json.dumps({**json.loads(claude), "disableAllHooks": True})):
            self.settings.write_text(text)
            self.assert_desktop_failure("claude")
        self.settings.unlink()
        self.assert_desktop_failure("claude")

    def test_missing_or_redirected_settings_fail_even_when_the_server_works(self):
        self.prepare()
        original = self.codex.with_name("private-value")
        self.codex.rename(original)
        self.assert_desktop_failure("codex")
        self.codex.symlink_to(original)
        self.assert_desktop_failure("codex")
        self.codex.unlink()
        os.mkfifo(self.codex, mode=0o600)
        self.assert_desktop_failure("codex")
        self.claude.unlink()
        self.assert_desktop_failure("codex", "claude")
        self.assertEqual(self.command(doctor, "--share")[0], 1)
        self.assertEqual(self.command(doctor)[0], 1)

    def test_only_private_provider_homes_in_the_active_install_are_checked(self):
        self.prepare()
        copy = self.claude.parent / "config.toml"
        copy.touch(mode=0o600)
        copy.write_bytes(self.codex.read_bytes())
        with mock.patch.dict(os.environ, CODEX_HOME=str(self.claude.parent)):
            self.assert_desktop_failure("codex")
        del os.environ["CLAUDE_CONFIG_DIR"]
        self.assert_desktop_failure("claude")
        os.environ["CLAUDE_CONFIG_DIR"] = str(self.claude.parent)
        self.claude.chmod(0o640)
        self.assert_desktop_failure("claude")
        self.claude.chmod(0o600)
        moved = self.base / "private-value"
        self.claude.parent.rename(moved)
        self.claude.parent.symlink_to(moved)
        self.assert_desktop_failure("claude")
        self.codex.parent.chmod(0o750)
        self.assert_desktop_failure("codex", "claude")

    def test_a_stale_current_link_cannot_pass_for_the_running_release(self):
        self.prepare()
        self.current.unlink()
        self.assert_desktop_failure("codex", "claude")
        self.current.symlink_to(self.base / "releases/private-value")
        self.assert_desktop_failure("codex", "claude")

    def test_a_redirected_packaged_script_is_never_started(self):
        self.prepare()
        self.desktop.unlink()
        self.desktop.symlink_to(self.hook)
        self.assertEqual(self.report(1)["screen.desktop-mcp"]["status"], "FAIL")
        self.mcp.assert_not_called()

    def test_public_report_keeps_guest_labels_and_redacts_machine_names(self):
        self.prepare()
        host = {"name": "guest", "checks": {
            "tools": {"status": "FAIL", "detail": "guest: tester on sample-machine"}}}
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

    def test_clock_is_advisory_but_desktop_commands_are_required(self):
        self.prepare()
        for self.synced in ("no", "private-value"):
            self.assertEqual(self.report(flag="--share")["boot.time-sync"]["status"], "WARN")
        for name in ("xdotool", "import"):
            (self.bin / name).unlink()
        self.assertEqual(self.report(1)["screen.commands"], {"status": "FAIL", "detail": "missing xdotool, import"})

    def test_broken_node_is_reported_even_when_it_is_on_path(self):
        self.prepare()
        run = doctor.run.side_effect

        def broken(cmd, env):
            if Path(cmd[0]).name == "node":
                return 1, "private-value", "private-value"
            return run(cmd, env)

        doctor.run.side_effect = broken
        checks = self.report(1, "--share")
        self.assertEqual(checks["tools.node"], {"status": "FAIL", "detail": "node version check failed"})
        self.assertEqual(checks["tools.agent"]["status"], "ok")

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
