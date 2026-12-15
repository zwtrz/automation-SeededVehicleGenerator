"""Read and write Automation's literal .car exports and binary Lua tables."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
import re
from math import isfinite
from struct import Struct
from typing import TypeAlias


class DotCarError(ValueError):
    """Malformed or unsupported Automation serialization."""


_PREFIX = b"\x01"
_TABLE = Struct("<II")
_LENGTH = Struct("<I")
_NUMBER = Struct("<d")
_MAX_SIZE = 128 * 1024 * 1024
_MAX_DEPTH = 96
_MAX_ENTRIES = 1_000_000


@dataclass
class Table:
    """Ordered pairs retain their wire types and original table grouping.

    String tokens are bytes because the game stores serialized data in some
    strings. Text is decoded only by callers that know the field's semantics.
    """

    entries: list[tuple[Value, Value]] = field(default_factory=list)
    array_count: int = 0

    def get(self, key: str | bytes | float | int | bool, default: Value = None) -> Value:
        key = _normalize(key)
        for existing, value in reversed(self.entries):
            if type(existing) is type(key) and existing == key:
                return value
        return default

    def set(self, key: str | bytes | float | int | bool, value: Value | str | int) -> None:
        key = _normalize(key)
        value = _normalize(value)
        for index in range(len(self.entries) - 1, -1, -1):
            existing = self.entries[index][0]
            if type(existing) is type(key) and existing == key:
                self.entries[index] = (existing, value)
                return
        self.entries.append((key, value))

    def table(self, key: str | bytes) -> Table:
        """Return a nested table field, failing if it is absent or has another type."""
        value = self.get(key)
        if not isinstance(value, Table):
            raise DotCarError(f"Expected a table in {key!r}")
        return value

    def clone(self) -> Table:
        return deepcopy(self)


Value: TypeAlias = Table | bytes | float | bool | None


def _normalize(value: Value | str | int) -> Value:
    if isinstance(value, str):
        return value.encode("utf-8")
    if type(value) is int:
        return float(value)
    return value


class _Reader:
    def __init__(self, data: bytes):
        self.data = data
        self.pos = len(_PREFIX)
        self.entries = 0

    def take(self, length: int) -> bytes:
        end = self.pos + length
        if end > len(self.data):
            raise DotCarError(f"Truncated data at byte {self.pos}")
        result = self.data[self.pos:end]
        self.pos = end
        return result

    def value(self, depth: int) -> Value:
        if depth > _MAX_DEPTH:
            raise DotCarError("Table nesting limit exceeded")
        tag = self.take(1)
        match tag:
            case b"T":
                array_count, record_count = _TABLE.unpack(self.take(_TABLE.size))
                count = array_count + record_count
                self.entries += count
                if self.entries > _MAX_ENTRIES:
                    raise DotCarError("Table entry limit exceeded")
                if count * 2 > len(self.data) - self.pos:
                    raise DotCarError(f"Table count exceeds remaining data at byte {self.pos}")
                return Table([(self.value(depth + 1), self.value(depth + 1)) for _ in range(count)], array_count)
            case b"N":
                return _NUMBER.unpack(self.take(_NUMBER.size))[0]
            case b"S":
                length = _LENGTH.unpack(self.take(_LENGTH.size))[0]
                return self.take(length)
            case b"0":
                return False
            case b"1":
                return True
            case b"-":
                return None
            case _:
                raise DotCarError(f"Unsupported value tag {tag.hex()} at byte {self.pos - 1}")


def parse(data: bytes) -> Table:
    """Parse a .car file or a standalone serialized Automation field."""
    if len(data) > _MAX_SIZE:
        raise DotCarError("Input size limit exceeded")
    if not data.startswith(_PREFIX):
        return _LuaReader(data).document()
    root = parse_binary(data)
    if not isinstance(root, Table):
        raise DotCarError("Root value must be a table")
    return root


def parse_binary(data: bytes) -> Value:
    """Parse a versioned binary field, which may contain a scalar or nil."""
    if len(data) > _MAX_SIZE:
        raise DotCarError("Input size limit exceeded")
    if not data.startswith(_PREFIX):
        raise DotCarError("Unsupported Automation binary serialization header")
    reader = _Reader(data)
    root = reader.value(0)
    if reader.pos != len(data):
        raise DotCarError(f"Unexpected trailing data at byte {reader.pos}")
    return root


class _Writer:
    def __init__(self):
        self.data = bytearray(_PREFIX)
        self.entries = 0

    def append(self, raw: bytes) -> None:
        if len(self.data) + len(raw) > _MAX_SIZE:
            raise DotCarError("Output size limit exceeded")
        self.data.extend(raw)

    def value(self, value: Value, depth: int) -> None:
        if depth > _MAX_DEPTH:
            raise DotCarError("Table nesting limit exceeded")
        if isinstance(value, Table):
            count = len(value.entries)
            self.entries += count
            if self.entries > _MAX_ENTRIES:
                raise DotCarError("Table entry limit exceeded")
            if not 0 <= value.array_count <= count:
                raise DotCarError("Invalid table array count")
            self.append(b"T" + _TABLE.pack(value.array_count, count - value.array_count))
            for key, child in value.entries:
                self.value(key, depth + 1)
                self.value(child, depth + 1)
        elif isinstance(value, bytes):
            if len(value) > _MAX_SIZE:
                raise DotCarError("String size limit exceeded")
            self.append(b"S" + _LENGTH.pack(len(value)))
            self.append(value)
        elif isinstance(value, bool):
            self.append(b"1" if value else b"0")
        elif isinstance(value, float):
            self.append(b"N" + _NUMBER.pack(value))
        elif value is None:
            self.append(b"-")
        else:
            raise DotCarError(f"Cannot write value of type {type(value).__name__}")


def dump(root: Table) -> bytes:
    """Serialize a table, keeping unedited entries byte-for-byte."""
    if not isinstance(root, Table):
        raise DotCarError("Root value must be a table")
    if isinstance(root, _LuaTable):
        return dump_lua(root)
    return dump_binary(root)


def dump_binary(value: Value) -> bytes:
    """Serialize a version-1 binary field, including standalone scalars."""
    writer = _Writer()
    writer.value(value, 0)
    return bytes(writer.data)


def validate_numbers(root: Table) -> None:
    """Reject nonfinite numerics without making the lossless reader discard them."""
    pending: list[Value] = [root]
    visited: set[int] = set()
    while pending:
        value = pending.pop()
        if isinstance(value, Table):
            if id(value) in visited:
                continue
            visited.add(id(value))
            for key, child in value.entries:
                pending.extend((key, child))
        elif isinstance(value, float) and not isfinite(value):
            raise DotCarError("Nonfinite number in vehicle data")


_SPACE = re.compile(rb"[ \t\r\n\v\f]*")
_IDENT = re.compile(rb"[A-Za-z_][A-Za-z_0-9]*")
_DECIMAL = re.compile(rb"-?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
_HEX = re.compile(rb"[0-9a-fA-F]{2}")
_DIGITS = re.compile(rb"[0-9]{1,3}")
_STRING_PART = re.compile(rb"""[^"'\\\r\n]+""")
_ESCAPES = dict(zip(b"abfnrtv\\\"'", b"\a\b\f\n\r\t\v\\\"'"))
_LITERALS: dict[bytes, Value] = {b"true": True, b"false": False, b"nil": None}


@dataclass(frozen=True)
class _Field:
    key: Value
    value: Value
    key_span: tuple[int, int] | None
    start: int
    end: int


@dataclass
class _LuaTable(Table):
    source: bytes = field(default=b"", repr=False)
    start: int = 0
    end: int = 0
    fields: list[_Field] = field(default_factory=list, repr=False)


class _LuaReader:
    """Parse literal data only. Exported Lua is never run or passed to an interpreter."""

    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0
        self.entries = 0

    def skip(self) -> None:
        self.pos = _SPACE.match(self.data, self.pos).end()

    def take(self, token: bytes) -> bool:
        self.skip()
        if not self.data.startswith(token, self.pos):
            return False
        self.pos += len(token)
        return True

    def require(self, token: bytes) -> None:
        if not self.take(token):
            raise DotCarError(f"Expected {token!r} at byte {self.pos}")

    def word(self, expected: bytes) -> None:
        self.skip()
        name = _IDENT.match(self.data, self.pos)
        if name is None or name.group() != expected:
            raise DotCarError(f"Expected {expected!r} at byte {self.pos}")
        self.pos = name.end()

    def document(self) -> Table:
        self.word(b"do")
        self.word(b"local")
        self.word(b"_")
        self.require(b"=")
        result = self.table(0)
        self.word(b"return")
        self.word(b"_")
        self.word(b"end")
        self.skip()
        if self.pos != len(self.data):
            raise DotCarError(f"Unexpected trailing Lua at byte {self.pos}")
        return result

    def table(self, depth: int) -> _LuaTable:
        if depth > _MAX_DEPTH:
            raise DotCarError("Table nesting limit exceeded")
        self.require(b"{")
        result = _LuaTable(source=self.data, start=self.pos - 1)
        next_index = 1
        while not self.take(b"}"):
            self.entries += 1
            if self.entries > _MAX_ENTRIES:
                raise DotCarError("Table entry limit exceeded")
            key_span = None
            start = self.pos
            name = _IDENT.match(self.data, self.pos)
            if self.take(b"["):
                key = self.value(depth + 1)
                self.require(b"]")
                key_span = (start, self.pos)
                self.require(b"=")
            elif name is not None and self.data.startswith(b"=", _SPACE.match(self.data, name.end()).end()):
                self.pos = name.end()
                key = name.group()
                key_span = (start, self.pos)
                self.require(b"=")
            else:
                key = float(next_index)
                next_index += 1
                result.array_count += 1
            if key is None:
                raise DotCarError(f"Nil table key at byte {start}")
            self.skip()
            start = self.pos
            value = self.value(depth + 1)
            result.entries.append((key, value))
            result.fields.append(_Field(key, value, key_span, start, self.pos))
            if not (self.take(b",") or self.take(b";")):
                self.require(b"}")
                break
        result.end = self.pos
        return result

    def value(self, depth: int) -> Value:
        self.skip()
        byte = self.data[self.pos:self.pos + 1]
        if byte == b"{":
            return self.table(depth)
        if byte in (b'"', b"'"):
            return self.string(byte)
        number = _DECIMAL.match(self.data, self.pos)
        if number is not None:
            self.pos = number.end()
            return float(number.group())
        name = _IDENT.match(self.data, self.pos)
        if name is not None and name.group() in _LITERALS:
            self.pos = name.end()
            return _LITERALS[name.group()]
        raise DotCarError(f"Unsupported Lua literal at byte {self.pos}")

    def string(self, quote: bytes) -> bytes:
        self.pos += 1
        output = bytearray()
        while self.pos < len(self.data):
            part = _STRING_PART.match(self.data, self.pos)
            if part is not None:
                output.extend(part.group())
                self.pos = part.end()
                continue
            byte = self.data[self.pos:self.pos + 1]
            self.pos += 1
            if byte == quote:
                return bytes(output)
            if byte == b"\\":
                self.escape(output)
            elif byte in (b"\r", b"\n"):
                raise DotCarError(f"Unescaped newline in string at byte {self.pos - 1}")
            else:
                output.extend(byte)
        raise DotCarError("Unterminated Lua string")

    def escape(self, output: bytearray) -> None:
        if self.pos >= len(self.data):
            raise DotCarError("Unterminated Lua string escape")
        char = self.data[self.pos]
        digits = _DIGITS.match(self.data, self.pos)
        self.pos += 1
        if char in _ESCAPES:
            output.append(_ESCAPES[char])
        elif digits:
            value = int(digits.group())
            if value > 255:
                raise DotCarError(f"Out-of-range string escape at byte {digits.start()}")
            output.append(value)
            self.pos = digits.end()
        elif char == ord("x"):
            digits = _HEX.match(self.data, self.pos)
            if digits is None:
                raise DotCarError(f"Invalid hex string escape at byte {self.pos}")
            output.append(int(digits.group(), 16))
            self.pos = digits.end()
        elif char == ord("z"):
            self.skip()
        elif char in (10, 13):
            following = self.data[self.pos:self.pos + 1]
            if following in (b"\n", b"\r") and following != bytes((char,)):
                self.pos += 1
            output.append(10)
        else:
            raise DotCarError(f"Unsupported Lua string escape at byte {self.pos - 1}")


def _same_scalar(first: Value, second: Value) -> bool:
    if type(first) is not type(second) or isinstance(first, Table):
        return False
    if isinstance(first, float) and isinstance(second, float):
        return _NUMBER.pack(first) == _NUMBER.pack(second)
    return first == second


def _lua_value(value: Value, depth: int) -> bytes:
    if depth > _MAX_DEPTH:
        raise DotCarError("Table nesting limit exceeded")
    if isinstance(value, _LuaTable):
        return _lua_table(value, depth)
    if isinstance(value, Table):
        fields = (_lua_assignment(key, depth + 1) + _lua_value(child, depth + 1) for key, child in value.entries)
        return b"{" + b",".join(fields) + b"}"
    if isinstance(value, bytes):
        escaped = bytearray(b'"')
        for byte in value:
            if 32 <= byte < 127 and byte not in (34, 92):
                escaped.append(byte)
            else:
                escaped.extend(f"\\{byte:03d}".encode("ascii"))
        escaped.append(34)
        return bytes(escaped)
    if value is None:
        return b"nil"
    if isinstance(value, bool):
        return b"true" if value else b"false"
    if isinstance(value, float) and isfinite(value):
        return repr(value).encode("ascii")
    raise DotCarError(f"Cannot write value of type {type(value).__name__} as a Lua literal")


def _lua_assignment(key: Value, depth: int) -> bytes:
    if key is None:
        raise DotCarError("Nil table key")
    return b"[" + _lua_value(key, depth) + b"]="


def dump_lua(root: Table) -> bytes:
    """Write the retail Lua .car format from a parsed or constructed table."""
    if not isinstance(root, Table):
        raise DotCarError("Root value must be a table")
    if isinstance(root, _LuaTable):
        output = root.source[:root.start] + _lua_table(root) + root.source[root.end:]
    else:
        output = b"do local _=" + _lua_value(root, 0) + b"\nreturn _\nend\n"
    if len(output) > _MAX_SIZE:
        raise DotCarError("Output size limit exceeded")
    return output


def _lua_table(table: _LuaTable, depth: int = 0) -> bytes:
    source = table.source
    offset = table.start
    parts: list[bytes] = []
    if len(table.entries) < len(table.fields):
        raise DotCarError("Remove a Lua field by setting its value to nil")
    if len(table.entries) > _MAX_ENTRIES:
        raise DotCarError("Table entry limit exceeded")
    for (key, value), original in zip(table.entries, table.fields):
        if original.key_span is None:
            parts.append(source[offset:original.start])
            if not _same_scalar(key, original.key):
                raise DotCarError("Cannot change the index of an implicit Lua array entry")
        elif _same_scalar(key, original.key):
            parts.append(source[offset:original.start])
        else:
            key_start, key_end = original.key_span
            parts.extend((source[offset:key_start], b"[", _lua_value(key, depth + 1), b"]", source[key_end:original.start]))
        if _same_scalar(value, original.value):
            parts.append(source[original.start:original.end])
        else:
            parts.append(_lua_value(value, depth + 1))
        offset = original.end
    closing = source[offset:table.end]
    if len(table.entries) > len(table.fields):
        if table.fields and closing.lstrip().startswith(b"}"):
            parts.append(b",")
        parts.append(closing[:-1])
        extra = table.entries[len(table.fields):]
        parts.append(b",".join(_lua_assignment(key, depth + 1) + _lua_value(value, depth + 1) for key, value in extra))
        closing = b"}"
    parts.append(closing)
    return b"".join(parts)
