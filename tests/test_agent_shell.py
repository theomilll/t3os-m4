"""Exercise both agent startup paths with a fake space and an X socket."""
import json
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "stick/root"
HOOK = "/usr/local/lib/t3os/agent-shell.sh"


class AgentShellTests(unittest.TestCase):
    def test_headless_shells_and_nested_agents_keep_separate_screens(self):
        with tempfile.TemporaryDirectory() as tmp, socket.socket(socket.AF_UNIX) as first, \
                socket.socket(socket.AF_UNIX) as second:
            base = Path(tmp)
            hook = base / "agent-shell.sh"
            hook.write_text((ROOT / HOOK[1:]).read_text().replace("/tmp/", tmp + "/"))
            spaces = base / "t3os-spaces"
            (spaces / "by-key").mkdir(parents=True)
            (base / ".X11-unix").mkdir()
            for n, name, sock in ((1, "outer", first), (2, "inner", second)):
                sock.bind(str(base / f".X11-unix/X10{n}"))
                (spaces / "by-key" / name).write_text(f":10{n}\n")
                cookie = spaces / f"cookie-{n}"
                cookie.touch()
                (spaces / f"auth-{n}").write_text(f"{cookie}\n")

            report = 'echo "${DISPLAY-unset} ${XAUTHORITY-unset}"'

            def shell(command=report, **env):
                env = {"BASH_ENV": str(hook), "PATH": "/usr/bin:/bin", **env}
                return subprocess.check_output(["bash", "-eu", "-c", command], text=True, timeout=3,
                                               stdin=subprocess.DEVNULL, env=env).splitlines()

            guest = dict(T3OS_GUEST_ROOT="/app", T3OS_SPACES=str(spaces))
            for agent in (dict(T3OS_AGENT="codex", CODEX_THREAD_ID="outer"),
                          dict(T3OS_AGENT="claude", CLAUDE_CODE_SESSION_ID="outer")):
                for target in ({}, guest):
                    env = agent | target
                    with self.subTest(agent=agent["T3OS_AGENT"], guest=bool(target)):
                        outer = f":101 {spaces}/cookie-1" if target else ":101 unset"
                        inner = f":102 {spaces}/cookie-2" if target else ":102 unset"
                        child = f"env -u DISPLAY bash -eu -c '{report}'"
                        nested = f"env -u DISPLAY T3OS_AGENT=codex CODEX_THREAD_ID=inner bash -eu -c '{report}'"
                        self.assertEqual(shell(f"{report}; {child}; {nested}", **env),
                                         [outer, "unset unset", inner])
                        self.assertEqual(shell(DISPLAY=":380", XAUTHORITY="/custom", **env), [":380 /custom"])

            env = guest | dict(CODEX_THREAD_ID="outer")
            self.assertEqual(shell(T3OS_DISPLAY=":99", CODEX_THREAD_ID="outer"), [":99 unset"])
            self.assertEqual(shell(T3OS_DISPLAY=":99", **env), [f":101 {spaces}/cookie-1"])
            (spaces / "auth-1").write_text(f"{spaces}/missing\n")
            self.assertEqual(shell(**env), ["unset unset"])
            (spaces / "auth-1").write_text(f"{hook}\n")
            self.assertEqual(shell(**env), ["unset unset"])
            (spaces / "auth-1").write_text(f"{spaces}/cookie-1\n")
            spaces.rename(base / "real")
            spaces.symlink_to(base / "real")
            self.assertEqual(shell(**env), ["unset unset"])
            self.assertEqual(shell(CODEX_THREAD_ID="outer"), ["unset unset"])

    def test_guest_shell_can_find_playwright_after_environment_filtering(self):
        env = dict(T3OS_SPACES="/tmp/fixture", T3OS_GUEST_ROOT="/app/releases/current",
                   BASH_ENV=str(ROOT / HOOK[1:]), PATH="/usr/bin:/bin")
        result = subprocess.check_output(["bash", "-eu", "-c", 'echo "$NODE_PATH"; echo "$PATH"'],
                                         env=env, text=True, stdin=subprocess.DEVNULL)
        modules, path = result.splitlines()
        self.assertEqual(modules, "/app/node_modules")
        self.assertIn(modules + "/.bin", path.split(":"))

    def test_filtered_guest_shell_restores_tool_paths_only_once(self):
        env = dict(BASH_ENV=str(ROOT / HOOK[1:]), PATH="/usr/bin:/bin")
        command = '. "$BASH_ENV"; printf "%s\\n" "$PATH" "${GOPATH-}" "${GOBIN-}" "${CARGO_HOME-}"'
        def read(**extra):
            return subprocess.check_output(["bash", "-eu", "-c", command], env=env | extra,
                                           stdin=subprocess.DEVNULL, text=True, timeout=3).splitlines()

        self.assertEqual(read(), ["/usr/bin:/bin", "", "", ""])
        for path in ("/usr/bin:/bin", "/app/releases/current/bin:/usr/bin:/bin"):
            paths, go, gobin, cargo = read(T3OS_SPACES="/tmp/fixture", T3OS_GUEST_ROOT="/app/releases/current",
                                          PATH=path)
            self.assertEqual([go, gobin, cargo], ["/app/state/go", "/app/state/go/bin", "/app/state/cargo"])
            for directory in (gobin, cargo + "/bin"):
                self.assertEqual(paths.split(":").count(directory), 1)
                self.assertGreater(paths.split(":").index(directory), paths.split(":").index("/usr/bin"))

    def test_filtered_shell_keeps_the_chrome_wrapper_on_native_and_guest_installs(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            app = base / "releases/test"
            wrapper = app / "chrome-bin/google-chrome"
            wrapper.parent.mkdir(parents=True)
            wrapper.touch(mode=0o700)
            chrome = base / "chrome"
            chrome.touch(mode=0o700)
            hook = base / "hook"
            hook.write_text((ROOT / HOOK[1:]).read_text().replace("/opt/google/chrome", tmp))

            def check():
                env = dict(T3OS_GUEST_ROOT=str(app), T3OS_SPACES=tmp, BASH_ENV=str(hook), PATH=f"{app}/bin:/usr/bin:/bin")
                result = subprocess.check_output(["bash", "-eu", "-c", '. "$BASH_ENV"; echo "$PATH"'],
                                                 env=env, text=True, stdin=subprocess.DEVNULL, timeout=3)
                return result.strip().split(":")

            self.assertNotIn(str(wrapper.parent), check())
            for marker in (app / "M4", base / ".t3os-sha256"):
                marker.touch()
                paths = check()
                self.assertEqual(paths[0], str(wrapper.parent))
                self.assertEqual(paths.count(str(wrapper.parent)), 1)
                marker.unlink()

    def test_shell_follows_screen_without_replacing_user_environment(self):
        settings = json.loads((ROOT / "etc/claude-code/managed-settings.json").read_text())
        self.assertNotIn("CLAUDE_ENV_FILE", settings["env"])
        with tempfile.TemporaryDirectory() as tmp, socket.socket(socket.AF_UNIX) as x:
            base = Path(tmp)
            hook = base / "agent-shell.sh"
            hook.write_text((ROOT / HOOK[1:]).read_text().replace("/tmp/", tmp + "/"))
            mapping = base / "t3os-spaces/by-key/session"
            mapping.parent.mkdir(parents=True)
            sock = base / ".X11-unix/X101"
            sock.parent.mkdir()
            x.bind(str(sock))

            # Claude runs SessionStart with a per-hook file. Test the file alone,
            # without BASH_ENV, alongside a user's own env file.
            session = base / "session-env/session/sessionstart-hook-0.sh"
            session.parent.mkdir(parents=True)
            command = settings["hooks"]["SessionStart"][0]["hooks"][0]["command"]
            subprocess.run(["sh", "-c", command.replace(HOOK, str(hook))],
                           env={"CLAUDE_ENV_FILE": str(session)}, check=True)
            user_env = base / "env.sh"
            user_env.write_text("export PNPM_HOME=mine\n")

            def display(**env):
                # Codex gives its shells /dev/null. Bash skips BASH_ENV on a socket.
                return subprocess.check_output(
                    ["bash", "-eu", "-c", """
                    if [[ -n ${CLAUDE_CODE_SESSION_ID:-} ]]; then
                        . "$CLAUDE_ENV_FILE"
                        . "$SESSION"
                        test "$PNPM_HOME" = mine
                    fi
                    echo "${DISPLAY-unset}"
                    """], text=True, stdin=subprocess.DEVNULL, env={"DISPLAY": ":99", **env}).strip()

            claude = dict(CLAUDE_CODE_SESSION_ID="session", CLAUDE_ENV_FILE=str(user_env), SESSION=str(session))
            codex = dict(CODEX_THREAD_ID="session", BASH_ENV=str(hook))
            for env in (claude, codex):
                self.assertEqual(display(**env), "unset")
                mapping.write_text(":101\n")
                self.assertEqual(display(**env), ":101")
                self.assertEqual(display(DISPLAY=":380", **env), ":380")
                mapping.write_text(":102\n")  # no X socket
                self.assertEqual(display(**env), "unset")
                mapping.unlink()
            self.assertEqual(display(BASH_ENV=str(hook)), ":99")

            # One agent starts the other. Each one gets its own screen, or none before it has one.
            (mapping.parent / "outer").write_text(":101\n")
            sock.with_name("X102").touch()
            for inner in (dict(T3OS_AGENT="codex", CODEX_THREAD_ID="inner", CLAUDE_CODE_SESSION_ID="outer"),
                          dict(T3OS_AGENT="claude", CLAUDE_CODE_SESSION_ID="inner", CODEX_THREAD_ID="outer"),
                          dict(T3OS_AGENT="claude", CLAUDE_CODE_SESSION_ID="inner")):  # Claude in Claude
                env = dict(claude, BASH_ENV=str(hook), T3OS_SCREEN="outer :101", **inner) | inner
                with self.subTest(inner=inner), socket.socket(socket.AF_UNIX) as own:
                    self.assertEqual(display(**env | {"DISPLAY": ":101"}), "unset")
                    self.assertEqual(display(**env | {"DISPLAY": ":380"}), ":380")  # such as xvfb-run
                    sock.with_name("X102").unlink()
                    own.bind(str(sock.with_name("X102")))
                    (mapping.parent / "inner").write_text(":102\n")
                    self.assertEqual(display(**env | {"DISPLAY": ":101"}), ":102")
                    (mapping.parent / "inner").unlink()
