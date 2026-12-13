#!/usr/bin/env python3
"""Offline prerequisites for an O6 RJ45-1 wake request.

This model has no firmware or hardware interface. It consumes already decoded
observations from one shutdown, with no assumed Linux-to-EFI encoding. An
empty result means the supplied observations satisfy this model only.
"""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ShutdownEvidence:
    firmware: str = ""
    board: str = ""
    pcb: str = ""
    enrolled: bool = False
    setup_enabled: bool = False
    lan_power_enabled: bool = False
    reset_type: str = ""
    handoff_verified: bool = False
    # Linux must establish successful magic-only programming during the
    # final poweroff. Neither an ethtool setting nor PME_En proves this.
    linux_magic_only_armed: bool = False
    # The address alone cannot establish the physical jack.
    jack_mapping_verified: bool = False
    bdf: str = ""
    pci_id: str = ""
    pci_command: int | None = None
    pmcsr: int | None = None
    # S5 register snapshots keyed by byte offset. No runtime ECAM reads.
    gpio0: dict[int, int] = field(default_factory=dict)
    iomux: dict[int, int] = field(default_factory=dict)
    pdc_route_verified: bool = False
    preserves_other_wakes: bool = False
    s5_retention_verified: bool = False


def blockers(evidence: ShutdownEvidence) -> tuple[str, ...]:
    """Return missing conditions. Absent and malformed samples must fail closed."""
    e = evidence
    missing = []
    if (e.board != "O6" or e.pcb != "1.20" or e.enrolled is not True
            or e.firmware not in ("1.2.4", "1.3.3")):
        missing.append("qualified board and firmware")
    if e.setup_enabled is not True or e.lan_power_enabled is not True:
        missing.append("explicit firmware opt-in and LAN power")
    if e.reset_type != "EfiResetShutdown" or e.handoff_verified is not True:
        missing.append("verified same-call EFI shutdown handoff")
    if (e.bdf != "0000:01:00.0" or e.pci_id != "10ec:8126"
            or e.jack_mapping_verified is not True or e.linux_magic_only_armed is not True):
        missing.append("RJ45-1 Linux magic-only arm")
    # PCI_COMMAND_MASTER clear, PMCSR in D3hot with PME enabled and no pending event.
    if (type(e.pci_command) is not int or not 0 <= e.pci_command <= 0xffff or e.pci_command & 4
            or type(e.pmcsr) is not int or not 0 <= e.pmcsr <= 0xffff or e.pmcsr & 0x8103 != 0x103):
        missing.append("final Linux PCI state")

    def matches(bank, offset, mask, expected):
        value = bank.get(offset) if isinstance(bank, dict) else None
        return type(value) is int and 0 <= value < 0xffffffff and value & mask == expected

    # S5 FUNC0 on PERST#, LOM_PWREN and GBE1_PEWAKE# (USB_OC0_L in FUNC1).
    if not all(matches(e.iomux, pad, 3 << 7, 0) for pad in (0x14, 0x24, 0xbc)):
        missing.append("RJ45-1 pad functions")
    outputs = (1 << 5) | (1 << 9)
    wake = 1 << 19
    pins = outputs | wake
    # GPIO0_S5 Cadence bypass, direction, output enable and output latch.
    if not (matches(e.gpio0, 0x00, pins, 0) and matches(e.gpio0, 0x04, pins, wake)
            and matches(e.gpio0, 0x08, pins, outputs) and matches(e.gpio0, 0x0c, outputs, outputs)):
        missing.append("rail and reset held high with wake as input")
    # Idle high, unmasked, level-low, no both-edge selection.
    if not (matches(e.gpio0, 0x10, wake, wake) and matches(e.gpio0, 0x14, wake, 0)
            and matches(e.gpio0, 0x24, wake, wake) and matches(e.gpio0, 0x28, wake, 0)
            and matches(e.gpio0, 0x2c, wake, 0)):
        missing.append("GPI4.19 active-low wake")
    # Cadence IRQ_STATUS is independent of both the pin level and PCI PME_Status.
    # A pending unmasked wake could immediately end S5. Never clear it here.
    if not matches(e.gpio0, 0x20, wake, 0):
        missing.append("no pending GPI4.19 wake")
    if e.pdc_route_verified is not True or e.preserves_other_wakes is not True:
        missing.append("S5 route preserving RTC and other existing wake sources")
    if e.s5_retention_verified is not True:
        missing.append("S5 rail, reset and signal retention")
    return tuple(missing)
