#!/usr/bin/env python3
"""Execute an AArch64 Ext4Dxe on disposable GPT ESPs under QEMU virt.

Needs MdePkg/Include, clang, lld, qemu-system-arm, qemu-efi-aarch64,
e2fsprogs and mtools. No mounting or elevated permissions are required.
"""
from __future__ import annotations

import argparse
import binascii
import hashlib
import os
import sys
from pathlib import Path
import struct
import subprocess
from tempfile import TemporaryDirectory
import uuid

MIB = 1024 * 1024
ESP = uuid.UUID("c12a7328-f81f-11d2-ba4b-00a0c93ec93b").bytes_le


def app(name: str, include: Path, *, child: bool = False) -> None:
    source = Path(__file__).resolve().with_name("ext4_probe.c")
    subprocess.run([
        "clang", "--target=aarch64-pc-windows-msvc", "-std=c2x", "-Wall", "-Werror", "-O2",
        "-ffreestanding", "-fshort-wchar", "-fno-builtin", "-fno-stack-protector",
        "-I", include, "-I", include / "AArch64", *(["-DCHILD"] if child else []),
        "-c", source, "-o", "app.obj",
    ], check=True)
    subprocess.run([
        "lld-link", "/subsystem:efi_application", "/entry:EfiMain", "/nodefaultlib",
        "/timestamp:0", f"/out:{name}", "app.obj",
    ], check=True)


def ext4(name: str, features: str) -> bytes:
    with open(name, "wb") as stream:
        stream.truncate(32 * MIB)
    subprocess.run([
        "mke2fs", "-q", "-F", "-t", "ext4", "-b", "4096", "-O", features,
        "-U", "00000000-0000-4000-8000-000000000001",
        "-E", "hash_seed=00000000-0000-4000-8000-000000000002", "-d", "root", name,
    ], check=True)
    return Path(name).read_bytes()


def variants():
    yield Path("fat.img").read_bytes()
    yield ext4("modern.img", "metadata_csum,metadata_csum_seed")
    # Use the same clean GDT_CSUM control for every negative. No superblock
    # checksum here, so the altered bit is the only mount-policy difference.
    clean = ext4("legacy.img", "^metadata_csum_seed,^metadata_csum,uninit_bg")
    state, = struct.unpack_from("<H", clean, 1024 + 58)
    compat, incompat, ro = struct.unpack_from("<III", clean, 1024 + 92)
    if (state != 1 or not compat & 4 or not ro & 16 or ro & 0x400
            or incompat & (4 | 0x10000)):
        raise ValueError("unexpected ext4 fixture features")
    yield clean
    for offset, value in ((58, 0), (96, incompat | 4), (96, incompat | 0x10000)):
        # Unclean state, journal recovery required, encryption unsupported.
        bad = bytearray(clean)
        struct.pack_into("<H" if offset == 58 else "<I", bad, 1024 + offset, value)
        yield bad


def disk(path: Path) -> int:
    """One FAT boot ESP followed by five writable test ESPs on a single disk."""
    entries = bytearray(128 * 128)
    start = MIB // 512
    with path.open("wb") as stream:
        for index, data in enumerate(variants()):
            end = start + len(data) // 512
            struct.pack_into("<16s16sQQQ", entries, index * 128, ESP,
                             uuid.UUID(int=10 + index).bytes_le, start, end - 1, 0)
            for pos in range(0, len(data), 4096):
                block = data[pos:pos + 4096]
                if block != bytes(4096):
                    stream.seek(start * 512 + pos)
                    stream.write(block)
            start = end
        last = start + MIB // 512 - 1
        stream.truncate((last + 1) * 512)
        stream.seek(446)
        stream.write(struct.pack("<B3sB3sII", 0, b"\0\x02\0", 0xEE, b"\xff" * 3, 1, last))
        stream.seek(510)
        stream.write(b"\x55\xaa")
        for current, backup, array in ((1, last, 2), (last, 1, last - 32)):
            header = bytearray(struct.pack(
                "<8s4I4Q16sQ3I", b"EFI PART", 0x10000, 92, 0, 0, current, backup,
                34, last - 33, uuid.UUID(int=1).bytes_le, array, 128, 128,
                binascii.crc32(entries)))
            struct.pack_into("<I", header, 16, binascii.crc32(header))
            stream.seek(current * 512)
            stream.write(header)
            stream.seek(array * 512)
            stream.write(entries)
    return (1 + 64) * MIB


def media_digest(path: Path, offset: int) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        handle.seek(offset)
        for block in iter(lambda: handle.read(MIB), b""):
            digest.update(block)
    return digest.hexdigest()


def probe(driver: Path, edk2: Path, bios: Path) -> None:
    image = driver.read_bytes()
    print("Ext4Dxe SHA256", hashlib.sha256(image).hexdigest(), flush=True)
    app("BOOTAA64.EFI", edk2 / "MdePkg/Include")
    Path("root/EFI/BOOT").mkdir(parents=True)
    Path("root/MARKER").write_bytes(b"orion-ext4")
    app("root/EFI/BOOT/CHILD.EFI", edk2 / "MdePkg/Include", child=True)
    Path("Ext4Dxe.efi").write_bytes(image)
    with open("fat.img", "wb") as stream:
        stream.truncate(64 * MIB)
    for command in ("mformat -F ::", "mmd ::/EFI ::/EFI/BOOT",
                    "mcopy BOOTAA64.EFI ::/EFI/BOOT/", "mcopy Ext4Dxe.efi ::/"):
        name, *args = command.split()
        subprocess.run([name, "-i", "fat.img", *args], check=True)
    path = Path("esp.img")
    offset = disk(path)
    before = media_digest(path, offset)
    # The packaged DebugLib constructor waits for PL011 TXFE before
    # Ext4EntryPoint. QEMU virt maps UART2's Sky1 address into its second
    # flash bank, which otherwise reads zero. Model only an idle TX FIFO
    # in a disposable guest bank. No board storage or driver bytes change.
    with open("uart-status.fd", "wb") as bank:
        bank.truncate(64 * MIB)
        bank.seek(0x040D0000 + 0x18 - 64 * MIB)
        bank.write(struct.pack("<I", 0x90))  # TXFE, RXFE
    command = [
        "qemu-system-aarch64", "-machine", "virt", "-cpu", "cortex-a72",
        "-accel", "tcg", "-m", "256", "-bios", bios, "-nodefaults", "-nic", "none",
        "-display", "none", "-serial", "stdio", "-monitor", "none", "-no-reboot",
        "-drive", "if=pflash,unit=1,file=uart-status.fd,format=raw",
        "-drive", "file=esp.img,if=none,format=raw,id=esp",
        "-device", "virtio-blk-pci,drive=esp",
    ]
    try:
        completed = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   check=False, timeout=90)
    except subprocess.TimeoutExpired as error:
        print((error.stdout or b"").decode(errors="replace"), flush=True)
        raise
    log = completed.stdout.decode(errors="replace")
    print(log, flush=True)
    completed.check_returncode()
    if (log.count("EXT4 probe PASS") != 1 or log.count("EXT4 driver started") != 1
            or log.count("EXT4 read-only OK") != 2 or log.count("EXT4 child started") != 1
            or log.count("EXT4 unsupported volume declined") != 3 or "EXT4 failure:" in log):
        raise RuntimeError("incomplete Ext4Dxe probe")
    if media_digest(path, offset) != before:
        raise RuntimeError("ext4 test media were modified")
    print("PASS: ext4 partitions unchanged after read, write rejection and EFI image execution")


def paired_images(args, scratch: Path) -> tuple[Path, Path]:
    """Extract only from the two selected, signed, validated RELEASE outputs."""
    if not __package__:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from ci import check_orion_network_inventory as inv

    pair = {}
    for label, output, receipt in (("control", args.control, args.control_receipt),
                                   ("ext4", args.output, args.receipt)):
        row = inv.read_report(receipt)
        image = inv.read_image(None, output, receipt, args.board)
        driver = inv.ext4_driver(image, label == "ext4")
        inventory = inv.check(image, args.board, "auto", "auto", "auto")
        inv.require(row["bl33_fd_bytes"] == len(inv.bl33_payload(image)), "wrong FD length")
        identity = [row[k] for k in ("harness_commit", "source_commit", "source_tree", "version", "bl1_sha256")]
        pair[label] = (identity, set(inventory["modules"]))
        print(label, row["sha256"], "signed FIP", len(inv.signed_bl33(image)), "FD", row["bl33_fd_bytes"])
    inv.require(pair["control"][0] == pair["ext4"][0], "different release or input identities")
    inv.require(pair["control"][1] | {"Ext4Dxe"} == pair["ext4"][1], "other DXE inventory changed")
    name = scratch / "Ext4Dxe.efi"
    name.write_bytes(driver)
    print("Ext4Dxe", inv.sha(driver))
    headers = "src/edk2/MdePkg/Include"
    archive = subprocess.check_output(["git", "archive", row["source_commit"], headers])
    subprocess.run(["tar", "-xf", "-"], input=archive, cwd=scratch, check=True)
    return name, scratch / "src/edk2"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--driver", type=Path)
    parser.add_argument("--edk2", type=Path)
    parser.add_argument("--control", type=Path)
    parser.add_argument("--control-receipt", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--receipt", type=Path)
    parser.add_argument("--board", choices=("O6", "O6N"))
    parser.add_argument("--bios", type=Path, default="/usr/share/qemu-efi-aarch64/QEMU_EFI.fd")
    options = parser.parse_args()
    original = Path.cwd()
    with TemporaryDirectory() as temp:
        pair = (options.control, options.control_receipt, options.output, options.receipt, options.board)
        if all(pair) and not (options.driver or options.edk2):
            options.driver, options.edk2 = paired_images(options, Path(temp))
        elif any(pair) or not (options.driver and options.edk2):
            parser.error("provide a driver and edk2, or two validated image roots, receipts and board")
        paths = [p.resolve(strict=True) for p in (options.driver, options.edk2, options.bios)]
        try:
            os.chdir(temp)
            probe(*paths)
        finally:
            os.chdir(original)


if __name__ == "__main__":
    main()
