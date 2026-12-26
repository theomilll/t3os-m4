import contextlib
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time

from test_guest_desktop import Client, COLORS, HTTPServer, Page, PHRASES, Thread


@contextlib.contextmanager
def record(client, movie):
    cmd = ('exec ffmpeg -nostdin -v error -f x11grab -framerate 12 -video_size 1440x900 '
           '-i "$DISPLAY" -an -filter_threads 1 -c:v libx264 -preset veryfast -threads 2 '
           '-crf 18 -pix_fmt yuv420p -t 28 "$1"')
    with subprocess.Popen(["bash", "-ec", cmd, "record", movie], env={**os.environ, **client.identity}) as process:
        try:
            time.sleep(0.5)
            yield
        finally:
            process.terminate()
            process.wait(timeout=10)
        if process.returncode not in (0, 255):
            raise RuntimeError("The display recording failed")


def demonstrate(client, origin, path):
    name = client.name
    m4 = Path(os.environ["T3OS_GUEST_ROOT"], "M4").is_file()
    label = "M4 package in an ARM64 VM" if m4 else "Ubuntu ARM64"
    title = f"T3 OS  /  {name.title()}  /  {label}"
    command = "t3os doctor" if name == "alpha" else (
        "uname -sm; node -v; bun --version; pnpm --version; uv --version; "
        "go version; rustc --version; codex --version; claude --version; t3 --version")
    if m4 and name == "bravo":
        command = "t3os info; " + command
    terminal = f'printf "\\n$ %s\\n\\n" {shlex.quote(command)}; {command}; read -r'
    client.call("launch", command=shlex.join(["xterm", "-geometry", "94x27+145+105", "-title", title,
                                               "-e", "bash", "-ec", terminal]))
    client.title(title)
    time.sleep(1)
    with record(client, path):
        time.sleep(0.8)
        row, = (line for line in client.call("windows")["text"].splitlines() if line.endswith(title))
        x, y, width = map(int, row.split()[1:4])
        mid = x + width // 2
        client.call("drag", x1=mid, y1=y - 10, x2=mid + 110, y2=y + 50)
        client.call("move", x=1280, y=750)
        time.sleep(2.6)
        client.call("key", keys="Return")
        time.sleep(0.5)
        client.call("open_url", url=f"{origin}/{name}")
        client.title(f"Ready {name}")
        time.sleep(0.8)
        image = client.screenshot()
        offset = image.tobytes().find(bytes.fromhex(COLORS[name]) * 50)
        if offset < 0:
            raise RuntimeError("No session button")
        y, x = divmod(offset // 3, image.width)
        client.call("click", x=x + 30, y=y + 18)
        client.title(f"Editing {name}")
        for part in PHRASES[name].split(" "):
            client.call("type_text", text=part if part == name else " " + part)
            time.sleep(0.3)
        client.title(f"Verified {name}")
        client.call("move", x=1120, y=620)
        time.sleep(2)


def main():
    if not os.environ.get("T3OS_GUEST_ROOT") or os.uname().machine != "aarch64":
        sys.exit("Run dev/guest tour in a prepared ARM64 environment.")
    with contextlib.ExitStack() as stack:
        tmp = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        server = stack.enter_context(HTTPServer(("127.0.0.1", 0), Page))
        Thread(target=server.serve_forever, daemon=True).start()
        stack.callback(server.shutdown)
        clients = [Client("alpha"), Client("bravo")]
        for client in clients:
            stack.callback(client.close)
            client.request("initialize")
            client.call("screen_info")
        for client in clients:
            demonstrate(client, f"http://127.0.0.1:{server.server_port}", tmp / f"{client.name}.mp4")
        (tmp / "parts").write_text("file alpha.mp4\nfile bravo.mp4\n")
        subprocess.run(["ffmpeg", "-v", "error", "-f", "concat", "-i", "parts", "-c", "copy",
                        "-movflags", "+faststart", "tour.mp4"], cwd=tmp, check=True, timeout=10)
        sys.stdout.buffer.write((tmp / "tour.mp4").read_bytes())


if __name__ == "__main__":
    main()
