import hashlib
import os
from pathlib import Path
import platform
import pwd
import re
import stat
import subprocess
import sys

import ubuntu_tools

PACKAGES = """
bash bc bind9-dnsutils binutils bsdextrautils build-essential ca-certificates cargo cloc
curl dbus-user-session dbus-x11 feh ffmpeg file fonts-dejavu-core fonts-dejavu-mono
fonts-liberation2 fonts-noto-color-emoji fonts-noto-core fonts-noto-mono gir1.2-gtk-4.0
gir1.2-webkit-6.0 git golang-go imagemagick libc6 libgcc-s1 libsecret-1-dev libstdc++6 libvulkan1
linux-perf nodejs npm openbox
openssh-client openssl pkg-config python-is-python3 python3 python3-gi python3-pil
python3-pip python3-pyatspi python3-venv python3-xlib rsync rustc sqlite3 strace time
tint2 unzip x11-utils x11-xserver-utils xauth xdg-utils xdotool xterm xvfb xz-utils yt-dlp
zstd
""".split()
AURORA = ("aurora-archive-keyring", "aurora-boot", "aurora-firmware", "aurora-userpages",
          "linux-image-aurora", "update-aura")
GRAPHICS = ("libgl1-mesa-dri", "libegl-mesa0", "mesa-vulkan-drivers")
BOARD = b"apple,j773g"
CHIP = b"apple,t8132"
NATIVE_NAME = "t3os-m4"
KERNEL = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:-rc[0-9]+)?(-[0-9]+-aurora|-aurora[0-9]+)")
PROTECTED = re.compile(
    r"^(?:aurora-|aura$|u-?boot|asahi-|linux-(?:image|modules|headers|firmware|generic|virtual|base)|"
    r"grub|update-aura|shim-|os-prober|alsa-ucm-conf|firmware-|"
    r"dracut|initramfs|flash-kernel|.*mesa|libgbm|libdrm|lvm2|btrfs-progs|cryptsetup|systemd|udev|"
    r"network-manager|netplan|openssh-server|tailscale|snapd|avahi-daemon|sudo$|ufw$|nftables$|"
    r"parted$|gdisk$|mdadm$|wpasupplicant$|wireless-regdb$|networkd-|linux-signed-)"
)


class PlanError(ValueError):
    def __init__(self, reason, message):
        super().__init__(message)
        self.reason = reason


def source_version(path):
    fields = dict(line.split("=", 1) for line in path.read_text().splitlines())
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", fields["version"]) or not re.fullmatch("[0-9a-f]{40}", fields["commit"]):
        raise ValueError("Use an archive of the reviewed T3 OS commit")
    return fields


def dependencies():
    return sorted(PACKAGES + list(ubuntu_tools.plan("arm64")))


def validate_plan(output):
    changes = []
    for line in output.splitlines():
        if line.startswith(("Remv ", "Purg ")) or "DOWNGRADED" in line:
            raise PlanError("removal-or-downgrade", "Package plan contains removals or downgrades")
        if line.startswith("Inst "):
            if len(line.split()) < 3:
                raise PlanError("incomplete-plan", "Incomplete package record")
            name = line.split()[1].partition(":")[0]
            if PROTECTED.search(name):
                raise PlanError("protected-change", f"Refusing a platform package change: {name}")
            if not line.endswith(("[arm64])", "[all])")) and not re.search(r"\[(arm64|all)\]\) \[", line):
                raise PlanError("package-architecture", f"Unexpected package architecture for {name}")
            changes.append(name)
    summary = re.search(r"^(\d+) upgraded, (\d+) newly installed, 0 to remove and \d+ not upgraded\.$", output, re.M)
    if (not summary or sum(map(int, summary.groups())) != len(changes)
            or len(set(changes)) != len(changes) or "not fully installed or removed" in output):
        raise PlanError("incomplete-plan", "Could not verify the complete package simulation")
    return changes


def check_deb(path, expected):
    if (not re.fullmatch("[0-9a-f]{64}", expected) or path.is_symlink() or not path.is_file()
            or not 0 < path.stat().st_size < 16 * 2**20):
        raise ValueError("Expected a regular .deb and its SHA-256")
    with path.open("rb") as data:
        if hashlib.file_digest(data, "sha256").hexdigest() != expected:
            raise ValueError("Package checksum mismatch")
    fields = ubuntu_tools.output("/usr/bin/dpkg-deb", "--field", str(path.resolve()), "Package", "Architecture")
    if set(fields.splitlines()) != {"Package: t3os-m4", "Architecture: arm64"}:
        raise ValueError("Expected the ARM64 T3 OS application package")


def check_install(path, digest):
    check_deb(path, digest)
    command = ["/usr/bin/apt-get", "-s", "--no-remove", "--no-install-recommends",
               "-o", "Dir::Bin::dpkg=/usr/bin/false", "install", str(path.resolve())]
    try:
        result = subprocess.run(command, capture_output=True, text=True, check=True, timeout=90,
                                env={"LC_ALL": "C", "PATH": "/usr/bin:/bin"})
    except subprocess.CalledProcessError as error:
        output = (error.stdout or "") + "\n" + (error.stderr or "")
        if any(mark in output for mark in ("will be REMOVED:", "need to be removed but remove is disabled",
                                           "DOWNGRADED", "\nRemv ", "\nPurg ")):
            raise PlanError("removal-or-downgrade", "APT refused a removal or downgrade") from None
        raise PlanError("apt-resolution", "APT could not resolve the package plan. Check the local indexes.") from None
    changes = validate_plan(result.stdout)
    if NATIVE_NAME not in changes:
        raise PlanError("candidate-not-selected", "The candidate was not selected. Check installed versions.")
    return changes


def identity(machine, arch, os_release, compatible):
    if (machine != "aarch64" or arch != "arm64" or os_release.get("ID") != "ubuntu"
            or os_release.get("VERSION_ID") != "26.04"):
        raise ValueError("Expected Ubuntu 26.04 ARM64")
    ids = compatible.rstrip(b"\0").split(b"\0")
    if not compatible.endswith(b"\0") or ids[0] != BOARD or CHIP not in ids:
        raise ValueError("Expected the base M4 Mac mini (j773g, t8132)")


def check_machine(machine, arch, os_release, compatible, kernel, config, pages, command_line):
    identity(machine, arch, os_release, compatible)
    if not KERNEL.fullmatch(kernel) or len(kernel) > 64:
        raise ValueError("Expected a running Aurora kernel")
    options = set(config.splitlines())
    if not {"CONFIG_ARCH_APPLE=y", "CONFIG_ARM64_16K_PAGES=y"} <= options:
        raise ValueError("Expected a 16 KiB Apple kernel")
    if pages == 4096:
        switches = [arg for arg in command_line.split() if arg.startswith("user4k=")]
        if "CONFIG_ARM64_USER4K_EXPERIMENTAL=y" not in options or switches != ["user4k=on"]:
            raise ValueError("Unconfirmed 4 KiB compatibility mode")
    elif pages != 16384:
        raise ValueError("Unsupported process page size")


def provides(fields):
    return {part.strip().split()[0].partition(":")[0]
            for part in fields.get("Provides", "").split(",") if part.strip()}


def read_packages(text, provided=None):
    packages = {}
    for block in text.split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines() if line[:1].isalpha() and ": " in line)
        if fields.get("Status") != "install ok installed":
            continue
        if fields.get("Architecture") in ("arm64", "all"):
            packages[fields["Package"]] = fields["Version"]
            if provided is not None:
                provided.update(provides(fields))
    return packages


def check_base(packages, kernel):
    required = (*AURORA, *GRAPHICS, "linux-image-" + kernel)
    missing = [p for p in required if p not in packages]
    if missing:
        raise ValueError("Missing Aurora packages: " + ", ".join(missing))
    if packages["linux-image-" + kernel] != packages["aurora-userpages"]:
        raise ValueError("The running kernel and Aurora page support do not match")
    if len({packages[key] for key in GRAPHICS}) != 1:
        raise ValueError("Aurora graphics packages disagree on version")


def native_base(strict=True, require_tools=True, *, progress=None):
    def step(name):
        if progress is not None:
            progress["stage"] = name

    step("linux-arm64")
    if platform.system() != "Linux" or platform.machine() != "aarch64":
        raise ValueError("Run as an ordinary user on Aurora Ubuntu ARM64")
    step("user-account")
    if os.geteuid() == 0:
        raise ValueError("Run as an ordinary user on Aurora Ubuntu ARM64")
    home = Path.home()
    info = pwd.getpwuid(os.geteuid())
    if (home != Path(info.pw_dir) or not re.fullmatch(r"/home/[a-zA-Z0-9][a-zA-Z0-9_.-]*", str(home))
            or home.resolve(strict=True) != home or home.stat().st_uid != os.geteuid()):
        raise ValueError("Unexpected home directory")
    step("physical-machine")
    if subprocess.run(["/usr/bin/systemd-detect-virt", "--quiet"], timeout=5, capture_output=True).returncode != 1:
        raise ValueError("Native activation refuses virtual machines and containers")
    step("ubuntu-and-board")
    facts = (platform.machine(), ubuntu_tools.output("/usr/bin/dpkg", "--print-architecture"),
             platform.freedesktop_os_release(), Path("/sys/firmware/devicetree/base/compatible").read_bytes())
    identity(*facts)
    kernel = platform.release()
    try:
        step("kernel")
        check_machine(*facts, kernel, Path("/boot", "config-" + kernel).read_text(), os.sysconf("SC_PAGE_SIZE"),
                      Path("/proc/cmdline").read_text())
        step("aurora-packages")
        provided = set()
        packages = read_packages(Path("/var/lib/dpkg/status").read_text(), provided)
        check_base(packages, kernel)
        missing = sorted(set(dependencies()) - packages.keys() - provided)
        if progress is not None:
            progress["missing_dependencies"] = len(missing)
        if require_tools and missing:
            raise ValueError("Missing userland packages: " + ", ".join(missing))
    except (ValueError, OSError):
        if strict:
            raise
        print("Platform packages changed. Run t3os-m4 check before updating. Keep active work safe.", file=sys.stderr)
    step("user-session")
    runtime = Path(f"/run/user/{os.getuid()}")
    if (os.environ.get("XDG_RUNTIME_DIR") != str(runtime) or not (runtime / "bus").is_socket()
            or runtime.lstat().st_uid != os.getuid() or runtime.lstat().st_mode & 0o077
            or not stat.S_ISDIR(runtime.lstat().st_mode)):
        raise ValueError("A systemd user session is required")
    return home / ".local/share" / NATIVE_NAME
