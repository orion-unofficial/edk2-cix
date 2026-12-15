/** @file
  Read-only filesystem qualification on a synthetic QEMU disk.
  SPDX-License-Identifier: BSD-2-Clause-Patent
**/
#include <Uefi.h>
#include <Guid/FileSystemInfo.h>
#include <Protocol/BlockIo.h>
#include <Protocol/DevicePath.h>
#include <Protocol/LoadedImage.h>
#include <Protocol/SimpleFileSystem.h>

#ifdef CHILD
EFI_STATUS EFIAPI
EfiMain (EFI_HANDLE Image, EFI_SYSTEM_TABLE *Table)
{
  return Table->ConOut->OutputString (Table->ConOut, L"EXT4 child started\r\n");
}
#else
static EFI_SYSTEM_TABLE  *St;
static EFI_GUID  BlockIo = EFI_BLOCK_IO_PROTOCOL_GUID;
static EFI_GUID  SimpleFs = EFI_SIMPLE_FILE_SYSTEM_PROTOCOL_GUID;
static EFI_GUID  FileSystemInfo = EFI_FILE_SYSTEM_INFO_ID;
static EFI_GUID  LoadedImage = EFI_LOADED_IMAGE_PROTOCOL_GUID;
static EFI_GUID  DevicePath = EFI_DEVICE_PATH_PROTOCOL_GUID;

#define WIDE_INNER(x) L##x
#define WIDE(x) WIDE_INNER(x)
#define PRINT(s) St->ConOut->OutputString (St->ConOut, (s))
#define CHECK(expr) do { if (!(expr)) { \
  PRINT (L"EXT4 failure: " WIDE(#expr) L"\r\n"); \
  St->RuntimeServices->ResetSystem (EfiResetShutdown, EFI_ABORTED, 0, NULL); \
  for (;;) {} \
} } while (0)
#define OK(expr) CHECK ((expr) == EFI_SUCCESS)

static EFI_DEVICE_PATH_PROTOCOL *
Node (EFI_HANDLE Device)
{
  EFI_DEVICE_PATH_PROTOCOL *Path;
  OK (St->BootServices->HandleProtocol (Device, &DevicePath, (VOID **)&Path));
  return Path;
}

static UINTN
Length (EFI_DEVICE_PATH_PROTOCOL *Path)
{
  UINTN Size = Path->Length[0] | (Path->Length[1] << 8);
  CHECK (Size >= sizeof (*Path));
  return Size;
}

// Load by device path, so the child's image bytes must come through SimpleFS.
static VOID
Start (EFI_HANDLE Image, EFI_HANDLE Device, CONST CHAR16 *Name, UINTN NameSize)
{
  UINT8 Path[512];
  EFI_DEVICE_PATH_PROTOCOL *Head = Node (Device);
  UINTN Offset = 0;
  EFI_HANDLE Child;

  while (Head->Type != END_DEVICE_PATH_TYPE) {
    UINTN Size = Length (Head);
    CHECK (Offset + Size <= sizeof (Path));
    for (UINTN N = 0; N < Size; ++N) {
      Path[Offset++] = ((UINT8 *)Head)[N];
    }
    Head = (VOID *)((UINT8 *)Head + Size);
  }
  CHECK (Offset + NameSize + 8 <= sizeof (Path) && NameSize + 4 <= 255);
  Path[Offset++] = MEDIA_DEVICE_PATH;
  Path[Offset++] = MEDIA_FILEPATH_DP;
  Path[Offset++] = (UINT8)(NameSize + 4);
  Path[Offset++] = 0;
  for (UINTN N = 0; N < NameSize; ++N) {
    Path[Offset++] = ((CONST UINT8 *)Name)[N];
  }
  Path[Offset++] = END_DEVICE_PATH_TYPE;
  Path[Offset++] = END_ENTIRE_DEVICE_PATH_SUBTYPE;
  Path[Offset++] = 4;
  Path[Offset++] = 0;
  OK (St->BootServices->LoadImage (FALSE, Image, (VOID *)Path, NULL, 0, &Child));
  OK (St->BootServices->StartImage (Child, NULL, NULL));
}

static VOID
CheckVolume (EFI_SIMPLE_FILE_SYSTEM_PROTOCOL *Fs)
{
  EFI_FILE_PROTOCOL *Root, *File, *Other;
  UINT64 Info[64];
  UINTN Size = sizeof (Info);
  CONST CHAR8 Expected[] = "orion-ext4";
  CHAR8 Data[32];
  UINT64 Rw = EFI_FILE_MODE_READ | EFI_FILE_MODE_WRITE;

  OK (Fs->OpenVolume (Fs, &Root));
  OK (Root->GetInfo (Root, &FileSystemInfo, &Size, Info));
  CHECK (((EFI_FILE_SYSTEM_INFO *)Info)->ReadOnly);
  CHECK (Root->SetInfo (Root, &FileSystemInfo, Size, Info) == EFI_WRITE_PROTECTED);
  CHECK (Root->Open (Root, &Other, L"MARKER", Rw, 0) == EFI_WRITE_PROTECTED);
  CHECK (Root->Open (Root, &Other, L"NEW", Rw | EFI_FILE_MODE_CREATE, 0) == EFI_WRITE_PROTECTED);
  OK (Root->Open (Root, &File, L"MARKER", EFI_FILE_MODE_READ, 0));
  Size = sizeof (Data);
  OK (File->Read (File, &Size, Data));
  CHECK (Size == sizeof (Expected) - 1);
  for (UINTN N = 0; N < Size; ++N) {
    CHECK (Data[N] == Expected[N]);
  }
  CHECK (File->Write (File, &Size, Data) == EFI_ACCESS_DENIED);
  CHECK (File->Flush != NULL && File->Flush (File) == EFI_ACCESS_DENIED);
  CHECK (File->Delete (File) == EFI_WARN_DELETE_FAILURE);
  OK (Root->Close (Root));
}

EFI_STATUS EFIAPI
EfiMain (EFI_HANDLE Image, EFI_SYSTEM_TABLE *Table)
{
  EFI_BOOT_SERVICES *Bs = Table->BootServices;
  EFI_LOADED_IMAGE_PROTOCOL *Loaded;
  EFI_SIMPLE_FILE_SYSTEM_PROTOCOL *Fs;
  EFI_HANDLE *Handles;
  static EFI_HANDLE Parts[7];
  UINTN Count;

  St = Table;
  OK (Bs->HandleProtocol (Image, &LoadedImage, (VOID **)&Loaded));
  OK (Bs->LocateHandleBuffer (ByProtocol, &BlockIo, NULL, &Count, &Handles));
  for (UINTN I = 0; I < Count; ++I) {
    EFI_DEVICE_PATH_PROTOCOL *Path = Node (Handles[I]);
    while (Path->Type != END_DEVICE_PATH_TYPE) {
      if (Path->Type == MEDIA_DEVICE_PATH && Path->SubType == MEDIA_HARDDRIVE_DP) {
        HARDDRIVE_DEVICE_PATH *Hd = (VOID *)Path;
        CHECK (Length (Path) >= sizeof (*Hd));
        CHECK (Hd->MBRType == MBR_TYPE_EFI_PARTITION_TABLE_HEADER && Hd->SignatureType == SIGNATURE_TYPE_GUID);
        CHECK (Hd->PartitionNumber > 0 && Hd->PartitionNumber < 7);
        CHECK (Parts[Hd->PartitionNumber] == NULL);
        Parts[Hd->PartitionNumber] = Handles[I];
      }
      Path = (VOID *)((UINT8 *)Path + Length (Path));
    }
  }
  CHECK (Parts[1] == Loaded->DeviceHandle);
  for (UINTN I = 2; I < 7; ++I) {
    EFI_BLOCK_IO_PROTOCOL *Io;
    CHECK (Parts[I] != NULL);
    OK (Bs->HandleProtocol (Parts[I], &BlockIo, (VOID **)&Io));
    CHECK (!Io->Media->ReadOnly);
    CHECK (Bs->HandleProtocol (Parts[I], &SimpleFs, (VOID **)&Fs) == EFI_UNSUPPORTED);
  }
  Start (Image, Parts[1], L"\\Ext4Dxe.efi", sizeof (L"\\Ext4Dxe.efi"));
  PRINT (L"EXT4 driver started\r\n");
  for (UINTN I = 2; I < 7; ++I) {
    static CONST CHAR16 *Cases[] = {
      L"metadata_csum_seed", L"uninit_bg", L"unclean", L"needs_recovery", L"encrypt"
    };
    EFI_STATUS Status;
    PRINT ((CHAR16 *)Cases[I - 2]);
    PRINT (L" ");
    Bs->ConnectController (Parts[I], NULL, NULL, FALSE);
    Status = Bs->HandleProtocol (Parts[I], &SimpleFs, (VOID **)&Fs);
    if (I <= 3) {
      EFI_HANDLE Matched;
      EFI_DEVICE_PATH_PROTOCOL *Path = Node (Parts[I]);
      OK (Status);
      // Same SimpleFS device-path lookup used for EFI Shell mappings.
      OK (Bs->LocateDevicePath (&SimpleFs, &Path, &Matched));
      CHECK (Matched == Parts[I] && Path->Type == END_DEVICE_PATH_TYPE);
      CheckVolume (Fs);
      PRINT (L"EXT4 read-only OK\r\n");
    } else {
      CHECK (Status == EFI_UNSUPPORTED);
      PRINT (L"EXT4 unsupported volume declined\r\n");
    }
  }
  Start (Image, Parts[2], L"\\EFI\\BOOT\\CHILD.EFI", sizeof (L"\\EFI\\BOOT\\CHILD.EFI"));
  OK (Bs->HandleProtocol (Parts[1], &SimpleFs, (VOID **)&Fs));
  PRINT (L"EXT4 probe PASS\r\n");
  St->RuntimeServices->ResetSystem (EfiResetShutdown, EFI_SUCCESS, 0, NULL);
  return EFI_SUCCESS;
}
#endif
