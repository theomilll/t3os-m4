from contextlib import ExitStack
import json
from pathlib import Path
import re
import select
import shutil
import subprocess
import unittest

GUEST = Path(__file__).with_name("guest").resolve()


class Desktop:
    def __init__(self):
        self.proc = subprocess.Popen([GUEST, "mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.seq = 0

    def send(self, method, **params):
        self.seq += 1
        request = {"jsonrpc": "2.0", "id": self.seq, "method": method, "params": params}
        print(json.dumps(request), file=self.proc.stdin, flush=True)

    def read(self):
        if not select.select([self.proc.stdout], [], [], 30)[0]:
            raise TimeoutError("Guest desktop did not answer")
        line = self.proc.stdout.readline()
        if not line:
            raise RuntimeError("Guest desktop closed")
        reply = json.loads(line)
        if reply.get("id") != self.seq or "error" in reply:
            raise ValueError("Unexpected guest response")
        return reply["result"]

    def close(self):
        self.proc.stdin.close()
        try:
            self.proc.wait(timeout=30)
        finally:
            self.proc.stdout.close()


class BridgeTest(unittest.TestCase):
    def open_desktop(self, stack):
        client = Desktop()
        stack.callback(client.close)
        client.send("initialize", protocolVersion="2025-06-18", capabilities={},
                    clientInfo={"name": "guest_test", "version": "1"})
        self.assertIn("serverInfo", client.read())
        return client

    def test_two_host_clients(self):
        self.assertIn("Guest: Running", subprocess.check_output([GUEST, "health"], text=True))
        with ExitStack() as stack:
            clients = [self.open_desktop(stack) for _ in range(2)]
            for client in clients:
                client.send("tools/call", name="screen_info", arguments={})
            displays = []
            for client in clients:
                info = client.read()["content"][0]["text"]
                displays.append(re.search(r"DISPLAY=(:\d+)", info)[1])
            self.assertEqual(set(displays), {":101", ":102"})
            active = subprocess.check_output([GUEST, "screen", "list"], text=True, timeout=10).splitlines()
            self.assertEqual(len(active), 2)
            first = next(k for k in active if k.startswith(displays[0][1:] + "-"))
            stream = subprocess.check_output([GUEST, "screen", "watch", first, "--seconds", "1"], timeout=15)
            self.assertGreater(len(stream), 1880)
            self.assertEqual(len(stream) % 188, 0)
            self.assertTrue(all(byte == 0x47 for byte in stream[::188]))
            if shutil.which("ffprobe"):
                report = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                                         "stream=width,height,codec_name", "-of", "json", "pipe:0"],
                                        input=stream, stdout=subprocess.PIPE, timeout=10, check=True)
                self.assertEqual(json.loads(report.stdout)["streams"],
                                 [{"width": 1440, "height": 900, "codec_name": "h264"}])
            subprocess.run([GUEST, "screen", "key", first, "Escape"], check=True, timeout=10)
            busy = subprocess.run([GUEST, "lock", "true"], capture_output=True, text=True, timeout=10)
            self.assertNotEqual(busy.returncode, 0)
            self.assertIn("active", busy.stderr)
            capture = Path(subprocess.check_output([GUEST, "capture", "101"], text=True, timeout=25).strip())
            self.assertEqual(capture.parent, GUEST.parents[1] / ".local")
            self.assertTrue(capture.name.startswith("screen-101-"))
            stack.callback(capture.unlink)
            with capture.open("rb") as image:
                self.assertEqual(image.read(8), b"\x89PNG\r\n\x1a\n")
            clients[0].close()
            self.assertEqual(clients[0].proc.returncode, 0)
            replacement = self.open_desktop(stack)
            replacement.send("tools/call", name="screen_info", arguments={})
            self.assertIn("DISPLAY=" + displays[0] + ".", replacement.read()["content"][0]["text"])
            active = subprocess.check_output([GUEST, "screen", "list"], text=True, timeout=10).splitlines()
            new, = (key for key in active if key.startswith(displays[0][1:] + "-"))
            self.assertNotEqual(first, new)
            rejected = subprocess.run([GUEST, "screen", "key", first, "Return"], capture_output=True, timeout=10)
            self.assertNotEqual(rejected.returncode, 0)
            self.assertIn(b"closed or replaced", rejected.stderr)
            subprocess.run([GUEST, "screen", "key", new, "Escape"], check=True, timeout=10)
            clients[1].send("tools/call", name="screenshot", arguments={})
            self.assertEqual(clients[1].read()["content"][0]["mimeType"], "image/png")
        subprocess.run([GUEST, "lock", "true"], check=True, timeout=10)


if __name__ == "__main__":
    unittest.main()
