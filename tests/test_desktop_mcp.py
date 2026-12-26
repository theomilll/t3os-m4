"""Tests for the desktop MCP server's stdio protocol. They need no screen.
Run: python3 -m unittest discover tests"""

import fcntl
import importlib.util
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from pathlib import Path
from unittest import mock

SERVER = Path(__file__).resolve().parent.parent / "stick/root/usr/local/lib/t3os/desktop_mcp.py"


def load_server(**env):
    spec = importlib.util.spec_from_file_location("desktop_mcp", SERVER)
    server = importlib.util.module_from_spec(spec)
    with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(sys, "dont_write_bytecode", True):
        spec.loader.exec_module(server)
    return server


def talk(*messages: dict) -> dict:
    """Sends messages to a fresh server and returns its replies by id."""
    lines = "".join(json.dumps({"jsonrpc": "2.0", **m}) + "\n" for m in messages)
    out = subprocess.run([sys.executable, str(SERVER)], input=lines, capture_output=True, text=True,
                         timeout=10).stdout
    return {r["id"]: r for r in map(json.loads, out.splitlines())}


@unittest.skipIf(sys.version_info < (3, 10), "the server runs only on the box, which has Python 3.14")
class DesktopMcpTests(unittest.TestCase):
    def test_tools_have_schemas_from_their_signatures(self):
        replies = talk({"id": 0, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                       {"method": "notifications/initialized"},
                       {"id": 1, "method": "tools/list"})
        self.assertIn("instructions", replies[0]["result"])
        tools = {t["name"]: t for t in replies[1]["result"]["tools"]}
        click = tools["click"]["inputSchema"]
        self.assertEqual(click["required"], ["x", "y"])
        self.assertEqual(click["properties"]["count"], {"type": "integer"})
        self.assertEqual(tools["wait"]["inputSchema"]["properties"]["seconds"], {"type": "number"})

    def test_tool_errors_are_results_and_unknown_methods_are_errors(self):
        replies = talk({"id": 1, "method": "tools/call", "params": {"name": "nope", "arguments": {}}},
                       {"id": 2, "method": "resources/list"})
        self.assertTrue(replies[1]["result"]["isError"])
        self.assertEqual(replies[2]["error"]["code"], -32601)

    def test_the_socket_file_of_a_killed_x_server_is_not_a_screen(self):
        server = load_server()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "X101")
            with socket.socket(socket.AF_UNIX) as x:
                x.bind(str(path))
                x.listen()
                self.assertTrue(server.answers(str(path)))
            self.assertTrue(path.exists())
            self.assertFalse(server.answers(str(path)))

    def test_screen_directory_must_be_owned_and_not_redirected(self):
        server = load_server()
        with tempfile.TemporaryDirectory() as tmp:
            server.SPACES = tmp
            with self.assertRaisesRegex(RuntimeError, "does not answer"):
                server.daemon({"op": "list"})
            with mock.patch("os.getuid", return_value=os.getuid() + 1), \
                    self.assertRaisesRegex(RuntimeError, "does not belong"):
                server.daemon({"op": "list"})
            link = Path(tmp, "link")
            link.symlink_to(tmp)
            server.SPACES = str(link)
            with self.assertRaisesRegex(RuntimeError, "does not belong"):
                server.daemon({"op": "list"})

    def test_screen_info_probes_shared_screens_and_uses_guest_authority(self):
        server = load_server(T3OS_DISPLAY=":99")
        with mock.patch.object(subprocess, "run") as run:
            run.return_value.returncode = 0
            self.assertEqual(server.screen_info(), "Shared screen DISPLAY=:99.")
            self.assertEqual(run.call_args.args[0], ["xdpyinfo", "-display", ":99"])
            run.return_value.returncode = 1
            with self.assertRaisesRegex(RuntimeError, "Cannot connect to shared screen :99"):
                server.screen_info()
            run.side_effect = subprocess.TimeoutExpired("xdpyinfo", 2)
            with self.assertRaisesRegex(RuntimeError, "Shared screen :99 did not answer"):
                server.screen_info()
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(subprocess, "run") as run:
            server = load_server(T3OS_DISPLAY=":99", T3OS_GUEST_ROOT=tmp, T3OS_SPACES=tmp)
            server.space.update(display=":101", n=1, authority="test-cookie")
            server.display = lambda: ":101"
            run.return_value.returncode = 0
            for target in ("guest", "M4"):
                if target == "M4":
                    Path(tmp, "M4").touch()
                run.reset_mock()
                info = server.screen_info()
                self.assertIn(f"Private {target} screen 1, DISPLAY=:101.", info)
                self.assertNotIn("vnc://", info)
                self.assertEqual(run.call_count, 1)
                self.assertEqual(run.call_args.args[0], ["xdpyinfo", "-display", ":101"])
                self.assertEqual(run.call_args.kwargs["env"]["XAUTHORITY"], "test-cookie")

    def test_windows_uses_absolute_client_coordinates_and_skips_closed_windows(self):
        server = load_server(T3OS_GUEST_ROOT="/app", T3OS_SPACES="/tmp/fixture")
        server.display = lambda: ":101"
        server.space.update(display=":101", authority="test-cookie")

        def run(args, **kwargs):
            self.assertEqual(kwargs["env"]["DISPLAY"], ":101")
            self.assertEqual(kwargs["env"]["XAUTHORITY"], "test-cookie")
            out, code = "", 0
            if "_NET_CLIENT_LIST" in args:
                out = "_NET_CLIENT_LIST(WINDOW): window id # 0x4, 0x5, 0x6, 0x7\n"
            elif "_NET_WM_WINDOW_TYPE" in args:
                out = "_NET_WM_WINDOW_TYPE_DOCK" if "0x7" in args else "_NET_WM_WINDOW_TYPE_NORMAL"
            elif args[1] == "getwindowname":
                out = "notes\n"
            elif args[1] == "getwindowgeometry":
                out = "X=4\nY=24\nWIDTH=604\nHEIGHT=289\n"
            elif args[0] == "xwininfo":
                code = int("0x5" in args)
                out = ('xwininfo: Window id: 0x4 "notes"\n\n  Absolute upper-left X:  2\n'
                       "  Absolute upper-left Y:  -4\n  Relative upper-left X:  2\n  Relative upper-left Y:  28\n"
                       "  Width: 604\n  Height: 289\n  Border Width: 0\n")
                if "0x6" in args:
                    out = "  Width: 604\n"
            return subprocess.CompletedProcess(args, code, out, "")

        with mock.patch.object(subprocess, "run", run):
            self.assertEqual(server.windows(), "0x4 2 -4 604 289 notes")

    def test_unknown_key_is_a_tool_error_even_when_xdotool_exits_zero(self):
        server = load_server(T3OS_DISPLAY=":101")
        server.notices.append("Your old screen is gone.")
        warning = b"(symbol) No such key name 'cmd'. Ignoring it.\n"
        with mock.patch.object(subprocess, "run") as run, mock.patch.object(server, "send") as send:
            run.return_value = subprocess.CompletedProcess([], 0, b"", warning * 2)
            server.call(1, {"name": "key", "arguments": {"keys": "cmd+a"}})
            result = send.call_args.args[0]["result"]
            self.assertTrue(result["isError"])
            error = result["content"][0]["text"]
            self.assertEqual(error.count("No such key name 'cmd'"), 1)
            self.assertIn("Other keys may have been pressed", error)
            self.assertIn("Your old screen is gone.", error)
            run.return_value = subprocess.CompletedProcess([], 0, b"", b"")
            self.assertEqual(server.key("ctrl+a BackSpace"), "ok")
            self.assertEqual(list(run.call_args.args[0][1:]), ["key", "--", "ctrl+a", "BackSpace"])

    def test_guest_screenshot_rejects_reused_display_with_a_different_connection(self):
        server = load_server(T3OS_GUEST_ROOT="/app", T3OS_SPACES="/runtime")
        original = {"conn": object(), "display": ":101"}
        new = {"conn": object(), "display": ":101"}
        with mock.patch.object(server, "run", return_value=b"pixels"), \
                mock.patch.object(server, "app_windows", return_value=["demo"]), \
                mock.patch.object(server, "current", side_effect=[original, new, new, new]):
            with self.assertRaisesRegex(RuntimeError, "replaced"):
                server.screenshot()
            self.assertEqual(server.screenshot().data, b"pixels")

    def test_guest_drag_at_both_edges_finishes_inside_the_target(self):
        server = load_server(T3OS_GUEST_ROOT="/app", T3OS_SPACES="/runtime")
        with mock.patch.object(server, "mouse") as mouse:
            for x in (0, 1, 2, 1439):
                server.drag(4, 10, x, 100)
                args = mouse.call_args.args
                moves = [(int(args[i+1]), int(args[i+2])) for i, op in enumerate(args) if op == "mousemove"]
                self.assertEqual(moves[-1], (x, 100))
                self.assertTrue(all(0 <= col < 1440 and y == 100 for col, y in moves[-3:]))
                self.assertEqual(len(set(moves[-3:])), 3)

    def test_guest_multiline_text_sends_one_return_per_line_break(self):
        server = load_server(T3OS_GUEST_ROOT="/app", T3OS_SPACES="/runtime")
        with mock.patch.object(server, "send_input") as send:
            server.type_text("one\r\ntwo\n\nend")
            send.assert_called_once_with("type", "one\rtwo\r\rend")

    def test_private_text_uses_only_spare_keys_and_restores_them(self):
        server = load_server()
        server.display = lambda: ":101"
        keymap = b"keycode   8 =\nkeycode  38 = a A a A\nkeycode  97 =\n"
        calls = []

        def run(args, **kwargs):
            calls.append(tuple(args))
            self.assertEqual(kwargs["env"]["DISPLAY"], ":101")
            return subprocess.CompletedProcess(args, 0, keymap if args[1] == "-pke" else b"", b"")

        with mock.patch.object(subprocess, "run", run), mock.patch.object(server.time, "sleep"):
            server.type_text("plain")
            self.assertEqual(calls, [("xdotool", "type", "--delay", "12", "--", "plain")])
            calls.clear()
            server.type_text("éaжé🚀b")
            self.assertEqual(calls[0], ("xmodmap", "-pke"))
            self.assertEqual([c[-1] if c[0] == "xdotool" else c[2::2] for c in calls[1:]], [
                ("keycode 8 = U00E9", "keycode 97 = U0436"), "éaжé",
                ("keycode 8 = U1F680",), "🚀b", ("keycode 8 = ", "keycode 97 = ")])
            calls.clear()
            server.SHARED_DISPLAY = ":101"
            server.type_text("é")
            self.assertEqual(calls, [("xdotool", "type", "--delay", "12", "--", "é")])

    def test_failed_typing_frees_only_the_keys_it_borrowed(self):
        server = load_server()
        server.display = lambda: ":101"
        with mock.patch.object(subprocess, "run") as run, mock.patch.object(server.time, "sleep"):
            ok = subprocess.CompletedProcess([], 0, b"", b"")
            run.side_effect = [subprocess.CompletedProcess([], 0, b"keycode 8 =\nkeycode 97 =\n", b""),
                               ok, subprocess.TimeoutExpired("xdotool", 1), ok]
            with self.assertRaises(subprocess.TimeoutExpired):
                server.type_text("café")
            self.assertEqual(list(run.call_args.args[0]), ["xmodmap", "-e", "keycode 8 = "])
            run.side_effect = [subprocess.CompletedProcess([], 0, b"keycode 38 = a A\n", b"")]
            with self.assertRaisesRegex(RuntimeError, "no spare keys"):
                server.type_text("é")

    def test_guest_keeps_the_same_screen_locked_until_key_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            server = load_server(T3OS_GUEST_ROOT=tmp, T3OS_SPACES=tmp)
            cookie = Path(tmp, "cookie")
            cookie.touch()
            server.space.update(display=":101", authority=str(cookie))
            server.display = mock.Mock(return_value=":101")

            def run(args, env, **kwargs):
                self.assertEqual((env["DISPLAY"], env["XAUTHORITY"]), (":101", str(cookie)))
                self.assertEqual(env["LC_ALL"], "C.UTF-8")
                with cookie.open("rb") as other, self.assertRaises(BlockingIOError):
                    fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
                server.space.update(display=":102", authority="replacement")
                return subprocess.CompletedProcess(args, 0, b"keycode 8 =\n", b"")

            with mock.patch.object(subprocess, "run", side_effect=run) as commands, mock.patch("time.sleep"):
                server.type_text("ação")
            self.assertEqual(commands.call_args.args[0], ("xmodmap", "-e", "keycode 8 = "))
            server.display.assert_called_once_with()
            with cookie.open("rb") as other:
                fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_drag_finishes_before_another_input_and_moves_twice_while_pressed(self):
        server = load_server(T3OS_DISPLAY=":101")
        started = threading.Event()
        release = threading.Event()
        calls = []

        def run(args, **kwargs):
            calls.append(tuple(args))
            if "mousedown" in args:
                started.set()
                self.assertTrue(release.wait(3))
            return subprocess.CompletedProcess(args, 0, b"", b"")

        with mock.patch.object(subprocess, "run", run), ThreadPoolExecutor(2) as pool:
            drag = pool.submit(server.drag, 10, 15, 50, 35)
            self.assertTrue(started.wait(2))
            try:
                key = pool.submit(server.key, "Return")
                with self.assertRaises(FutureTimeout):
                    key.result(timeout=0.1)
            finally:
                release.set()
            self.assertEqual(drag.result(timeout=2), "ok")
            self.assertEqual(key.result(timeout=2), "ok")
        self.assertEqual(calls[0], ("xdotool", "mousemove", "10", "15", "mousedown", "1", "sleep", "0.02",
                                    "mousemove", "30", "25", "sleep", "0.02", "mousemove", "50", "35",
                                    "sleep", "0.02", "mouseup", "1"))
        self.assertEqual(calls[1], ("xdotool", "key", "--", "Return"))


if __name__ == "__main__":
    unittest.main()
