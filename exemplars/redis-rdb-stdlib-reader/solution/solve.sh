#!/bin/bash
set -euo pipefail
mkdir -p /app/output

cat > /app/rdb2jsonl.py <<'PY'
#!/usr/bin/env python3
"""Convert a Redis RDB dump to JSON Lines using only the Python standard library.

usage: rdb2jsonl.py INPUT.rdb OUTPUT.jsonl
"""
from __future__ import annotations

import io
import math
import struct
import sys

REDIS_MAGIC = b"REDIS"
OPCODE_AUX = 0xFA
OPCODE_RESIZEDB = 0xFB
OPCODE_EXPIRETIME_MS = 0xFC
OPCODE_EXPIRETIME = 0xFD
OPCODE_SELECTDB = 0xFE
OPCODE_EOF = 0xFF

TYPE_STRING = 0
TYPE_SET = 2
TYPE_HASH = 4
TYPE_SET_INTSET = 11
TYPE_HASH_LISTPACK = 16
TYPE_ZSET_LISTPACK = 17
TYPE_LIST_LISTPACK = 18
TYPE_LIST_QUICKLIST_2 = 19

TYPE_NAMES = {
    TYPE_STRING: "string",
    TYPE_SET: "set",
    TYPE_HASH: "hash",
    TYPE_SET_INTSET: "set",
    TYPE_HASH_LISTPACK: "hash",
    TYPE_ZSET_LISTPACK: "zset",
    TYPE_LIST_LISTPACK: "list",
    TYPE_LIST_QUICKLIST_2: "list",
}

# Redis CRC64 (src/crc64.c): Jones poly 0xad93d23594c935a9 with reflected In/Out.
# Table uses the bit-reversed constant; crc64(b"123456789") == 0xe9c6d914c4b8d9ca.
_CRC64_POLY = 0x95AC9329AC4BC9B5
_CRC64_TABLE = None


def _crc64_table():
    global _CRC64_TABLE
    if _CRC64_TABLE is None:
        t = []
        for i in range(256):
            c = i
            for _ in range(8):
                if c & 1:
                    c = (c >> 1) ^ _CRC64_POLY
                else:
                    c >>= 1
            t.append(c & 0xFFFFFFFFFFFFFFFF)
        _CRC64_TABLE = t
    return _CRC64_TABLE


def crc64(data, crc=0):
    t = _crc64_table()
    for b in memoryview(data):
        crc = t[(crc ^ b) & 0xFF] ^ (crc >> 8)
    return crc & 0xFFFFFFFFFFFFFFFF


def _fmt_score(x: float):
    """Score encoding for zset members.

    Specials become the strings NaN / Infinity / -Infinity.
    Finite scores become a JSON number (the IEEE double itself).
    """
    if math.isnan(x):
        return "NaN"
    if math.isinf(x):
        return "Infinity" if x > 0 else "-Infinity"
    return x


def encode_length(n: int) -> bytes:
    if n < (1 << 6):
        return bytes([n & 0x3F])
    if n < (1 << 14):
        return bytes([0x40 | ((n >> 8) & 0x3F), n & 0xFF])
    return b"\x80" + struct.pack(">I", n)


def encode_string(data: bytes) -> bytes:
    return encode_length(len(data)) + data


def encode_int_string(n: int) -> bytes:
    if -128 <= n <= 127:
        return bytes([0xC0]) + struct.pack("<b", n)
    if -32768 <= n <= 32767:
        return bytes([0xC1]) + struct.pack("<h", n)
    if -2147483648 <= n <= 2147483647:
        return bytes([0xC2]) + struct.pack("<i", n)
    return encode_string(str(n).encode("ascii"))


def lzf_compress(data: bytes) -> bytes:
    """Simple literal-only LZF (valid, compressible path optional)."""
    out = bytearray()
    i = 0
    n = len(data)
    while i < n:
        chunk = min(32, n - i)
        out.append(chunk - 1)
        out += data[i:i + chunk]
        i += chunk
    return bytes(out)


def encode_lzf_string(data: bytes) -> bytes:
    compressed = lzf_compress(data)
    # special encoding 3 = LZF
    out = bytearray([0xC3])
    out += encode_length(len(compressed))
    out += encode_length(len(data))
    out += compressed
    return bytes(out)


def lzf_decompress(data: bytes, out_len: int) -> bytes:
    """Decompress LZF as used by Redis string encoding (liblzf)."""
    out = bytearray()
    i = 0
    n = len(data)
    while i < n:
        ctrl = data[i]
        i += 1
        if ctrl < (1 << 5):
            ln = ctrl + 1
            if i + ln > n:
                raise ValueError("lzf literal overrun")
            out += data[i:i + ln]
            i += ln
            continue
        ln = ctrl >> 5
        ref = len(out) - ((ctrl & 0x1F) << 8) - 1
        if ln == 7:
            if i >= n:
                raise ValueError("lzf length overrun")
            ln += data[i]
            i += 1
        if i >= n:
            raise ValueError("lzf offset overrun")
        ref -= data[i]
        i += 1
        ln += 2
        if ref < 0:
            raise ValueError("lzf bad ref")
        for _ in range(ln):
            out.append(out[ref])
            ref += 1
    if out_len >= 0 and len(out) != out_len:
        raise ValueError("lzf length mismatch")
    return bytes(out)


def read_length(buf, i):
    first = buf[i]
    i += 1
    typ = (first & 0xC0) >> 6
    if typ == 0:
        return first & 0x3F, i, False
    if typ == 1:
        return ((first & 0x3F) << 8) | buf[i], i + 1, False
    if typ == 2:
        return struct.unpack(">I", buf[i:i + 4])[0], i + 4, False
    return first & 0x3F, i, True


def read_string(buf, i):
    length, i, special = read_length(buf, i)
    if not special:
        return buf[i:i + length], i + length
    if length == 0:
        return struct.pack("<b", struct.unpack_from("<b", buf, i)[0]), i + 1
    if length == 1:
        return struct.pack("<h", struct.unpack_from("<h", buf, i)[0]), i + 2
    if length == 2:
        return struct.pack("<i", struct.unpack_from("<i", buf, i)[0]), i + 4
    if length == 3:
        clen, i, _ = read_length(buf, i)
        ulen, i, _ = read_length(buf, i)
        compressed = buf[i:i + clen]
        i += clen
        return lzf_decompress(compressed, ulen), i
    raise ValueError(f"unknown string encoding {length}")


def decode_rdb_string_value(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.hex()


def read_string_decoded(buf, i):
    """Read an RDB string and return (text_or_hex, new_index)."""
    length, i2, special = read_length(buf, i)
    if not special:
        raw = buf[i2:i2 + length]
        return decode_rdb_string_value(raw), i2 + length
    if length == 0:
        n = struct.unpack_from("<b", buf, i2)[0]
        return str(n), i2 + 1
    if length == 1:
        n = struct.unpack_from("<h", buf, i2)[0]
        return str(n), i2 + 2
    if length == 2:
        n = struct.unpack_from("<i", buf, i2)[0]
        return str(n), i2 + 4
    if length == 3:
        clen, i2, _ = read_length(buf, i2)
        ulen, i2, _ = read_length(buf, i2)
        compressed = buf[i2:i2 + clen]
        i2 += clen
        raw = lzf_decompress(compressed, ulen)
        return decode_rdb_string_value(raw), i2
    raise ValueError(f"unknown string encoding {length}")


class RdbStream:
    """Byte stream over a file with running Redis CRC64 (excludes final 8-byte checksum)."""

    __slots__ = ("fh", "crc", "buf", "eof")

    def __init__(self, fh):
        self.fh = fh
        self.crc = 0
        self.buf = bytearray()
        self.eof = False

    def _fill(self, n):
        while len(self.buf) < n and not self.eof:
            chunk = self.fh.read(max(65536, n - len(self.buf)))
            if not chunk:
                self.eof = True
                break
            self.buf += chunk

    def peek(self, n):
        self._fill(n)
        return bytes(self.buf[:n])

    def read(self, n):
        self._fill(n)
        if len(self.buf) < n:
            raise ValueError("unexpected eof")
        out = bytes(self.buf[:n])
        del self.buf[:n]
        self.crc = crc64(out, self.crc)
        return out

    def read_u8(self):
        return self.read(1)[0]

    def read_length(self):
        first = self.read_u8()
        typ = (first & 0xC0) >> 6
        if typ == 0:
            return first & 0x3F, False
        if typ == 1:
            return ((first & 0x3F) << 8) | self.read_u8(), False
        if typ == 2:
            return struct.unpack(">I", self.read(4))[0], False
        return first & 0x3F, True

    def read_string_raw(self):
        length, special = self.read_length()
        if not special:
            return self.read(length)
        if length == 0:
            return self.read(1)
        if length == 1:
            return self.read(2)
        if length == 2:
            return self.read(4)
        if length == 3:
            clen, _ = self.read_length()
            ulen, _ = self.read_length()
            return lzf_decompress(self.read(clen), ulen)
        raise ValueError(f"unknown string encoding {length}")

    def read_string_decoded(self):
        length, special = self.read_length()
        if not special:
            return decode_rdb_string_value(self.read(length))
        if length == 0:
            return str(struct.unpack("<b", self.read(1))[0])
        if length == 1:
            return str(struct.unpack("<h", self.read(2))[0])
        if length == 2:
            return str(struct.unpack("<i", self.read(4))[0])
        if length == 3:
            clen, _ = self.read_length()
            ulen, _ = self.read_length()
            return decode_rdb_string_value(lzf_decompress(self.read(clen), ulen))
        raise ValueError(f"unknown string encoding {length}")


# ---- listpack ----

def _lp_encode_backlen(n: int) -> bytes:
    if n <= 127:
        return bytes([n])
    if n < 16383:
        return bytes([n & 0x7F, ((n >> 7) & 0x7F) | 0x80])
    if n < 2097151:
        return bytes([n & 0x7F, (n >> 7) & 0x7F, ((n >> 14) & 0x7F) | 0x80])
    if n < 268435455:
        return bytes([n & 0x7F, (n >> 7) & 0x7F, (n >> 14) & 0x7F, ((n >> 21) & 0x7F) | 0x80])
    return bytes([
        n & 0x7F, (n >> 7) & 0x7F, (n >> 14) & 0x7F, (n >> 21) & 0x7F, ((n >> 28) & 0x7F) | 0x80,
    ])


def _lp_encode_entry(data: bytes) -> bytes:
    # Prefer integer encoding when possible
    try:
        s = data.decode("ascii")
        if s and ((s[0] == "-" and s[1:].isdigit()) or s.isdigit()):
            n = int(s)
            if 0 <= n <= 127:
                body = bytes([n])
            elif -4096 <= n <= 4095:
                body = bytes([0xC0 | ((n >> 8) & 0x1F), n & 0xFF])
            elif -32768 <= n <= 32767:
                body = b"\xF1" + struct.pack("<h", n)
            elif -8388608 <= n <= 8388607:
                body = b"\xF2" + (n & 0xFFFFFF).to_bytes(3, "little", signed=False)
                if n < 0:
                    body = b"\xF2" + struct.pack("<i", n)[:3]
            elif -2147483648 <= n <= 2147483647:
                body = b"\xF3" + struct.pack("<i", n)
            else:
                body = b"\xF4" + struct.pack("<q", n)
            return body + _lp_encode_backlen(len(body))
    except (UnicodeDecodeError, ValueError):
        pass
    ln = len(data)
    if ln <= 63:
        body = bytes([0x80 | ln]) + data
    elif ln <= 4095:
        body = bytes([0xE0 | ((ln >> 8) & 0x0F), ln & 0xFF]) + data
    else:
        body = b"\xF0" + struct.pack("<I", ln) + data
    return body + _lp_encode_backlen(len(body))


def encode_listpack(elements: list[bytes]) -> bytes:
    payload = bytearray()
    for el in elements:
        payload += _lp_encode_entry(el)
    payload.append(0xFF)
    total = 6 + len(payload)
    return struct.pack("<IH", total, len(elements)) + bytes(payload)


def _lp_skip_backlen(buf, i):
    while True:
        if i >= len(buf):
            raise ValueError("listpack backlen overrun")
        b = buf[i]
        i += 1
        if not (b & 0x80):
            return i


def decode_listpack(data: bytes) -> list[bytes]:
    if len(data) < 7:
        raise ValueError("listpack too short")
    total, nelem = struct.unpack_from("<IH", data, 0)
    if total != len(data):
        raise ValueError("listpack size mismatch")
    i = 6
    out = []
    while i < len(data):
        enc = data[i]
        if enc == 0xFF:
            break
        if (enc & 0x80) == 0:
            out.append(str(enc).encode("ascii"))
            i += 1
        elif (enc & 0xC0) == 0x80:
            ln = enc & 0x3F
            i += 1
            out.append(data[i:i + ln])
            i += ln
        elif (enc & 0xE0) == 0xC0:
            n = ((enc & 0x1F) << 8) | data[i + 1]
            if n >= 4096:
                n -= 8192
            out.append(str(n).encode("ascii"))
            i += 2
        elif (enc & 0xF0) == 0xE0:
            ln = ((enc & 0x0F) << 8) | data[i + 1]
            i += 2
            out.append(data[i:i + ln])
            i += ln
        elif enc == 0xF0:
            ln = struct.unpack_from("<I", data, i + 1)[0]
            i += 5
            out.append(data[i:i + ln])
            i += ln
        elif enc == 0xF1:
            n = struct.unpack_from("<h", data, i + 1)[0]
            out.append(str(n).encode("ascii"))
            i += 3
        elif enc == 0xF2:
            b0, b1, b2 = data[i + 1], data[i + 2], data[i + 3]
            n = b0 | (b1 << 8) | (b2 << 16)
            if n & 0x800000:
                n |= ~0xFFFFFF
            out.append(str(n).encode("ascii"))
            i += 4
        elif enc == 0xF3:
            n = struct.unpack_from("<i", data, i + 1)[0]
            out.append(str(n).encode("ascii"))
            i += 5
        elif enc == 0xF4:
            n = struct.unpack_from("<q", data, i + 1)[0]
            out.append(str(n).encode("ascii"))
            i += 9
        else:
            raise ValueError(f"bad listpack encoding 0x{enc:02x}")
        i = _lp_skip_backlen(data, i)
    if len(out) != nelem:
        raise ValueError("listpack element count mismatch")
    return out


def bytes_to_field(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.hex()


# ---- intset ----

def encode_intset(values: list[int]) -> bytes:
    if not values:
        enc = 2
    else:
        mx = max(abs(v) for v in values)
        if mx <= 32767:
            enc = 2
        elif mx <= 2147483647:
            enc = 4
        else:
            enc = 8
    out = bytearray(struct.pack("<II", enc, len(values)))
    for v in values:
        if enc == 2:
            out += struct.pack("<h", v)
        elif enc == 4:
            out += struct.pack("<i", v)
        else:
            out += struct.pack("<q", v)
    return bytes(out)


def decode_intset(data: bytes) -> list[str]:
    enc, length = struct.unpack_from("<II", data, 0)
    i = 8
    out = []
    for _ in range(length):
        if enc == 2:
            n = struct.unpack_from("<h", data, i)[0]
            i += 2
        elif enc == 4:
            n = struct.unpack_from("<i", data, i)[0]
            i += 4
        elif enc == 8:
            n = struct.unpack_from("<q", data, i)[0]
            i += 8
        else:
            raise ValueError(f"bad intset encoding {enc}")
        out.append(str(n))
    return out


# ---- JSON emit ----

def json_escape(s: str) -> str:
    parts = ['"']
    for ch in s:
        o = ord(ch)
        if ch == '"':
            parts.append('\\"')
        elif ch == '\\':
            parts.append('\\\\')
        elif ch == '\b':
            parts.append('\\b')
        elif ch == '\f':
            parts.append('\\f')
        elif ch == '\n':
            parts.append('\\n')
        elif ch == '\r':
            parts.append('\\r')
        elif ch == '\t':
            parts.append('\\t')
        elif o < 0x20:
            parts.append(f"\\u{o:04x}")
        else:
            parts.append(ch)
    parts.append('"')
    return "".join(parts)


def emit_string_row(out, key: str, value: str, expire_ms):
    """Fast path for flat string keys (ledger)."""
    out.write('{"key":')
    out.write(json_escape(key))
    out.write(',"type":"string","value":')
    out.write(json_escape(value))
    out.write(',"expire_ms":')
    if expire_ms is None:
        out.write("null")
    else:
        out.write(str(int(expire_ms)))
    out.write("}\n")


def _emit_json_value(out, v):
    if v is None:
        out.write("null")
    elif isinstance(v, bool):
        out.write("true" if v else "false")
    elif isinstance(v, int):
        out.write(str(v))
    elif isinstance(v, float):
        out.write(repr(v) if math.isfinite(v) else json_escape(_fmt_score(v)))
    elif isinstance(v, str):
        # score specials already strings; regular strings too
        out.write(json_escape(v))
    elif isinstance(v, list):
        out.write("[")
        for i, item in enumerate(v):
            if i:
                out.write(",")
            _emit_json_value(out, item)
        out.write("]")
    elif isinstance(v, dict):
        out.write("{")
        first = True
        for k, item in v.items():
            if not first:
                out.write(",")
            first = False
            out.write(json_escape(k))
            out.write(":")
            _emit_json_value(out, item)
        out.write("}")
    else:
        raise TypeError(type(v))


def emit_row(out, key: str, typ: str, value, expire_ms):
    out.write('{"key":')
    out.write(json_escape(key))
    out.write(',"type":')
    out.write(json_escape(typ))
    out.write(',"value":')
    _emit_json_value(out, value)
    out.write(',"expire_ms":')
    if expire_ms is None:
        out.write("null")
    else:
        out.write(str(int(expire_ms)))
    out.write("}\n")


# ---- value readers (streaming) ----

def read_object_stream(s: RdbStream, typ):
    if typ == TYPE_STRING:
        return "string", s.read_string_decoded()
    if typ == TYPE_LIST_LISTPACK:
        raw = s.read_string_raw()
        return "list", [bytes_to_field(e) for e in decode_listpack(raw)]
    if typ == TYPE_SET:
        n, _ = s.read_length()
        return "set", [s.read_string_decoded() for _ in range(n)]
    if typ == TYPE_SET_INTSET:
        return "set", decode_intset(s.read_string_raw())
    if typ == TYPE_HASH:
        n, _ = s.read_length()
        obj = {}
        for _ in range(n):
            k = s.read_string_decoded()
            obj[k] = s.read_string_decoded()
        return "hash", obj
    if typ == TYPE_HASH_LISTPACK:
        elems = decode_listpack(s.read_string_raw())
        if len(elems) % 2:
            raise ValueError("hash listpack odd length")
        obj = {}
        for j in range(0, len(elems), 2):
            obj[bytes_to_field(elems[j])] = bytes_to_field(elems[j + 1])
        return "hash", obj
    if typ == TYPE_ZSET_LISTPACK:
        elems = decode_listpack(s.read_string_raw())
        if len(elems) % 2:
            raise ValueError("zset listpack odd length")
        arr = []
        for j in range(0, len(elems), 2):
            member = bytes_to_field(elems[j])
            score = float(elems[j + 1].decode("ascii"))
            arr.append({"member": member, "score": _fmt_score(score)})
        return "zset", arr
    if typ == TYPE_LIST_QUICKLIST_2:
        nnodes, _ = s.read_length()
        elems = []
        for _ in range(nnodes):
            container, _ = s.read_length()
            raw = s.read_string_raw()
            if container != 1:
                raise ValueError("only listpack quicklist nodes supported")
            elems.extend(bytes_to_field(e) for e in decode_listpack(raw))
        return "list", elems
    raise ValueError(f"unsupported type {typ}")


def _read_raw_string_bytes(s: RdbStream) -> bytes:
    """Return string payload bytes (INT encodings become decimal ASCII)."""
    length, special = s.read_length()
    if not special:
        return s.read(length)
    if length == 0:
        return str(struct.unpack("<b", s.read(1))[0]).encode("ascii")
    if length == 1:
        return str(struct.unpack("<h", s.read(2))[0]).encode("ascii")
    if length == 2:
        return str(struct.unpack("<i", s.read(4))[0]).encode("ascii")
    if length == 3:
        clen, _ = s.read_length()
        ulen, _ = s.read_length()
        return lzf_decompress(s.read(clen), ulen)
    raise ValueError(f"unknown string encoding {length}")


def _ascii_safe(b: bytes) -> bool:
    for c in b:
        if c < 0x20 or c == 0x22 or c == 0x5C or c > 0x7E:
            return False
    return True


def convert(in_path, out_path):
    with open(in_path, "rb") as fh, open(out_path, "wb") as out:
        s = RdbStream(fh)
        magic = s.read(5)
        if magic != REDIS_MAGIC:
            raise ValueError("bad magic")
        ver = s.read(4)
        if ver not in (b"0009", b"0010"):
            raise ValueError(f"unsupported version {ver!r}")
        expire_ms = None
        buf = bytearray()

        def flush():
            if buf:
                out.write(buf)
                buf.clear()

        def emit_string_bytes(key_b: bytes, val_b: bytes, ex):
            # Specialised fast path for flat string keys (ledger).
            if _ascii_safe(key_b) and _ascii_safe(val_b):
                buf.extend(b'{"key":"')
                buf.extend(key_b)
                buf.extend(b'","type":"string","value":"')
                buf.extend(val_b)
                if ex is None:
                    buf.extend(b'","expire_ms":null}\n')
                else:
                    buf.extend(b'","expire_ms":')
                    buf.extend(str(int(ex)).encode("ascii"))
                    buf.extend(b"}\n")
                if len(buf) >= 1_048_576:
                    flush()
                return
            # Fallback through text emit into a temporary text wrapper is avoided;
            # build via json_escape on decoded strings.
            key = decode_rdb_string_value(key_b) if not _ascii_safe(key_b) else key_b.decode("ascii")
            val = decode_rdb_string_value(val_b) if not _ascii_safe(val_b) else val_b.decode("ascii")
            # Reuse text helpers by writing into buf as utf-8
            parts = ['{"key":', json_escape(key), ',"type":"string","value":', json_escape(val), ',"expire_ms":']
            parts.append("null" if ex is None else str(int(ex)))
            parts.append("}\n")
            buf.extend("".join(parts).encode("utf-8"))
            if len(buf) >= 1_048_576:
                flush()

        while True:
            op = s.read_u8()
            if op == OPCODE_EOF:
                break
            if op == OPCODE_SELECTDB:
                s.read_length()
                expire_ms = None
                continue
            if op == OPCODE_AUX:
                s.read_string_raw()
                s.read_string_raw()
                continue
            if op == OPCODE_RESIZEDB:
                s.read_length()
                s.read_length()
                continue
            if op == OPCODE_EXPIRETIME_MS:
                expire_ms = struct.unpack("<Q", s.read(8))[0]
                continue
            if op == OPCODE_EXPIRETIME:
                expire_ms = struct.unpack("<I", s.read(4))[0] * 1000
                continue
            typ = op
            if typ == TYPE_STRING:
                key_b = _read_raw_string_bytes(s)
                val_b = _read_raw_string_bytes(s)
                emit_string_bytes(key_b, val_b, expire_ms)
            else:
                key = s.read_string_decoded()
                tname, value = read_object_stream(s, typ)
                bio = io.StringIO()
                emit_row(bio, key, tname, value, expire_ms)
                buf.extend(bio.getvalue().encode("utf-8"))
                if len(buf) >= 1_048_576:
                    flush()
            expire_ms = None
        # Final 8-byte CRC is NOT included in the running CRC; read without updating.
        s._fill(8)
        if len(s.buf) < 8:
            raise ValueError("missing crc")
        crc_bytes = bytes(s.buf[:8])
        del s.buf[:8]
        expect = struct.unpack("<Q", crc_bytes)[0]
        if s.crc != expect:
            raise ValueError("crc64 mismatch")
        flush()


def main(argv):
    if len(argv) != 3:
        print("usage: rdb2jsonl.py INPUT.rdb OUTPUT.jsonl", file=sys.stderr)
        return 2
    convert(argv[1], argv[2])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
PY
chmod +x /app/rdb2jsonl.py

for name in orders events; do
  python3 -I -S /app/rdb2jsonl.py "/app/data/$name.rdb" "/app/output/$name.jsonl"
done
