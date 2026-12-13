"""Exercise APT bootstrap failures with fake package tools."""

import os
import platform
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


class AptBootstrapTests(unittest.TestCase):
    def test_failed_update_never_installs(self):
        try:
            release = platform.freedesktop_os_release()
        except OSError:
            self.skipTest("Debian or Ubuntu environment required")
        if release.get("ID") not in {"debian", "ubuntu"}:
            self.skipTest("Debian or Ubuntu environment required")
        source = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory)
            for helper in ("ensure_build_deps.sh", "resolve_temp_root.sh", "require_host_tools.sh"):
                shutil.copy(source / helper, fixture)
            commands = {
                "dpkg": '[ "$*" = --print-architecture ] && printf "%s\\n" "$TEST_ARCH"',
                "dpkg-query": "exit 1",
                "sudo": '[ "$*" = -v ] || exec "$@"',
                "apt-get": 'printf "%s\\n" "$*" >> "$TEST_APT"; echo "mock mirror unavailable" >&2; exit 100',
            }
            for command, body in commands.items():
                path = fixture / command
                path.write_text("#!/bin/sh\n" + body + "\n")
                path.chmod(0o755)

            for architecture, verbose in (("arm64", "0"), ("amd64", "1")):
                with self.subTest(architecture=architecture, verbose=verbose):
                    log = fixture / "apt.log"
                    log.unlink(missing_ok=True)
                    result = subprocess.run(
                        ["bash", str(fixture / "ensure_build_deps.sh"), "--profile", "firmware"],
                        env={**os.environ, "PATH": f"{fixture}:{os.environ['PATH']}",
                             "TEST_ARCH": architecture, "TEST_APT": str(log), "EDK2_CIX_VERBOSE": verbose},
                        capture_output=True, text=True,
                    )
                    self.assertNotEqual(result.returncode, 0)
                    invocation, = log.read_text().splitlines()
                    self.assertTrue(invocation.endswith("APT::Update::Error-Mode=any update"))
                    self.assertIn("mock mirror unavailable", result.stderr)
                    self.assertIn(f"({architecture}), profile firmware", result.stderr)
                    self.assertIn("/etc/apt/sources.list.d", result.stderr)
                    self.assertIn("apt-cache policy", result.stderr)
