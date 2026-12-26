from contextlib import redirect_stderr
import fcntl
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
from unittest.mock import Mock, patch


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
        self.auth = Path(self.enterContext(tempfile.TemporaryDirectory())) / "cookie"
        self.auth.touch()
        self.enterContext(patch.object(screen, "ROOT", Path(__file__).resolve().parents[1] / "stick/root/usr/local"))
        self.enterContext(patch.object(screen, "screens", return_value=[(self.key, self.auth)]))
        self.errors = self.enterContext(redirect_stderr(io.StringIO()))
        self.run = self.enterContext(patch.object(subprocess, "run"))
        self.run.return_value = subprocess.CompletedProcess([], 0, b"", b"")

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
        click, wait = self.run.call_args_list
        self.assertEqual(click.args[0], ("/usr/bin/xdotool", "mousemove", "1439", "899", "click", "1"))
        self.assertEqual(Path(wait.args[0][-2]).name, "wait_button.py")
        self.assertEqual(wait.args[0][-1], "1")
        self.assertEqual(wait.kwargs["env"]["XAUTHORITY"], str(self.auth))

    def test_capture_discards_pixels_when_the_screen_is_replaced(self):
        self.run.return_value.stdout = b"image"
        with patch.object(screen, "screens", side_effect=[[(self.key, self.auth)], []]), \
                patch.object(sys, "stdout") as out, self.assertRaises(SystemExit):
            out.isatty.return_value = False
            self.command("capture", self.key)
        out.buffer.write.assert_not_called()
        self.assertIn("closed or replaced", self.errors.getvalue())

    def test_function_keys_keep_explicit_modifiers_only(self):
        self.run.return_value.stdout = b"keycode 67 = F1 F1 F1 F1\nkeycode 86 = KP_Add KP_Add\n"
        for chord, expected in (("F1", "67"), ("ctrl+F1", "ctrl+67"), ("KP_Add", "86"), ("F12", "F12")):
            self.assertEqual(self.command("key", self.key, chord), 0)
            self.assertEqual(self.run.call_args.args[0][-1], expected)

    def test_printable_text_borrows_keys_only_on_the_selected_screen(self):
        self.run.return_value.stdout = b"keycode 8 =\nkeycode 38 = a A\n"
        with patch("time.sleep"), patch.dict(os.environ, {"DISPLAY": ":99", "T3OS_DISPLAY": ":99"}):
            self.assertEqual(self.command("text", self.key, text="café"), 0)
        self.assertEqual([call.args[0] for call in self.run.call_args_list], [
            ("/usr/bin/xmodmap", "-pke"), ("/usr/bin/xmodmap", "-e", "keycode 8 = U00E9"),
            ("/usr/bin/xdotool", "type", "--delay", "12", "--", "café"),
            ("/usr/bin/xmodmap", "-e", "keycode 8 = ")])
        for call in self.run.call_args_list:
            self.assertEqual(call.kwargs["env"]["DISPLAY"], ":101")
            self.assertEqual(call.kwargs["env"]["XAUTHORITY"], str(self.auth))
            self.assertLessEqual(call.kwargs["timeout"], 15)

    def test_input_fails_cleanly_when_the_screen_is_busy_or_the_key_is_unknown(self):
        with self.auth.open("rb") as cookie, self.assertRaises(SystemExit):
            fcntl.flock(cookie, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.command("click", self.key, "0", "0")
        self.assertIn("input is busy", self.errors.getvalue())
        self.run.assert_not_called()
        self.run.return_value.stderr = b"(symbol) No such key name 'cmd'. Ignoring it.\n" * 2
        with self.assertRaises(SystemExit):
            self.command("key", self.key, "cmd+a")
        self.assertEqual(self.errors.getvalue().count("No such key name 'cmd'"), 1)
        self.assertIn("Other keys may have been pressed", self.errors.getvalue())
        self.run.return_value.stderr = b""
        self.assertEqual(self.command("key", self.key, "Escape"), 0)

    def test_text_timeout_still_restores_the_keyboard(self):
        now = 0

        def slow_map(args, **kwargs):
            nonlocal now
            if args[-1] == "keycode 8 = U00E9":
                now += 16
            return subprocess.CompletedProcess(args, 0, b"keycode 8 =\n", b"")

        self.run.side_effect = slow_map
        with patch("time.monotonic", lambda: now), patch("time.sleep"), self.assertRaises(SystemExit):
            self.command("text", self.key, text="é")
        self.assertIn("input timed out", self.errors.getvalue())
        self.assertEqual(self.run.call_args.args[0], ("/usr/bin/xmodmap", "-e", "keycode 8 = "))
        self.assertEqual(self.run.call_count, 3)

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
        with patch.object(os, "getuid", return_value=os.getuid() + 1):
            self.assertFalse(list(screen.screens(parent, parent)))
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

    def test_disconnect_handlers_are_active_before_runtime_setup(self):
        os.environ["XDG_RUNTIME_DIR"] = str(self.base)
        handlers = {}

        def interrupt(parent):
            self.assertEqual(set(handlers), {signal.SIGHUP, signal.SIGINT, signal.SIGTERM})
            handlers[signal.SIGHUP](signal.SIGHUP, None)

        with patch.object(os, "geteuid", return_value=1001), patch.object(os, "umask"), \
                patch.object(os, "uname", return_value=Mock(machine="aarch64")), \
                patch.object(signal, "signal", side_effect=handlers.__setitem__), \
                patch.object(controller, "runtime_directory", side_effect=interrupt), self.assertRaises(SystemExit) as exc:
            controller.main()
        self.assertEqual(exc.exception.code, 128 + signal.SIGHUP)

    def test_late_disconnect_cannot_interrupt_screen_cleanup(self):
        screens = Mock(auth_paths={1: "test"})
        screens.create.return_value = 1
        screens.destroy.side_effect = lambda n: controller.terminate(signal.SIGHUP, None)
        with patch.object(controller, "run_command", return_value=0), redirect_stderr(io.StringIO()):
            result = controller.desktop({"SPACES": screens, "display": lambda n: ":101"}, ["true"])
        screens.destroy.assert_called_once_with(1)
        self.assertEqual(result, 0)

    def test_long_command_rechecks_pending_signals_and_keeps_its_exit_code(self):
        os.environ["T3OS_SPACES"] = str(self.base)
        process = subprocess.Popen.return_value
        process.wait.side_effect = [subprocess.TimeoutExpired("fixture", 1), 17]
        process.returncode = 17
        self.assertEqual(controller.run_command(["fixture"]), 17)
        self.assertEqual(process.wait.call_count, 2)
        for call in process.wait.call_args_list:
            self.assertLessEqual(call.kwargs["timeout"], 1)

    def test_interruption_after_a_wait_expiry_signals_only_the_command_group(self):
        os.environ["T3OS_SPACES"] = str(self.base)
        process = subprocess.Popen.return_value
        process.returncode = None
        process.wait.side_effect = [subprocess.TimeoutExpired("fixture", 1), SystemExit(143), -15]
        with patch.object(sys.stdin, "isatty", return_value=False), patch.object(os, "killpg") as kill, \
                self.assertRaises(SystemExit) as exit:
            controller.run_command(["fixture"])
        self.assertEqual(exit.exception.code, 143)
        kill.assert_called_once_with(process.pid, signal.SIGTERM)


if __name__ == "__main__":
    unittest.main()
