#!/usr/bin/env python3
"""Check packaged Orion network options and local boot dependencies in the final SPI image."""

from __future__ import annotations

import argparse
import hashlib
import json
import lzma
from pathlib import Path
import struct
from uuid import UUID

import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from firmware_chain import ChainError, parse_fip
from reconstruction_common import ReconstructionError, main_wrapper
from build.validate_bootloader1 import FLASH_HEADERS, extract_bl1
from ci.validate_firmware_ci_artifact import FLASH_SIZE, FULL_IMAGE, evidence_path, read_report, require


# Reviewed FILE_GUID and UI pairs from NetworkPkg/Network.fdf.inc and the
# Sky1/Radxa common FDFs. Keep policy independent of the selected build's FDF.
STACK = {
    "DpcDxe": "a210f973-229d-4f4d-aa37-9895e6c9eaba",
    "SnpDxe": "a2f436ea-a127-4ef8-957c-8048606ff670",
    "VlanConfigDxe": "e4f61863-fe2c-4b56-a8f4-08519bc439df",
    "MnpDxe": "025bbfc7-e6a9-4b8b-82ad-6815a1aeaf4a",
    "ArpDxe": "529d3f93-e8e9-4e73-b1e1-bdf6a9d50113",
    "Dhcp4Dxe": "94734718-0bbc-47fb-96a5-ee7a5ae6a2ad",
    "Ip4Dxe": "9fb1a1f3-3b71-4324-b39a-745cbb015fff",
    "Udp4Dxe": "6d6963ab-906d-4a65-a7ca-bd40e5d6af2b",
    "Mtftp4Dxe": "dc3641b8-2fa8-4ed3-bc1f-f9962a03454b",
    "Dhcp6Dxe": "95e3669d-34be-4775-a651-7ea41b69d89e",
    "Ip6Dxe": "5bedb5cc-d830-4eb2-8742-2d4cc9b54f2c",
    "Udp6Dxe": "d912c7bc-f098-4367-92ba-e911083c7b0e",
    "Mtftp6Dxe": "99f03b99-98d8-49dd-a8d3-3219d0ffe41e",
    "TcpDxe": "1a7e4468-2f55-4a56-903c-01265eb7622b",
    "DnsDxe": "b219e140-dffc-11e3-b956-0022681e6906",
    "HttpDxe": "2366c20f-e15a-11e3-8bf1-e4115b28bc50",
    "HttpUtilitiesDxe": "22ea234f-e72a-11e4-91f9-28d2447c4829",
}
BOOT = {
    "UefiPxeBcDxe": "b95e9fda-26de-48d2-8807-1f9107ac5e3a",
    "HttpBootDxe": "ecebcb00-d9c8-11e4-af3d-8cdcd426c973",
}
DISABLED = {
    "IScsiDxe": "86cddf93-4872-4597-8af9-a35ae4d3725f",
    "TlsAuthConfigDxe": "7ca1024f-eb17-11e5-9dba-28d2447c4829",
    "TlsDxe": "3aceb0c0-3c72-11e4-9a56-74d435052646",
    "WifiConnectionManagerDxe": "c6df98f2-5ec0-4a94-8c11-9a9828ef03f2",
    "TftpDynamicCommand": "a487a478-51ef-48aa-8794-7bee2a0562f1",
    "httpDynamicCommand": "19618bce-55ae-09c6-37e9-4ce04084c7a1",
    "RealtekLanDxe": "4bea50a3-1f12-47a0-9922-21993aaf9548",
    "Realtek": "785277c5-20b9-4940-8d9f-341aeaab4def",
    "Realtek-USB-LAN": "2367ac97-e2f5-470c-8de6-c481f2640928",
    "GmacSnpDxe": "843ff72c-b918-4153-9721-75a6dfc09dd6",
}
ESSENTIAL = {
    "DxeCore": "d6a2cb7f-6a18-4e2f-b43b-9920a733700a",
    "PcdDxe": "80cf7257-87ab-47f9-a3fe-d50b76d89541",
    "ArmCpuDxe": "b8d9777e-d72a-451f-9bdb-bafb52a68415",
    "ArmPciCpuIo2Dxe": "168d1a6e-f4a5-448a-9e95-795661bb3067",
    "SerialDxe": "9a5163e7-5c29-453f-825c-837a46a81e15",
    "TerminalDxe": "9e863906-a40f-4875-977f-5b93ff237fc6",
    "PcieInitDxe": "805337ad-1c86-49e5-b8fc-4147a2076562",
    "PciHostBridgeDxe": "128fb770-5e79-4176-9e51-9bb268a17dd1",
    "PciBusDxe": "93b80004-9fb3-11d4-9a3a-0090273fc14d",
    "NvmExpressDxe": "5be3bdf4-53cf-46a3-a6a9-73c34a6e5ee3",
    "XhciDxe": "b7f50e91-a759-412c-ade4-dcd03e7f7c28",
    "UsbCHostDxe": "0d44eebc-ab62-4b2a-935c-7c3a5cacfebf",
    "Usb32HostDxe": "0b593d3f-b6ff-495e-bb8b-da15a63d9c4e",
    "Usb20HostDxe": "7b93fa36-68b2-49d8-a5fb-30542c691eb3",
    "UsbBusDxe": "240612b7-a063-11d4-9a3a-0090273fc14d",
    "UsbMassStorageDxe": "9fb4b4a7-42c0-4bcd-8540-9bcc6711f83e",
    "UsbKbDxe": "2d2e62cf-9ecf-43b7-8219-94e7fc713dfe",
    "DiskIoDxe": "6b38f7b4-ad98-40e9-9093-aca2b5a253c4",
    "PartitionDxe": "1fa1f39e-feff-4aae-bd7b-38a070a3b609",
    "Fat": "961578fe-b6b7-44c3-af35-6bc705cd2b1f",
    "BootManagerPolicyDxe": "e622443c-284e-4b47-a984-fd66b482dac0",
    "DevicePathDxe": "9b680fce-ad6b-4f3a-b60b-f59899003443",
    "BdsDxe": "6d33944a-ec75-4855-a54d-809c75241f6c",
    "UiApp": "462caa21-7614-4503-836e-8ab6f4662331",
    "SetupBrowser": "ebf342fe-b1d3-4ef8-957c-8048606ff671",
    "Shell": "7c04a583-9e3e-4f1c-ad65-e05268d0b4d1",
    "CixFirmwareUpdateDxe": "16efdec8-3f12-490c-9c98-386b2329eaed",
    "FirmwareConfigUpdateDxe": "4a7ede18-8bdc-4ae1-9bd5-d1f1b2bccb5f",
    "SystemFirmwareReportDxe": "590fab35-88ca-9888-1198-e643b21a9824",
    "EsrtDxe": "999bd818-7df7-4a9a-a502-9b75033e6a0f",
}
OPTIONAL = {
    "OrionSnp": "45816c24-8bc7-4813-a819-8b689d10d4b7",
    "X86EmulatorDxe": "e6727a5e-cbcd-44c8-b37f-78bc3a0c16c8",
    "RtkUndiDxe": "81d01805-d9e4-4d67-a550-a04a04e1b8e8",
}
KNOWN = STACK | BOOT | DISABLED | ESSENTIAL | OPTIONAL

# Pinned source binaries. RtkUndiDxe.efi checks class 02, vendor 10ec and
# (device - 0x8125) in mask 0x3000000000020003 or 0x8167..69 at RVA 244c.
UNDI = "e7177e661c3278ede142f8a4c0185596819806347ae69e868ec77b6acf171de8"
UNDI_IDS = ["10ec:8125", "10ec:8126", "10ec:8136", "10ec:8161",
            "10ec:8162", "10ec:8167", "10ec:8168", "10ec:8169"]
EMU_ARM = "9f386021fe949cf314bf04715567ac75e5fc5917c156963b6adc7c0b27d5c42e"
EMU_RISCV = "b1713c3e9852ccf7eb0da7a5c173ded335d2aa3d58adf5172ea121933cf0a30a"
# CPU Arch, CPU I/O 2, Serial I/O, AND, AND, END.
EMU_DEPEX = "4d27e6fd3931981405f91672e44d009e519f3c9948e11ba5f2c66786dc4da25f"
SHELL_NETWORK1 = UUID("f3d301bb-f4a5-45a8-b0b7-fa999c6237ae").bytes_le
SHELL_NETWORK2 = UUID("0174b2b5-f505-4b12-aa60-59dff8d6ea37").bytes_le


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def signed_bl33(image: bytes) -> bytes:
    require(len(image) == FLASH_SIZE, "expected an 8 MiB complete flash image")
    extract_bl1(image, FULL_IMAGE)  # Check the header, table and entry bounds.
    header, = [h for h in FLASH_HEADERS if image[h:h + 4] == b"\xaa\x55\xaa\x55"]
    count = struct.unpack_from("<I", image, header + 8)[0]
    entries = struct.iter_unpack("<4I", image[header + 16:header + 16 * (count + 1)])
    slots = [(offset, size) for kind, offset, size, _ in entries if kind == 7]
    require(len(slots) == 1, "expected exactly one BL33 FIP")
    offset, size = slots[0]
    return image[offset:offset + size]


def bl33_payload(image: bytes) -> bytes:
    try:
        bl33 = parse_fip(signed_bl33(image)).get("nt-fw")
    except ChainError as exc:
        raise ReconstructionError(f"invalid BL33 FIP: {exc}") from exc
    require(bool(bl33), "BL33 FIP is missing nt-fw")
    return bl33


def files(fv: bytes):
    """Read the two Orion FFS2 volumes. Do not scan for signatures in arbitrary data."""
    require(len(fv) >= 72 and fv[40:44] == b"_FVH"
            and fv[16:32] == UUID("8c8ce578-8a3d-4f1c-9935-896185c32dd3").bytes_le
            and struct.unpack_from("<Q", fv, 32)[0] == len(fv), "invalid Orion firmware volume")
    length = struct.unpack_from("<H", fv, 48)[0]
    require(72 <= length <= len(fv) and length % 2 == 0
            and sum(struct.unpack_from(f"<{length // 2}H", fv)) % 65536 == 0,
            "invalid firmware volume header checksum or size")
    pos = (length + 7) & ~7
    while pos + 24 <= len(fv) and fv[pos:pos + 24] != b"\xff" * 24:
        h = fv[pos:pos + 24]
        size = int.from_bytes(h[20:23], "little")
        guid = str(UUID(bytes_le=h[:16]))
        require(24 <= size <= len(fv) - pos and not h[19] & 1 and h[23] == 0xf8,
                f"invalid FFS size, attributes or state for {guid}")
        data = fv[pos + 24:pos + size]
        require((sum(h) - h[17] - h[23]) % 256 == 0
                and ((sum(data) + h[17]) % 256 == 0 if h[19] & 64 else h[17] == 0xaa),
                f"invalid FFS checksum for {guid}")
        if h[18] != 0xf0:  # FV extension headers can be inside pad files.
            yield guid, h[18], data
        pos = (pos + size + 7) & ~7
    require(fv[pos:].strip(b"\xff") == b"", "unparsed firmware volume data")


def sections(data: bytes):
    pos = 0
    while pos < len(data):
        size = int.from_bytes(data[pos:pos + 3], "little")
        require(4 <= size < 0xffffff and size <= len(data) - pos, "invalid FFS section size")
        yield data[pos + 3], data[pos + 4:pos + size]
        pos = (pos + size + 3) & ~3


def main_volume(bl33: bytes) -> bytes:
    containers = []
    for guid, kind, payload in files(bl33):
        if guid == "9e21fd93-9c72-4c15-8c4b-e77f1db2d792" and kind == 11:
            containers.append(payload)
        else:
            require((kind, guid) in {(3, "14bce329-46a9-4b56-dd83-223b2d714ee1"),
                                     (7, "a74306cd-b65f-f936-7b5d-098350d717fa")},
                    f"unexpected FVMAIN_COMPACT file {guid}")
    require(len(containers) == 1, "expected one compact FVMAIN container")
    guided = list(sections(containers[0]))
    require(len(guided) == 1 and guided[0][0] == 2, "expected one guided FVMAIN section")
    encoded = guided[0][1]
    require(encoded[:20] == UUID("ee4e5898-3914-4259-9d6e-dc7bd79403cf").bytes_le + b"\x18\0\x01\0",
            "expected the Orion LZMA GUID and data offset")
    decoder = lzma.LZMADecompressor(format=lzma.FORMAT_ALONE, memlimit=64 << 20)
    try:
        decoded = decoder.decompress(encoded[20:], max_length=16 << 20)
    except lzma.LZMAError as exc:
        raise ReconstructionError("invalid FVMAIN LZMA data") from exc
    require(decoder.eof and not decoder.unused_data, "truncated, oversized or trailing FVMAIN stream")
    inner = list(sections(decoded))
    require(inner and inner[-1][0] == 0x17 and all(t == 0x19 and not any(d) for t, d in inner[:-1]),
            "expected a single FVMAIN with optional alignment padding")
    return inner[-1][1]


def arm64_executable(pe: bytes, name: str) -> None:
    require(len(pe) >= 64 and pe[:2] == b"MZ", f"{name}: missing PE image")
    pos = struct.unpack_from("<I", pe, 60)[0]
    require(64 <= pos <= len(pe) - 26 and pe[pos:pos + 6] == b"PE\0\0\x64\xaa"
            and pe[pos + 24:pos + 26] == b"\x0b\x02", f"{name}: expected AArch64 PE32+")
    count = struct.unpack_from("<H", pe, pos + 6)[0]
    optional = struct.unpack_from("<H", pe, pos + 20)[0]
    table = pos + 24 + optional
    require(count > 0 and optional >= 112 and table + count * 40 <= len(pe),
            f"{name}: incomplete PE header")
    for i in range(count):
        size, start = struct.unpack_from("<II", pe, table + i * 40 + 16)
        require(start + size <= len(pe), f"{name}: incomplete PE section")


def ext4_driver(image: bytes, enabled: bool) -> bytes:
    drivers = [(kind, data) for guid, kind, data in files(main_volume(bl33_payload(image)))
               if guid == "75f2b676-d73b-45cb-b7c1-303c7f4e6fd6"]
    require(len(drivers) == int(enabled), "Ext4Dxe count disagrees with ENABLE_EXT4")
    if not enabled:
        return b""
    kind, data = drivers[0]
    images = [pe for section, pe in sections(data) if section == 16]
    require(kind == 7 and len(images) == 1, "expected one Ext4Dxe PE32 driver")
    arm64_executable(images[0], "Ext4Dxe")
    return images[0]


def shell_ping_marker(pe: bytes) -> bool:
    """Distinguish the command argument from pooled suffixes in the shipped AArch64 Shell."""
    ping = "ping\0".encode("utf-16le")
    literals = [s.encode("utf-16le") for s in ("Single stepping\0", "Cascade vector mapping\0")]
    pooled = set()
    offset = pe.find(ping)
    while offset >= 0:
        end = offset + len(ping)
        if not any(end >= len(s) and pe[end - len(s):end] == s for s in literals):
            return True
        pooled.add(offset)
        offset = pe.find(ping, end)
    if not pooled:
        return False

    # GCC merges L"ping" into the PCI or MADT description. In the two
    # maintained GCC builds the constructor addresses that suffix as its
    # first argument (x0). Use section RVAs, not offsets into the raw file.
    header = struct.unpack_from("<I", pe, 60)[0]
    count = struct.unpack_from("<H", pe, header + 6)[0]
    table = header + 24 + struct.unpack_from("<H", pe, header + 20)[0]
    targets = set()
    code = []
    for index in range(count):
        pos = table + 40 * index
        rva, size, raw = struct.unpack_from("<III", pe, pos + 12)
        targets.update(rva + f - raw for f in pooled if raw <= f and f + len(ping) <= raw + size)
        if struct.unpack_from("<I", pe, pos + 36)[0] & 0x20000000:
            code.append((rva, raw, size))
    require(code and len(targets) == len(pooled), "unmapped Shell command string or code")
    pages = {addr & ~4095 for addr in targets}
    for rva, raw, size in code:
        for pc in range(raw, raw + size - 3, 4):
            op = struct.unpack_from("<I", pe, pc)[0]
            if op & 0x1f000000 != 0x10000000:  # ADR or ADRP
                continue
            imm = ((op >> 29) & 3) | (((op >> 5) & 0x7ffff) << 2)
            if imm & (1 << 20):
                imm -= 1 << 21
            address = rva + pc - raw
            if not op & 0x80000000:
                if op & 31 == 0 and address + imm in targets:
                    return True
                continue
            page = (address & ~4095) + (imm << 12)
            if page not in pages:
                continue
            for nxt in range(pc + 4, min(pc + 20, raw + size - 3), 4):
                add = struct.unpack_from("<I", pe, nxt)[0]
                if (add & 0xffc003ff == 0x91000000 | ((op & 31) << 5)
                        and page + ((add >> 10) & 4095) in targets):
                    return True
    return False


def inventory(fv: bytes, stack: bool) -> dict:
    modules = {}
    seen = set()
    for guid, kind, data in files(fv):
        require(guid not in seen, f"duplicate FFS GUID {guid}")
        seen.add(guid)
        parts = list(sections(data))
        require(kind in (2, 5, 7, 9) and all(t in (16, 19, 20, 21, 25) for t, _ in parts),
                f"unsupported FVMAIN file or section in {guid}")
        if kind == 2:  # Freeform tables, keys and other non-executable data.
            require(guid not in KNOWN.values() and all(t in (21, 25) for t, _ in parts),
                    f"unexpected freeform file {guid}")
            continue
        ui = [p for t, p in parts if t == 21]
        require(len(ui) == 1 and ui[0].endswith(b"\0\0"), f"invalid FFS UI section for {guid}")
        try:
            name = ui[0].decode("utf-16le").removesuffix("\0")
        except UnicodeError as exc:
            raise ReconstructionError(f"invalid FFS UI encoding for {guid}") from exc
        require(name and "\0" not in name and name not in modules, f"missing or duplicate module {name}")
        if name in KNOWN or guid in KNOWN.values():
            require(KNOWN.get(name) == guid, f"module name/GUID mismatch: {name} {guid}")
            expected = {"DxeCore": 5, "UiApp": 9, "Shell": 9}.get(name, 7)
            require(kind == expected, f"{name}: wrong FFS file type")
        pe = [p for t, p in parts if t == 16]
        require(pe, f"{name}: no PE32 section")
        arm64_executable(pe[0], name)
        hashes = [sha(p) for p in pe]
        depex = [sha(p) for t, p in parts if t == 19]
        if name == "X86EmulatorDxe":
            # The non-OSI INF can package both common.AARCH64 and common.RISCV64
            # sections in one FFS file. AArch64 must be first and usable.
            require(hashes in ([EMU_ARM], [EMU_ARM, EMU_RISCV])
                    and depex == [EMU_DEPEX] * len(hashes), "unexpected emulator code or DEPEX")
        else:
            require(len(pe) == 1 and hashes[0] not in (EMU_ARM, EMU_RISCV),
                    f"{name}: unexpected executable payload")
        require((name == "RtkUndiDxe") == (hashes == [UNDI]), f"{name}: unexpected UNDI identity")
        if name == "Shell":
            markers = [SHELL_NETWORK1, *[(s + "\0").encode("utf-16le")
                                         for s in ("network1", "ifconfig")]]
            require(all((marker in pe[0]) == stack for marker in markers)
                    and shell_ping_marker(pe[0]) == stack and SHELL_NETWORK2 not in pe[0],
                    "unexpected Shell network HII or command registration markers")
        modules[name] = {"guid": guid, "pe_sha256": hashes, "depex_sha256": depex}
    return modules


def check(image: bytes, board: str, network: str, rtl8126_undi: str, x86_oprom_emulator: str,
          rtl8126_driver: str = "auto") -> dict:
    require(rtl8126_driver in {"auto", "snp", "undi", "off"}, "unknown RTL8126 driver")
    if rtl8126_driver != "auto":
        selected = "on" if rtl8126_driver == "undi" else "off"
        require(rtl8126_undi in ("auto", selected), "inconsistent RTL8126 driver selection")
        rtl8126_undi = selected
    stack = network != "off"
    require(stack or rtl8126_undi != "on", "UNDI requires the network stack")
    undi = stack and rtl8126_undi != "off"
    emulator = x86_oprom_emulator == "on" or (x86_oprom_emulator == "auto" and board == "O6")
    expected = set(ESSENTIAL)
    if stack:
        expected.update(STACK)
    if network in ("auto", "on"):
        expected.update(BOOT)
    if rtl8126_driver == "snp":
        require(stack, "native SNP requires networking")
        expected.add("OrionSnp")
    if undi:
        expected.add("RtkUndiDxe")
    if emulator:
        expected.add("X86EmulatorDxe")

    bl33 = bl33_payload(image)
    modules = inventory(main_volume(bl33), stack)
    actual = modules.keys() & KNOWN.keys()
    require(actual == expected, f"missing {sorted(expected - actual)}, unexpected {sorted(actual - expected)}")
    return {"check": "orion-packaged-network-inventory", "board": board,
            "image_sha256": sha(image), "bl33_sha256": sha(bl33),
            "requested": {**({"rtl8126_driver": rtl8126_driver} if rtl8126_driver != "auto" else {}),
                          "network": network, "rtl8126_undi": rtl8126_undi,
                          "x86_oprom_emulator": x86_oprom_emulator},
            "stack": sorted(actual & STACK.keys()), "boot": sorted(actual & BOOT.keys()),
            "shell_network1": stack, "undi_pci_ids": UNDI_IDS if "RtkUndiDxe" in actual else [],
            "x86_oprom_emulator": "X86EmulatorDxe" in actual,
            "essential": sorted(actual & ESSENTIAL.keys()), "modules": modules}


def read_image(image: Path | None, output: Path | None, receipt: Path | None, board: str) -> bytes:
    if receipt:
        require(output is not None, "--receipt requires --output")
        validated = read_report(receipt)
        output = output.resolve()
        image = evidence_path(output, FULL_IMAGE)
        require(validated.get("firmware_chain_verified") is True
                and validated.get("image") == str(image.relative_to(output))
                and image.parent.parent.name == board and validated.get("size") == FLASH_SIZE,
                "receipt does not match the verified firmware image and board")
    else:
        require(image is not None and output is None, "use --image or --receipt with --output")
    require(image.is_file() and image.stat().st_size == FLASH_SIZE, "missing or invalid full image")
    with image.open("rb") as src:
        data = src.read(FLASH_SIZE + 1)
    if receipt:
        require(sha(data) == validated.get("sha256"), "image differs from verified SHA-256")
    return data


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--image", type=Path, help="standalone full image, no CI chain validation")
    source.add_argument("--receipt", type=Path, help="validate_firmware_ci_artifact.py JSON receipt")
    parser.add_argument("--output", type=Path, help="artifact directory named by the receipt")
    parser.add_argument("--board", choices=("O6", "O6N"), required=True)
    parser.add_argument("--network", choices=("auto", "on", "no-boot", "off"), default="auto")
    parser.add_argument("--rtl8126-driver", choices=("auto", "undi", "snp", "off"), default="auto")
    parser.add_argument("--rtl8126-undi", choices=("auto", "on", "off"), default="auto")
    parser.add_argument("--x86-oprom-emulator", choices=("auto", "on", "off"), default="auto")
    args = parser.parse_args()
    image = read_image(args.image, args.output, args.receipt, args.board)
    report = check(image, args.board, args.network, args.rtl8126_undi, args.x86_oprom_emulator, args.rtl8126_driver)
    report["ci_receipt_bound"] = args.receipt is not None
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main_wrapper(main)
