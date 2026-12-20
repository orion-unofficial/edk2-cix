#!/usr/bin/env python3
"""Join two passive PCI snapshots to a verified full O6 kernel boot capture."""
import argparse
from base64 import b64decode
from collections import Counter
from datetime import datetime
from hashlib import sha256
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


def snapshot(data, boot, *, trial=False):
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
            io = r"[-+]" if trial and number == bus else "-"
            require(len(parts) == 1 and re.search(rf"Control: I/O{io} Mem\+ BusMaster\+", parts[0]), bdf + " command")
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


# Independent offline trial. No change to kernel or ordinary profile admission.
TRIAL_RECEIPT = "f5676283a2ff4776c440915483d030e5b066bd0c782c35d68e6feb5fa1354173"
TRIAL_COMMIT = "9e691c0fc562b53ac8a481bb74b6301185586fdb"
TRIAL_CONFIG = "69dbb25a5d06e10cb209c578fafb48de584be1aaf7dbfe11165c9f741d35ac57"
TRIAL_RELEASE = "7.3.9-cix-o6-acpi-fw1.2-arm64-64k-pci-trial"
TRIAL_DSDT = "11330b3af96b73a04e8eb3b2271c70e42dc862cb6c9d75009315d9c7834af0c0"
TRIAL_TABLES = "d610c27782f06fab4c8d09181c480aab30f460c370acad987b5a5e4f9abcfb6c"


def trial_kit(boot, receipt, digest):
    require(sha256(receipt).hexdigest() == digest == TRIAL_RECEIPT, "private receipt digest")
    kit = json.loads(receipt)
    require(kit["commit"] == TRIAL_COMMIT and kit["kernel_release"] == TRIAL_RELEASE and
            kit["image_sha256"] == boot["image_sha256"] and kit["embedded"] == boot["embedded_aml"] and
            re.fullmatch("[0-9a-f]{64}", kit["notes_sha256"]) and kit["notes_sha256"] == boot["kernel_notes_sha256"] and
            kit["config_sha256"] == TRIAL_CONFIG and
            all(boot.get(k) in (None, TRIAL_CONFIG) for k in ("running_config_sha256", "installed_config_sha256")),
            "private build identity")


def trial_tables(boot):
    overlay = boot["embedded_aml"]
    identity = sha256(json.dumps(overlay, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    require(len(overlay) == 18 and overlay["DSDT.aml"] == TRIAL_DSDT and identity == TRIAL_TABLES,
            "unexpected trial AML set")
    loaded = Counter()
    for table in boot["tables"].values():
        if table["sha256"] in overlay.values():
            raw = b64decode(table["aml_base64"], validate=True)
            require(sha256(raw).hexdigest() == table["sha256"], "loaded table hash mismatch")
            loaded[table["sha256"]] += 1
    require(all(boot["checks"]["loaded_" + k] is True and loaded[v] == 1 for k, v in overlay.items()),
            "missing or duplicate loaded trial table")


def disabled_bridge(section, rid):
    # PCI_COMMAND_IO may be inherited even after Linux disabled the window.
    # Require the decoded register pair independently of sysfs assignments.
    line, = re.findall(r"^\s*I/O behind bridge:\s*(.+)$", section, re.M)
    bounds = re.match(r"([0-9a-f]+)-([0-9a-f]+)\b", line)
    require((int(bounds[1], 16) > int(bounds[2], 16)) if bounds else line.startswith("[disabled]"),
            rid + " bridge I/O forwarding")
    return "Control: I/O+" in section


def zero_window(section, rid, registers):
    """Recognise only the observed stock Type 1 readback. Closure remains unknown."""
    bus = rid.split(":")[1]
    raw, command_word, base, limit, upper = registers[bus]
    header = bytes.fromhex(raw)
    require(len(header) == 64 and header[:6] == bytes.fromhex("cd1700010704")
            and header[14] & 0x7f == 1 and header[24] == int(bus, 16)
            and header[28:30] == bytes(2) and header[48:52] == bytes(4)
            and (command_word, base, limit, upper) == ("0x407", "0x0", "0x0", "00000000")
            and "Control: I/O+ Mem+ BusMaster+" in section, rid + " unexpected I/O readback")


def trial_resources(data, overlay, registers=None):
    """Validate both sides of each bridge and track the actual assigned spans."""
    devices = {d["bdf"]: d for d in data["devices"]}
    cfg = command(data, "lspci_configuration")
    actual = Counter(t["sha256"] for t in data["acpi_sha256"].values())
    require(all(actual[v] == 1 for k, v in overlay.items() if k != "MPAM.aml"), "snapshot AML")
    spans, retained = {}, []
    for index, (_, _, _, bars) in enumerate(ENDPOINTS):
        bus = ROOTS[index][2]
        rid = f"0000:{bus:02x}:00.0"
        eid = f"0000:{bus+1:02x}:00.0"
        root, = re.findall(rf"^{re.escape(rid)} .*?(?=^\S|\Z)", cfg, re.M | re.S)
        if registers is not None and "I/O behind bridge:" not in root:
            zero_window(root, rid, registers)
            retained.append((rid, "zero readback, forwarding unresolved"))
        elif disabled_bridge(root, rid):
            retained.append((rid, "disabled window"))
        section, = re.findall(rf"^{re.escape(eid)} .*?(?=^\S|\Z)", cfg, re.M | re.S)
        require(re.search(r"\bMSI(?:-X)?:\s+Enable\+", section), eid + " MSI disabled")
        lines = devices[rid]["resource"].splitlines()
        # Linux PCI_BRIDGE_RESOURCES follows the six BARs, ROM and six VF BARs.
        # Keep unassigned/disabled I/O metadata distinct from a live window.
        require(len(lines) == 17, rid + " bridge resources")
        bridges = []
        for line in lines[13:17]:
            lo, hi, flags = (int(value, 16) for value in line.split())
            if flags & 0x30000000 or not flags:
                continue
            require(not flags & 0x100, rid + " assigned I/O window")
            if flags & 0x200:
                require(any(w.kind.startswith("mem") and w.cpu <= lo <= hi < w.cpu + w.length
                            for w in expected(index, "memory")), rid + " memory window")
                bridges.append((lo, hi, flags))
        spans[rid] = bridges
        lines = devices[eid]["resource"].splitlines()
        for line in lines[:6]:
            flags = int(line.split()[2], 16)
            require(not flags & 0x100 or flags & 0x30000000, eid + " assigned I/O BAR")
        used = []
        for bar in bars:
            lo, hi, flags = (int(value, 16) for value in lines[bar].split())
            require(sum(a <= lo <= hi <= b for a, b, _ in bridges) == 1 and
                    all(hi < a or lo > b for a, b, _ in used), f"{eid} BAR{bar} forwarding")
            used.append((lo, hi, flags))
        spans[eid] = used
    return spans, retained


def check(boot, initial, final, previous, release, image, *, receipt=None, digest=None, registers=None):
    pci_trial = receipt is not None
    require(pci_trial == (digest is not None), "trial requires both receipt and independent digest")
    admitted = (release == TRIAL_RELEASE if pci_trial else
                re.fullmatch(r"(6\.18|7\.3)\.\d+-cix-o6-acpi-fw1\.2-arm64-64k", release))
    require(UUID(previous) != UUID(boot["boot_id"]) and boot["release"] == release and
            admitted, "expected new full O6 boot")
    require(re.fullmatch("[0-9a-f]{64}", image) and image == boot["image_sha256"], "expected kernel digest")
    required = BOOT_CHECKS - {"config_matches_ci_package"} if pci_trial else BOOT_CHECKS
    require("capture_error" not in boot and required <= boot["checks"].keys() and
            all(v is True for v in boot["checks"].values()) and boot["hifi5_ownership"]["admitted"] is True,
            "kernel admission")
    require(datetime.fromisoformat(initial["captured_at_utc"]) < datetime.fromisoformat(final["captured_at_utc"]),
            "observation order")
    if pci_trial:
        trial_tables(boot)
        trial_kit(boot, receipt, digest)
        first, last = registers if registers is not None else (None, None)
        spans = trial_resources(initial, boot["embedded_aml"], first)
        require(spans == trial_resources(final, boot["embedded_aml"], last), "PCI allocation or bridge command changed")
    a, b = (snapshot(d, boot, trial=pci_trial) for d in (initial, final))
    require(a.keys() == b.keys(), "device membership changed")
    busy = set()
    for key in a:
        delta = [y - x for x, y in zip(a[key], b[key], strict=True)]
        require(min(delta) >= 0, key[0] + " counters reset")
        if min(delta) > 0:
            busy.add(key[0])
    require({"0000:c1:00.0", "0000:91:00.0"} <= busy, "HBA and NVMe read activity required")
    require(busy.intersection({"0000:01:00.0", "0000:31:00.0"}), "two-way Ethernet traffic required")
    if pci_trial:
        allocations, retained = spans
        for rid, state in retained:
            print(rid, "retained bridge I/O+,", state, file=sys.stderr)
        for index, (base, _, bus, *_) in enumerate(ROOTS):
            eid = f"0000:{bus+1:02x}:00.0"
            for bar, (lo, hi, _) in zip(ENDPOINTS[index][3], allocations[eid], strict=True):
                if base <= lo < base + 0x200000:
                    print(eid, f"BAR{bar} assigned {lo:#x}-{hi:#x} in restored aperture", file=sys.stderr)
    return sorted(busy)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("boot", "initial", "final"):
        parser.add_argument(name, type=Path)
    for name in ("previous", "release", "image"):
        parser.add_argument("--" + name, required=True)
    parser.add_argument("--pci-trial", type=Path, metavar="RECEIPT", help="9e691c0fc private-build.json")
    parser.add_argument("--receipt-sha256", help="independently verified trial receipt digest")
    parser.add_argument("--bridge-registers", type=Path, nargs=2, metavar=("INITIAL", "FINAL"),
                        help="stock trial raw Type 1 captures when lspci omits bridge port bounds")
    args = parser.parse_args()
    try:
        inputs = (json.loads(p.read_text()) for p in (args.boot, args.initial, args.final))
        receipt = args.pci_trial.read_bytes() if args.pci_trial else None
        captures = [json.loads(p.read_bytes()) for p in args.bridge_registers] if args.bridge_registers else None
        busy = check(*inputs, args.previous, args.release, args.image, receipt=receipt, digest=args.receipt_sha256,
                     registers=captures)
        print("Read or bidirectional traffic observed on", *busy)
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError) as error:
        sys.exit(f"PCI check failed: {error}")
