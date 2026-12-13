#!/usr/bin/env python3
"""Exercise resolved firmware behaviour directly from the manifested source trees."""
from __future__ import annotations

import ast
import hashlib
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

from reconstruction_common import immutable_records, show_file


ROOT = Path(__file__).resolve().parents[2]
SKY1 = "src/edk2-platforms/Platform/CIX/Sky1/"
RESET = SKY1 + "Library/ArmPsciResetSystemLib/"
CAPSULE = "src/edk2/MdeModulePkg/Library/DxeCapsuleLibFmp/"


class CheckpointTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.commits = {row["ref"]: row["object_id"] for row in immutable_records(ROOT)
                       if row.get("object_id")}

    def port(self, path):
        commit = self.commits["source/port/radxa/1.3.1/edk2-stable202408.01"]
        return show_file(ROOT, commit, path).decode().replace("\r\n", "\n")

    def overlay(self, path):
        # Both releases use the same reviewed overlay. Exercise the common
        # implementation once, while checking both checkpoint sources.
        versions = [show_file(ROOT, self.commits[f"source/unofficial/{release}/edk2-stable202305"],
                              "custom/overlay/edk2/" + path) for release in ("1.3.0", "1.3.1")]
        self.assertEqual(versions[0], versions[1], path)
        return versions[0]

    def test_o6_cppc_references(self):
        commit = self.commits["source/unofficial/1.2.2/edk2-stable202211"]
        body = show_file(ROOT, commit,
                         "custom/overlay/edk2-platforms/Platform/CIX/Sky1/Drivers/AcpiSocTables/Dsdt-CPU.asl")
        self.assertEqual(hashlib.sha256(body).hexdigest(),
                         "96eae7036838cadd3dbb9418bc2b7be0428c4f9b083f1e02ecd702b64fcd0bb3")
        groups = re.findall(rb"CPPC_PACKAGE_INIT\s*\([^\n]*, (CIX_CPU_\d+_\d+_REF_PERF)\)", body)
        expected = [f"CIX_CPU_{first}_{first + 1}_REF_PERF".encode()
                    for first in range(0, 12, 2) for _ in range(2)]
        self.assertEqual(groups, expected)

    def test_pcdbuild_uses_new_make_variable_and_exact_windows_escapes(self):
        module = ast.parse(self.overlay("BaseTools/Source/Python/Workspace/DscBuildData.py"))
        namespace = {target.id: ast.literal_eval(node.value)
                     for node in module.body if isinstance(node, ast.Assign)
                     for target in node.targets if isinstance(target, ast.Name)
                     and target.id in ("LinuxCFLAGS", "PcdMakefileEnd")}
        self.assertEqual(namespace["LinuxCFLAGS"],
                         "CFLAGS += -Wno-pointer-to-int-cast -Wno-unused-variable ")
        self.assertEqual(namespace["PcdMakefileEnd"],
                         "\n!INCLUDE $(BASE_TOOLS_PATH)\\Source\\C\\Makefiles\\ms.common\n"
                         "!INCLUDE $(BASE_TOOLS_PATH)\\Source\\C\\Makefiles\\ms.app\n")
        if shutil.which("make"):
            result = subprocess.run(["make", "--no-print-directory", "-f", "-"],
                                    input=("CFLAGS := -DREVIEWED_BASE\n" + namespace["LinuxCFLAGS"] +
                                           "\nall:\n\t@printf '%s\\n' '$(CFLAGS)'\n").encode(),
                                    capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr.decode())
            self.assertEqual(result.stdout.strip(),
                             b"-DREVIEWED_BASE -Wno-pointer-to-int-cast -Wno-unused-variable")

    def compile_run(self, sources):
        with tempfile.TemporaryDirectory(prefix="checkpoint-semantics-") as tmp:
            root = Path(tmp)
            files = []
            for name, body in sources.items():
                file = root / name
                file.write_text(body)
                files.append(str(file))
            result = subprocess.run(["cc", "-std=c11", "-Wall", "-Werror", *files, "-o", str(root / "test")], capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr.decode())
            subprocess.run([str(root / "test")], check=True, capture_output=True)

    @unittest.skipUnless(shutil.which("cc"), "host C compiler unavailable")
    def test_both_capsule_inf_variants_link_one_global(self):
        common = self.port(CAPSULE + "DxeCapsuleLib.c")
        runtime = self.port(CAPSULE + "DxeCapsuleRuntime.c")
        declaration = re.compile(r"(?m)^(?:extern )?BOOLEAN\s+mDxeCapsuleLibReadyToBootEvent[^\n]*$")
        for inf in ("DxeCapsuleLib.inf", "DxeRuntimeCapsuleLib.inf"):
            body = self.port(CAPSULE + inf)
            section = re.search(r"\[Sources\]\n(.*?)(?=\n\[)", body, re.S)[1]
            # These source lists have no build-condition branches.
            self.assertNotIn("!if", section.lower())
            self.assertIn("  DxeCapsuleLib.c\n", section)
            selected = {"common.c": "typedef int BOOLEAN;\n#define FALSE 0\n" + declaration.search(common)[0] + "\nint read_common(void) { return mDxeCapsuleLibReadyToBootEvent; }\n"}
            if inf == "DxeRuntimeCapsuleLib.inf":
                self.assertIn("  DxeCapsuleRuntime.c\n", section)
                selected["runtime.c"] = "typedef int BOOLEAN;\n" + declaration.search(runtime)[0] + "\nvoid set_ready(void) { mDxeCapsuleLibReadyToBootEvent = 1; }\n"
                main = "void set_ready(void); int read_common(void); int main(void) { if (read_common()) return 1; set_ready(); return read_common() != 1; }\n"
            else:
                self.assertNotIn("DxeCapsuleRuntime.c", section)
                main = "int read_common(void); int main(void) { return read_common(); }\n"
            selected["main.c"] = main
            with self.subTest(inf=inf):
                self.compile_run(selected)

    @unittest.skipUnless(shutil.which("cc"), "host C compiler unavailable")
    def test_standard_reset_entry_points_and_vendor_fallback(self):
        source = self.port(RESET + "ResetSystemLib.c")
        source = re.sub(r"(?m)^#include.*\n", "", source)
        inf = self.port(RESET + "ResetSystemLib.inf")
        self.assertIn("[Sources]\n  ResetSystemLib.c", inf)
        self.assertNotIn("ArmPsciResetSystemLib.c", inf)
        self.assertIn("ResetSystemLib|Platform/CIX/Sky1/Library/ArmPsciResetSystemLib/ResetSystemLib.inf",
                      self.port(SKY1 + "Sky1Common.dsc.inc"))
        stubs = r'''
#include <setjmp.h>
#include <stdlib.h>
#define STATIC static
#define VOID void
#define IN
#define OPTIONAL
#define FALSE 0
#define EFIAPI
#define DEBUG(x) ((void)0)
#define ASSERT(x) do { if (!(x)) ++asserts; } while (0)
#define EFI_ERROR(x) (((x) & ((EFI_STATUS)1 << (sizeof(EFI_STATUS)*8 - 1))) != 0)
#define ARM_SMC_ID_PSCI_SYSTEM_RESET 0x84000009UL
#define ARM_SMC_ID_PSCI_SYSTEM_OFF 0x84000008UL
#define FixedPcdGet8(x) 0
#define OUTPUT 0
#define INOUT_LOW 0
#define INTERRUPT_DISABLE 0
#define INTERRUPT_TYPE_DEFAULT 0
typedef unsigned long UINTN;
typedef unsigned long EFI_STATUS;
typedef enum { EfiResetWarm, EfiResetCold, EfiResetShutdown, EfiResetPlatformSpecific } EFI_RESET_TYPE;
typedef struct { UINTN Arg0; } ARM_SMC_ARGS;
typedef struct { int Reserved; } EC_PARAMS_FORCE_EC_RESET;
static jmp_buf end;
static EFI_STATUS ec_status;
static int ec_calls, smc_calls, gpio_calls, waits, asserts;
static UINTN last_smc;
static EFI_STATUS ForceEcReset(EC_PARAMS_FORCE_EC_RESET *p) { if (p->Reserved) abort(); ++ec_calls; return ec_status; }
static void ArmCallSmc(ARM_SMC_ARGS *p) { ++smc_calls; last_smc=p->Arg0; }
static void GpioConfig(int a,int b,int c,int d,int e) { ++gpio_calls; }
static void CpuDeadLoop(void) { ++waits; longjmp(end, 1); }
'''
        checks = r'''
static int run(EFI_RESET_TYPE type, EFI_STATUS status) {
  ec_status=status; ec_calls=smc_calls=gpio_calls=waits=asserts=0; last_smc=0;
  if (!setjmp(end)) ResetSystem(type, 0, 0, 0);
  return 0;
}
int main(void) {
  run(EfiResetPlatformSpecific, 0);
  if (ec_calls!=1 || smc_calls || gpio_calls || waits!=1) return 1;
  run(EfiResetPlatformSpecific, (EFI_STATUS)1 << (sizeof(EFI_STATUS)*8 - 1));
  if (ec_calls!=1 || smc_calls!=1 || last_smc!=ARM_SMC_ID_PSCI_SYSTEM_RESET || waits!=1) return 2;
  run(EfiResetCold, 0);
  if (ec_calls || smc_calls!=1 || last_smc!=ARM_SMC_ID_PSCI_SYSTEM_RESET || waits!=1) return 3;
  run(EfiResetWarm, 0);
  if (ec_calls || smc_calls!=1 || last_smc!=ARM_SMC_ID_PSCI_SYSTEM_RESET || waits!=1) return 4;
  run(EfiResetShutdown, 0);
  if (ec_calls || gpio_calls!=5 || smc_calls!=1 || last_smc!=ARM_SMC_ID_PSCI_SYSTEM_OFF || waits!=1) return 5;
  run(EfiResetPlatformSpecific, 1); /* UEFI warning is not an error. */
  if (ec_calls!=1 || smc_calls || gpio_calls || waits!=1) return 7;
  run((EFI_RESET_TYPE)999, 0);
  if (ec_calls || gpio_calls || smc_calls || waits || asserts!=1) return 6;
  return 0;
}
'''
        self.compile_run({"reset.c": stubs + source + checks})

    @unittest.skipUnless(shutil.which("cc"), "host C compiler unavailable")
    def test_secure_boot_fetch_mixed_payloads_and_cleanup(self):
        source = self.overlay("SecurityPkg/Library/SecureBootVariableProvisionLib/"
                              "SecureBootVariableProvisionLib.c").decode()
        source = source[:source.index("/**\n  Enroll a key/certificate")]
        source = re.sub(r"(?m)^#include.*\n", "", source)
        stubs = r'''
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#define STATIC static
#define BOOLEAN int
#define TRUE 1
#define FALSE 0
#define IN
#define OUT
#define CONST const
#define VOID void
#define DEBUG(x) ((void)0)
#define EFI_SUCCESS 0UL
#define EFI_NOT_FOUND 1UL
#define EFI_INVALID_PARAMETER 2UL
#define EFI_OUT_OF_RESOURCES 3UL
#define EFI_ERROR(x) ((x) != EFI_SUCCESS)
#define EFI_SECTION_RAW 0
#define CopyMem memcpy
typedef uint8_t UINT8;
typedef size_t UINTN;
typedef unsigned long EFI_STATUS;
typedef struct { UINT8 bytes[16]; } EFI_GUID;
typedef struct {
  EFI_GUID SignatureType;
  uint32_t SignatureListSize, SignatureHeaderSize, SignatureSize;
} EFI_SIGNATURE_LIST;
typedef struct { VOID *Data; UINTN DataSize; } SECURE_BOOT_CERTIFICATE_INFO;
static int allocations, rsa_allocations, realloc_calls, create_calls;
static int fail_realloc, fail_create;
static const UINT8 *sections[4];
static UINTN section_sizes[4], section_count;
static VOID *Allocate(UINTN size) {
  VOID *p = malloc(size);
  if (p != NULL) ++allocations;
  return p;
}
static VOID FreePool(VOID *p) { if (p != NULL) { --allocations; free(p); } }
static VOID *ReallocatePool(UINTN old_size, UINTN new_size, VOID *old) {
  (void)old_size;
  ++realloc_calls;
  if (realloc_calls == fail_realloc) return NULL;
  VOID *p = realloc(old, new_size);
  if (p != NULL && old == NULL) ++allocations;
  return p;
}
static EFI_STATUS GetSectionFromAnyFv(EFI_GUID *guid, int kind, UINTN index,
                                     VOID **buffer, UINTN *size) {
  (void)guid; (void)kind;
  if (index >= section_count) return EFI_NOT_FOUND;
  *size = section_sizes[index]; *buffer = Allocate(*size);
  if (*buffer == NULL) abort();
  memcpy(*buffer, sections[index], *size);
  return EFI_SUCCESS;
}
static BOOLEAN RsaGetPublicKeyFromX509(VOID *buffer, UINTN size, VOID **rsa) {
  if (size != 4 || memcmp(buffer, "X509", 4)) return FALSE;
  *rsa = malloc(1); if (*rsa == NULL) abort(); ++rsa_allocations; return TRUE;
}
static VOID RsaFree(VOID *rsa) { --rsa_allocations; free(rsa); }
static EFI_STATUS SecureBootCreateDataFromInput(UINTN *size, EFI_SIGNATURE_LIST **out,
                                              UINTN count, SECURE_BOOT_CERTIFICATE_INFO *info) {
  ++create_calls;
  if (fail_create) return EFI_INVALID_PARAMETER;
  if (count != 1 || info->DataSize != 4 || memcmp(info->Data, "X509", 4)) abort();
  *size = sizeof(EFI_SIGNATURE_LIST) + sizeof(EFI_GUID) + 1;
  *out = Allocate(*size); if (*out == NULL) abort();
  memset(*out, 0, *size);
  (*out)->SignatureListSize = (uint32_t)*size;
  (*out)->SignatureSize = sizeof(EFI_GUID) + 1;
  ((UINT8 *)*out)[*size - 1] = 0x58;
  return EFI_SUCCESS;
}
'''
        checks = r'''
static int run(const UINT8 **data, UINTN *sizes, UINTN count, EFI_STATUS expected,
               int expected_creates, int expected_reallocs, UINTN expected_size,
               const UINT8 *expected_data) {
  UINTN size = 99;
  EFI_SIGNATURE_LIST *out = (VOID *)(uintptr_t)1;
  EFI_GUID guid = {{0}};
  section_count = count; create_calls = realloc_calls = 0;
  for (UINTN i = 0; i < count; ++i) { sections[i] = data[i]; section_sizes[i] = sizes[i]; }
  EFI_STATUS status = SecureBootFetchData(&guid, &size, &out);
  if (status != expected || create_calls != expected_creates || realloc_calls != expected_reallocs)
    return 1;
  if (expected != EFI_SUCCESS) {
    if (out != NULL || size != 0) return 2;
  } else {
    if (size != expected_size || (expected_data && memcmp(out, expected_data, size))) return 3;
    FreePool(out);
  }
  return allocations != 0 || rsa_allocations != 0 ? 4 : 0;
}
int main(void) {
  UINT8 esl[sizeof(EFI_SIGNATURE_LIST) + sizeof(EFI_GUID) + 1] = {0};
  EFI_SIGNATURE_LIST *list = (VOID *)esl;
  list->SignatureListSize = sizeof(esl); list->SignatureSize = sizeof(EFI_GUID) + 1;
  esl[sizeof(esl) - 1] = 0x45;
  const UINT8 *data[] = {(const UINT8 *)"X509", esl, (const UINT8 *)"bad"};
  UINTN sizes[] = {4, sizeof(esl), 3};
  UINT8 mixed[sizeof(esl) * 2]; memcpy(mixed, esl, sizeof(esl));
  mixed[sizeof(esl) - 1] = 0x58; memcpy(mixed + sizeof(esl), esl, sizeof(esl));
  if (run(data, sizes, 0, EFI_NOT_FOUND, 0, 0, 0, NULL)) return 1;
  if (run(data, sizes, 1, EFI_SUCCESS, 1, 1, sizeof(esl), mixed)) return 2;
  if (run(data + 1, sizes + 1, 1, EFI_SUCCESS, 0, 1, sizeof(esl), esl)) return 3;
  if (run(data, sizes, 2, EFI_SUCCESS, 1, 2, sizeof(mixed), mixed)) return 4;
  if (run(data, sizes, 3, EFI_INVALID_PARAMETER, 1, 2, 0, NULL)) return 5;
  if (run(data + 2, sizes + 2, 1, EFI_INVALID_PARAMETER, 0, 0, 0, NULL)) return 6;
  fail_realloc = 1;
  if (run(data, sizes, 1, EFI_OUT_OF_RESOURCES, 1, 1, 0, NULL)) return 7;
  fail_realloc = 2;
  if (run(data, sizes, 2, EFI_OUT_OF_RESOURCES, 1, 2, 0, NULL)) return 8;
  fail_realloc = 0; fail_create = 1;
  if (run(data, sizes, 1, EFI_INVALID_PARAMETER, 1, 0, 0, NULL)) return 9;
  fail_create = 0;
  list->SignatureListSize = sizeof(esl) + 1;
  if (run(data + 1, sizes + 1, 1, EFI_INVALID_PARAMETER, 0, 0, 0, NULL)) return 10;
  list->SignatureListSize = sizeof(esl); list->SignatureSize = sizeof(EFI_GUID) + 2;
  if (run(data + 1, sizes + 1, 1, EFI_INVALID_PARAMETER, 0, 0, 0, NULL)) return 11;
  return 0;
}
'''
        self.compile_run({"fetch.c": stubs + source + checks})


if __name__ == "__main__":
    unittest.main()
