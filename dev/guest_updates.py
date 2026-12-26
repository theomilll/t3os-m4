import base64
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tarfile
import tempfile
from urllib.parse import urlsplit

import chrome_pin
import guest_artifacts
import m4_apt
import m4_release
import ubuntu_tools
import vite_native

AURORA_KEY = ("https://raw.githubusercontent.com/aurora-silicon/ubuntu-aurora/"
              "be0bc74335c507b8a77993522deab16abe7d7a4a/packages/aurora-archive-keyring/keys/aurora-ubuntu-archive.asc")
GITHUB = "https://api.github.com/repos/"
NPM = "https://registry.npmjs.org/"
GOOGLE_KEY = "https://dl.google.com/linux/linux_signing_key.pub"
CHECK_ERRORS = (OSError, KeyError, TypeError, ValueError, subprocess.SubprocessError, HTTPException, tarfile.TarError)


class ChangedArtifact(ValueError):
    def __init__(self, message, package=None):
        super().__init__(message)
        self.package = package


def metadata(url):
    return json.loads(m4_release.read_small(None, url, 4 * 2**20))


def version(value):
    if not isinstance(value, str) or not re.fullmatch(guest_artifacts.VERSION, value):
        raise ValueError("Unexpected publisher version")
    return value


def check_github(pin):
    location = urlsplit(pin["url"])
    match = re.fullmatch(r"/([\w.-]+/[\w.-]+)/releases/download/([^/]+)/[^/]+", location.path)
    if location.netloc != "github.com" or not match or match[2].removeprefix("v") != pin["version"]:
        raise ValueError("Unexpected GitHub download location")
    url = GITHUB + match[1] + "/releases/"
    data = metadata(url + "latest")
    tag = data["tag_name"]
    latest = version(tag.removeprefix("v") if isinstance(tag, str) else tag)
    if latest != pin["version"]:
        data = metadata(url + "tags/" + match[2])
    if data["tag_name"] != match[2] or data["draft"] or data["prerelease"]:
        raise ValueError("Pinned GitHub release unavailable")
    asset, = [a for a in data["assets"] if a["browser_download_url"] == pin["url"]]
    if asset["size"] != pin["bytes"] or asset["digest"] != pin["integrity"]:
        raise ChangedArtifact("GitHub asset size or digest changed")
    return latest


def check_npm(pin, suffix=""):
    url, separator, _ = pin["url"].partition("/-/")
    if not separator or not url.startswith(NPM):
        raise ValueError("Unexpected npm download location")
    data = metadata(url + "/latest")
    latest = version(data["version"])
    selected = pin["version"] + suffix
    if selected != latest:
        data = metadata(url + "/" + selected)
    if (data["version"] != selected or data["dist"]["tarball"] != pin["url"]
            or data["dist"]["integrity"] != pin["integrity"]):
        raise ChangedArtifact("npm artifact or integrity changed")
    return latest


def publisher_pins():
    pins = guest_artifacts.plan("arm64")
    for pin in vite_native.plan(pins["vp"]["version"]).values():
        if "url" in pin:
            pins["vite/" + pin["name"]] = pin
    lock = json.loads(Path(__file__).with_name("playwright").joinpath("package-lock.json").read_text())
    for key, entry in lock["packages"].items():
        if key:
            pins[key.removeprefix("node_modules/")] = {"url": entry["resolved"], "version": entry["version"],
                                                       "integrity": entry["integrity"]}
    return pins


def compare(pinned, latest):
    return {"pinned": pinned, "published": latest, "matches": latest == pinned}


def check_publisher(name, pin):
    latest = (check_github(pin) if pin["url"].startswith("https://github.com/") else
              check_npm(pin, "-linux-arm64" if name == "codex" else ""))
    return compare(pin["version"], latest)


def check_ubuntu(arch, pins, records):
    candidates = ubuntu_tools.index_candidates(arch, records)
    results = {}
    for name, (pinned, digest) in pins.items():
        latest, checksum = candidates[name]
        if not (re.fullmatch(r"[0-9][a-zA-Z0-9.+:~-]{0,127}", latest or "")
                and re.fullmatch("[0-9a-f]{64}", checksum or "")):
            raise ValueError("Invalid Ubuntu package record")
        if latest == pinned and checksum != digest:
            raise ChangedArtifact(f"{name}:{arch} changed digest at the pinned version", name)
        results[name] = compare(pinned, latest)
    return results


def chrome_record(record):
    fields = dict(line.split(": ", 1) for line in record.splitlines() if line[:1].isalpha() and ": " in line)
    entry = chrome_pin.parse(f'{fields["Version"]} {fields["Size"]} {fields["SHA256"]}')
    if (fields["Package"] != "google-chrome-stable" or fields["Architecture"] != "arm64"
            or fields["Filename"] != f"pool/main/g/google-chrome-stable/google-chrome-stable_{entry[0]}_arm64.deb"):
        raise ValueError("Unexpected Chrome package record")
    return entry


def check_chrome(query):
    pin = chrome_pin.parse(chrome_pin.LOCK.read_text())
    package = "google-chrome-stable:arm64"
    candidate = chrome_record(query("apt-cache", "--no-all-versions", "show", package))
    result = compare(pin[0], candidate[0])
    entries = [candidate]
    if not result["matches"]:
        records = query("apt-cache", "show", package)
        entries = [chrome_record(block) for block in records.strip().split("\n\n")]
        if candidate not in entries:
            raise ValueError("Missing Chrome candidate in signed index")
    if any(row[0] == pin[0] and row != pin for row in entries):
        raise ChangedArtifact("Chrome release size or digest changed")
    return dict(result, pin_indexed=pin in entries)


def check_packages(work, arch, channel):
    names = m4_apt.index_sources(arch, channel)
    stage = work / (arch + "-" + channel)
    base = stage / "apt"
    sources = stage / "etc/apt/sources.list.d"
    keys = stage / "usr/share/keyrings"
    for folder in (sources, keys, stage / "etc/apt/preferences.d", stage / "var/lib/dpkg"):
        folder.mkdir(parents=True)
    (stage / "var/lib/dpkg/status").touch()
    for name in names:
        (sources / f"{name}.sources").write_text(m4_apt.source_definition(name, arch))
        path = keys / m4_apt.KEYRINGS[name][0]
        if name == "ubuntu":
            shutil.copyfile(Path("/usr/share/keyrings") / path.name, path)
        elif name == "chrome":
            path.write_bytes(m4_release.read_small(None, GOOGLE_KEY, 65536))
        else:
            armor = m4_release.read_small(None, AURORA_KEY, 4096)
            body = b"".join(line for line in armor.splitlines() if line and not line.startswith((b"-", b"=")))
            path.write_bytes(base64.b64decode(body, validate=True))
    query = m4_apt.signed_index(stage, base, arch=arch, channel=channel)
    if channel == "chrome":
        return {"google-chrome-stable": check_chrome(query)}
    if channel == "aurora":
        kernel = m4_apt.feed_kernel(query)
        return {"aurora-kernel": m4_apt.inspect_update(base, query, kernel)}
    pins = ubuntu_tools.plan(arch)
    records = query("apt-cache", "--no-all-versions", "show", *(f"{name}:{arch}" for name in pins))
    return {"ubuntu-" + arch: check_ubuntu(arch, pins, records)}


def check_all():
    failed = []

    def collect(name, check):
        try:
            result = check()
        except CHECK_ERRORS as error:
            failed.append(name)
            detail = {"status": "failed", "error": type(error).__name__}
            if isinstance(error, ChangedArtifact):
                detail["error"] = "changed-artifact"
                if error.package:
                    detail["package"] = error.package
            result = {name: detail}
        print(json.dumps(result, sort_keys=True), flush=True)

    for arch, channel in (("amd64", "ubuntu"), ("arm64", "ubuntu"), ("arm64", "aurora"), ("arm64", "chrome")):
        if shutil.disk_usage(Path.home()).free < 6 * 2**30:
            raise ValueError("Allow 6 GiB free for signed indexes and the prebuilt kernel")
        with tempfile.TemporaryDirectory(dir=Path.home()) as tmp:
            collect(f"{channel}-{arch}", lambda: check_packages(Path(tmp), arch, channel))
    for name, pin in publisher_pins().items():
        collect(name, lambda: {name: check_publisher(name, pin)})
    if failed:
        raise ValueError("Update checks failed for " + ", ".join(failed))


def main():
    guest_artifacts.guard()
    subprocess.run(["/usr/bin/systemd-detect-virt", "--vm", "--quiet"], check=True, timeout=5)
    os.umask(0o077)
    for event in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(event, guest_artifacts.interrupted)
    check_all()
    print("Publisher metadata checked. No package installed or pin changed.")


if __name__ == "__main__":
    try:
        main()
    except CHECK_ERRORS as error:
        sys.exit(str(error) if isinstance(error, ValueError) else f"Update check failed ({type(error).__name__})")
