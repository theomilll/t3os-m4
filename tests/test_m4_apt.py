import hashlib
import io
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dev"))
import m4_apt as apt


class PackageSimulationTests(unittest.TestCase):
    def test_kernel_staging_never_runs_scripts_or_follows_archived_links(self):
        def package(*names):
            stream = io.BytesIO()
            with tarfile.open(fileobj=stream, mode="w") as archive:
                for name in names:
                    entry = tarfile.TarInfo(name)
                    if name.endswith(".link"):
                        entry.type = tarfile.SYMTYPE
                        entry.linkname = "elsewhere"
                    else:
                        entry.size = 2
                    archive.addfile(entry, io.BytesIO(b"ok"))
            stream.seek(0)
            return stream

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            apt.stage_kernel(package("./boot/config-test", "usr/lib/modules/test/driver.ko",
                                     "usr/lib/modules/test/driver.link", "etc/postinst", "boot/vmlinuz-other"),
                             root, "test")
            files = {str(p.relative_to(root)) for p in root.rglob("*") if p.is_file() or p.is_symlink()}
            self.assertEqual(files, {"boot/config-test", "usr/lib/modules/test/driver.ko"})
            for bad in ("/other", "usr/lib/modules/test/../../outside"):
                with self.assertRaises(ValueError):
                    apt.stage_kernel(package(bad), root, "test")

    def test_install_sums_dependency_metadata_without_the_local_package(self):
        output = ("Inst jq (1.8.1 Ubuntu:26.04 [arm64])\nInst fonts [1] (2 Ubuntu:26.04 [all])\n"
                  "Inst t3os-m4 (1 local-deb [arm64])\n")
        records = ("Package: jq\nArchitecture: arm64\nVersion: 1.8.1\nSize: 20\nInstalled-Size: 2\n\n"
                   "Package: fonts\nArchitecture: all\nVersion: 2\nSize: 40\nInstalled-Size: 7\n")
        self.assertEqual(apt.package_sizes(output, lambda *args: records), (60, 9 * 1024))
        provided = set()
        self.assertEqual(apt.package_sizes(output.replace("Inst jq ", "Inst jq:arm64 "),
                                          lambda *args: records + "Provides: demo (= 1)\n", provided),
                         (60, 9 * 1024))
        self.assertEqual(provided, {"demo"})
        for data in (records.split("\n\n")[0], records.replace("arm64", "amd64"), records.replace("1.8.1", "1")):
            with self.subTest(data=data), self.assertRaises(ValueError):
                apt.package_sizes(output, lambda *args: data)
        with self.assertRaises(ValueError):
            apt.package_sizes("", lambda *args: "")

    def test_apt_configuration_is_confined_and_uses_reviewed_origins(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp).resolve()
            stage = work / "stage"
            keys = stage / "usr/share/keyrings"
            sources = stage / "etc/apt/sources.list.d"
            keys.mkdir(parents=True)
            sources.mkdir(parents=True)
            test_keys = {}
            for name, url in apt.SOURCES.items():
                key, _ = apt.KEYRINGS[name]
                (keys / key).write_bytes(name.encode())
                test_keys[name] = (key, hashlib.sha256(name.encode()).hexdigest())
                suites = "aurora" if name == "aurora" else "resolute resolute-updates resolute-security"
                areas = "main" if name == "aurora" else "main restricted universe"
                (sources / f"{name}.sources").write_text(
                    f"Types: deb\nURIs: {url}\nSuites: {suites}\nComponents: {areas}\nSigned-By: /usr/share/keyrings/{key}\n")
            with self.assertRaisesRegex(ValueError, "keyring"):
                apt.isolated_apt(stage, work / "bad")
            with patch.object(apt, "KEYRINGS", test_keys):
                env = apt.isolated_apt(stage, work / "isolated")
                self.assertEqual(set(env), {"HOME", "APT_CONFIG", "PATH", "LC_ALL"})
                config = Path(env["APT_CONFIG"]).read_text()
                self.assertIn(f'Dir::State::status "{stage}/var/lib/dpkg/status";', config)
                self.assertIn(f'Dir::Etc::preferencesparts "{stage}/etc/apt/preferences.d";', config)
                self.assertIn('Dir::Bin::dpkg "/usr/bin/false";', config)
                self.assertNotIn("Trusted: yes", config)
                with (sources / "ubuntu.sources").open("a") as source:
                    source.write("Trusted: yes\n")
                with self.assertRaisesRegex(ValueError, "sources"):
                    apt.isolated_apt(stage, work / "wrong")


if __name__ == "__main__":
    unittest.main()
