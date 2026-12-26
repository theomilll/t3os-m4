import argparse
import os
import stat
import sys
from contextlib import ExitStack
from pathlib import Path
from struct import Struct

ELF_HEADER = Struct("<16sHHIQQQIHHHHHH")
PROGRAM_HEADER = Struct("<IIQQQQQQ")
MAX_PROGRAM_BYTES = 65536
ET_EXEC, ET_DYN = 2, 3
EM_AARCH64 = 183
PT_NULL, PT_LOAD = 0, 1
PF_X = 1
PAGE_SIZES = (4096, 16384, 65536)


def _check_layout(fd, size, page_size):
    header = os.pread(fd, ELF_HEADER.size, 0)
    if len(header) != ELF_HEADER.size:
        raise ValueError("Truncated ELF header")
    ident, kind, machine, version, entry, phoff, _, _, ehsize, phentsize, phnum, *_ = ELF_HEADER.unpack(header)
    if (ident[:7] != b"\x7fELF\x02\x01\x01" or version != 1 or machine != EM_AARCH64
            or kind not in (ET_EXEC, ET_DYN)):
        raise ValueError("Expected little-endian AArch64 ELF64 ET_EXEC or ET_DYN")
    if ehsize != ELF_HEADER.size or phentsize != PROGRAM_HEADER.size:
        raise ValueError("Invalid ELF or program header size")
    length = phnum * phentsize
    if phoff < ehsize or phoff % 8 or not 0 < length <= MAX_PROGRAM_BYTES or phoff + length > size:
        raise ValueError("Invalid program header table offset or length")
    table = os.pread(fd, length, phoff)
    if len(table) != length:
        raise ValueError("Truncated program header table")

    last_page = -1
    executable = False
    for index, program in enumerate(PROGRAM_HEADER.iter_unpack(table)):
        segment, flags, offset, address, _, filesz, memsz, align = program
        if segment != PT_NULL and offset + filesz > size:
            raise ValueError(f"Segment {index} extends past the file")
        if segment != PT_LOAD:
            continue
        if not memsz or filesz > memsz or address + memsz >= 1 << 64:
            raise ValueError(f"Invalid PT_LOAD {index} size or address")
        if align and (align & (align - 1) or offset % align != address % align):
            raise ValueError(f"Invalid PT_LOAD {index} alignment")
        if offset % page_size != address % page_size:
            raise ValueError(f"PT_LOAD {index} offset and address disagree for {page_size}-byte pages")
        if address // page_size <= last_page:
            raise ValueError(f"PT_LOAD {index} is out of order or shares a {page_size}-byte page")
        last_page = (address + memsz - 1) // page_size
        contains_entry = entry % 4 == 0 and address <= entry and entry + 4 <= address + filesz
        if flags & PF_X and filesz >= 4 and (contains_entry or (kind == ET_DYN and not entry)):
            executable = True
    if not executable:
        raise ValueError("Missing file-backed executable PT_LOAD or invalid entry point")


def check_elf(path: Path, page_size: int = 16384) -> None:
    if type(page_size) is not int or page_size not in PAGE_SIZES:
        raise ValueError("Expected an AArch64 page size in bytes")
    if not path.name or ".." in path.parts:
        raise ValueError("Expected a direct file path")
    try:
        with ExitStack() as opened:
            parent = None
            for part in path.parent.parts:
                parent = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
                opened.callback(os.close, parent)
            before = os.stat(path.name, dir_fd=parent, follow_symlinks=False)
            if not stat.S_ISREG(before.st_mode):
                raise ValueError("Expected a regular file without symlinks")
            fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            opened.callback(os.close, fd)
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or not os.path.samestat(before, info):
                raise ValueError("File changed while opening")
            _check_layout(fd, info.st_size, page_size)
            after = os.fstat(fd)
            if info.st_size != after.st_size or info.st_mtime_ns != after.st_mtime_ns:
                raise ValueError("File changed while reading")
    except OSError as error:
        raise ValueError(f"Cannot open or read ELF without following symlinks: {error.strerror}") from error


def check_tree(directory: Path) -> int:
    count = 0
    for path in directory.rglob("*"):
        if path.is_symlink() or not path.is_file():
            continue
        with path.open("rb") as file:
            if file.read(4) != b"\x7fELF":
                continue
        check_elf(path)
        count += 1
    return count


def main():
    parser = argparse.ArgumentParser(description="Check AArch64 ELF load layouts without executing files.")
    parser.add_argument("--page-size", type=int, choices=PAGE_SIZES, default=16384,
                        help="Target page size in bytes (default %(default)s)")
    parser.add_argument("files", type=Path, nargs="+")
    args = parser.parse_args()
    failed = False
    for path in args.files:
        try:
            check_elf(path, args.page_size)
        except ValueError as error:
            print(f"{path}: {error}", file=sys.stderr)
            failed = True
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
