# Secure Boot testing on hardware

Use a separately approved, recoverable test board. Firmware updates,
key changes and variable-store resets each require explicit approval,
a verified backup and [independent SPI recovery](update.md). Clearing
keys changes the boot trust policy. Erasing the variable store also
removes unrelated settings and boot entries.

## Establish the baseline

Verify the embedded Microsoft defaults on the exact `custom` image.
From the rendered source checkout run `make -C src check-microsoft-secure-boot-defaults`
and `make -C src validate-secure-boot-defaults-<board>` with the actual
board and matching build options. These checks cannot establish enrolment.

Record board revision, image identity, embedded `dbx` checksum, exact boot
media, first-boot serial log, Setup mode and Secure Boot state. Compare
read-only captures of `SecureBoot`, `SetupMode`, `PK`, `KEK`, `db` and
`dbx`, including attributes and digests, before and after an update.
User Mode on first boot may reflect retained NVRAM. Require a confirmed
Setup Mode starting state for a fresh enrolment test.

## Test the trust path

1. **Default enrolment.** From Setup Mode with keys cleared, enable Secure
   Boot if required and reboot. Check for User Mode and the expected
   enrolled variables without manual key import.
2. **Enforcement.** Confirm that an unsigned or otherwise untrusted EFI
   image is blocked. Capture the rejection. Treat successful execution
   as a failure regardless of the UI state.
3. **Linux.** Boot Microsoft-signed shim from removable media and follow
   the normal distribution boot chain without adding keys.
4. **Windows on Arm.** Where in scope, verify that Microsoft-signed
   Windows Boot Manager starts without manual enrolment. This checks
   only the boot trust path.
5. **Recovery.** Use the approved key-clearing procedure in Setup or the
   documented recovery path. Reboot, confirm Setup Mode and repeat
   default enrolment.
6. **Revocation.** Compare the trusted boot paths before and after an
   approved Microsoft `dbx` update through normal platform or OS tooling.
   Record the package revision. Where a known revoked sample is available,
   require rejection with the applicable `dbx` active.

Keep exact media identities and serial logs. If enrolment fails, verify
Setup Mode, the flashed profile and the embedded defaults again. If
enrolment succeeds but trusted media fail, check the media signatures,
active revocations and exact failing boot stage.
