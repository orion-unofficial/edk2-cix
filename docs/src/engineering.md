# Engineering reference

These references describe implementation contracts and qualification
procedures for firmware developers. Start with the
[image verification guide](release-qualification.md) for a normal
build and update.

- [BL33 layout](debug-layout.md) and [loader evidence](bl33-capacity-review-20260922.md)
  explain how a debug build fits into the loaded memory and signed flash image.
- [Bootloader1 validation](bootloader1-validation.md) and
  [firmware certificate chains](firmware-chain-validation.md) cover archive
  integrity, vendor signatures and the limits of the offline trust checks.
- [Trusted firmware and StandaloneMM](standalone-mm.md) covers component
  selection and EFI variable services. Its
  [qualification guide](stmm-actions.md) explains the difference between
  host models, linked execution and physical persistence.
- [Secure Boot hardware tests](secure-boot-hardware-validation.md) describes
  baseline capture, authentication rejection, enrollment and persistence.
- [PCIe SMMU qualification](pcie-smmu-qualification.md) and
  [DDR/ECC qualification](ddr-ecc-qualification.md) describe the hardware
  and runtime evidence needed for DMA and memory changes.

## Plan a hardware comparison

Choose one exact image and one comparison at a time. Record the board
revision, memory population, peripherals, current firmware and known-good
kernel. Keep two matching SPI readbacks or a verified equivalent recovery
image, and a recovery route that works without the installed firmware.
Begin the UART capture before applying power.

An ordinary test can check cold boot, Setup, the boot inventory, live
ACPI tables, storage and passive PCIe enumeration. Restart and verify
the expected state before changing another variable. A variable-write
or Secure Boot test needs a read-only baseline, explicit scope and a
recovery plan for the boot entries and keys. DDR, PCIe concurrency, suspend
and flash-interruption experiments have their own prerequisites. Results
from one board, memory population or workload do not qualify another.

## Firmware update protocol

The source-built updater checks the image table, payload bounds and the
8 MiB flash limit before writing. It stops on write or readback failure
and returns EFI errors to its FMP and flash-library callers. On releases
with variable preservation in the FMP path, a failed backup prevents
the write and failed restore or readback is reported.

Source-built OTA checks require matching on-chip entry addresses and
lengths because that operation leaves the table in place. FMP and
packaging tests exercise the source paths. Behavior of the supplied
binary Shell updater and recovery after interrupted writes need
separate evidence. [The supported update procedure](install.md)
uses the complete SPI image.
