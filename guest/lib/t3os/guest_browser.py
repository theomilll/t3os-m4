#!/usr/bin/python3
import argparse
import os
from pathlib import Path
import signal
import subprocess
import sys
from urllib.parse import urlsplit


CHROME = "/opt/google/chrome/chrome"
M4 = (Path(__file__).resolve().parents[2] / "M4").is_file()


def chrome_available():
    if not os.access(CHROME, os.X_OK):
        return False
    if os.path.isfile("/opt/google/chrome/.t3os-sha256"):
        return True
    if not M4 or Path(CHROME).resolve() != Path(CHROME) or os.stat(CHROME).st_uid != 0:
        return False
    package = subprocess.run(["/usr/bin/dpkg-query", "-W", "-f=${db:Status-Status} ${Architecture}",
                              "google-chrome-stable"], timeout=5, capture_output=True)
    if package.returncode or package.stdout != b"installed arm64":
        return False
    files = subprocess.run(["/usr/bin/dpkg-query", "-L", "google-chrome-stable"], timeout=5, capture_output=True)
    return files.returncode == 0 and CHROME.encode() in files.stdout.splitlines()


def engine():
    requested = os.environ.get("T3OS_BROWSER", "auto")
    if requested not in ("auto", "chrome", "webkit"):
        raise ValueError("Expected auto, chrome or webkit for T3OS_BROWSER")
    if requested == "webkit" or (requested == "auto" and M4):
        return "WebKit"
    if chrome_available():
        return "Chrome"
    if requested == "chrome":
        if M4:
            raise ValueError("Select WebKit or have the owner verify ARM64 Google Chrome")
        raise ValueError("Run dev/guest chrome to install the guest Chrome package")
    return "WebKit"


def web_url(text):
    try:
        url = urlsplit(text)
        return (url.scheme in ("http", "https") and bool(url.hostname) and url.port != 0
                and "\\" not in url.netloc and text.isprintable() and " " not in text)
    except ValueError:
        return False


def arguments(argv):
    parser = argparse.ArgumentParser(description="Open a private browser on this screen.", allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("url", nargs="?", help="HTTP or HTTPS address")
    mode.add_argument("--self-test", action="store_true", help="check a local JavaScript button and exit")
    args = parser.parse_args(argv)
    if args.url is not None and not web_url(args.url):
        parser.error("expected an HTTP or HTTPS address")
    return args


def add_controls(window, view):
    from gi.repository import Gdk, Gtk

    bar = Gtk.Box(spacing=4)
    bar.add_css_class("toolbar")

    def button(label, action):
        control = Gtk.Button(label=label)
        control.connect("clicked", lambda _: action())
        bar.append(control)
        return control

    back = button("Back", view.go_back)
    forward = button("Forward", view.go_forward)
    button("Reload", view.reload)
    address = Gtk.Entry(hexpand=True, placeholder_text="Enter an HTTP or HTTPS address")
    bar.append(address)

    def history_changed(*_):
        back.set_sensitive(view.can_go_back())
        forward.set_sensitive(view.can_go_forward())

    def navigate(entry):
        url = entry.get_text().strip()
        if not web_url(url):
            entry.add_css_class("error")
            entry.select_region(0, -1)
            return
        view.load_uri(url)
        view.grab_focus()

    def shortcut(_, key, _code, state):
        if state & Gdk.ModifierType.CONTROL_MASK:
            if key == Gdk.KEY_l:
                address.grab_focus()
                address.select_region(0, -1)
                return True
            if key == Gdk.KEY_r:
                view.reload()
                return True
        return False

    keys = Gtk.EventControllerKey()
    keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
    keys.connect("key-pressed", shortcut)
    window.add_controller(keys)
    address.connect("activate", navigate)
    address.connect("changed", lambda entry: entry.remove_css_class("error"))
    view.connect("notify::uri", lambda *_: address.set_text(view.get_uri() or ""))
    view.get_back_forward_list().connect("changed", history_changed)
    history_changed()
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    box.append(bar)
    box.append(view)
    window.set_child(box)
    address.grab_focus()


def decide_policy(view, decision, kind):
    from gi.repository import WebKit

    if kind == WebKit.PolicyDecisionType.RESPONSE:
        return False
    action = decision.get_navigation_action()
    url = action.get_request().get_uri()
    if not web_url(url):
        decision.ignore()
        return True
    if kind == WebKit.PolicyDecisionType.NAVIGATION_ACTION:
        return False
    decision.ignore()
    if action.is_user_gesture():
        view.load_uri(url)
    return True


def self_test(window, view, loop):
    from gi.repository import GLib

    def check_title(*_):
        if window.get_title() == "Clicked":
            loop.quit()

    window.connect("notify::title", check_title)
    window.set_child(view)
    window.present()
    GLib.timeout_add_seconds(15, loop.quit)
    view.load_html("""
        <button onclick="document.title = 'Clicked'">Click</button>
        <script>requestAnimationFrame(() => document.querySelector('button').click())</script>
    """, None)
    loop.run()
    if window.get_title() != "Clicked":
        sys.exit("t3os-browser self-test failed: no JavaScript click")
    window.destroy()
    print("t3os-browser: JavaScript click passed")


def chrome(args):
    profiles = os.environ.get("T3OS_BROWSER_DIR")
    if not profiles or not os.path.isdir(profiles) or not chrome_available():
        sys.exit("Start a T3 OS session with a verified Chrome package")
    profile = "headless"
    flags = ["--no-first-run", "--no-default-browser-check", "--disable-background-networking",
             "--disk-cache-size=33554432"]
    if os.environ.get("DISPLAY"):
        auth = os.environ.get("XAUTHORITY")
        if not auth or os.path.dirname(auth) != os.environ.get("T3OS_SPACES"):
            sys.exit("Open Chrome on a private T3 OS screen")
        profile = os.path.basename(auth)
        flags.append("--ozone-platform=x11")
        if not any(arg.startswith(("--headless", "--window-", "--start-", "--kiosk")) for arg in args):
            flags.append("--start-maximized")
    if any(arg.split("=", 1)[0] in ("--user-data-dir", "--no-sandbox", "--remote-debugging-port") for arg in args):
        sys.exit("Use the disposable profile, sandbox and local debugging pipe")
    os.execv(CHROME, [CHROME, *flags, "--user-data-dir=" + os.path.join(profiles, profile), *args])


def main():
    if os.path.basename(sys.argv[0]) == "google-chrome":
        return chrome(sys.argv[1:])
    args = arguments(sys.argv[1:])
    if not os.environ.get("DISPLAY"):
        sys.exit("t3os-browser needs a screen with DISPLAY set")
    if not args.self_test and engine() == "Chrome":
        return chrome(["--new-window", args.url or "about:blank"])
    if args.self_test:
        signal.alarm(20)
    os.environ["GDK_BACKEND"] = "x11"
    os.environ["GSK_RENDERER"] = "cairo"
    os.environ.pop("FONTCONFIG_FILE", None)
    try:
        import gi
        gi.require_version("Gtk", "4.0")
        gi.require_version("WebKit", "6.0")
        from gi.repository import GLib, Gtk, WebKit
    except (ImportError, ValueError):
        sys.exit("t3os-browser needs python3-gi, gir1.2-gtk-4.0 and gir1.2-webkit-6.0")

    if not Gtk.init_check():
        sys.exit("t3os-browser could not open DISPLAY")
    loop = GLib.MainLoop()
    window = Gtk.Window(title="T3 Browser", default_width=1024, default_height=720)
    window.connect("close-request", lambda *_: loop.quit())
    view = WebKit.WebView(network_session=WebKit.NetworkSession.new_ephemeral(), vexpand=True)
    view.get_settings().set_hardware_acceleration_policy(WebKit.HardwareAccelerationPolicy.NEVER)
    if not view.get_network_session().is_ephemeral():
        sys.exit("t3os-browser could not start a private session")
    view.connect("notify::title", lambda *_: window.set_title(view.get_title() or "T3 Browser"))
    if args.self_test:
        return self_test(window, view, loop)

    view.connect("decide-policy", decide_policy)
    add_controls(window, view)
    window.maximize()
    window.present()
    if args.url:
        view.load_uri(args.url)
        view.grab_focus()
    loop.run()


if __name__ == "__main__":
    main()
