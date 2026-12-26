from contextlib import redirect_stderr
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import io
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


def load(name):
    path = Path(__file__).resolve().parents[1] / "guest/bin" / ("t3os-" + name)
    loader = SourceFileLoader(name, str(path))
    module = module_from_spec(spec_from_loader(name, loader))
    loader.exec_module(module)
    return module


screen = load("screen")
controller = load("guest")


class ScreenTests(unittest.TestCase):
    def setUp(self):
        self.key = "101-1ab"
        self.auth = Path("/tmp/example")
        self.enterContext(patch.object(screen, "screens", return_value=[(self.key, self.auth)]))
        self.enterContext(redirect_stderr(io.StringIO()))
        self.run = self.enterContext(patch.object(subprocess, "run"))
        self.run.return_value.returncode = 0

    def command(self, *args, text=""):
        with patch.object(sys, "argv", ["screen", *args]), patch.object(sys, "stdin", io.StringIO(text)):
            return screen.main()

    def test_only_explicit_live_ids_can_receive_input(self):
        for args in (["key", "101", "Escape"], ["click", "101-1ac", "1", "1"],
                     ["key", self.key, "a b"], ["click", self.key, "1440", "0"],
                     ["click", self.key, "0", "-1"], ["watch", self.key, "--seconds", "3601"]):
            with self.subTest(args=args), self.assertRaises(SystemExit):
                self.command(*args)
        for text in ("", "x" * 513, "line\nbreak", "\x1b"):
            with self.assertRaises(SystemExit):
                self.command("text", self.key, text=text)
        self.run.assert_not_called()
        self.assertEqual(self.command("click", self.key, "1439", "899"), 0)
        self.assertEqual(self.run.call_args.args[0][1:], ["mousemove", "1439", "899", "click", "1"])
        self.command("text", self.key, text="café")
        self.assertEqual(self.run.call_args.args[0][-2:], ["--", "café"])
        self.assertEqual(self.run.call_args.kwargs["env"]["XAUTHORITY"], str(self.auth))

    def test_stream_has_full_desktop_dimensions(self):
        with patch.object(sys.stdout, "isatty", return_value=False), patch.object(os, "execve", side_effect=SystemExit) as exe:
            with self.assertRaises(SystemExit):
                self.command("watch", self.key, "--seconds", "2")
        path, args, env = exe.call_args.args
        self.assertEqual(path, "/usr/bin/ffmpeg")
        index = args.index("-video_size")
        self.assertEqual(args[index:index + 4], ["-video_size", "1440x900", "-i", ":101"])
        self.assertEqual(env["XAUTHORITY"], str(self.auth))
        self.assertEqual(args[-1], "pipe:1")


class AuthorityTests(unittest.TestCase):
    def test_screen_id_changes_when_cookie_is_replaced_and_redirects_are_ignored(self):
        parent = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        display = parent / "t3os-test"
        display.mkdir()
        cookie = display / "cookie"
        cookie.touch()
        record = display / "auth-1"
        record.write_text(str(cookie))
        x = self.enterContext(socket.socket(socket.AF_UNIX))
        x.bind(str(parent / "X101"))

        (key, auth), = screen.screens(parent, parent)
        self.assertEqual(auth, cookie)
        self.assertTrue(key.startswith("101-"))
        record.rename(display / "old")
        record.symlink_to(display / "old")
        self.assertFalse(list(screen.screens(parent, parent)))
        record.unlink()
        record.write_text(str(cookie))
        (new_key, _), = screen.screens(parent, parent)
        self.assertNotEqual(key, new_key)
        cookie.rename(display / "original")
        cookie.symlink_to(display / "original")
        self.assertFalse(list(screen.screens(parent, parent)))


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (self.base / "state").mkdir()
        self.enterContext(patch.object(controller, "BASE", self.base))
        self.enterContext(patch.dict(os.environ, {}))
        self.enterContext(patch.object(controller, "closing", False))
        self.guard = self.enterContext(patch.object(subprocess, "Popen")).return_value.__enter__.return_value
        self.stop = self.enterContext(patch.object(subprocess, "run"))

    def test_failed_stop_leaves_guard_armed(self):
        self.stop.side_effect = subprocess.TimeoutExpired("systemctl", 25)
        with self.assertRaises(subprocess.TimeoutExpired), controller.runtime_directory(self.base):
            pass
        self.guard.stdin.write.assert_not_called()

    def test_stop_success_disarms_guard_and_ignores_a_closed_pipe(self):
        self.guard.stdin.write.side_effect = BrokenPipeError
        with controller.runtime_directory(self.base) as directory:
            self.assertTrue(Path(directory).is_dir())
        self.guard.stdin.write.assert_called_once_with(b"done\n")
        self.assertFalse(Path(directory).exists())
        for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            controller.terminate(sig, None)

    def test_only_the_first_signal_interrupts_the_command(self):
        with self.assertRaises(SystemExit) as exc:
            controller.terminate(signal.SIGTERM, None)
        self.assertEqual(exc.exception.code, 128 + signal.SIGTERM)
        controller.terminate(signal.SIGHUP, None)
        controller.terminate(signal.SIGTERM, None)


if __name__ == "__main__":
    unittest.main()
