"""Exercise source StandaloneMM variable recovery against a faulting NOR transport."""
from pathlib import Path
import subprocess
import tempfile
import unittest

from reconstruction_common import resolve_ref

ROOT = Path(__file__).resolve().parents[2]
SERVICES = "CixStandaloneMmPkg/SourceServices"
BASE = "MdePkg/Library/BaseLib"


class NorRecoveryTests(unittest.TestCase):
    def test_interrupted_recovery(self):
        ref = resolve_ref(ROOT, "source/unofficial/stmm/edk2-stable202611")
        paths = (SERVICES, "MdePkg/Include", "MdeModulePkg/Include",
                 BASE + "/BaseLibInternals.h", BASE + "/CheckSum.c")
        with tempfile.TemporaryDirectory(prefix="orion-nor-") as directory:
            root = Path(directory)
            with subprocess.Popen(["git", "-C", str(ROOT), "archive", ref, *paths],
                                  stdout=subprocess.PIPE) as archive:
                subprocess.run(["tar", "-xf", "-", "-C", root], stdin=archive.stdout, check=True)
                self.assertEqual(archive.wait(), 0)
            self.exercise(root)

    def exercise(self, root):
        driver = root / SERVICES / "Drivers/NorFlashStandaloneMm"
        fixture = root / "fixture.c"
        fixture.write_text(HARNESS)
        cc = ["cc", "-std=gnu11", "-O2", "-fshort-wchar", "-fno-builtin",
              "-Wall", "-Werror", "-DMDEPKG_NDEBUG",
              "-I" + str(root / "MdePkg/Include"), "-I" + str(root / "MdePkg/Include/AArch64"),
              "-I" + str(root / "MdeModulePkg/Include"), "-I" + str(root / SERVICES / "Include"),
              "-I" + str(driver)]
        subprocess.run(cc + [str(fixture), str(driver / "NorFlashFvb.c"), str(driver / "SpiNor.c"),
                             str(root / BASE / "CheckSum.c"), "-o", str(root / "test")], check=True)
        subprocess.run([root / "test"], check=True, timeout=20)


HARNESS = r"""
#include <assert.h>
#include <stdlib.h>
#include <string.h>
#undef NULL
#include "NorFlashStandaloneMm.h"

EFI_GUID gEfiSystemNvDataFvGuid = EFI_SYSTEM_NV_DATA_FV_GUID;
EFI_GUID gEfiVariableGuid = EFI_VARIABLE_GUID;
EFI_GUID gEfiAuthenticatedVariableGuid = EFI_AUTHENTICATED_VARIABLE_GUID;
EFI_GUID gEdkiiWorkingBlockSignatureGuid = EDKII_WORKING_BLOCK_SIGNATURE_GUID;
VOID *EFIAPI AllocateZeroPool(UINTN n) { return calloc(1, n); }
VOID EFIAPI FreePool(VOID *p) { free(p); }
VOID *EFIAPI ZeroMem(VOID *p, UINTN n) { return memset(p, 0, n); }
VOID *EFIAPI SetMem(VOID *p, UINTN n, UINT8 v) { return memset(p, v, n); }
VOID *EFIAPI CopyMem(VOID *p, CONST VOID *q, UINTN n) { return memmove(p, q, n); }
INTN EFIAPI CompareMem(CONST VOID *p, CONST VOID *q, UINTN n) { return memcmp(p, q, n); }
GUID *EFIAPI CopyGuid(GUID *p, CONST GUID *q) { return memcpy(p, q, sizeof(*p)); }
BOOLEAN EFIAPI CompareGuid(CONST GUID *p, CONST GUID *q) { return !memcmp(p, q, sizeof(*p)); }

// Synthetic geometry shared with qualify_stmm_lifecycle.py.
#define UNIT 0x28000
#define SIGNATURE_OFFSET OFFSET_OF(EFI_FIRMWARE_VOLUME_HEADER, Signature)
static NVRAM_INFORMATION_HOB_DATA layout = {0x388000, 0x3b0000, 0x3d8000, UNIT, UNIT, UNIT};
static _Alignas(8) UINT8 flash[3*UNIT], initial[3*UNIT], ram[3*UNIT], shadow[NOR_BLOCK_SIZE];
static UINTN mutations, drop, fail, last, size;
static BOOLEAN enabled, read_error;

EFI_STATUS EFIAPI OpteeSpNorTransaction(CONST CIX_SPI_NOR_TRANSACTION *t) {
    UINT8 *buf = (UINT8 *)(UINTN)t->DataBuffer;
    UINTN n = t->DataBytes;
    if (t->Opcode == 6 || t->Opcode == 4) {
        enabled = t->Opcode == 6;
        return EFI_SUCCESS;
    }
    if (t->Opcode == 5) {
        assert(n == 1);
        *buf = enabled ? 2 : 0;
        return EFI_SUCCESS;
    }
    assert(t->AddrBytes == 3 && t->Address >= layout.VariableBase);
    UINTN i = t->Address - layout.VariableBase;
    assert(i < UNIT && n <= UNIT - i);  // Recovery must leave the journal and spare untouched.
    if (t->Opcode == 3) {
        assert(t->DataDir == SPI_NOR_DATA_IN && n && n <= NOR_READ_CHUNK);
        if (read_error && mutations == 1) {
            read_error = FALSE;
            return EFI_DEVICE_ERROR;
        }
        memcpy(buf, flash + i, n);
        return EFI_SUCCESS;
    }
    assert(enabled);
    enabled = FALSE;
    mutations++;
    last = i;
    size = n;
    if (t->Opcode == 0x20) {
        assert(i % NOR_BLOCK_SIZE == 0 && !n);
        if (mutations != drop) memset(flash + i, 0xff, NOR_BLOCK_SIZE);
    } else {
        assert(t->Opcode == 2 && t->DataDir == SPI_NOR_DATA_OUT);
        assert(n && n <= NOR_PAGE_SIZE - i % NOR_PAGE_SIZE);
        if (mutations != drop) for (UINTN j = 0; j < n; j++) flash[i+j] &= buf[j];
    }
    return mutations == fail ? EFI_DEVICE_ERROR : EFI_SUCCESS;
}

static EFI_STATUS start(UINTN ignored, UINTN error) {
    NOR_FLASH_INSTANCE nor = {
        .Media.BlockSize = NOR_BLOCK_SIZE, .Size = SIZE_8MB, .ShadowBuffer = shadow,
        .RegionBaseAddress = (UINTN)ram, .Blocks = sizeof(flash) / NOR_BLOCK_SIZE,
        .StartLba = layout.VariableBase / NOR_BLOCK_SIZE
    };
    memcpy(ram, flash, sizeof(flash));
    memset(shadow, 0, sizeof(shadow));
    enabled = FALSE;
    mutations = 0;
    drop = ignored;
    fail = error;
    return NorFlashFvbInitialize(&nor, &layout);
}

static void prepare(void) {
    // Construct one pending authenticated store reclaim with an erased destination.
    memset(flash, 0xff, sizeof(flash));
    assert(start(0, 0) == EFI_SUCCESS);
    UINTN header = ((EFI_FIRMWARE_VOLUME_HEADER *)flash)->HeaderLength;
    memcpy(flash + 2*UNIT, flash, UNIT);
    memset(flash + 2*UNIT + header + sizeof(VARIABLE_STORE_HEADER), 0x5a,
           UNIT - header - sizeof(VARIABLE_STORE_HEADER));
    memset(flash, 0xff, UNIT);
    // Force the header-block erase to have an observable effect.
    flash[0] = 0;
    EFI_FAULT_TOLERANT_WORKING_BLOCK_HEADER *w = (VOID *)(flash + UNIT);
    EFI_FAULT_TOLERANT_WRITE_HEADER *h = (VOID *)(w + 1);
    EFI_FAULT_TOLERANT_WRITE_RECORD *r = (VOID *)(h + 1);
    w->Signature = gEdkiiWorkingBlockSignatureGuid;
    w->WriteQueueSize = UNIT - sizeof(*w);
    w->Crc = CalculateCrc32(w, sizeof(*w));
    w->WorkingBlockValid = FTW_VALID_STATE;
    h->HeaderAllocated = h->WritesAllocated = FTW_VALID_STATE;
    h->CallerId = (EFI_GUID){0x3aade4ec, 0x63cc, 0x4a48, {0xa9,0x28,0x5a,0x37,0x4d,0xd4,0x63,0xeb}};
    h->NumberOfWrites = 1;
    h->PrivateDataSize = 0;
    r->SpareComplete = FTW_VALID_STATE;
    r->RelativeOffset = -(INT64)(2*UNIT);
    r->Lba = 0;
    r->Offset = header;
    r->Length = UNIT - header;
    memcpy(initial, flash, sizeof(flash));
}

static void recovered(void) {
    assert(!memcmp(flash, initial + 2*UNIT, UNIT));
    assert(!memcmp(flash + UNIT, initial + UNIT, 2*UNIT));
    assert(!memcmp(flash, ram, sizeof(flash)));
}

int main(void) {
    prepare();
    assert(start(0, 0) == EFI_SUCCESS);
    recovered();
    assert(last == SIGNATURE_OFFSET && size == sizeof(UINT32));
    UINTN total = mutations;
    assert(total == UNIT / NOR_PAGE_SIZE + 3);
    assert(start(0, 0) == EFI_SUCCESS && !mutations);

    // A readback transport failure must also stop before the next mutation.
    memcpy(flash, initial, sizeof(flash));
    read_error = TRUE;
    assert(start(0, 0) == EFI_DEVICE_ERROR && !read_error && mutations == 1);
    assert(!memcmp(flash, ram, sizeof(flash)));
    assert(start(0, 0) == EFI_SUCCESS);
    recovered();

    // Exercise every recovery mutation twice. An error after a mutation
    // models an ambiguous outcome. A dropped command returns success and
    // leaves WIP clear. Neither condition should advance this transaction.
    for (UINTN cut = 1; cut <= total; cut++) {
        memcpy(flash, initial, sizeof(flash));
        assert(start(0, cut) == EFI_DEVICE_ERROR && mutations == cut);
        assert(!memcmp(flash, ram, sizeof(flash)));
        assert(start(0, 0) == EFI_SUCCESS);
        recovered();

        memcpy(flash, initial, sizeof(flash));
        assert(start(cut, 0) == EFI_DEVICE_ERROR && mutations == cut);
        assert(!memcmp(flash, ram, sizeof(flash)));
        assert(((EFI_FIRMWARE_VOLUME_HEADER *)flash)->Signature != EFI_FVH_SIGNATURE);
        assert(start(0, 0) == EFI_SUCCESS);
        recovered();
    }

    // A malformed journal cannot authorize an erase or a store reformat.
    memcpy(flash, initial, sizeof(flash));
    flash[UNIT + OFFSET_OF(EFI_FAULT_TOLERANT_WORKING_BLOCK_HEADER, Crc)] ^= 1;
    assert(start(0, 0) == EFI_VOLUME_CORRUPTED && !mutations);

    return 0;
}
"""
