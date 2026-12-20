"""Verify the OS description drivers, Setup and ACPI in the complete Orion SPI image."""

from uuid import UUID

from ci.check_orion_network_inventory import arm64_executable, bl33_payload, files, main_volume, sections
from ci.validate_firmware_ci_artifact import require


DUAL = "fc097b3c-2ebd-4a75-a3da-121dcab365cc"
ACPI_ONLY = "c2ba3108-f95e-4609-a71f-6397de1392cc"
UPDATE = "479b6009-88d3-b397-cbfc-14bc904d1f68"
DTB = "25462cda-221f-47df-ac1d-259cfaa4e326"
SETUP = "1ffdaa93-a1d1-40eb-adc8-37eeb86a7995"
ACPI_MARKER = UUID("f0966b41-c23f-41b9-9604-0ff7e111965a").bytes_le
SOC = "7e374e25-8e01-4fee-87f2-390c23c606cd"
BOARD = "c1bb2ead-c76a-45dd-90b5-d40255170a9c"
BOOT = {
    "9622e42c-8e38-4a08-9e8f-54f784652f6b",  # AcpiTableDxe
    "496ee240-db1f-4a14-bd76-347fe9873624",  # AcpiSocDxe
    "dc92cda1-5d43-4e3f-a594-15b6886893f3",  # AcpiPlatformDxe
    "6d33944a-ec75-4855-a54d-809c75241f6c",  # BdsDxe
}


def inspect_image(image: bytes, board: str, *, acpi_only: bool):
    require(board in ("O6", "O6N"), "unknown Orion board")
    volume = main_volume(bl33_payload(image))
    inventory = {}
    for guid, kind, data in files(volume):
        require(guid not in inventory, f"duplicate firmware file {guid}")
        inventory[guid] = (kind, data)
    selector = ACPI_ONLY if acpi_only else DUAL
    for guid, wanted in ((DUAL, not acpi_only), (ACPI_ONLY, acpi_only),
                         (UPDATE, not acpi_only), (DTB, not acpi_only and board == "O6")):
        require((guid in inventory) == wanted, f"unexpected description inventory for {guid}")
    drivers = {}
    for guid in BOOT | {SETUP, selector} | ({UPDATE} if not acpi_only else set()):
        kind, data = inventory.get(guid, (None, b""))
        images = [pe for section, pe in sections(data) if section == 16]
        require(kind == 7 and len(images) == 1, f"missing or invalid DXE driver {guid}")
        arm64_executable(images[0], guid)
        drivers[guid] = images[0]
    require(ACPI_MARKER in drivers[selector], "missing ACPI marker in selector")
    # The IFR EFI varstore name is ASCII. The DXE variable service uses CHAR16.
    require((b"DtAcpiPref\0" in drivers[SETUP]) == (not acpi_only), "wrong Setup preference store")
    require(("DtAcpiPref\0".encode("utf-16le") in drivers[selector]) == (not acpi_only),
            "wrong selector variable dependency")
    for guid, signature in ((SOC, b"DSDT"), (BOARD, b"SSDT")):
        kind, data = inventory.get(guid, (None, b""))
        tables = [raw for section, raw in sections(data) if section == 25 and raw.startswith(signature)]
        require(kind == 2 and len(tables) == 1 and int.from_bytes(tables[0][4:8], "little") == len(tables[0]),
                f"missing or invalid {signature!r} in {guid}")
    dtb = None
    if DTB in inventory:
        kind, data = inventory[DTB]
        raw = [part for section, part in sections(data) if section == 25]
        require(kind == 2 and len(raw) == 1 and raw[0].startswith(b"\xd0\x0d\xfe\xed")
                and int.from_bytes(raw[0][4:8], "big") == len(raw[0]), "invalid O6 Device Tree")
        dtb = raw[0]
    return inventory, drivers[selector], dtb


def compare(control: bytes, candidate: bytes, board: str):
    """Require unchanged ACPI tables and boot stack for an otherwise matched pair."""
    dual, pref, dtb = inspect_image(control, board, acpi_only=False)
    acpi, direct, _ = inspect_image(candidate, board, acpi_only=True)
    common = dual.keys() - {DUAL, UPDATE, DTB}
    require(common == acpi.keys() - {ACPI_ONLY}, "unexpected change to the common firmware inventory")
    # The paired controls use the ordinary Setup menu without the generated recipe.
    for guid in common - {SETUP}:
        require(dual[guid] == acpi[guid], f"unexpected change to shared file {guid}")
    return pref, direct, dtb
