import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile

import m4_boot
import m4_platform

SOURCES = {"ubuntu": "https://ports.ubuntu.com/ubuntu-ports", "aurora": "https://aurorasilicon.org/ubuntu-aurora/testing"}
KEYRINGS = {"ubuntu": ("ubuntu-archive-keyring.gpg", "80a36b0a6de2f69f49d2df75ef473ccde121e9e190b9ea01d20a4f63778d5c31"),
            "chrome": ("google.asc", "54dea5f6c2a26091578cf52a999cebc6b64df478d37ad4dce96376b711e3b27c"),
            "aurora": ("aurora-archive-keyring.gpg", "ac71f17a2804926c1eb72a64ce000b24121c4804ce6c4954a21ade3d93bb71a3")}


def index_sources(arch, channel):
    if (arch == "arm64" and channel in ("chrome", "aurora")) or (arch in ("arm64", "amd64") and channel == "ubuntu"):
        return (channel,)
    if arch in ("arm64", "amd64") and channel == "platform":
        return tuple(SOURCES) if arch == "arm64" else ("ubuntu",)
    raise ValueError("Unsupported package index")


def source_definition(name, arch):
    if name == "chrome" and arch == "arm64":
        return ("Types: deb\nURIs: https://dl.google.com/linux/chrome/deb\nSuites: stable\nComponents: main\n"
                f"Signed-By: /usr/share/keyrings/{KEYRINGS[name][0]}")
    if name not in index_sources(arch, "platform"):
        raise ValueError("Unsupported package index")
    url = SOURCES[name] if arch == "arm64" else "https://archive.ubuntu.com/ubuntu"
    suites, components = (("resolute resolute-updates resolute-security", "main restricted universe")
                          if name == "ubuntu" else ("aurora", "main"))
    return (f"Types: deb\nURIs: {url}\nSuites: {suites}\nComponents: {components}\n"
            f"Signed-By: /usr/share/keyrings/{KEYRINGS[name][0]}")


def isolated_apt(stage, base, *, arch="arm64", channel="platform"):
    sources = index_sources(arch, channel)
    if not all(re.fullmatch(r"/[a-zA-Z0-9_./-]+", str(p)) and p.resolve() == p for p in (stage, base)):
        raise ValueError("Expected direct private staging paths")
    for subdir in ("state/lists/partial", "cache/archives/partial", "empty", "providers", "log"):
        (base / subdir).mkdir(parents=True)
    for name in sources:
        key, digest = KEYRINGS[name]
        keyring = stage / "usr/share/keyrings" / key
        if hashlib.sha256(keyring.read_bytes()).hexdigest() != digest:
            raise ValueError(f"Unrecognized {name} keyring")
        file = name + ".sources"
        source = (stage / "etc/apt/sources.list.d" / file).read_text().replace("http://ports.", "https://ports.")
        expected = source_definition(name, arch)
        if source.strip() != expected:
            raise ValueError(f"Unrecognized {name} sources")
        (base / "providers" / file).write_text(expected.replace(f"/usr/share/keyrings/{key}", str(keyring)) + "\n")
    config = base / "apt.conf"
    config.write_text(f"""Dir::Etc::main "/dev/null";
Dir::Etc::parts "{base}/empty";
Dir::Etc::preferences "{stage}/etc/apt/preferences";
Dir::Etc::preferencesparts "{stage}/etc/apt/preferences.d";
Dir::Etc::sourcelist "/dev/null";
Dir::Etc::sourceparts "{base}/providers";
Dir::Etc::trustedparts "{base}/empty";
Dir::Etc::trusted "/dev/null";
Dir::Etc::netrc "/dev/null";
Dir::Etc::netrcparts "{base}/empty";
Dir::State "{base}/state";
Dir::State::status "{stage}/var/lib/dpkg/status";
Dir::Cache "{base}/cache";
Dir::Log "{base}/log";
Dir::Bin::dpkg "/usr/bin/false";
APT::Architecture "{arch}";
APT::Architectures {{ "{arch}"; }};
Acquire::Queue-Mode "access";
Acquire::Languages "none";
Acquire::Retries "1";
Acquire::http::Timeout "25";
Acquire::https::Timeout "25";
APT::Update::Error-Mode "any";
""")
    return dict(APT_CONFIG=str(config), HOME=str(base), LC_ALL="C", PATH="/usr/bin:/bin")


def package_sizes(output, query, provided=None):
    changes = {name.partition(":")[0]: version for name, version in
               re.findall(r"^Inst (\S+) (?:\[\S+\] )?\((\S+)", output, re.M)}
    if "t3os-m4" not in changes:
        raise ValueError("Simulation did not include the candidate")
    del changes["t3os-m4"]
    if not changes:
        return 0, 0
    records = query("apt-cache", "--no-all-versions", "show", *(f"{k}={v}" for k, v in changes.items()))
    download = installed = 0
    for block in records.strip().split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines() if line[:1].isalpha() and ": " in line)
        if fields["Architecture"] not in ("all", "arm64") or changes.pop(fields["Package"], None) != fields["Version"]:
            raise ValueError("Unexpected package in the resolved Ubuntu set")
        if provided is not None:
            provided.update(m4_platform.provides(fields))
        download += int(fields["Size"])
        installed += int(fields["Installed-Size"]) * 1024
    if changes:
        raise ValueError("Missing archive metadata for a resolved package")
    return download, installed


def stage_kernel(stream, root, kernel):
    limit = 512 * 2**20
    with tarfile.open(fileobj=stream, mode="r|") as archive:
        for entry in archive:
            if not entry.isreg():
                continue
            relative = Path(entry.name)
            if relative.is_absolute() or ".." in relative.parts:
                raise ValueError("Unexpected kernel package path")
            if str(relative) not in (f"boot/vmlinuz-{kernel}", f"boot/config-{kernel}") and not (
                    relative.is_relative_to(f"usr/lib/modules/{kernel}")):
                continue
            if not 0 <= entry.size <= limit:
                raise ValueError("Oversized kernel payload")
            limit -= entry.size
            target = root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(entry) as source, target.open("xb") as dest:
                shutil.copyfileobj(source, dest, 2**20)


def inspect_update(base, query, kernel):
    name = "linux-image-" + kernel
    data = query("apt-cache", "--no-all-versions", "show", name)
    fields = dict(line.split(": ", 1) for line in data.splitlines() if line[:1].isalpha() and ": " in line)
    if (fields["Architecture"] != "arm64" or fields["Package"] != name
            or not 0 < int(fields["Size"]) < 128 * 2**20 or not re.fullmatch("[0-9a-f]{64}", fields["SHA256"])):
        raise ValueError("Unexpected Aurora update record")
    if shutil.disk_usage(base).free < 5 * 2**30:
        raise ValueError("Need 5 GiB free to inspect the prebuilt kernel")
    query("apt-get", "download", name + "=" + fields["Version"])
    deb, = base.glob("*.deb")
    if deb.is_symlink() or deb.stat().st_size != int(fields["Size"]):
        raise ValueError("Kernel package size mismatch")
    with deb.open("rb") as file:
        if hashlib.file_digest(file, "sha256").hexdigest() != fields["SHA256"]:
            raise ValueError("Kernel package differs from the index")
    staged = base / "kernel"
    staged.mkdir()
    with subprocess.Popen(["timeout", "90", "/usr/bin/dpkg-deb", "--fsys-tarfile", deb],
                          stdout=subprocess.PIPE) as process:
        stage_kernel(process.stdout, staged, kernel)
        while process.stdout.read(2**20):
            pass
        if process.wait() or m4_boot.check_update(staged) != kernel:
            raise ValueError("Kernel package inspection failed")
    return {"release": kernel, "sha256": fields["SHA256"], "kernel_files": "passed",
            "generated_boot_files": "not checked", "installed": False}


def signed_index(stage, base, *, arch="arm64", channel="platform"):
    if os.geteuid() == 0:
        raise ValueError("Use an ordinary account to query the indexes")
    env = isolated_apt(stage, base, arch=arch, channel=channel)

    def query(*args):
        return subprocess.run(args, cwd=base, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=240, check=True).stdout

    settings = query("apt-config", "dump")
    if ("-Invoke" in settings or f'Dir::State::status "{stage}/var/lib/dpkg/status";' not in settings
            or 'Dir::Bin::dpkg "/usr/bin/false";' not in settings):
        raise ValueError("APT isolation failed")
    query("apt-get", "-q", "update")
    return query


def feed_kernel(query):
    source = query("apt-cache", "--no-all-versions", "show", "linux-image-aurora")
    kernel = re.search(r"^Depends: linux-image-([^,\s]+)", source, re.M)
    if not kernel or not m4_platform.KERNEL.fullmatch(kernel[1]):
        raise ValueError("Missing Aurora kernel candidate")
    return kernel[1]


def simulate(stage, work, package, update=False):
    if not package.is_file() or package.is_symlink():
        raise ValueError("A regular package is required")
    base = work / "apt"
    query = signed_index(stage, base)
    output = query("apt-get", "-s", "--no-remove", "--no-install-recommends", "install", str(package))
    changes = m4_platform.validate_plan(output)
    provided = set()
    packages = m4_platform.read_packages((stage / "var/lib/dpkg/status").read_text(), provided)
    download, installed = package_sizes(output, query, provided)
    missing = sorted(set(m4_platform.dependencies()) - packages.keys() - set(changes) - provided)
    if missing:
        raise ValueError("Simulation did not resolve required packages: " + ", ".join(missing))
    upgraded = re.findall(r"^Inst (\S+) \[", output, re.M)
    kernel = feed_kernel(query)
    result = {"new_packages_including_kit": len(changes) - len(upgraded), "upgrades": upgraded,
              "dependency_download_bytes": download, "unpacked_dependency_bytes": installed,
              "removals": 0, "protected_changes": 0, "feed_kernel": kernel}
    if update:
        result["update"] = inspect_update(base, query, kernel)
    return result
