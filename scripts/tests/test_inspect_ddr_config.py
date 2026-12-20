"""Offline DDR decoder regressions, with optional retained vendor artifacts."""

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import struct
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from build import validate_bootloader1 as bl1
from diagnostics import inspect_ddr_config as ddr
from inline_ecc import BSET_FIELDS, verify as verify_request
from experimental.sky1_se.vendor_trial import request
from reconstruction_common import ReconstructionError


def block(signature, payload):
    data = bytearray(struct.pack("<4sIHBBHH", signature, 0, 16 + len(payload), 0, 0, 0xffff, 0))
    data += payload
    data[10] = (0xff - sum(data)) & 0xff
    return data.ljust((len(data) + 15) & ~15, b"\x00")


def cdc_fixture():
    quick = bytearray(32)
    header = bytearray(64)
    bset = block(b"BSET", bytes([0xff] * 29))
    feat = block(b"FEAT", bytes(28))
    conf = block(b"CONF", struct.pack("<H6B", 3200, 0xf, 1, 16, 16, 2, 0))
    feat_hash = 5381
    for byte in feat:
        feat_hash = (feat_hash * 33 + byte) & 0xffffffff
    struct.pack_into("<I", quick, 12, feat_hash)
    directory = struct.pack("<8H", 0x1007, 0x50, 0x1002, 0x80, 0x1001, 0xb0, 0x1001, 0xd0)
    size = 64 + len(directory) + len(bset) + len(feat) + 2 * len(conf)
    struct.pack_into("<4sIHHHBBBBH", header, 0, b"CDCB", 0, 2, 0, 64, 4, 0, 64, 0, size)
    header[0x11] = (0xff - sum(header)) & 0xff
    return quick + header + directory + bset + feat + conf + conf


class DecoderTests(unittest.TestCase):
    def test_trial_is_explicit_and_non_cumulative(self):
        original = bytes(cdc_fixture())
        for value in (0, 1):
            result = request(original, value)
            block = ddr.memory_config(result)["bset"]
            self.assertEqual(block["overrides"]["MemIEcc"], value)
            self.assertEqual([i - block["offset"] for i, b in enumerate(result) if b != original[i]], [10, 43])
            with self.assertRaisesRegex(ValueError, "pristine"):
                request(result, 1 - value)
        for invalid in (True, -1, 2, 255):
            with self.assertRaisesRegex(ValueError, "explicit"):
                request(original, invalid)
        invalid = bytearray(original)
        invalid[ddr.memory_config(original)["bset"]["offset"] + 10] ^= 1
        with self.assertRaisesRegex(ValueError, "checksum"):
            request(invalid, 1)

    def test_full_image_request_needs_vendor_se_and_unambiguous_directory(self):
        original = bytes(cdc_fixture())
        directory, boot = 0x100000, 0x188000
        for version, address in (("1.2.4", 0x3f8000), ("1.3.3", 0x400000)):
            vendor = bl1.git_bytes(bl1.ROOT, f"source/vendor/radxa/{version}/edk2-stable202208", bl1.STOCK)
            image = bytearray(0x800000)
            image[boot:boot + len(vendor)] = vendor
            struct.pack_into("<12I", image, directory, 0x55aa55aa, 1, 2, 0,
                             1, boot, len(vendor), 0, 3, address, len(original), 0)
            for value, selection in enumerate(("false", "true")):
                image[address:address + len(original)] = request(original, value)
                receipt = verify_request(image, selection, original)
                self.assertEqual(receipt, verify_request(image, selection))
                self.assertEqual((receipt["MemIEcc"], receipt["priming"], receipt["protection"]),
                                 (value, "unknown", "unknown"))
                with self.assertRaisesRegex(ValueError, "request mismatch"):
                    verify_request(image, ("true", "false")[value], original)
                for offset, error in ((directory + 32, "SPI entry"), (directory + 36, "location"),
                                      (boot + 0x1000, "vendor SE"), (address + 0x7a, "checksum")):
                    corrupt = image.copy()
                    corrupt[offset] ^= 2 if offset == directory + 32 else 1
                    with self.assertRaisesRegex(ValueError, error):
                        verify_request(corrupt, selection, original)

    def test_cdcb_profiles_and_corruption(self):
        data = cdc_fixture()
        data[7] = 0x8f
        report = ddr.memory_config(data)
        self.assertEqual(report["quick_se_log_level_raw"], 1)
        self.assertEqual(report["bset"]["overrides"]["MemIEcc"], 0xff)
        self.assertEqual(report["bset"]["unknown_policy_encodings"], {})
        self.assertEqual(report["features"][0]["defaults"]["MemIEcc"], 0)
        self.assertEqual(len(report["profiles"]), 2)

        for offset, error in ((0x31, "header checksum"), (0x9b, "block checksum"),
                              (0x0c, "FEAT hash"), (0x66, "overlapping")):
            corrupt = bytearray(data)
            corrupt[offset] ^= 0x01
            if offset == 0x66:
                struct.pack_into("<H", corrupt, offset, 0x50)
            with self.subTest(offset=offset), self.assertRaisesRegex(ValueError, error):
                ddr.memory_config(corrupt)
        with self.assertRaisesRegex(ValueError, "bounds"):
            ddr.memory_config(data[:-1])

    def test_known_policy_encodings(self):
        values = {"MemIEcc": 2, "MemRdLEcc": 0xff, "MemWrLEcc": 1, "MbistMode": 4}
        self.assertEqual(ddr.policy_encoding_issues(values, True), {"MemIEcc": 2})
        self.assertEqual(ddr.policy_encoding_issues(values, False), {"MemIEcc": 2, "MemRdLEcc": 0xff})

    def test_flash_directory_and_overlap(self):
        cfg = cdc_fixture()
        header = 0x100000
        data = bytearray(header + 0x2000)
        struct.pack_into("<4sIII", data, header, b"\xaa\x55\xaa\x55", 1, 2, 0)
        struct.pack_into("<8I", data, header + 16, 1, 0, 128, 0, 3, header + 0x1000, len(cfg), 0)
        data[header + 0x1000:header + 0x1000 + len(cfg)] = cfg
        self.assertEqual(ddr.flash_report(data)["flash"]["entries"][3]["offset"], header + 0x1000)
        for offset, message in ((header, "overlaps a directory"), (0, "overlaps BL1")):
            struct.pack_into("<I", data, header + 36, offset)
            with self.subTest(offset=offset), self.assertRaisesRegex((ValueError, ReconstructionError), message):
                ddr.flash_report(data)

    def test_both_setup_layouts_and_priority_gates(self):
        for layout, size, frequency, link, inline in (
            ("radxa-1.2", 0xea, 0x81, 0x8d, 0x9e), ("radxa-1.3", 0xee, 0x82, 0x8e, 0x9f),
        ):
            data = bytearray(size)
            struct.pack_into("<H", data, frequency, 3200)
            data[link:link + 2] = bytes([0xff, 1])
            data[inline] = 1
            values = ddr.setup_variable(data, layout)["requests"]
            self.assertEqual([values[key] for key in ("MemFreq", "MemWrLEcc", "MemRdLEcc", "MemIEcc")],
                             [3200, 0xff, 1, 1])
            bset = dict.fromkeys(BSET_FIELDS + ["MemFreq"], 0xff)
            self.assertNotIn("MemRPriorityP0", ddr.setup_differences(values, bset))
            self.assertIn("MemIEcc", ddr.setup_differences(values, bset))
            bset["BdwP0"] = 7
            self.assertNotIn("BdwP0", ddr.setup_differences(values, bset))
            values["PortPriority"] = 1
            self.assertEqual(ddr.setup_differences(values, bset)["BdwP0"]["expected_bset"], 0xff)
            with self.assertRaisesRegex(ValueError, "raw"):
                ddr.setup_variable(b"\x03\x00\x00\x00" + data, layout)

    def test_cdob_and_mte_masking(self):
        d = struct.pack("<4sHHBBBBIIH2s", b"CDOB", 1, 0, 1, 0xf, 2, 5, 32768, 32768, 3200, b"\0\0")
        r = ddr.cdob_record(d)
        self.assertEqual(r["aggregate_ecc_type"], 5)
        self.assertEqual(r["orion_dram_ranges"], [[0x80000000, 0x800000000], [0x8000000000, 0x8080000000]])
        self.assertEqual(ddr.map_model(32, False, False)["linear_dma_ceiling"], 0x87fffffff)
        self.assertEqual(ddr.map_model(32, True, False)["ranges"], [[0x80000000, 0x780000000]])
        self.assertEqual(ddr.map_model(32, True, True)["available_mib"], 27712)
        self.assertEqual(ddr.map_model(32, False, True)["available_mib"], 29696)
        self.assertEqual(ddr.map_model(64, True, True)["available_mib"],
                         ddr.map_model(64, False, True)["available_mib"])
        with self.assertRaisesRegex(ValueError, "24-byte"):
            ddr.cdob_record(d[:-1])

    def test_snapshot_decodes_only_controller_rows(self):
        data = [
            "channel[0]: num=4, 0000000000001234",
            "\toffset[0]: 0x410, type[0]: 0x0, val[0]: 0x3000000",
            "\toffset[1]: 0x410, type[1]: 0x1, val[1]: 0x0",
            "\toffset[2]: 0x268, type[2]: 0x0, val[2]: 0x100",
            "\toffset[3]: 0x26c, type[3]: 0x0, val[3]: 0x1000000",
            "channel[1]: num=0, 0000000000005678",
        ]
        snapshot = ddr.parse_snapshot(data)
        fields = ddr.controller_candidates(snapshot, 0)
        self.assertEqual(fields[0], {"inline_mode": 3, "read_link_fsp1": 1, "write_link_fsp1": 0,
                                     "read_link_fsp2": 0, "write_link_fsp2": 1})
        self.assertIsNone(fields[1]["inline_mode"])
        with self.assertRaisesRegex(ValueError, "short DDR snapshot"):
            ddr.parse_snapshot(data[:4] + data[5:])
        with self.assertRaisesRegex(ValueError, "ambiguous DDR snapshot"):
            ddr.controller_candidates({0: snapshot[0] + snapshot[0]}, 0)

        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "snapshot.txt"
            path.write_text("\n".join(data))
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(ddr.main(["--snapshot", str(path)]), 0)
            self.assertNotIn("candidate_controller_fields", json.loads(output.getvalue()))
            with redirect_stderr(io.StringIO()) as error:
                self.assertEqual(ddr.main(["--snapshot", str(path), "--snapshot-controller-type", "0"]), 1)
            self.assertIn("recognised SE identity", error.getvalue())

    def test_saved_se_uart_preserves_incomplete_and_mixed_evidence(self):
        header = b"CH2 DDRC IRQ IECC_SBE detected. st 0x3\r\n"
        detail = (b"\tError Detail: Inline ECC Correctable Error\r\n"
                  b"\t0x00000438 0x0000043c 0x00000440 0x00000444 \r\n")
        prefix = b"\xff[UEFI] E006 PrePiStart\r\n"
        raw = (prefix + header + detail + b"CH2 DDRC IRQ ECC_SBE_RD detected. st 0x800\r\n"
               + b"Channel 1 bist timeout\n" + header + b"\x00" + detail
               + header.replace(b"SBE", b"DBE") + detail + header.rstrip())
        with TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()) as output:
            path = Path(tmp) / "uart.bin"
            path.write_bytes(raw)
            self.assertEqual(ddr.main(["--se-uart", str(path)]), 0)
            report = json.loads(output.getvalue())["se_uart"]
        self.assertEqual(report["sha256"], ddr.digest(raw))
        self.assertEqual(report["effective_protection"], "unknown")
        first, link, timeout, noisy, wrong, torn = report["events"]
        self.assertEqual(first, {"offset": len(prefix), "channel": 2, "event": "IECC_SBE", "domain": "inline",
                                 "status": 3, "capture_words": [0x438, 0x43c, 0x440, 0x444]})
        self.assertEqual((link["domain"], link["status"]), ("link", 0x800))
        self.assertNotIn("capture_words", link)
        self.assertEqual((timeout["event"], timeout["channel"]), ("bist_timeout", 1))
        self.assertIsNone(noisy["capture_words"])
        self.assertIsNone(wrong["capture_words"])
        self.assertEqual(torn["event"], "unparsed")
        self.assertEqual(ddr.se_uart_events(prefix)["events"], [])

    def test_se_uart_check_is_only_a_stop_signal(self):
        begin = b"[SE_FW]# drv_ddr_init start\r\n"
        end = b"[SE_FW]# drv_ddr_init end\r\n"
        boot = b"[SE_FW]# drv_soc_init_pre start\r\n"
        ap = b"[00.077] [UEFI] E006 PrePiStart\r\n"
        # Optional MBIST logging has a separate caller from Inline priming.
        clean = boot + begin + b"\tBIST test mode 4 pass!\r\n" + end
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "uart.bin"
            for stream in (clean, clean + ap, b"", ap, begin, end, end + begin, begin + end.rstrip(),
                           clean + clean, clean + begin[:-7], boot + clean, begin + boot + end, begin + ap + end,
                           clean + ap + ap, begin + b"ERROR: PI initialization failed\n" + end,
                           clean + b"Channel 1 bist timeout\r\n", clean + b"\t\tCH0 Training Failed\n",
                           clean + b"Retrain triggered due to Training failed...\n",
                           clean + b"\t\tTraining timeout PLL switch\n", clean + b"CH3 DDRC IRQ IECC_",
                           clean + b"\tERROR: DDRC BIST failed on ChMsk 0x2, mode = 4\n",
                           clean + b"\tERROR: PI BIST failed on ChMsk 0x1, mode = 2\n",
                           clean + b"\t\tDDR BIST failed @f1 chmsk 0xf\n",
                           clean + b"CH2 DDRC IRQ ECC detected. st 0x40\n",
                           clean + ap + b"\xffCH0 DDRC IRQ IECC_DBE detected. st 0x4\r\n"):
                with self.subTest(stream=stream), redirect_stdout(io.StringIO()) as output:
                    path.write_bytes(stream)
                    stop = stream not in (clean, clean + ap)
                    self.assertEqual(ddr.main(["--se-uart", str(path), "--check-se-uart"]), int(stop))
                    report = json.loads(output.getvalue())["se_uart"]
                    self.assertEqual(bool(report["stop_reasons"]), stop)
                    self.assertEqual(report["priming_result"], "unknown")
                    self.assertEqual(report["effective_protection"], "unknown")
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            ddr.main(["--check-se-uart", "--capacity-gib", "32"])

    def test_saved_ecc_causes_and_capture_banks(self):
        def row(offset, value, kind=1):
            return {"offset": offset, "type": kind, "value": value}

        mixed = [row(0x580, 0xffff, 0), row(0x580, 0x800009cf),
                 row(0x438, 0x12345678), row(0x43c, 0x9abc), row(0x428, 0x76543210)]
        report = ddr.ecc_status_candidates({0: mixed, 1: [row(0x580, 0, 0)],
                                            2: [row(0x580, 0)], 3: [row(0x580, 0x3200)]}, 1)
        self.assertEqual(report[0]["causes"], ["inline_ce", "inline_multiple_ce", "inline_ue",
                                               "inline_multiple_ue", "writeback_failed", "scrub_complete",
                                               "scrub_read_ce", "link_read_sbe"])
        self.assertEqual(report[0]["unclassified_bits"], 0x80000000)
        self.assertEqual(report[0]["candidate_controller_addresses"], {"ce": 0xbc12345678, "ue": None})
        self.assertIsNone(report[1])
        self.assertEqual(report[2]["causes"], [])
        self.assertEqual(report[3]["causes"], ["link_write_sbe", "link_read_dbe", "link_rmw_read_dbe"])
        self.assertEqual(report[3]["candidate_controller_addresses"], {})
        with self.assertRaisesRegex(ValueError, "ambiguous DDR snapshot"):
            ddr.ecc_status_candidates({0: mixed + [row(0x438, 0)]}, 1)

    def test_inline_ecc_saved_state_cannot_attest_protection(self):
        fields = {0: {"inline_mode": 3}, 1: {"inline_mode": None},
                  2: {"inline_mode": 3}, 3: {"inline_mode": 0}}
        for mask, expected in ((None, "unknown"), (0, "unknown"), (0x15, "unknown"),
                               (0xf, "partial"), (0xd, "complete"), (0x5, "complete")):
            with self.subTest(mask=mask):
                cdob = None if mask is None else {"channel_mask": mask, "aggregate_ecc_type": 7}
                result = ddr.inline_ecc_evidence(fields, cdob)
                self.assertEqual(result["mode_coverage"], expected)
                self.assertEqual(result["effective_protection"], "unknown")
                self.assertEqual(result["observed_modes"], {0: 3, 2: 3, 3: 0})
                self.assertEqual(result["missing_active_channel_modes"],
                                 None if expected == "unknown" else [1] if expected == "partial" else [])

    def test_binary_snapshot_bounds(self):
        data = struct.pack("<8I", 2, 1, 0, 0x410, 0, 0x3000000, 0, 3)
        rows = ddr.parse_binary_snapshot(data)
        self.assertEqual(rows, {0: [{"offset": 0x410, "type": 0, "value": 0x3000000}], 3: []})
        with self.assertRaisesRegex(ValueError, "truncated DDR snapshot channel"):
            ddr.parse_binary_snapshot(data[:-1])
        with self.assertRaisesRegex(ValueError, "trailing data"):
            ddr.parse_binary_snapshot(data + b"\0")

    def test_same_boot_vendor_inline_evidence(self):
        cfg = cdc_fixture()
        cfg[0x70 + 0x2b] = 1
        cfg[0x70 + 10] = (cfg[0x70 + 10] + 0xfe) & 0xff
        cdob = struct.pack("<4sHHBBBBIIH2s", b"CDOB", 1, 0, 1, 0xf, 2, 5, 28672, 28672, 3200, b"\0\0")
        bl1 = bytes(ddr.SE_WINDOW.stop)
        label = {ddr.digest(bl1[ddr.SE_WINDOW]): "radxa-later"}
        with TemporaryDirectory() as tmp, patch.dict(ddr.SE_GENERATIONS, label):
            def assess(**records):
                args = ["--same-boot", "--capacity-gib", "32"]
                for option, value in records.items():
                    path = Path(tmp) / option
                    path.write_bytes(value)
                    args.extend(["--" + option.replace("_", "-"), str(path)])
                if "snapshot" in records:
                    args.extend(["--snapshot-format", "binary", "--snapshot-controller-type", "0"])
                with redirect_stdout(io.StringIO()) as out:
                    self.assertEqual(ddr.main(args), 0)
                state = json.loads(out.getvalue())["vendor_inline_ecc"]
                self.assertEqual(state["effective_protection"], "unknown")
                return state["state"]

            records = dict(bl1=bl1, memory_config=cfg, cdob=cdob)
            self.assertEqual(assess(**records), "requested")
            records["snapshot"] = struct.pack("<I", 4) + b"".join(
                struct.pack("<5I", 1, i, 0x410, 0, 3 << 24) for i in range(4))
            self.assertEqual(assess(**records), "active-unverified")
            begin = b"[SE_FW]# drv_ddr_init start\n"
            end = b"[SE_FW]# drv_ddr_init end\n"
            self.assertEqual(assess(**records, se_uart=(begin + end) * 2), "unknown")
            self.assertEqual(assess(**records, se_uart=begin + b"Channel 2 bist timeout\n" + end),
                             "failure-observed")
            for event, expected in ((b"IECC_DBE", "failure-observed"), (b"ECC_DBE_RD", "unknown")):
                uart = begin + b"CH2 DDRC IRQ " + event + b" detected. st 0x4\n" + end
                self.assertEqual(assess(**records, se_uart=uart), expected)
            halt = b"IECC halt mask=f start=f done=b pass=b timeout=4 fail=0 stale=0\r\n"
            self.assertEqual(assess(bl1=bl1, se_uart=begin + halt), "failure-observed")
            with patch.object(ddr, "INTERLOCK_WINDOW", ddr.digest(bl1[ddr.SE_WINDOW])):
                self.assertEqual(assess(bl1=bl1, se_uart=begin + halt), "positively-failed")
                self.assertEqual(assess(bl1=bl1, se_uart=begin + halt[:-3]), "failure-observed")

    def test_source_interlock_record(self):
        report = {"bl1": {"se_window_sha256": ddr.INTERLOCK_WINDOW},
                  "vendor_inline_ecc": {"state": "unknown"},
                  "cdob": {"channel_mask": 15, "aggregate_ecc_type": 5, "total_mib": 28672}}
        words = [1, 136, 3, 15, 0x20000000, 33, 28672, 0, 15, 15, 15, 0, 0, 0]
        for value in [1, 0x1210101, 1 << 24, 0, 3 << 24]:
            words += [value] * 4

        def check(w, expected):
            result = ddr.source_init(struct.pack("<34I", *w), report)
            self.assertEqual(result["state"], expected)
            self.assertEqual(result["effective_protection"], "unknown")

        check(words, "active-verified")
        report["bl1"]["se_window_sha256"] = ddr.TRIAL_CONTROL
        with self.assertRaises(ValueError):
            check(words, "unknown")
        report["bl1"]["se_window_sha256"] = ddr.TRIAL_INLINE
        check(words, "active-verified")
        for index in range(34):
            bad = words.copy()
            bad[index] ^= 8
            if index < 2:
                with self.assertRaises(ValueError):
                    check(bad, "unknown")
            elif index in (11, 12, 13):
                check(bad, "positively-failed")
            elif index not in range(14, 22):
                check(bad, "unknown")
        for index in range(14, 22):
            bad = words.copy()
            bad[index] = 0
            check(bad, "unknown")
        report["se_uart"] = {"stop_reasons": [{"reason": "bist_failure"}]}
        check(words, "unknown")
        report["bl1"] = {}
        with self.assertRaises(ValueError):
            check(words, "unknown")

    def test_passive_remap_boundaries(self):
        words = [0x20000000, 0, 0xffffffff, 1, 0, 32, 0xffffffff, 63] + [0xffffffff, 255] * 4
        words[-1] |= 256
        rows = {ch: [dict(offset=4 * i, value=w, type=2) for i, w in enumerate(words, 555)] for ch in range(4)}

        def read():
            result = ddr.saved_remap(rows, 2, dict(channel_mask=15))
            self.assertIsNone(result["protected_ranges"])
            return result

        self.assertEqual(read()["state"], "matches_four_channel_model")
        self.assertEqual(read()["controller_windows"][3][1], (0x2000000000, 0x4000000000))
        rows[1].append(rows[1][0])
        with self.assertRaisesRegex(ValueError, "ambiguous"):
            read()
        rows[1].pop()
        rows[1][-1]["value"] ^= 256
        self.assertEqual(read()["state"], "unexpected")
        rows[1].pop()
        self.assertEqual(read()["state"], "unknown")

    def test_passive_geometry_and_mode_conflicts(self):
        cfg = ddr.memory_config(cdc_fixture())
        cfg["bset"]["overrides"]["MemIEcc"] = 1
        mode = dict.fromkeys(range(4), 3)
        record = dict(channel_mask=15, ranks=2, dram_type=1, aggregate_ecc_type=5,
                      total_mib=28672, available_mib=27712, max_frequency_raw=3200)
        report = dict(memory_config=cfg, bl1={"se_generation": "radxa-later"}, cdob=record,
                      inline_ecc_evidence={"observed_modes": mode})

        def state(expected, same=True, **changes):
            result = ddr.vendor_inline_ecc({**report, **changes}, 32, same)
            self.assertEqual(result["state"], expected)
            self.assertEqual(result["effective_protection"], "unknown")
            self.assertEqual(result["priming_result"], "unknown")

        state("active-unverified")
        state("unknown", same=False)
        state("unknown", bl1={"se_generation": "unknown"})
        state("unknown", inline_ecc_evidence={"observed_modes": {0: 3}})
        state("inconsistent", setup_bset_differences={"MemIEcc": {}})
        state("unknown", cdob={**record, "channel_mask": 12})
        for change in ({"ranks": 1}, {"total_mib": 32768}, {"available_mib": 12}, {"aggregate_ecc_type": 3}):
            state("inconsistent", cdob={**record, **change})
        for value in (0, 1, 2):
            state("inconsistent", inline_ecc_evidence={"observed_modes": {**mode, 1: value}})
        state("unknown", candidate_remap={"state": "unexpected"})
        state("active-unverified", candidate_ecc_status={0: {"raw": 0x80}})
        state("unknown", candidate_ecc_status={0: {"raw": 0x280}})
        state("failure-observed", candidate_ecc_status={0: {"raw": 0x84}})
        state("unknown", candidate_ecc_status={0: {"raw": 0x80000000}})
        cfg["bset"]["overrides"]["MemIEcc"] = 2
        state("unknown")
        cfg["bset"]["overrides"]["MemIEcc"] = 0xff
        state("inconsistent")
        mode.update(dict.fromkeys(range(4), 0))
        record.update(aggregate_ecc_type=3, total_mib=32768, available_mib=32768)
        state("disabled")


class RetainedArtifactTests(unittest.TestCase):
    def check_artifact(self, env, flash_sha, se, offset, version, bset_offset):
        path = os.environ.get(env)
        if not path:
            self.skipTest(f"set {env} to the retained flash image")
        report = ddr.flash_report(ddr.read_image(Path(path)))
        self.assertEqual(report["flash"]["sha256"], flash_sha)
        self.assertEqual(report["bl1"]["se_generation"], se)
        self.assertEqual(report["flash"]["entries"][3]["offset"], offset)
        cfg = report["memory_config"]
        self.assertEqual(cfg["version"], version)
        self.assertEqual(cfg["bset"]["offset"], bset_offset)
        for field in ("MemIEcc", "MemWrLEcc", "MemRdLEcc", "MbistEn"):
            self.assertEqual(cfg["bset"]["overrides"][field], 0xff)
            self.assertEqual([feat["defaults"][field] for feat in cfg["features"]], [0])

    def test_radxa_o6(self):
        self.check_artifact("ORION_DDR_TEST_O6", "5bd91b76c4aa685983fb83486512ba7b91a3f945a72982cf93b108ed747d083e",
                            "radxa-later", 0x400000, "2.0", 0xc0)

    def test_radxa_o6n(self):
        self.check_artifact("ORION_DDR_TEST_O6N", "45403d12015f3b9c194a0b989bb5517fa84f0749ed92e66aed0fccc8adda7c5b",
                            "radxa-later", 0x400000, "2.0", 0xc0)

    def test_unofficial_legacy_se(self):
        self.check_artifact("ORION_DDR_TEST_UNOFFICIAL", "1c3a1d747ed471933762387d31289b7d68b1881fc8a5efe89f5065325d3619bd",
                            "radxa-legacy-cix-2026q1-metacomputing", 0x400000, "2.0", 0xc0)

    def test_metacomputing(self):
        self.check_artifact("ORION_DDR_TEST_META", "22b1fd5ade0702ce341da3bec61d6c32dea0f121ca8c06759c0e649361195337",
                            "radxa-legacy-cix-2026q1-metacomputing", 0x3f8000, "2.0", 0xb0)

    def test_msr1(self):
        self.check_artifact("ORION_DDR_TEST_MSR1", "b17ae10576a09ef012181126ba85796ae5b6c10da6e9428f1e37fcb9300aec6a",
                            "minisforum-ms-r1-20260429", 0x3f8000, "1.6", 0xa0)


if __name__ == "__main__":
    unittest.main()
