import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
UPDATER = ROOT / "stick/root/usr/local/bin/t3os-update-agents"
CALLS = ["codex update", "claude install latest", "codex --version", "claude --version"]
CLI = """#!/bin/sh
call="${0##*/} $*"
echo "$call"
if [ "$CODEX_NON_INTERACTIVE" != 1 ]; then
    echo "interactive update" >&2
    exit 2
fi
if [ "$call" = "$FAIL_CALL" ]; then
    echo "$call failed" >&2
    exit 42
fi
"""


class UpdateTests(unittest.TestCase):
    def update(self, fail="", missing=""):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            tools = home / ".local/bin"
            tools.mkdir(parents=True)
            for name in ("codex", "claude", "curl", "wget", "systemctl", "sudo"):
                if name != missing:
                    (tools / name).write_text(CLI)
                    (tools / name).chmod(0o755)

            def snapshot():
                return {p: (p.stat().st_mode, p.read_bytes() if p.is_file() else None)
                        for p in home.rglob("*")}

            before = snapshot()
            result = subprocess.run(
                ["/bin/bash", UPDATER], cwd=home, stdin=subprocess.DEVNULL,
                env={"HOME": tmp, "PATH": str(tools), "FAIL_CALL": fail, "LC_ALL": "C"},
                capture_output=True, text=True, timeout=5,
            )
            self.assertEqual(snapshot(), before)
            return result

    def test_noninteractive_updates_then_versions(self):
        result = self.update()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), CALLS)
        self.assertEqual(result.stderr, "")

    def test_each_failure_survives_remaining_checks(self):
        for call in CALLS:
            with self.subTest(call=call):
                result = self.update(fail=call)
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout.splitlines(), CALLS)
                self.assertEqual(result.stderr, f"{call} failed\n")

    def test_missing_cli_does_not_block_the_other(self):
        for name in ("codex", "claude"):
            with self.subTest(missing=name):
                result = self.update(missing=name)
                self.assertEqual(result.returncode, 1)
                self.assertIn(f"/.local/bin/{name}: No such file or directory", result.stderr)
                self.assertEqual(result.stdout.splitlines(), [c for c in CALLS if not c.startswith(name)])


class DoctorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        loader = importlib.machinery.SourceFileLoader("doctor", str(ROOT / "bin/t3os-doctor"))
        cls.doctor = importlib.util.module_from_spec(importlib.util.spec_from_loader("doctor", loader))
        with mock.patch.object(sys, "dont_write_bytecode", True):
            loader.exec_module(cls.doctor)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.box = object.__new__(self.doctor.Box)
        self.box.home = Path(tmp.name)
        self.box.path = tmp.name
        self.box.env = {"PATH": tmp.name}
        self.box.system = "Linux"
        self.box.linux = True
        self.box.user = mock.Mock(pw_name="tester")

    def tool_report(self, missing):
        doctor = self.doctor
        checks = [c for c in doctor.CHECKS if c[:2] in (("tools", "core"), ("tools", "agent"))]
        tools = ("bash git curl jq rg fdfind tmux ssh timeout bc file time rsync unzip zstd xz sqlite3 "
                 "python3 python uv make gcc pkg-config node pnpm bun gh hyperfine")
        for name in set(tools.split()) - missing:
            (self.box.home / name).touch(mode=0o755)
        out = io.StringIO()
        with mock.patch.multiple(doctor, CHECKS=checks, Box=lambda: self.box,
                                 check_host=lambda target, source: doctor.probe()), \
                mock.patch.object(doctor.socket, "gethostname", return_value="guest"), \
                mock.patch.object(doctor, "run", side_effect=AssertionError) as run, \
                mock.patch.object(sys, "argv", ["t3os-doctor", "--json"]), contextlib.redirect_stdout(out):
            code = doctor.main()
        run.assert_not_called()
        return code, json.loads(out.getvalue())[0]["checks"]

    def test_missing_core_tool_fails_even_with_agent_warning(self):
        code, checks = self.tool_report({"jq", "bun"})
        self.assertEqual(code, 1)
        self.assertEqual(checks["tools.core"], {"status": "FAIL", "detail": "missing jq"})
        self.assertEqual(checks["tools.agent"], {"status": "WARN", "detail": "missing bun"})

    def test_ubuntu_fdfind_satisfies_fd_and_agent_warning_is_nonfatal(self):
        code, checks = self.tool_report({"bun"})
        self.assertEqual(code, 0)
        self.assertEqual(checks["tools.core"]["status"], "ok")
        self.assertEqual(checks["tools.agent"], {"status": "WARN", "detail": "missing bun"})

    def test_browser_reports_wrong_binary_format(self):
        browser = self.box.home / "chromium"
        browser.touch(mode=0o755)
        with mock.patch.object(self.doctor, "browser_click", return_value="Exec format error") as click:
            status, message = self.doctor.screen_browser(self.box)
        self.assertEqual(click.call_args.args[0][0], str(browser))
        self.assertEqual(status, "FAIL")
        self.assertIn("Exec format error", message)
        self.assertEqual(list(self.box.home.iterdir()), [browser])

    def test_update_timer_reports_service_result_without_changing_it(self):
        timer = ["systemctl", "--user", "show", "t3os-update-agents.timer", "-p", "UnitFileState,ActiveState"]
        service = ["systemctl", "--user", "show", "t3os-update-agents.service", "-p", "Result", "--value"]
        active = (0, "UnitFileState=enabled\nActiveState=active\n", "")
        for installed, result, status, detail in (
            (False, "", "WARN", "hourly CLI updates are off"),
            (True, "", "WARN", "cannot read updater result"),
            (True, "exit-code", "WARN", "updater result exit-code"),
            (True, "success", "ok", "hourly timer enabled and active"),
        ):
            with self.subTest(installed=installed, result=result), \
                    mock.patch.object(self.doctor, "MANIFEST", Path(__file__)), \
                    mock.patch.object(self.doctor, "run", side_effect=[active, (0, result, "")]) as run, \
                    mock.patch.object(os, "access", return_value=installed) as access:
                actual, message = self.doctor.tools_agent_updates(self.box)
                self.assertEqual(actual, status)
                self.assertIn(detail, message)
                access.assert_called_once_with("/usr/local/bin/t3os-update-agents", os.X_OK)
                commands = [timer, service] if installed else [timer]
                self.assertEqual(run.call_args_list, [mock.call(cmd, env=self.box.env) for cmd in commands])


if __name__ == "__main__":
    unittest.main()
