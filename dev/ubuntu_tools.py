import argparse
import csv
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

LOCK = Path(__file__).with_name("ubuntu-tools.lock")
COMMANDS = {"ripgrep": "rg", "fd-find": "fdfind", "git-delta": "delta"}
MACHINES = {"amd64": "x86_64", "arm64": "aarch64"}


def plan(arch):
    if arch not in MACHINES:
        raise ValueError(f"Unsupported Debian architecture: {arch}")
    packages = {}
    with LOCK.open() as file:
        rows = csv.DictReader(file, delimiter=" ")
        if rows.fieldnames != ["package", "version", "amd64", "arm64"]:
            raise ValueError("Invalid package lock header")
        for row in rows:
            if None in row or None in row.values():
                raise ValueError(f"Invalid package lock line {rows.line_num}")
            name, version, digest = row["package"], row["version"], row[arch]
            if not re.fullmatch(r"[a-z0-9][a-z0-9+.-]+", name) or not re.fullmatch(r"[0-9][a-zA-Z0-9.+:~-]*", version):
                raise ValueError(f"Invalid package: {name}")
            if name in packages or not re.fullmatch(r"[0-9a-f]{64}", digest or ""):
                raise ValueError(f"Invalid lock entry: {name}")
            packages[name] = (version, digest)
    if not packages:
        raise ValueError("Empty package lock")
    return packages


def index_candidates(arch, metadata):
    candidates = {}
    for block in metadata.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines() if line[:1].isalpha() and ": " in line)
        if fields.get("Architecture") == arch:
            candidates[fields["Package"]] = (fields.get("Version"), fields.get("SHA256"))
    return candidates


def check_index(arch, packages, metadata):
    candidates = index_candidates(arch, metadata)
    for name, expected in packages.items():
        if candidates.get(name) != expected:
            raise ValueError(f"{name}:{arch} version or SHA-256 differs from Ubuntu metadata. Review the lock.")


def output(*cmd):
    return subprocess.check_output(cmd, text=True, timeout=25).strip()


def verify(arch, packages):
    for name, (version, _) in packages.items():
        installed = output("dpkg-query", "-W", "-f=${db:Status-Status} ${Architecture} ${Version}", name)
        if installed != f"installed {arch} {version}":
            raise ValueError(f"Unexpected installed package: {name} {installed}")
        exe = "/usr/bin/" + COMMANDS.get(name, name)
        if exe not in output("dpkg-query", "-L", name).splitlines():
            raise ValueError(f"{name} does not provide {exe}")
        with open(exe, "rb") as file:
            header = file.read(20)
        if header[:6] != b"\x7fELF\x02\x01" or int.from_bytes(header[18:20], "little") != {"amd64": 62, "arm64": 183}[arch]:
            raise ValueError(f"Wrong ELF architecture: {exe}")
        flag = "-V" if name == "tmux" else "--version"
        print(name, arch, output(exe, flag).splitlines()[0])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("plan", "check", "install", "verify"))
    parser.add_argument("arch")
    args = parser.parse_args()
    arch = args.arch
    packages = plan(arch)
    specs = [f"{name}:{arch}={version}" for name, (version, _) in packages.items()]
    if args.action == "plan":
        for spec, (_, digest) in zip(specs, packages.values()):
            print(spec, digest)
        return
    if platform.system() != "Linux" or platform.machine() != MACHINES[arch] or output("dpkg", "--print-architecture") != arch:
        raise ValueError(f"Expected native Linux {arch}")
    release = platform.freedesktop_os_release()
    if (release["ID"], release.get("VERSION_ID")) != ("ubuntu", "26.04"):
        raise ValueError("Expected Ubuntu 26.04")
    if args.action == "verify":
        return verify(arch, packages)
    metadata = output("apt-cache", "--no-all-versions", "show", *(f"{n}:{arch}" for n in packages))
    check_index(arch, packages, metadata)
    install = ["apt-get", "install", "--no-remove", "--no-upgrade", "--no-install-recommends", *specs]
    subprocess.run([*install, "-s"], check=True, timeout=45)
    if args.action == "install":
        if output("id", "-un") != "tester" or shutil.disk_usage("/").free < 5 * 2**30:
            raise ValueError("Install requires the disposable tester guest with 5 GiB free")
        subprocess.run(["sudo", "-n", "env", "DEBIAN_FRONTEND=noninteractive", "timeout", "180", *install, "-y", "-qq"], check=True)
        verify(arch, packages)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
