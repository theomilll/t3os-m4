import hashlib
from datetime import datetime, timezone
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile

NEW_GUEST_BYTES = 25_000_000_000 + 22 * 2**30
MANIFEST_HASH = "bf7ba198c142271f4d3abab6692ffcbf2665daa8faca5b442a8fde4d6993d262"
LIMA_URL = "https://github.com/lima-vm/lima/releases/download/v2.3.2/lima-2.3.2-Darwin-arm64.tar.gz"
LIMA_SIZE = 53190364
LIMA_HASH = "40fcf4757d218735382c25ac69b82eb6cff87e85f55eb476352372080d92cf51"
BINARIES = {
    "bin/limactl": "77b724b513c7516d9eb63e5f6b020dedef7b239fac1828dee95e4cda5bfc1a91",
    "share/lima/lima-guestagent.Linux-aarch64.gz": "15dac268e02a94828b9679847e1de98774406ab6edcd4916c4e4b377b23ee43c",
}


class SetupError(ValueError):
    def __init__(self, reason, message):
        super().__init__(message)
        self.reason = reason


def digest(path):
    sha = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            sha.update(chunk)
    return sha.hexdigest()


def local_path(path, directory=False):
    if path.is_symlink() or path.resolve() != path:
        raise ValueError("Refusing redirected project state")
    if path.exists():
        info = path.stat()
        expected = stat.S_ISDIR if directory else stat.S_ISREG
        if not expected(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise ValueError("Expected project state owned by this account without shared write access")


def validate_tools(tools, *, controller_only=False):
    local_path(tools, directory=True)
    for relative, expected in BINARIES.items():
        if controller_only and relative != "bin/limactl":
            continue
        path = tools / relative
        local_path(path)
        if not path.is_file() or digest(path) != expected:
            raise SetupError("lima-version", "Lima differs from the reviewed release. Check the project-local tools.")
    if not os.access(tools / "bin/limactl", os.X_OK):
        raise ValueError("The local Lima command is not executable")


def validate_control(state):
    home = state / "lima"
    for directory in (state, home, home / "t3os", home / "_config"):
        local_path(directory, directory=True)
    for name in ("lima.yaml", "disk"):
        local_path(home / "t3os" / name)
    validate_tools(state / "tools", controller_only=True)


def preflight(root, state, manifest, free, *, creating=False):
    if platform.system() != "Darwin" or platform.machine() != "arm64" or os.geteuid() == 0:
        raise SetupError("unsupported-host", "Use an ordinary account on an Apple Silicon Mac")
    if sys.version_info < (3, 9):
        raise ValueError("Use Python 3.9 or newer")
    if subprocess.check_output(["/usr/sbin/sysctl", "-n", "kern.hv_support"], timeout=5).strip() != b"1":
        raise SetupError("virtualization", "macOS virtualization is unavailable")
    if state.parent != root:
        raise SetupError("checkout", "Use the lead checkout for VM setup")
    if subprocess.run(["git", "check-ignore", "-q", ".local/"], cwd=root).returncode:
        raise ValueError("Git must ignore .local/ before setup")
    for command in (("ls-files", "-z"), ("ls-tree", "-z", "HEAD")):
        if subprocess.run(["git", *command, "--", ".local"], cwd=root, capture_output=True,
                          check=True, timeout=10).stdout:
            raise ValueError("Git must not track local VM state")
    if manifest.is_symlink() or digest(manifest) != MANIFEST_HASH:
        raise SetupError("configuration", "The VM manifest differs from the reviewed configuration")
    home = state / "lima"
    vm = home / "t3os"
    if len(os.fsencode(vm / "ssh.sock.1234567890123456")) >= 104:
        raise SetupError("socket-path", "Lima needs a shorter checkout path for its macOS socket")
    tools = state / "tools"
    for directory in (state, tools, home, vm):
        local_path(directory, directory=True)
    local_path(home / "_config", directory=True)
    for override in ("default.yaml", "override.yaml"):
        path = home / "_config" / override
        if path.exists() or path.is_symlink():
            raise SetupError("configuration", "Custom Lima overrides found. Review project isolation before setup.")
    for name in ("heavy.lock", "sessions.lock", "last-test", "last-verify"):
        local_path(state / name)
    if tools.exists():
        validate_tools(tools)
    if home.exists() and any(p.parent != vm for p in home.glob("*/lima.yaml")):
        raise ValueError("Unexpected second VM in project storage")
    if vm.exists():
        creation = result(state / "last-create")
        if not creating and creation and creation[2] != "passed":
            raise SetupError("incomplete-creation", "Incomplete VM creation. See docs/guest-setup.md before recovery.")
        for path in (vm / "disk", vm / "lima.yaml"):
            local_path(path)
            if not path.is_file() or not path.stat().st_size:
                raise SetupError("incomplete-creation", "Incomplete VM. See docs/guest-setup.md before recovery.")
        if not tools.exists() or digest(vm / "lima.yaml") != MANIFEST_HASH:
            raise SetupError("configuration", "Existing guest settings or tools do not match. Nothing replaced.")
        return "existing"
    if free < NEW_GUEST_BYTES:
        raise SetupError("host-storage", "New setup needs 48.7 GB free including the host reserve")
    return "new"


def extract(archive, destination):
    if archive.is_symlink() or archive.stat().st_size != LIMA_SIZE or digest(archive) != LIMA_HASH:
        raise ValueError("Unexpected Lima download size or checksum")
    destination.mkdir(mode=0o700)
    names = set(BINARIES) | {"share/doc/lima/LICENSE"}
    with tarfile.open(archive, "r:gz") as package:
        for relative in sorted(names):
            try:
                member = package.getmember("./" + relative)
            except KeyError:
                raise ValueError("Incomplete Lima archive") from None
            if not member.isreg() or not 0 < member.size <= 64 * 2**20:
                raise ValueError("Invalid Lima release member")
            target = destination
            for part in Path(relative).parts[:-1]:
                target = target / part
                target.mkdir(mode=0o700, exist_ok=True)
            target = target / Path(relative).name
            with package.extractfile(member) as src, target.open("xb") as out:
                shutil.copyfileobj(src, out, 2**20)
            target.chmod(0o700 if relative == "bin/limactl" else 0o600)
    validate_tools(destination)


def provision(state, manifest, env):
    tools = state / "tools"
    if tools.exists():
        validate_tools(tools)
        return
    with tempfile.TemporaryDirectory(dir=state) as tmp:
        archive = Path(tmp) / "lima.tgz"
        stage = Path(tmp) / "tools"
        subprocess.run(["/usr/bin/curl", "-q", "-fsSL", "--proto", "=https", "--proto-redir", "=https",
                        "--max-time", "240", "--max-filesize", str(LIMA_SIZE), "-o", archive, LIMA_URL],
                       env=env, check=True, timeout=250)
        extract(archive, stage)
        isolated = dict(env, HOME=tmp, LIMA_HOME=str(Path(tmp) / "lima"))
        subprocess.run([stage / "bin/limactl", "--log-level=error", "validate", manifest], env=isolated,
                       check=True, timeout=20)
        if tools.exists() or tools.is_symlink():
            raise ValueError("The tools folder changed during setup")
        stage.rename(tools)


def result(path):
    if not path.exists() and not path.is_symlink():
        return None
    local_path(path)
    with path.open("rb") as file:
        data = file.read(180)
    match = re.fullmatch(rb"([0-9T:.+-]{10,45}) ([0-9a-f]{40}) (passed|failed|incomplete)\n?", data)
    if not match:
        raise ValueError("Invalid local check result")
    return tuple(field.decode() for field in match.groups())


def save_result(path, commit, outcome):
    local_path(path)
    with tempfile.TemporaryDirectory(dir=path.parent) as staging:
        pending = Path(staging) / "result"
        pending.write_text(f"{datetime.now(timezone.utc).isoformat()} {commit} {outcome}\n")
        pending.chmod(0o600)
        pending.replace(path)


def public_result(path, commit):
    try:
        record = result(path)
    except (OSError, ValueError):
        return "unavailable"
    if not record:
        return "not-recorded"
    return record[2] if record[1] == commit else "different-commit"


def export_package(path, contents):
    expected = f"{hashlib.sha256(contents).hexdigest()}  {path.name}\n".encode()
    files = [(path, contents), (path.with_name(path.name + ".sha256"), expected)]
    for dest, data in files:
        local_path(dest)
        if dest.exists() and (dest.stat().st_size != len(data) or dest.read_bytes() != data):
            raise ValueError("Package or checksum conflicts with an existing file. Nothing replaced.")
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        for dest, data in files:
            if not dest.exists():
                pending = Path(tmp) / dest.name
                pending.write_bytes(data)
                pending.chmod(0o600)
                os.link(pending, dest)
