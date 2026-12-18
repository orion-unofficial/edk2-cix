"""Check each maintained lift, compile identical board memory sources only once."""
import json
import re
from pathlib import Path
import subprocess
import tempfile
import unittest

from build.validate_bootloader1 import CIX, STOCK
from ci.firmware_ci_matrix import maintained_lifts
from diagnostics.inspect_ddr_config import identity, memory_config
from experimental.sky1_se.vendor_trial import request
from integration.source_porting import git_blob_bytes_batch
from source_lifecycle import tree_entries

ROOT = Path(__file__).resolve().parents[2]
BOARDS = json.loads((ROOT / "config/policies.json").read_text())["firmware_qualification_policy"]["boards"]
PLAT = "edk2-platforms/Platform/"
ORION = PLAT + "Radxa/Orion/"
SOC = PLAT + "CIX/Sky1/Drivers/AcpiSocTables/"
MBX = SOC + "Dsdt-Mailbox.asl"
DST = SOC + "Dsdt-dst.asl"


def effective(ref, paths):
    layers = ("src/", "custom/overlay/")
    entries = tree_entries(ROOT, ref, [layer + path for layer in layers for path in paths])
    result = {}
    for layer in layers:
        for path, entry in entries.items():
            if path.startswith(layer):
                if entry.mode not in ("100644", "100755"):
                    raise ValueError(f"unexpected source mode for {path}")
                result[path[len(layer):]] = entry.object_id
    return result


def build_config(objects, flags):
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        blobs = git_blob_bytes_batch(ROOT, objects.values())
        for name, oid in objects.items():
            path = root / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_bytes(blobs[oid])
        build = subprocess.run(["make", "-s", "CFLAG:=" + flags], cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        if build.returncode:
            raise RuntimeError(build.stdout.decode(errors="replace"))
        return (root / "memory_config.bin").read_bytes()


class EccLifts(unittest.TestCase):
    def check_routes(self, mailbox, dst):
        # Source prerequisites only. The provider must check actual ACPI resources.
        def device(text, name):
            text = re.sub(rb"/\*.*?\*/|//[^\n]*", b"", text, flags=re.S)
            pieces = re.sub(rb"\s+", b"", text).decode().split("Device(")
            result, = [p for p in pieces[1:] if p.startswith(name + ")")]
            return result

        client = device(dst, "DSMC")
        for part in ('Name(_HID,"PRP0001")', 'Name(_UID,0x11)', 'Name(_STA,0x3)',
                     '"compatible","cix,cix_se2ap_mbox"', '"mbox-names",Package(){"tx4","rx4"}',
                     '"mboxes",Package(4){MBX0,10,MBX1,9}'):
            self.assertIn(part, client)
        for i in range(2):
            block = device(mailbox, f"MBX{i}")
            for part in ('Name(_HID,"CIXHA001")', f'Name(_UID,0x{i})', 'Name(_STA,0xF)',
                         f'Memory32Fixed(ReadWrite,0x050{6+i}0000,0x10000)', f'"cix,mbox_dir",0x{i}',
                         '"#mbox-cells",0x1'):
                self.assertIn(part, block)
        for i in range(4):
            block = device(dst, f"DCT{i}")
            self.assertIn(f'"channel_id",0x{i}', block)
            self.assertIn('"compatible","cadence,ddr_ctrl"', block)

    def test_inventory(self):
        checked, routes, payloads, recipes = set(), set(), set(), {}
        bl1 = [path.removeprefix("src/") for path in (CIX, STOCK)]
        paths = [ORION + board + "/mem_config/" for board in BOARDS]
        for family, release, ref in maintained_lifts(ROOT):
            data = effective(ref, [*paths, MBX, DST, "Makefile", *bl1])
            for path in bl1:
                oid = data[path]
                if oid not in payloads:
                    se = identity(git_blob_bytes_batch(ROOT, [oid])[oid])
                    self.assertTrue(se["se_generation"].startswith("radxa-"), (ref, path, se))
                    payloads.add(oid)
            recipe = data["Makefile"]
            if recipe not in recipes:
                body = git_blob_bytes_batch(ROOT, [recipe])[recipe].decode()
                frequency, = re.findall(r"^MEM_CFG_MEMFREQ\s*\?=\s*(\d+)$", body, re.M)
                extra = dict(re.findall(r"^(O6N?)_MEM_CFG_FLAGS\s*:=\s*(.+)$", body, re.M))
                self.assertIn('CFLAG:="-DMEM_CFG_MEMFREQ=$(MEM_CFG_MEMFREQ)', body)
                if extra:
                    self.assertIn("$($*_MEM_CFG_FLAGS)", body)
                    self.assertEqual(extra, {"O6N": "-DORION_O6N_HYNIX_DDR5000"})
                recipes[recipe] = (f"-DMEM_CFG_MEMFREQ={frequency}", extra)
            pair = data[MBX], data[DST]
            if pair not in routes:
                routes.add(pair)
                with self.subTest(family=family, release=release, route=pair):
                    blobs = git_blob_bytes_batch(ROOT, pair)
                    self.check_routes(*(blobs[oid] for oid in pair))
            for board, prefix in zip(BOARDS, paths, strict=True):
                group = {p[len(prefix):]: oid for p, oid in data.items() if p.startswith(prefix)}
                base, extra = recipes[recipe]
                for flags in sorted({base, (base + " " + extra.get(board, "")).strip()}):
                    key = (flags, tuple(sorted(group.items())))
                    if key in checked:
                        continue
                    checked.add(key)
                    with self.subTest(family=family, release=release, board=board, flags=flags):
                        self.assertIn("Makefile", group)
                        config = build_config(group, flags)
                        for value in (0, 1):
                            result = memory_config(request(config, value))
                            self.assertEqual(result["bset"]["overrides"]["MemIEcc"], value)
        self.assertTrue(checked)
