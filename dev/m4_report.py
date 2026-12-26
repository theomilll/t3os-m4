import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))

import m4_platform as platform


def package_hash(folder):
    name = "t3os-m4.deb"
    package = folder / name
    receipt = folder / "SHA256SUMS"
    if (package.is_symlink() or not package.is_file() or package.stat().st_size > 16 * 2**20
            or receipt.is_symlink() or not receipt.is_file() or receipt.stat().st_size > 120):
        raise ValueError("Invalid kit")
    expected = hashlib.sha256(package.read_bytes()).hexdigest()
    if receipt.read_bytes() != f"{expected}  {name}\n".encode():
        raise ValueError("Package checksum mismatch")
    return expected


def inspect(folder, kit=False):
    result = {"schema": 1, "target": "aurora-ubuntu-minimal-j773g", "native_boot": "not-tested",
              "commit": "unpackaged", "status": "blocked", "stage": "revision",
              "package_sha256": "not-checked", "install_plan": "not-checked"}
    try:
        version = folder / "VERSION"
        if kit or b"$Format:" not in version.read_bytes():
            result["commit"] = platform.source_version(version)["commit"]
        if kit:
            result["stage"] = "package-integrity"
            result["package_sha256"] = package_hash(folder)
        platform.native_base(require_tools=False, progress=result)
        pages = os.sysconf("SC_PAGE_SIZE")
        if pages in (4096, 16384):
            result["process_page_bytes"] = pages
        if kit:
            result["stage"] = "install-plan"
            changes = platform.check_install(folder / "t3os-m4.deb", result["package_sha256"])
            result["install_plan"] = "simulated"
            result["package_changes"] = len(changes)
        result.update(status="passed", stage="prerequisites")
    except platform.PlanError as error:
        result["reason"] = error.reason
    except (KeyError, ValueError, OSError, subprocess.SubprocessError):
        if result["stage"] == "install-plan":
            result["reason"] = "package-check"
    return result


def show(folder, kit=False):
    result = inspect(folder, kit)
    print(json.dumps(result, indent=2))
    return 0 if result["status"] == "passed" else 1


if __name__ == "__main__":
    sys.exit(show(Path(__file__).resolve().parent, kit=True))
