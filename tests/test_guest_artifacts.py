import base64
import hashlib
import io
import json
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dev"))
import guest_artifacts as tools

ARM64 = b"\x7fELF\x02\x01" + bytes(12) + b"\xb7\x00"
X86_64 = ARM64[:-2] + b"\x3e\x00"


def archive(*entries):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in entries:
            member = tarfile.TarInfo(name)
            if data not in (tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.CHRTYPE):
                member.size = len(data)
                tar.addfile(member, io.BytesIO(data))
            else:
                member.type = data
                member.linkname = "../outside"
                tar.addfile(member)
    return buf.getvalue()


class ArtifactPlanTests(unittest.TestCase):
    def test_offline_plan(self):
        command = [sys.executable, "-B", tools.__file__, "plan", "arm64"]
        lines = subprocess.check_output(command, text=True, timeout=5).splitlines()
        self.assertEqual(len(lines), 10)
        self.assertEqual({line.split(":")[0] for line in lines}, tools.TOOLS)
        self.assertEqual(subprocess.check_output([*command, "uv"], text=True, timeout=5).strip(),
                         next(line for line in lines if line.startswith("uv:arm64=")))

    def test_invalid_requests_stop_before_guest_checks(self):
        for args in (["amd64"], ["riscv64"], ["arm64", "unknown"]):
            with self.subTest(args=args), patch.object(sys, "argv", ["artifacts", "install", *args]), \
                    patch.object(tools, "guard") as guard:
                with self.assertRaises(ValueError):
                    tools.main()
                guard.assert_not_called()

    def test_link_requires_one_absolute_directory_and_no_tool_subset(self):
        for args in ([], ["runtime-bin"], ["/tmp/bin", "uv"]):
            with self.subTest(args=args), patch.object(sys, "argv", ["artifacts", "link", "arm64", *args]), \
                    patch.object(tools, "guard") as guard, patch.object(sys, "stderr", io.StringIO()):
                with self.assertRaises(SystemExit):
                    tools.main()
                guard.assert_not_called()

    def test_bad_pins_are_rejected_before_installing_a_subset(self):
        pins = tools.plan("arm64")
        for field, value in (("entry", "../uv"), ("version", "latest"), ("integrity", "sha256:0"),
                             ("url", "http://github.com/uv-0.14.0-linux-arm64.tar.gz"),
                             ("url", pins["uv"]["url"].replace("aarch64", "x86_64")),
                             ("bytes", -1), ("unpacked_limit", None)):
            changed = dict(pins, uv={**pins["uv"], field: value})
            with self.subTest(field=field), patch.object(tools, "LOCK") as lock, self.assertRaises(ValueError):
                lock.read_text.return_value = json.dumps(changed)
                tools.plan("arm64", ["bun"])

    def test_foreign_machine_never_probes_packages(self):
        for os_name, machine in (("Darwin", "arm64"), ("Linux", "x86_64")):
            with patch.object(tools.platform, "system", return_value=os_name), \
                    patch.object(tools.platform, "machine", return_value=machine), \
                    patch.object(subprocess, "check_output") as probe:
                with self.assertRaisesRegex(ValueError, "native Linux"):
                    tools.guard()
                probe.assert_not_called()

    def test_redirects_must_stay_on_the_https_release_host(self):
        redirect = tools.ReleaseRedirect()
        request = tools.urllib.request.Request(tools.plan("arm64")["uv"]["url"])
        for url in ("http://release-assets.githubusercontent.com/x", "https://example.org/x"):
            with self.assertRaisesRegex(ValueError, "redirect"):
                redirect.redirect_request(request, None, 302, "", {}, url)
        allowed = "https://release-assets.githubusercontent.com/x"
        self.assertEqual(redirect.redirect_request(request, None, 302, "", {}, allowed).full_url, allowed)


class ArtifactFixtureTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name).resolve()
        self.root = home / ".local/share/t3os-guest/tools"
        self.space = SimpleNamespace(free=12 * 1024 ** 3)
        for mock in (patch.object(tools, "HOME", home), patch.object(tools, "ROOT", self.root),
                     patch.object(tools.shutil, "disk_usage", return_value=self.space)):
            mock.start()
            self.addCleanup(mock.stop)
        network = patch.object(tools.urllib.request, "build_opener")
        self.open = network.start().return_value.open
        self.addCleanup(network.stop)
        self.pins = tools.plan("arm64")

    def fixture(self, name, *entries):
        data = archive(*entries)
        self.open.return_value = io.BytesIO(data)
        pin = self.pins[name]
        if pin["integrity"].startswith("sha512-"):
            digest = "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode()
        else:
            digest = "sha256:" + hashlib.sha256(data).hexdigest()
        return dict(pin, bytes=len(data), integrity=digest)

    def cli(self, action, *args):
        argv = ["artifacts", action, "arm64", *map(str, args)]
        with patch.object(sys, "argv", argv), patch.object(tools, "guard"), patch.object(tools, "signal"), \
                patch.object(tools, "LOCK") as lock, patch.object(sys, "stdout", io.StringIO()):
            lock.read_text.return_value = json.dumps(self.pins)
            tools.main()

    def package(self, name, data=ARM64):
        entry = Path(self.pins[name]["entry"])
        extras = [("extra", b"data")]
        if name == "codex":
            extras.extend([(str(entry.with_name("codex-code-mode-host")), ARM64),
                           (str(entry.parents[1] / "codex-path/rg"), ARM64)])
        if name == "uv":
            extras.append((str(entry.with_name("uvx")), data))
        self.pins[name] = self.fixture(name, (str(entry), data), *extras)

    def install_all(self, legacy=False):
        for name in self.pins:
            self.package(name)
            if legacy:
                pin = self.pins[name]
                tools.stage(name, pin, self.root / name)
                command = self.root / "bin" / name
                command.parent.mkdir(exist_ok=True)
                command.symlink_to(Path("..") / name / "files" / ("launch" if name == "t3" else pin["entry"]))
            else:
                self.cli("install", name)
        self.assertEqual(self.open.call_count, len(self.pins))
        self.open.reset_mock()

    def staging(self, name):
        directory = self.root.parent / name / "release"
        directory.mkdir(parents=True, mode=0o700)
        return directory / "runtime-bin"

    def assert_commands(self, directory):
        self.assertEqual({p.name for p in directory.iterdir()}, tools.TOOLS | {"uvx", "bunx"})
        self.assertEqual((directory / "uvx").readlink(), (directory / "uv").readlink().with_name("uvx"))
        self.assertEqual((directory / "bunx").readlink(), (directory / "bun").readlink())
        for name in ("uvx", "bunx"):
            self.assertTrue((directory / name).stat().st_mode & 0o100)

    def test_guest_guard_rejects_wrong_user_release_arch_and_redirected_root(self):
        user = SimpleNamespace(pw_name="tester", pw_dir=str(tools.HOME))
        release = {"ID": "ubuntu", "VERSION_ID": "26.04"}
        with patch.object(tools.platform, "system", return_value="Linux"), \
                patch.object(tools.platform, "machine", return_value="aarch64"), \
                patch.object(tools.platform, "freedesktop_os_release", return_value=release, create=True), \
                patch.object(tools.pwd, "getpwuid", return_value=user), patch.object(Path, "home", return_value=tools.HOME), \
                patch.object(subprocess, "check_output", return_value=b"arm64") as arch:
            tools.guard()
            for change in (patch.object(user, "pw_name", "other"), patch.dict(release, VERSION_ID="24.04")):
                with change, self.assertRaisesRegex(ValueError, "tester guest"):
                    tools.guard()
            arch.return_value = b"amd64"
            with self.assertRaisesRegex(ValueError, "tester guest"):
                tools.guard()
            arch.return_value = b"arm64"
            (tools.HOME / ".local").symlink_to(tools.HOME)
            with self.assertRaisesRegex(ValueError, "symlinks"):
                tools.guard()

    def test_every_tool_reruns_offline_and_detects_changes(self):
        self.install_all()
        before = {p: p.lstat().st_mtime_ns for p in self.root.rglob("*")}
        self.cli("install")
        self.cli("verify")
        pending = self.staging("pending")
        self.cli("link", pending)
        final = self.root.parent / "releases/first"
        final.parent.mkdir()
        pending.parent.rename(final)
        commands = final / "runtime-bin"
        self.assert_commands(commands)
        self.assertEqual(commands.stat().st_mode & 0o777, 0o700)
        self.assertEqual(before, {p: p.lstat().st_mtime_ns for p in self.root.rglob("*")})
        self.assertFalse((self.root / "bin").exists())
        for name, pin in self.pins.items():
            with self.subTest(name=name):
                command = commands / name
                target = command.readlink()
                dest = self.root / target.relative_to(self.root).parts[0]
                self.assertRegex(dest.name, rf"^{name}-[a-f0-9]{{64}}$")
                if name == "t3":
                    self.assertEqual(target, dest / "files/launch")
                    self.assertIn(f'{dest}/files/{pin["entry"]} "$@"', command.read_text())
                else:
                    self.assertEqual(target, dest / "files" / pin["entry"])
                    self.assertEqual(command.read_bytes(), ARM64)
                if name == "codex":
                    self.assertEqual(target.with_name("codex-code-mode-host").read_bytes(), ARM64)
                    self.assertEqual((target.parents[1] / "codex-path/rg").read_bytes(), ARM64)
                (dest / "files/extra").write_bytes(b"changed")
                with self.assertRaisesRegex(ValueError, "differs"):
                    self.cli("install", name)
        self.open.assert_not_called()
        self.assertFalse((tools.HOME / ".local/bin").exists())

    def test_legacy_upgrade_and_rollback_keep_each_release_and_shared_links_intact(self):
        self.install_all(legacy=True)
        original = self.pins.copy()
        before = {p: p.lstat().st_mtime_ns for p in self.root.rglob("*")}
        old, new, rollback = [self.staging(name) for name in ("old", "new", "rollback")]
        self.cli("install")
        self.cli("verify")
        self.cli("link", old)
        self.assert_commands(old)
        self.assertEqual({p.name for p in (self.root / "bin").iterdir()}, tools.TOOLS)
        for name in tools.TOOLS:
            self.assertEqual((old / name).readlink(), (self.root / "bin" / name).resolve())
        self.open.assert_not_called()

        pin = original["t3"]
        self.pins["t3"] = dict(pin, version="99.0.0", url=pin["url"].replace(pin["version"], "99.0.0"),
                               entry="new/t3")
        self.package("t3", ARM64 + b"upgrade")
        with self.assertRaisesRegex(ValueError, "Missing installation"):
            self.cli("verify", "t3")
        self.open.assert_not_called()
        self.cli("install", "t3")
        self.open.assert_called_once()
        self.open.reset_mock()
        self.cli("install")
        self.cli("verify")
        self.cli("link", new)
        self.assertNotEqual((old / "t3").readlink(), (new / "t3").readlink())
        self.assertIn('/new/t3 "$@"', (new / "t3").read_text())
        self.assertIn(pin["entry"], (old / "t3").read_text())
        self.assertEqual((new / "uv").readlink(), (old / "uv").readlink())

        self.pins = original
        self.cli("install")
        self.cli("verify")
        self.cli("link", rollback)
        for command in old.iterdir():
            self.assertEqual(command.readlink(), (rollback / command.name).readlink())
        self.assertEqual(before, {p: p.lstat().st_mtime_ns for p in before})
        self.assertIn('/new/t3 "$@"', (new / "t3").read_text())
        self.open.assert_not_called()

    def test_failed_partial_upgrade_never_replaces_or_mixes_commands(self):
        self.install_all()
        old, new, rollback = [self.staging(name) for name in ("old", "new", "rollback")]
        self.cli("link", old)
        original = self.pins.copy()
        for name in ("codex", "bun"):
            self.package(name, ARM64 + b"repacked")
            self.cli("install", name)
        self.package("uv", ARM64 + b"upgrade")
        download = self.open.return_value
        self.open.return_value = io.BytesIO(b"corrupt")
        with self.assertRaisesRegex(ValueError, "Download"):
            self.cli("install", "uv")
        self.open.reset_mock()
        self.cli("verify", "codex")
        with self.assertRaises(ValueError), patch.object(Path, "symlink_to") as symlink:
            self.cli("link", new)
        symlink.assert_not_called()
        self.assertFalse(new.exists())
        self.open.assert_not_called()
        self.open.return_value = download
        self.cli("install")
        self.open.assert_called_once()
        self.open.reset_mock()
        self.cli("link", new)
        self.assert_commands(new)
        self.pins = original
        self.cli("verify")
        self.cli("install")
        self.cli("link", rollback)
        for name in ("codex", "bun", "bunx", "uv", "uvx"):
            with self.subTest(name=name):
                suffix = b"upgrade" if name in ("uv", "uvx") else b"repacked"
                self.assertEqual((new / name).read_bytes(), ARM64 + suffix)
                self.assertEqual((old / name).read_bytes(), ARM64)
                self.assertEqual((rollback / name).readlink(), (old / name).readlink())
        self.open.assert_not_called()

    def test_link_verifies_every_receipt_before_creating_any_link(self):
        self.install_all(legacy=True)
        directory = self.staging("pending")
        (self.root / "vp/files/extra").write_bytes(b"changed")
        with patch.object(Path, "symlink_to") as symlink, self.assertRaisesRegex(ValueError, "differs"):
            self.cli("link", directory)
        symlink.assert_not_called()
        self.assertFalse(directory.exists())
        self.open.assert_not_called()

    def test_link_failure_leaves_no_partial_directory(self):
        self.install_all()
        directory = self.staging("pending")
        original = Path.symlink_to

        def fail_on_second(link, target):
            if link.name == "claude":
                raise OSError("link failed")
            original(link, target)

        with patch.object(Path, "symlink_to", fail_on_second), self.assertRaisesRegex(OSError, "link failed"):
            self.cli("link", directory)
        self.assertEqual(list(directory.parent.iterdir()), [])
        self.cli("link", directory)
        self.assert_commands(directory)

    def test_missing_or_foreign_uvx_never_publishes(self):
        entry = Path(self.pins["uv"]["entry"])
        with self.assertRaisesRegex(FileNotFoundError, "uvx"):
            tools.check_tool("uv", self.fixture("uv", (str(entry), ARM64)), True)
        pin = self.fixture("uv", (str(entry), ARM64), (str(entry.with_name("uvx")), X86_64))
        with self.assertRaisesRegex(ValueError, "ARM64 ELF: uvx"):
            tools.check_tool("uv", pin, True)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_target_validator_runs_before_publication(self):
        self.package("pnpm")
        def refuse(path):
            self.assertTrue((path / "extra").is_file())
            raise ValueError("Wrong page layout")

        with self.assertRaisesRegex(ValueError, "page layout"):
            tools.check_tool("pnpm", self.pins["pnpm"], True, validate=refuse)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_companions_require_verified_executable_arm64_files_before_linking(self):
        self.install_all(legacy=True)
        directory = self.staging("pending")
        for name, command in (("uv", "uvx"), ("bun", "bun")):
            dest = self.root / name
            pin = self.pins[name]
            binary = (dest / "files" / pin["entry"]).with_name(command)
            record = dest / "receipt"
            original = record.read_text()
            with self.subTest(command=command), patch.object(Path, "symlink_to") as symlink:
                binary.write_bytes(ARM64 + b"changed")
                with self.assertRaisesRegex(ValueError, "differs"):
                    self.cli("link", directory)
                binary.write_bytes(X86_64)
                record.write_text(tools.receipt(dest / "files", pin))
                with self.assertRaisesRegex(ValueError, "ARM64 ELF"):
                    self.cli("link", directory)
                binary.write_bytes(ARM64)
                binary.chmod(0o600)
                record.write_text(tools.receipt(dest / "files", pin))
                with self.assertRaisesRegex(ValueError, "executable"):
                    self.cli("verify", name)
                symlink.assert_not_called()
                self.assertFalse(directory.exists())
                binary.chmod(0o700)
                record.write_text(original)
        self.open.assert_not_called()

    def test_corrupt_or_wrong_size_download_never_reaches_unpack(self):
        for change in ({"bytes": 1}, {"bytes": 1024}, {"integrity": "sha256:" + "0" * 64}):
            pin = self.fixture("pnpm", ("pnpm", ARM64))
            with patch.object(tools, "unpack") as unpack, self.assertRaisesRegex(ValueError, "Download"):
                tools.check_tool("pnpm", {**pin, **change}, True)
            unpack.assert_not_called()
            self.assertEqual(list(self.root.iterdir()), [])

    def test_unsafe_archive_members_never_publish(self):
        for entry in (("../outside", ARM64), (str(tools.HOME / "outside"), ARM64), ("link", tarfile.SYMTYPE),
                      ("link", tarfile.LNKTYPE), ("dev", tarfile.CHRTYPE), ("pnpm", ARM64 + b"too large")):
            pin = self.fixture("pnpm", entry)
            with self.subTest(entry=entry), self.assertRaisesRegex(ValueError, "Unsafe or oversized"):
                tools.check_tool("pnpm", dict(pin, unpacked_limit=len(ARM64)), True)
            self.assertEqual(list(self.root.iterdir()), [])
            self.assertFalse((tools.HOME / "outside").exists())

    def test_hardlinks_are_copied_only_from_existing_members_within_budget(self):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            member = tarfile.TarInfo("one")
            member.size = 4
            tar.addfile(member, io.BytesIO(b"test"))
            link = tarfile.TarInfo("two")
            link.type, link.linkname = tarfile.LNKTYPE, "one"
            tar.addfile(link)
        path = tools.HOME / "archive"
        path.write_bytes(buf.getvalue())
        tools.unpack(path, self.root, 8)
        self.assertEqual((self.root / "two").read_bytes(), b"test")
        self.assertFalse((self.root / "one").samefile(self.root / "two"))
        with self.assertRaisesRegex(ValueError, "oversized"):
            tools.unpack(path, tools.HOME / "small", 7)

    def test_fnm_zip_extracts_one_fixed_name(self):
        path = tools.HOME / "tool.zip"
        with zipfile.ZipFile(path, "w") as package:
            package.writestr("fnm", ARM64)
        tools.unpack(path, self.root, 32)
        self.assertEqual((self.root / "fnm").read_bytes(), ARM64)
        with zipfile.ZipFile(path, "a") as package:
            package.writestr("../other", b"")
        with self.assertRaisesRegex(ValueError, "Unexpected"):
            tools.unpack(path, self.root, 32)

    def test_missing_executable_or_foreign_codex_helper_never_publishes(self):
        with self.assertRaises(FileNotFoundError):
            tools.check_tool("pnpm", self.fixture("pnpm", ("other", ARM64)), True)
        exe = Path(self.pins["codex"]["entry"])
        pin = self.fixture("codex", (str(exe), ARM64), (str(exe.with_name("codex-code-mode-host")), ARM64),
                           (str(exe.parents[1] / "codex-path/rg"), X86_64))
        with self.assertRaisesRegex(ValueError, "ARM64 ELF: rg"):
            tools.check_tool("codex", pin, True)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_verify_does_not_repair_a_missing_executable(self):
        pin = self.fixture("pnpm", ("pnpm", ARM64))
        command = tools.check_tool("pnpm", pin, True)
        command.unlink()
        with self.assertRaisesRegex(ValueError, "differs"):
            tools.check_tool("pnpm", pin, False)
        self.assertFalse(command.exists())
        self.open.assert_called_once()

    def test_link_rejects_redirected_public_occupied_and_live_paths(self):
        self.install_all()
        directory = self.staging("pending")
        redirect = self.root.parent / "redirect"
        redirect.symlink_to(directory.parent)
        occupied = self.staging("occupied")
        occupied.mkdir()
        public = self.staging("public")
        public.parent.chmod(0o755)
        dangling = self.staging("dangling")
        dangling.symlink_to(directory)
        file = self.staging("file")
        file.write_text("keep")
        for path in (tools.HOME / "outside", directory.parent / "../bin", redirect / "bin", occupied, public,
                     dangling, file, self.root / "bin", self.root.parent / "releases/bin"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                self.cli("link", path)
        self.assertFalse(directory.exists())
        self.assertEqual(list(occupied.iterdir()), [])
        self.assertEqual(dangling.readlink(), directory)
        self.assertEqual(file.read_text(), "keep")
        self.open.assert_not_called()

    def test_install_rejects_redirected_package_receipt_files_and_executable(self):
        self.package("pnpm")
        self.cli("install", "pnpm")
        self.open.reset_mock()
        dest, = self.root.iterdir()
        for path in (dest, dest / "receipt", dest / "files", dest / "files/pnpm"):
            with self.subTest(path=path):
                original = path.with_name("original")
                path.rename(original)
                path.symlink_to(original)
                with self.assertRaises(ValueError):
                    self.cli("install", "pnpm")
                path.unlink()
                original.rename(path)
        self.open.assert_not_called()

    def test_malformed_legacy_receipt_never_triggers_download(self):
        self.install_all(legacy=True)
        (self.root / "uv/receipt").write_text("corrupt")
        with self.assertRaisesRegex(ValueError, "Invalid receipt"):
            self.cli("install", "uv")
        self.open.assert_not_called()

    def test_legacy_commands_must_match_the_selected_entry(self):
        self.install_all(legacy=True)
        command = self.root / "bin/uv"
        command.unlink()
        command.symlink_to("../uv/files/extra")
        with self.assertRaisesRegex(ValueError, "Unexpected link"):
            self.cli("install", "uv")
        self.pins["t3"]["entry"] = "other/t3"
        with self.assertRaisesRegex(ValueError, "launcher target"):
            self.cli("verify", "t3")
        self.open.assert_not_called()

    def test_low_space_and_command_collisions_stop_before_download(self):
        self.space.free = 4 * 1024 ** 3
        with self.assertRaisesRegex(ValueError, "space"):
            tools.check_tool("uv", self.pins["uv"], True)
        self.assertFalse(self.root.exists())
        (self.root / "bin").mkdir(parents=True)
        command = self.root / "bin/uv"
        command.symlink_to("/usr/bin/uv")
        with self.assertRaisesRegex(ValueError, "link"):
            tools.check_tool("uv", self.pins["uv"], True)
        self.open.assert_not_called()


if __name__ == "__main__":
    unittest.main()
