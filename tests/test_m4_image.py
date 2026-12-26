import io
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dev"))
import m4_image as image


class ImageTests(unittest.TestCase):
    def test_replay_all_preference_files_but_never_import_hooks_or_other_sources(self):
        file = SimpleNamespace(size=42, is_file=lambda: True)
        dirs = {"etc/apt": ["apt.conf.d", "preferences"],
                "etc/apt/preferences.d": ["aurora.pref", "01-default", "zz-fixture.pref"],
                "etc/apt/sources.list.d": ["ubuntu.sources", "aurora.sources"]}
        tree = SimpleNamespace(get=lambda key: SimpleNamespace(iterdir=lambda: [(n, file) for n in dirs[key]]))
        self.assertEqual(image.apt_preferences(tree), ["etc/apt/preferences", "etc/apt/preferences.d/01-default",
                                                      "etc/apt/preferences.d/aurora.pref",
                                                      "etc/apt/preferences.d/zz-fixture.pref"])
        for folder, value in (("sources.list.d", "extra.sources"), ("preferences.d", "bad.conf"),
                              ("preferences.d", "../bad.pref")):
            dirs["etc/apt/" + folder].append(value)
            with self.assertRaises(ValueError):
                image.apt_preferences(tree)
            dirs["etc/apt/" + folder].pop()

    def test_boot_menu_must_resolve_the_same_ubuntu_installation(self):
        forward = "set aurora_marker=/grub/aurora-boot-sample\nconfigfile ($root)/grub/grub.cfg"
        menu = ("menuentry Ubuntu {\n linux /vmlinuz-1-aurora root=UUID=fixture ro rootflags=subvol=root user4k=on\n"
                " initrd /initrd.img-1-aurora\n}\n")
        self.assertEqual(image.check_grub(forward, menu * 2, "1-aurora", "sample", "fixture"), 2)
        for source, target in (("vmlinuz-1", "vmlinuz-2"), ("initrd.img-1", "initrd.img-2"),
                               ("subvol=root", "subvol=other"), ("user4k=on", "user4k=on user4k=off"),
                               ("root=UUID=fixture", "root=UUID=other"), ("initrd /", "missing /")):
            with self.subTest(field=source), self.assertRaises(ValueError):
                image.check_grub(forward, menu + menu.replace(source, target), "1-aurora", "sample", "fixture")
        for error in ("marker", "configfile"):
            with self.assertRaises(ValueError):
                image.check_grub(forward.replace(error, "broken"), menu, "1-aurora", "sample", "fixture")

    def test_sparse_copy_preserves_data_and_refuses_low_space(self):
        with tempfile.TemporaryDirectory() as tmp, zipfile.ZipFile(io.BytesIO(), "w") as package:
            work = Path(tmp)
            contents = b"a" * 65536 + bytes(131072)
            package.writestr("root.img", contents)
            with patch.object(image.shutil, "disk_usage") as usage:
                usage.return_value.free = 4 * image.GIB
                with self.assertRaises(ValueError):
                    image.materialize(package, "root.img", work)
                self.assertFalse((work / "root.img").exists())
                usage.return_value.free = 8 * image.GIB
                out = image.materialize(package, "root.img", work)
                self.assertEqual(out.read_bytes(), contents)
                with self.assertRaises(FileExistsError):
                    image.materialize(package, "root.img", work)

    def test_staging_refuses_redirects_and_overwrites(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            for name in ("/outside", "../file", "foo/../file"):
                with self.assertRaises(ValueError):
                    image.save(work, name, b"no")
            image.save(work, "demo", b"keep")
            with self.assertRaises(FileExistsError):
                image.save(work, "demo", b"no")
            self.assertEqual((work / "demo").read_bytes(), b"keep")

    def test_library_links_can_only_name_the_same_versioned_library(self):
        entry = SimpleNamespace(is_symlink=lambda: True, link="libstdc++.so.6.0.35")
        tree = SimpleNamespace(get=lambda path: entry)
        with patch.object(image, "copy_root") as copy:
            stage = Path("/staging")
            result = image.stage_library(tree, stage, "libstdc++.so.6")
            self.assertEqual(result, stage / "usr/lib/aarch64-linux-gnu/libstdc++.so.6.0.35")
            for link in ("../libstdc++.so.6.0.35", "/outside", "libstdc++.so.7.1", "libc.so.6"):
                entry.link = link
                with self.assertRaisesRegex(ValueError, "library target"):
                    image.stage_library(tree, stage, "libstdc++.so.6")
            copy.assert_called_once()


if __name__ == "__main__":
    unittest.main()
