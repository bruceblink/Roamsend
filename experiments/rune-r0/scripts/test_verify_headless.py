"""Negative fixtures for evidence validation, independent of a graphics backend."""
import hashlib
from pathlib import Path
import struct
import tempfile
import unittest

from verify import read_png, verify_text_inputs


def snapshot():
    def container(key, label, states, actions, value):
        return {"key": key, "children": [{
            "key": "input", "role": "text-input", "name": label,
            "states": states, "actions": actions, "value": value,
        }]}

    return {"accessibility": [
        container("probe-editable", "Sample editable text", [], ["set-value"], ""),
        container("probe-readonly", "Read-only sample text", ["read-only"],
                  ["focus"], "fixed local sample"),
        container("probe-disabled", "Disabled sample text", ["disabled", "read-only"],
                  [], "unavailable local sample"),
    ]}


class HeadlessEvidenceTests(unittest.TestCase):
    def test_png_header_and_digest(self):
        # This checks the existing header-and-size contract, not pixel decoding.
        valid = b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", 560, 360)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fixture.png"
            path.write_bytes(valid)
            self.assertEqual(read_png(path), hashlib.sha256(valid).hexdigest())
            for bad in (b"invalid", b"broken!!" + valid[8:],
                        valid[:23], valid[:8] + struct.pack(">I", 12) + valid[12:],
                        valid[:12] + b"IDAT" + valid[16:],
                        valid[:16] + struct.pack(">II", 1, 1)):
                with self.subTest(bad=bad), self.assertRaises(RuntimeError):
                    path.write_bytes(bad)
                    read_png(path)

    def test_text_input_valid_snapshot(self):
        result = verify_text_inputs(snapshot())
        self.assertTrue(result["probe-editable"]["set_value"])
        self.assertFalse(result["probe-readonly"]["set_value"])
        self.assertFalse(result["probe-disabled"]["set_value"])

    def test_text_input_invalid_snapshot(self):
        for index, field, value in (
            (0, "name", "wrong label"), (0, "actions", []),
            (1, "states", []), (1, "actions", ["focus", "set-value"]),
            (1, "value", "incorrect"), (1, "actions", []),
            (2, "actions", ["focus"]), (2, "states", ["read-only"]),
        ):
            candidate = snapshot()
            candidate["accessibility"][index]["children"][0][field] = value
            with self.subTest(index=index, field=field, value=value), self.assertRaises(RuntimeError):
                verify_text_inputs(candidate)


if __name__ == "__main__":
    unittest.main()
