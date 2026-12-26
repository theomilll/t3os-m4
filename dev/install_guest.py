import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from xml.sax.saxutils import escape

SOURCE = Path(__file__).resolve().parents[1]
OVERLAY = SOURCE / "stick/root"
LOCAL = OVERLAY / "usr/local"
BASE = Path.home() / ".local/share/t3os-guest"
OPENBOX = Path("/etc/xdg/openbox/rc.xml")


def link_runtimes(directory):
    subprocess.run([sys.executable, SOURCE / "dev/guest_artifacts.py", "link", "arm64", directory],
                   check=True, timeout=120)


def stage(target, commit, *, base=None, link=None, guide=None):
    final = (base or BASE) / "current"
    shutil.copytree(SOURCE / "guest/bin", target / "bin")
    for name in ("t3os", "t3os-space"):
        shutil.copy2(LOCAL / "bin" / name, target / "bin")
    shutil.copy2(SOURCE / "bin/t3os-doctor", target / "bin")
    (target / "bin/fd").symlink_to("/usr/bin/fdfind")
    shutil.copytree(SOURCE / "guest/lib/t3os", target / "lib/t3os")
    (target / "bin/t3os-browser").symlink_to("../lib/t3os/guest_browser.py")
    (target / "chrome-bin").mkdir()
    (target / "chrome-bin/google-chrome").symlink_to("../lib/t3os/guest_browser.py")
    for name in ("desktop_mcp.py", "agent-shell.sh", "panel"):
        shutil.copy2(LOCAL / "lib/t3os" / name, target / "lib/t3os")
    for name in ("fonts/t3os", "themes/t3os", "t3os"):
        shutil.copytree(LOCAL / "share" / name, target / "share" / name)
    config = target / "etc/xdg/t3os"
    shutil.copytree(OVERLAY / "etc/xdg/t3os", config)
    (target / "etc/fonts.conf").write_text(
        f'<fontconfig><include>/etc/fonts/fonts.conf</include><dir>{escape(str(final))}/share/fonts/t3os</dir></fontconfig>\n')
    menu = escape(str(final / "etc/xdg/t3os/openbox-menu.xml"))
    rc = OPENBOX.read_text()
    rc = rc.replace("<name>Clearlooks</name>", "<name>t3os</name>").replace("<number>4</number>", "<number>1</number>")
    rc = rc.replace("<file>/var/lib/openbox/debian-menu.xml</file>", "")
    rc = rc.replace("<file>menu.xml</file>", f"<file>{menu}</file>")
    rc = rc.replace("</keyboard>", '<keybind key="W-a"><action name="ShowMenu"><menu>root-menu</menu></action></keybind></keyboard>')
    (config / "openbox-rc.xml").write_text(rc)
    shutil.copy2(guide or SOURCE / "guest/GUIDE.md", target / "GUIDE.md")
    shutil.copy2(SOURCE / "LICENSE", target / "LICENSE")
    (target / "COMMIT").write_text(commit + "\n")
    (link or link_runtimes)(target / "runtime-bin")


def configure_agents(base=None, guide_source=None):
    state = (base or BASE) / "state"
    current = (base or BASE) / "current"
    for folder in ("claude", "codex", "t3", "vite-plus", "go/bin", "cargo/bin"):
        directory = state / folder
        if directory.resolve() != directory:
            raise ValueError("Refusing a redirected state directory")
        directory.mkdir(parents=True, exist_ok=True)
    hook = str(current / "lib/t3os/agent-shell.sh")
    desktop = str(current / "lib/t3os/desktop_mcp.py")
    codex = f"""[mcp_servers.desktop]
command = "/usr/bin/python3"
args = ["-B", {json.dumps(desktop)}]
env_vars = ["T3OS_SPACES", "T3OS_GUEST_ROOT", "XDG_RUNTIME_DIR", "T3OS_BROWSER"]

[features]
shell_snapshot = false

[shell_environment_policy.set]
T3OS_AGENT = "codex"
BASH_ENV = {json.dumps(hook)}
"""
    claude = {"mcpServers": {"desktop": {"type": "stdio", "command": "/usr/bin/python3", "args": ["-B", desktop]}}}
    upstream = json.loads((OVERLAY / "etc/claude-code/managed-settings.json").read_text())
    start = next(h for h in upstream["hooks"]["SessionStart"][0]["hooks"] if "CLAUDE_ENV_FILE" in h["command"])
    start["command"] = start["command"].replace("/usr/local/lib/t3os/agent-shell.sh", hook)
    settings = {"env": {"T3OS_AGENT": "claude", "BASH_ENV": hook}, "hooks": {"SessionStart": [{"hooks": [start]}]}}
    for path, content in (("codex/config.toml", codex), ("claude/.claude.json", json.dumps(claude)),
                          ("claude/settings.json", json.dumps(settings))):
        config = state / path
        if config.is_symlink() or (config.exists() and not config.is_file()):
            raise ValueError(f"Unexpected guest config at {path}")
        if config.exists() and path == "codex/config.toml":
            old = codex.replace('"-B", ', '')
            if config.read_text() not in (old, old.replace(', "T3OS_BROWSER"', ''), codex.replace(', "T3OS_BROWSER"', '')):
                continue
        elif config.exists():
            if path != "claude/settings.json":
                continue
            saved = json.loads(config.read_text())
            if saved.get("env") != settings["env"] or "hooks" in saved:
                continue
            content = json.dumps({**saved, "hooks": settings["hooks"]})
        with tempfile.TemporaryDirectory(dir=state) as tmp:
            pending = Path(tmp) / "config"
            pending.write_text(content)
            pending.replace(config)
    for path in ("codex/AGENTS.md", "claude/CLAUDE.md"):
        guide = state / path
        if guide_source is not None:
            if guide.is_symlink() or (guide.exists() and not guide.is_file()):
                raise ValueError("Unexpected provider guide path")
            if not guide.exists():
                with guide.open("xb") as output:
                    output.write(guide_source.read_bytes())
        elif guide.is_symlink():
            if guide.readlink() != current / "GUIDE.md":
                raise ValueError("Unexpected guest guide link")
        elif not guide.exists():
            guide.symlink_to(current / "GUIDE.md")


def inventory(root):
    entries = {}
    for path in root.rglob("*"):
        mode = path.lstat().st_mode
        if stat.S_ISLNK(mode):
            value = path.readlink()
        elif stat.S_ISREG(mode):
            with path.open("rb") as file:
                value = hashlib.file_digest(file, "sha256").digest()
        elif stat.S_ISDIR(mode):
            value = None
        else:
            raise ValueError("Unexpected device or socket in guest release")
        entries[path.relative_to(root)] = (mode, value)
    return entries


def prepare_vite(release, base=None):
    import guest_artifacts
    import vite_native

    env = dict(HOME=str(release.parent), PATH=f"{release}/runtime-bin:/usr/bin:/bin", VP_ENV_FORBIDDEN="1",
               VP_HOME=str((base or BASE) / "state/vite-plus"), VP_SELF_SETUP_NO_MODIFY_PATH="1", GOMAXPROCS="2")
    version = guest_artifacts.plan("arm64")["vp"]["version"]
    directory = Path(env["VP_HOME"]) / version
    if directory.exists() or directory.is_symlink():
        vite_native.verify(directory)
    subprocess.run([release / "runtime-bin/vp", "--version"], env=env, cwd=release.parent,
                   check=True, timeout=180, stdout=subprocess.DEVNULL)
    vite_native.verify(directory)


def deploy(commit, setup=False):
    if not re.fullmatch("[a-f0-9]{40}", commit):
        raise ValueError("Expected a full commit ID")
    releases = BASE / "releases"
    current = BASE / "current"
    work = BASE / "work"
    if any(path.resolve() != path for path in (BASE, releases, work)):
        raise ValueError("Refusing a redirected guest path")
    if current.is_symlink():
        if current.resolve().parent != releases:
            raise ValueError("Guest link points outside managed releases")
    elif current.exists():
        raise ValueError("Refusing to replace an unmanaged guest path")
    releases.mkdir(parents=True, exist_ok=True)
    work.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=BASE) as tmp:
        pending = Path(tmp) / "release"
        pending.mkdir()
        stage(pending, commit)
        expected = inventory(pending)
        final = releases / commit
        if final.exists() or final.is_symlink():
            if final.is_symlink() or not final.is_dir():
                raise ValueError("Invalid guest release directory")
            if inventory(final) != expected:
                final = releases / f"{commit}.{Path(tmp).name}"
                if current.is_symlink() and current.resolve().name.startswith(commit + ".") and inventory(current.resolve()) == expected:
                    final = current.resolve()
        configure_agents()
        if setup:
            prepare_vite(pending)
        if not final.exists():
            pending.rename(final)
        link = Path(tmp) / "current"
        link.symlink_to(final)
        link.replace(current)
    print(f"Installed guest environment {commit}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("commit")
    parser.add_argument("--setup", action="store_true")
    args = parser.parse_args()
    if (platform.system(), platform.machine()) != ("Linux", "aarch64"):
        sys.exit("This environment requires Ubuntu ARM64")
    release = platform.freedesktop_os_release()
    if (release["ID"], release["VERSION_ID"]) != ("ubuntu", "26.04") or \
            subprocess.check_output(["dpkg", "--print-architecture"]).strip() != b"arm64" or \
            subprocess.check_output(["id", "-un"]).strip() != b"tester":
        sys.exit("Use the disposable Ubuntu 26.04 ARM64 tester guest")
    os.umask(0o077)
    deploy(args.commit, args.setup)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        sys.exit(str(error))
