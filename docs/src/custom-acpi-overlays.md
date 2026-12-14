# Custom ACPI source overlays

The overlay modules are compiler inputs for custom builds. Their build
paths are rooted at `custom/overlay/edk2-platforms/Platform/`. Inspect the
rendered board DSC and module INF files for the selected release:

- `CIX/Sky1/Drivers/AcpiSocTables/` supplies shared Sky1 tables.
- `Radxa/Orion/O6/Drivers/AcpiPlatfomTables/` and
  `Radxa/Orion/O6N/Drivers/AcpiPlatfomTables/` contain the board modules
  where carried by the release. The directory spelling is part of the
  upstream path.
- Shared Radxa headers such as `LinuxAcpiConfig.h` and configuration
  managers supply compile-time flags and generate dynamic tables.
  Where a vendor release uses a different source path, use the rendered
  module's include paths to find its overlay.

These are complete module mirrors. EDK2 resolves each module's relative
source and include paths from the overlay after selecting it. For an
unchanged mirrored file, use a Git symlink to the matching imported
`src/` file so a vendor update cannot silently leave a stale copy.
Keep only reviewed differences and narrowly scoped warning exceptions.

From the root of a **rendered firmware source tree**, run:

```sh
make -C src check-custom-acpi-overlays
```

This also runs in custom preflight. Use the board, base and feature
combinations affected by the edit in further build checks.

## Check native and kernel-supplied tables

From the **build branch root**, run the ACPI contract and native CPU table tests:

```sh
python3 -m unittest discover -s scripts -p test_custom_asl_flags.py
python3 -m unittest discover -s scripts -p test_orion_pptt.py
```

Set `KERNEL_ACPI_PROFILE_ROOT` to the `files/acpi-table-upgrade` directory of
the kernel revision being compared. For the PPTT test, set
`KERNEL_ACPI_PPTT` to the compiled 1.2 full-profile `PPTT.aml` and, when the
profile includes it, set `KERNEL_ACPI_MPAM` to its paired `MPAM.aml`.
Confirm both files exist before testing. An unset variable requests native
coverage only for that comparison.

Native revision-3 PPTT models a socket-owned 12 MiB DSU cache with Cache ID
1, as well as private caches for each core type. The native MPAM table
binds the DSU allocation controller to that cache. Firmware tables do
not establish Linux cache-sharing maps under CPU hotplug, resctrl behavior,
or equivalent isolation. Check the tables collected from the actual boot.

The ACPI producer marker uses GUID `afd4f104-b31c-4204-9ab2-64d099ec7928`.
Its presence vetoes the packaged Orion archive even if the payload is unreadable
or a version is unknown. The current 16-byte little-endian record contains
version 1 (u32), size 16 (u32) and flags 1 (u64). A future protocol that allows
coexistence needs a different GUID or a compatible extension.

The Orion legacy SCMI transport (`CIXHA006`) is distinct from the Arm
`ARML0001` PCC interface. The legacy `CIXHA008` DVFS child owns the one-cell
performance-domain binding. Keep stock handling for the missing cells on
that child when updating kernel support.
[Arm ACPI for SCMI specification](https://developer.arm.com/documentation/111115/latest/)
· [Legacy discovery on Linux 7.4](https://github.com/cixtech/cix-linux-main/issues/108)

See [Linux and ACPI](acpi-upgrade-coverage.md) for kernel applicability and
the consequences of mixing native and replacement tables.
