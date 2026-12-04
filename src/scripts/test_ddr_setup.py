#!/usr/bin/env python3
"""Compile the actual Orion DDR codec and Setup transaction against host mocks."""

import os
from pathlib import Path
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[2]
CIX = Path("edk2-platforms/Platform/CIX/Sky1")
RADXA = Path("edk2-platforms/Platform/Radxa/Platforms/CIX/Sky1")
OVERLAY = ROOT / "custom/overlay"
DRIVER = OVERLAY / CIX / "Drivers/FirmwareUpdateDxe"
SETUP = OVERLAY / RADXA / "Drivers/PlatformConfigDxe/PlatformConfigDxe.c"

PRELUDE = r"""
#include <assert.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#define STATIC static
#define CONST const
#define VOID void
#define IN
#define OUT
#define OPTIONAL
#define EFIAPI
#define UINT8 uint8_t
#define UINT16 uint16_t
#define UINT32 uint32_t
#define UINT64 uint64_t
#define UINTN size_t
#define BOOLEAN int
#define EFI_STATUS int
#define EFI_GUID uint32_t
#define TRUE 1
#define FALSE 0
#define MAX_UINT16 UINT16_MAX
#define OFFSET_OF offsetof
#define ARRAY_SIZE(A) (sizeof(A)/sizeof((A)[0]))
#define SIZE_4KB 4096
#define EFI_SUCCESS 0
#define EFI_INVALID_PARAMETER 2
#define EFI_UNSUPPORTED 3
#define EFI_DEVICE_ERROR 7
#define EFI_OUT_OF_RESOURCES 9
#define EFI_MEDIA_CHANGED 13
#define EFI_ALREADY_STARTED 20
#define EFI_ABORTED 21
#define EFI_COMPROMISED_DATA 33
#define EFI_ERROR(S) ((S) != 0)
#define DEBUG(x) do {} while (0)
#define CopyMem memcpy
#define CompareMem memcmp
#define AllocatePool malloc
#define FreePool free
static UINT32 ReadUnaligned32(const UINT32 *p) {
  UINT32 v;
  memcpy(&v, p, sizeof(v));
  return v;
}
#define FIRMWARE_TYPE_MEM_CONF 3
#define FIRMWARE_RET_SUCCESS 0
#define FIRMWARE_RET_ERR_PROG 20
#define FIRMWARE_RET_ERR_VERIFY 21
"""


SPI_MOCKS = r"""
static UINT8 Flash[SIZE_4KB];
static UINT32 Address;
static UINT32 DeclaredSize;
static UINT16 DirectoryResult;
static unsigned Reads, Writes, ReadFailure, WriteScenario;

static UINT16 CixLocateDdrConfigSector(UINT32 *offset, UINT32 *length) {
  *offset = Address;
  *length = DeclaredSize;
  return DirectoryResult;
}
static EFI_STATUS CixFlashReadWrapper(UINT32 offset, UINTN size, VOID *out) {
  assert(offset == Address && size == SIZE_4KB);
  if (++Reads == ReadFailure)
    return EFI_DEVICE_ERROR;
  memcpy(out, Flash, size);
  return EFI_SUCCESS;
}
static UINT8 CixFlashWriteWrapper(UINT8 kind, UINT8 *data, UINT32 size,
                                 UINT32 flags, UINT32 offset) {
  assert(kind == 3 && size == SIZE_4KB && flags == 0 && offset == Address);
  Writes++;
  if (WriteScenario == 1)
    return FIRMWARE_RET_ERR_PROG;
  memcpy(Flash, data, size);
  if (WriteScenario == 2) {
    Flash[4000] ^= 1;
    return FIRMWARE_RET_ERR_PROG;
  }
  if (WriteScenario == 3)
    return FIRMWARE_RET_ERR_VERIFY;
  return FIRMWARE_RET_SUCCESS;
}
"""


CODEC_TEST = r"""
static void word(UINT8 *p, UINT16 w) {
  p[0] = w & 255;
  p[1] = w >> 8;
}
static void checksum(UINT8 *p, UINTN size, UINTN at) {
  p[at] = 0;
  for (UINTN i = 0; i < size; i++)
    if (i != at)
      p[at] -= p[i];
  p[at]--;
}
static UINT8 *fixture(UINT16 major, UINT16 minor, UINT32 address, UINT16 offset) {
  UINT8 *h = Flash + 32, *bset = Flash + offset, *feat = bset + 48;
  UINT8 *unknown = feat + 48;
  memset(Flash, 0, sizeof(Flash));
  memcpy(h, "CDCB", 4);
  word(h + 8, major);
  word(h + 10, minor);
  word(h + 12, 64);
  h[14] = 3;
  h[16] = 64;
  word(h + 18, offset + 96);
  checksum(h, 64, 17);
  word(h + 64, 0x1007);
  word(h + 66, offset - 32);
  word(h + 68, 0x1002);
  word(h + 70, offset + 16);
  word(h + 72, 0x5173);
  word(h + 74, offset + 64);
  memcpy(bset, "BSET", 4);
  word(bset + 8, 45);
  word(bset + 12, 0xffff);
  memset(bset + 16, 0xff, 29);
  bset[0x27] = 6;
  bset[0x28] = 7;
  bset[0x2c] = 9;
  checksum(bset, 45, 10);
  memcpy(feat, "FEAT", 4);
  word(feat + 8, 44);
  checksum(feat, 44, 10);
  UINT32 hash = 5381;
  for (UINTN i = 0; i < 48; i++)
    hash = hash * 33u + feat[i];
  memcpy(Flash + 12, &hash, 4);
  memcpy(unknown, "TEST", 4);
  word(unknown + 8, 20);
  unknown[17] = 0x3f;
  checksum(unknown, 20, 10);
  Flash[4000] = 0xa5;
  Address = address;
  DeclaredSize = offset + 128;
  Reads = Writes = ReadFailure = WriteScenario = 0;
  DirectoryResult = 0x0300;
  mWriteIndeterminate = FALSE;
  return bset;
}
static void check_layout(UINT16 major, UINT16 minor, UINT32 address, UINT16 offset) {
  static const UINT8 qos[] = {
    0x80, 0x0c, 1, 0, 1, 0, 1, 1, 45, 79, 2, 3, 1, 0, 0xc,
    1, 0, 0xff, 0xff, 1, 0xff, 0xff, 0, 6, 7, 1, 0, 1, 9
  };
  UINT8 previous[SIZE_4KB];
  UINT8 *bset = fixture(major, minor, address, offset);
  PLATFORM_SETUP_DATA cfg = {0};
  ORION_DDR_SNAPSHOT snapshot;
  ORION_DDR_WRITE_STATE state;
  cfg.CpuCoreNum = 12;
  assert(LoadDdrSetup(&cfg, sizeof(cfg), &snapshot) == EFI_SUCCESS);
  assert(cfg.CpuCoreNum == 12 && cfg.MemFreq == 0xffff && cfg.MemIEcc == 0xff);
  assert(StoreDdrSetup(&cfg, sizeof(cfg), &snapshot, &state) == EFI_SUCCESS);
  assert(state == OrionDdrUnchanged && Writes == 0);
  cfg.MemFreq = 3200;
  cfg.WckAlwaysOn = cfg.RfmEn = cfg.PbrEn = cfg.MemEyeScan = 1;
  cfg.DataMask = cfg.AutoPrechargeEn = cfg.MemBreakPoint = 0;
  cfg.MbistEn = 2;
  cfg.MbistMode = 3;
  cfg.MemHarvesting = 0xc;
  cfg.MemWrLEcc = cfg.MemWrDbi = cfg.MemIEcc = 1;
  cfg.MemRdLEcc = cfg.MemRdDbi = 0;
  cfg.PortPriority = 1;
  cfg.BdwP0Override = cfg.BdwP1Override = 1;
  cfg.BdwP0 = 45;
  cfg.BdwP1 = 79;
  cfg.MemBdwOvflowP0 = 1;
  cfg.MemBdwOvflowP1 = 0;
  memcpy(previous, Flash, sizeof(previous));
  assert(StoreDdrSetup(&cfg, sizeof(cfg), &snapshot, &state) == EFI_SUCCESS);
  assert(state == OrionDdrVerifiedNew && Writes == 1);
  assert(!memcmp(bset + 16, qos, sizeof(qos)));
  assert(SumBytes(bset, 45) == 255);
  for (UINTN i = 0; i < SIZE_4KB; i++)
    if (i != offset + 10 && (i < offset + 16 || i >= offset + 45))
      assert(previous[i] == Flash[i]);

  assert(StoreDdrSetup(&cfg, sizeof(cfg), &snapshot, &state) == EFI_MEDIA_CHANGED);
  assert(LoadDdrSetup(&cfg, sizeof(cfg), &snapshot) == EFI_SUCCESS);
  cfg.BdwP0Override = cfg.BdwP1Override = 0;
  assert(StoreDdrSetup(&cfg, sizeof(cfg), &snapshot, &state) == EFI_SUCCESS);
  assert(bset[0x18] == 0xff && bset[0x19] == 0xff && Writes == 2);
  assert(LoadDdrSetup(&cfg, sizeof(cfg), &snapshot) == EFI_SUCCESS);
  cfg.PortPriority = 0;
  cfg.MemRPriorityP0Override = cfg.MemWPriorityP0Override = 1;
  cfg.MemRPriorityP1Override = cfg.MemWPriorityP1Override = 1;
  cfg.MemRPriorityP0 = 2;
  cfg.MemWPriorityP0 = 3;
  cfg.MemRPriorityP1 = 4;
  cfg.MemWPriorityP1 = 5;
  assert(StoreDdrSetup(&cfg, sizeof(cfg), &snapshot, &state) == EFI_SUCCESS);
  assert(bset[0x21] == 2 && bset[0x22] == 3 && bset[0x24] == 4 && bset[0x25] == 5);
  assert(bset[0x23] == 1 && bset[0x26] == 0);
  assert(LoadDdrSetup(&cfg, sizeof(cfg), &snapshot) == EFI_SUCCESS);
  cfg.MemRPriorityP0Override = cfg.MemWPriorityP0Override = 0;
  cfg.MemRPriorityP1Override = cfg.MemWPriorityP1Override = 0;
  assert(StoreDdrSetup(&cfg, sizeof(cfg), &snapshot, &state) == EFI_SUCCESS);
  assert(bset[0x21] == 255 && bset[0x22] == 255 && bset[0x24] == 255 && bset[0x25] == 255);
  assert(LoadDdrSetup(&cfg, sizeof(cfg), &snapshot) == EFI_SUCCESS);
  cfg.PortPriority = cfg.MemIEcc = cfg.MemWrLEcc = cfg.MemRdLEcc = 0xff;
  assert(StoreDdrSetup(&cfg, sizeof(cfg), &snapshot, &state) == EFI_SUCCESS);
  assert(bset[0x17] == 255 && bset[0x2b] == 255 && bset[0x1f] == 255 && bset[0x20] == 255);
}
static void check_errors(void) {
  PLATFORM_SETUP_DATA cfg = {0};
  ORION_DDR_SNAPSHOT snapshot;
  ORION_DDR_WRITE_STATE state;
  fixture(2, 0, 0x400000, 0xc0);
  assert(LoadDdrSetup(&cfg, sizeof(cfg)-1, &snapshot) == EFI_INVALID_PARAMETER);
  ReadFailure = 1;
  assert(LoadDdrSetup(&cfg, sizeof(cfg), &snapshot) == EFI_DEVICE_ERROR);
  DirectoryResult = 0x030b;
  assert(LoadDdrSetup(&cfg, sizeof(cfg), &snapshot) == EFI_DEVICE_ERROR);
  DirectoryResult = 0x0300;
  assert(LoadDdrSetup(&cfg, sizeof(cfg), &snapshot) == EFI_SUCCESS);
  cfg.MemIEcc = 2;
  assert(StoreDdrSetup(&cfg, sizeof(cfg), &snapshot, &state) == EFI_INVALID_PARAMETER);
  assert(Writes == 0);
  cfg.MemIEcc = 1;
  WriteScenario = 1;
  assert(StoreDdrSetup(&cfg, sizeof(cfg), &snapshot, &state) == EFI_DEVICE_ERROR);
  assert(state == OrionDdrUnchanged && Writes == 1);
  WriteScenario = 3;
  assert(StoreDdrSetup(&cfg, sizeof(cfg), &snapshot, &state) == EFI_DEVICE_ERROR);
  assert(state == OrionDdrVerifiedNew && Writes == 2);
  assert(LoadDdrSetup(&cfg, sizeof(cfg), &snapshot) == EFI_SUCCESS && cfg.MemIEcc == 1);
  assert(StoreDdrSetup(&cfg, sizeof(cfg), &snapshot, &state) == EFI_SUCCESS && Writes == 2);
  cfg.MemIEcc = 0;
  WriteScenario = 2;
  assert(StoreDdrSetup(&cfg, sizeof(cfg), &snapshot, &state) == EFI_DEVICE_ERROR);
  assert(state == OrionDdrIndeterminate);
  assert(StoreDdrSetup(&cfg, sizeof(cfg), &snapshot, &state) == EFI_ABORTED && Writes == 3);
  fixture(2, 0, 0x400000, 0xc0);
  assert(LoadDdrSetup(&cfg, sizeof(cfg), &snapshot) == EFI_SUCCESS);
  cfg.MemIEcc = 1;
  ReadFailure = Reads + 2;
  assert(StoreDdrSetup(&cfg, sizeof(cfg), &snapshot, &state) == EFI_DEVICE_ERROR);
  assert(state == OrionDdrIndeterminate && Writes == 1);
}
static void check_structure(void) {
  UINT16 off;
  UINT8 *bset = fixture(2, 1, 0x400000, 0xc0);
  assert(FindBset(Flash, DeclaredSize, &off) == EFI_UNSUPPORTED);
  bset = fixture(2, 0, 0x400000, 0xc0);
  assert(FindBset(Flash, DeclaredSize, &off) == EFI_SUCCESS && off == 0xc0);
  assert(FindBset(Flash, DeclaredSize - 1, &off) == EFI_COMPROMISED_DATA);
  Flash[0x31] ^= 1;
  assert(FindBset(Flash, DeclaredSize, &off) == EFI_COMPROMISED_DATA);
  Flash[0x31] ^= 1;
  Flash[0x0c] ^= 1;
  assert(FindBset(Flash, DeclaredSize, &off) == EFI_COMPROMISED_DATA);
  Flash[0x0c] ^= 1;
  bset[0x2b] ^= 1;
  assert(FindBset(Flash, DeclaredSize, &off) == EFI_COMPROMISED_DATA);
  bset[0x2b] ^= 1;
  word(Flash + 0x62, 0x40);
  assert(FindBset(Flash, DeclaredSize, &off) == EFI_COMPROMISED_DATA);
  word(Flash + 0x62, 0xa0);
  word(Flash + 0x60, 0);
  assert(FindBset(Flash, DeclaredSize, &off) == EFI_COMPROMISED_DATA);
  word(Flash + 0x60, 0x1007);
  word(Flash + 0x66, 0xa0);
  assert(FindBset(Flash, DeclaredSize, &off) == EFI_COMPROMISED_DATA);
}
int main(void) {
  assert((sizeof(PLATFORM_SETUP_DATA) == 0xea && offsetof(PLATFORM_SETUP_DATA, MemFreq) == 0x81) ||
         (sizeof(PLATFORM_SETUP_DATA) == 0xee && offsetof(PLATFORM_SETUP_DATA, MemFreq) == 0x82));
  check_layout(1, 6, 0x3f8000, 0xa0);
  check_layout(2, 0, 0x400000, 0xc0);
  check_errors();
  check_structure();
  return 0;
}
"""


ROUTE_MOCKS = r"""
typedef uint16_t *EFI_STRING;
typedef struct ROUTING ROUTING;
typedef ROUTING EFI_HII_CONFIG_ROUTING_PROTOCOL;
struct ROUTING {
  EFI_STATUS (*ConfigToBlock)(ROUTING *, EFI_STRING, UINT8 *, UINTN *, EFI_STRING *);
};
#define EFI_VARIABLE_NON_VOLATILE 1
#define EFI_VARIABLE_BOOTSERVICE_ACCESS 2
static const UINT32 gEfiHiiConfigRoutingProtocolGuid = 1;
EFI_GUID gOrionDdrSetupProtocolGuid = 2;
static const UINT32 gPlatformSetupVariableGuid = 3;
static const UINT32 gSetupSaveVariableCallBackGuid = 4;
static PLATFORM_SETUP_DATA Variable;
static unsigned SetCalls, NotificationCalls;
static int SetFailure, EditEcc = -1, EditStateAfterG3 = -1, ConcurrentVariableChange, ParseFailure;
static UINTN StrLen(EFI_STRING text) {
  UINTN n = 0;
  while (text[n]) n++;
  return n;
}
static EFI_STATUS fake_convert(ROUTING *self, EFI_STRING config, UINT8 *data, UINTN *size,
                              EFI_STRING *progress) {
  assert(self && *size == sizeof(Variable));
  if (EditEcc >= 0) ((PLATFORM_SETUP_DATA *)data)->MemIEcc = EditEcc;
  if (EditStateAfterG3 >= 0) ((PLATFORM_SETUP_DATA *)data)->StateAfterG3 = EditStateAfterG3;
  if (ConcurrentVariableChange) Variable.CpuCoreNum++;
  *progress = config + StrLen(config);
  return ParseFailure ? EFI_INVALID_PARAMETER : EFI_SUCCESS;
}
static ROUTING RoutingMock = {fake_convert};
static EFI_STATUS fake_locate(const UINT32 *id, VOID *registration, VOID **interface) {
  assert(registration == NULL);
  if (*id == 1) *interface = &RoutingMock;
  else if (*id == 2) *interface = &gOrionDdrSetup;
  else assert(0);
  return EFI_SUCCESS;
}
static EFI_STATUS fake_get(const uint16_t *name, const UINT32 *guid, UINT32 *attr, UINTN *size,
                           VOID *data) {
  assert(name && *guid == 3 && *size == sizeof(Variable));
  *attr = 3;
  memcpy(data, &Variable, *size);
  return EFI_SUCCESS;
}
static EFI_STATUS fake_set(const uint16_t *name, const UINT32 *guid, UINT32 attr, UINTN size,
                           CONST VOID *data) {
  assert(name && *guid == 3 && attr == 3 && size == sizeof(Variable));
  SetCalls++;
  if (SetFailure) return EFI_DEVICE_ERROR;
  memcpy(&Variable, data, size);
  return EFI_SUCCESS;
}
static struct { EFI_STATUS (*LocateProtocol)(const UINT32 *, VOID *, VOID **); }
  BootServices = {fake_locate}, *gBS = &BootServices;
static struct {
  EFI_STATUS (*GetVariable)(const uint16_t *, const UINT32 *, UINT32 *, UINTN *, VOID *);
  EFI_STATUS (*SetVariable)(const uint16_t *, const UINT32 *, UINT32, UINTN, CONST VOID *);
} RuntimeServices = {fake_get, fake_set}, *gRT = &RuntimeServices;
static void EfiEventGroupSignal(const UINT32 *guid) {
  assert(*guid == 4);
  NotificationCalls++;
}
"""


ROUTE_TEST = r"""
int main(void) {
  uint16_t config[] = {'G', 0}, *progress = config;
  UINT8 *bset = fixture(2, 0, 0x400000, 0xc0);
  Variable.MemIEcc = 0;
  Variable.CpuCoreNum = 12;
  // A numeric power-policy edit reconciles stale DDR data without writing BSET.
  EditStateAfterG3 = 1;
  assert(RouteOrionSetup(config, &progress) == EFI_SUCCESS);
  assert(progress == config + 1 && Variable.MemIEcc == 255 && Variable.CpuCoreNum == 12);
  assert(Writes == 0 && SetCalls == 1 && NotificationCalls == 1);
  assert(Variable.StateAfterG3 == 1);
  EditStateAfterG3 = 0;
  EditEcc = 1;
  ParseFailure = 1;
  progress = config;
  assert(RouteOrionSetup(config, &progress) == EFI_INVALID_PARAMETER);
  assert(progress == config && Writes == 0 && SetCalls == 1 && NotificationCalls == 1);
  assert(Variable.StateAfterG3 == 1);
  EditStateAfterG3 = -1;
  ParseFailure = 0;
  WriteScenario = 1;
  assert(RouteOrionSetup(config, &progress) == EFI_DEVICE_ERROR);
  assert(progress == config && SetCalls == 1 && Variable.MemIEcc == 255 && NotificationCalls == 1);
  WriteScenario = 0;
  SetFailure = 1;
  assert(RouteOrionSetup(config, &progress) == EFI_DEVICE_ERROR);
  assert(progress == config && bset[0x2b] == 1 && Variable.MemIEcc == 255 && NotificationCalls == 1);
  SetFailure = 0;
  EditEcc = -1;
  assert(RouteOrionSetup(config, &progress) == EFI_SUCCESS);
  assert(progress == config + 1 && bset[0x2b] == 1 && Variable.MemIEcc == 1);
  assert(Writes == 2 && SetCalls == 3 && NotificationCalls == 2);
  EditEcc = 0;
  ConcurrentVariableChange = 1;
  progress = config;
  assert(RouteOrionSetup(config, &progress) == EFI_MEDIA_CHANGED);
  assert(progress == config && Variable.CpuCoreNum == 13 && Variable.MemIEcc == 1);
  assert(bset[0x2b] == 0 && SetCalls == 3 && NotificationCalls == 2);
  ConcurrentVariableChange = 0;
  EditEcc = 1;
  WriteScenario = 2;
  assert(RouteOrionSetup(config, &progress) == EFI_DEVICE_ERROR);
  assert(RouteOrionSetup(config, &progress) == EFI_ABORTED);
  assert(progress == config && Writes == 4 && SetCalls == 3 && NotificationCalls == 2);
  return 0;
}
"""

class DdrSetupTests(unittest.TestCase):
    def compile_and_run(self, code):
        with tempfile.TemporaryDirectory() as temp:
            c = Path(temp) / "harness.c"
            exe = Path(temp) / "harness"
            c.write_text(code)
            subprocess.run([os.environ.get("CC", "cc"), "-std=c11", "-Werror", "-fshort-wchar",
                            "-o", exe, c], check=True)
            subprocess.run([exe], check=True)

    def codec_source(self):
        setup = (ROOT / "src" / CIX / "Include/PlatformSetupVar.h").read_text()
        protocol = (OVERLAY / CIX / "Include/Protocol/OrionDdrSetup.h").read_text().replace("#include <Uefi.h>", "")
        codec = (DRIVER / "DdrSetup.c").read_text().split("#define CDCB_OFFSET", 1)[1]
        return PRELUDE + setup + protocol + SPI_MOCKS + "\n#define CDCB_OFFSET" + codec

    def test_bset_codec_and_sector_outcomes(self):
        self.compile_and_run(self.codec_source() + CODEC_TEST)

    def test_hii_commit_ordering_and_retry(self):
        hii = SETUP.read_text()
        load = hii[hii.index("#define ORION_SETUP_ATTRIBUTES"):hii.index("STATIC\nEFI_STATUS\nExtractOrionSetup")]
        route = hii[hii.index("STATIC\nEFI_STATUS\nCommitOrionSetup"):hii.index("/**\n  This function allows")]
        self.compile_and_run(self.codec_source() + CODEC_TEST.split("int main(void)", 1)[0] +
                             ROUTE_MOCKS + load + route + ROUTE_TEST)


if __name__ == "__main__":
    unittest.main()
