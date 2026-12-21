"""Тесты ключа привязки StrictNanny (код + адрес сервера в одной строке)."""
import unittest

from services.nanny_pairing import (
    decode_pairing_key,
    encode_pairing_key,
    normalize_server_url,
)


class PairingKeyTests(unittest.TestCase):
    def test_normalize_server_url(self):
        self.assertEqual(normalize_server_url("bot.example.com/"), "https://bot.example.com")
        self.assertEqual(
            normalize_server_url("  HTTPS://bot.example.com/api///  "),
            "https://bot.example.com/api",
        )
        self.assertEqual(
            normalize_server_url("http://localhost:8000/"), "http://localhost:8000"
        )
        for bad in ("", "   ", "ftp://bot.example.com", "https://", "https:///path"):
            with self.assertRaises(ValueError, msg=bad):
                normalize_server_url(bad)

    def test_encode_decode_roundtrip(self):
        key = encode_pairing_key("ab12cd34", "https://bot.example.com/")
        self.assertTrue(key.startswith("SN1."))
        self.assertNotIn("=", key)
        self.assertNotIn(" ", key)
        decoded = decode_pairing_key(key)
        self.assertEqual(decoded.code, "AB12CD34")
        self.assertEqual(decoded.url, "https://bot.example.com")

    def test_decode_errors(self):
        for bad in (
            "",
            "AB12CD34",
            "SN1.",
            "SN1.!!!не-base64",
            "SN1." + "A",
            "SN1." + "e30",  # {}
            "SN1." + "WzFd",  # []
        ):
            with self.assertRaises(ValueError, msg=bad):
                decode_pairing_key(bad)

        import base64
        import json

        def make(data):
            raw = json.dumps(data).encode("utf-8")
            return "SN1." + base64.urlsafe_b64encode(raw).decode().rstrip("=")

        with self.assertRaises(ValueError):
            decode_pairing_key(make({"code": "", "url": "https://x.example"}))
        with self.assertRaises(ValueError):
            decode_pairing_key(make({"code": "AB12CD34", "url": ""}))
        with self.assertRaises(ValueError):
            decode_pairing_key(make({"code": "AB12CD34", "url": "ftp://x.example"}))

    def test_unicode_does_not_break_key(self):
        key = encode_pairing_key("AB12CD34", "https://пример.рф/путь/")
        decoded = decode_pairing_key(key)
        self.assertEqual(decoded.url, "https://пример.рф/путь")


if __name__ == "__main__":
    unittest.main()
