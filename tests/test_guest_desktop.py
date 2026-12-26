import base64
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
import os
from pathlib import Path
import select
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
from threading import Thread
import time
import unittest

ROOT = os.environ.get("T3OS_GUEST_ROOT")
CAPTURES = os.environ.get("T3OS_SESSION_CAPTURES")
COLORS = {"alpha": "205db3", "bravo": "ad3051"}
PHRASES = {"alpha": "alpha / ação", "bravo": "bravo / café"}


class Page(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        name = self.path[1:]
        if name == "input":
            return self.serve("""<!doctype html><meta charset="utf-8"><title>Drag ready</title>
                <style>
                body {display:grid;grid-template-columns:240px 240px;gap:80px;margin:100px}
                div,textarea {height:112px;width:240px;padding:0;border:none;resize:none}
                </style>
                <div id="source" draggable="true" style="background:#6f328e"></div>
                <div id="target" style="background:#057856"></div>
                <textarea id="first" style="background:#edf524"></textarea>
                <textarea id="second" style="background:#12a0ad"></textarea>
                <script>
                source.ondragstart = e => e.dataTransfer.setData('text/plain','fixture');
                target.ondragover = e => e.preventDefault();
                target.ondrop = e => {
                    e.preventDefault();
                    if (e.dataTransfer.getData('text/plain') === 'fixture') document.title = 'Dropped';
                };
                document.onkeydown = e => {
                    if (e.key !== 'F5') return;
                    e.preventDefault();
                    if (!e.altKey && first.value === 'café' && second.value === 'line one\\nline two')
                        document.title = 'Input verified';
                };
                </script>""")
        if name not in COLORS:
            self.send_error(404)
            return
        page = f"""<!doctype html><meta charset="utf-8">
        <style>
        body {{display:grid;place-items:center;margin:0;height:100vh;background:#f4f4f3;color:#222;font:20px sans-serif}}
        main {{width:480px}}h1 {{font-size:58px;margin:14px 0 34px}}
        button,input {{display:block;width:100%;box-sizing:border-box;font:inherit;padding:18px;border:1px solid #ddd;border-radius:8px}}
        button {{background:#{COLORS[name]};color:white;border:0;margin-top:14px}}
        </style>
        <main>T3 OS &nbsp; / &nbsp; ARM64<h1>Agent {name.title()}</h1>
        <input id="entry" placeholder="Session name"><button id="button">Check session</button></main>
        <script>
        const owner = localStorage.getItem('owner') || '{name}';
        localStorage.setItem('owner', owner);
        document.title = 'Ready ' + owner;
        button.onclick = () => {{ entry.focus(); document.title = 'Editing ' + owner; }};
        entry.oninput = () => {{
          if (entry.value === '{PHRASES[name]}' && owner === '{name}' && localStorage.getItem('owner') === owner) {{
            document.title = 'Verified ' + owner;
            button.textContent = 'Session verified';
            entry.style.outlineOffset = '4px';
            entry.style.border = '4px solid #137752';
          }}
        }};
        </script>"""
        self.serve(page)

    def serve(self, page):
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(page.encode())


def wait(check, error, timeout=15):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if result := check():
            return result
        time.sleep(0.1)
    raise AssertionError(error)


class Client:
    def __init__(self, name, cwd=None):
        self.name = name
        self.seq = 0
        self.identity = {"CODEX_THREAD_ID": name} if name == "alpha" else {"CLAUDE_CODE_SESSION_ID": name}
        self.proc = subprocess.Popen([sys.executable, f"{ROOT}/lib/t3os/desktop_mcp.py"],
                                     env={**os.environ, **self.identity}, cwd=cwd,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    def close(self):
        self.proc.stdin.close()
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        self.proc.stdout.close()

    def request(self, method, **params):
        self.seq += 1
        message = {"jsonrpc": "2.0", "id": self.seq, "method": method, "params": params}
        print(json.dumps(message), file=self.proc.stdin, flush=True)
        if not select.select([self.proc.stdout], [], [], 20)[0]:
            raise TimeoutError(method)
        reply = json.loads(self.proc.stdout.readline())
        if reply["id"] != self.seq or "error" in reply:
            raise AssertionError(method)
        return reply["result"]

    def call(self, name, **args):
        meta = {"threadId": self.name} if "CODEX_THREAD_ID" in self.identity else {}
        result = self.request("tools/call", name=name, arguments=args, _meta=meta)
        if result.get("isError"):
            raise AssertionError(result["content"][0]["text"])
        return result["content"][0]

    def title(self, expected):
        wait(lambda: expected in self.call("windows")["text"], f"{self.name} did not show {expected}")

    def screenshot(self):
        from PIL import Image
        image = self.call("screenshot")
        return Image.open(io.BytesIO(base64.b64decode(image["data"]))).convert("RGB")


@unittest.skipUnless(ROOT and CAPTURES, "run dev/guest desktop-test")
class DesktopTests(unittest.TestCase):
    def test_drop_focus_after_accents_multiline_input_and_function_key(self):
        server = self.enterContext(HTTPServer(("127.0.0.1", 0), Page))
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        client = Client("alpha")
        self.addCleanup(client.close)
        client.call("open_url", url=f"http://127.0.0.1:{server.server_port}/input")
        client.title("Drag ready")

        def points():
            image = client.screenshot()
            locations = []
            for color in ("6f328e", "057856", "edf524", "12a0ad"):
                offset = image.tobytes().find(bytes.fromhex(color) * 80)
                if offset < 0:
                    return None
                y, x = divmod(offset // 3, image.width)
                locations.append((x + 75, y + 48))
            return locations

        source, target, first, second = wait(points, "input page did not render", timeout=5)
        client.call("drag", x1=source[0], y1=source[1], x2=target[0], y2=target[1])
        client.title("Dropped")
        client.call("click", x=first[0], y=first[1])
        client.call("type_text", text="café")
        client.call("click", x=second[0], y=second[1])
        client.call("type_text", text="line one\r\nline two")
        client.call("key", keys="F5")
        client.title("Input verified")

    def test_background_launch_after_removing_and_replacing_the_session_folder(self):
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        folder = tmp / "workspace"
        folder.mkdir()
        client = Client("alpha", cwd=folder)
        self.addCleanup(client.close)
        client.request("initialize")
        folder.rmdir()
        marker = tmp / "location"
        client.call("launch", command=f"pwd > {shlex.quote(str(marker))}; xterm -title still-open -e sleep 25 &")
        client.title("still-open")
        self.assertEqual(marker.read_text().strip(), "/")
        folder.mkdir()
        client.call("launch", command=f"pwd > {shlex.quote(str(marker))}")
        wait(lambda: marker.read_text().strip() == str(folder), "new launch did not see the replacement folder")
        client.title("still-open")

    def start(self, name, url):
        client = Client(name)
        self.addCleanup(client.close)
        self.assertIn("serverInfo", client.request("initialize"))
        info = client.call("screen_info")["text"]
        display = Path(os.environ["T3OS_SPACES"], "by-key", name).read_text().strip()
        self.assertIn("DISPLAY=" + display + ".", info)
        check = """xdpyinfo >/dev/null; echo "$DISPLAY"; env -u DISPLAY bash -ec 'test -z "${DISPLAY-}${XAUTHORITY-}"'"""
        shell = subprocess.check_output(["bash", "-ec", check],
                                        env={**os.environ, **client.identity}, text=True, timeout=5)
        self.assertEqual(shell.strip(), display)
        response = client.call("open_url", url=f"{url}/{name}")
        chrome = Path("/opt/google/chrome/.t3os-sha256").exists() and os.environ.get("T3OS_BROWSER") != "webkit"
        self.assertIn("Chrome" if chrome else "WebKit", response["text"])
        client.title(f"Ready {name}")
        return client, display

    def interact(self, client, other, screen_id=None):
        name = client.name
        image = client.screenshot()
        self.assertEqual(image.size, (1440, 900))
        pixels = image.tobytes()
        offset = pixels.find(bytes.fromhex(COLORS[name]) * 50)
        self.assertGreaterEqual(offset, 0, f"Missing button on {name}")
        self.assertFalse(bytes.fromhex(COLORS[other]) * 50 in pixels, "other window appeared")
        y, x = divmod(offset // 3, image.width)
        client.call("click", x=x + 20, y=y + 16)
        client.title(f"Editing {name}")

        def keymap():
            return subprocess.check_output(["bash", "-ec", "exec xmodmap -pke"],
                                           env={**os.environ, **client.identity}, timeout=3)

        original = keymap()
        if screen_id:
            subprocess.run([f"{ROOT}/bin/t3os-screen", "text", screen_id], input=PHRASES[name],
                           text=True, timeout=5, check=True)
        else:
            client.call("type_text", text=PHRASES[name])
        client.title(f"Verified {name}")
        self.assertEqual(keymap(), original)

        def painted():
            result = client.screenshot()
            if bytes.fromhex("137752") * 100 not in result.tobytes():
                return False
            result.save(Path(CAPTURES, f"{name}.png"))
            return True

        wait(painted, "browser did not paint the verified state")

    def test_decorated_terminal_matches_its_pixels_and_moves_by_the_title_bar(self):
        client = Client("alpha")
        self.addCleanup(client.close)
        client.call("screen_info")
        display = Path(os.environ["T3OS_SPACES"], "by-key/alpha").read_text().strip()
        client.call("launch", command="exec xterm -fa 'DejaVu Sans Mono' -geometry 42x10+180+200 "
                    "-title drag-test -bg '#24578a' -b 0 -bw 0 -e sleep 20")
        color = (36, 87, 138)

        def bounds():
            for row in client.call("windows")["text"].splitlines():
                if row.endswith(" drag-test"):
                    x, y, w, h = map(int, row.split()[1:5])
                    image = client.screenshot()
                    if (image.getpixel((x + w // 2, y)) == image.getpixel((x, y + h // 2)) == color
                            and image.getpixel((x + w - 1, y + h - 1)) == color
                            and image.getpixel((x + w // 2, y - 1)) != color):
                        return x, y, w, h

        x, y, width, height = wait(bounds, "terminal bounds did not match the screenshot", timeout=5)
        with self.assertRaisesRegex(AssertionError, "No such key name"):
            client.call("key", keys="T3OSInvalidKey")
        mid = x + width // 2
        client.call("drag", x1=mid, y1=y - 10, x2=mid + 100, y2=y + 50)
        wait(lambda: (moved := bounds()) and moved[0] > x and moved[1] > y and moved[2:] == (width, height),
             "terminal did not move with its title bar", timeout=5)
        client.close()
        self.closed("alpha", display)

    def test_killed_controller_releases_its_display_only(self):
        client = Client("bravo")
        self.addCleanup(client.close)
        client.call("screen_info")
        command = ["bash", "-ec", 'echo "$T3OS_SPACES $DISPLAY $T3OS_BROWSER_DIR"; '
                   'exec xterm -fa "DejaVu Sans Mono" -title test-controller -e sleep 45']
        proc = self.enterContext(subprocess.Popen(
            [f"{ROOT}/bin/t3os-guest", "--desktop", *command],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True))
        self.addCleanup(proc.terminate)
        self.assertTrue(select.select([proc.stdout], [], [], 12)[0], "second display did not start")
        directory, display, profile = proc.stdout.readline().strip().split()
        self.assertEqual(Path(profile).parent, Path(ROOT).parents[1] / "state")
        self.assertEqual(Path(profile).stat().st_mode & 0o777, 0o700)
        slot = Path("/tmp/.X11-unix", "X" + display[1:])
        self.assertTrue(slot.is_socket())
        auth = Path(directory, f"auth-{int(display[1:]) - 100}").read_text().strip()
        def window_ready():
            return subprocess.run(["xdotool", "search", "--name", "test-controller"], timeout=3,
                                  env={**os.environ, "DISPLAY": display, "XAUTHORITY": auth},
                                  capture_output=True).returncode == 0
        wait(window_ready, "second terminal did not open")
        proc.kill()
        proc.wait(timeout=5)
        wait(lambda: not slot.exists() and not Path(directory).exists(), "abandoned display")
        wait(lambda: not Path(profile).exists(), "abandoned browser profiles")
        units = subprocess.check_output(["systemctl", "--user", "list-units", "--no-legend",
                                         Path(directory).name + "*"], text=True, timeout=5)
        self.assertFalse(units.strip(), "controller units still running")
        self.assertEqual(client.call("screenshot")["mimeType"], "image/png")
        replacement = Client("alpha")
        self.addCleanup(replacement.close)
        self.assertIn("DISPLAY=" + display + ".", replacement.call("screen_info")["text"])
        replacement.close()
        self.closed("alpha", display)
        client.close()
        wait(lambda: not Path(os.environ["T3OS_SPACES"], "by-key/bravo").exists(), "second session still live")

    def test_crashed_display_can_be_reused(self):
        runtime = Path(os.environ["T3OS_SPACES"])
        client = Client("alpha")
        self.addCleanup(client.close)
        client.call("screen_info")
        display = (runtime / "by-key/alpha").read_text().strip()
        n = int(display[1:]) - 100
        unit = f"{runtime.name}space{n}"
        auth = Path((runtime / f"auth-{n}").read_text().strip())
        self.assertTrue(auth.is_file())
        limit = subprocess.check_output(["systemctl", "--user", "show", f"{unit}.slice",
                                         "-p", "MemoryMax", "--value"], text=True, timeout=5)
        self.assertEqual(int(limit), 1536 * 2**20)
        with tempfile.TemporaryDirectory() as tmp:
            marker = Path(tmp, "ready")
            cmd = ('test -d "$CODEX_HOME" && test -d "$CLAUDE_CONFIG_DIR" && test -d "$T3CODE_HOME" '
                   '&& test -d "$GOBIN" && test -d "$CARGO_HOME/bin" && test "$GOBIN" = "$GOPATH/bin" '
                   '&& test -r "$BASH_ENV" && test -r "$XAUTHORITY" && xdpyinfo >/dev/null '
                   '&& touch ' + shlex.quote(str(marker)))
            client.call("launch", command=cmd)
            wait(marker.exists, "desktop launch lost the provider environment")
        pid = int(subprocess.check_output(["systemctl", "--user", "show", f"{unit}x.service",
                                           "-p", "MainPID", "--value"], timeout=5))
        self.assertGreater(pid, 1)
        self.assertEqual(Path(f"/proc/{pid}/exe").resolve(), Path("/usr/bin/Xvfb").resolve())
        self.assertIn(f"/{unit}.slice/", Path(f"/proc/{pid}/cgroup").read_text())
        other = Client("bravo")
        self.addCleanup(other.close)
        other.call("screen_info")
        second = (runtime / "by-key/bravo").read_text().strip()
        self.assertNotEqual(second, display)
        os.kill(pid, signal.SIGKILL)
        wait(lambda: not Path(f"/proc/{pid}").exists(), "old X server still running")
        info = client.call("screen_info")["text"]
        self.assertIn("new empty screen", info)
        self.assertIn("DISPLAY=" + display + ".", info)
        self.assertFalse(auth.exists())
        self.assertNotEqual((runtime / f"auth-{n}").read_text().strip(), str(auth))
        self.assertEqual(other.call("screenshot")["mimeType"], "image/png")
        client.close()
        self.closed("alpha", display)
        other.close()
        self.closed("bravo", second)

    def test_nested_agent_keeps_its_child_when_the_outer_screen_closes(self):
        runtime = Path(os.environ["T3OS_SPACES"])
        client = Client("alpha")
        self.addCleanup(client.close)
        client.call("screen_info")
        display = (runtime / "by-key/alpha").read_text().strip()
        auth = (runtime / f"auth-{int(display[1:]) - 100}").read_text().strip()
        env = dict(os.environ, DISPLAY=display, XAUTHORITY=auth)
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        agents = []
        for name in ("codex", "claude"):
            program = shutil.copy2("/bin/bash", tmp / name)
            command = """bash -c 'echo ready; read -r -t 15 message && echo "$message"'; exit $?"""
            agent = self.enterContext(subprocess.Popen([program, "-c", command], env=env, stdin=subprocess.PIPE,
                                                       stdout=subprocess.PIPE, text=True))
            self.assertTrue(select.select([agent.stdout], [], [], 3)[0])
            self.assertEqual(agent.stdout.readline().strip(), "ready")
            agents.append(agent)
        client.close()
        self.closed("alpha", display)
        for agent in agents:
            self.assertEqual(agent.communicate("alive\n", timeout=3)[0], "alive\n")
            self.assertEqual(agent.returncode, 0)

    def test_real_desktop(self):
        self.assertEqual(os.uname().machine, "aarch64")
        out = Path(CAPTURES)
        out.mkdir(mode=0o700)
        server = self.enterContext(HTTPServer(("127.0.0.1", 0), Page))
        Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}"
        alpha, first = self.start("alpha", url)
        bravo, second = self.start("bravo", url)
        self.assertNotEqual(first, second)
        private = subprocess.run(["bash", "-ec", f"xdpyinfo -display {second}"],
                                 env={**os.environ, **alpha.identity}, capture_output=True, timeout=5)
        self.assertNotEqual(private.returncode, 0, "a different session accepted Alpha's X cookie")
        self.interact(alpha, "bravo")
        ids = subprocess.check_output([f"{ROOT}/bin/t3os-screen", "list"], text=True, timeout=3)
        target, = (key for key in ids.splitlines() if key.startswith(second[1:] + "-"))
        self.interact(bravo, "alpha", screen_id=target)
        sockets = subprocess.check_output(["ss", "-Hltnp"], text=True)
        self.assertFalse("Xvfb" in sockets or "Xtigervnc" in sockets)
        app = subprocess.Popen(["bash", "-ec", "xdpyinfo >/dev/null; echo active; exec sleep 30"],
                               env={**os.environ, **alpha.identity}, stdout=subprocess.PIPE, text=True)
        self.enterContext(app)
        self.addCleanup(app.terminate)
        self.assertEqual(app.stdout.readline().strip(), "active")
        alpha.proc.kill()
        alpha.close()
        self.closed("alpha", first)
        self.assertEqual(app.wait(timeout=5), -signal.SIGTERM)
        bravo.title("Verified bravo")
        bravo.call("key", keys="ctrl+r")
        bravo.title("Ready bravo")
        bravo.close()
        self.closed("bravo", second)
        self.assertEqual(subprocess.check_output(["t3os-space", "list"], timeout=5), b"")

    def closed(self, name, display):
        wait(lambda: not Path("/tmp/.X11-unix", "X" + display[1:]).exists(), "X socket left behind")
        self.assertFalse(Path(os.environ["T3OS_SPACES"], "by-key", name).exists())
        wait(lambda: not Path(os.environ["T3OS_SPACES"], f"auth-{int(display[1:]) - 100}").exists(),
             "X authority left behind")


if __name__ == "__main__":
    unittest.main()
