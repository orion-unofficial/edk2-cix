"""Orion Make selections should be explicit and stable at each build boundary."""
from pathlib import Path
import shlex
import shutil
import subprocess
import unittest

from reconstruction_common import show_file

ROOT = Path(__file__).resolve().parents[2]
MAKE = shutil.which("gmake") or "make"


class PrebootSelectionTests(unittest.TestCase):
    def probe(self, *options, reject=False):
        # Capture actual delegated arguments, including all standard selectors.
        text = (".PHONY: orion-probe\norion-probe:\n"
                "\t@printf '%s\\n' '$(ORION_OPTION_SUFFIX)' '$(DELEGATED_BUILD_ARGS)'\n")
        result = subprocess.run([MAKE, "-s", "--no-print-directory", "-f", "Makefile", "-f", "-",
                                 "orion-probe", *options], cwd=ROOT, input=text, text=True, capture_output=True)
        if reject:
            self.assertNotEqual(result.returncode, 0, result.stdout)
            return result.stderr
        self.assertEqual(result.returncode, 0, result.stderr)
        suffix, forwarded = result.stdout.splitlines()
        return suffix, dict(x.split("=", 1) for x in shlex.split(forwarded) if "=" in x)

    def test_defaults_aliases_and_identity(self):
        suffix, args = self.probe()
        self.assertEqual(suffix, "")
        for key in ("FIRMWARE_NETWORK", "RTL8126_UNDI", "X86_OPROM_EMULATOR"):
            self.assertEqual(args[key], "auto")
        for yes, no in (("1", "0"), ("True", "faLse"), ("YES", "NO"), ("on", "off")):
            suffix, args = self.probe("FIRMWARE_NETWORK=No-BoOt", "RTL8126_UNDI=" + no,
                                      "X86_OPROM_EMULATOR=" + yes)
            self.assertEqual(suffix, "+network_no-boot+undi_off+x86_on")
            self.assertEqual(args["FIRMWARE_NETWORK"], "no-boot")
            self.assertEqual(args["RTL8126_UNDI"], "off")
            self.assertEqual(args["X86_OPROM_EMULATOR"], "on")

    def test_ext4_is_an_explicit_independent_selection(self):
        self.assertEqual(self.probe()[1]["ENABLE_EXT4"], "false")
        for option in ("TRUE", "yes", "1", "on"):
            suffix, args = self.probe("ENABLE_FIRMWARE_FIXES=true", "ENABLE_EXT4=" + option, "FIRMWARE_NETWORK=off")
            self.assertEqual(suffix, "+network_off+ext4")
            self.assertEqual(args["ENABLE_EXT4"], "true")
        for bad in ("auto", "", "read-write"):
            self.assertIn("ENABLE_EXT4", self.probe("ENABLE_EXT4=" + bad, reject=True))
        self.assertIn("custom", self.probe("ARTEFACT_MODE=upstream", "ENABLE_EXT4=true", reject=True))

    def test_driver_selection_changes_only_the_realtek_arguments(self):
        for fixes in ("false", "true"):
            for network in ("auto", "no-boot"):
                options = ["ENABLE_FIRMWARE_FIXES=" + fixes, "FIRMWARE_NETWORK=" + network]
                suffix, original = self.probe(*options)
                self.assertEqual((original["RTL8126_DRIVER"], original["RTL8126_UNDI"]), ("auto", "auto"))
                for mode, legacy in (("undi", "on"), ("snp", "off"), ("off", "off")):
                    with self.subTest(fixes=fixes, network=network, driver=mode):
                        label, args = self.probe(*options, "RTL8126_DRIVER=" + mode)
                        self.assertEqual(label, f"{suffix}+undi_{legacy}+rtl8126_{mode}")
                        self.assertEqual(args, dict(original, RTL8126_DRIVER=mode, RTL8126_UNDI=legacy))

    def test_explicit_drivers_and_vendor_ddr(self):
        for key in ("RTL8126_DRIVER", "ENABLE_INLINE_ECC"):
            self.assertEqual(self.probe()[1][key], "auto")
            for bad in ("", "yes", "auto true", "%"):
                self.assertIn(key, self.probe(key + "=" + bad, reject=True))
        for mode, legacy in (("undi", "on"), ("snp", "off"), ("off", "off")):
            for ecc in ("false", "true"):
                suffix, args = self.probe("RTL8126_DRIVER=" + mode, "FIRMWARE_NETWORK=no-boot",
                                          "ENABLE_INLINE_ECC=" + ecc, "ENABLE_FIRMWARE_FIXES=false")
                self.assertEqual(suffix, f"+network_no-boot+undi_{legacy}+rtl8126_{mode}+inline_ecc_{ecc}")
                self.assertEqual(args["RTL8126_UNDI"], legacy)
                self.assertEqual(args["ENABLE_FIRMWARE_FIXES"], "false")
        for a, b in (("RTL8126_DRIVER=snp", "RTL8126_UNDI=on"), ("RTL8126_DRIVER=undi", "RTL8126_UNDI=off"),
                     ("RTL8126_DRIVER=off", "RTL8126_UNDI=on"), ("RTL8126_DRIVER=snp", "FIRMWARE_NETWORK=off"),
                     ("ENABLE_INLINE_ECC=true", "CIX_RELEASE=unofficial"),
                     ("ENABLE_INLINE_ECC=false", "ARTEFACT_MODE=upstream"),
                     ("RTL8126_DRIVER=snp", "ARTEFACT_MODE=upstream")):
            self.probe(a, b, reject=True)

    def test_independent_tf_a(self):
        self.assertEqual(self.probe()[1]["TF_A"], "auto")
        for bundle in ("1.2", "v1.2", "unofficial"):
            self.assertEqual(self.probe("CIX_RELEASE=" + bundle)[1]["TF_A"], "auto")
            for mode in ("vendor", "unofficial"):
                self.probe("TF_A=" + mode, "CIX_RELEASE=" + bundle, reject=True)
        for mode in ("vendor", "unofficial"):
            suffix, args = self.probe("TF_A=" + mode, "ENABLE_FIRMWARE_FIXES=false")
            self.assertEqual((suffix, args["TF_A"]), ("+tf_a_" + mode, mode))
            self.assertEqual(args["ENABLE_FIRMWARE_FIXES"], "false")
            self.probe("TF_A=" + mode, "ARTEFACT_MODE=upstream", reject=True)
        self.assertEqual(self.probe("TF_A=unofficial", "ENABLE_TF_A_FIXES=true")[0],
                         "+tf_a_unofficial+tf_a_fixes")
        for ecc in ("false", "true"):
            self.probe("TF_A=unofficial", "ENABLE_INLINE_ECC=" + ecc, reject=True)
        for bad in ("", "auto vendor", "source", "%"):
            self.probe("TF_A=" + bad, reject=True)

    def test_description_defaults_and_replay(self):
        self.assertEqual(self.probe()[1]["ENABLE_DEVICETREE"], "true")
        self.assertEqual(self.probe("ARTEFACT_MODE=upstream", "ENABLE_DEVICETREE=true")[0], "")
        for fixes in ("false", "true"):
            suffix, args = self.probe("ENABLE_DEVICETREE=false", "ENABLE_FIRMWARE_FIXES=" + fixes,
                                      "FIRMWARE_NETWORK=off", "ENABLE_EXT4=true")
            self.assertEqual(suffix, "+network_off+ext4+acpi_only")
            self.assertEqual(args["ENABLE_DEVICETREE"], "false")
            self.assertEqual(args["ENABLE_FIRMWARE_FIXES"], fixes)
        for invalid in ("", "auto", "true false", "0"):
            self.assertIn("ENABLE_DEVICETREE", self.probe("ENABLE_DEVICETREE=" + invalid, reject=True))
        self.assertIn("custom", self.probe("ARTEFACT_MODE=upstream", "ENABLE_DEVICETREE=false", reject=True))

    def test_reject_invalid_or_incompatible(self):
        self.assertIn("requires firmware networking",
                      self.probe("FIRMWARE_NETWORK=Off", "RTL8126_UNDI=yes", reject=True))
        self.assertIn("ARTEFACT_MODE=custom",
                      self.probe("ARTEFACT_MODE=upstream", "X86_OPROM_EMULATOR=0", reject=True))
        for bad in ("RTL8126_UNDI=no-boot", "X86_OPROM_EMULATOR=always",
                    "FIRMWARE_NETWORK=", "FIRMWARE_NETWORK=off auto"):
            self.assertIn(bad.split("=")[0], self.probe(bad, reject=True))

    def test_ext4_library_class_matches_edk2(self):
        for version in ("1.2.4", "1.3.3"):
            for edk2 in ("202208", "202611"):
                ref = f"source/unofficial/{version}/edk2-stable{edk2}"
                overlay = "custom/overlay/edk2-platforms/Features/Ext4Pkg/"
                instance = "RedfishPkg/Library/BaseUcs2Utf8Lib/BaseUcs2Utf8Lib.inf"
                driver = show_file(ROOT, ref, overlay + "Ext4Dxe/Ext4Dxe.inf")
                dsc = show_file(ROOT, ref, overlay + "Ext4.dsc.inc")
                library = show_file(ROOT, ref, "src/edk2/" + instance)
                self.assertRegex(library, rb"(?m)^ +LIBRARY_CLASS += +Ucs2Utf8Lib\s*$")
                self.assertIn(b"  Ucs2Utf8Lib", driver.splitlines())
                self.assertNotIn(b"  BaseUcs2Utf8Lib", driver.splitlines())
                self.assertIn(b"  Ucs2Utf8Lib|" + instance.encode(), dsc.splitlines())

    def test_rendered_make_uses_the_same_options(self):
        for version in ("1.2.4", "1.3.3"):
            for edk2 in ("202208", "202611"):
                ref = f"source/unofficial/{version}/edk2-stable{edk2}"
                path = "scripts/orion-options.mk"
                self.assertEqual(show_file(ROOT, ref, path), (ROOT / path).read_bytes())
                local = show_file(ROOT, ref, ".github/local/Makefile.local")
                self.assertIn(b"SRC_COMMON_ARGS = $(ORION_OPTION_ARGS)", local)
                self.assertIn(b"include $(REPO_ROOT)/scripts/orion-options.mk", local)
                self.assertEqual(local.count(b"$(ORION_OPTION_SUFFIX)"), 2)
                src = show_file(ROOT, ref, "src/Makefile")
                self.assertIn(b"include $(REPO_ROOT)/scripts/orion-options.mk", src)
                self.assertIn(b"ORION_X86_OPROM_EMULATOR=$(call orion_x86_define,$*)", src)
                self.assertIn(b"OrionX86OpRomSetup.h", src)
                self.assertIn(b"OrionPciOptionRomSupport.c", src)


if __name__ == "__main__":
    unittest.main()
