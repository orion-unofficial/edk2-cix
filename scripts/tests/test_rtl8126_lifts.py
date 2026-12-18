"""Exercise the selected DXE exit implementation and each private board overlay."""

import json
from pathlib import Path
import posixpath
import re
import tempfile
import unittest

from ci.firmware_ci_matrix import maintained_lifts
from experimental.rtl8126 import exit_core, overlay
from integration.source_porting import git_blob_bytes_batch
from source_lifecycle import tree_entries

ROOT = Path(__file__).resolve().parents[2]
DXE = "edk2/MdeModulePkg/Core/Dxe/"
SOC = "edk2-platforms/Platform/CIX/Sky1/"
BOARD = "edk2-platforms/Platform/Radxa/Orion/{0}/{0}"
BOARDS = json.loads((ROOT / "config/policies.json").read_text())["firmware_qualification_policy"]["boards"]


def effective(ref):
    paths = [DXE + path for path in exit_core.FILES]
    paths += ["edk2/MdePkg/MdePkg.dec", SOC + "Sky1Define.dsc.inc"]
    for ext in (".dsc", ".fdf"):
        paths.append(SOC + "Sky1Common" + ext + ".inc")
        paths.extend(BOARD.format(b) + ext for b in BOARDS)
    entries = tree_entries(ROOT, ref, [layer + p for p in paths for layer in ("src/", "custom/overlay/")])
    blobs = git_blob_bytes_batch(ROOT, (e.object_id for e in entries.values()))
    result = {}
    for p in paths:
        entry = entries.get("custom/overlay/" + p) or entries["src/" + p]
        if entry.mode == "120000":
            target = posixpath.normpath(posixpath.join(posixpath.dirname(entry.path), blobs[entry.object_id].decode()))
            if target != "src/" + p:
                raise ValueError(f"unreviewed overlay target {target}")
            entry = entries[target]
        result[p] = blobs[entry.object_id]
    return result


class ExitTests(unittest.TestCase):
    def test_lifts(self):
        cores, platforms = set(), set()
        for family, base, ref in maintained_lifts(ROOT):
            with self.subTest(family=family, base=base, ref=ref):
                data = effective(ref)
                self.assertRegex(data[SOC + "Sky1Define.dsc.inc"], rb"DEFINE\s+DIAGS_KERNEL_ENABLE\s*=\s*FALSE\b")
                for ext in (".dsc", ".fdf"):
                    common = data[SOC + "Sky1Common" + ext + ".inc"]
                    self.assertRegex(common, rb"!if \$\(DIAGS_KERNEL_ENABLE\) == TRUE\s+"
                                     rb"(?:INF )?Edk2OverridePkg/MdeModulePkg/Core/Dxe/DxeMain.inf"
                                     rb"[^!]+!else\s+(?:INF )?MdeModulePkg/Core/Dxe/DxeMain.inf\s")
                for board in BOARDS:
                    dsc, fdf = (data[BOARD.format(board) + ext] for ext in (".dsc", ".fdf"))
                    self.assertNotIn(b"DIAGS_KERNEL_ENABLE", dsc + fdf)
                    self.assertIn(b"Platform/CIX/Sky1/Sky1Common.dsc.inc", dsc)
                    self.assertIn(b"Platform/CIX/Sky1/Sky1Common.fdf.inc", fdf)
                    key = board, dsc, fdf
                    if key not in platforms:
                        self.check_overlay(*key)
                        platforms.add(key)
                policy, header = exit_core.extract(lambda path: data[DXE + path])
                if policy != "final-only":
                    guid, = re.findall(rb"gEfiEventBeforeExitBootServicesGuid\s*=\s*([^\r\n]+)",
                                       data["edk2/MdePkg/MdePkg.dec"])
                    self.assertEqual(re.sub(rb"\s+", b"", guid.lower()),
                                     b"{0x8be0e274,0x3970,0x4b44,{0x80,0xc5,0x1a,0xb9,0x50,0x2f,0x3b,0xfc}}")
                if header not in cores:
                    self.check_exit(policy, header)
                    cores.add(header)
        self.assertTrue(cores and platforms)

    def check_overlay(self, board, dsc, fdf):
        self.assertNotIn(b"OrionSnp.inf", dsc + fdf)
        with self.assertRaises(ValueError):
            overlay.select(board, dsc, fdf + b" ")
        _, source, image = overlay.select(board, dsc, fdf)
        self.assertIn(b"DEFINE NETWORK_ENABLE = FALSE", source)
        self.assertIn(b"!if $(NETWORK_ENABLE) == TRUE\n  !if $(ORION_INCLUDE_RTL8126_UNDI) == FALSE\n"
                      b"    Platform/Radxa/Drivers/OrionSnp/OrionSnp.inf\n  !endif\n!endif",
                      source.replace(b"\r\n", b"\n"))
        self.assertIn(b"!if $(ORION_INCLUDE_RTL8126_UNDI) == TRUE\n"
                      b"  INF Platform/Radxa/Drivers/RTL8126/RtkUndiDxe.inf\n!elseif $(NETWORK_ENABLE) == TRUE\n"
                      b"  INF Platform/Radxa/Drivers/OrionSnp/OrionSnp.inf\n!endif", image.replace(b"\r\n", b"\n"))
        for original, updated in ((dsc, source), (fdf, image)):
            ending = b"\r\n" if b"\r\n" in original else b"\n"
            self.assertEqual(updated.count(ending), updated.count(b"\n"))

    def check_exit(self, policy, header):
        with tempfile.TemporaryDirectory() as tmp:
            attempt = exit_core.compile_exit(header, Path(tmp))
            events = []

            @exit_core.NOTIFY
            def callback(phase):
                events.append(phase)
                return 2

            for first in (1, 0):
                self.assertEqual(attempt(1, callback, first), 0x8000000000000002)
            self.assertEqual(attempt(2, callback, 0), 0)
            early = [] if policy == "final-only" else [1]
            retry = [1] if policy == "every-attempt" else []
            self.assertEqual(events, early + [2, 3] + retry + [2, 3] + retry + [2, 4])
