# Backup and recovery

Prepare recovery while the board still boots. The firmware contains more
than the UEFI code. Its SPI flash also holds board state, including a
variable store used for settings, boot entries and Secure Boot keys.

## Before updating

- Keep the board model, installed firmware version, a known-good OS boot
  entry and the matching official recovery image. Record any Setup
  settings you rely on and keep OS disk-encryption recovery credentials.
- For test firmware, arrange independent SPI recovery before writing.
  Where possible, read the complete chip twice with the correct board
  procedure, compare the reads, and retain one verified copy and its
  SHA-256 away from the board. A downloaded image does not contain the
  board's existing variables. Follow Radxa's instructions for the board
  and programmer, including power and electrical requirements.
  [Radxa's board resources](https://docs.radxa.com/en/orion/download)
- Keep a serial console and a known-good boot medium available. Use a
  local console and stable power during the update, so you can see errors
  even if the OS or network never comes up.

## Secure Boot and saved settings

UEFI Secure Boot checks EFI applications and OS loaders against the keys
and revocation data enrolled on your board. That is separate from the CIX
boot chain's signatures on the firmware itself. Unofficial firmware carries
pinned Microsoft-managed default key and revocation data for PK, KEK, db
and dbx. These defaults take effect when you deliberately enroll them. Building or
staging an image does not enroll keys. Do not re-enroll defaults as a routine
part of installing firmware: doing so can stop an existing loader from
booting or change what the board trusts. Keep your current keys and enrolment
plan if you manage them yourself.

Some firmware updater paths preserve variables and validate backup and
restore on releases that have that behavior. Preservation through the
packaged EFI utility, an interrupted update, a change of variable format or
a programmer write needs separate evidence. A whole-chip programmer write
can overwrite the variable store. See the
[Secure Boot hardware checks](secure-boot-hardware-validation.md) for the
tests used to establish enrollment, rejection and persistence.

On a firmware change, older Setup records may use the same variable name
and length for different fields. Corrected initializers preserve ambiguous
records for recovery. If Setup initialization fails, record the failure and
try the last firmware that could interpret those settings. The affected
Setup variables can require a pre-boot backup because they are not available
to Linux runtime services. Reset or remove only the affected settings once
the layout is known and you have a verified recovery route. A blanket
variable-store erase also removes unrelated boot and security data.

## If the board does not boot

First distinguish a firmware failure from a later OS boot failure.
[Collect serial output](debug.md) from power-on. If Setup or the UEFI Shell
still runs, check the boot entries and firmware version, then try known-good
media. If Linux alone fails after a firmware change, try the previous kernel
or [disable packaged ACPI upgrades for one boot](acpi-upgrade-coverage.md#check-which-tables-linux-used).

If the firmware cannot reach the Shell, a USB update cannot recover it.
Use the board-specific external SPI recovery procedure and your verified
backup or the matching full vendor image. Do not write an OTA file to the
chip. See [Radxa's O6 procedure](https://docs.radxa.com/en/orion/o6/low-level-dev/bios)
or [Radxa's O6N procedure](https://docs.radxa.com/en/orion/o6n/low-level-dev/bios).
