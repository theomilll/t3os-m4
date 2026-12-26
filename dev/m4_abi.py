from collections import defaultdict
import os
from pathlib import Path
import re
import subprocess

import guest_artifacts
import m4_elf
import m4_platform
import vite_native

LOADER = "ld-linux-aarch64.so.1"
LIBDIR = Path("usr/lib/aarch64-linux-gnu")
SYSTEM = {
    "libc6": (LOADER, "libc.so.6", "libdl.so.2", "libm.so.6", "libpthread.so.0",
              "libresolv.so.2", "librt.so.1", "libutil.so.1"),
    "libgcc-s1": ("libgcc_s.so.1",),
    "libstdc++6": ("libstdc++.so.6",),
    "libvulkan1": ("libvulkan.so.1",),
}


def describe(path):
    m4_elf.check_elf(path)
    return subprocess.check_output(["/usr/bin/readelf", "-W", "-l", "-d", "-V", path],
                                   env={"LC_ALL": "C", "PATH": "/usr/bin:/bin"}, text=True, timeout=20)


def version_section(info, kind):
    rows = info.partition(f"Version {kind} section")[2]
    return re.split(r"^Version (?:symbols|needs|definition) section", rows, maxsplit=1, flags=re.M)[0]


def requirements(info):
    names = re.findall(r"\(NEEDED\).*?\[([^\]]+)\]", info)
    if len(names) != info.count("(NEEDED)") or any(not re.fullmatch(r"[\w.+-]+", name) for name in names):
        raise ValueError("Unexpected runtime dependency name")
    needs = {name: set() for name in names}
    if "Requesting program interpreter:" in info:
        if re.findall(r"Requesting program interpreter: (.+?)\]", info) != ["/lib/" + LOADER]:
            raise ValueError("Unexpected AArch64 program interpreter")
        needs.setdefault(LOADER, set())
    library = None
    for line in version_section(info, "needs").splitlines():
        if record := re.search(r"\bFile: (\S+)", line):
            library = record[1]
        if record := re.search(r"\bName: (\S+)", line):
            if library not in needs:
                raise ValueError("Version requirement has no matching library")
            needs[library].add(record[1])
    return needs


def verify_versions(name, info, required):
    if re.findall(r"\(SONAME\).*?\[([^\]]+)\]", info) != [name]:
        raise ValueError(f"Unexpected library identity for {name}")
    definitions = version_section(info, "definition")
    available = set(re.findall(r"\bName: (\S+)", definitions))
    if required - available:
        raise ValueError(f"Missing required ABI versions in {name}")


def scan(directory):
    files = {}
    for path in directory.rglob("*"):
        if path.is_symlink() or not path.is_file():
            continue
        with path.open("rb") as data:
            if data.read(4) == b"\x7fELF":
                files[path] = describe(path)
    if not files:
        raise ValueError("No ARM64 files in a runtime")
    return files


def resolve(files):
    system = defaultdict(set)
    bundled = set()
    for path, info in files.items():
        needs = requirements(info)
        paths = re.findall(r"\((?:RPATH|RUNPATH)\).*?\[([^\]]+)\]", info)
        dirs = [item for row in paths for item in row.split(":")]
        if (len(paths) != info.count("(RPATH)") + info.count("(RUNPATH)")
                or any(not re.fullmatch(r"\$ORIGIN(?:/[\w.+/-]*)?", item) for item in dirs)):
            raise ValueError("Unexpected loader search path")
        if path.parts[-2:] == ("musl_arm64", "koffi.node") and "libc.musl-aarch64.so.1" in needs:
            twin = path.parent.parent / "linux_arm64" / path.name
            if twin not in files or "libc.so.6" not in requirements(files[twin]):
                raise ValueError("Missing glibc build of the Koffi addon")
            continue
        for name, versions in needs.items():
            for item in dirs:
                candidate = Path(os.path.normpath(item.replace("$ORIGIN", str(path.parent)))) / name
                if candidate in files:
                    verify_versions(name, files[candidate], versions)
                    bundled.add(name)
                    break
            else:
                system[name].update(versions)
    return system, bundled


def inspect(store, state):
    pins = guest_artifacts.plan("arm64")
    roots = []
    for name, pin in pins.items():
        executable = guest_artifacts.check_tool(name, pin, False, root=store)
        roots.append(next(path for path in executable.parents if path.name == "files"))
    vite = state / "vite-plus" / pins["vp"]["version"]
    native = vite_native.verify(vite)
    system = defaultdict(set)
    bundled = set()
    count = 0
    for directory in [*roots, vite]:
        files = {path: describe(path) for path in native} if directory == vite else scan(directory)
        count += len(files)
        needs, local = resolve(files)
        bundled.update(local)
        for name, versions in needs.items():
            system[name].update(versions)
    packages = m4_platform.dependencies()
    allowed = {so for package, names in SYSTEM.items() if package in packages for so in names}
    if system.keys() - allowed:
        raise ValueError("Unpackaged system libraries: " + ", ".join(sorted(system.keys() - allowed)))
    return system, {"runtime_elf_files": count - len(native), "vite_elf_files": len(native),
                    "bundled_libraries": len(bundled), "system_libraries": len(system),
                    "required_versions": sum(map(len, system.values()))}


def verify_loader(readlink):
    if (readlink("lib") != "usr/lib" or
            readlink("usr/lib/" + LOADER) != "aarch64-linux-gnu/" + LOADER):
        raise ValueError("Unexpected path to the Ubuntu ARM64 loader")


def verify_system(needs, lookup):
    for name, versions in needs.items():
        info = describe(lookup(name))
        verify_versions(name, info, versions)
