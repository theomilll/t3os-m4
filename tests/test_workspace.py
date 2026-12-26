import contextlib
import fcntl
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
import io
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

path = Path(__file__).resolve().parents[1] / "guest/bin/t3os-workspace"
loader = SourceFileLoader("workspace", str(path))
workspace = module_from_spec(spec_from_loader("workspace", loader))
loader.exec_module(workspace)


def archive(*entries, commit="a" * 40):
    buf = io.BytesIO()
    headers = {"comment": commit} if commit else {}
    with tarfile.open(fileobj=buf, mode="w", pax_headers=headers) as tar:
        for name, kind, data in entries:
            item = tarfile.TarInfo(name)
            item.type = kind
            item.mode = 0o7777 if name.endswith(".sh") else 0o664
            if item.issym() or item.islnk():
                item.linkname = "../escape"
            item.size = len(data)
            tar.addfile(item, io.BytesIO(data))
    return buf.getvalue()


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.home = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.base = self.home / "app"
        self.work = self.base / "work"
        self.socket = self.base / "state/workspaces.sock"
        self.release = self.base / "releases" / ("a" * 40)
        for directory in (self.work, self.socket.parent, self.release / "bin"):
            directory.mkdir(mode=0o700, parents=True)
        (self.base / "current").symlink_to(self.release)
        (self.release / "bin/t3os-guest").touch(mode=0o700)
        stack.enter_context(patch.multiple(workspace, BASE=self.base, HOME=self.home, RUNTIME=self.home,
                                           __file__=str(self.release / "bin/t3os-workspace")))
        stack.enter_context(patch.dict(os.environ, HOME=str(self.home), SSH_AUTH_SOCK="dummy", TMUX="dummy",
                                      GITHUB_TOKEN="dummy", TERM="dumb"))
        stack.enter_context(patch.object(sys, "platform", "linux"))
        stack.enter_context(patch.object(os, "uname", return_value=SimpleNamespace(machine="aarch64")))
        stack.enter_context(patch.object(os, "geteuid", return_value=1001))
        stack.enter_context(patch.object(workspace.pwd, "getpwuid", return_value=SimpleNamespace(pw_name="tester")))
        self.run_tmux = stack.enter_context(patch.object(subprocess, "run"))
        self.run_tmux.return_value = subprocess.CompletedProcess([], 0, "", "")
        self.attach = stack.enter_context(patch.object(os, "execve", return_value=None))
        self.pidfd = stack.enter_context(patch.object(os, "pidfd_open", create=True))
        self.pidfd.side_effect = lambda pid: os.open(self.release / "bin/t3os-guest", os.O_RDONLY)
        self.wait = stack.enter_context(patch.object(workspace.select, "select", return_value=([1], [], [])))
        self.disk = stack.enter_context(patch.object(workspace.shutil, "disk_usage"))
        self.disk.return_value = SimpleNamespace(free=8 * 1024**3)
        self.output = stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        stack.enter_context(contextlib.redirect_stderr(io.StringIO()))

    def load(self, data, name="demo"):
        with patch.object(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(data))):
            workspace.main(["import", name])

    def test_foreign_machine_user_or_unmanaged_release_never_reach_tmux(self):
        for change in (patch.object(sys, "platform", "darwin"),
                       patch.object(os, "uname", return_value=SimpleNamespace(machine="x86_64")),
                       patch.object(os, "geteuid", return_value=0),
                       patch.object(workspace.pwd, "getpwuid", return_value=SimpleNamespace(pw_name="other")),
                       patch.object(workspace, "__file__", str(path))):
            with change, self.assertRaises(ValueError):
                workspace.main(["start", "demo"])
        self.run_tmux.assert_not_called()
        self.assertEqual(list(self.work.iterdir()), [])

    def test_bad_names_and_extra_arguments_stop_before_guest_access(self):
        invalid = ["", "-a", "..", "../x", "a:b", "a.b", "a b", "a;", "a\n", "/tmp", "$1", "a" * 65]
        for args in ([["start", name] for name in invalid] +
                     [["list", "demo"], ["busy", "x"], ["close", "demo", "all"], ["import"], ["attach"]]):
            with self.subTest(args=args), self.assertRaises(SystemExit) as error:
                workspace.main(args)
            self.assertEqual(error.exception.code, 2)
        self.run_tmux.assert_not_called()

    def test_start_keeps_work_inside_private_server_with_fresh_environment(self):
        workspace.main(["start", "alpha-2"])
        project = self.work / "alpha-2"
        call = self.run_tmux.call_args
        self.assertEqual(call.args[0], [
            "/usr/bin/tmux", "-S", str(self.socket), "-f", "/dev/null", "new-session", "-d", "-E",
            "-s", "alpha-2", "-c", str(project), "-e", "T3OS_WORKSPACE=alpha-2",
            str(self.base / "current/bin/t3os-guest"), "bash", "--norc", "-i"])
        self.assertTrue(project.is_dir())
        self.assertEqual(call.kwargs["env"]["TERM"], "xterm-256color")
        self.assertTrue({"TMUX", "SSH_AUTH_SOCK", "GITHUB_TOKEN"}.isdisjoint(call.kwargs["env"]))
        (project / "saved").write_text("keep")
        workspace.main(["start", "alpha-2", "printf", "%s", "$HOME", "two words", ";", "end;", ""])
        self.assertEqual(self.run_tmux.call_args.args[0][-7:],
                         ["printf", "%s", "$HOME", "two words", r"\;", r"end\;", ""])
        self.assertEqual((project / "saved").read_text(), "keep")

    def test_only_registered_sessions_are_listed_and_targeted_by_id(self):
        self.run_tmux.return_value.stdout = "$1 beta\n$2 \n$3 alpha\n"
        workspace.main(["list"])
        self.assertEqual(self.output.getvalue(), "alpha\nbeta\n")
        self.assertEqual(workspace.main(["busy"]), 0)
        workspace.main(["attach", "alpha"])
        self.assertEqual(self.attach.call_args.args[1], [
            "/usr/bin/tmux", "-S", str(self.socket), "-f", "/dev/null", "-N", "attach-session", "-E", "-t", "$3"])
        self.run_tmux.side_effect = [self.run_tmux.return_value, subprocess.CompletedProcess([], 0, "321\n", ""),
                                     self.run_tmux.return_value]
        workspace.main(["close", "beta"])
        self.run_tmux.side_effect = None
        self.assertEqual(self.run_tmux.call_args_list[-2].args[0][-6:],
                         ["list-panes", "-s", "-t", "$1:", "-F", "#{pane_pid}"])
        self.assertEqual(self.run_tmux.call_args.args[0][-3:], ["kill-session", "-t", "$1"])
        self.pidfd.assert_called_once_with(321)
        self.wait.assert_called_once()
        for action in ("attach", "close", "start"):
            with self.subTest(action=action), self.assertRaises(ValueError):
                workspace.main([action, "alpha" if action == "start" else "al"])
            self.assertIn("list-sessions", self.run_tmux.call_args.args[0])
        self.attach.assert_called_once()

    def test_close_waits_for_cleanup_and_never_escalates(self):
        self.wait.return_value = ([], [], [])
        self.run_tmux.side_effect = [subprocess.CompletedProcess([], 0, line, "")
                                     for line in ("$2 demo\n", "421\n422\n", "")]
        with self.assertRaisesRegex(ValueError, "cleanup timed out"):
            workspace.main(["close", "demo"])
        self.assertEqual(self.run_tmux.call_count, 3)
        self.assertEqual(self.run_tmux.call_args.args[0][-3:], ["kill-session", "-t", "$2"])
        self.assertEqual(self.pidfd.call_count, 2)

    def test_operation_in_progress_keeps_guest_busy_and_refuses_a_second_writer(self):
        fd = os.open(self.work, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(workspace.main(["busy"]), 0)
            with self.assertRaisesRegex(ValueError, "in progress"):
                workspace.main(["start", "demo"])
            self.run_tmux.assert_not_called()
        finally:
            os.close(fd)
        self.assertEqual(workspace.main(["busy"]), 1)

    def test_busy_distinguishes_idle_from_a_failed_or_ambiguous_probe(self):
        self.run_tmux.return_value.stdout = "$1 \n"
        self.assertEqual(workspace.main(["busy"]), 0)
        for message in (f"no server running on {self.socket}",
                        f"error connecting to {self.socket} (No such file or directory)"):
            self.run_tmux.return_value = subprocess.CompletedProcess([], 1, "", message + "\n")
            self.assertEqual(workspace.main(["busy"]), 1)
        for result in (subprocess.CompletedProcess([], 1, "", "permission denied"),
                       subprocess.CompletedProcess([], 0, "$1 app\n$2 app\n", ""),
                       subprocess.CompletedProcess([], 0, "oops\n", "")):
            self.run_tmux.return_value = result
            with self.assertRaises(ValueError):
                workspace.main(["busy"])

    def test_import_preserves_executables_without_other_permissions_or_git_metadata(self):
        self.load(archive(("src", tarfile.DIRTYPE, b""), ("src/demo.sh", tarfile.REGTYPE, b"ok\n"),
                          (".gitignore", tarfile.REGTYPE, b"build"), ("a" * 120, tarfile.REGTYPE, b"long")))
        project = self.work / "demo"
        script = project / "src/demo.sh"
        self.assertEqual(script.read_bytes(), b"ok\n")
        self.assertEqual(script.stat().st_mode & 0o7777, 0o700)
        self.assertEqual((project / ".gitignore").stat().st_mode & 0o7777, 0o600)
        self.assertEqual((project / ("a" * 120)).read_bytes(), b"long")
        self.assertFalse((project / ".git").exists())
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.load(archive(("file", tarfile.REGTYPE, b"new")))
        self.assertEqual(script.read_bytes(), b"ok\n")

    def test_import_never_publishes_unsafe_or_private_members(self):
        unsafe = ["../escape", "/escape", "x/../escape", "x\\escape", ".git/config", "src/.GiT/HEAD",
                  ".gitmodules", ".aws/credentials", ".ssh/id_rsa", ".env.local", ".netrc", ".npmrc",
                  "src/credentials.json", ".codex/auth.json", "private.pem", "duplicate"]
        entries = [(name, tarfile.REGTYPE, b"ignored") for name in unsafe]
        entries += [("link", kind, b"") for kind in (tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.CHRTYPE,
                                                     tarfile.BLKTYPE, tarfile.FIFOTYPE)]
        entries += [("file", tarfile.REGTYPE, b"ghp_" + b"x" * 31),
                    ("file", tarfile.REGTYPE, b"-----BEGIN " + b"PRIVATE KEY-----")]
        for entry in entries:
            with self.subTest(name=entry[0], kind=entry[1]), self.assertRaises(ValueError):
                self.load(archive(("duplicate", tarfile.REGTYPE, b"data"), entry))
            self.assertEqual(list(self.work.iterdir()), [])
        self.assertFalse((self.base / "escape").exists())

    def test_truncated_untracked_or_oversized_archive_never_publishes(self):
        file = ("file", tarfile.REGTYPE, b"text")
        data = archive(file)
        for bad in (b"", data[:2048], archive(file, commit=None), archive(file, commit="invalid"), data + b"data"):
            with self.subTest(size=len(bad)), self.assertRaises((ValueError, tarfile.TarError)):
                self.load(bad)
        with patch.object(workspace, "LIMIT", len(data) - 1), self.assertRaisesRegex(ValueError, "exceeds"):
            self.load(data)
        self.disk.return_value.free = 4 * 1024**3
        with self.assertRaisesRegex(ValueError, "4 GiB"):
            self.load(data)
        self.assertEqual(list(self.work.iterdir()), [])

    def test_redirected_paths_and_existing_empty_directory_are_left_alone(self):
        target = self.home / "outside"
        target.mkdir()
        (self.work / "empty").mkdir()
        with self.assertRaisesRegex(ValueError, "already exists"):
            self.load(b"", "empty")
        for redirected in (self.work / "demo", self.socket, self.socket.with_suffix(".sock.lock"), self.work):
            if redirected == self.work:
                self.work.rename(self.base / "previous")
            redirected.symlink_to(target)
            for action in ("start", "import"):
                with self.subTest(path=redirected, action=action), self.assertRaises(ValueError):
                    workspace.main([action, "demo"])
            redirected.unlink()
        self.assertEqual(list(target.iterdir()), [])

    def test_import_loses_race_to_an_existing_directory_without_replacing_it(self):
        project = self.work / "demo"

        def read(limit):
            project.mkdir()
            return archive(("file", tarfile.REGTYPE, b"new"))

        with self.assertRaises(FileExistsError):
            workspace.import_project(project, SimpleNamespace(read=read))
        self.assertEqual(list(project.iterdir()), [])
        self.assertEqual(list(self.work.iterdir()), [project])


if __name__ == "__main__":
    unittest.main()
