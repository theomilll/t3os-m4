"""In the disposable guest, set T3OS_SESSION_CAPTURES to an empty directory outside Git."""

import importlib.machinery
import importlib.util
import io
from collections import namedtuple
import os
from pathlib import Path
import platform
import pwd
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest


ROOT = Path(__file__).resolve().parents[1]
CAPTURES = os.getenv("T3OS_SESSION_CAPTURES")
COLORS = {"alpha": (24, 88, 177), "bravo": (170, 52, 79)}
LIB = ROOT / "stick/root/usr/local/lib/t3os"
Session = namedtuple("Session", "desktop n display label")


def label_image(label):
    from PIL import Image, ImageDraw, ImageFont

    image = Image.new("RGB", (440, 128), "white")
    fonts = ROOT / "stick/root/usr/local/share/fonts/t3os"
    font = ImageFont.truetype(str(fonts / "IBMPlexSansCondensed-Medium.ttf"), 54)
    ImageDraw.Draw(image).text((220, 64), f"Agent {label.upper()}", COLORS[label], font, anchor="mm")
    return image


def show_window(label):
    from Xlib import X, display

    screen = display.Display("unix/" + os.environ["DISPLAY"])
    image = label_image(label)
    window = screen.screen().root.create_window(0, 0, *image.size, 0, X.CopyFromParent,
                                                 event_mask=X.ExposureMask, background_pixel=0)
    window.set_wm_name(label)
    gc = window.create_gc()
    window.map()
    while True:
        if screen.next_event().type == X.Expose:
            window.put_image(gc, 0, 0, *image.size, X.ZPixmap, 24, 0, image.tobytes("raw", "BGRX"))
            screen.flush()


def wait_for(predicate, message):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if result := predicate():
            return result
        time.sleep(0.1)
    raise AssertionError(message)


@unittest.skipUnless(CAPTURES, "set T3OS_SESSION_CAPTURES in the disposable Ubuntu ARM64 guest")
class SessionTests(unittest.TestCase):
    def setUp(self):
        self.assertEqual((sys.platform, platform.machine()), ("linux", "aarch64"))
        self.assertEqual(pwd.getpwuid(os.getuid()).pw_name, "tester")
        self.assertGreaterEqual(shutil.disk_usage("/").free, 4 * 2**30)
        self.output = Path(CAPTURES).resolve()
        self.assertFalse(self.output.is_relative_to(ROOT))
        self.output.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.assertFalse(any(self.output.iterdir()))
        for name in (":101", ":102"):
            self.assert_display_free(name)

        home = self.enterContext(tempfile.TemporaryDirectory(dir="/tmp"))
        password = Path(home, ".config/t3os/vncpasswd")
        password.parent.mkdir(parents=True)
        password.write_bytes(os.urandom(8))
        self.prefix = Path(home).name
        loader = importlib.machinery.SourceFileLoader("space", str(ROOT / "stick/root/usr/local/bin/t3os-space"))
        self.space = space = importlib.util.module_from_spec(importlib.util.spec_from_loader("space", loader))
        loader.exec_module(space)
        space.HOME = space.DIR = home
        space.SOCK = f"{home}/ctl.sock"
        space.BY_KEY = f"{home}/by-key"
        space.MAX = 2
        space.keep_awake = lambda port: None
        space.sweep = lambda n, key: None
        space.subprocess = SimpleNamespace(run=self.guest_command)
        server = self.enterContext(space.Server(space.SOCK, space.Session))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.addCleanup(self.cleanup_sessions)

    def assert_display_free(self, name):
        path = Path(f"/tmp/.X11-unix/X{name[1:]}")
        self.assertFalse(path.exists())
        self.assertFalse(Path(f"/tmp/.X{name[1:]}-lock").exists())
        self.assertFalse(any(row.endswith(str(path)) for row in Path("/proc/net/unix").read_text().splitlines()),
                         f"X socket still bound on {name}")

    def guest_command(self, args, **kwargs):
        if args[0] == "tailscale":
            return subprocess.CompletedProcess(args, 0)
        if args[0] == "systemctl":
            self.assertEqual(args[:3], ["systemctl", "--user", "stop"])
            self.assertIn(args[3], ("t3os-space-1.slice", "t3os-space-2.slice"))
            return subprocess.run([*args[:3], f"{self.prefix}-{args[3]}"], timeout=10, **kwargs)
        self.assertEqual(args[0], "systemd-run")
        split = args.index("--")
        options, command = args[:split], args[split + 1:]
        options = [arg.replace("--slice=", f"--slice={self.prefix}-") for arg in options]
        if command[0] == "Xvnc":
            command[0] = "Xtigervnc"
            command[command.index("-rfbport") + 1] = "-1"
            command[command.index("-desktop") + 1] = "Test screen"
            command.extend(["-nolisten", "tcp", "-rfbunixpath", f"{self.space.HOME}/{command[1]}.sock"])
        elif command[0] == "openbox":
            command = ["openbox"]
        elif command[0] == "/usr/local/lib/t3os/panel":
            return subprocess.CompletedProcess(args, 0)
        else:
            self.assertEqual(command[:2], [sys.executable, str(Path(__file__).resolve())])
        return subprocess.run([*options, "-E", f"HOME={self.space.HOME}", "-p", "RuntimeMaxSec=90",
                               "--", *command], timeout=10, **kwargs)

    def cleanup_sessions(self):
        try:
            wait_for(lambda: not self.space.SPACES.live, "session teardown timed out")
        finally:
            subprocess.run(["systemctl", "--user", "stop", f"{self.prefix}.slice"], timeout=10, check=True)
            units = subprocess.check_output(["systemctl", "--user", "list-units", "--type=slice",
                                             "--no-legend", f"{self.prefix}*.slice"], text=True, timeout=5)
            self.assertFalse(units.strip(), units)

    def shell_display(self, label):
        hook = (LIB / "agent-shell.sh").read_text().replace("/tmp/t3os-spaces", self.space.DIR)
        command = hook + '\nprintf "%s" "${DISPLAY-}"'
        return subprocess.check_output(["bash", "-ec", command], text=True, timeout=5,
                                       env={"CODEX_THREAD_ID": label, "DISPLAY": ":99"})

    def create(self, label):
        spec = importlib.util.spec_from_file_location("desktop", LIB / "desktop_mcp.py")
        desktop = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(desktop)
        desktop.SPACES = self.space.DIR
        desktop.SHARED_DISPLAY = None
        desktop.session["key"] = label
        self.addCleanup(desktop.drop)
        screen = desktop.current()
        self.assertIn(f"DISPLAY={screen['display']}.", desktop.screen_info())
        self.assertEqual(self.shell_display(label), screen["display"])
        desktop.spawn([sys.executable, str(Path(__file__).resolve()), "--window", label])
        return Session(desktop, screen["n"], screen["display"], label)

    def capture(self, session, other, repaint=False):
        from PIL import Image
        from Xlib import X, display

        label = session.label
        screen = display.Display("unix/" + session.display)
        try:
            root = screen.screen().root
            clients = screen.intern_atom("_NET_CLIENT_LIST")

            def managed_windows():
                prop = root.get_full_property(clients, X.AnyPropertyType)
                return list(prop.value) if prop else []

            ids = wait_for(managed_windows, f"Openbox did not manage {label}")
            self.assertEqual(len(ids), 1)
            window = screen.create_resource_object("window", ids[0])
            self.assertEqual(window.get_wm_name(), label)
            self.assertEqual([line.split()[-1] for line in session.desktop.windows().splitlines()], [label])
            if repaint:
                window.clear_area(exposures=True)
            expected = label_image(label)

            def visible():
                pos = root.translate_coords(window, 0, 0)
                shot = session.desktop.screenshot()
                image = Image.open(io.BytesIO(shot.data)).convert("RGB")
                self.assertEqual(image.size, (1440, 900))
                crop = image.crop((pos.x, pos.y, pos.x + expected.width, pos.y + expected.height))
                if crop.tobytes() == expected.tobytes():
                    return image

            image = wait_for(visible, f"{label} label missing from screenshot")
            if not repaint:
                image.save(self.output / f"{label}.png")
            self.assertFalse(bytes(COLORS[other.label]) * 4 in image.tobytes(), f"{other.label} leaked onto {label}")
        finally:
            screen.close()

    def assert_sessions(self, *sessions):
        self.assertEqual(set(self.space.live()), {str(s.n) for s in sessions})
        self.assertEqual({p.name for p in Path(self.space.BY_KEY).iterdir()}, {s.label for s in sessions})
        for session in sessions:
            self.assertEqual(self.shell_display(session.label), session.display)
        listeners = subprocess.check_output(["ss", "-Hltnp"], text=True, timeout=5)
        self.assertFalse("Xtigervnc" in listeners, "Xvnc opened a TCP listener")

    def close(self, session, *remaining):
        unit = f"{self.prefix}-t3os-space-{session.n}.slice"
        group = subprocess.check_output(["systemctl", "--user", "show", "-p", "ControlGroup", "--value", unit],
                                        text=True, timeout=5).strip()
        self.assertTrue(group.endswith("/" + unit))
        processes = {Path("/proc", pid) for file in Path("/sys/fs/cgroup" + group).rglob("cgroup.procs")
                     for pid in file.read_text().split()}
        self.assertGreaterEqual(len(processes), 3)
        session.desktop.drop()
        wait_for(lambda: str(session.n) not in self.space.live(), f"{session.display} still live")
        self.assertEqual(self.shell_display(session.label), "")
        self.assert_sessions(*remaining)
        self.assert_display_free(session.display)
        self.assertEqual([p for p in processes if p.exists()], [])

    def test_two_sessions(self):
        alpha = self.create("alpha")
        bravo = self.create("bravo")
        self.assertNotEqual(alpha.display, bravo.display)
        self.assert_sessions(alpha, bravo)
        self.capture(alpha, bravo)
        self.capture(bravo, alpha)
        self.close(alpha, bravo)
        self.capture(bravo, alpha, repaint=True)
        self.close(bravo)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--window":
        show_window(sys.argv[2])
    else:
        unittest.main()
