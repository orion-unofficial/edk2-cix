#!/usr/bin/env python3

from __future__ import annotations

import lzma
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest import mock


SCRIPT_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPT_DIR))

from firmware_metadata_audit import FFS2_GUID, FVMAIN_FILE, LZMA_GUID, _pdb_regions, audit_targets
from normalize_build_options import normalize_build_options_text


def compact_file(payload: bytes, *, bad_checksum: bool = False, trailer: bytes = b"") -> bytes:
    fv = bytearray(72) + payload
    fv[16:32] = FFS2_GUID
    struct.pack_into("<Q4sIH", fv, 32, len(fv), b"_FVH", 0, 72)
    struct.pack_into("<H", fv, 50, (int(bad_checksum) - sum(struct.unpack_from("<36H", fv))) % 65536)
    inner = b"\x0c\0\0\x19" + bytes(8) + (len(fv) + 4).to_bytes(3, "little") + b"\x17" + fv
    stream = lzma.compress(inner, format=lzma.FORMAT_ALONE) + trailer
    section = (24 + len(stream)).to_bytes(3, "little") + b"\x02" + LZMA_GUID + b"\x18\0\x01\0" + stream
    header = bytearray(FVMAIN_FILE + b"\0\xaa\x0b\0" + (24 + len(section)).to_bytes(3, "little") + b"\xf8")
    header[16] = (header[17] + header[23] - sum(header)) % 256
    return header + section


class FirmwareMetadataAuditTests(unittest.TestCase):
    def test_pdb_scan_uses_only_the_exact_decoded_extent(self) -> None:
        body = b"\xffx.pDB\0\xff" + "Y.PDb".encode("utf-16le")
        compact = bytes(compact_file(body))
        prefix, inner, suffix = _pdb_regions(b"6.pdB\0" + compact + b"\0Z.PDB\0RSDS")
        self.assertEqual(prefix, b"6.pdB\0" + compact[:48])
        self.assertTrue(inner.endswith(body))
        self.assertEqual(suffix, b"\0Z.PDB\0RSDS")
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("cix_flash_all.bin", "cix_flash_ota.bin", "bootloader3.img"):
                path = Path(tmp) / name
                path.write_bytes(b"6.pdB\0" + compact + suffix)
                findings = audit_targets([(name, path)])
                self.assertEqual({f.text for f in findings if ".pdb" in f.reasons},
                                 {"6.pdB", "x.pDB", "Y.PDb", "Z.PDB"})
                self.assertTrue(any("RSDS" in f.reasons for f in findings))

    def test_unknown_or_corrupt_stream_never_exempts_raw_data(self) -> None:
        valid = bytes(compact_file(b"hello"))
        for data in (valid + valid, valid[:20], valid[:-1], valid[:25] + b"\xff" + valid[26:],
                     valid[:28] + bytes(16) + valid[44:], valid[:48] + bytes(len(valid) - 48),
                     compact_file(b"hello", bad_checksum=True), compact_file(b"hello", trailer=b"x.pdb")):
            self.assertEqual(_pdb_regions(bytes(data)), (data,))

    def test_ascii_breadcrumbs_are_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tempdir_text:
            payload = Path(tempdir_text) / "BurnImage.efi"
            payload.write_bytes(
                b"NB10 /data/devops/jenkins/workspace/job/Build/Sky1UnitTest/BurnImage.dll"
            )
            findings = audit_targets([(payload.name, payload)])

        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].path, "BurnImage.efi")
        self.assertIn("NB10", findings[0].reasons)
        self.assertIn("Jenkins workspace", findings[0].reasons)

    def test_mixed_case_codeview_noise_is_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as tempdir_text:
            payload = Path(tempdir_text) / "bootloader3.img"
            payload.write_bytes(b"\x00\x01random-bytes-rSds-more-random\x02\x03")
            findings = audit_targets([(payload.name, payload)])

        self.assertEqual(findings, [])

    def test_utf16_workspace_path_is_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tempdir_text:
            payload = Path(tempdir_text) / "Shell.efi"
            payload.write_bytes("/workspaces/edk2-cix".encode("utf-16le"))
            findings = audit_targets([(payload.name, payload)])

        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0].text, "/workspaces/edk2-cix")
        self.assertIn("/workspaces/", findings[0].reasons)

    def test_var_tmp_path_is_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tempdir_text:
            payload = Path(tempdir_text) / "BuildOptions"
            payload.write_bytes(b"/var/tmp/edk2-cix-custom-workspace/Build/O6/RELEASE_GCC")
            findings = audit_targets([(payload.name, payload)])

        self.assertEqual(len(findings), 1)
        self.assertIn("/var/tmp/", findings[0].reasons)

    def test_tmpdir_environment_path_is_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tempdir_text:
            payload = Path(tempdir_text) / "BuildOptions"
            payload.write_bytes(b"/custom-temp-root/edk2-cix-custom-workspace/Build/O6")
            with mock.patch.dict("os.environ", {"TMPDIR": "/custom-temp-root"}, clear=False):
                findings = audit_targets([(payload.name, payload)])

        self.assertEqual(len(findings), 1)
        self.assertIn("TMPDIR path", findings[0].reasons)

    def test_windows_workspace_path_is_detected(self) -> None:
        with tempfile.TemporaryDirectory() as tempdir_text:
            payload = Path(tempdir_text) / "FlashUpdate.efi"
            payload.write_bytes(b"C:\\Users\\builder\\workspace\\FlashUpdate.pdb")
            findings = audit_targets([(payload.name, payload)])

        self.assertEqual(len(findings), 1)
        self.assertIn("Windows drive path", findings[0].reasons)
        self.assertIn(".pdb", findings[0].reasons)

    def test_bare_pdb_binary_noise_is_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as tempdir_text:
            payload = Path(tempdir_text) / "bootloader3.img"
            payload.write_bytes(b"\x00.PDB\x00")
            findings = audit_targets([(payload.name, payload)])

        self.assertEqual(findings, [])

    def test_shell_help_example_is_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as tempdir_text:
            payload = Path(tempdir_text) / "Shell.efi"
            payload.write_bytes(b"    Shell> set -v EFI_SOURCE c:\\project\\EFI1.1")
            findings = audit_targets([(payload.name, payload)])

        self.assertEqual(findings, [])

    def test_short_binary_noise_is_not_mistaken_for_windows_path(self) -> None:
        with tempfile.TemporaryDirectory() as tempdir_text:
            payload = Path(tempdir_text) / "cix_flash_all.bin"
            payload.write_bytes(b"v:/+p q:\\{6 g93k:\\( g1a:/_P h:/K")
            findings = audit_targets([(payload.name, payload)])

        self.assertEqual(findings, [])

    def test_build_options_paths_are_normalized(self) -> None:
        temp_workspace_root = (Path(tempfile.gettempdir()) / "edk2-cix-custom-workspace").as_posix()
        original = "\n".join(
            (
                f"Active Platform: {temp_workspace_root}/edk2-platforms/Platform/Radxa/Orion/O6/O6.dsc",
                f"Flash Image Definition: {temp_workspace_root}/edk2-platforms/Platform/Radxa/Orion/O6/O6.fdf",
                "gCommandLineDefines: {'BUILD_DATE': '2026-03-31T00:00:00+00:00'}",
            )
        )
        normalized = normalize_build_options_text(
            original,
            "src/edk2-platforms/Platform/Radxa/Orion/O6/O6.dsc",
            "src/edk2-platforms/Platform/Radxa/Orion/O6/O6.fdf",
        )

        self.assertIn(
            "Active Platform: src/edk2-platforms/Platform/Radxa/Orion/O6/O6.dsc",
            normalized,
        )
        self.assertIn(
            "Flash Image Definition: src/edk2-platforms/Platform/Radxa/Orion/O6/O6.fdf",
            normalized,
        )
        self.assertNotIn(temp_workspace_root, normalized)


if __name__ == "__main__":
    unittest.main()
