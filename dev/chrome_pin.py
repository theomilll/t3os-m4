from pathlib import Path
import re
import sys

LOCK = Path(__file__).with_name("chrome-arm64.lock")


def parse(text):
    match = re.fullmatch(r"([0-9]+(?:\.[0-9]+){3}-[0-9]+) ([1-9][0-9]{0,8}) ([a-f0-9]{64})\n?", text)
    if not match or int(match[2]) > 256 * 2**20:
        raise ValueError("Invalid Chrome version, size or checksum")
    return match.groups()


if __name__ == "__main__":
    try:
        print(*parse(LOCK.read_text()))
    except (OSError, ValueError):
        sys.exit("Invalid Chrome pin")
