#!/usr/bin/env python3
"""Join two passive PCI snapshots to a verified full O6 kernel boot capture."""
import argparse
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
import re
import sys
from uuid import UUID

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ci.orion_pcie import ROOTS, expected
from diagnostics.diagnose_pcie_smmu import decode_log

# Fully populated O6, ordered by PCI0..4. Only required memory BARs.
ENDPOINTS = (("0x1000", "0x0097", "mpt3sas", (1, 3)),
             ("0x144d", "0xa809", "nvme", (0,)),
             ("0x10ec", "0xb852", "rtw89_8852be", (2,)),
             ("0x10ec", "0x8126", "r8126", (2, 4)),
             ("0x10ec", "0x8126", "r8126", (2, 4)))
BOOT_CHECKS = {"same_boot", "boot_log_available", "release", "o6_dmi_identity", "64k_pages",
               "expected_image", "live_kernel_notes_in_image", "embedded_o6_profile",
               "logged_aml_selection", "acpi_tables_available", "known_root_partition",
               "config_matches_ci_package", "strict_nvme_dma_with_msi"}
FAULT = re.compile(r"allocatable I/O window|arm-smmu.*(?:fault|error|overflow|timeout)|"
                   r"PCIe Bus Error|AER:.*(?:error|fatal)|I/O error, dev|NETDEV WATCHDOG|"
                   r"SError|Oops:|BUG:|Call trace:|kernel panic", re.I)


def require(ok, what):
    if not ok:
        raise ValueError(what)


def command(snapshot, name):
    record = snapshot[name]
    require(record["returncode"] == 0, name)
    return record["stdout"]


def resources(log, index):
    bus = ROOTS[index][2]
    entries = re.findall(rf"pci_bus 0000:{bus:02x}: root bus resource \[([^\]]+)\](.*)", log)
    actual = []
    for entry, tail in entries:
        match = re.fullmatch(r"(mem|bus)\s+([0-9a-fx]+)-([0-9a-fx]+)(?: window)?", entry)
        require(match and not tail.strip(), f"PCI{index} extra or translated resource {entry}")
        actual.append((match[1], int(match[2], 16), int(match[3], 16)))
    windows = expected(index, "memory")
    require(sorted(actual) == sorted((w.kind[:3], w.cpu, w.cpu + w.length - 1) for w in windows),
            f"PCI{index} incomplete or incorrect bus/MMIO resources")
    return [w for w in windows if w.kind.startswith("mem")]


def snapshot(data, boot):
    require(data["boot_id"] == boot["boot_id"] and data["release"] == boot["release"], "boot identity")
    require(data["firmware"]["board_name"] == "Radxa Orion O6" and data["firmware"]["bios_version"] == "1.2.4",
            "firmware identity")
    require(data["errors"] == [] and data["events"] == [], "collection errors or SMMU events")
    log = command(data, "dmesg")
    require(not decode_log(log) and not FAULT.search(log), "I/O quirk or kernel fault")
    actual = Counter(t["sha256"] for t in data["acpi_sha256"].values())
    for table in ("DSDT", "ORIONO6", "IORT", "PPTT"):
        digest = boot["embedded_aml"][table + ".aml"]
        require(re.fullmatch("[0-9a-f]{64}", digest) and actual[digest] == 1 and
                boot["checks"]["loaded_" + table + ".aml"] is True, table + " admission")
    roots = {r["path"]: r for r in data["acpi_roots"].values()}
    require(len(roots) == len(data["acpi_roots"]) == 10, "ACPI root inventory")
    devices = {d["bdf"]: d for d in data["devices"]}
    require(len(devices) == len(data["devices"]) == 10, "populated PCI inventory")
    cfg = command(data, "lspci_configuration")
    links = {item["ifname"]: item for item in json.loads(command(data, "links"))}
    counters = {}
    for index, (vendor, device, driver, bars) in enumerate(ENDPOINTS):
        bus = ROOTS[index][2]
        active = roots[f"\\_SB_.PCI{index}"]
        other = roots[f"\\_SB_.PRC{index}"]
        require(active["status"] == "15" and active["physical"] == [f"pci0000:{bus:02x}"] and
                other["status"] == "0" and other["physical"] == [], f"PCI{index} model")
        windows = resources(log, index)
        for number in (bus, bus + 1):
            bdf = f"0000:{number:02x}:00.0"
            d = devices[bdf]
            wanted = ("0x17cd", "0x0100", "pcieport") if number == bus else (vendor, device, driver)
            require((d["vendor"], d["device"], d["driver"]) == wanted, bdf + " binding")
            require(d["group_type"] == "DMA" and bdf in d["group_members"] and
                    d["rid_mapping"]["smmu_base"] == 0xb010000 and d["rid_mapping"]["target_type"] == 4 and
                    d["rid_mapping"]["id"] == number << 8, bdf + " translation")
            parts = re.findall(rf"^{re.escape(bdf)} .*?(?=^\S|\Z)", cfg, re.M | re.S)
            require(len(parts) == 1 and re.search(r"Control: I/O- Mem\+ BusMaster\+", parts[0]), bdf + " command")
        lines = d["resource"].splitlines()
        for bar in bars:
            start, end, flags = (int(v, 16) for v in lines[bar].split())
            require(flags & 0x200 and not flags & (0x100 | 0x30000000) and
                    any(w.cpu <= start <= end < w.cpu + w.length for w in windows), f"{bdf} BAR{bar}")
        if index < 2:
            require(d["disk_stats"], bdf + " missing block device")
            for disk, stats in d["disk_stats"].items():
                counters[(bdf, disk)] = (int(stats.split()[2]),)
        else:
            require(d["interfaces"], bdf + " missing network interface")
            for name in d["interfaces"]:
                link = links[name]
                stats = link.get("stats64", link.get("stats"))
                counters[(bdf, name)] = tuple(int(stats[k]["bytes"]) for k in ("rx", "tx"))
    return counters


def check(boot, initial, final, previous, release, image):
    require(UUID(previous) != UUID(boot["boot_id"]) and boot["release"] == release and
            re.fullmatch(r"(6\.18|7\.3)\.\d+-cix-o6-acpi-fw1\.2-arm64-64k", release), "expected new full O6 boot")
    require(re.fullmatch("[0-9a-f]{64}", image) and image == boot["image_sha256"], "expected kernel digest")
    require("capture_error" not in boot and BOOT_CHECKS <= boot["checks"].keys() and
            all(v is True for v in boot["checks"].values()) and boot["hifi5_ownership"]["admitted"] is True,
            "kernel admission")
    require(datetime.fromisoformat(initial["captured_at_utc"]) < datetime.fromisoformat(final["captured_at_utc"]),
            "observation order")
    a, b = (snapshot(d, boot) for d in (initial, final))
    require(a.keys() == b.keys(), "device membership changed")
    busy = set()
    for key in a:
        delta = [y - x for x, y in zip(a[key], b[key], strict=True)]
        require(min(delta) >= 0, key[0] + " counters reset")
        if min(delta) > 0:
            busy.add(key[0])
    require({"0000:c1:00.0", "0000:91:00.0"} <= busy, "HBA and NVMe read activity required")
    require(busy.intersection({"0000:01:00.0", "0000:31:00.0"}), "two-way Ethernet traffic required")
    return sorted(busy)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("boot", "initial", "final"):
        parser.add_argument(name, type=Path)
    for name in ("previous", "release", "image"):
        parser.add_argument("--" + name, required=True)
    args = parser.parse_args()
    try:
        inputs = (json.loads(p.read_text()) for p in (args.boot, args.initial, args.final))
        print("Read or bidirectional traffic observed on", *check(*inputs, args.previous, args.release, args.image))
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError) as error:
        sys.exit(f"PCI check failed: {error}")
