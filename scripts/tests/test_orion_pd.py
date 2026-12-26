"""Run the actual Orion PD driver with mocked I2C, GPIO, PHY and EFI services."""

import os
import re
from pathlib import Path
import subprocess
import tempfile
import unittest

from reconstruction_common import resolve_ref
from tests.test_firmware_acpi_runtime import ROOT

PLAT = "edk2-platforms/Platform/"
DRIVER = PLAT + "CIX/Sky1/Drivers/PdDxe"
LIBS = (PLAT + "Radxa/Library/Cs32g051PdLib", PLAT + "CIX/Sky1/Library/Rts5453hPdLib")
MDE = "src/edk2/MdePkg/Include"
CIX = "src/edk2-platforms/Silicon/CIX/Sky1/Include"
INCLUDES = (MDE, MDE + "/AArch64", CIX, "src/" + PLAT + "CIX/Sky1/Include")


class PdTests(unittest.TestCase):
    def test_alerts(self):
        with tempfile.TemporaryDirectory(prefix="orion-pd-") as directory:
            tmp = Path(directory)
            src = tmp
            if os.environ.get("SOURCE_TEST_ROOT"):
                src = Path(os.environ["SOURCE_TEST_ROOT"])
            else:
                ref = resolve_ref(ROOT, os.environ.get("SOURCE_TEST_REF", "source/unofficial/1.3/current"))
                paths = [base + path for base in ("src/", "custom/overlay/") for path in (DRIVER, *LIBS)]
                with subprocess.Popen(["git", "-C", str(ROOT), "archive", ref, *paths, *INCLUDES],
                                      stdout=subprocess.PIPE) as archive:
                    subprocess.run(["tar", "-xf", "-", "-C", tmp], stdin=archive.stdout, check=True)
                    self.assertEqual(archive.wait(), 0)
            for lib in LIBS:
                with self.subTest(lib=lib):
                    cc = ["cc", "-std=gnu11", "-fshort-wchar", "-fno-builtin", "-DMDEPKG_NDEBUG",
                          "-Wall", "-Werror", "-Wno-unused-but-set-variable",
                          *["-I" + str(src / x) for x in INCLUDES],
                          "-DO6N=" + str(int(lib == LIBS[0])), str(Path(__file__).with_name("orion_pd.c"))]

                    def command(base):
                        return [*cc, "-I" + str(src / base / DRIVER), "-I" + str(src / base / lib)]

                    # Check the entire preprocessed driver and library, including their headers.
                    orig = subprocess.check_output(command("src") + ["-E", "-P"])
                    custom = command("custom/overlay")
                    # Only the diagnostic source line in RegisterAlertTimerCallback moves.
                    line = rb'(Input invalid parameter\\n", __FUNCTION__, )[0-9]+'
                    disabled = subprocess.check_output(custom + ["-E", "-P"])
                    self.assertEqual(re.sub(line, rb"\1", orig), re.sub(line, rb"\1", disabled))
                    exe = tmp / "pd"
                    for fixes in ([], ["-DORION_FIRMWARE_FIXES=1"]):
                        subprocess.run([*custom, *fixes, "-o", exe], check=True)
                        subprocess.run([exe], check=True, timeout=10)
