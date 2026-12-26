import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dev"))
import install_guest as installer


class InstallTests(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        tmp = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.base = tmp / "app"
        self.current = self.base / "current"
        rc = tmp / "rc.xml"
        rc.write_text("<keyboard></keyboard><file>menu.xml</file>")
        stack.enter_context(patch.object(installer, "BASE", self.base))
        stack.enter_context(patch.object(installer, "OPENBOX", rc))
        self.link = stack.enter_context(patch.object(installer, "link_runtimes", side_effect=lambda path: path.mkdir()))
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))

    def test_switch_and_roll_back_keep_work_and_user_settings(self):
        installer.deploy("a" * 40)
        old = self.current.resolve()
        work = self.base / "work/example"
        config = self.base / "state/codex/config.toml"
        work.write_text("work")
        config.write_text('model = "custom"')
        installer.deploy("b" * 40)
        self.assertNotEqual(self.current.resolve(), old)
        installer.deploy("a" * 40)
        self.assertEqual(self.current.resolve(), old)
        self.assertEqual(config.read_text(), 'model = "custom"')
        self.assertEqual(work.read_text(), "work")
        self.assertEqual(len(list(old.parent.iterdir())), 2)

    def test_modified_release_is_preserved_and_repaired_once(self):
        installer.deploy("a" * 40)
        old = self.current.resolve()
        damaged = old / "bin/t3os"
        damaged.write_text("changed")
        installer.deploy("a" * 40)
        repaired = self.current.resolve()
        self.assertNotEqual(repaired, old)
        self.assertEqual(damaged.read_text(), "changed")
        self.assertEqual((repaired / "bin/t3os").read_bytes(), (installer.LOCAL / "bin/t3os").read_bytes())
        installer.deploy("a" * 40)
        self.assertEqual(self.current.resolve(), repaired)

    def test_failed_runtime_verification_keeps_current(self):
        installer.deploy("a" * 40)
        old = self.current.resolve()
        self.link.side_effect = ValueError("wrong runtime")
        with self.assertRaisesRegex(ValueError, "wrong runtime"):
            installer.deploy("b" * 40)
        self.assertEqual(self.current.resolve(), old)
        self.assertEqual(list(old.parent.iterdir()), [old])

    def test_unmanaged_paths_are_not_overwritten(self):
        self.base.mkdir()
        self.current.write_text("owned")
        with self.assertRaises(ValueError):
            installer.deploy("a" * 40)
        self.assertEqual(self.current.read_text(), "owned")
        self.link.assert_not_called()

    def test_symlinked_workspace_is_rejected(self):
        self.base.mkdir()
        (self.base / "work").symlink_to(self.base.parent)
        with self.assertRaises(ValueError):
            installer.deploy("a" * 40)
        self.link.assert_not_called()

    def test_installed_tools_survive_updates_and_reject_redirected_directories(self):
        installer.deploy("a" * 40)
        for language in ("go", "cargo"):
            directory = self.base / "state" / language / "bin"
            (directory / "fixture").write_text("kept")
            installer.deploy("b" * 40)
            self.assertEqual((directory / "fixture").read_text(), "kept")
            saved = directory.with_name("saved")
            directory.rename(saved)
            directory.symlink_to(saved)
            with self.assertRaisesRegex(ValueError, "redirected state"):
                installer.deploy("c" * 40)
            self.assertEqual(self.current.resolve().name, "b" * 40)
            directory.unlink()
            saved.rename(directory)

    def test_claude_shell_hook_migration_is_idempotent(self):
        installer.deploy("a" * 40)
        state = self.base / "state/claude"
        config = state / "settings.json"
        original = json.loads(config.read_text())
        config.write_text(json.dumps({"env": original["env"], "other": "kept"}))
        installer.deploy("a" * 40)
        installer.deploy("a" * 40)
        settings = json.loads(config.read_text())
        self.assertEqual(settings["other"], "kept")
        group, = settings["hooks"]["SessionStart"]
        hook, = group["hooks"]
        env_file = state / "session-env/test/sessionstart-hook-1.sh"
        env_file.parent.mkdir(parents=True)
        subprocess.run(["sh", "-c", hook["command"]], env={"CLAUDE_ENV_FILE": str(env_file)}, check=True, timeout=5)
        self.assertEqual(env_file.read_text().strip(), ". " + settings["env"]["BASH_ENV"])

    def test_only_a_matching_old_codex_config_gets_browser_selection(self):
        installer.deploy("a" * 40)
        config = self.base / "state/codex/config.toml"
        expected = config.read_text()
        self.assertIn('"T3OS_BROWSER"', expected)
        old = expected.replace(', "T3OS_BROWSER"', '')
        config.write_text(old)
        installer.configure_agents()
        self.assertEqual(config.read_text(), expected)
        edited = 'model = "custom"\n' + old
        config.write_text(edited)
        installer.configure_agents()
        self.assertEqual(config.read_text(), edited)


if __name__ == "__main__":
    unittest.main()
