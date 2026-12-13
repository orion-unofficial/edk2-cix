#!/usr/bin/env python3
"""Regression coverage for the AArch64 exception-library source adaptation."""

import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from subprocess import CompletedProcess

from integration.radxa_source_compatibility import (
    ARM_LIB_NEW, ARM_LIB_OLD, GCC_TOOL_DEFINITIONS, STMM_GCC_PREFIX_FALLBACK,
    gcc_toolchain_updates, update_arm_lib_binding,
    DEPENDENCY_BINDINGS, DESCRIPTORS, DXE_EXCEPTION, LEGACY_EXCEPTION, adapt_source_libraries,
    inf_library_classes, TRANSFER_LIST_INPUTS, TRANSFER_LIST_NEW, TRANSFER_LIST_OLD,
    LTO_MAKEFILE, LTO_NEW_PATH, LTO_OLD_PATH, PORT_RESOLUTIONS,
    lto_linker_updates, reviewed_port_resolution, validate_source_libraries,
)
from reconstruction_common import ReconstructionError, git
from integration.validate_radxa13_source import GitTree


class ExceptionLibraryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="radxa-source-compatibility-")
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name)
        git(self.repo, "init", "-b", "build")
        git(self.repo, "config", "user.name", "Compatibility Test")
        git(self.repo, "config", "user.email", "compatibility@example.invalid")

    def fixture(self, *, historical=False, aarch64=True, mirror=False, duplicate=False,
                modern=False, dependencies=True, selected=True, missing_provider=False):
        descriptor = ("# retained\r\n[LibraryClasses]\r\n"
                      "  DefaultExceptionHandlerLib|Silicon/CIX/Default.inf\r\n"
                      f"  CpuExceptionHandlerLib|{LEGACY_EXCEPTION}\r\n"
                      "# tail\r\n").encode()
        if duplicate:
            descriptor += f"  CpuExceptionHandlerLib|{LEGACY_EXCEPTION}\r\n".encode()
        if modern:
            descriptor = descriptor.replace(b"[LibraryClasses]", b"[LibraryClasses.common]")
            descriptor += (
                "[LibraryClasses.common]\r\n"
                "  ArmSmcLib|MdePkg/Library/ArmSmcLib.inf\r\n"
                "  NetLib|NetworkPkg/Library/NetLib.inf\r\n"
                "[LibraryClasses.common.DXE_RUNTIME_DRIVER]\r\n"
                "  ArmSmcLib|MdePkg/Library/ArmSmcLib.inf\r\n"
                "[Components]\r\n"
            ).encode()
            for name, consumer, provider, _ in DEPENDENCY_BINDINGS:
                descriptor += (("  " if selected else "# ") + consumer + "\r\n").encode()
                module = self.repo / ("src/edk2/" + consumer)
                module.parent.mkdir(parents=True, exist_ok=True)
                module.write_bytes(("[LibraryClasses]\r\n" + (name if dependencies else "BaseLib") + "\r\n").encode())
                if not missing_provider:
                    library = self.repo / ("src/edk2/" + provider)
                    library.parent.mkdir(parents=True, exist_ok=True)
                    library.write_bytes(("[Defines]\r\n  LIBRARY_CLASS = " + name + "\r\n").encode())
        for path in DESCRIPTORS:
            dest = self.repo / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            if mirror and path.startswith("custom/"):
                import os
                dest.symlink_to(os.path.relpath(self.repo / DESCRIPTORS[0], dest.parent))
            else:
                dest.write_bytes(descriptor)
        inf = self.repo / ("src/edk2/" + DXE_EXCEPTION)
        inf.parent.mkdir(parents=True, exist_ok=True)
        inf.write_bytes(b"[Sources.AARCH64]\r\nAArch64/ArmExceptionLib.c\r\n" if aarch64 else b"[Sources.X64]\n")
        if historical:
            old = self.repo / ("src/edk2/" + LEGACY_EXCEPTION)
            old.parent.mkdir(parents=True, exist_ok=True)
            old.write_bytes(b"[Sources.AARCH64]\n")
        git(self.repo, "add", ".")
        git(self.repo, "-c", "commit.gpgsign=false", "commit", "-m", "preimage")
        return git(self.repo, "rev-parse", "HEAD").stdout.strip(), descriptor

    def test_reviewed_merge_requires_all_three_inputs_and_the_exact_result(self):
        with patch("integration.radxa_source_compatibility.ref_exists", return_value=True):
            for (path, inputs), (ref, result) in PORT_RESOLUTIONS.items():
                with self.subTest(path=path), patch("integration.radxa_source_compatibility.git") as lookup:
                    lookup.return_value = CompletedProcess([], 0, f"100644 blob {result}\t{path}\n", "")
                    self.assertEqual(reviewed_port_resolution(self.repo, path, inputs), ref)
                    self.assertIsNone(reviewed_port_resolution(self.repo, path, (inputs[1], inputs[0], inputs[2])))
                    lookup.return_value = CompletedProcess([], 0, f"100644 blob {inputs[0]}\t{path}\n", "")
                    self.assertIsNone(reviewed_port_resolution(self.repo, path, inputs))

    def test_lto_updates_only_the_reviewed_custom_linker_flags(self):
        old = LTO_OLD_PATH.encode()
        makefile = (
            b'\tif [[ "$(ARTEFACT_MODE)" == "custom" ]]; then \\\r\n'
            b'\t\tlto_flag=\r\n'
            b'\t\t\t"  DEBUG_GCC5_AARCH64_DLINK_FLAGS = -L\\$$(WORKSPACE)/' + old + b' -llto-aarch64"\r\n'
            b'\t\t\t"RELEASE_GCC5_AARCH64_DLINK_FLAGS = -L\\$$(WORKSPACE)/' + old + b' -llto-aarch64"\r\n'
            b'\tif [[ "$${#tool_def_overrides[@]}" -ne 0 ]]; then\r\n'
        )
        archive = f"src/edk2/{LTO_NEW_PATH}/liblto-aarch64.a"
        tree = Mock(spec=GitTree)
        tree.entries = {LTO_MAKEFILE: Mock(mode="100644"), archive: Mock(mode="100644")}
        blobs = {LTO_MAKEFILE: makefile, archive: b"\x7fELF\x02\x01" + b"\0" * 10 + b"\x01\x00\xb7\x00"}
        tree.blob.side_effect = blobs.__getitem__
        self.assertEqual(lto_linker_updates(tree), {LTO_MAKEFILE: makefile.replace(old, LTO_NEW_PATH.encode())})
        blobs[LTO_MAKEFILE] = makefile.replace(b"DEBUG_GCC5", b"UNKNOWN_GCC5")
        with self.assertRaisesRegex(ReconstructionError, "one DEBUG and one RELEASE"):
            lto_linker_updates(tree)

    def test_gcc_transition_requires_reviewed_recipe_lines(self):
        recipe = b"\tbuild -a AARCH64 -t GCC5"
        tree = Mock(spec=GitTree)
        tree.entries = {path: Mock(mode="100644") for path in (LTO_MAKEFILE, GCC_TOOL_DEFINITIONS)}
        tools = b"*_GCC_AARCH64_CC_PATH = ENV(GCC_AARCH64_PREFIX)gcc\r\n"
        blobs = {LTO_MAKEFILE: b"# unrelated recipe edit\n" + recipe + b"\n",
                 GCC_TOOL_DEFINITIONS: tools}
        tree.blob.side_effect = blobs.__getitem__
        reviewed = {LTO_MAKEFILE: {hashlib.sha256(recipe).hexdigest()}}
        with patch("integration.radxa_source_compatibility.GCC_BUILD_MAKEFILES", reviewed):
            self.assertEqual(gcc_toolchain_updates(tree, {}), {
                LTO_MAKEFILE: blobs[LTO_MAKEFILE].replace(b"GCC5", b"GCC"),
            })
            blobs[LTO_MAKEFILE] += b"\tbuild -a AARCH64 -t GCC5\n"
            with self.assertRaisesRegex(ReconstructionError, "unexpected GCC5 recipe preimage"):
                gcc_toolchain_updates(tree, {})
            blobs[LTO_MAKEFILE] = (b"\tbuild -a AARCH64 -t GCC\n"
                                   b"CIX_RELEASE_STMM_ARGS = --cross-compile " + STMM_GCC_PREFIX_FALLBACK + b"\n")
            self.assertEqual(gcc_toolchain_updates(tree, {}), {})
            blobs[LTO_MAKEFILE] += b"\tbuild -a AARCH64 -t GCC5\n"
            with self.assertRaisesRegex(ReconstructionError, "unexpected GCC5 recipe preimage"):
                gcc_toolchain_updates(tree, {})
            blobs[GCC_TOOL_DEFINITIONS] += b"*_GCC5_AARCH64_CC_PATH = gcc\n"
            self.assertEqual(gcc_toolchain_updates(tree, {}), {})

    def test_arm_library_relocation_requires_one_aarch64_binding(self):
        new = "src/edk2/" + ARM_LIB_NEW
        tree = Mock(spec=GitTree)
        tree.entries = {new: Mock(mode="100644")}
        tree.resolve.return_value = new
        tree.blob.return_value = b"  LIBRARY_CLASS = ArmLib\r\n[Sources.AARCH64]\r\n"
        binding = f"  ArmLib|{ARM_LIB_OLD} # retain\r\n".encode()
        self.assertEqual(update_arm_lib_binding(tree, DESCRIPTORS[0], binding),
                         binding.replace(ARM_LIB_OLD.encode(), ARM_LIB_NEW.encode()))
        with self.assertRaisesRegex(ReconstructionError, "unexpected obsolete ArmBaseLib"):
            update_arm_lib_binding(tree, DESCRIPTORS[0], binding * 2)
        tree.blob.return_value = b"  LIBRARY_CLASS = ArmLib\r\n[Sources.X64]\r\n"
        with self.assertRaisesRegex(ReconstructionError, "missing relocated AArch64 ArmLib"):
            update_arm_lib_binding(tree, DESCRIPTORS[0], binding)

    def transfer_list_fixture(self, *, missing_input=False, duplicate=False):
        self.fixture(historical=True, mirror=True)
        descriptor = self.repo / DESCRIPTORS[0]
        binding = f"  ArmTransferListLib|{TRANSFER_LIST_OLD} # local mapping\r\n".encode()
        descriptor.write_bytes(descriptor.read_bytes() + binding * (2 if duplicate else 1))
        inputs = TRANSFER_LIST_INPUTS[:-1] if missing_input else TRANSFER_LIST_INPUTS
        for path in (TRANSFER_LIST_NEW, *inputs):
            dest = self.repo / "src/edk2" / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(b"[Defines]\n  LIBRARY_CLASS = ArmTransferListLib\n")
        git(self.repo, "add", ".")
        git(self.repo, "commit", "-m", "Use relocated Transfer List provider")
        return git(self.repo, "rev-parse", "HEAD").stdout.strip()

    def test_relocated_transfer_list_keeps_the_overlay_mirror_and_line_endings(self):
        before = self.transfer_list_fixture()
        after = adapt_source_libraries(self.repo, before)
        old, new = GitTree(self.repo, before), GitTree(self.repo, after)
        self.assertEqual(new.blob(DESCRIPTORS[0]), old.blob(DESCRIPTORS[0]).replace(
            TRANSFER_LIST_OLD.encode(), TRANSFER_LIST_NEW.encode(),
        ))
        self.assertEqual(new.entries[DESCRIPTORS[1]], old.entries[DESCRIPTORS[1]])
        self.assertEqual(adapt_source_libraries(self.repo, after), after)

    def test_transfer_list_rejects_missing_input_and_ambiguous_binding(self):
        for kwargs, error in (({"missing_input": True}, "missing relocated Transfer List input"),
                              ({"duplicate": True}, "unexpected old Transfer List binding")):
            with self.subTest(**kwargs):
                current = git(self.repo, "rev-parse", "--verify", "HEAD", check=False)
                if current.returncode == 0:
                    git(self.repo, "rm", "-r", ".")
                    git(self.repo, "commit", "-m", "reset fixture")
                before = self.transfer_list_fixture(**kwargs)
                with self.assertRaisesRegex(ReconstructionError, error):
                    adapt_source_libraries(self.repo, before)

    def test_modern_source_has_only_two_byte_preserving_edits_and_child_commit(self):
        before, descriptor = self.fixture()
        with self.assertRaisesRegex(ReconstructionError, "obsolete Sky1"):
            validate_source_libraries(self.repo, before)
        after = adapt_source_libraries(self.repo, before)
        validate_source_libraries(self.repo, after)
        self.assertEqual(git(self.repo, "rev-parse", after + "^").stdout.strip(), before)
        self.assertEqual(git(self.repo, "rev-parse", "build").stdout.strip(), before)
        self.assertEqual(git(self.repo, "diff", "--name-only", before, after).stdout.splitlines(),
                         sorted(DESCRIPTORS))
        tree = GitTree(self.repo, after)
        for path in DESCRIPTORS:
            self.assertEqual(tree.blob(path), descriptor.replace(LEGACY_EXCEPTION.encode(), DXE_EXCEPTION.encode()))
        self.assertEqual(adapt_source_libraries(self.repo, after), after)
        self.assertIn("Source-Compatibility-Input: " + before,
                      git(self.repo, "show", "-s", "--format=%B", after).stdout)

    def test_mirror_symlink_is_preserved_and_only_real_source_is_changed(self):
        before, _ = self.fixture(mirror=True)
        after = adapt_source_libraries(self.repo, before)
        self.assertEqual(git(self.repo, "diff", "--name-only", before, after).stdout.splitlines(), [DESCRIPTORS[0]])
        self.assertEqual(GitTree(self.repo, before).entries[DESCRIPTORS[1]],
                         GitTree(self.repo, after).entries[DESCRIPTORS[1]])

    def test_historical_library_is_left_unchanged(self):
        before, _ = self.fixture(historical=True)
        self.assertEqual(adapt_source_libraries(self.repo, before), before)

    def test_replacement_without_aarch64_is_rejected(self):
        before, _ = self.fixture(aarch64=False)
        with self.assertRaisesRegex(ReconstructionError, "lacks AArch64"):
            adapt_source_libraries(self.repo, before)

    def test_unexpected_duplicate_binding_is_rejected(self):
        before, _ = self.fixture(duplicate=True)
        with self.assertRaisesRegex(ReconstructionError, "unexpected obsolete"):
            adapt_source_libraries(self.repo, before)

    def test_modern_dependencies_are_corrected_together_in_matching_scopes(self):
        before, descriptor = self.fixture(modern=True)
        after = adapt_source_libraries(self.repo, before)
        validate_source_libraries(self.repo, after)
        expected = descriptor.replace(LEGACY_EXCEPTION.encode(), DXE_EXCEPTION.encode())
        for name, _, provider, anchor in DEPENDENCY_BINDINGS:
            prefix = ("  " + anchor + "|").encode()
            lines = expected.splitlines(keepends=True)
            addition = ("  " + name + "|" + provider + "\r\n").encode()
            expected = b"".join(line + (addition if line.startswith(prefix) else b"")
                                for line in lines)
        tree = GitTree(self.repo, after)
        for path in DESCRIPTORS:
            self.assertEqual(tree.blob(path), expected)
        self.assertEqual(adapt_source_libraries(self.repo, after), after)
        self.assertEqual(git(self.repo, "diff", "--name-only", before, after).stdout.splitlines(), sorted(DESCRIPTORS))

    def test_old_module_dependencies_do_not_add_modern_bindings(self):
        before, _ = self.fixture(modern=True, dependencies=False, historical=True)
        self.assertEqual(adapt_source_libraries(self.repo, before), before)

    def test_unselected_modern_modules_do_not_add_bindings(self):
        before, _ = self.fixture(modern=True, selected=False, historical=True)
        self.assertEqual(adapt_source_libraries(self.repo, before), before)

    def test_missing_required_provider_is_rejected(self):
        before, _ = self.fixture(modern=True, missing_provider=True)
        with self.assertRaisesRegex(ReconstructionError, "missing selected dependency provider"):
            adapt_source_libraries(self.repo, before)

    def test_inf_dependencies_exclude_other_architectures(self):
        self.assertEqual(inf_library_classes(
            b"[LibraryClasses]\r\nGptLib # comment\r\n"
            b"[LibraryClasses.AARCH64]\r\nArmSmcccSocIdLib\r\n"
            b"[LibraryClasses.X64]\r\nOtherLib\r\n"
            b"[Sources]\r\nUnrelatedName\r\n"), {"GptLib", "ArmSmcccSocIdLib"})

    def test_provider_class_must_match_selected_requirement(self):
        before, _ = self.fixture(modern=True)
        provider = self.repo / ("src/edk2/" + DEPENDENCY_BINDINGS[0][2])
        provider.write_bytes(b"[Defines]\n  LIBRARY_CLASS = WrongLib\n")
        git(self.repo, "add", ".")
        git(self.repo, "-c", "commit.gpgsign=false", "commit", "-m", "bad provider")
        before = git(self.repo, "rev-parse", "HEAD").stdout.strip()
        with self.assertRaisesRegex(ReconstructionError, "does not declare GptLib"):
            adapt_source_libraries(self.repo, before)

    def test_modern_mirror_and_crlf_bytes_are_preserved(self):
        before, _ = self.fixture(modern=True, mirror=True)
        after = adapt_source_libraries(self.repo, before)
        self.assertEqual(git(self.repo, "diff", "--name-only", before, after).stdout.splitlines(), [DESCRIPTORS[0]])
        old, new = GitTree(self.repo, before), GitTree(self.repo, after)
        self.assertEqual(old.entries[DESCRIPTORS[1]], new.entries[DESCRIPTORS[1]])
        self.assertNotIn(b"\n", new.blob(DESCRIPTORS[0]).replace(b"\r\n", b""))


if __name__ == "__main__":
    unittest.main()
