"""Desktop MCP server: lets Claude Code and Codex see and drive a screen with
screenshots, the mouse, and the keyboard.

Each agent session gets its own screen (a t3os-space) on its first GUI action.
The session holds one connection to the t3os-space daemon, and the daemon
deletes the space when that connection closes, even if this process is killed
or runs in Codex's sandbox. You watch any space from the main screen's t3os
menu. T3OS_DISPLAY=:99 makes a session share the main screen instead.

The space is tagged with the session's key (Claude's CLAUDE_CODE_SESSION_ID, or
the thread id Codex sends with each tool call), so the session's shell commands
get its DISPLAY too (see /usr/local/lib/t3os/agent-shell.sh).

Standard library only. Codex starts one of these per thread and keeps it until
its app server restarts, so the process must stay small.

desktop.sh registers it for each agent:
  claude mcp add --scope user desktop -- /usr/bin/python3 <this file>
  ~/.codex/config.toml: [mcp_servers.desktop], with default_tools_approval_mode = "approve"
"""

import base64
from contextlib import ExitStack
import fcntl
import inspect
import json
import os
import re
import socket
import stat
import subprocess
import sys
import threading
import time
import uuid

GUEST = os.environ.get("T3OS_GUEST_ROOT")
if GUEST:
    sys.dont_write_bytecode = True
SHARED_DISPLAY = None if GUEST else os.environ.get("T3OS_DISPLAY")
SPACES = os.environ["T3OS_SPACES"] if GUEST else "/tmp/t3os-spaces"
BUTTONS = {"left": "1", "middle": "2", "right": "3"}
SCROLL = {"up": "4", "down": "5", "left": "6", "right": "7"}
KEYS_WAIT = 0.2
CHROME = ["google-chrome", "--force-dark-mode", "--ozone-platform=x11", "--password-store=basic",
          "--no-first-run", "--no-default-browser-check"]

SCREENS = """You get a private screen for this session. The desktop tools show it and
control it. It starts at your first desktop tool call. Call screen_info before
you start a GUI app from the shell. Wait for its reply. Shells start headless
and should then use the private DISPLAY. Check it before starting the app.
To keep a GUI app open after its shell command ends, start it
with `setsid -f` or the launch tool. The screen and its apps stop when the
session ends."""

SHARED = """Your desktop tools use the shared screen DISPLAY={d}. Other sessions and
people can use it too."""

space: dict = {}  # n, display, port once this session has a screen
lock = threading.Lock()  # tools can run in parallel; they share one space
input_lock = threading.Lock()
notices: list[str] = []  # told to the agent once, in the next tool result
session = {"key": os.environ.get("CLAUDE_CODE_SESSION_ID", "")}  # Codex: set from each call


class Image:
    """A PNG tool result."""

    def __init__(self, data: bytes) -> None:
        self.data = data


def daemon(msg: dict, retry: bool = True) -> dict:
    """Sends one request on this session's daemon connection. Opens it and
    creates the space on first use. Call with lock held."""
    if "conn" not in space:
        try:
            folder = os.lstat(SPACES)
        except OSError as error:
            raise RuntimeError(f"the screen service does not answer ({error})") from None
        if not stat.S_ISDIR(folder.st_mode) or folder.st_uid != os.getuid():
            raise RuntimeError("The screen directory does not belong to this user or is a link.")
        conn = socket.socket(socket.AF_UNIX)
        try:
            conn.connect(f"{SPACES}/ctl.sock")
        except OSError as error:
            conn.close()
            raise RuntimeError(f"the screen service does not answer ({error}). After a start of the PC it "
                               "can need 40 seconds. Wait, then try again.") from None
        space["conn"], space["io"] = conn, conn.makefile("rw")
    try:
        space["io"].write(json.dumps(msg) + "\n")
        space["io"].flush()
        line = space["io"].readline()
        if not line:
            raise ConnectionError("the t3os-space daemon closed the connection")
    except OSError:
        # The daemon restarted, which deleted this session's screen. Start over
        # with a new one, so the session keeps working.
        drop()
        if msg["op"] != "create" or not retry:
            raise RuntimeError("this session has no screen now. t3os-spaced restarted and "
                               "removed it. Call screen_info for a new screen.")
        return daemon(msg, retry=False)
    reply = json.loads(line)
    if "error" in reply:
        raise RuntimeError(reply["error"])
    return reply


def drop() -> None:
    """Forgets this session's screen and closes its daemon connection."""
    if "conn" in space:
        space["io"].close()
        space["conn"].close()
    space.clear()


def owned() -> bool:
    """Whether the daemon still holds this session's connection, and so its
    screen. A restarted daemon closed it, and may have given the same screen
    number to another session, so the X socket alone proves nothing."""
    try:
        return space["conn"].recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT) != b""
    except BlockingIOError:
        return True  # open, nothing to read
    except OSError:
        return False


def answers(path: str) -> bool:
    """Whether a server listens on this socket. A killed X server leaves the file."""
    with socket.socket(socket.AF_UNIX) as probe:
        probe.settimeout(2)
        try:
            probe.connect(path)
        except OSError:
            return False
    return True


def working_directory() -> str:
    try:
        return os.getcwd()
    except FileNotFoundError:
        if not GUEST:
            raise
        path = os.readlink("/proc/self/cwd").removesuffix(" (deleted)")
        return path if os.path.realpath(path) == path and os.path.isdir(path) else "/"


def display() -> str:
    """This session's display. Creates its space on first use."""
    if SHARED_DISPLAY:
        return SHARED_DISPLAY
    with lock:
        old = space.get("display")
        if old and not owned():
            drop()
        elif old and not answers(f"/tmp/.X11-unix/X{100 + space['n']}"):
            try:
                if GUEST:
                    daemon({"op": "release"})
            finally:
                drop()
        if "display" not in space:
            with open(f"/proc/{os.getppid()}/comm", errors="replace") as f:
                agent = f.read().strip()
            space.update(daemon({"op": "create", "key": session["key"],
                                 "label": f"{agent.capitalize()} · {os.path.basename(working_directory()) or '/'}"}))
            if old:
                notices.append(f"Your old screen is gone. You now have a new empty screen, "
                               f"DISPLAY={space['display']}. Start your apps again on "
                               f"DISPLAY={space['display']}.")
        return space["display"]


def current() -> dict:
    """A copy of this session's screen state, creating the screen if needed."""
    display()
    with lock:
        return dict(space)


def told(text: str = "ok") -> str:
    """A tool's reply, plus any notice the agent has not seen yet."""
    with lock:
        extra = notices[:]
        notices.clear()
    return "\n".join([text, *extra])


def screen_env(d: str) -> dict:
    env = {**os.environ, "DISPLAY": d}
    if GUEST:
        with lock:
            if space.get("display") != d:
                raise RuntimeError("Screen changed. Call screen_info again.")
            env["XAUTHORITY"] = space["authority"]
    return env


def run(*args: str, timeout: float = 30, env: dict | None = None) -> bytes:
    """Runs a command on this session's screen and returns its stdout."""
    if env is None:
        env = screen_env(display())
    out = subprocess.run(args, env=env, capture_output=True, timeout=timeout)
    if out.returncode != 0:
        raise RuntimeError(out.stderr.decode(errors="replace").strip() or f"{args[0]} failed")
    if len(args) > 1 and args[1] == "key" and b"No such key name" in out.stderr:
        warnings = dict.fromkeys(out.stderr.decode(errors="replace").splitlines())
        raise RuntimeError(told("\n".join(warnings) + "\nOther keys may have been pressed."))
    return out.stdout


def spawn(args: list[str]) -> str:
    """Starts a GUI program on this session's screen without waiting for it,
    in the session's working directory. In a space the daemon starts it inside
    the space's slice as a systemd unit; returns the unit name, or "" when the
    screen is shared."""
    if SHARED_DISPLAY:
        subprocess.Popen(args, env={**os.environ, "DISPLAY": SHARED_DISPLAY}, start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return ""
    display()
    with lock:
        unit = f"t3os-space-{space['n']}-{uuid.uuid4().hex[:8]}.service"
        daemon({"op": "run", "argv": args, "cwd": working_directory(), "unit": unit})
    return unit


def xprop(d: str, *args: str) -> str | None:
    out = subprocess.run(["xprop", *args], env=screen_env(d), capture_output=True,
                         text=True, timeout=10)
    return out.stdout if out.returncode == 0 else None


def app_windows(d: str, first_only: bool = False) -> list[str] | None:
    """Top-level app windows on display d as "id x y width height title" lines,
    without the tint2 top bar. None if the window manager is not up yet.
    Windows that close during the scan are skipped. first_only stops at the
    first app window."""
    env = screen_env(d)
    out = xprop(d, "-root", "_NET_CLIENT_LIST")
    if out is None:
        raise RuntimeError(f"cannot read windows on {d}")
    if "window id" not in out:
        return None  # no _NET_CLIENT_LIST yet: openbox is still starting
    rows = []
    for wid in re.findall(r"0x[0-9a-f]+", out.split("#", 1)[1]):
        kind = xprop(d, "-id", wid, "_NET_WM_WINDOW_TYPE")
        if kind is None or "_NET_WM_WINDOW_TYPE_DOCK" in kind:
            continue
        if first_only:
            return [wid]
        name = subprocess.run(["xdotool", "getwindowname", wid], env=env, capture_output=True,
                              text=True, errors="replace", timeout=5)
        geo = subprocess.run(["xwininfo", "-id", wid], env={**env, "LC_ALL": "C"}, capture_output=True,
                             text=True, errors="replace", timeout=5)
        if name.returncode != 0 or geo.returncode != 0:
            continue
        place = re.findall(r"^  (?:Absolute upper-left [XY]|Width|Height): +(-?\d+)$", geo.stdout, re.M)
        if len(place) >= 4:
            rows.append(f"{wid} {' '.join(place[-4:])} {name.stdout.strip()}")
    return rows


# ------------------------------------------------------------------ tools

TOOLS: dict = {}


def tool(fn):
    """Registers fn as an MCP tool. Its docstring is the description, and its
    typed parameters are the input schema."""
    types = {int: "integer", float: "number", str: "string"}
    params = inspect.signature(fn).parameters.values()
    TOOLS[fn.__name__] = (fn, {
        "name": fn.__name__,
        "description": inspect.cleandoc(fn.__doc__ or ""),
        "inputSchema": {"type": "object",
                        "properties": {p.name: {"type": types[p.annotation]} for p in params},
                        "required": [p.name for p in params if p.default is inspect.Parameter.empty]},
    })
    return fn


def check_screen(d: str, kind: str) -> None:
    try:
        probe = subprocess.run(["xdpyinfo", "-display", d], env=screen_env(d), capture_output=True, timeout=2)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"{kind.capitalize()} screen {d} did not answer X11 within 2 seconds.") from None
    if probe.returncode:
        raise RuntimeError(f"Cannot connect to {kind} screen {d}.")


@tool
def screen_info() -> str:
    """Get the screen for this session. Call this before you start a GUI app.
    It returns DISPLAY and how a person can watch the screen. The reply also
    tells you how shell commands reach this screen."""
    if SHARED_DISPLAY:
        check_screen(SHARED_DISPLAY, "shared")
        return f"Shared screen DISPLAY={SHARED_DISPLAY}."
    s = current()
    d = s["display"]
    check_screen(d, "private")
    if GUEST:
        target = "M4" if os.path.isfile(os.path.join(GUEST, "M4")) else "guest"
        return told(f"Private {target} screen {s['n']}, DISPLAY={d}. The shell hook sets DISPLAY and "
                    "XAUTHORITY together. If either is missing, use launch. Use screenshot to view it. "
                    "This screen has no network listener and closes with the session.")
    host = os.uname().nodename
    shell = f'Run `echo "$DISPLAY"` in the next shell. If it differs, prefix GUI commands with DISPLAY={d}.'
    return told(f"Private screen: space {s['n']}, DISPLAY={d}. {shell} To watch: vnc://{host}:{s['port']} "
                f"on the tailnet (without one, SSH tunnel to port {s['port']}), or t3os on the "
                f"main screen. The screen stops when this session ends.")


@tool
def screenshot():
    """Take a screenshot of the full screen (1440x900). Other tools use the
    pixel coordinates of this image. The bar at the bottom names the open
    windows. The one with a pink line gets the keys that you type."""
    before = current() if GUEST else None
    image = Image(run("import", "-window", "root", "png:-"))
    if SHARED_DISPLAY:
        return image
    d = before["display"] if before else display()
    hint = ""
    try:
        if not app_windows(d, first_only=True):
            hint = (f"No app windows on this screen ({d}) yet. "
                    f"Check that the app started with DISPLAY={d}.")
    except Exception:  # the hint is optional; never fail the screenshot
        pass
    if before and current() != before:
        raise RuntimeError(told("Screen replaced during capture. Take a new screenshot."))
    note = told(hint).strip()
    return [image, note] if note else image


def key_batches(text: str, limit: int):
    start, names = 0, {}
    for index, char in enumerate(text):
        if char <= "\x9f" or char in names:
            continue
        if len(names) == limit:
            yield text[start:index], names.values()
            start, names = index, {}
        names[char] = f"U{ord(char):04X}"
    yield text[start:], names.values()


def type_keys(text: str, command, shared: bool) -> None:
    def type_part(part):
        command("xdotool", "type", "--delay", "12", "--", part, timeout=30 + len(part) / 30)

    if shared or text.isascii():
        type_part(text)
        return

    spare = re.findall(r"^keycode +(\d+) =[ \t]*$", command("xmodmap", "-pke").decode(), re.M)
    if not spare:
        raise RuntimeError("This screen has no spare keys for characters outside ASCII.")

    def set_keys(names, restore=False):
        edits = [arg for code, name in zip(spare, names) for arg in ("-e", f"keycode {code} = {name}")]
        command("xmodmap", *edits, restore=restore)

    used = 0
    try:
        for part, names in key_batches(text, len(spare)):
            if names:
                used = max(used, len(names))
                set_keys(names)
                time.sleep(KEYS_WAIT)
            type_part(part)
            time.sleep(KEYS_WAIT)
    finally:
        if used:
            set_keys([""] * used, restore=True)


def keycodes(args, command):
    names = re.compile(r"\b(?:F[0-9]+|KP_(?:Add|Subtract|Multiply|Divide))\b")
    if not any(map(names.search, args)):
        return args
    keymap = command("xmodmap", "-pke").decode()
    codes = {name: code for code, name in re.findall(r"^keycode +(\d+) = ([^\s]+)", keymap, re.M)}
    return tuple(names.sub(lambda m: codes.get(m[0], m[0]), arg) for arg in args)


def send_input(action: str, *args: str, env: dict | None = None) -> str:
    from_cli = env is not None
    with input_lock, ExitStack() as stack:
        if env is None:
            env = screen_env(display())
        if action == "type" and not args[0].isascii():
            env = {**env, "LC_ALL": "C.UTF-8"}
        if GUEST or from_cli:
            cookie = stack.enter_context(open(env["XAUTHORITY"], "rb"))
            try:
                fcntl.flock(cookie, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RuntimeError("Screen input is busy. Try again.") from None
        deadline = time.monotonic() + 15 if from_cli else None

        def command(program, *parts, timeout=30, restore=False):
            if deadline is not None:
                program = "/usr/bin/" + program
                timeout = 2 if restore else deadline - time.monotonic()
                if timeout <= 0:
                    raise RuntimeError("Screen input timed out.")
            return run(program, *parts, env=env, timeout=timeout)

        if action == "type":
            type_keys(args[0], command, shared=bool(SHARED_DISPLAY and not from_cli))
        else:
            if (GUEST or from_cli) and action == "key":
                args = keycodes(args, command)
            command("xdotool", action, *args)
            if (GUEST or from_cli) and "click" in args and action == "mousemove" and args[-1] in BUTTONS.values():
                helper = os.path.join(os.path.dirname(__file__), "wait_button.py")
                try:
                    command("python3", "-IB", helper, args[-1], timeout=15)
                except subprocess.TimeoutExpired:
                    raise RuntimeError("Click did not finish. Check focus before typing.") from None
    return told()


def mouse(x: int, y: int, *args: str) -> str:
    return send_input("mousemove", str(x), str(y), *args)


@tool
def click(x: int, y: int, button: str = "left", count: int = 1) -> str:
    """Move the mouse to (x, y) and click. button: left, middle, or right.
    count: 2 gives a double click."""
    return mouse(x, y, "click", "--repeat", str(count), BUTTONS[button])


@tool
def move(x: int, y: int) -> str:
    """Move the mouse to (x, y) with no click. Use this for hover menus."""
    return mouse(x, y)


@tool
def drag(x1: int, y1: int, x2: int, y2: int) -> str:
    """Drag with the left button from (x1, y1) to (x2, y2)."""
    step = 1 if x2 < 2 else -1
    targets = (x2 + 2 * step, x2 + step, x2) if GUEST else (x2,)
    moves = [part for x in targets for part in ("mousemove", str(x), str(y2), "sleep", "0.02")]
    return mouse(x1, y1, "mousedown", "1", "sleep", "0.02",
                 "mousemove", str((x1 + x2) // 2), str((y1 + y2) // 2), "sleep", "0.02",
                 *moves, "mouseup", "1")


@tool
def type_text(text: str) -> str:
    """Type text into the focused window. In the guest, line breaks press Return and can submit forms."""
    if GUEST:
        text = text.replace("\r\n", "\n").replace("\n", "\r")
    return send_input("type", text)


@tool
def key(keys: str) -> str:
    """Press keys. Use xdotool syntax. Examples: "Return", "ctrl+l", "alt+Tab".
    For keys in order, use "ctrl+a BackSpace"."""
    if not keys.strip():
        raise ValueError("Expected a key or chord.")
    return send_input("key", "--", *keys.split())


@tool
def scroll(x: int, y: int, direction: str = "down", amount: int = 3) -> str:
    """Scroll at (x, y). direction: up, down, left, or right. amount: number of wheel steps."""
    return mouse(x, y, "click", "--repeat", str(amount), SCROLL[direction])


@tool
def windows() -> str:
    """List the app windows on this screen. Each row gives: id, x, y, width, height, title."""
    rows = app_windows(display())
    if rows is None:
        return told("no windows yet. The screen is still starting.")
    return told("\n".join(rows) or "no windows")


@tool
def open_url(url: str) -> str:
    """Open a URL in a new browser window on this screen. PC screens have
    separate Chrome profiles. Guest screens use disposable Chrome or WebKit profiles."""
    if GUEST:
        from guest_browser import engine, web_url
        if not web_url(url):
            raise ValueError("The guest browser accepts only HTTP and HTTPS URLs")
        browser = engine()
        spawn(["/usr/bin/env", "T3OS_BROWSER=" + browser.lower(), f"{GUEST}/bin/t3os-browser", url])
        return told(f"Opened a private {browser} window. Wait for it to load, then take a screenshot.")
    s = {} if SHARED_DISPLAY else current()
    profile = [f"--user-data-dir={os.path.expanduser('~')}/.cache/t3os/spaces/{s['n']}/chrome"] if s else []
    spawn([*CHROME, *profile, "--new-window", url])
    return told("opened. Wait for it to load. Then take a screenshot.")


@tool
def launch(command: str) -> str:
    """Start a GUI program on this screen. Examples: "xterm", an AppImage path,
    "pnpm dev:desktop". It runs in Bash in your working directory.
    This tool does not wait for it. On a private screen, output goes to the
    journal. The reply then names the unit."""
    unit = spawn(["bash", "-c" if GUEST else "-lc", command])
    return told(f"started. Read output with: journalctl --user -u {unit}" if unit else "started")


@tool
def wait(seconds: float = 1.0) -> str:
    """Wait up to 30 seconds. Use this while a page or app loads."""
    time.sleep(min(seconds, 30))
    return told()


# ------------------------------------------------------------------ MCP over stdio

out_lock = threading.Lock()


def send(msg: dict) -> None:
    with out_lock:
        sys.stdout.write(json.dumps(msg) + "\n")
        sys.stdout.flush()


def content(result) -> list[dict]:
    """A tool's return value as MCP content blocks."""
    items = result if isinstance(result, list) else [result]
    return [{"type": "image", "data": base64.b64encode(i.data).decode(), "mimeType": "image/png"}
            if isinstance(i, Image) else {"type": "text", "text": str(i)} for i in items]


def call(rid, params: dict) -> None:
    """Runs one tool call and sends its result. Tool errors go back to the
    agent as an error result, not a protocol error."""
    key = (params.get("_meta") or {}).get("threadId")
    if key and not session["key"]:
        session["key"] = re.sub(r"[^A-Za-z0-9-]", "", str(key))[:64]
    try:
        fn = TOOLS[params["name"]][0]
        result = {"content": content(fn(**(params.get("arguments") or {})))}
    except Exception as e:
        result = {"content": [{"type": "text", "text": f"{type(e).__name__}: {e}"}], "isError": True}
    send({"jsonrpc": "2.0", "id": rid, "result": result})


def serve() -> None:
    """Reads JSON-RPC requests from stdin, one per line. Tool calls run in
    their own threads, so a long wait does not block a screenshot."""
    for line in sys.stdin:
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        rid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
        if rid is None or method is None:
            continue  # a notification, or a reply to us
        if method == "tools/call":
            threading.Thread(target=call, args=(rid, params), daemon=True).start()
            continue
        if method == "initialize":
            result = {"protocolVersion": params.get("protocolVersion", "2025-06-18"),
                      "capabilities": {"tools": {}}, "serverInfo": {"name": "desktop", "version": "1"},
                      "instructions": SHARED.format(d=SHARED_DISPLAY) if SHARED_DISPLAY else SCREENS}
        elif method == "tools/list":
            result = {"tools": [schema for _, schema in TOOLS.values()]}
        elif method == "ping":
            result = {}
        else:
            send({"jsonrpc": "2.0", "id": rid, "error": {"code": -32601, "message": f"no method {method}"}})
            continue
        send({"jsonrpc": "2.0", "id": rid, "result": result})


if __name__ == "__main__":
    serve()
