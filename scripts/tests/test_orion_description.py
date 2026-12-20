"""Check both DT selections against each distinct maintained DSC, FDF and Setup overlay."""

import json
from pathlib import Path
import posixpath
import re
import unittest

from ci.firmware_ci_matrix import maintained_lifts
from integration.source_porting import git_blob_bytes_batch
from source_lifecycle import tree_entries

ROOT = Path(__file__).resolve().parents[2]
RADXA = "edk2-platforms/Platform/Radxa/"
SKY = RADXA + "Platforms/CIX/Sky1/"
CONFIG = SKY + "Drivers/PlatformConfigDxe/"
COMMON = "custom/overlay/"
EXPERIMENTAL = "custom/overlay-experimental-uefi-settings/"
DIRECT = "Platform/Radxa/Drivers/OrionAcpiDxe/OrionAcpiDxe.inf"


def select(text, acpi):
    """Project only our switch. Keep both sides of all unrelated conditions for inspection."""
    stack = []
    result = []
    for line in text.splitlines():
        directive = line.strip()
        if re.match(r"[!#]\s*if(?:n?def)?\b", directive):
            active = None
            if "ORION_ACPI_ONLY" in directive:
                active = {"!if $(ORION_ACPI_ONLY) == TRUE": acpi,
                          "!if $(ORION_ACPI_ONLY) != TRUE": not acpi,
                          "#ifdef ORION_ACPI_ONLY": acpi,
                          "#ifndef ORION_ACPI_ONLY": not acpi}[directive]
            stack.append(active)
        elif re.match(r"[!#]\s*else\b", directive) and stack and stack[-1] is not None:
            stack[-1] = not stack[-1]
        elif re.match(r"[!#]\s*endif\b", directive) and stack:
            stack.pop()
        elif False not in stack:
            result.append(line)
    if any(value is not None for value in stack):
        raise ValueError("unclosed description selection")
    return "\n".join(result)


class DescriptionTests(unittest.TestCase):
    def test_maintained_sources(self):
        boards = json.loads((ROOT / "config/policies.json").read_text())["firmware_qualification_policy"]["boards"]
        selectors = [SKY + "Sky1Common.dsc.inc", SKY + "Sky1Common.fdf.inc"]
        setup = [CONFIG + path for path in ("PlatformConfigHii.vfr", "ComplianceMenu/ComplianceConfig.hfr")]
        board_files = {RADXA + f"Orion/{b}/{b}.{ext}": b for b in boards for ext in ("dsc", "fdf")}
        inputs = ["src/Makefile", ".github/local/Makefile.local", "src/scripts/generate_build_recipe.py"]
        driver = COMMON + "edk2-platforms/" + DIRECT
        paths = inputs + [driver, driver[:-3] + "c"]
        for prefix in (COMMON, EXPERIMENTAL):
            paths.extend(prefix + path for path in (*selectors, *setup, *board_files))
        seen = set()
        blobs = {}
        for family, release, ref in maintained_lifts(ROOT):
            with self.subTest(family=family, release=release):
                entries = tree_entries(ROOT, ref, paths)
                blobs.update(git_blob_bytes_batch(ROOT, {e.object_id for e in entries.values()} - blobs.keys()))
                for path in paths:
                    entry = entries.get(path)
                    if not entry:
                        self.assertTrue(path.startswith(EXPERIMENTAL), path)
                        continue
                    if entry.mode == "120000":
                        target = posixpath.normpath(posixpath.join(posixpath.dirname(path), blobs[entry.object_id].decode()))
                        self.assertEqual(target, path.replace(EXPERIMENTAL, COMMON))
                        continue
                    if (path, entry.object_id) in seen:
                        continue
                    seen.add((path, entry.object_id))
                    source = blobs[entry.object_id].decode()
                    if path in inputs:
                        if path == inputs[0]:
                            for token in ("'ENABLE_DEVICETREE=false'", "-D ORION_ACPI_ONLY=TRUE",
                                          "-DORION_ACPI_ONLY=1", "OrionAcpiDxe/*"):
                                self.assertIn(token, source)
                        elif path == inputs[1]:
                            self.assertIn("SRC_COMMON_ARGS = $(ORION_OPTION_ARGS)", source)
                            self.assertIn("$(SRC_COMMON_ARGS)", source.split("BUILDBOX_FIRMWARE_ARGS =", 1)[1])
                        else:
                            self.assertIn("args['ENABLE_DEVICETREE'] = 'false'", source)
                        continue
                    if path.startswith(driver[:-3]):
                        self.assertIn("gEdkiiPlatformHasAcpiGuid", source)
                        self.assertNotRegex(source, r"GetVariable|SetVariable|InstallConfigurationTable")
                        continue
                    dual, acpi = select(source, False), select(source, True)
                    relative = path.split("/", 2)[2]
                    self.assertNotRegex(acpi, r"DtAcpiPref|DT_ACPI_|DtPlatformDxe|PcdDefaultDtPref|"
                                              r"DeviceTree\.inf|DtbUpdateDxeSi|DtbUpdateLibSi|PcdSiliconDtb")
                    if relative in selectors:
                        self.assertEqual(acpi.count(DIRECT), 1)
                        self.assertNotIn(DIRECT, dual)
                        self.assertEqual(dual.count("DtPlatformDxe.inf"), 1)
                    elif relative in setup:
                        self.assertIn("DtAcpiPref", dual)
                        self.assertIn("ConsolePref", acpi)
                    else:
                        self.assertEqual(dual.count("DtbUpdateDxeSi/"), 1)
                        self.assertEqual(dual.count("DeviceTree.inf"), int(board_files[relative] == "O6"))
        self.assertTrue(seen)
