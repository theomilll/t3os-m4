import argparse
import gzip
import hashlib
import io
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile

from m4_platform import dependencies, source_version

ROOT = Path(__file__).resolve().parents[1]
FILES = (
    "LICENSE", "VERSION", "bin/t3os-doctor", "native/GUIDE.md",
    "dev/m4", "dev/m4_report.py", "dev/m4_platform.py", "dev/m4_release.py", "dev/m4_elf.py", "dev/m4_runtime.py",
    "dev/install_guest.py", "dev/guest_artifacts.py", "dev/guest-artifacts.json",
    "dev/vite_native.py", "dev/vite-native.json",
    "dev/playwright/package.json", "dev/playwright/package-lock.json",
    "dev/ubuntu_tools.py", "dev/ubuntu-tools.lock", "guest/bin/t3os-guest",
    "guest/bin/t3os-workspace", "guest/bin/t3os-screen", "guest/lib/t3os/guest_browser.py", "guest/lib/t3os/wait_button.py",
    "stick/root/etc/claude-code/managed-settings.json", "stick/root/etc/xdg/t3os",
    "stick/root/usr/local/bin/t3os", "stick/root/usr/local/bin/t3os-space",
    "stick/root/usr/local/lib/t3os/agent-shell.sh", "stick/root/usr/local/lib/t3os/desktop_mcp.py",
    "stick/root/usr/local/lib/t3os/panel", "stick/root/usr/local/share/t3os",
    "stick/root/usr/local/share/fonts/t3os", "stick/root/usr/local/share/themes/t3os",
)


def package_files():
    for item in FILES:
        source = ROOT / item
        if source.resolve(strict=True) != source:
            raise ValueError("Redirected package input")
        for path in sorted(source.rglob("*")) if source.is_dir() else [source]:
            if path.is_symlink() or not (path.is_dir() or path.is_file()):
                raise ValueError("Invalid package input")
            if path.is_file():
                yield path.relative_to(ROOT)


def build(output):
    if platform.system() != "Linux" or platform.machine() != "aarch64" or not os.geteuid():
        raise ValueError("Build as a regular user in Ubuntu ARM64")
    if output.exists() or output.is_symlink() or not output.name.endswith(".deb"):
        raise ValueError("Choose a new .deb output path")
    version = ROOT / "VERSION"
    data = source_version(version)
    commit = data["commit"]
    if (ROOT / ".git").exists():
        raise ValueError("Build from a git archive of the reviewed commit")
    epoch = int(version.stat().st_mtime)
    revision = f"{data['version']}~m4.{epoch}.{commit[:12]}"
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        stage = Path(tmp) / "stage"
        control = stage / "DEBIAN"
        control.mkdir(parents=True)
        (control / "control").write_text(
            f"Package: t3os-m4\nVersion: {revision}\nArchitecture: arm64\n"
            "Maintainer: T3 OS M4 contributors <maintainers@example.invalid>\n"
            f"Depends: {', '.join(dependencies())}\n"
            "Description: T3 OS agent environment for Aurora Ubuntu on the base M4 Mac mini\n"
            " Experimental user tools. No installer scripts or boot configuration.\n")
        app = stage / "usr/lib/t3os-m4"
        for relative in package_files():
            dest = app / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            src = ROOT / relative
            shutil.copyfile(src, dest)
            dest.chmod(0o755 if src.stat().st_mode & 0o111 else 0o644)
        link = stage / "usr/bin/t3os-m4"
        link.parent.mkdir()
        link.symlink_to("../lib/t3os-m4/dev/m4")
        copyright_file = stage / "usr/share/doc/t3os-m4/copyright"
        copyright_file.parent.mkdir(parents=True)
        shutil.copyfile(ROOT / "LICENSE", copyright_file)
        for path in [stage, *stage.rglob("*")]:
            if not path.is_symlink():
                if path.is_dir():
                    path.chmod(0o755)
                elif not path.stat().st_mode & 0o111:
                    path.chmod(0o644)
                os.utime(path, (epoch, epoch))
        package = Path(tmp) / "release.deb"
        subprocess.run(["dpkg-deb", "--root-owner-group", "--threads-max=2", "-Zxz", "--build", stage, package],
                       env={"PATH": "/usr/bin:/bin", "SOURCE_DATE_EPOCH": str(epoch)}, check=True,
                       timeout=75, stdout=subprocess.DEVNULL)
        os.link(package, output)
    print(f"{revision} arm64 {hashlib.sha256(output.read_bytes()).hexdigest()}")


def build_kit(output):
    if output.exists() or output.is_symlink() or not output.name.endswith(".tar.gz"):
        raise ValueError("Choose a new .tar.gz output path")
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        package = Path(tmp) / "t3os-m4.deb"
        build(package)
        payload = package.read_bytes()
        files = {"t3os-m4.deb": payload,
                 "SHA256SUMS": (hashlib.sha256(payload).hexdigest() + "  t3os-m4.deb\n").encode(),
                 "README.md": (ROOT / "native/TESTING.md").read_bytes(),
                 "check.py": (ROOT / "dev/m4_report.py").read_bytes()}
        for item in ("LICENSE", "VERSION", "dev/m4_platform.py", "dev/ubuntu_tools.py", "dev/ubuntu-tools.lock"):
            files[Path(item).name] = (ROOT / item).read_bytes()
        target = Path(tmp) / "kit"
        with target.open("xb") as raw, gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as compressed, \
                tarfile.open(mode="w|", fileobj=compressed) as tar:
            for name, data in sorted(files.items()):
                info = tarfile.TarInfo("t3os-m4-test/" + name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        os.link(target, output)
    print(f"Tester kit SHA-256 {hashlib.sha256(output.read_bytes()).hexdigest()}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Build the user tools from an exported T3 OS source archive.")
    parser.add_argument("output", type=Path)
    parser.add_argument("--kit", action="store_true", help="include the read-only tester preflight")
    try:
        args = parser.parse_args()
        (build_kit if args.kit else build)(args.output)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
