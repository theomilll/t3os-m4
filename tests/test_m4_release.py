import base64
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dev"))
import m4_release as release


def digest(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.data = b"one" + b"two"
        self.record = {
            "deviceIdentifier": release.BOARD, "status": "enabled", "installationProfile": release.PROFILE,
            "evidenceRevision": f"image-build-{release.BUILD}",
            "metadataArtifact": {"fileName": release.METADATA, "sizeBytes": 1000,
                                 "sourceURL": release.RELEASE + release.METADATA},
            "payloadArtifact": {"fileName": release.ARCHIVE, "sizeBytes": len(self.data),
                                "sourceURL": release.RELEASE + release.ARCHIVE,
                                "parts": [{"fileName": f"{release.ARCHIVE}.part{i:02d}",
                                           "sizeBytes": 3, "sha256": digest(block)}
                                          for i, block in enumerate((b"one", b"two"))]},
            "payloadDigest": digest(self.data),
        }
        self.catalog = {"schemaVersion": 5, "channel": "rc", "models": [self.record]}
        self.row = {
            "installation_profile": "ubuntu-minimal", "layout_kind": "ubuntu-btrfs-v1",
            "package": release.ARCHIVE, "next_object": "m1n1/boot.bin",
            "aurora_stage2": {"board_members": {"j773gap": release.STAGE2}},
            "aurora_macho_boot": {"stage1_member": release.MACHO, "confined_members": [release.CONFINED]},
            "partitions": [{"source": "esp", "format": "fat", "copy_firmware": True},
                           {"image": "boot.img", "size": "2B"}, {"image": "root.img", "expand": True, "size": "2B"}],
        }

    def test_real_signature_and_mutations(self):
        with tempfile.TemporaryDirectory() as tmp:
            def openssl(*args):
                return subprocess.check_output(["openssl", *args], cwd=tmp, timeout=5)

            message = json.dumps(self.catalog).encode()
            Path(tmp, "message").write_bytes(message)
            openssl("genpkey", "-algorithm", "ED25519", "-out", "fixture")
            public = openssl("pkey", "-in", "fixture", "-pubout", "-outform", "DER")[-32:]
            signature = openssl("pkeyutl", "-sign", "-inkey", "fixture", "-rawin", "-in", "message")

        def envelope(content, sig):
            return json.dumps({"schema_version": 1, "catalog": base64.b64encode(content).decode(),
                               "signature": base64.b64encode(sig).decode()})

        with patch.object(release, "CATALOG_SHA256", hashlib.sha256(message).hexdigest()):
            with self.assertRaises(ValueError):
                release.select(envelope(message, signature))
            with patch.object(release, "PUBLIC_KEY", public):
                self.assertEqual(release.select(envelope(message, signature)), self.record)
                for body, sig in ((message + b" ", signature), (message, bytes(64)), (message, b"")):
                    with self.assertRaises(ValueError):
                        release.select(envelope(body, sig))

    def test_reject_wrong_board_profile_channel_or_asset_without_network(self):
        for target, key, value in ((self.catalog, "channel", "testing"),
                                   (self.catalog, "models", [self.record, self.record]),
                                   (self.record, "status", "disabled"),
                                   (self.record, "deviceIdentifier", "apple,j773s"),
                                   (self.record, "installationProfile", "ubuntu-gnome"),
                                   (self.record["metadataArtifact"], "sourceURL", "https://example.org/")):
            with self.subTest(key=key), patch.dict(target, {key: value}):
                data = json.dumps(self.catalog).encode()
                with patch.object(release, "CATALOG_SHA256", hashlib.sha256(data).hexdigest()), \
                        patch.object(release, "verify_signature"), self.assertRaises(ValueError):
                    release.select(json.dumps({"schema_version": 1, "catalog": base64.b64encode(data).decode(),
                                               "signature": base64.b64encode(bytes(64)).decode()}))

    def test_board_binding_and_layout(self):
        def check():
            data = json.dumps({"os_list": [self.row]}).encode()
            self.record["metadataDigest"] = digest(data)
            self.record["metadataArtifact"]["sizeBytes"] = len(data)
            return release.metadata(self.record, data)

        self.assertEqual(check(), self.row)
        for obj, key, bad in ((self.row["aurora_stage2"]["board_members"], "j773gap", "boot-j773s.bin"),
                              (self.row["aurora_macho_boot"], "confined_members", []),
                              (self.row["partitions"][0], "copy_firmware", False),
                              (self.row["partitions"][1], "image", "wrong.img"),
                              (self.row, "next_object", "/other"), (self.row, "layout_kind", "fedora")):
            with patch.dict(obj, {key: bad}), self.assertRaises(ValueError):
                check()
        with self.assertRaises(ValueError):
            release.metadata(self.record, b"bad")

    def test_whole_and_part_digests(self):
        release.verify_bytes(io.BytesIO(self.data), self.record)
        for candidate in (self.data + b"!", self.data[:-1], b"onetwo"[::-1], b"onebad"):
            with self.assertRaises(ValueError):
                release.verify_bytes(io.BytesIO(candidate), self.record)
        self.record["payloadDigest"] = digest(b"other")
        with self.assertRaises(ValueError):
            release.verify_bytes(io.BytesIO(self.data), self.record)

    def test_boot_files_are_required_and_no_member_is_extracted(self):
        files = (release.STAGE1, release.MACHO, release.STAGE2, release.CONFINED, "boot.img", "root.img")
        for missing in files + (None,):
            with zipfile.ZipFile(io.BytesIO(), "w") as package:
                for file in files:
                    if file != missing:
                        package.writestr(file, b"ok")
                if missing is None:
                    release.check_members(package, self.row)
                    package.writestr("../escape", b"")
                with self.assertRaises(ValueError):
                    release.check_members(package, self.row)

    def test_local_mode_refuses_large_and_redirected_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp, "input")
            data.write_bytes(b"dummy")
            link = Path(tmp, "redirect")
            link.symlink_to(data)
            with self.assertRaises(ValueError):
                release.read_small(link, "", 10)
            with self.assertRaises(ValueError):
                release.read_small(data, "", 4)
            with self.assertRaises(ValueError):
                release.verify_payload(link, self.record, self.row)


if __name__ == "__main__":
    unittest.main()
