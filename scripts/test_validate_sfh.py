"""Tests for the Orion opt-in SFH payload and packaging checks."""

from struct import pack_into
import unittest

from validate_sfh import (
    FLASH_SIZE,
    INITIAL_MSP,
    MAX_PAYLOAD_SIZE,
    PAYLOAD_OFFSET,
    SRAM_START,
    TABLE_MAGIC,
    TABLE_OFFSET,
    VECTOR_SIZE,
    validate_packaged_payload,
    validate_payload,
)


def raw_payload() -> bytearray:
    result = bytearray(VECTOR_SIZE + 12)
    pack_into("<III", result, 0, INITIAL_MSP, SRAM_START + VECTOR_SIZE + 1,
              SRAM_START + VECTOR_SIZE + 5)
    return result


def flash_fixture(payload: bytes) -> bytearray:
    flash = bytearray(FLASH_SIZE)
    flash[TABLE_OFFSET:TABLE_OFFSET + 4] = TABLE_MAGIC
    pack_into("<I", flash, TABLE_OFFSET + 8, 2)
    pack_into("<4I", flash, TABLE_OFFSET + 16, 9, 0xF0000, 0x1000, 0)
    pack_into("<4I", flash, TABLE_OFFSET + 32, 8, PAYLOAD_OFFSET, len(payload), 0)
    flash[PAYLOAD_OFFSET:PAYLOAD_OFFSET + len(payload)] = payload
    return flash


class ValidateSfhTests(unittest.TestCase):
    def test_source_payload_and_second_table_entry(self):
        payload = raw_payload()
        validate_payload(payload)
        self.assertEqual(validate_packaged_payload(flash_fixture(payload), payload), TABLE_OFFSET + 32)

    def test_invalid_vectors_and_size(self):
        for changed in (raw_payload()[:VECTOR_SIZE], bytes(MAX_PAYLOAD_SIZE + 4)):
            with self.assertRaisesRegex(ValueError, "vendor extent"):
                validate_payload(changed)
        for offset, value, text in (
            (0, INITIAL_MSP - 4, "initial stack"),
            (4, 0, "reset vector"),
            (4, SRAM_START + VECTOR_SIZE, "Thumb"),
            (8, SRAM_START + 9, "Thumb"),
        ):
            payload = raw_payload()
            pack_into("<I", payload, offset, value)
            with self.subTest(offset=offset, value=value), self.assertRaisesRegex(ValueError, text):
                validate_payload(payload)

    def test_rejects_outside_table_extent_and_mismatched_payload(self):
        payload = raw_payload()
        for offset, value, text in (
            (TABLE_OFFSET + 8, 256, "table extent"),
            (TABLE_OFFSET + 16, 8, "one exact raw SFH"),
            (TABLE_OFFSET + 20, PAYLOAD_OFFSET, "overlaps SFH"),
            (TABLE_OFFSET + 36, PAYLOAD_OFFSET + 4, "one exact raw SFH"),
            (TABLE_OFFSET + 40, len(payload) + 4, "one exact raw SFH"),
            (TABLE_OFFSET + 44, 1, "one exact raw SFH"),
            (PAYLOAD_OFFSET, 0, "bytes differ"),
        ):
            flash = flash_fixture(payload)
            pack_into("<I", flash, offset, value)
            with self.subTest(offset=offset, value=value), self.assertRaisesRegex(ValueError, text):
                validate_packaged_payload(flash, payload)
