from __future__ import annotations

import struct
import unittest

from automation_seed.dotcar import DotCarError, Table, dump, dump_binary, dump_lua, parse, parse_binary, validate_numbers


def binary_string(data: bytes) -> bytes:
    return b"S" + struct.pack("<I", len(data)) + data


def binary_number(data: float) -> bytes:
    return b"N" + struct.pack("<d", data)


class BinaryDotCarTests(unittest.TestCase):
    def test_stock_nil_field(self):
        self.assertIsNone(parse_binary(b"\x01-"))
        self.assertEqual(dump_binary(None), b"\x01-")
        with self.assertRaises(DotCarError):
            parse(b"\x01-")

    def test_roundtrip_mixed_table_counts_and_opaque_strings(self):
        data = (
            b"\x01T\x01\x00\x00\x00\x02\x00\x00\x00"
            + binary_number(1)
            + b"1"
            + binary_string(b"Nested")
            + b"T\0\0\0\0\x01\0\0\0"
            + binary_string(b"UnknownKey")
            + binary_string(b"\x00\xff\x01T")
            + binary_string(b"Number")
            + binary_number(-0.0)
        )
        root = parse(data)
        self.assertIs(root.get(1), True)
        self.assertEqual(root.table("Nested").get("UnknownKey"), b"\x00\xff\x01T")
        self.assertEqual(dump(root), data)
        root.set("Number", 50)
        self.assertEqual(dump(root), data[:-9] + binary_number(50))

    def test_roundtrip_nonfinite_bits_but_fail_validation(self):
        data = b"\x01T\0\0\0\0\x01\0\0\0" + binary_string(b"X") + b"N\x3c\0\0\0\0\0\xf8\x7f"
        root = parse(data)
        self.assertEqual(dump(root), data)
        with self.assertRaisesRegex(DotCarError, "Nonfinite"):
            validate_numbers(root)

    def test_reject_truncated_values_with_invalid_counts_and_tags(self):
        root = b"\x01T\0\0\0\0\x01\0\0\0"
        for invalid in (
            root + b"S\xff\xff\xff\xff0",
            root + b"00more",
            root + b"0X",
            root + b"0N00",
            b"\x01T\xff\xff\xff\xff\xff\xff\xff\xff",
        ):
            with self.subTest(data=invalid), self.assertRaises(DotCarError):
                parse(invalid)


class LuaDotCarTests(unittest.TestCase):
    def test_construct_current_format(self):
        root = Table()
        root.set("Version", 2608310000)
        root.set("Empty", Table())
        self.assertEqual(parse(dump_lua(root)).get("Version"), 2608310000)

    def test_lossless_edit_preserves_layout_and_nested_opaque_values(self):
        data = (
            b"do local _={\r\n"
            b"\tVersion=2608310000,\r\n"
            b'\tTrim={Name="mystery", RPM=5.1e3, [\'unmapped-field\']={ nil; false,'
            b' "\\1T\\0\\255\\x2f", },},\r\n'
            b"}\r\nreturn _\r\nend\r\n"
        )
        root = parse(data)
        self.assertEqual(dump(root), data)
        trim = root.table("Trim")
        payload = trim.table("unmapped-field")
        self.assertEqual(payload.entries, [(1.0, None), (2.0, False), (3.0, b"\x01T\x00\xff/")])
        changed = root.clone()
        changed.table("Trim").set("RPM", 6300)
        self.assertEqual(dump(root), data)
        self.assertEqual(dump(changed), data.replace(b"RPM=5.1e3", b"RPM=6300.0"))
        self.assertEqual(parse(dump(changed)).table("Trim").get("RPM"), 6300)

    def test_add_fields_to_empty_and_nonempty_tables(self):
        root = parse(b"do local _={ A={}, B={1}, C={\'last\',} } return _ end")
        for key in ("A", "B", "C"):
            root.table(key).set("new", "táxi 🚗")
        root.set("Empty", Table())
        changed = parse(dump(root))
        for key in ("A", "B", "C"):
            self.assertEqual(changed.table(key).get("new"), "táxi 🚗".encode())
        self.assertEqual(changed.table("Empty").entries, [])

    def test_reject_executable_lua_and_invalid_literals(self):
        for invalid in (
            b'do local _={X=os.execute("something")} return _ end',
            b'do local _={X=1} os.execute("something") return _ end',
            b'do local _={X=1} return _ end os.execute("something")',
            b'do local _={["bad"]=1} return {0} end',
            b'do local _={X="broken\\400"} return _ end',
            b"do local _={X=1 Y=2} return _ end",
            b"do local _={X={0} return _ end",
            b"return {}",
        ):
            with self.subTest(data=invalid), self.assertRaises(DotCarError):
                parse(invalid)

    def test_reject_deep_nesting(self):
        data = b"do local _=" + b"{" * 150 + b"}" * 150 + b" return _ end"
        with self.assertRaisesRegex(DotCarError, "nesting"):
            parse(data)


if __name__ == "__main__":
    unittest.main()
