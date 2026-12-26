"""Negative controls for production compiler selection and Orion AML admission."""

import hashlib
import io
import json
import os
import re
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch

import acpica
import validate_orion_aml as aml
from ci.firmware_ci_matrix import maintained_lifts
from integration.source_porting import git_blob_bytes_batch
from source_lifecycle import tree_entries

ROOT = Path(__file__).resolve().parents[2]
VERSION = "20260930"
SHA = hashlib.sha256(b"source").hexdigest()
REVISION = "a" * 40
PIN = f"{VERSION}:{REVISION}:{SHA}"


class Resolution(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.release = dict(tag_name=VERSION, prerelease=False, draft=False,
                            assets=[dict(browser_download_url=acpica.source_url(VERSION), digest="sha256:" + SHA)])

    def test_release_and_tag_are_resolved_once(self):
        for requested in ("", VERSION):
            with patch.dict(os.environ, ACPICA_VERSION=requested), patch.object(acpica, "fetch") as fetch:
                fetch.side_effect = [json.dumps(self.release), json.dumps(dict(sha=REVISION))]
                self.assertEqual(acpica.identity(), PIN)
                endpoint = "tags/" + requested if requested else "latest"
                self.assertEqual([c.args[0] for c in fetch.call_args_list],
                                 [acpica.API + "/releases/" + endpoint, acpica.API + "/commits/refs/tags/" + VERSION])

    def test_no_fallback(self):
        for changes in (dict(draft=True), dict(prerelease=True), dict(tag_name="next"),
                        dict(assets=[]), dict(assets=self.release["assets"] * 2),
                        dict(assets=[dict(self.release["assets"][0], digest=None)])):
            with patch.object(acpica, "fetch", return_value=json.dumps(dict(self.release, **changes))):
                with self.assertRaises(ValueError):
                    acpica.identity()
        for bad in ("", "missing", PIN[:-1], PIN + "0", PIN.replace(VERSION, "20260231")):
            with patch.dict(os.environ, ACPICA_IDENTITY=bad, ACPICA_VERSION="20260408"), \
                    patch.object(acpica, "fetch", side_effect=[json.dumps(self.release), json.dumps(dict(sha=REVISION))]):
                with self.assertRaises(ValueError):
                    acpica.identity()

    def test_release_archive_layout(self):
        root = "acpica-unix-" + VERSION
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp, "archive.tar.gz")
            for name, kind in [("/" + root + "/absolute", tarfile.REGTYPE), (root + "/../escape", tarfile.REGTYPE),
                               ("wrong/src", tarfile.REGTYPE), (root + "/link", tarfile.SYMTYPE),
                               (root + "/link", tarfile.LNKTYPE), (root + "/device", tarfile.CHRTYPE)]:
                with tarfile.open(archive, "w:gz") as tar:
                    entry = tarfile.TarInfo(name)
                    entry.type = kind
                    tar.addfile(entry)
                with self.assertRaises(ValueError):
                    acpica.unpack(archive, Path(tmp), VERSION)
            with tarfile.open(archive, "w:gz") as tar:
                src = tarfile.TarInfo(root + "/generate/tool")
                src.mode, src.size = 0o4755, 4
                tar.addfile(src, io.BytesIO(b"test"))
            acpica.unpack(archive, Path(tmp), VERSION)
            tool = Path(tmp, src.name)
            self.assertEqual(tool.read_bytes(), b"test")
            self.assertEqual(tool.stat().st_mode & 0o7777, 0o755)
            with self.assertRaises(FileExistsError):
                acpica.unpack(archive, Path(tmp), VERSION)

    def test_offline_source_and_tamper_detection(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(acpica, "fetch", side_effect=AssertionError):
            archive = Path(tmp, "a")
            archive.write_bytes(b"source")
            with patch.dict(os.environ, ACPICA_IDENTITY=PIN, ACPICA_ARCHIVE=str(archive)):
                cached = acpica.checked_archive(Path(tmp), acpica.identity())
                archive.write_bytes(b"another release")
                with self.assertRaises(ValueError):
                    acpica.checked_archive(Path(tmp), PIN)
            cached.write_bytes(b"truncated")
            with self.assertRaises(ValueError):
                acpica.checked_archive(Path(tmp), PIN)


class OrionAml(unittest.TestCase):
    def test_maintained_producers_use_the_reviewed_tools(self):
        shared = ("scripts/acpica.py", "scripts/validate_orion_aml.py", "scripts/orion_cpu_fixture.c",
                  "scripts/orion-options.mk")
        tables = "edk2-platforms/Platform/CIX/Sky1/Drivers/AcpiSocTables/"
        # These fixes have a single preimage contract across platform lifts.
        # Check the Cadence producer separately because power properties vary.
        policy = json.loads((ROOT / "config/policies.json").read_text())["firmware_qualification_policy"]
        common = ["custom/overlay/" + tables + f"Dsdt-{part}.asl"
                  for part in ("AcpiRam", "Clock", "Dtpm", "Gpio", "ResLookup", "ScmiMailbox", "TrEE")]
        common += [f"custom/overlay/edk2-platforms/Platform/Radxa/Orion/{board}/Drivers/AcpiPlatfomTables/GpioLeds.asl"
                   for board in policy["boards"]]
        sources = {}
        cadence_path = "custom/overlay/" + tables + "Dsdt-CdnsPcie.asl"
        infs = [f"custom/{layer}/{tables}AcpiSocTables.inf"
                for layer in ("overlay", "overlay-experimental-uefi-settings")]
        radxa = "edk2-platforms/Platform/Radxa/"
        boards = [f"custom/overlay/{radxa}Orion/{board}/{board}.dsc" for board in policy["boards"]]
        settings = [f"custom/{layer}/{radxa}Platforms/CIX/Sky1/Sky1Common.dsc.inc"
                    for layer in ("overlay", "overlay-experimental-uefi-settings")]
        dxe = f"custom/overlay/{radxa}Drivers/AcpiPlatformDxe/AcpiPlatformDxe.c"
        menus = [f"custom/{layer}/{radxa}Platforms/CIX/Sky1/Drivers/PlatformConfigDxe/ComplianceMenu/ComplianceConfig.hfr"
                 for layer in ("overlay", "overlay-experimental-uefi-settings")]
        paths = (dxe, *menus, *shared, "scripts/ensure_iasl.sh", "src/Makefile", "src/scripts/generate_build_recipe.py",
                 cadence_path, *infs, *common, *boards, *settings)
        seen = set()
        for family, base, ref in maintained_lifts(ROOT):
            with self.subTest(family=family, base=base, ref=ref):
                entries = tree_entries(ROOT, ref, paths)
                for path in common:
                    identity = entries[path].object_id
                    self.assertEqual(identity, sources.setdefault(path, identity), path)
                ids = tuple(entries[path].object_id for path in paths)
                if ids in seen:
                    continue
                seen.add(ids)
                blobs = git_blob_bytes_batch(ROOT, ids)
                data = {path: blobs[entries[path].object_id] for path in paths}
                # Even with UART3_ENABLE set, a later fixed PCD in either board DSC
                # used to disable COM3 and its pinmux. Only preserve that override
                # when reproducing the fixes-disabled path.
                key = b"gCixTokenSpaceGuid.PcdAcpiUart3Enable|"
                for path in boards + settings:
                    lines = [line.split(b"#", 1)[0].strip() for line in data[path].splitlines()]
                    lines = [line for line in lines if line]
                    if path in boards:
                        decision = [b"!if $(ENABLE_FIRMWARE_FIXES) != TRUE", key + b"FALSE", b"!endif"]
                    else:
                        decision = [b"!if $(UART3_ENABLE) == TRUE", key + b"TRUE",
                                    b"!else", key + b"FALSE", b"!endif"]
                    self.assertEqual([line for line in lines if line.startswith(key)],
                                     [line for line in decision if line.startswith(key)], path)
                    self.assertIn(b"\n".join(decision), b"\n".join(lines), path)
                # A stale Setup byte must never detach the mandatory providers.
                for menu in menus:
                    self.assertNotIn(b"EnableAcpiScmi", data[menu])
                    self.assertIn(b"ComplianceVar.DisableCPPC", data[menu])
                self.assertNotIn(b"EnableAcpiScmi", data[dxe])
                self.assertNotIn(b"'S','C','M','S'", re.sub(rb"\s+", b"", data[dxe]))
                mailbox = data[f"custom/overlay/{tables}Dsdt-ScmiMailbox.asl"]
                self.assertIn(b"Name (SCMS, One)", mailbox)
                self.assertEqual(mailbox.count(b"SCMS"), 3)
                for name, hid, protocol in ((b"DVFS", b"CIXHA008", b"0x13"), (b"CLKS", b"CIXHA009", b"0x14")):
                    child = mailbox.split(b"Device (" + name + b")", 1)[1].split(b"Device", 1)[0]
                    self.assertIn(b'Name (_HID, "' + hid + b'")', child)
                    self.assertIn(b'"reg", ' + protocol, child)
                    self.assertIn(b"if(SCMS==0x1){Return(0xB)}", re.sub(rb"\s+", b"", child))
                for file in shared:
                    self.assertEqual(data[file], (ROOT / file).read_bytes(), ref)
                resolver = data["scripts/ensure_iasl.sh"]
                self.assertIn(b'exec python3 "$script_dir/acpica.py"', resolver)
                flags = data["src/Makefile"]
                self.assertEqual(flags.count(b'python3 "$(REPO_ROOT)/scripts/acpica.py" --resolve'), 1)
                self.assertIn(b'$(call BUILD_CONFIG_STAMP,%): FORCE $(ACPICA_SELECTION)', flags)
                self.assertIn(b'ACPICA_IDENTITY=$$pin', flags)
                self.assertIn(b'ACPICA source: %s', flags)
                self.assertIn(b"'ACPICA_IDENTITY'", data["src/scripts/generate_build_recipe.py"])
                tag, = re.findall(rb'build\s+-a AARCH64 -t (\w+)', flags)
                output = b'"$$WORKSPACE/Build/$*/$(UEFI_TARGET)_' + tag + b'"'
                gate = b'python3 "$(REPO_ROOT)/scripts/validate_orion_aml.py" --build-dir ' + output
                self.assertLess(flags.index(gate), flags.index(b'cp -a ' + output))
                devices = re.split(rb'Device\s*\(PRC([0-4])\)', data[cadence_path])
                self.assertCountEqual(devices[1::2], [b"0", b"1", b"2", b"3", b"4"])
                for device in devices[2::2]:
                    region = device.split(b"WordBusNumber (", 1)[1].split(b")", 1)[0]
                    region = re.sub(rb'//[^\n]*', b'', region)
                    lo, hi, _, size = (int(v.strip(), 0) for v in region.split(b",")[-4:])
                    self.assertEqual(hi - lo + 1, size)
                    prop, = re.findall(rb'"bus-range",\s*Package\s*\(\)\s*\{\s*(\w+),\s*(\w+)', device)
                    self.assertEqual((lo, hi), tuple(int(v, 0) for v in prop))
                for file in ("src/Makefile", *infs):
                    self.assertNotRegex(data[file], rb"(?:^|\s)-v(?:r|w\s*\d+|a|e)\b")
        self.assertTrue(seen)

    def test_round_trip_checks_every_byte_after_externals(self):
        name = b"\x15\\.\x5fSB_CPB0\x04\x00"
        inferred = b"\x15\\CPB0\x01\x00"

        def table(entries, body=b"\x10\x00"):
            length = len(entries) + 3
            return bytes(36) + bytes([0xA0, 0x40 + length % 16, length // 16, 0]) + entries + body

        aml.check_delta("Dsdt", table(name), table(name + inferred))
        for bad in (table(name + inferred, b"\x10"), table(name + inferred + inferred),
                    table(name.replace(b"\x04", b"\x01")), table(inferred),
                    table(name + inferred.replace(b"B0", b"B1"))):
            with self.assertRaises(ValueError):
                aml.check_delta("Dsdt", table(name), bad)

    def test_experimental_setup_dsdt_and_duplicate_detection(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "AARCH64/AcpiSocTables/OUTPUT"
            dsdt = output / "Platform/CIX/Sky1/Drivers/AcpiSocTables/Dsdt.aml"
            dsdt.parent.mkdir(parents=True)
            for path in (dsdt, output / "Ssdt.aml", output / "RamDisk.aml"):
                path.touch()
            self.assertEqual(aml.inventory(root)["Dsdt"], dsdt.with_suffix(".iiii"))
            (output / "Dsdt.aml").touch()
            with self.assertRaisesRegex(ValueError, "unexpected AML"):
                aml.inventory(root)
            dsdt.unlink()
            self.assertEqual(aml.inventory(root)["Dsdt"], output / "Dsdt.iiii")
            (output / "Ssdt.aml").unlink()
            with self.assertRaisesRegex(ValueError, "incomplete"):
                aml.inventory(root)

    def test_generated_cpu_imports_and_body(self):
        body = b"\x10\x06\\_SB_"
        imports = b"\xa0\x1c\0\x15\\._SB_LPIB\x04\0\x15\\._SB_LPIL\x04\0"

        def cpu(creator, payload):
            data = bytearray(b"SSDT" + (36 + len(payload)).to_bytes(4, "little") + b"\x02\0CIXTEKSKY1EDK2"
                             + bytes.fromhex("01010001") + creator + payload)
            data[9] = -sum(data) % 256
            return data

        original = cpu(b"CIX \x01\0\0\0", body)
        creator = b"INTL" + bytes.fromhex(VERSION)[::-1]
        regenerated = cpu(creator, imports + body)
        aml.check_cpu_aml(original, regenerated, False, VERSION)
        with self.assertRaises(ValueError):
            aml.check_cpu_aml(original, regenerated, True, VERSION)
        for payload in (imports + body + b"\0", imports.replace(b"LPIL", b"LPIN") + body):
            with self.assertRaises(ValueError):
                aml.check_cpu_aml(original, cpu(creator, payload), False, VERSION)

    def test_integrity_and_identity(self):
        table = bytearray(b"SSDT" + bytes(4) + b"\x02\x00INTEL RamDisk " +
                          bytes.fromhex("00100000") + b"INTL" + bytes.fromhex(VERSION)[::-1] + b"\xa3")
        table[4] = len(table)
        table[9] = -sum(table) % 256
        aml.check_header(table, "RamDisk", "O6", VERSION)
        for index in (0, 4, 8, 9, 10, 16, 24, 28, 32, 36):
            bad = table.copy()
            bad[index] ^= 1
            if index not in (9, 36):
                bad[9] = (bad[9] - sum(bad)) % 256
            with self.assertRaises(ValueError):
                aml.check_header(bad, "RamDisk", "O6", VERSION)
