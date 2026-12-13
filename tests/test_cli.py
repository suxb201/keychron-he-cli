import struct
import tempfile
import unittest
from pathlib import Path

import keychron_he_cli as cli


def _make_valid_bin(size=100 * 1024, sp=0x20000400, reset_vec=0x0800811D, with_dfu_suffix=True):
    buf = bytearray(size)
    buf[0:8] = struct.pack("<II", sp, reset_vec)
    buf[8:16] = struct.pack("<II", 0x0800811F, 0x0800811F)
    if with_dfu_suffix:
        # 16-byte DFU suffix: bcdDevice(2), idProduct(2), idVendor(2), bcdDFU(2), 'UFD'(3), bLength(1), crc(4)
        suffix = struct.pack("<HHHH3sBI", 0xFFFF, 0xDF11, 0x0483, 0x0100, b"UFD", 16, 0x12345678)
        buf.extend(suffix)
    return bytes(buf)


def _make_hex(base_upper, offset, data_bytes):
    def rec(addr, rtype, data):
        body = bytes([len(data), (addr >> 8) & 0xFF, addr & 0xFF, rtype]) + data
        cksum = (-sum(body)) & 0xFF
        return ":" + body.hex().upper() + f"{cksum:02X}"

    lines = [
        rec(0x0000, 0x04, struct.pack(">H", base_upper)),
        rec(offset, 0x00, data_bytes),
        rec(0x0000, 0x01, b""),
    ]
    return "\n".join(lines) + "\n"


class TestKeychronHECLI(unittest.TestCase):
    def test_parse_key_list_aliases(self):
        rcs = cli.parse_key_list("lshift, right, space, caps, esc")
        self.assertEqual(rcs, [(4, 0), (5, 14), (5, 6), (3, 0), (0, 0)])

    def test_parse_key_list_invalid(self):
        with self.assertRaises(ValueError):
            cli.parse_key_list("NOT_A_KEY")

    def test_decode_profile(self):
        raw = bytearray(860)
        # Global: mode=1 (REGULAR), act_pt=10 (1.0mm), rt_press=4, rt_release=4
        g_val = (1 & 0x3) | ((10 & 0x3F) << 2) | ((4 & 0x3F) << 8) | ((4 & 0x3F) << 14)
        raw[0:4] = struct.pack("<I", g_val)
        # Override RGHT (5, 14): mode=1, act_pt=18 (1.8mm)
        k_val = (1 & 0x3) | ((18 & 0x3F) << 2) | ((4 & 0x3F) << 8) | ((4 & 0x3F) << 14)
        off = 4 + (5 * cli.MATRIX_COLS + 14) * 4
        raw[off : off + 4] = struct.pack("<I", k_val)
        raw[828:834] = b"laptop"

        prof = cli.decode_profile(bytes(raw))
        self.assertEqual(prof["name"], "laptop")
        self.assertEqual(prof["global"]["mode"], 1)
        self.assertEqual(prof["global"]["act_pt"], 10)
        self.assertIn((5, 14), prof["overrides"])
        self.assertEqual(prof["overrides"][(5, 14)]["act_pt"], 18)

    def test_verify_firmware_valid_with_hex(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            build = repo / ".build"
            build.mkdir()
            data = _make_valid_bin()
            bin_path = repo / f"{cli.DEFAULT_FW_BASENAME}.bin"
            bin_path.write_bytes(data)
            hex_path = build / f"{cli.DEFAULT_FW_BASENAME}.hex"
            hex_path.write_text(_make_hex(0x0800, 0x0000, data[:16]), encoding="ascii")

            meta = cli.verify_firmware_image(bin_path, qmk_repo=repo)
            self.assertEqual(meta["flash_addr"], 0x08000000)
            self.assertEqual(meta["sp"], 0x20000400)
            self.assertEqual(meta["reset_vec"], 0x0800811D)
            self.assertTrue(meta["dfu_suffix_ok"])
            self.assertTrue(meta["hex_checked"])

    def test_verify_firmware_rejects_bad_vectors(self):
        with tempfile.TemporaryDirectory() as td:
            bin_path = Path(td) / "bad.bin"
            bin_path.write_bytes(b"\x00" * (100 * 1024))
            with self.assertRaises(RuntimeError):
                cli.verify_firmware_image(bin_path)

    def test_verify_firmware_rejects_non_thumb_reset(self):
        with tempfile.TemporaryDirectory() as td:
            bin_path = Path(td) / "even_reset.bin"
            bin_path.write_bytes(_make_valid_bin(reset_vec=0x0800811C))
            with self.assertRaises(RuntimeError):
                cli.verify_firmware_image(bin_path)

    def test_verify_firmware_rejects_hex_offset_mismatch(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            build = repo / ".build"
            build.mkdir()
            data = _make_valid_bin()
            bin_path = repo / f"{cli.DEFAULT_FW_BASENAME}.bin"
            bin_path.write_bytes(data)
            # HEX claims 0x08008000 instead of 0x08000000 -> must fail!
            hex_path = build / f"{cli.DEFAULT_FW_BASENAME}.hex"
            hex_path.write_text(_make_hex(0x0800, 0x8000, data[:16]), encoding="ascii")

            with self.assertRaises(RuntimeError):
                cli.verify_firmware_image(bin_path, qmk_repo=repo)

    def test_verify_firmware_rejects_wrong_dfu_suffix(self):
        with tempfile.TemporaryDirectory() as td:
            buf = bytearray(_make_valid_bin(with_dfu_suffix=False))
            # Wrong VID 0x1234
            buf.extend(struct.pack("<HHHH3sBI", 0xFFFF, 0xDF11, 0x1234, 0x0100, b"UFD", 16, 0x12345678))
            bin_path = Path(td) / "wrong_vid.bin"
            bin_path.write_bytes(bytes(buf))
            with self.assertRaises(RuntimeError):
                cli.verify_firmware_image(bin_path)


if __name__ == "__main__":
    unittest.main()
