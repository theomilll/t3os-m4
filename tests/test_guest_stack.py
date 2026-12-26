import http.client
import json
import os
from pathlib import Path
import select
import shutil
import signal
import socket
import subprocess
import tempfile
import time
import unittest

ROOT = os.environ.get("T3OS_GUEST_ROOT")


def output(*args, timeout=20, **kwargs):
    result = subprocess.run(args, timeout=timeout, capture_output=True, text=True,
                            stdin=subprocess.DEVNULL, **kwargs)
    if result.returncode:
        raise AssertionError(f"{args[0]} {args[1]} exited {result.returncode}")
    return result.stdout


def stop(process):
    if process.poll() is None:
        os.killpg(process.pid, signal.SIGTERM)
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=5)


class StdioClient:
    def __init__(self, *command, cwd=None, env=None):
        self.process = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, start_new_session=True, bufsize=0)
        self.sequence = 0

    def close(self):
        self.process.stdin.close()
        try:
            self.process.wait(timeout=5)
        finally:
            stop(self.process)
            self.process.stdout.close()

    def request(self, method, **params):
        self.sequence += 1
        message = {"jsonrpc": "2.0", "method": method, "id": self.sequence, "params": params}
        self.process.stdin.write((json.dumps(message) + "\n").encode())
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            if not select.select([self.process.stdout], [], [], max(0, deadline - time.monotonic()))[0]:
                break
            line = self.process.stdout.readline()
            if not line:
                raise AssertionError("Guest CLI closed the protocol stream")
            reply = json.loads(line)
            if reply.get("id") == self.sequence:
                if "error" in reply:
                    raise AssertionError(f"Guest CLI rejected {method}")
                return reply["result"]
        raise TimeoutError(method)


@unittest.skipUnless(ROOT and os.environ.get("T3OS_LIVE_TEST") == "1", "run dev/guest stack-test")
class GuestStackTests(unittest.TestCase):
    def setUp(self):
        self.assertEqual(os.uname().machine, "aarch64")
        self.assertEqual(output("id", "-un").strip(), "tester")
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_doctor(self):
        self.assertIn(Path(ROOT, "COMMIT").read_text().strip(), output("t3os", "info"))
        candidate = Path(ROOT, "M4").is_file()
        self.assertIn("T3 OS M4 candidate" if candidate else "T3 OS guest", output("t3os", "guide"))
        self.assertIn("t3os-m4 prepare" if candidate else "dev/guest sync", output("t3os", "update"))
        (self.tmp / "types.py").write_text('raise RuntimeError("project module imported")\n')
        host, = json.loads(output("t3os", "doctor", "--share", cwd=self.tmp))
        self.assertEqual(host["name"], "box1")
        self.assertIn("screen.desktop-mcp", host["checks"])
        checks = host["checks"]
        self.assertIn(checks["boot.time-sync"]["status"], ("ok", "WARN"))
        self.assertEqual([key for key, value in checks.items() if key != "boot.time-sync" and value["status"] != "ok"], [])

    def test_development_tools(self):
        code = 'console.log(process.platform + "/" + process.arch)'
        for tool in ("node", "bun"):
            self.assertEqual(output(tool, "-e", code).strip(), "linux/arm64")
        for tool in ("npm", "cargo", "yt-dlp", "cloc"):
            self.assertTrue(output(tool, "--version").strip(), tool)
        self.assertIn("uvx", output("uvx", "--version"))
        self.assertIn("linux/arm64", output("go", "version"))
        self.assertEqual(Path(subprocess.check_output(["which", "bunx"], text=True).strip()).resolve(),
                         Path(subprocess.check_output(["which", "bun"], text=True).strip()).resolve())
        self.assertIn("aarch64", output("rustc", "-vV"))
        self.assertIn("ffmpeg version", output("ffmpeg", "-version"))
        output("uv", "venv", "--offline", "--python", "/usr/bin/python3", str(self.tmp / "venv"))
        self.assertEqual(output(self.tmp / "venv/bin/python", "-c", "print(6 * 7)").strip(), "42")
        (self.tmp / "main.c").write_text('#include <stdio.h>\nint main(void) { puts("native"); }\n')
        output("cc", "main.c", "-o", "demo", cwd=self.tmp)
        self.assertEqual(output("./demo", "--test", cwd=self.tmp).strip(), "native")

    def test_software_graphics_on_private_display(self):
        runner = Path(ROOT, "bin/t3os-guest")
        self.assertIn("OpenGL renderer string:", output(runner, "--desktop", "glxinfo", "-B"))
        self.assertIn("deviceName", output(runner, "--desktop", "vulkaninfo", "--summary"))

    def test_local_go_and_cargo_installs_are_available_in_a_new_shell(self):
        state = Path(ROOT).parents[1] / "state"
        for key, directory in (("GOBIN", state / "go/bin"), ("CARGO_HOME", state / "cargo")):
            self.assertEqual(Path(os.environ[key]), directory)
            self.assertIn(str(directory if key == "GOBIN" else directory / "bin"), os.environ["PATH"].split(":"))
        test = self.tmp / "releases/test"
        (test / "bin").mkdir(parents=True)
        (self.tmp / "state").mkdir()
        runner = test / "bin/t3os-guest"
        shutil.copy2(Path(ROOT, "bin/t3os-guest"), runner)
        (test / "bin/t3os-space").symlink_to(Path(ROOT, "bin/t3os-space"))
        (test / "lib").symlink_to(Path(ROOT, "lib"))
        (self.tmp / "go-demo.go").write_text('package main\nimport "fmt"\nfunc main(){fmt.Println("go works")}\n')
        (self.tmp / "Cargo.toml").write_text('[package]\nname="cargo-demo"\nversion="0.1.0"\nedition="2021"\n')
        (self.tmp / "src").mkdir()
        (self.tmp / "src/main.rs").write_text('fn main(){println!("cargo works");}\n')
        env = dict(os.environ, GOTOOLCHAIN="local", GOPROXY="off", GOCACHE=str(self.tmp / "cache"),
                   CARGO_NET_OFFLINE="true")
        output(runner, "go", "install", "-p=2", "go-demo.go", cwd=self.tmp, env=env, timeout=70)
        output(runner, "cargo", "install", "--offline", "--path", ".", cwd=self.tmp, env=env, timeout=35)
        result = output(runner, "env", "-u", "GOPATH", "-u", "GOBIN", "-u", "CARGO_HOME",
                        "PATH=/usr/bin:/bin", "bash", "-ec", "go-demo && cargo-demo", cwd=self.tmp)
        self.assertEqual(result.splitlines(), ["go works", "cargo works"])

    def test_guest_chrome_command(self):
        if not Path("/opt/google/chrome/.t3os-sha256").is_file():
            self.skipTest("Optional Chrome package not installed")
        self.assertIn("Google Chrome", output("google-chrome", "--version"))
        page = "data:text/html,<title>ready</title><script>document.title = 'live'</script>"
        self.assertIn("<title>live</title>", output("google-chrome", "--headless", "--dump-dom", page))

    def test_runtime_versions(self):
        pins = json.loads(Path(__file__).resolve().parents[1].joinpath("dev/guest-artifacts.json").read_text())
        self.assertTrue(Path(os.environ["VP_HOME"], pins["vp"]["version"]).is_dir(),
                        "Run dev/guest setup to initialize Vite+")
        for name, pin in pins.items():
            with self.subTest(name=name):
                version = output(name, "--version", cwd=self.tmp)
                self.assertTrue(pin["version"] in version, f"{name} did not report its pinned version")

    def test_controller_preserves_literal_command_arguments(self):
        args = ["${USER}", "$SSH_AUTH_SOCK", "two words", "a;b", "", "*.md"]
        result = output(Path(ROOT, "bin/t3os-guest"), "printf", "%s\\n", *args)
        self.assertEqual(result.splitlines(), args)

    def test_interrupted_wrapper_stops_child_commands(self):
        proc = subprocess.Popen([Path(ROOT, "bin/t3os-guest"), "bash", "-ec",
                                 'sleep 45 & echo "$!"; wait'], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, text=True)
        self.enterContext(proc)
        self.addCleanup(proc.terminate)
        self.assertTrue(select.select([proc.stdout], [], [], 5)[0], "child did not start")
        pid = int(proc.stdout.readline())
        self.assertGreater(pid, 1)
        proc.terminate()
        proc.send_signal(signal.SIGHUP)
        self.assertIn(proc.wait(timeout=10), (128 + signal.SIGTERM, 128 + signal.SIGHUP))
        deadline = time.monotonic() + 5
        while Path(f"/proc/{pid}").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse(Path(f"/proc/{pid}").exists(), "guest command left an orphan")

    def test_detached_workspace_holds_its_desktop(self):
        work = Path(ROOT).parents[1] / "work"
        project = Path(self.enterContext(tempfile.TemporaryDirectory(dir=work, prefix="guest_test_")))
        command = ('test -t 0 && test -z "${TMUX-}" && xdpyinfo >/dev/null || exit 1; '
                   'nohup sleep 45 >/dev/null 2>&1 & echo $! >child; echo "$DISPLAY" >ready; exec sleep 45')
        output("t3os-workspace", "start", project.name, "--desktop", "bash", "-ec", command)
        try:
            self.assertIn(project.name, output("t3os-workspace", "list").splitlines())
            deadline = time.monotonic() + 12
            while not (project / "ready").exists() and time.monotonic() < deadline:
                time.sleep(0.1)
            display = (project / "ready").read_text().strip()
            self.assertIn(display, (":101", ":102"))
            screen = Path("/tmp/.X11-unix", "X" + display[1:])
            self.assertTrue(screen.is_socket())
        finally:
            output("t3os-workspace", "close", project.name, timeout=45)
        child = int((project / "child").read_text())
        deadline = time.monotonic() + 5
        while Path(f"/proc/{child}").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse(Path(f"/proc/{child}").exists(), "workspace close left a background process")
        self.assertFalse(screen.exists())
        self.assertNotIn(project.name, output("t3os-workspace", "list").splitlines())
        self.assertTrue((project / "ready").is_file())

    def test_claude_registration(self):
        details = output("claude", "mcp", "get", "desktop")
        self.assertIn("stdio", details)
        self.assertIn("/lib/t3os/desktop_mcp.py", details)

    def test_claude_reads_a_dummy_project_without_model_request(self):
        fixture = self.tmp / "message.txt"
        fixture.write_text("guest fixture ready")
        env = dict(os.environ, CLAUDE_CONFIG_DIR=str(self.tmp / "claude"), CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1")
        client = StdioClient("claude", "mcp", "serve", cwd=self.tmp, env=env)
        self.addCleanup(client.close)
        client.request("initialize", clientInfo={"name": "guest_test", "version": "1.0"},
                       protocolVersion="2025-06-18", capabilities={})
        client.process.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        tools = client.request("tools/list")["tools"]
        self.assertIn("Read", {tool["name"] for tool in tools})
        reply = client.request("tools/call", name="Read", arguments={"file_path": str(fixture)})
        self.assertFalse(reply.get("isError"))
        self.assertIn("guest fixture ready", reply["content"][0]["text"])

    def test_codex_desktop_without_model_request(self):
        home = self.tmp / "codex"
        home.mkdir()
        (home / "config.toml").symlink_to(Path(os.environ["CODEX_HOME"], "config.toml"))
        env = dict(os.environ, CODEX_HOME=str(home), GIT_ALLOW_PROTOCOL="")
        client = StdioClient("codex", "app-server", "--disable", "plugins", "--disable", "apps", env=env)
        self.addCleanup(client.close)
        client.request("initialize", clientInfo={"name": "guest_check", "title": "Guest", "version": "1"},
                       capabilities={"experimentalApi": True})
        client.process.stdin.write(b'{"method":"initialized"}\n')
        thread = client.request("thread/start", ephemeral=True)["thread"]["id"]
        status = client.request("mcpServerStatus/list", threadId=thread, serverName="desktop")
        tools = next(s["tools"] for s in status["data"] if s["name"] == "desktop")
        self.assertTrue({"screen_info", "screenshot", "open_url", "launch"} <= tools.keys())

        def call(tool):
            result = client.request("mcpServer/tool/call", threadId=thread, server="desktop", tool=tool, arguments={})
            self.assertFalse(result.get("isError"))
            return result["content"][0]

        label = "Private M4 screen" if Path(ROOT, "M4").is_file() else "Private guest screen"
        self.assertIn(label, call("screen_info")["text"])
        self.assertEqual(call("screenshot")["mimeType"], "image/png")
        self.assertFalse((home / ".tmp/plugins/.git").exists())

    def test_t3_loopback_server(self):
        home = self.tmp / "home"
        project = home / "guest-check-project"
        project.mkdir(parents=True)
        env = dict(os.environ, HOME=str(home), T3CODE_HOME=str(home / ".t3"),
                   CODEX_HOME=str(home / "codex"), CLAUDE_CONFIG_DIR=str(home / "claude"), GIT_ALLOW_PROTOCOL="")
        initial = self.t3_session(project, env, bootstrap=True)
        restored = self.t3_session(project, env, bootstrap=False)
        self.assertTrue(all(initial) and initial == restored, "T3 lost the dummy project or idle thread after restart")

    def t3_session(self, project, env, bootstrap):
        with socket.socket() as reservation:
            reservation.bind(("127.0.0.1", 0))
            port = reservation.getsockname()[1]
        process = subprocess.Popen(["t3", "--mode", "desktop", "--host", "127.0.0.1", "--port", str(port),
                                    "--no-browser", *(["--auto-bootstrap-project-from-cwd"] if bootstrap else []),
                                    str(project)],
                                   cwd=project, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, start_new_session=True)
        self.addCleanup(stop, process)
        deadline = time.monotonic() + 35
        while time.monotonic() < deadline:
            self.assertIsNone(process.poll(), "T3 server exited during startup")
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3)
            try:
                conn.request("GET", "/")
                response = conn.getresponse()
                if response.status == 200 and b"<html" in response.read(16384).lower():
                    break
            except (OSError, http.client.HTTPException):
                pass
            finally:
                conn.close()
            time.sleep(0.25)
        else:
            self.fail("T3 Code did not serve its web client")
        listeners = output("ss", "-Hltn", f"sport = :{port}").splitlines()
        self.assertEqual([line.split()[3] for line in listeners], [f"127.0.0.1:{port}"])
        if bootstrap and Path("/opt/google/chrome/.t3os-sha256").is_file():
            script = Path(__file__).with_name("check_guest_client.cjs")
            output("node", str(script), str(port), timeout=35, cwd=project, env=env)
        threads = json.loads(output("t3", "thread", "list", "--json", cwd=project, env=env))
        if not isinstance(threads, list):
            threads = threads["threads"]
        self.assertEqual(len(threads), 1)
        self.assertEqual(threads[0]["status"], "idle")
        self.assertEqual(threads[0]["createdBy"], "system")
        self.assertIsNone(threads[0]["latestRunId"])
        self.assertEqual(threads[0]["itemCount"], 0)
        stop(process)
        self.assertFalse(output("ss", "-Hltn", f"sport = :{port}").strip())
        return threads[0]["projectId"], threads[0]["threadId"]


if __name__ == "__main__":
    unittest.main()
