"""Build large held-out RDB dumps from fixed seeds (too big to store in the package).

Nothing here computes answer digests; those were taken from the reference tool offline.
"""
import struct
from pathlib import Path

REDIS_MAGIC = b"REDIS"
OPCODE_SELECTDB = 0xFE
OPCODE_EOF = 0xFF
TYPE_STRING = 0
# Redis CRC64 reflected table constant (Jones poly 0xad93d23594c935a9).
_CRC64_POLY = 0x95AC9329AC4BC9B5
_CRC64_TABLE = None


def _crc64_table():
    global _CRC64_TABLE
    if _CRC64_TABLE is None:
        t = []
        for i in range(256):
            c = i
            for _ in range(8):
                c = (c >> 1) ^ _CRC64_POLY if c & 1 else c >> 1
            t.append(c & 0xFFFFFFFFFFFFFFFF)
        _CRC64_TABLE = t
    return _CRC64_TABLE


def crc64(data, crc=0):
    t = _crc64_table()
    for b in memoryview(data):
        crc = t[(crc ^ b) & 0xFF] ^ (crc >> 8)
    return crc & 0xFFFFFFFFFFFFFFFF


def encode_length(n: int) -> bytes:
    if n < (1 << 6):
        return bytes([n & 0x3F])
    if n < (1 << 14):
        return bytes([0x40 | ((n >> 8) & 0x3F), n & 0xFF])
    return b"\x80" + struct.pack(">I", n)


def encode_string(data: bytes) -> bytes:
    return encode_length(len(data)) + data


def write_ledger(dest: Path):
    """About 3.8 million short string keys (performance gap)."""
    n = 3_800_000
    with open(dest, "wb") as fh:
        buf = bytearray(b"REDIS0010")
        buf.append(OPCODE_SELECTDB)
        buf += encode_length(0)

        def flush():
            nonlocal buf
            if buf:
                fh.write(buf)
                buf = bytearray()

        for i in range(n):
            key = f"k{i:08d}".encode("ascii")
            val = f"v{i % 97:02d}".encode("ascii")
            buf.append(TYPE_STRING)
            buf += encode_string(key)
            buf += encode_string(val)
            if len(buf) >= 1_000_000:
                flush()
        buf.append(OPCODE_EOF)
        flush()
        # CRC over file so far
        c = 0
        with open(dest, "rb") as rf:
            while True:
                chunk = rf.read(1 << 20)
                if not chunk:
                    break
                c = crc64(chunk, c)
        with open(dest, "ab") as af:
            af.write(struct.pack("<Q", c))


def write_bulk(dest: Path):
    """Many prior keys then one near-8 MB string value (memory gap)."""
    n_prior = 80_000
    big = (b"B" * 4096) * 1900
    with open(dest, "wb") as fh:
        buf = bytearray(b"REDIS0010")
        buf.append(OPCODE_SELECTDB)
        buf += encode_length(0)

        def flush():
            nonlocal buf
            if buf:
                fh.write(buf)
                buf = bytearray()

        for i in range(n_prior):
            key = f"p{i:06d}".encode("ascii")
            val = f"v{i % 97:02d}".encode("ascii")
            buf.append(TYPE_STRING)
            buf += encode_string(key)
            buf += encode_string(val)
            if len(buf) >= 1_000_000:
                flush()
        buf.append(TYPE_STRING)
        buf += encode_string(b"BULK")
        buf += encode_string(big)
        buf.append(OPCODE_EOF)
        flush()
        c = 0
        with open(dest, "rb") as rf:
            while True:
                chunk = rf.read(1 << 20)
                if not chunk:
                    break
                c = crc64(chunk, c)
        with open(dest, "ab") as af:
            af.write(struct.pack("<Q", c))


BIG = {
    "bulk": write_bulk,
    "ledger": write_ledger,
}
