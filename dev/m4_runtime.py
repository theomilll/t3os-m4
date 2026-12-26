from contextlib import contextmanager
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tempfile

import guest_artifacts as artifacts
import install_guest
from m4_elf import check_tree
from m4_platform import source_version

SOURCE = Path(__file__).resolve().parents[1]
ID = re.compile("[0-9a-f]{40}")


def source_commit():
    return source_version(SOURCE / "VERSION")["commit"]


def private(path, create=False):
    if not path.is_absolute() or path.resolve() != path:
        raise ValueError("Refusing redirected application storage")
    if create and not path.exists():
        path.mkdir(mode=0o700, parents=True)
    info = path.lstat()
    if not path.is_dir() or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError("Expected a private application directory owned by this user")


def current(base):
    link = base / "current"
    if link.is_symlink():
        target = link.readlink()
        if (target.parent != base / "releases" or not ID.fullmatch(target.name)
                or target.resolve() != target or (target.exists() and not target.is_dir())):
            raise ValueError("Unexpected active release link")
        return target
    if link.exists():
        raise ValueError("Unmanaged path at current")
    return None


def workspace_manager(base, args):
    return [SOURCE / "guest/bin/t3os-workspace", "--manage-m4", base, *args]


@contextmanager
def lock(base, action):
    if action != "prepare" and not base.exists():
        raise ValueError("Run t3os-m4 prepare --fetch-tools first")
    private(base, create=action == "prepare")
    fd = os.open(base, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        writing = action in ("prepare", "use")
        try:
            fcntl.flock(fd, (fcntl.LOCK_EX if writing else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("Close T3 OS sessions or wait for maintenance to finish") from None
        for name in ("state", "releases", "tools", "work"):
            private(base / name, create=action == "prepare")
        if writing:
            active = current(base)
            if active or (base / "state/workspaces.sock").exists():
                result = subprocess.run(workspace_manager(base, ["busy"]), timeout=12,
                                        capture_output=True)
                if result.returncode != 1:
                    raise ValueError("A workspace is running or its state is unknown")
        os.set_inheritable(fd, True)
        yield
    finally:
        os.close(fd)


def verified_tools(root, pins, fetch=False):
    private(root.parent)
    if root != artifacts.ROOT:
        private(root)
    elif root.resolve(strict=True) != root or not root.is_dir() or root.stat().st_uid != os.getuid():
        raise ValueError("Unexpected runtime store")
    targets = {}
    for name, pin in pins.items():
        if fetch:
            signal.alarm(240)
        try:
            targets[name] = artifacts.check_tool(name, pin, fetch, root=root, validate=check_tree)
        finally:
            if fetch:
                signal.alarm(0)
    targets["uvx"] = targets["uv"].with_name("uvx")
    targets["bunx"] = targets["bun"]
    return targets


def tree_hash(directory):
    value = hashlib.sha256()
    for path, (mode, data) in sorted(install_guest.inventory(directory).items()):
        if path == Path("SHA256"):
            continue
        row = [str(path), mode, data.hex() if isinstance(data, bytes) else str(data)]
        value.update(json.dumps(row).encode() + b"\n")
    return value.hexdigest()


def playwright(base, fetch):
    source = SOURCE / "dev/playwright"
    digest = hashlib.sha256((source / "package-lock.json").read_bytes()).hexdigest()
    directory = base / "tools" / ("playwright-" + digest)
    if directory.is_symlink():
        raise ValueError("Refusing a redirected Playwright directory")
    if fetch and not directory.exists():
        with tempfile.TemporaryDirectory(dir=base / "tools") as tmp:
            pending = Path(tmp) / "app"
            shutil.copytree(source, pending)
            env = dict(HOME=tmp, PATH="/usr/bin:/bin", npm_config_userconfig="/dev/null")
            subprocess.run(["/usr/bin/npm", "ci", "--ignore-scripts", "--no-fund", "--no-audit"],
                           cwd=pending, env=env, timeout=150, check=True)
            (pending / "receipt").write_text(tree_hash(pending / "node_modules") + "\n")
            pending.rename(directory)
    if not directory.exists():
        return None
    modules = directory / "node_modules"
    record = directory / "receipt"
    if (modules.is_symlink() or not modules.is_dir() or record.is_symlink() or not record.is_file()
            or record.read_text() != tree_hash(modules) + "\n"):
        raise ValueError("Playwright files differ from the verified installation")
    return modules


def check_playwright(target, base):
    link = target / "node_modules"
    receipt = target / "playwright.sha256"
    if not receipt.exists() and not link.is_symlink():
        return
    path = link.readlink()
    if (path.parent.parent != base / "tools" or path.name != "node_modules"
            or not re.fullmatch("playwright-[a-f0-9]{64}", path.parent.name)
            or path.resolve(strict=True) != path or receipt.read_text() != tree_hash(path) + "\n"):
        raise ValueError("Playwright differs from the prepared release")


def verify_tree(directory):
    private(directory)
    record = directory / "SHA256"
    if (not ID.fullmatch(directory.name) or record.is_symlink() or not record.is_file()
            or record.read_text() != tree_hash(directory) + "\n"
            or (directory / "COMMIT").read_text() != directory.name + "\n"
            or not (directory / "M4").is_file()):
        raise ValueError("Release files changed. Refusing to activate")


def verify_release(base, commit, *, tools=None):
    if not ID.fullmatch(commit):
        raise ValueError("Expected a full commit SHA")
    target = base / "releases" / commit
    verify_tree(target)
    check_playwright(target, base)
    targets = verified_tools(tools or base / "tools", artifacts.plan("arm64", lock=target / "runtimes.json"))
    for name, path in targets.items():
        link = target / "runtime-bin" / name
        if not link.is_symlink() or link.readlink() != path:
            raise ValueError(f"Unexpected runtime link for {name}")
    return target


def select(base, target):
    if target.parent != base / "releases":
        raise ValueError("Expected a managed release")
    verify_tree(target)
    current(base)
    with tempfile.TemporaryDirectory(dir=base) as tmp:
        link = Path(tmp) / "current"
        link.symlink_to(target)
        link.replace(base / "current")


def prepare(base, commit, *, tools=None, fetch=False):
    if not ID.fullmatch(commit):
        raise ValueError("Expected a full commit SHA")
    if shutil.disk_usage(base).free < 5 * 2**30:
        raise ValueError("Need at least 5 GiB free for staging")
    if tools is not None and fetch:
        raise ValueError("Rehearsal uses existing tools only")
    pins = artifacts.plan("arm64")
    targets = verified_tools(tools or base / "tools", pins, fetch)
    final = base / "releases" / commit

    def link(directory):
        artifacts.link_tools(directory, targets, base=base)

    with tempfile.TemporaryDirectory(dir=base) as tmp:
        stage = Path(tmp) / commit
        stage.mkdir(mode=0o700)
        install_guest.stage(stage, commit, base=base, link=link, guide=SOURCE / "native/GUIDE.md")
        (stage / "M4").write_text("ubuntu-minimal\n")
        shutil.copyfile(artifacts.LOCK, stage / "runtimes.json")
        if modules := playwright(base, fetch):
            if modules.resolve(strict=True) != modules or not (modules / ".bin/playwright").resolve(strict=True).is_relative_to(modules):
                raise ValueError("Invalid Playwright command")
            (stage / "node_modules").symlink_to(modules)
            (stage / "playwright.sha256").write_text(tree_hash(modules) + "\n")
        checksum = tree_hash(stage)
        (stage / "SHA256").write_text(checksum + "\n")
        if final.is_symlink() or (final.exists() and not final.is_dir()):
            raise ValueError("Unmanaged release path")
        install_guest.configure_agents(base, guide_source=stage / "GUIDE.md")
        if fetch:
            install_guest.prepare_vite(stage, base)
            vite = base / "state/vite-plus" / pins["vp"]["version"]
            if vite.resolve(strict=True) != vite or not vite.is_dir():
                raise ValueError("Unexpected Vite+ bootstrap directory")
            check_tree(vite)
        if final.exists():
            try:
                verify_tree(final)
                check_playwright(final, base)
                if (stage / "node_modules").is_symlink() != (final / "node_modules").is_symlink():
                    raise ValueError("Playwright selection changed")
            except (ValueError, OSError):
                private(final)
                backup = Path(tempfile.mkdtemp(prefix="recovered-", dir=base)) / commit
                final.rename(backup)
                try:
                    stage.rename(final)
                except BaseException:
                    backup.rename(final)
                    raise
        else:
            stage.rename(final)
        select(base, final)
    return final


def command(base, action, args):
    if action == "workspace" and args and args[0] in ("list", "attach", "close"):
        return workspace_manager(base, args)
    release = current(base)
    if not release:
        raise ValueError("Run t3os-m4 prepare first")
    verify_tree(release)
    binary = release / "bin"
    if action in ("workspace", "screen"):
        return [binary / ("t3os-" + action), *args]
    if action == "desktop":
        args = ["--desktop", *args]
    elif action == "doctor":
        args = ["t3os", "doctor", *args]
    elif action == "mcp":
        args = ["/usr/bin/python3", release / "lib/t3os/desktop_mcp.py"]
    return [binary / "t3os-guest", *args]
