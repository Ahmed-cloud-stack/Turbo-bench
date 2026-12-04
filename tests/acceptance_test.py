"""End-to-end automated acceptance test suite (Tests 1-6 + fail-closed preflight)."""

from __future__ import annotations

import hashlib
import importlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _http_json(url: str, method: str = "GET", body: dict | None = None, timeout: float = 10.0) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        url,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            return exc.code, json.loads(raw)
        except Exception:
            return exc.code, {"raw": raw}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run_all_tests() -> None:
    tmp_root = Path(tempfile.mkdtemp(prefix="turbo_accept_"))
    print(f"[Acceptance] Isolated test root: {tmp_root}")
    env_file = tmp_root / ".env"
    db_file = tmp_root / "data" / "factory.db"
    scratch_dir = tmp_root / "scratch"
    tasks_dir = tmp_root / "tasks"
    exports_dir = tmp_root / "exports"
    trunc_flag = tmp_root / "trunc_once.flag"

    env_file.write_text(
        "\n".join(
            [
                "OPENAI_BASE_URL=https://token.sensenova.ai/v1",
                "OPENAI_API_KEY=sk-mock-key-one-111111",
                "OPENAI_API_KEYS=sk-mock-key-one-111111,sk-mock-key-two-222222",
                "BUILD_TEAM_MODE=parallel",
                "CONCURRENT_DESIGN_WORKERS=2",
                "CONCURRENT_BUILDERS=2",
                "CALIBRATION_WORKERS=2",
                "GENERATE_CANDIDATES=2",
                "TARGET_BATCH_SIZE=2",
                "FACTORY_MOCK_LLM=true",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    os.environ["FACTORY_ENV_PATH"] = str(env_file)
    os.environ["FACTORY_DB_PATH"] = str(db_file)
    os.environ["FACTORY_SCRATCH_DIR"] = str(scratch_dir)
    os.environ["FACTORY_TASKS_DIR"] = str(tasks_dir)
    os.environ["FACTORY_EXPORTS_DIR"] = str(exports_dir)
    os.environ["FACTORY_MOCK_LLM"] = "1"
    os.environ["CUSTOM_GRADE_CMD"] = ""

    sys.path.insert(0, str(ROOT_DIR))
    from engine import graders, memory_db, orchestrator

    importlib.reload(memory_db)
    importlib.reload(graders)
    importlib.reload(orchestrator)
    memory_db.init_db()

    # Preflight fail-closed test (without docker/harbor and without CUSTOM_GRADE_CMD)
    ok_fail, mode_fail, detail_fail = graders.preflight_check("")
    assert not ok_fail and mode_fail == "unavailable", f"Expected fail-closed preflight, got {(ok_fail, mode_fail, detail_fail)}"
    cmd_val = "python3 engine/local_grader.py {task_dir} {agent_mode}"
    os.environ["CUSTOM_GRADE_CMD"] = cmd_val
    env_file.write_text(env_file.read_text(encoding="utf-8") + f"CUSTOM_GRADE_CMD={cmd_val}\n", encoding="utf-8")
    ok_pass, mode_pass, _ = graders.preflight_check(cmd_val)
    assert ok_pass and mode_pass == "custom_grade_cmd", "Expected custom_grade_cmd preflight to pass"
    print("PASS [0] Fail-closed infra preflight verified")

    # Test 3 + Test 2 + Test 4 + Test 6 via BatchFunnelEngine with injected cases truncation once
    os.environ["FACTORY_MOCK_TRUNCATE_ONCE"] = "cases"
    os.environ["FACTORY_MOCK_TRUNCATE_FLAG"] = str(trunc_flag)

    bid = "batch_accept_001"
    now_iso = memory_db.utc_now_iso()
    conn = memory_db._get_connection()
    conn.execute(
        """
        INSERT INTO batches (
          batch_id, batch_name, domain, generate_candidates, target_qualified,
          max_revisions, concurrent_design, concurrent_builders, calibration_workers,
          perf_graders, max_runtime_sec, max_token_budget, max_cost_usd,
          repository_name, model_profile, blind_models_csv, proxy_models_csv,
          auto_package, auto_zip, auto_git_push, custom_grade_cmd,
          tokens_used, prompt_tokens, completion_tokens, estimated_cost_usd,
          status, stop_reason, elapsed_sec, started_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 0, 0.0, 'RUNNING', '', 0.0, ?, ?)
        """,
        (
            bid,
            "Accept-Parallel",
            "Systems",
            2,
            2,
            4,
            2,
            2,
            2,
            1,
            600,
            5_000_000,
            50.0,
            "harbor-tasks",
            "sensenova-6.8",
            "sensenova-6.8-flash,sensenova-6.8-flash-lite,sensenova-6.8-flash,sensenova-6.8-flash-lite,sensenova-6.8-flash",
            "sensenova-6.8-flash-lite",
            1,
            1,
            0,
            cmd_val,
            now_iso,
            now_iso,
        ),
    )
    conn.commit()
    conn.close()
    batch = memory_db.get_batch(bid)
    assert batch is not None
    engine = orchestrator.BatchFunnelEngine(batch=batch)
    engine.run_funnel_batch()

    tasks = memory_db.list_batch_tasks(bid)
    assert len(tasks) == 2, f"Expected 2 candidates, got {len(tasks)}"
    qualified = [t for t in tasks if t["stage"] == "QUALIFIED"]
    assert len(qualified) >= 1, (
        f"Expected >=1 QUALIFIED task, got {[(t['task_name'], t['stage'], t.get('reject_reason'), t.get('retirement_json')) for t in tasks]}"
    )

    # Test 2 & 3 assertions: stayed on v1 (no Spec thrash), spec/ref untouched, truncation triggered & recovered cleanly
    assert trunc_flag.exists(), "Expected FACTORY_MOCK_TRUNCATE_ONCE=cases to trigger once"
    for qt in qualified:
        assert int(qt["version"]) == 1, f"Expected v1 without Spec thrash, got v{qt['version']}"
        pkg_dir = Path(str(qt["package_dir"]))
        ev_file = pkg_dir / "qc_evidence.json"
        assert ev_file.is_file(), f"Missing qc_evidence.json at {ev_file}"
        ev = json.loads(ev_file.read_text(encoding="utf-8"))
        assert ev["qualify_decision"]["qualified"] is True
        assert len(ev["oracle_runs"]) == 2 and all(r["reward"] == 1 for r in ev["oracle_runs"])
        assert len(ev["nop_runs"]) == 2 and all(r["reward"] == 0 for r in ev["nop_runs"])
        assert ev["mutant_results"]["passed"] is True and ev["mutant_results"]["total"] >= 3
        assert ev["fixture_results"]["passed"] is True and len(ev["fixture_results"]["fixtures"]) == 4
        assert ev["auditor_scores"]["alignment_passed"] is True
        assert ev["auditor_scores"]["essential_difficulty_passed"] is True
        assert ev["auditor_scores"]["ambiguity_failures"] == 0
        timings = json.loads(str(qt["step_timings_json"]))
        for k in ("spec", "ref", "defect", "cases", "verify", "stress", "oracle_p1"):
            assert k in timings, f"Missing step timer {k}"

    # Verify spec/ref/defect checkpoint isolation: re-running _build_and_verify_candidate with completed spec/ref/defect keeps hashes identical
    qt0 = qualified[0]
    v1_dir = Path(str(qt0["scratch_dir"]))
    spec_hash_before = _sha256(v1_dir / "instruction.md")
    ref_hash_before = _sha256(v1_dir / "solution" / "reference.py")
    cp_before = json.loads((v1_dir / ".checkpoint.json").read_text(encoding="utf-8"))
    # Remove only 'cases' from checkpoint to verify targeted step retry leaves spec & ref untouched (simulate --resume)
    cp_before["completed_steps"] = [s for s in cp_before["completed_steps"] if s not in {"cases", "verify", "stress"}]
    (v1_dir / ".checkpoint.json").write_text(json.dumps(cp_before), encoding="utf-8")
    memory_db.update_batch(bid, status="RUNNING")
    assert engine._build_and_verify_candidate(str(qt0["task_id"]), "builder-1", version=1)
    assert _sha256(v1_dir / "instruction.md") == spec_hash_before, "Spec changed during Cases retry!"
    assert _sha256(v1_dir / "solution" / "reference.py") == ref_hash_before, "Reference changed during Cases retry!"
    print("PASS [2,3,4] Checkpointed parallel build, targeted Cases retry/repair, Oracle=1(x2), NOP=0(x2), Auditors, Mutations & qc_evidence.json verified")

    # Test 4 export zip verification
    bundle_zip = exports_dir / "qualified-batch-bundle.zip"
    assert bundle_zip.is_file(), "Missing qualified-batch-bundle.zip"
    with zipfile.ZipFile(bundle_zip, "r") as zf:
        names = zf.namelist()
        assert "MANIFEST.json" in names
        assert any(n.endswith("qc_evidence.json") for n in names)

    # Test 6 assertion: activity logs show builder-2 + key#2 and NO fake role-* on key#1
    c_logs = memory_db._get_connection()
    logs = [dict(r) for r in c_logs.execute("SELECT * FROM activity_logs ORDER BY log_id DESC LIMIT 250").fetchall()]
    c_logs.close()
    messages = [str(l["message"]) for l in logs]
    assert any("builder-2" in m and "key#2" in m for m in messages), f"Missing builder-2 | key#2 in logs: {messages[:15]}"
    assert any("truncated/incomplete" in m for m in messages), "Expected truncation repair log message"
    assert not any("role-spec" in m.lower() or "role-build" in m.lower() for m in messages), "Found fake role-* label in logs"
    print("PASS [6] Sticky builder-2 | key#2 parallel logs verified (no role-* spam)")

    # Test 1 + Test 5 against live Express API server
    os.environ.pop("FACTORY_MOCK_TRUNCATE_ONCE", None)
    port = _free_port()
    srv_env = os.environ.copy()
    srv_env["PORT"] = str(port)
    srv_env["NODE_ENV"] = "production"
    tsx_bin = ROOT_DIR / "node_modules" / ".bin" / "tsx"
    srv_proc = subprocess.Popen(
        [
            str(tsx_bin),
            "-e",
            f"import app from './src/app.ts'; const s = app.listen({port}, '127.0.0.1', () => console.log('READY')); process.on('SIGTERM', () => s.close(() => process.exit(0)));",
        ],
        cwd=str(ROOT_DIR / "artifacts" / "api-server"),
        env=srv_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        base_api = f"http://127.0.0.1:{port}/api"
        for _ in range(40):
            try:
                code, st = _http_json(f"{base_api}/healthz", timeout=1.0)
                if code == 200 and st.get("status") == "ok":
                    break
            except Exception:
                time.sleep(0.15)
        else:
            raise RuntimeError(f"API harness failed to start: {srv_proc.stderr.read() if srv_proc.stderr else ''}")

        # Verify preflight endpoint
        c_pf, pf = _http_json(f"{base_api}/preflight")
        assert c_pf == 200 and pf.get("ok") is True

        # Seed a learned_pattern, verify Reset (Test 1) clears tasks & preserves learned_patterns immediately
        memory_db.promote_or_update_pattern(
            category="persistence-check",
            description="Preserve across operator reset",
            rule_prompt="Keep undo logs bounded.",
            symptom="test_seed",
            succeeded=True,
        )
        c_st_before, st_before = _http_json(f"{base_api}/status")
        assert c_st_before == 200 and len(st_before["tasks"]) >= 1
        assert len(st_before["learned_patterns"]) >= 1

        c_rst, rst_res = _http_json(f"{base_api}/autopilot/reset", method="POST", body={})
        assert c_rst == 200 and rst_res.get("tasks_remaining") == 0
        c_st_after, st_after = _http_json(f"{base_api}/status")
        assert c_st_after == 200
        assert st_after["tasks"] == [], f"Expected empty board immediately after reset, got {len(st_after['tasks'])}"
        assert len(st_after["learned_patterns"]) >= 1, "Reset wiped learned_patterns!"
        print("PASS [1] Reset cleared candidate board immediately via API while preserving learned_patterns")

        # Test 5: Start batch via API, then Stop, verify zero RUNNING worker jobs and zero orphan python funnels
        c_start, _ = _http_json(
            f"{base_api}/autopilot/start",
            method="POST",
            body={"GENERATE_CANDIDATES": 2, "TARGET_BATCH_SIZE": 2, "CONCURRENT_BUILDERS": 2},
        )
        assert c_start == 200
        time.sleep(0.6)
        c_stop, stop_res = _http_json(f"{base_api}/autopilot/stop", method="POST", body={})
        assert c_stop == 200 and stop_res.get("active") is False
        time.sleep(0.4)
        c_st_stop, st_stop = _http_json(f"{base_api}/status")
        assert c_st_stop == 200 and st_stop["worker"]["active"] is False
        running_jobs = [j for j in st_stop["worker"]["worker_jobs"] if j["status"] == "RUNNING"]
        assert not running_jobs, f"Ghost RUNNING jobs left after Stop: {running_jobs}"
        pgrep = subprocess.run(["pgrep", "-f", "engine\\.orchestrator"], capture_output=True, text=True, check=False)
        assert not pgrep.stdout.strip(), f"Orphan python funnel left after Stop: {pgrep.stdout}"
        print("PASS [5] Stop killed funnel & left zero RUNNING worker jobs or orphan processes")

    finally:
        srv_proc.terminate()
        try:
            srv_proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            srv_proc.kill()
        shutil.rmtree(tmp_root, ignore_errors=True)

    print("ALL ACCEPTANCE TESTS (1-6) PASSED")


if __name__ == "__main__":
    run_all_tests()
