#!/usr/bin/env python3
"""Read-only PCIe/SMMUv3 snapshot and offline IORT/event decoder.

No config writes, MMIO access, tracing setup, driver binding or boot changes.
RIDs calculated here are not a substitute for the kernel's DMA alias list;
use pcie_smmu_kernel_state.py with matching debug information for that list.
"""

from __future__ import annotations

import argparse
import base64
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import struct
import subprocess


EVENTS = {
    0x01: "F_UUT", 0x02: "C_BAD_STREAMID", 0x03: "F_STE_FETCH",
    0x04: "C_BAD_STE", 0x05: "F_BAD_ATS_TREQ", 0x06: "F_STREAM_DISABLED",
    0x07: "F_TRANSL_FORBIDDEN", 0x08: "C_BAD_SUBSTREAMID", 0x09: "F_CD_FETCH",
    0x0A: "C_BAD_CD", 0x0B: "F_WALK_EABT", 0x10: "F_TRANSLATION",
    0x11: "F_ADDR_SIZE", 0x12: "F_ACCESS", 0x13: "F_PERMISSION",
}
BDF = re.compile(r"^[0-9a-fA-F]{4}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-7]$")


def requester_id(bdf: str) -> int:
    if not BDF.fullmatch(bdf):
        raise ValueError(f"invalid BDF: {bdf}")
    _, bus, slot = bdf.split(":")
    dev, fn = slot.split(".")
    if int(dev, 16) > 31:
        raise ValueError(f"invalid device number: {bdf}")
    return int(bus, 16) << 8 | int(dev, 16) << 3 | int(fn)


def parse_iort(data: bytes) -> dict:
    if len(data) < 48 or data[:4] != b"IORT":
        raise ValueError("not an IORT table")
    length = struct.unpack_from("<I", data, 4)[0]
    if not 48 <= length <= len(data):
        raise ValueError("invalid IORT length")
    table = data[:length]  # GenFw containers may have trailing alignment bytes.
    count, offset = struct.unpack_from("<II", table, 36)
    if offset < 48 or count > (length - 48) // 16:
        raise ValueError("invalid IORT node array")
    nodes = []
    for _ in range(count):
        if offset + 16 > length:
            raise ValueError("truncated IORT node")
        kind, size, revision, identifier, nmap, moff = struct.unpack_from(
            "<BHBI2I", table, offset)
        if size < 16 or offset + size > length:
            raise ValueError("invalid IORT node size")
        if nmap and (moff < 16 or moff + nmap * 20 > size):
            raise ValueError("invalid IORT mappings")
        node = dict(offset=offset, type=kind, revision=revision,
                    identifier=identifier, mappings=[])
        for i in range(nmap):
            vals = struct.unpack_from("<5I", table, offset + moff + 20 * i)
            node["mappings"].append(dict(zip(
                ("input_base", "id_count_minus_one", "output_base", "reference", "flags"), vals)))
        if kind == 2:
            if size < 32:
                raise ValueError("short PCI root complex")
            node["ats_attribute"], node["segment"] = struct.unpack_from("<II", table, offset + 24)
        elif kind == 4:
            if size < 68:
                raise ValueError("short SMMUv3 node")
            node["base"], node["flags"] = struct.unpack_from("<QI", table, offset + 16)
        nodes.append(node)
        offset += size
    if offset != length:
        raise ValueError("IORT nodes do not cover declared table length")
    refs = {n["offset"] for n in nodes}
    if any(m["reference"] not in refs for n in nodes for m in n["mappings"]):
        raise ValueError("IORT mapping references a missing node")
    return dict(length=length, revision=table[8], checksum_valid=sum(table) % 256 == 0,
                sha256=hashlib.sha256(table).hexdigest(), nodes=nodes)


def map_rid(iort: dict, segment: int, rid: int) -> dict:
    """Follow ordinary range mappings; fail explicitly on ambiguity/SINGLE RCs."""
    nodes = {n["offset"]: n for n in iort["nodes"]}
    roots = [n for n in nodes.values() if n["type"] == 2 and n["segment"] == segment]
    if len(roots) != 1:
        raise ValueError(f"expected one root complex for segment {segment}")
    node, sid, visited = roots[0], rid, set()
    while node["type"] not in (0, 3, 4):
        if node["offset"] in visited:
            raise ValueError("IORT mapping cycle")
        visited.add(node["offset"])
        matches = [m for m in node["mappings"] if m["input_base"] <= sid <=
                   m["input_base"] + m["id_count_minus_one"]]
        if len(matches) != 1 or matches[0]["flags"]:
            raise ValueError("unsupported or ambiguous IORT mapping")
        mapping = matches[0]
        sid += mapping["output_base"] - mapping["input_base"]
        if sid > 0xFFFFFFFF:
            raise ValueError("IORT output ID overflow")
        node = nodes[mapping["reference"]]
    return dict(id=sid, target_type=node["type"], smmu_base=node.get("base"),
                interpretation="StreamID" if node["type"] in (3, 4) else "MSI DeviceID only")


def decode_event(words: list[int]) -> dict:
    if len(words) != 4 or any(w < 0 or w >= 1 << 64 for w in words):
        raise ValueError("an event requires four unsigned 64-bit words")
    code = words[0] & 255
    return dict(code=code, name=EVENTS.get(code, "UNKNOWN"), sid=words[0] >> 32,
                ssid=(words[0] >> 12) & 0xFFFFF, ssid_valid=bool(words[0] & (1 << 11)),
                raw=[f"0x{w:016x}" for w in words],
                address_word=f"0x{words[2]:016x}",
                note="Field validity depends on event type; zero address is not proof of DMA to zero.")


def decode_log(log: str) -> list[dict]:
    # Key by SMMU device name: do not mix interleaved queues or incomplete events.
    pending, events = {}, []
    for line in log.splitlines():
        match = re.search(r"arm-smmu-v3\s+(\S+):\s+(.*)$", line)
        if not match:
            continue
        name, body = match.groups()
        header = re.fullmatch(r"event 0x([0-9a-fA-F]+) received:.*", body)
        word = re.fullmatch(r"\s*(0x[0-9a-fA-F]{16})\s*", body)
        if header:
            # Reserve the position immediately. A new header for this SMMU
            # leaves the earlier partial record intact, including its timestamp.
            event = dict(device=name, header_line=line, header_code=int(header[1], 16),
                         raw=[], incomplete=True)
            events.append(event)
            pending[name] = event
        elif word and name in pending:
            event = pending[name]
            event["raw"].append(word[1].lower())
            if len(event["raw"]) == 4:
                event.update(decode_event([int(w, 16) for w in event["raw"]]))
                event["header_matches"] = event["code"] == event["header_code"]
                del event["incomplete"]
                del pending[name]
    return events


def command(args: list[str]) -> dict:
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=30, check=False)
        return dict(argv=args, returncode=p.returncode, stdout=p.stdout, stderr=p.stderr)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return dict(argv=args, error=str(exc))


def collect(root: Path) -> dict:
    errors, devices = [], []

    def read(path: str) -> str | None:
        try:
            return (root / path).read_text().strip()
        except OSError as exc:
            errors.append(dict(path=path, error=str(exc)))
            return None

    for path in sorted((root / "sys/bus/pci/devices").glob("*")):
        if not BDF.fullmatch(path.name):
            continue
        rec = dict(bdf=path.name, rid=requester_id(path.name), sysfs_path=str(path.resolve()))
        for attr in ("vendor", "device", "class", "revision", "enable", "power/runtime_status", "resource"):
            rec[attr] = read(str(path.relative_to(root) / attr))
        for attr in ("driver", "iommu_group"):
            link = path / attr
            rec[attr] = link.resolve().name if link.is_symlink() else None
        group = path / "iommu_group"
        rec["group_members"] = sorted(p.name for p in (group / "devices").glob("*"))
        rec["group_type"] = read(str(path.relative_to(root) / "iommu_group/type")) if group.is_symlink() else None
        rec["interfaces"] = sorted(p.name for p in (path / "net").glob("*"))
        rec["disk_stats"] = {
            disk.name: read(str(disk.relative_to(root) / "stat"))
            for disk in (root / "sys/block").glob("*") if path.resolve() in disk.resolve().parents
        }
        rec["dma_aliases"] = "unavailable via standard sysfs; collect kernel-state separately"
        devices.append(rec)
    result = dict(captured_at_utc=datetime.now(timezone.utc).isoformat(),
                  devices=devices, cmdline=read("proc/cmdline"),
                  kernel=read("proc/version"), boot_id=read("proc/sys/kernel/random/boot_id"),
                  interrupts=read("proc/interrupts"), errors=errors)
    result["firmware"] = {key: read(f"sys/class/dmi/id/{key}") for key in
                          ("board_name", "board_version", "bios_version", "bios_date")}
    result["release"] = read("proc/sys/kernel/osrelease")
    result["ioports"] = read("proc/ioports")
    result["acpi_roots"] = {
        dev.name: dict(path=read(str(dev.relative_to(root) / "path")),
                       status=read(str(dev.relative_to(root) / "status")),
                       physical=sorted(p.resolve().name for p in dev.glob("physical_node*") if p.is_symlink()))
        for hid in ("PNP0A08", "CIXH2020") for dev in (root / "sys/bus/acpi/devices").glob(hid + ":*")
    }
    result["acpi_sha256"] = {}
    for table in sorted((root / "sys/firmware/acpi/tables").glob("*")):
        if table.name in ("DSDT", "IORT", "MCFG", "PPTT") or table.name.startswith("SSDT"):
            try:
                raw = table.read_bytes()
                result["acpi_sha256"][table.name] = dict(
                    id=raw[16:24].decode("ascii", "replace").strip(" \0"),
                    sha256=hashlib.sha256(raw).hexdigest())
            except OSError as exc:
                errors.append(dict(path=str(table), error=str(exc)))
    try:
        raw = (root / "sys/firmware/acpi/tables/IORT").read_bytes()
        result["iort_raw_base64"] = base64.b64encode(raw).decode("ascii")
        result["iort"] = parse_iort(raw)
        for rec in devices:
            try:
                rec["rid_mapping"] = map_rid(result["iort"], int(rec["bdf"][:4], 16), rec["rid"])
            except ValueError as exc:
                rec["rid_mapping_error"] = str(exc)
    except (OSError, ValueError) as exc:
        result["iort_error"] = str(exc)
    if root == Path("/"):
        result["lspci_topology"] = command(["lspci", "-D", "-t", "-nn"])
        result["lspci_configuration"] = command(["lspci", "-D", "-nn", "-vv"])
        result["dmesg"] = command(["dmesg", "--color=never"])
        result["events"] = (decode_log(result["dmesg"]["stdout"])
                            if result["dmesg"].get("returncode") == 0 else None)
        result["links"] = command(["ip", "-json", "-stats", "link", "show"])
        result["block_devices"] = command(["lsblk", "--json", "-o", "NAME,TYPE,SIZE,TRAN,FSTYPE,MOUNTPOINTS"])
    if read("proc/sys/kernel/random/boot_id") != result["boot_id"]:
        raise ValueError("boot changed during collection")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--collect", action="store_true", help="read local Linux state to stdout")
    parser.add_argument("--root", type=Path, default=Path("/"), help="offline sysfs/proc fixture root")
    parser.add_argument("--iort", type=Path, help="decode a saved binary IORT")
    parser.add_argument("--bdf", action="append", default=[], help="calculate a RID and IORT mapping")
    parser.add_argument("--events", type=Path, help="decode a saved dmesg log")
    parser.add_argument("--kernel-state", type=Path, help="join a drgn kernel RAM snapshot")
    args = parser.parse_args()
    result = {}
    if args.collect:
        root = args.root.resolve()
        if args.iort:
            parser.error("--collect already calculates device mappings from its own IORT")
        if args.events and root == Path("/"):
            parser.error("a saved --events log cannot replace events from a live collection")
        result = collect(root)
    if args.iort:
        result["iort"] = parse_iort(args.iort.read_bytes())
    if args.events:
        result["events"] = decode_log(args.events.read_text())
    if args.kernel_state:
        result["kernel_state"] = json.loads(args.kernel_state.read_text())
        for rec in result["kernel_state"]["devices"]:
            if ("iort" not in result or "calculated_dma_aliases" not in rec or
                    rec.get("snapshot_consistent") is not True):
                continue
            try:
                mapped = [map_rid(result["iort"], int(rec["bdf"][:4], 16), rid)
                          for rid in rec["calculated_dma_aliases"]]
                rec["alias_mappings"] = mapped
                if all(m["interpretation"] == "StreamID" for m in mapped):
                    rec["aliases_match_fwspec"] = (sorted(m["id"] for m in mapped) == sorted(rec["fwspec_ids"])
                                                   if "fwspec_ids" in rec else None)
            except ValueError as exc:
                rec["alias_mapping_error"] = str(exc)
    for bdf in args.bdf:
        rid = requester_id(bdf)
        mapping = map_rid(result["iort"], int(bdf[:4], 16), rid) if "iort" in result else None
        result.setdefault("calculated", []).append(dict(bdf=bdf, rid=rid, mapping=mapping))
    if not result:
        parser.error("select --collect, --iort, --events or --bdf")
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
