"""Exercise the selected DXE exit implementation and the selectable driver and each retained SNP wrapper."""

from hashlib import sha256
import json
import subprocess
from pathlib import Path
import posixpath
import re
import tempfile
import unittest

from ci.firmware_ci_matrix import maintained_lifts
from experimental.rtl8126 import exit_core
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
        cores, platforms, wrappers = set(), set(), set()
        for family, base, ref in maintained_lifts(ROOT):
            with self.subTest(family=family, base=base, ref=ref):
                data = effective(ref)
                native = "custom/overlay/edk2-platforms/Platform/Radxa/Drivers/OrionSnp/"
                events = "custom/overlay-snp-events/NetworkPkg/SnpDxe/"
                stock = "src/edk2/NetworkPkg/SnpDxe/"
                entries = tree_entries(ROOT, ref, [native, events, stock, "src/Makefile",
                                                   "scripts/inline_ecc.py", "scripts/orion-options.mk"])
                blobs = git_blob_bytes_batch(ROOT, (e.object_id for e in entries.values()))

                def read(path):
                    return blobs[entries[path].object_id]

                for name in ("OrionSnp.c", "OrionSnp.inf", "RgeHw.c", "RgeHw.h", "RgePhy.h", "rge-license"):
                    self.assertEqual(read(native + name), (ROOT / "scripts/experimental/rtl8126" / name).read_bytes())
                # Output of microcode.extract on the pinned OpenBSD rgemcode.h.
                self.assertEqual(sha256(read(native + "RgeFirmware.h")).hexdigest(),
                                 "1cd8d915190e1979ace5ce23c5ea22f2cf0eb163622c09fdd4e0b251dcf13543")
                for path in ("scripts/inline_ecc.py", "scripts/orion-options.mk"):
                    self.assertEqual(read(path), (ROOT / path).read_bytes())
                make = read("src/Makefile")
                self.assertIn(b"$(if $(filter snp,$(ORION_DRIVER)),-D ORION_NATIVE_SNP=TRUE)", make)
                self.assertRegex(make, rb'if \[\[ "\$\(ENABLE_FIRMWARE_FIXES_NORMALIZED\)" == TRUE \]\]; then\s*\\\s*'
                                 rb'export PACKAGES_PATH="\$\(REPO_ROOT\)/custom/overlay-snp-events:')
                self.assertIn(b'cp -p "$(call BUILD_CONFIG_STAMP,$*)"', make)
                self.assertIn(b'$(REPO_ROOT)/scripts/inline_ecc.py', make)
                self.assertIn(b'override ORION_FULL_ONLY := $(strip $(filter unofficial,$(ORION_TFA)) '
                              b'$(filter-out auto,$(ORION_ECC)))', read("scripts/orion-options.mk"))
                self.assertIn(b'ifneq ($(ORION_FULL_ONLY),)\n'
                              b'CIX_FLASH := $(filter-out %/cix_flash_ota.bin,$(CIX_FLASH))', make)
                self.assertIn(b'ifneq ($(ORION_FULL_ONLY),)\n'
                              b'\t$(error This component selection requires a full SPI image)', make)
                self.assertEqual(read(events + "SnpDxe.inf"), read(stock + "SnpDxe.inf"))
                for path in entries:
                    if path.startswith(stock) and path not in (stock + "Snp.c", stock + "SnpDxe.inf"):
                        link = events + path.removeprefix(stock)
                        self.assertEqual(entries[link].mode, "120000")
                        self.assertEqual(posixpath.normpath(posixpath.join(events, read(link).decode())), path)
                pair = read(stock + "Snp.c"), read(events + "Snp.c")
                if pair not in wrappers:
                    self.check_events(*pair)
                    wrappers.add(pair)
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
                # A known DXE implementation can still be wrong for this lift.
                expected = ("final-only" if base in ("202208", "202211") else
                            "every-attempt" if base < "202502" else "first-attempt")
                self.assertEqual(policy, expected)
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
        for body in (dsc, fdf):
            self.assertEqual(body.count(b"OrionSnp.inf"), 1)
            self.assertIn(b"!ifdef ORION_NATIVE_SNP", body)
        self.assertIn(b"$(NETWORK_ENABLE) == FALSE || $(ORION_INCLUDE_RTL8126_UNDI) == TRUE", dsc)
        self.assertIn(b"!if $(ORION_INCLUDE_RTL8126_UNDI) == TRUE\n"
                      b"  INF Platform/Radxa/Drivers/RTL8126/RtkUndiDxe.inf\n!endif\n"
                      b"!ifdef ORION_NATIVE_SNP\n"
                      b"  INF Platform/Radxa/Drivers/OrionSnp/OrionSnp.inf\n!endif", fdf.replace(b"\r\n", b"\n"))

    def check_events(self, upstream, wrapped):
        body = wrapped.decode().replace("\r\n", "\n")
        early = b"gEfiEventBeforeExitBootServicesGuid" in upstream
        self.assertEqual(early, "gEfiEventBeforeExitBootServicesGuid" in body)
        self.assertEqual(body.count("SnpCloseEvents (Snp);"), 3 if early else 2)
        self.assertRegex(body, r"SnpCloseEvents \(Snp\);\s*(?:ErrorDeleteSnp:\s*SimpleNetworkDriverFree|PciIo->FreeBuffer)")
        self.assertRegex(body, r"UninstallProtocolInterface \([\s\S]+?return Status;\s*}\s*"
                               r"SnpCloseEvents \(Snp\);\s*Status = gBS->CloseProtocol")
        begin = body.index("STATIC\nVOID\nSnpCloseEvents (")
        end = body.index("\n}", body.index("SnpNotifyExitBootServices (")) + 2
        harness = r"""
#include <assert.h>
#include <stddef.h>
#define STATIC static
#define VOID void
#define EFIAPI
#define IN
#define EfiSimpleNetworkInitialized 2
typedef void *EFI_EVENT;
typedef struct { EFI_EVENT ExitBootServicesEvent; struct {int State;} Mode;
                 struct {EFI_EVENT WaitForPacket;} Snp; } SNP_DRIVER;
static unsigned closes, shutdowns, stops;
static void close_event(EFI_EVENT event) {
  assert(event == (void*)1 || event == (void*)2);
  assert(!(closes & (unsigned long)event)); closes |= (unsigned long)event;
}
static struct { void (*CloseEvent)(EFI_EVENT); } bs={close_event}, *gBS=&bs;
static void PxeShutdown(SNP_DRIVER *s) { assert(s); shutdowns++; }
static void PxeStop(SNP_DRIVER *s) { assert(s); stops++; }
""" + body[begin:end] + r"""
int main(void) {
  SNP_DRIVER s = {(void*)1,{1},{(void*)2}};
  SnpCloseEvents(&s); SnpCloseEvents(&s);
  assert(closes==1 && !s.ExitBootServicesEvent);
  closes=0; s.Mode.State=2; s.ExitBootServicesEvent=(void*)1;
#if EARLY
  SnpNotifyExitBootServices((void*)3,&s); assert(!shutdowns && !closes);
  SnpNotifyExitBootServices((void*)1,&s);
  SnpNotifyExitBootServices((void*)1,&s);
  assert(closes==3 && shutdowns==1 && stops==1);
#else
  SnpNotifyExitBootServices((void*)1,&s);
  assert(!closes && shutdowns==1 && stops==1);
#endif
  SnpCloseEvents(&s); SnpCloseEvents(&s);
  assert(closes==3 && !s.Snp.WaitForPacket && !s.ExitBootServicesEvent);
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / "events"
            subprocess.run(["cc", "-std=c11", "-Wall", "-Werror", f"-DEARLY={int(early)}",
                            "-x", "c", "-", "-o", binary], input=harness.encode(), check=True)
            subprocess.run([binary], check=True)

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
