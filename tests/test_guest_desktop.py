import base64
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
import os
from pathlib import Path
import select
import shlex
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
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(page.encode())


def wait(check, error):
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if check():
            return
        time.sleep(0.1)
    raise AssertionError(error)


class Client:
    def __init__(self, name):
        self.name = name
        self.seq = 0
        self.identity = {"CODEX_THREAD_ID": name} if name == "alpha" else {"CLAUDE_CODE_SESSION_ID": name}
        self.proc = subprocess.Popen([sys.executable, f"{ROOT}/lib/t3os/desktop_mcp.py"],
                                     env={**os.environ, **self.identity},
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
    def start(self, name, url):
        client = Client(name)
        self.addCleanup(client.close)
        self.assertIn("serverInfo", client.request("initialize"))
        info = client.call("screen_info")["text"]
        display = Path(os.environ["T3OS_SPACES"], "by-key", name).read_text().strip()
        self.assertIn("DISPLAY=" + display + ".", info)
        shell = subprocess.check_output(["bash", "-ec", 'xdpyinfo >/dev/null; echo "$DISPLAY"'],
                                        env={**os.environ, **client.identity}, text=True, timeout=5)
        self.assertEqual(shell.strip(), display)
        response = client.call("open_url", url=f"{url}/{name}")
        chrome = Path("/opt/google/chrome/.t3os-sha256").exists() and os.environ.get("T3OS_BROWSER") != "webkit"
        self.assertIn("Chrome" if chrome else "WebKit", response["text"])
        client.title(f"Ready {name}")
        return client, display

    def interact(self, client, other):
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
        client.call("type_text", text=PHRASES[name])
        client.title(f"Verified {name}")

        def painted():
            result = client.screenshot()
            if bytes.fromhex("137752") * 100 not in result.tobytes():
                return False
            result.save(Path(CAPTURES, f"{name}.png"))
            return True

        wait(painted, "browser did not paint the verified state")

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
        self.interact(bravo, "alpha")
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
