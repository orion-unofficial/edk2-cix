#!/usr/bin/env python3
"""Offline decoder checks; no host hardware access."""

import struct
import ast
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest

from diagnostics.diagnose_pcie_smmu import collect, decode_event, decode_log, map_rid, parse_iort, requester_id


def table(enabled=True):
    def node(kind, size, maps=()):
        data = bytearray(size)
        struct.pack_into("<BHBI2I", data, 0, kind, size, 0, 0, len(maps), size - 20 * len(maps))
        for i, mapping in enumerate(maps):
            struct.pack_into("<5I", data, size - 20 * len(maps) + 20 * i, *mapping)
        return data
    its = node(0, 24)
    root = node(2, 60, [(0, 65535, 0, 132 if enabled else 48, 0)])
    struct.pack_into("<II", root, 24, 1, 0)
    smmu = node(4, 68)
    struct.pack_into("<Q", smmu, 16, 0x0B010000)
    data = bytearray(48) + its + root + (smmu if enabled else b"")
    struct.pack_into("<4sI", data, 0, b"IORT", len(data))
    struct.pack_into("<II", data, 36, 3 if enabled else 2, 48)
    data[9] = -sum(data) % 256
    return data


class DecoderTests(unittest.TestCase):
    def test_distinct_switch_rids_and_range_boundaries(self):
        t = parse_iort(table())
        self.assertTrue(t["checksum_valid"])
        for rid in (0, 0x0100, 0x0200, 0x9100, 65535):
            self.assertEqual(map_rid(t, 0, rid)["id"], rid)
        self.assertEqual(requester_id("0000:91:1f.7"), 0x91FF)
        self.assertNotEqual(requester_id("0000:92:00.0"), requester_id("0000:93:00.0"))

    def test_disabled_is_msi_mapping_only(self):
        self.assertEqual(map_rid(parse_iort(table(False)), 0, 0x9100)["interpretation"],
                         "MSI DeviceID only")

    def test_num_ids_is_inclusive_and_not_a_bit_mask(self):
        data = table()
        struct.pack_into("<5I", data, 72 + 40, 0x100, 0xFF, 0x200, 132, 0)
        t = parse_iort(data)
        self.assertEqual(map_rid(t, 0, 0x1FF)["id"], 0x2FF)
        with self.assertRaises(ValueError):
            map_rid(t, 0, 0x200)

    def test_padding_checksum_and_bad_references(self):
        self.assertTrue(parse_iort(table() + bytes(100))["checksum_valid"])
        data = table()
        data[9] ^= 1
        self.assertFalse(parse_iort(data)["checksum_valid"])
        struct.pack_into("<I", data, 72 + 40 + 12, 133)
        with self.assertRaises(ValueError):
            parse_iort(data)

    def test_truncation_and_ambiguous_mapping_fail(self):
        for data in (b"", table()[:70]):
            with self.assertRaises(ValueError):
                parse_iort(data)
        t = parse_iort(table())
        t["nodes"][1]["mappings"] *= 2
        with self.assertRaises(ValueError):
            map_rid(t, 0, 0x100)

    def test_correct_event_codes_and_sid(self):
        for code, name in ((2, "C_BAD_STREAMID"), (7, "F_TRANSL_FORBIDDEN"), (16, "F_TRANSLATION")):
            event = decode_event([(0x100 << 32) | code, 0, 0, 0])
            self.assertEqual(event["name"], name)
            self.assertEqual(event["sid"], 0x100)
        with self.assertRaises(ValueError):
            decode_event([7])

    def test_interleaved_and_incomplete_events(self):
        def line(dev, s):
            return f"[ 1.1] arm-smmu-v3 {dev}: {s}\n"
        log = line("a", "event 0x07 received:") + line("b", "event 0x10 received:")
        for word in (0x10000000007, 0, 0, 0):
            log += line("a", f"   0x{word:016x}")
        events = decode_log(log)
        self.assertEqual(events[0]["sid"], 0x100)
        self.assertTrue(events[0]["header_matches"])
        self.assertTrue(events[1]["incomplete"])

    def test_offline_snapshot_does_not_run_live_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            p = root / "sys/firmware/acpi/tables/IORT"
            p.parent.mkdir(parents=True)
            p.write_bytes(table())
            result = collect(root)
            self.assertTrue(result["iort"]["checksum_valid"])
            self.assertNotIn("dmesg", result)
            self.assertTrue(result["errors"])

    def test_kernel_alias_reader_preserves_switch_rids_and_duplicates(self):
        # Exercise the alias algorithm without importing drgn or opening kernel RAM.
        tree = ast.parse((Path(__file__).resolve().parents[1] / "diagnostics/pcie_smmu_kernel_state.py").read_text())
        definition = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "aliases")
        namespace = {}
        exec(compile(ast.Module(body=[definition], type_ignores=[]), "aliases", "exec"), namespace)

        class Bus(SimpleNamespace):
            def __int__(self):
                return id(self)

        def bridge(parent, number, kind, flags=0):
            port = SimpleNamespace(dev_flags=flags, pcie_cap=1, pcie_flags_reg=kind << 4,
                                   bus=parent, devfn=0)
            bus = Bus(parent=parent, self=port, number=number)
            port.subordinate = bus
            return bus

        root = Bus(parent=0, self=0, number=0)
        bus = bridge(bridge(bridge(root, 1, 4), 2, 5), 3, 6)
        dev = SimpleNamespace(bus=bus, devfn=0, dma_alias_mask=0)
        aliases = namespace["aliases"]
        self.assertEqual(aliases(dev, "7.2"), [0x300])
        dev.dma_alias_mask = [1, 0, 0, 0]
        self.assertEqual(aliases(dev, "7.2"), [0x300, 0x300])
        dev.dma_alias_mask = 0
        dev.bus = bridge(root, 4, 7)
        self.assertEqual(aliases(dev, "6.18"), [0x400, 0x400])
        dev.bus.self.dev_flags = 1 << 14
        self.assertEqual(aliases(dev, "7.2"), [0x400])
        dev.bus.self.dev_flags = 1 << 9
        self.assertEqual(aliases(dev, "6.18"), [0x400])

    def test_drgn_probe_requires_types_without_walking_devices(self):
        from unittest.mock import patch
        tree = ast.parse((Path(__file__).resolve().parents[1] / "diagnostics/pcie_smmu_kernel_state.py").read_text())
        definition = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "snapshot")

        def forbidden(*args):
            raise AssertionError("probe walked devices")

        namespace = {"drgn": SimpleNamespace(__version__="0.3.0"),
                     "for_each_pci_dev": forbidden}
        exec(compile(ast.Module(body=[definition], type_ignores=[]), "snapshot", "exec"), namespace)

        class Text:
            def __init__(self, text):
                self.text = text

            def string_(self):
                return self.text.encode()

        class Program:
            missing = False

            def __getitem__(self, key):
                return SimpleNamespace(name=SimpleNamespace(release=Text("7.2.15-cix"), machine=Text("aarch64")))

            def type(self, name):
                if self.missing:
                    raise LookupError("missing debug type " + name)
                return SimpleNamespace(member=lambda field: object())

        prog = Program()
        with patch("sys.argv", ["reader", "--probe"]):
            self.assertTrue(namespace["snapshot"](prog)["probe"])
            prog.missing = True
            with self.assertRaisesRegex(LookupError, "missing debug type"):
                namespace["snapshot"](prog)


if __name__ == "__main__":
    unittest.main()
