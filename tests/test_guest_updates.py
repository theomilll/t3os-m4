from contextlib import redirect_stdout
from http.client import IncompleteRead
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dev"))
import guest_updates as updates


class UpdateTests(unittest.TestCase):
    def test_new_ubuntu_version_is_news_but_the_installer_stays_strict(self):
        pins = {"jq": ("1.0", "a" * 64)}
        for arch in ("amd64", "arm64"):
            record = f"Package: jq\nVersion: 1.1-1\nArchitecture: {arch}\nSHA256: " + "b" * 64
            self.assertEqual(updates.check_ubuntu(arch, pins, record)["jq"],
                             {"pinned": "1.0", "published": "1.1-1", "matches": False})
            with self.assertRaisesRegex(ValueError, "differs"):
                updates.ubuntu_tools.check_index(arch, pins, record)
            with self.assertRaisesRegex(ValueError, "changed digest"):
                updates.check_ubuntu(arch, pins, record.replace("1.1-1", "1.0"))

    def test_one_index_or_publisher_failure_does_not_hide_other_results(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(Path, "home", return_value=Path(tmp)), \
                patch.object(updates.shutil, "disk_usage", return_value=Mock(free=7 * 2**30)), \
                patch.object(updates, "check_packages", side_effect=[
                    updates.ChangedArtifact("private-name", "jq"), {"ubuntu-arm64": "ok"},
                    updates.tarfile.ReadError("private-name"), ValueError("keyring")]), \
                patch.object(updates, "publisher_pins", return_value={"uv": {}, "t3": {}}), \
                patch.object(updates, "check_publisher", side_effect=[IncompleteRead(b"private-name"), {"matches": True}]), \
                redirect_stdout(io.StringIO()) as stream:
            with self.assertRaisesRegex(ValueError, "ubuntu-amd64, aurora-arm64, chrome-arm64, uv"):
                updates.check_all()
            self.assertEqual(list(Path(tmp).iterdir()), [])
        self.assertNotIn("private-name", stream.getvalue())
        results = [json.loads(line) for line in stream.getvalue().splitlines()]
        self.assertEqual(len(results), 6)
        self.assertEqual(results[0]["ubuntu-amd64"], {"status": "failed", "error": "changed-artifact", "package": "jq"})
        self.assertEqual(results[1], {"ubuntu-arm64": "ok"})
        self.assertEqual(results[-1], {"t3": {"matches": True}})

    def test_uv_uses_a_numeric_tag_for_the_pinned_release(self):
        pin = updates.guest_artifacts.plan("arm64")["uv"]
        asset = {"browser_download_url": pin["url"], "digest": pin["integrity"], "size": pin["bytes"]}
        release = {"tag_name": pin["version"], "assets": [asset], "draft": False, "prerelease": False}
        with patch.object(updates, "metadata", side_effect=[{"tag_name": "9.9.9"}, release]) as query:
            self.assertEqual(updates.check_github(pin), "9.9.9")
            self.assertTrue(query.call_args.args[0].endswith("/tags/" + pin["version"]))

    def test_github_latest_never_replaces_a_pin(self):
        pin = updates.guest_artifacts.plan("arm64")["t3"]
        asset = {"browser_download_url": pin["url"], "digest": pin["integrity"], "size": pin["bytes"]}
        release = {"tag_name": "v" + pin["version"], "assets": [asset], "draft": False, "prerelease": False}
        with patch.object(updates, "metadata", side_effect=[{"tag_name": "v9.9.9"}, release]) as query:
            self.assertEqual(updates.check_github(pin), "9.9.9")
            self.assertTrue(query.call_args.args[0].endswith("/tags/v" + pin["version"]))
        for bad in (dict(asset, digest="changed"), dict(asset, size=0), dict(asset, browser_download_url="other")):
            with patch.object(updates, "metadata", return_value=dict(release, assets=[bad])), self.assertRaises(ValueError):
                updates.check_github(pin)

    def test_codex_checks_the_platform_specific_archive(self):
        pin = updates.guest_artifacts.plan("arm64")["codex"]
        selected = pin["version"] + "-linux-arm64"
        dist = {"tarball": pin["url"], "integrity": pin["integrity"]}
        with patch.object(updates, "metadata", side_effect=[{"version": pin["version"]},
                                                           {"version": selected, "dist": dist}]) as query:
            self.assertEqual(updates.check_npm(pin, "-linux-arm64"), pin["version"])
            self.assertTrue(query.call_args.args[0].endswith("/" + selected))
        with patch.object(updates, "metadata", return_value={"version": pin["version"], "dist": dict(dist, integrity="bad")}):
            with self.assertRaises(ValueError):
                updates.check_npm(pin)

    def test_reject_unexpected_release_labels_and_untrusted_download_hosts(self):
        for value in ("latest", "1.2", "1.2.3-pre", 43, "1.2.3\nmore"):
            with self.assertRaises(ValueError):
                updates.version(value)
        with patch.object(updates, "metadata") as loader:
            for verify in (updates.check_npm, updates.check_github):
                with self.assertRaises(ValueError):
                    verify({"url": "https://example.org/other/-/test.tgz", "version": "1.2.3"})
            loader.assert_not_called()

    def test_amd64_queries_only_ubuntu_and_unknown_target_stops_before_writes(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            with self.assertRaises(ValueError):
                updates.m4_apt.isolated_apt(base, base / "foreign", arch="riscv64")
            self.assertFalse((base / "foreign").exists())
        source = updates.m4_apt.source_definition("ubuntu", "amd64")
        self.assertIn("https://archive.ubuntu.com/ubuntu", source)
        self.assertNotIn("aurora", source)
        with self.assertRaises(ValueError):
            updates.m4_apt.source_definition("aurora", "amd64")

    def test_no_package_download_after_untrusted_index(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(updates.shutil, "copyfile"), \
                patch.object(updates.m4_release, "read_small", return_value=b"YWJj"), \
                patch.object(updates.m4_apt, "signed_index", side_effect=ValueError("bad keyring")), \
                patch.object(updates.m4_apt, "inspect_update") as inspect:
            with self.assertRaisesRegex(ValueError, "keyring"):
                updates.check_packages(Path(tmp), "arm64", "aurora")
            inspect.assert_not_called()

    def test_chrome_checks_the_signed_stable_record_without_updating_the_lock(self):
        original = updates.chrome_pin.LOCK.read_bytes()
        pinned, size, digest = original.decode().split()
        record = (f"Package: google-chrome-stable\nArchitecture: arm64\nVersion: {pinned}\n"
                  f"Filename: pool/main/g/google-chrome-stable/google-chrome-stable_{pinned}_arm64.deb\n"
                  f"Size: {size}\nSHA256: {digest}\n")
        self.assertEqual(updates.check_chrome(lambda *args: record),
                         {"pinned": pinned, "published": pinned, "matches": True, "pin_indexed": True})
        newer = record.replace(pinned, "999.0.0.1-1").replace(digest, "f" * 64)
        self.assertFalse(updates.check_chrome(lambda *args: newer)["matches"])
        self.assertFalse(updates.check_chrome(lambda *args: newer)["pin_indexed"])
        self.assertTrue(updates.check_chrome(Mock(side_effect=[newer, newer + "\n" + record]))["pin_indexed"])
        with self.assertRaisesRegex(ValueError, "digest changed"):
            updates.check_chrome(Mock(side_effect=[newer, newer + "\n" + record.replace(digest, "f" * 64)]))
        for value in (record.replace(size, "1"), record.replace(digest, "f" * 64),
                      record.replace("arm64", "amd64"), record.replace("stable", "beta")):
            with self.assertRaises(ValueError):
                updates.check_chrome(lambda *args: value)
        self.assertEqual(updates.chrome_pin.LOCK.read_bytes(), original)

    def test_installer_and_checker_share_one_strict_chrome_pin(self):
        valid = updates.chrome_pin.LOCK.read_text()
        version, size, digest = valid.split()
        for bad in ("+" + size, "0" + size, "1_000", "268435457", "0"):
            with self.assertRaises(ValueError):
                updates.chrome_pin.parse(f"{version} {bad} {digest}")
        for bad in (valid + "extra\n", valid + "\n", valid + valid, valid.replace(digest, "bad")):
            with self.assertRaises(ValueError):
                updates.chrome_pin.parse(bad)

    def test_publisher_pins_include_playwright_without_mutating_runtime_pins(self):
        pins = updates.publisher_pins()
        tools = updates.guest_artifacts.plan("arm64")
        native = {k for k in pins if k.startswith("vite/")}
        self.assertEqual(len(native), 6)
        self.assertEqual(pins.keys() - tools.keys() - native, {"@playwright/test", "playwright", "playwright-core"})
        for name in tools:
            self.assertEqual(pins[name], tools[name])

    def test_chrome_is_separate_from_platform_repositories(self):
        apt = updates.m4_apt
        self.assertNotIn("chrome", apt.index_sources("arm64", "platform"))
        self.assertEqual(apt.index_sources("arm64", "ubuntu"), ("ubuntu",))
        self.assertEqual(apt.index_sources("arm64", "aurora"), ("aurora",))
        self.assertEqual(apt.index_sources("arm64", "chrome"), ("chrome",))
        with tempfile.TemporaryDirectory() as tmp, patch.object(updates.m4_release, "read_small", return_value=b"bad"):
            work = Path(tmp).resolve()
            with self.assertRaises(ValueError):
                updates.check_packages(work, "amd64", "chrome")
            self.assertFalse(list(work.iterdir()))
            with patch.object(apt.subprocess, "run") as run, self.assertRaisesRegex(ValueError, "chrome keyring"):
                updates.check_packages(work, "arm64", "chrome")
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
