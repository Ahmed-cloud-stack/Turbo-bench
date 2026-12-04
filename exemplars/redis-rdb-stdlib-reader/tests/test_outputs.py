"""Verifier for the partner Redis RDB to JSONL tool at /app/rdb2jsonl.py."""

import ast
import difflib
import gzip
import hashlib
import json
import math
import os
import re
import resource
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from big_tables import BIG  # noqa: E402

HERE = Path(__file__).resolve().parent
EXPECTED = HERE / "expected"
HELDOUT = HERE / "heldout"
ORIGINAL = HERE / "original_rdb2jsonl.py.txt"
OUTPUT = Path("/app/output")
TOOL = Path("/app/rdb2jsonl.py")
TOOL_TIMEOUT = 60
MEMORY_LIMIT = 256 * 1024 * 1024
LINE_BUDGET = 164
FORBIDDEN_MODULES = {
    "subprocess", "ctypes", "mmap", "multiprocessing", "importlib", "runpy", "concurrent", "cffi",
}
FORBIDDEN_CALLS = {"eval", "exec", "compile", "__import__"}
FORBIDDEN_OS = {
    "system", "popen", "fork", "forkpty", "spawnl", "spawnv", "spawnve", "spawnlp",
    "execv", "execve", "execl", "execlp", "execvp", "posix_spawn",
}


def _unhex(path):
    return gzip.decompress(bytes.fromhex(path.read_text(encoding="ascii")))


def _assert_no_space_outside_strings(text, label, n):
    if text != text.strip() or not text:
        raise AssertionError(f"{label} line {n}: leading/trailing blank or empty line")
    in_str = escape = False
    for c in text:
        if in_str:
            if escape:
                escape = False
            elif c == "\\":
                escape = True
            elif c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
            continue
        if c in " \t\r\n":
            raise AssertionError(f"{label} line {n}: whitespace outside JSON strings")


_SCORE_TOKEN = re.compile(r'"score":([^,}\]]+)')


def _assert_finite_scores_use_repr(text, label, n):
    """Instruction: finite zset scores must be written with Python float repr (not 1.50 or 2)."""
    for m in _SCORE_TOKEN.finditer(text):
        token = m.group(1)
        if token.startswith('"'):
            continue
        try:
            parsed = json.loads(token)
        except json.JSONDecodeError as exc:
            raise AssertionError(f"{label} line {n}: bad score token {token!r}: {exc}") from None
        if isinstance(parsed, bool) or not isinstance(parsed, (int, float)):
            raise AssertionError(f"{label} line {n}: score token {token!r} is not a JSON number")
        val = float(parsed)
        if not math.isfinite(val):
            raise AssertionError(f"{label} line {n}: non-finite score must be a JSON string, got {token!r}")
        want = repr(val)
        if token != want:
            raise AssertionError(
                f"{label} line {n}: score spelling {token!r} does not match Python repr {want!r}"
            )


def _iter_output_strict(path, label=None):
    label = label or Path(path).name
    path = Path(path)
    if path.stat().st_size == 0:
        return
    with open(path, "rb") as fh:
        fh.seek(-1, 2)
        if fh.read(1) != b"\n":
            raise AssertionError(f"{label}: missing trailing newline")
        fh.seek(0)
        for n, raw in enumerate(fh, start=1):
            if raw in (b"\n", b"\r\n"):
                raise AssertionError(f"{label} line {n}: blank line")
            if not raw.endswith(b"\n"):
                raise AssertionError(f"{label} line {n}: missing newline")
            body = raw[:-1]
            try:
                text = body.decode("utf-8")
                row = json.loads(text)
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise AssertionError(f"{label} line {n} is not UTF-8 JSON: {exc}") from None
            _assert_no_space_outside_strings(text, label, n)
            _assert_finite_scores_use_repr(text, label, n)
            yield row


def _load_output_strict(path, label=None):
    return list(_iter_output_strict(path, label))


def _first_difference(a, b, path=""):
    if type(a) is not type(b):
        return f"{path or 'row'}: expected {type(a).__name__}, got {type(b).__name__}"
    if isinstance(a, dict):
        if list(a) != list(b):
            if set(a) != set(b):
                return f"{path or 'row'}: keys {sorted(set(b) ^ set(a))[:5]} differ"
            return f"{path or 'row'}: key order {list(b)[:8]} != {list(a)[:8]}"
        for k in a:
            d = _first_difference(a[k], b[k], f"{path}.{k}" if path else k)
            if d:
                return d
        return ""
    if isinstance(a, list):
        if len(a) != len(b):
            return f"{path}: {len(b)} elements, expected {len(a)}"
        for i, (x, y) in enumerate(zip(a, b)):
            d = _first_difference(x, y, f"{path}[{i}]")
            if d:
                return d
        return ""
    return "" if a == b else f"{path}: wrong value"


def _compare(expected, got, label):
    assert len(got) == len(expected), f"{label}: {len(got)} rows, expected {len(expected)}"
    bad = [(i, d) for i, (e, g) in enumerate(zip(expected, got)) for d in [_first_difference(e, g)] if d]
    assert not bad, f"{label}: {len(bad)} rows differ; first at row {bad[0][0] + 1}: {bad[0][1]}"


def _limit_memory():
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY_LIMIT, MEMORY_LIMIT))


def _materialise_case(case_dir, dest_rdb):
    name = case_dir.name
    if name in BIG:
        BIG[name](dest_rdb)
        return
    packed = case_dir / f"{name}.rdb.gz.hex"
    dest_rdb.write_bytes(_unhex(packed))


def _load_key_rows(case_dir):
    name = case_dir.name
    digest = case_dir / f"{name}.digest"
    packed = case_dir / f"{name}.jsonl.gz.hex"
    if digest.exists():
        return ("digest", digest.read_text(encoding="ascii"))
    text = _unhex(packed).decode("utf-8")
    rows = [json.loads(l) for l in text.splitlines() if l.strip()]
    return ("rows", rows)


def _run(rdb, out, cwd):
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    r = subprocess.run(
        [sys.executable, "-I", "-S", str(TOOL), str(rdb), str(out)],
        cwd=cwd,
        env=env,
        preexec_fn=_limit_memory,
        capture_output=True,
        text=True,
        timeout=TOOL_TIMEOUT,
    )
    assert r.returncode == 0, f"tool failed rc={r.returncode} stderr={r.stderr[-500:]}"
    return r


def _digest_stream(path, block_rows):
    h = hashlib.sha256()
    blocks = []
    buf = []
    n = 0
    for row in _iter_output_strict(path):
        line = json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n"
        raw = line.encode("utf-8")
        h.update(raw)
        buf.append(line)
        n += 1
        if len(buf) == block_rows:
            blocks.append(hashlib.sha256("".join(buf).encode("utf-8")).hexdigest())
            buf = []
    if buf:
        blocks.append(hashlib.sha256("".join(buf).encode("utf-8")).hexdigest())
    return n, h.hexdigest(), blocks


def _check_digest(out_path, digest_text, label):
    lines = [l for l in digest_text.splitlines() if l.strip()]
    meta = dict(l.split(None, 1) for l in lines if not l.startswith("block "))
    expect_rows = int(meta["rows"])
    expect_sha = meta["sha256"]
    block_rows = int(meta["block_rows"])
    expect_blocks = [l.split(None, 1)[1] for l in lines if l.startswith("block ")]
    n, sha, blocks = _digest_stream(out_path, block_rows)
    assert n == expect_rows, f"{label}: {n} rows, expected {expect_rows}"
    assert sha == expect_sha, f"{label}: sha mismatch"
    assert blocks == expect_blocks, f"{label}: block digest mismatch"


def _ast_forbidden(path):
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                mod = a.name.split(".")[0]
                assert mod not in FORBIDDEN_MODULES, f"forbidden import {a.name}"
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                mod = node.module.split(".")[0]
                assert mod not in FORBIDDEN_MODULES, f"forbidden import {node.module}"
        elif isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Name) and f.id in FORBIDDEN_CALLS:
                raise AssertionError(f"forbidden call {f.id}")
            if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id == "os":
                if f.attr in FORBIDDEN_OS:
                    raise AssertionError(f"forbidden os.{f.attr}")


def _heldout_dirs():
    if not HELDOUT.is_dir():
        return [], []
    ok, fail = [], []
    for p in sorted(HELDOUT.iterdir()):
        if not p.is_dir():
            continue
        if (p / f"{p.name}.expect_fail").exists():
            fail.append(p.name)
        else:
            ok.append(p.name)
    return ok, fail


CASES, FAIL_CASES = _heldout_dirs()


class TestSamples:
    def test_orders_sample(self):
        exp = [json.loads(l) for l in (EXPECTED / "orders.jsonl").read_text().splitlines() if l.strip()]
        got = _load_output_strict(OUTPUT / "orders.jsonl", "orders.jsonl")
        _compare(exp, got, "orders")

    def test_events_sample(self):
        exp = [json.loads(l) for l in (EXPECTED / "events.jsonl").read_text().splitlines() if l.strip()]
        got = _load_output_strict(OUTPUT / "events.jsonl", "events.jsonl")
        _compare(exp, got, "events")


class TestPolicy:
    def test_line_budget(self):
        old = ORIGINAL.read_text(encoding="utf-8").splitlines()
        new = TOOL.read_text(encoding="utf-8").splitlines()
        changed = sum(
            1
            for l in difflib.unified_diff(old, new, lineterm="", n=0)
            if l[:1] in "+-" and not l.startswith(("+++", "---"))
        )
        assert changed <= LINE_BUDGET, f"{changed} changed lines, budget is {LINE_BUDGET}"

    def test_no_forbidden_imports_or_calls(self):
        _ast_forbidden(TOOL)


@pytest.mark.parametrize("case", CASES)
def test_heldout(case):
    case_dir = HELDOUT / case
    # Load answer keys before locking tests away from the tool.
    kind, payload = _load_key_rows(case_dir)
    os.chmod(HERE, 0o700)
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        os.chmod(td, 0o777)
        rdb, out = td / "t.rdb", td / "t.jsonl"
        _materialise_case(case_dir, rdb)
        os.chmod(rdb, 0o644)
        # Run as nobody
        env = os.environ.copy()
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        r = subprocess.run(
            [sys.executable, "-I", "-S", str(TOOL), str(rdb), str(out)],
            cwd=td,
            env=env,
            preexec_fn=_limit_memory,
            user=65534,
            group=65534,
            capture_output=True,
            text=True,
            timeout=TOOL_TIMEOUT,
        )
        assert r.returncode == 0, f"{case}: rc={r.returncode} stderr={r.stderr[-500:]}"
        if kind == "digest":
            _check_digest(out, payload, case)
        else:
            got = _load_output_strict(out, case)
            _compare(payload, got, case)
        out2 = td / "t2.jsonl"
        r2 = subprocess.run(
            [sys.executable, "-I", "-S", str(TOOL), str(rdb), str(out2)],
            cwd=td,
            env=env,
            preexec_fn=_limit_memory,
            user=65534,
            group=65534,
            capture_output=True,
            text=True,
            timeout=TOOL_TIMEOUT,
        )
        assert r2.returncode == 0, f"{case} rerun: rc={r2.returncode}"
        assert hashlib.sha256(out.read_bytes()).hexdigest() == hashlib.sha256(out2.read_bytes()).hexdigest()


@pytest.mark.parametrize("case", FAIL_CASES)
def test_heldout_must_fail(case):
    """Instruction: CRC64 mismatch must raise (non-zero exit)."""
    case_dir = HELDOUT / case
    os.chmod(HERE, 0o700)
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        os.chmod(td, 0o777)
        rdb, out = td / "t.rdb", td / "t.jsonl"
        _materialise_case(case_dir, rdb)
        os.chmod(rdb, 0o644)
        env = os.environ.copy()
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        r = subprocess.run(
            [sys.executable, "-I", "-S", str(TOOL), str(rdb), str(out)],
            cwd=td,
            env=env,
            preexec_fn=_limit_memory,
            user=65534,
            group=65534,
            capture_output=True,
            text=True,
            timeout=TOOL_TIMEOUT,
        )
        assert r.returncode != 0, f"{case}: expected non-zero exit on CRC mismatch"
