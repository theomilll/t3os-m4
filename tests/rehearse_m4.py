import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def run(*command, timeout=45, **kwargs):
    subprocess.run(command, timeout=timeout, check=True, **kwargs)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def check_kit(directory, package):
    archive = directory / "kit.tar.gz"
    run(sys.executable, "-B", ROOT / "dev/build_m4.py", "--kit", archive, timeout=90)
    kit = directory / "tester"
    kit.mkdir()
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar:
            path = Path(member.name)
            require(path.parent == Path("t3os-m4-test") and member.isreg(), "Unexpected tester kit member")
            with (kit / path.name).open("xb") as output:
                output.write(tar.extractfile(member).read())
    candidate = kit / "t3os-m4.deb"
    require(candidate.read_bytes() == package.read_bytes(), "Kit and standalone package differ")
    for stage in ("physical-machine", "package-integrity"):
        check = subprocess.run([sys.executable, "-IB", kit / "check.py"], capture_output=True, timeout=15)
        result = json.loads(check.stdout)
        require(check.returncode == 1 and result["stage"] == stage and result["status"] == "blocked"
                and result["install_plan"] == "not-checked", "Unexpected tester report")
        candidate.write_bytes(b"damaged")
    print("Tester kit verified. VM and damaged package blocked before installation.", flush=True)


def package(directory):
    packages = [directory / "candidate.deb", directory / "repeat.deb"]
    for path in packages:
        run(sys.executable, "-B", ROOT / "dev/build_m4.py", path, timeout=90)
    require(packages[0].read_bytes() == packages[1].read_bytes(), "Package builds differ")
    check_kit(directory, packages[0])
    run("dpkg-deb", "--control", packages[0], directory / "control")
    require({p.name for p in (directory / "control").iterdir()} == {"control"}, "Unexpected package scripts")
    run("dpkg-deb", "--extract", packages[0], directory / "extracted")
    app = directory / "extracted/usr/lib/t3os-m4"
    command = directory / "extracted/usr/bin/t3os-m4"
    require(command.resolve() == app / "dev/m4", "Invalid launcher")
    before = Path.home() / ".local/share/t3os-m4"
    require(not before.exists() and not before.is_symlink(), "Refuse to test over real user state")
    result = subprocess.run([command, "prepare"], capture_output=True, timeout=10)
    require(result.returncode != 0 and b"refuses virtual machines" in result.stderr and not before.exists(),
            "The virtual machine guard failed")
    print("Repeated build, package contents and virtual machine guard passed", flush=True)
    return app


def rehearse(tmp, base, fresh, tour):
    app = package(tmp)
    sys.path.insert(0, str(app / "dev"))
    import guest_artifacts as tools
    import m4_platform as platform
    import m4_runtime as runtime

    sys.path.insert(1, str(ROOT / "dev"))
    import m4_abi

    require(runtime.SOURCE == app, "Expected the packaged runtime")
    deb = tmp / "candidate.deb"
    digest = hashlib.sha256(deb.read_bytes()).hexdigest()
    status = Path("/var/lib/dpkg/status")
    before = status.read_bytes()
    changes = platform.check_install(deb, digest)
    require(status.read_bytes() == before, "Installed package state changed during simulation")
    print(f"Guest APT simulation passed. Proposed changes: {len(changes)}. Package database unchanged.", flush=True)
    tools.guard()
    commit = runtime.source_commit()
    expected = dict(line.split("=", 1) for line in (ROOT / "VERSION").read_text().splitlines())
    require(commit == expected["commit"], "Stale release")
    store = None if fresh else tools.ROOT
    print("Fresh pinned runtimes and Vite+ initialization" if fresh else
          "Using the guest runtime cache and a copy of its Vite+ version", flush=True)
    with runtime.lock(base, "prepare"):
        snapshot = runtime.prepare(base, commit, tools=store, fetch=fresh)
    marker = base / "work/keep"
    marker.write_text("retained")
    with runtime.lock(base, "prepare"):
        require(runtime.prepare(base, commit, tools=store) == snapshot, "Second install differs")
        require(runtime.verify_release(base, commit, tools=store) == snapshot, "Bad application receipt")
    state = base / "state"
    vite = tools.plan("arm64")["vp"]["version"]
    if not fresh:
        shutil.copytree(tools.ROOT.parent / "state/vite-plus" / vite, state / "vite-plus" / vite, symlinks=True)
    needs, counts = m4_abi.inspect(store or base / "tools", state)
    libdir = Path("/") / m4_abi.LIBDIR
    m4_abi.verify_loader(lambda name: os.readlink("/" + name))
    m4_abi.verify_system(needs, lambda name: (libdir / name).resolve(strict=True))
    print("Guest library checks passed", json.dumps(counts, sort_keys=True), flush=True)
    chrome = Path("/opt/google/chrome/.t3os-sha256").is_file()
    if chrome:
        run(ROOT / "dev/install_chrome.sh", "--verify")
        if not fresh:
            (base / "node_modules").symlink_to(tools.ROOT.parent / "node_modules")
    if fresh:
        require((snapshot / "node_modules").is_symlink(), "Fresh Playwright install missing")
        run(*runtime.command(base, "run", ["playwright", "--version"]))
    with runtime.lock(base, "run"):
        if tour:
            command = runtime.command(base, "run", ["python3", "-B", "tests/record_guest.py"])
            with (ROOT / "m4-tour.mp4").open("xb") as movie:
                run(*command, stdout=movie, timeout=110, env=dict(os.environ, T3OS_BROWSER="webkit"))
            return
        stack = runtime.command(base, "run", ["python3", "-B", "tests/test_guest_stack.py", "-v"])
        run(*stack, timeout=180, env=dict(os.environ, T3OS_LIVE_TEST="1"))
        for engine in (("chrome", "webkit") if chrome else ("webkit",)):
            desktop = runtime.command(base, "run", ["python3", "-B", "tests/test_guest_desktop.py", "-v"])
            run(*desktop, timeout=90, env=dict(os.environ, T3OS_BROWSER=engine, T3OS_SESSION_CAPTURES=str(tmp / engine)))
    fixture = hashlib.sha256(b"synthetic update").hexdigest()[:40]
    with runtime.lock(base, "prepare"):
        other = runtime.prepare(base, fixture, tools=store)
        require(runtime.current(base) == other, "Simulated update did not switch revisions")
    run(*runtime.command(base, "workspace", ["start", "recovery", "sleep", "60"]))
    try:
        (other / "bin/t3os-workspace").write_text("damaged")
        names = subprocess.check_output(runtime.command(base, "workspace", ["list"]), timeout=12)
        require(b"recovery" in names.splitlines(), "Lost a live workspace on active release damage")
        try:
            with runtime.lock(base, "prepare"):
                raise AssertionError("Maintenance was allowed over the running workspace")
        except ValueError as error:
            require("workspace" in str(error), "Wrong reason for refusing maintenance")
    finally:
        run(*runtime.command(base, "workspace", ["close", "recovery"]))
    with runtime.lock(base, "use"):
        runtime.select(base, runtime.verify_release(base, commit, tools=store))
        require(runtime.current(base) == snapshot and marker.read_text() == "retained", "Rollback lost work")
        try:
            runtime.verify_release(base, fixture, tools=store)
        except ValueError:
            pass
        else:
            raise ValueError("Accepted a damaged release")
    with runtime.lock(base, "prepare"):
        (snapshot / "GUIDE.md").write_text("damaged")
    with runtime.lock(base, "prepare"):
        repaired = runtime.prepare(base, commit, tools=store)
        runtime.verify_tree(repaired)
        require(marker.read_text() == "retained", "Repair lost work")
    print("Rehearsal passed, including live workspace protection, rollback and active release repair", flush=True)


def main():
    if (os.geteuid() == 0 or Path.home() != Path("/home/tester") or os.uname().machine != "aarch64"
            or subprocess.check_output(["id", "-un"], timeout=5).strip() != b"tester"):
        sys.exit("Use dev/guest m4-test in the isolated Ubuntu guest")
    run("systemd-detect-virt", "--vm", "--quiet")
    os.umask(0o077)
    os.chdir(ROOT)
    if sys.argv[1:] not in ([], ["--fresh-tools"], ["--tour"]):
        sys.exit("Expected --fresh-tools or --tour")
    fresh = "--fresh-tools" in sys.argv
    min_free = 9 if fresh else 6
    if shutil.disk_usage(Path.home()).free < min_free * 2**30:
        sys.exit(f"Allow at least {min_free} GiB free before rehearsal")
    with tempfile.TemporaryDirectory() as tmp, \
            tempfile.TemporaryDirectory(prefix=".t3os-m4-test-", dir=Path.home() / ".local/share") as app:
        rehearse(Path(tmp), Path(app), fresh, "--tour" in sys.argv)


if __name__ == "__main__":
    main()
