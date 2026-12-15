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

    def test_reject_invalid_or_incompatible(self):
        self.assertIn("requires firmware networking",
                      self.probe("FIRMWARE_NETWORK=Off", "RTL8126_UNDI=yes", reject=True))
        self.assertIn("ARTEFACT_MODE=custom",
                      self.probe("ARTEFACT_MODE=upstream", "X86_OPROM_EMULATOR=0", reject=True))
        for bad in ("RTL8126_UNDI=no-boot", "X86_OPROM_EMULATOR=always",
                    "FIRMWARE_NETWORK=", "FIRMWARE_NETWORK=off auto"):
            self.assertIn(bad.split("=")[0], self.probe(bad, reject=True))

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
