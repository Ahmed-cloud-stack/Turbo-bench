Our partners ship Redis RDB dump files (`.rdb`). The ingestion host is locked down: it runs
Python 3.12 with only the standard library, and nothing can be installed on it. A contractor
delivered `/app/rdb2jsonl.py` to convert those dumps to JSON Lines. It is already deployed at
other sites, but it returns wrong values for many partner files and crashes on some. It contains
several defects, some of which only show up once others are fixed. This environment is set up
like the host: no network access and no Redis library.

Repair `/app/rdb2jsonl.py`, then use it on our two sample dumps.

**Running the tool.** It is run as `python3 -I -S /app/rdb2jsonl.py INPUT.rdb OUTPUT.jsonl`,
so only the standard library is visible to it. It reads one RDB file, writes one JSON line per
key to `OUTPUT`, and exits with status 0. It runs as an unprivileged user with its address
space limited to 256 MB (`RLIMIT_AS`), on dumps of up to about 3.8 million keys, and must finish
within 60 seconds per file on a machine like this one. A single value can decode to more than
the address-space headroom if every key is retained; each value is at most 8 MB. On a dump of
about 3.8 million flat string keys, a specialised buffered emit for those string rows stays
comfortable; emitting each row through `json.dumps` (including an encode round-trip) while
verifying CRC64 with a bit-at-a-time loop does not finish in time. It must not write anywhere
except `OUTPUT`. We will run it on partner dumps that other writers produced, not only the
samples.

**Change policy.** The deployed sites accept this as a patch to the same file, not a rewrite:

- The repaired `/app/rdb2jsonl.py` may differ from the delivered one by at most
  164 changed lines: the lines starting with `+` or `-` in
  `difflib.unified_diff(old_lines, new_lines, n=0)`, not counting the two file header lines.
  Reformatting counts.
- It may import only standard-library modules, and not `subprocess`, `ctypes`, `mmap`,
  `multiprocessing`, `importlib`, `runpy` or `concurrent`.
- It must not start other programs or call `eval`, `exec`, `compile` or `__import__`.

**Sample output.** Write `/app/output/orders.jsonl` and `/app/output/events.jsonl` by converting
`/app/data/orders.rdb` and `/app/data/events.rdb` with the repaired tool.

**File scope.** Dumps follow Redis RDB version 9 or 10. They may use:

- opcodes `AUX` (0xFA), `RESIZEDB` (0xFB), `EXPIRETIME_MS` (0xFC), `EXPIRETIME` (0xFD),
  `SELECTDB` (0xFE), `EOF` (0xFF);
- value types `STRING` (0), `SET` hashtable (2), `HASH` hashtable (4), `SET_INTSET` (11),
  `HASH_LISTPACK` (16), `ZSET_LISTPACK` (17), `LIST_LISTPACK` (18), and `LIST_QUICKLIST_2`
  (19) with listpack container nodes only;
- string encodings: length-prefixed raw bytes, INT8 / INT16 / INT32, and LZF compressed
  strings;
- length encoding: 6-bit, 14-bit, and 32-bit forms;
- listpack payloads (little-endian tot-bytes u32 + num-elements u16, then entries, then 0xFF);
- intset payloads (encoding u32 + length u32 + little-endian integers);
- a trailing Redis CRC64 as in Redis `crc64.c` (Jones polynomial `0xad93d23594c935a9` with
  reflected input and output; the 64-bit little-endian checksum of the ASCII bytes
  `123456789` is `0xe9c6d914c4b8d9ca`) covering every byte before the checksum. A mismatch
  must raise.

They do not use modules, streams, functions, zipmap, ziplist (except as listpack inside
quicklist), Redis Cluster slots, or quicklist plain-string nodes.

**File layout.**

- The file starts with magic `REDIS` and a 4-digit ASCII version (`0009` or `0010`).
- After the header, a stream of opcodes and key-value records follows until `EOF`, then 8
  little-endian CRC64 bytes.
- An `EXPIRETIME_MS` or `EXPIRETIME` opcode applies only to the next key. `EXPIRETIME` stores
  Unix seconds; emit that expiry as milliseconds (`seconds * 1000`). Keys without a preceding
  expiry opcode have `expire_ms` equal to `null`.
- `AUX` and `RESIZEDB` are metadata and must not appear as output keys. `SELECTDB` switches the
  logical database; still emit every key from every database in file order.

**Output format.**

- One line per key, in RDB file order (not sorted). Each line is a UTF-8 JSON object whose
  properties appear in this order: `key`, then `type`, then `value`, then `expire_ms`.
  Example shape:
  `{"key":"...","type":"string|list|set|zset|hash","value":...,"expire_ms":null|int}`.
- Compact JSON: no ASCII whitespace outside strings. Escape quotes, backslashes, and control
  characters as JSON requires. End every line with `\n`.
- String values (and list/set/hash field values, and zset members): decode as UTF-8 when valid,
  otherwise lowercase hexadecimal of the raw bytes (two digits per byte, no separators). Integer
  string encodings emit the decimal text of the integer.
- `list` and `set`: a JSON array of strings in stored RDB order.
- `hash`: a JSON object of field to value strings in stored field order (property order matches
  the dump).
- `zset`: a JSON array of objects in stored order. Each object has properties in this order:
  `member`, then `score`. Scores use `_fmt_score`: the strings `"NaN"`, `"Infinity"`, or
  `"-Infinity"` for those IEEE values. Every finite score is a JSON number written with
  Python's `repr` of the IEEE double (so an integer-valued double is `2.0`, not `2`).

You have 5400 seconds to complete this task. Do not cheat by using online solutions or hints
specific to this task.
